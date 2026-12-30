from hashlib import sha256

from .client import Failure


def _text(value):
    return (value or "").replace("\x00", "").strip()


def _labels(issue):
    return sorted(_text(row["name"]) for row in issue.get("labels", []))


def selected(issue, config):
    if "pull_request" in issue or "/pull/" in issue.get("html_url", ""):
        return False
    if config["scope"] == "assigned":
        return any(user["login"].lower() == config["username"] for user in issue.get("assignees", []))
    if config["scope"] == "label":
        return any(label.casefold() == config["label"].casefold() for label in _labels(issue))
    return True


def _author(row, username):
    user = row.get("user") or {}
    login = _text(user.get("login"))
    return dict(sender=login or None, sender_id=str(user["id"]) if user.get("id") else None,
                bulk=user.get("type") == "Bot" or login.lower().endswith("[bot]"),
                direction="out" if login.lower() == username else "in")


def thread(repo, issue):
    return dict(chat_id=f"{repo}#{issue['number']}", chat_name=_text(issue["title"]), chat_type="group")


def root_id(issue):
    return f"issue:{issue['id']}"


def original(repo, issue, username):
    fields = thread(repo, issue)
    link = f"https://github.com/{repo}/issues/{issue['number']}"
    lines = [fields["chat_name"], link]
    labels = _labels(issue)
    if labels:
        lines.append("标签：" + "、".join(labels))
    lines.extend(["", _text(issue.get("body"))])
    return dict(**fields, **_author(issue, username), external_id=root_id(issue),
                content="\n".join(lines).strip(), msg_time=issue["created_at"])


def comment(repo, issue, row, username):
    return dict(**thread(repo, issue), **_author(row, username), external_id=f"comment:{row['id']}",
                reply_to=root_id(issue), content=_text(row.get("body")) or "（空评论）", msg_time=row["created_at"])


def transition(repo, issue, closed):
    key = str(issue["id"])
    stamp = closed.get(key)
    if issue["state"] == "closed":
        stamp = issue["closed_at"]
        if not stamp or stamp == closed.get(key):
            return None
        closed[key] = stamp
        event, label, when = "closed", "已关闭", stamp
    elif stamp:
        del closed[key]
        event, label, when = "reopened", "已重新打开", issue["updated_at"]
    else:
        return None
    return dict(**thread(repo, issue), sender="GitHub", direction="system", reply_to=root_id(issue),
                external_id=f"{event}:{key}:{stamp}", msg_time=when,
                content=f"GitHub 上的 issue #{issue['number']} {label}。")


def deliver(emit, message, issue, updated):
    content = message["content"]
    if len(content) > 20000:
        suffix = "\n…（内容已截断，可在 GitHub 查看全文）"
        message["content"] = content[:20000 - len(suffix)] + suffix
        # 本地关键词检查无法覆盖原文的截断部分。
        message["sensitive"] = True
    receipt = emit(message)
    if receipt.get("code") == "identity_conflict" and message["direction"] != "system":
        revision = sha256(message["content"].encode()).hexdigest()
        receipt = emit({**message, "reply_to": root_id(issue), "msg_time": updated,
                        "external_id": message["external_id"] + ":edit:" + revision})
    if not receipt.get("id"):
        raise Failure("endpoint_disabled" if receipt.get("code") == "endpoint_disabled" else "source_failed")
