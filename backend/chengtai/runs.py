import json
import sqlite3
from time import monotonic
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from chengtai import agent_cli, briefs, failures, items, learned, models, settings, tools, triage
from chengtai.db import connect
from chengtai.items import ChangeConflict


ACTIVE = ("queued", "running", "waiting_human")
Delegate = Callable[[Path, dict], None]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _queue(db: sqlite3.Connection, *, message_id: str | None = None, item_id: str | None = None,
           brief_version: int | None = None, context: int, budget: dict, feedback: str | None = None) -> str:
    purpose = "triage" if message_id else "delegate"
    attempt = db.execute(
        "SELECT COALESCE(MAX(attempt),0)+1 FROM runs WHERE item_id IS ? AND message_id IS ?", (item_id, message_id),
    ).fetchone()[0]
    run_id = str(uuid4())
    usage = {"steps": 0, "seconds": 0, "output_chars": 0, "tokens": 0, "estimated": False}
    if item_id:
        usage["material_ids"] = [row[0] for row in db.execute(
            """SELECT m.id FROM messages m JOIN item_messages im ON im.message_id=m.id
               WHERE im.item_id=? AND m.material=1""", (item_id,),
        )]
    db.execute(
        """INSERT INTO runs (id, purpose, message_id, item_id, brief_version, attempt, state, context_version,
                            budget, usage, feedback, created_at) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)""",
        (run_id, purpose, message_id, item_id, brief_version, attempt, context, json.dumps(budget),
         json.dumps(usage), feedback, now()),
    )
    return run_id


def queue_triage(db: sqlite3.Connection, message_id: str) -> None:
    _queue(db, message_id=message_id, context=1, budget={"max_steps": 1})


def active(db: sqlite3.Connection, item_id: str) -> sqlite3.Row | None:
    return db.execute(
        "SELECT * FROM runs WHERE item_id=? AND state IN ('queued','running','waiting_human')", (item_id,),
    ).fetchone()


def _check_executor(db: sqlite3.Connection, brief: dict) -> None:
    if brief["permissions"] == ["model"]:
        if settings.get(db)["delegate_endpoint_id"] is None:
            raise models.ModelError("model_unconfigured")
        return
    name = agent_cli.agent_name(brief["permissions"])
    if not name or not settings.agent_enabled(db, name):
        raise settings.AgentError("agent_unconfigured")


def enqueue(path: Path, item_id: str, *, version: int, brief_version: int) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if item is None:
            raise LookupError()
        if item["sensitive"]:
            raise briefs.BriefError("protected")
        if active(db, item_id):
            raise ChangeConflict("run_active")
        if item["kind"] != "task" or item["status"] in ("done", "skipped", "cancelled"):
            raise ChangeConflict("invalid_state")
        brief = briefs.get(db, item_id)
        if brief is None or brief["version"] != brief_version:
            raise ChangeConflict("brief_changed")
        if item["version"] != version:
            raise ChangeConflict("stale_version")
        briefs.inputs(db, item, brief)
        _check_executor(db, brief)
        last = db.execute(
            """SELECT v.reason FROM verdicts v JOIN runs r ON r.id=v.run_id
               WHERE v.item_id=? AND v.action='reject' AND r.attempt=(SELECT MAX(attempt) FROM runs WHERE item_id=?)""",
            (item_id, item_id),
        ).fetchone()
        feedback = last["reason"] if last else None
        if feedback and triage.protected(db, feedback):
            raise briefs.BriefError("protected")
        run_id = _queue(db, item_id=item_id, context=item["context_version"], brief_version=brief_version,
                        budget=brief["constraints"], feedback=feedback)
        db.execute("UPDATE items SET status='in_progress', version=version+1, updated_at=? WHERE id=?", (now(), item_id))
        return {"run_id": run_id, "version": version + 1}


def permissions(path: Path, run: dict) -> list[str]:
    with connect(path) as db:
        db.execute("BEGIN")
        brief = briefs.get(db, run["item_id"], run["brief_version"])
        return brief["permissions"] if brief else []


def _decode(row: sqlite3.Row) -> dict:
    return {**row, "budget": json.loads(row["budget"]), "usage": json.loads(row["usage"])}


def _protected(db: sqlite3.Connection, run_id: str) -> bool:
    row = db.execute("""SELECT i.sensitive FROM runs r LEFT JOIN items i ON r.item_id=i.id
                        WHERE r.id=?""", (run_id,)).fetchone()
    if row is None:
        raise LookupError()
    return bool(row["sensitive"])


def get(db: sqlite3.Connection, run_id: str) -> dict:
    row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise LookupError()
    run = _decode(row)
    run["failure"] = failures.classify(row["error_code"]) if row["error_code"] else None
    run["endpoint"] = run["usage"].pop("endpoint", None)
    for internal in ("material_ids", "process", "checkpoint_answers", "resume", "workspace_ready", "workspace_sha"):
        run["usage"].pop(internal, None)
    run["agent"] = None
    code_change = run["usage"].pop("code_change", None)
    if run["purpose"] == "delegate" and not run["endpoint"]:
        # 用户可以在运行期间修改委托单，执行方式始终取本次运行绑定的版本。
        brief_row = db.execute("SELECT permissions FROM briefs WHERE item_id=? AND version=?",
                               (run["item_id"], run["brief_version"])).fetchone()
        permissions = json.loads(brief_row["permissions"]) if brief_row else []
        run["agent"] = agent_cli.agent_name(permissions)
        if permissions == ["model"] and run["state"] in ACTIVE:
            run["endpoint"] = models.delegate_endpoint(db)
    run["checks"] = []
    run["open_questions"] = []
    run["last_event_seq"] = 0
    run["panel_warning_seq"] = None
    if run["item_id"] and _protected(db, run_id):
        run.update(summary=None, feedback=None, artifacts=[])
        return run
    run["last_event_seq"] = db.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM run_events WHERE run_id=?", (run_id,),
    ).fetchone()[0]
    if run["agent"]:
        run["panel_warning_seq"] = db.execute(
            """SELECT MAX(seq) FROM run_events WHERE run_id=? AND type='denied'
               AND json_extract(payload, '$.message') LIKE '%澄台%'""", (run_id,),
        ).fetchone()[0]
    if code_change:
        run["code_change"] = code_change
    submitted = db.execute("SELECT payload FROM run_events WHERE run_id=? AND type='artifact' ORDER BY seq DESC LIMIT 1",
                           (run_id,)).fetchone()
    if submitted:
        result = json.loads(submitted["payload"])
        run["checks"] = result["checks"]
        run["open_questions"] = result["open_questions"]
    else:
        checkpoint = db.execute(
            "SELECT payload FROM run_events WHERE run_id=? AND type='checkpoint' ORDER BY seq DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        if checkpoint:
            run["open_questions"] = json.loads(checkpoint["payload"]).get("open_questions", [])
    run["artifacts"] = [dict(a) for a in db.execute(
        "SELECT id, name, version, kind, path, sha256 FROM artifacts WHERE run_id=? ORDER BY rowid", (run_id,),
    )]
    return run


def claim(path: Path, purpose: str) -> dict | None:
    with connect(path) as db:
        # 空队列轮询不占用写锁。
        if not db.execute("SELECT 1 FROM runs WHERE purpose=? AND state='queued' LIMIT 1", (purpose,)).fetchone():
            return None
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """UPDATE runs SET state='running', started_at=? WHERE id=(
                   SELECT id FROM runs WHERE purpose=? AND state='queued' ORDER BY created_at, rowid LIMIT 1
               ) AND state='queued' RETURNING *""", (now(), purpose),
        ).fetchone()
        return _decode(row) if row else None


def finish(db: sqlite3.Connection, run_id: str, state: str, code: str | None = None, summary: str | None = None) -> bool:
    row = db.execute(
        """UPDATE runs SET state=?, finished_at=?, error_code=?, summary=? WHERE id=?
           AND state IN ('queued','running','waiting_human') RETURNING item_id""",
        (state, now(), code, summary, run_id),
    ).fetchone()
    if row is None:
        return False
    if row["item_id"]:
        status = "review" if state == "succeeded" else "rejected"
        db.execute("UPDATE items SET status=?, version=version+1, updated_at=? WHERE id=?",
                   (status, now(), row["item_id"]))
    return True


def cancel(path: Path, run_id: str) -> tuple[dict, bool]:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise LookupError()
        previous = row["state"]
        finish(db, run_id, "cancelled")
        # 正在执行的运行由适配器线程在终止进程树、结算时长后写小结；排队或等待回答时才由程序立即补写。
        return get(db, run_id), previous in ("queued", "waiting_human")


def recover(path: Path) -> None:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT id, usage FROM runs WHERE state='running'").fetchall()
    from chengtai import code_tasks, local_agent

    for row in rows:
        try:
            local_agent.terminate_stale(json.loads(row["usage"]))
        except OSError:
            pass
    code_tasks.recover(path)
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        for row in rows:
            finish(db, row["id"], "interrupted", "interrupted")


def triage_target(db: sqlite3.Connection, message_id: str, version: int) -> sqlite3.Row | None:
    row = db.execute(
        """SELECT * FROM messages WHERE id=? AND version=? AND reason='unmatched' AND origin IS NOT 'user'
           AND direction='in' AND bulk=0""", (message_id, version),
    ).fetchone()
    if row is None:
        return None
    current = settings.get(db)
    policy = settings.policy_for(current, learned.message_scope(row))
    if triage.protected_fields(current["sensitive_keywords"], (row["content"], row["sender"], row["chat_name"]),
                               bool(row["sensitive"]) or policy == "sensitive"):
        items.strengthen_protection(db, row["id"])
        return None
    if policy == "collect_only":
        db.execute("UPDATE messages SET category='info', reason='policy', origin='rule', version=version+1 WHERE id=?",
                   (row["id"],))
        return None
    return row


def _triage_target(db: sqlite3.Connection, run: dict) -> sqlite3.Row | None:
    if not db.execute("SELECT 1 FROM runs WHERE id=? AND state='running'", (run["id"],)).fetchone():
        return None
    row = triage_target(db, run["message_id"], run["context_version"])
    if row is None:
        finish(db, run["id"], "cancelled")
    return row


def apply_triage(db, path, row, result):
    local = triage.classify(row["content"], learned.message_scope(row), learned.load_rules(db, path))
    if local.reason != "unmatched":
        result = local
    db.execute(
        """UPDATE messages SET category=?, reason=?, origin=?, matched_term=?, version=version+1
           WHERE id=? AND sensitive=0 AND version=? AND reason='unmatched' AND origin IS NOT 'user'""",
        (result.category, result.reason, result.origin, result.term, row["id"], row["version"]),
    )
    return result


def classify(path: Path, run: dict, model: models.Suggester | None) -> None:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = _triage_target(db, run)
        if row is None:
            return
        db.commit()
        code = None
        try:
            result = models.suggest(db, row, model, run_id=run["id"])
        except models.ModelError as exc:
            code = exc.code
            result = triage.Decision(reason="model_unavailable")
        db.execute("BEGIN IMMEDIATE")
        if _triage_target(db, run) is None:
            return
        if result is None:
            finish(db, run["id"], "cancelled")
            return
        result = apply_triage(db, path, row, result)
        if result.reason == "model_unavailable":
            finish(db, run["id"], "failed", code if code is not None else result.reason)
        else:
            finish(db, run["id"], "succeeded")


def delegate_target(db: sqlite3.Connection, run: dict) -> tuple[sqlite3.Row, dict, list[dict]]:
    item = db.execute("""SELECT i.* FROM items i JOIN runs r ON i.id=r.item_id
                         WHERE r.id=? AND r.state='running'""", (run["id"],)).fetchone()
    if item is None:
        raise ChangeConflict("invalid_state")
    brief = briefs.get(db, item["id"], run["brief_version"])
    if brief is None:
        raise ChangeConflict("brief_changed")
    return item, brief, briefs.inputs(db, item, brief)


def dispatch(path: Path, run: dict, model: models.Suggester | None, delegate: Delegate) -> None:
    try:
        if run["purpose"] == "triage":
            classify(path, run, model)
            return
        with connect(path) as db:
            db.execute("BEGIN")
            _, brief, _ = delegate_target(db, run)
            if briefs.get(db, run["item_id"])["version"] != brief["version"]:
                raise ChangeConflict("brief_changed")
            _check_executor(db, brief)
        delegate(path, run)
        return
    except (models.ModelError, briefs.BriefError, settings.AgentError) as exc:
        code = exc.code
    except settings.VersionConflict:
        code = "stale_version"
    except ChangeConflict as exc:
        code = str(exc)
    except Exception:
        code = "storage_unavailable"
    fail(path, run["id"], code)


def fail(path: Path, run_id: str, code: str) -> None:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        finish(db, run_id, "failed", code)


class Workers:
    def __init__(self, path: Path, model: models.Suggester | None, delegate: Delegate):
        self.path = path
        self.model = model
        self.delegate = delegate
        self.stop = Event()
        self.signals = {purpose: Event() for purpose in ("triage", "delegate")}
        self.threads = [Thread(target=self._work, args=(purpose,), name=purpose) for purpose in self.signals]

    def start(self) -> None:
        recover(self.path)
        for thread in self.threads:
            thread.start()

    def close(self) -> None:
        self.stop.set()
        for signal in self.signals.values():
            signal.set()
        for thread in self.threads:
            thread.join()

    def _work(self, purpose: str) -> None:
        signal = self.signals[purpose]
        pending_failure = None
        while not self.stop.is_set():
            signal.clear()
            try:
                if pending_failure:
                    fail(self.path, pending_failure, "storage_unavailable")
                    pending_failure = None
                run = claim(self.path, purpose)
                if run:
                    pending_failure = run["id"]
                    dispatch(self.path, run, self.model, self.delegate)
                    pending_failure = None
                    continue
            except sqlite3.Error:
                if self.stop.wait(0.2):
                    return
            signal.wait(0.5)


def _event_file(path: Path, run_id: str, seq: int) -> Path:
    return path.parent / "runs" / run_id / "events" / f"{seq}.json"


def _read_event(row: sqlite3.Row) -> dict:
    return {**row, "payload": json.loads(row["payload"])}


def events(path: Path, run_id: str, after: int, limit: int) -> dict:
    with connect(path) as db:
        db.execute("BEGIN")
        if _protected(db, run_id):
            return {"items": [], "total": 0, "next_cursor": None}
        total = db.execute("SELECT count(*) FROM run_events WHERE run_id=? AND seq>?", (run_id, after)).fetchone()[0]
        rows = db.execute("SELECT * FROM run_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                          (run_id, after, limit)).fetchall()
        return {"items": [_read_event(row) for row in rows], "total": total,
                "next_cursor": str(rows[-1]["seq"]) if total > limit else None}


def event(path: Path, run_id: str, seq: int) -> dict:
    with connect(path) as db:
        db.execute("BEGIN")
        if _protected(db, run_id):
            raise briefs.BriefError("protected")
        row = db.execute("SELECT * FROM run_events WHERE run_id=? AND seq=?", (run_id, seq)).fetchone()
        if row is None:
            raise LookupError()
        result = _read_event(row)
        if row["ref"]:
            data = _event_file(path, run_id, seq).read_text(encoding="utf-8")
            if learned.digest(data) != result["payload"]["sha256"]:
                raise OSError("event_hash")
            result["detail"] = json.loads(data)
        return result


def _record(db: sqlite3.Connection, run: dict, kind: str, payload: dict, ref: str | None = None) -> None:
    db.execute(
        """INSERT INTO run_events (run_id, seq, type, payload, ref, created_at)
           SELECT ?, COALESCE(MAX(seq), 0)+1, ?, ?, ?, ? FROM run_events WHERE run_id=?""",
        (run["id"], kind, json.dumps(payload, ensure_ascii=False), ref, now(), run["id"]),
    )


def context(path: Path, run: dict) -> tuple[dict, dict, list[dict], list[str]]:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        _, brief, messages = delegate_target(db, run)
        endpoint = models.delegate_endpoint(db)
        if endpoint is None:
            raise models.ModelError("model_unconfigured")
        run["usage"]["endpoint"] = endpoint
        db.execute("UPDATE runs SET usage=? WHERE id=?", (json.dumps(run["usage"]), run["id"]))
    return endpoint, brief, messages, learned.writing_preferences(path)


def _check_step(db: sqlite3.Connection, run: dict, fields: object) -> None:
    delegate_target(db, run)
    keywords = settings.get(db)["sensitive_keywords"]
    if triage.protected_fields(keywords, triage.text_fields([run["feedback"], fields])):
        raise briefs.BriefError("protected")


def _record_step(path: Path, run: dict, trace: dict, elapsed: float) -> None:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        _check_step(db, run, trace)
        usage = run["usage"]
        usage["steps"] += 1
        usage["seconds"] += elapsed
        data = trace.get("response")
        reported = data.get("usage") if isinstance(data, dict) else None
        tokens = reported.get("total_tokens") if isinstance(reported, dict) else None
        raw = json.dumps(trace, ensure_ascii=False)
        if type(tokens) is not int or tokens < 0:
            tokens = len(raw)
            usage["estimated"] = True
        usage["tokens"] += tokens
        seq = usage["steps"]
        file = _event_file(path, run["id"], seq)
        file.parent.mkdir(parents=True, exist_ok=True)
        pending = file.with_suffix(".tmp")
        try:
            pending.write_text(raw, encoding="utf-8", newline="")
            pending.replace(file)
            payload = {"sha256": learned.digest(raw), "seconds": elapsed, "tokens": tokens, "error_code": trace.get("error_code")}
            _record(db, run, "model", payload, f"events/{seq}.json")
            db.execute("UPDATE runs SET usage=? WHERE id=?", (json.dumps(usage), run["id"]))
            db.commit()
        except BaseException:
            pending.unlink(missing_ok=True)
            file.unlink(missing_ok=True)
            raise
    budget = run["budget"]
    if ((budget["max_tokens"] is not None and usage["tokens"] > budget["max_tokens"]) or
            (budget["max_minutes"] is not None and usage["seconds"] > budget["max_minutes"] * 60)):
        raise briefs.BriefError("budget_exceeded")


def model_step(path: Path, run: dict, messages: list[dict], functions: list[dict] | None) -> dict:
    endpoint = run["usage"]["endpoint"]
    budget, usage = run["budget"], run["usage"]
    if budget["max_steps"] is not None and usage["steps"] >= budget["max_steps"]:
        raise briefs.BriefError("budget_exceeded")
    timeout = models.TIMEOUT
    if budget["max_minutes"] is not None:
        timeout = min(timeout, budget["max_minutes"] * 60 - usage["seconds"])
        if timeout <= 0:
            raise briefs.BriefError("budget_exceeded")
    if budget["max_tokens"] is not None and usage["tokens"] >= budget["max_tokens"]:
        raise briefs.BriefError("budget_exceeded")
    trace = {}
    started = monotonic()
    with connect(path) as db:
        def verify():
            if settings.get(db)["delegate_endpoint_id"] != endpoint["id"]:
                raise models.ModelError("model_unconfigured")
            _check_step(db, run, messages)

        try:
            return tools.REGISTRY["model"](
                db, endpoint, messages, tools=functions,
                run_id=run["id"], verify=verify, trace=trace, timeout=timeout,
            )
        except models.ModelError as exc:
            trace["error_code"] = exc.code
            if exc.code == "model_timeout" and timeout < models.TIMEOUT and monotonic() - started >= timeout:
                raise briefs.BriefError("budget_exceeded") from exc
            if exc.code == "invalid_output":
                return {}
            raise
        finally:
            if "request" in trace:
                _record_step(path, run, trace, monotonic() - started)


def checks(brief: dict, bodies: dict[str, object], kinds: dict[str, str] | None = None) -> list[dict]:
    results = []
    kinds = kinds or {}
    for criterion in brief["acceptance"]:
        if criterion["type"] != "auto":
            continue
        body = bodies.get(criterion["target"])
        kind = kinds.get(criterion["target"], "text")
        value = criterion["value"]
        if body is None:
            passed, reason = False, "尚未交付"
        elif criterion["check"] == "file_nonempty":
            size = body if isinstance(body, int) else 0
            passed, reason = size > 0, ("文件非空" if size > 0 else "文件为空")
        elif kind == "file" or not isinstance(body, str):
            passed, reason = False, "不是文本交付物"
        elif criterion["check"] == "max_chars":
            passed, reason = len(body) <= value, f"当前 {len(body)} 字，上限 {value} 字"
        else:
            contains = value in body
            passed = contains == (criterion["check"] == "contains")
            reason = f"{'已包含' if contains else '未包含'}「{value}」"
        results.append({"id": criterion["id"], "passed": passed, "reason": reason})
    return results


def _record_output(db, run: dict, usage: dict, characters: int, file_bytes: int) -> bool:
    usage.update(output_chars=characters, file_bytes=file_bytes)
    db.execute("UPDATE runs SET usage=? WHERE id=?", (json.dumps(usage, ensure_ascii=False), run["id"]))
    budget = run["budget"]
    # 旧委托单按合计值限制，保留旧约束。新委托单分别限制文本与文件。
    size = characters if "max_file_bytes" in budget else characters + file_bytes
    if ((budget["max_output_chars"] is not None and size > budget["max_output_chars"]) or
            (budget.get("max_file_bytes") is not None and file_bytes > budget["max_file_bytes"])):
        finish(db, run["id"], "failed", "budget_exceeded")
        return False
    return True


def submit(path: Path, run: dict, final: dict) -> None:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        _check_step(db, run, final)
        brief = briefs.get(db, run["item_id"], run["brief_version"])
        bodies = {a["name"]: a["body"] for a in final["artifacts"]}
        usage = run["usage"]
        if not _record_output(db, run, usage, sum(len(body) for body in bodies.values()), 0):
            return
        for name, body in bodies.items():
            db.execute(
                """INSERT INTO artifacts (id, item_id, run_id, author, kind, name, version, body, sha256,
                                           brief_version, context_version, created_at)
                   SELECT ?, ?, ?, 'agent', 'text', ?, COALESCE(MAX(version),0)+1, ?, ?, ?, ?, ?
                   FROM artifacts WHERE item_id=? AND name=?""",
                (str(uuid4()), run["item_id"], run["id"], name, body, learned.digest(body), run["brief_version"],
                 run["context_version"], now(), run["item_id"], name),
            )
        _record(db, run, "artifact", {"checks": checks(brief, bodies), "open_questions": final["open_questions"],
                                      "self_check": final["self_check"], "waiting_on": final["waiting_on"]})
        finish(db, run["id"], "succeeded", summary=final["summary"])

def record_event(path: Path, run_id: str, kind: str, payload: dict, detail: dict | None = None) -> int:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is None:
            raise LookupError()
        seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM run_events WHERE run_id=?", (run_id,)).fetchone()[0]
        ref = None
        if detail is not None:
            raw = json.dumps(detail, ensure_ascii=False)
            file = _event_file(path, run_id, seq)
            file.parent.mkdir(parents=True, exist_ok=True)
            pending = file.with_suffix(".tmp")
            try:
                pending.write_text(raw, encoding="utf-8", newline="")
                pending.replace(file)
            except BaseException:
                pending.unlink(missing_ok=True)
                raise
            payload = {**payload, "sha256": learned.digest(raw)}
            ref = f"events/{seq}.json"
        db.execute(
            """INSERT INTO run_events (run_id, seq, type, payload, ref, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (run_id, seq, kind, json.dumps(payload, ensure_ascii=False), ref, now()),
        )
        return seq


def update_usage(path: Path, run_id: str, **changes) -> tuple[dict, str]:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT usage, state FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise LookupError()
        usage = json.loads(row["usage"])
        usage.update(changes)
        db.execute("UPDATE runs SET usage=? WHERE id=?", (json.dumps(usage, ensure_ascii=False), run_id))
        return usage, row["state"]


def set_waiting(path: Path, run_id: str, questions: list[str], detail: dict) -> int | None:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT state, usage FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None or row["state"] != "running":
            return None
        seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM run_events WHERE run_id=?", (run_id,)).fetchone()[0]
        raw = json.dumps(detail, ensure_ascii=False)
        file = _event_file(path, run_id, seq)
        file.parent.mkdir(parents=True, exist_ok=True)
        pending = file.with_suffix(".tmp")
        try:
            pending.write_text(raw, encoding="utf-8", newline="")
            pending.replace(file)
        except BaseException:
            pending.unlink(missing_ok=True)
            raise
        payload = {"open_questions": questions, "sha256": learned.digest(raw)}
        db.execute(
            """INSERT INTO run_events (run_id, seq, type, payload, ref, created_at)
               VALUES (?, ?, 'checkpoint', ?, ?, ?)""",
            (run_id, seq, json.dumps(payload, ensure_ascii=False), f"events/{seq}.json", now()),
        )
        usage = json.loads(row["usage"])
        usage["checkpoint"] = {"seq": seq, "questions": questions}
        db.execute("UPDATE runs SET state='waiting_human', usage=? WHERE id=? AND state='running'",
                   (json.dumps(usage, ensure_ascii=False), run_id))
        return seq


def resume(path: Path, run_id: str) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise LookupError()
        if row["purpose"] != "delegate" or row["state"] != "interrupted":
            raise ChangeConflict("invalid_state")
        brief = briefs.get(db, row["item_id"], row["brief_version"])
        if brief is None or not agent_cli.agent_name(brief["permissions"]):
            raise ChangeConflict("invalid_state")
        _check_executor(db, brief)
        usage = json.loads(row["usage"])
        if not usage.get("session_id"):
            raise ChangeConflict("invalid_state")
        usage["resume"] = {"kind": "continue"}
        updated = db.execute(
            """UPDATE runs SET state='queued', error_code=NULL, finished_at=NULL, started_at=NULL, usage=?
               WHERE id=? AND state='interrupted'""",
            (json.dumps(usage, ensure_ascii=False), run_id),
        )
        if not updated.rowcount:
            raise ChangeConflict("invalid_state")
        return get(db, run_id)


def answer_checkpoint(path: Path, run_id: str, seq: int, answer: str) -> tuple[dict, bool]:
    protected = False
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise LookupError()
        usage = json.loads(row["usage"])
        answers = usage.setdefault("checkpoint_answers", {})
        key = str(seq)
        if key in answers:
            result = get(db, run_id)
            result.update(answer=answers[key], recorded=True, seq=seq)
            return result, True
        pending = usage.get("checkpoint", {})
        if row["state"] != "waiting_human" or pending.get("seq") != seq:
            raise ChangeConflict("invalid_state")
        if triage.protected(db, answer):
            finish(db, run_id, "failed", "protected")
            protected = True
        else:
            brief = briefs.get(db, row["item_id"], row["brief_version"])
            if not brief:
                raise ChangeConflict("brief_changed")
            _check_executor(db, brief)
            answers[key] = answer
            usage["resume"] = {"kind": "checkpoint", "seq": seq}
            updated = db.execute("UPDATE runs SET state='queued', usage=? WHERE id=? AND state='waiting_human'",
                                 (json.dumps(usage, ensure_ascii=False), run_id))
            if not updated.rowcount:
                raise ChangeConflict("invalid_state")
            result = get(db, run_id)
            result.update(answer=answer, recorded=False, seq=seq)
            return result, False
    if protected:
        raise briefs.BriefError("protected")
    raise ChangeConflict("invalid_state")

def submit_agent(path: Path, run: dict, final: dict, artifacts: list[dict]) -> None:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        checked = {**final, "artifacts": [
            {"name": a["name"], "kind": a["kind"], **({"body": a["body"]} if a["kind"] == "text" else {"path": a["path"]})}
            for a in artifacts
        ]}
        _check_step(db, run, checked)
        brief = briefs.get(db, run["item_id"], run["brief_version"])
        usage = json.loads(db.execute("SELECT usage FROM runs WHERE id=?", (run["id"],)).fetchone()["usage"])
        characters = sum(len(a["body"]) for a in artifacts if a["kind"] == "text")
        file_bytes = sum(a["size"] for a in artifacts if a["kind"] == "file")
        if not _record_output(db, run, usage, characters, file_bytes):
            return
        values: dict[str, object] = {}
        kinds: dict[str, str] = {}
        for artifact in artifacts:
            kinds[artifact["name"]] = artifact["kind"]
            values[artifact["name"]] = artifact["body"] if artifact["kind"] == "text" else artifact["size"]
        for artifact in artifacts:
            db.execute(
                """INSERT INTO artifacts (id, item_id, run_id, author, kind, name, version, body, path, sha256,
                                           brief_version, context_version, created_at)
                   SELECT ?, ?, ?, 'agent', ?, ?, COALESCE(MAX(version),0)+1, ?, ?, ?, ?, ?, ?
                   FROM artifacts WHERE item_id=? AND name=?""",
                (str(uuid4()), run["item_id"], run["id"], artifact["kind"], artifact["name"],
                 artifact.get("body"), artifact.get("path"), artifact["sha256"],
                 run["brief_version"], run["context_version"], now(), run["item_id"], artifact["name"]),
            )
        _record(db, run, "artifact", {"checks": checks(brief, values, kinds),
                                      "open_questions": final["open_questions"],
                                      "self_check": final["self_check"], "waiting_on": final["waiting_on"]})
        finish(db, run["id"], "succeeded", summary=final["summary"])


def file_path(path: Path, run_id: str, relative: str) -> Path:
    with connect(path) as db:
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is None:
            raise LookupError()
        if _protected(db, run_id):
            raise briefs.BriefError("protected")
    run_dir = (path.parent / "runs" / run_id).resolve()
    candidate = Path(relative)
    if candidate.is_absolute() or candidate.anchor or candidate.drive:
        raise LookupError()
    try:
        resolved = (run_dir / candidate).resolve(strict=True)
    except (OSError, RuntimeError):
        raise LookupError() from None
    if not resolved.is_relative_to(run_dir) or not resolved.is_file():
        raise LookupError()
    return resolved


def add_summary_artifact(path: Path, run: dict, body: str) -> None:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM artifacts WHERE run_id=? AND kind='summary'", (run["id"],)).fetchone():
            return
        db.execute(
            """INSERT INTO artifacts (id, item_id, run_id, author, kind, name, version, body, sha256,
                                       brief_version, context_version, created_at)
               SELECT ?, ?, ?, 'agent', 'summary', '运行小结', COALESCE(MAX(version),0)+1, ?, ?, ?, ?, ?
               FROM artifacts WHERE item_id=? AND name=?""",
            (str(uuid4()), run["item_id"], run["id"], body, learned.digest(body),
             run.get("brief_version"), run["context_version"], now(), run["item_id"], "运行小结"),
        )

