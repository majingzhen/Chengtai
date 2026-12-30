import json
import re
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from urllib.parse import urlencode

from . import messages
from .client import HOST, AccessDenied, Client, Failure


PAGE_SIZE = 50


def _timestamp(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Receiver:
    def __init__(self, config, secret, state):
        self.config = config
        self.username = config["username"]
        self.repos = config["repos"].splitlines()
        self.progress = state
        self.stopping = Event()
        self.client = Client(secret, self.stopping)
        self.thread = None
        self.verified = False
        self.status = dict(state="stopped", last_ok_at=None, error_code=None)

    def _verify(self):
        user, _, _ = self.client.get("/user")
        if user["login"].lower() != self.username:
            raise Failure("source_unauthorized")
        self.verified = True

    def check(self):
        try:
            self._verify()
            for repo in self.repos:
                rows, _, _ = self.client.get(f"/repos/{repo}/issues?state=all&per_page=1")
                if not isinstance(rows, list):
                    raise Failure("source_failed")
            return {"ok": True}
        except Failure as exc:
            return {"code": str(exc)}
        except Exception:
            return {"code": "source_failed"}

    def _issue(self, repo, issue, emit, closed):
        if not messages.selected(issue, self.config):
            return None
        messages.deliver(emit, messages.original(repo, issue, self.username), issue, issue["updated_at"])
        event = messages.transition(repo, issue, closed)
        if event:
            messages.deliver(emit, event, issue, issue["updated_at"])
        return {name: issue[name] for name in ("id", "number", "title")}

    def _comment(self, repo, row, emit, closed, parents):
        # 仓库评论流混有 PR 评论。编辑旧评论也可能没有更新 issue，须单独核对父记录。
        prefix = f"https://{HOST}/repos/{repo}/issues/"
        match = re.fullmatch(re.escape(prefix) + r"([1-9][0-9]*)", row["issue_url"], re.IGNORECASE)
        if not match:
            return
        number = int(match[1])
        if number not in parents:
            issue, _, _ = self.client.get(f"/repos/{repo}/issues/{number}", missing_ok=True)
            if issue is not None and issue["number"] != number:
                raise Failure("source_failed")
            parents[number] = self._issue(repo, issue, emit, closed) if issue is not None else None
        issue = parents[number]
        if issue:
            messages.deliver(emit, messages.comment(repo, issue, row, self.username), issue, row["updated_at"])

    def _feed(self, repo, comments, state, since, emit, parents):
        route = f"/repos/{repo}/issues" + ("/comments" if comments else "")
        saved = state["feeds"].get(route, {})
        since = saved.get("since", since)
        params = dict(sort="updated", direction="asc", per_page=PAGE_SIZE, since=since)
        if not comments:
            params["state"] = "all"
            if self.config["scope"] == "assigned":
                params["assignee"] = self.username
            elif self.config["scope"] == "label" and "," not in self.config["label"]:
                params["labels"] = self.config["label"]
        page = 1
        latest = saved.get("latest", since)
        while True:
            path = route + "?" + urlencode({**params, "page": page})
            rows, etag, more = self.client.get(path, saved.get("etag") if page == 1 else None)
            if rows is None:
                return
            if not isinstance(rows, list) or (more and not rows):
                raise Failure("source_failed")
            for row in rows:
                if row["updated_at"] < saved.get("latest", since):
                    continue
                latest = max(latest, row["updated_at"])
                if comments:
                    self._comment(repo, row, emit, state["closed"], parents)
                else:
                    parents[row["number"]] = self._issue(repo, row, emit, state["closed"])
            if not more:
                break
            page += 1

        # 满页后即使追加记录，第一页的 ETag 也可能不变。所有分页都入库才推进窗口，
        # 回退一秒以覆盖同一时间戳的更新，重复记录由收件契约识别。
        current = {"since": since, "latest": latest}
        if page > 1 or len(rows) >= PAGE_SIZE:
            current["since"] = _timestamp(datetime.fromisoformat(latest) - timedelta(seconds=1))
        elif etag and len(etag) <= 128:
            current["etag"] = etag
        state["feeds"][route] = current
        if not self.stopping.is_set():
            self._save(state)

    def _save(self, state):
        if len(json.dumps(state)) <= 65536:
            self.progress.put(state)
            return

        # 注册表的进度限额为 64 KiB。优先保存游标，再保留最近关闭的 issue。
        # 超出限额的仓库下轮仍按回溯窗口查询，已接收的消息由收件层去重。
        saved = {"feeds": {}, "closed": {}}
        remaining = 65536 - len(json.dumps(saved))
        for route, feed in state["feeds"].items():
            cursor = {"since": feed["since"], "latest": feed["latest"]}
            size = len(json.dumps({route: cursor}))
            if size > remaining:
                break
            saved["feeds"][route] = cursor
            remaining -= size
        for key, stamp in sorted(state["closed"].items(), key=lambda pair: pair[1], reverse=True):
            size = len(json.dumps({key: stamp}))
            if size > remaining:
                break
            saved["closed"][key] = stamp
            remaining -= size
        self.progress.put(saved)

    def collect(self, emit, now=None):
        def send(message):
            if self.stopping.is_set():
                raise Failure("endpoint_disabled")
            return emit(message)

        if not self.verified:
            self._verify()
        since = _timestamp((now or datetime.now(timezone.utc)) - timedelta(days=self.config["days"]))
        denied = False
        for repo in self.repos:
            parents = {}
            state = self.progress.get() or {"feeds": {}, "closed": {}}
            try:
                self._feed(repo, False, state, since, send, parents)
                self._feed(repo, True, state, since, send, parents)
            except AccessDenied:
                # 仓库移除或单独取消授权时，继续收取其他仓库。账号失效（401）直接停止。
                denied = True
        if denied:
            raise AccessDenied()

    def _run(self, emit):
        backoff = 60
        while not self.stopping.is_set():
            try:
                self.collect(emit)
            except Failure as exc:
                failure = exc
            except Exception:
                failure = Failure("source_failed")
            else:
                failure = None
            if self.stopping.is_set():
                return
            if failure:
                self.status = {**self.status, "state": "error", "error_code": str(failure)}
                if isinstance(failure, AccessDenied) and self.verified and len(self.repos) > 1:
                    delay = self.config["interval"] * 60
                elif str(failure) in ("source_unauthorized", "endpoint_disabled"):
                    return
                else:
                    delay = failure.retry_after or backoff
                    backoff = min(1800, backoff * 2)
            else:
                self.status = dict(state="running", last_ok_at=datetime.now(timezone.utc).isoformat(), error_code=None)
                delay = self.config["interval"] * 60
                backoff = 60
            if self.stopping.wait(delay):
                break

    def start(self, emit):
        self.status["state"] = "running"
        self.thread = Thread(target=self._run, args=(emit,), name="github", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self.client.interrupt()
        if self.thread:
            self.thread.join(timeout=2)
        self.status = {**self.status, "state": "stopped", "error_code": None}

    def health(self):
        return self.status.copy()
