import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from chengtai import git_info
from chengtai.db import connect


# 公共邮箱域名下是互不相关的人，不能按域名归属。
PUBLIC_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "icloud.com",
    "me.com", "proton.me", "protonmail.com", "qq.com", "foxmail.com", "163.com", "126.com", "yeah.net", "sina.com",
    "sina.cn", "sohu.com", "aliyun.com", "139.com", "189.cn", "wo.cn",
}
CLOSED = ("done", "skipped", "cancelled")
SCAN_LIMIT = 200


class ProjectError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _directory(value: str) -> Path:
    if not value.strip() or "\x00" in value:
        raise ProjectError("project_path_invalid")
    path = Path(value.strip().strip('"'))
    try:
        if not path.is_absolute() or not path.is_dir():
            raise ProjectError("project_path_invalid")
        return path.resolve()
    except OSError:
        raise ProjectError("project_path_invalid") from None


def _same_path(value: str) -> str:
    return os.path.normcase(os.path.normpath(value))


def _text(value: str | None) -> str | None:
    if value is not None and "\x00" in value:
        raise ValueError("invalid_project")
    return (value or "").strip() or None


def _aliases(values: list[str]) -> list[str]:
    aliases = list(dict.fromkeys(alias.strip() for alias in values if alias.strip()))
    if any(not 2 <= len(alias) <= 32 or "\x00" in alias for alias in aliases):
        raise ProjectError("project_alias_invalid")
    return aliases


def _view(db, row) -> dict:
    path = Path(row["path"])
    remotes = db.execute("SELECT remote, is_default FROM project_remotes WHERE project_id=? ORDER BY rowid", (row["id"],))
    bindings = db.execute(
        "SELECT id, kind, source, label FROM project_bindings WHERE project_id=? ORDER BY created_at, id", (row["id"],))
    return {
        **row, "aliases": json.loads(row["aliases"]), "enabled": bool(row["enabled"]),
        "available": path.is_dir(), "git": git_info.is_repository(path),
        "remotes": [{"remote": r["remote"], "is_default": bool(r["is_default"])} for r in remotes],
        "bindings": [dict(binding) for binding in bindings],
    }


def _get(db, project_id: str):
    row = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if row is None:
        raise LookupError()
    return row


def list_projects(path: Path) -> list[dict]:
    with connect(path) as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT * FROM projects ORDER BY enabled DESC, name COLLATE NOCASE, id").fetchall()
        return [_view(db, row) for row in rows]


def summary(path: Path) -> dict:
    """侧栏和今日页用的项目概况，只有名称和数量。"""
    with connect(path) as db:
        db.execute("BEGIN")
        rows = db.execute(
            """SELECT p.id, p.name, COUNT(i.id) AS open, COALESCE(SUM(i.status='review'), 0) AS review,
                      COALESCE(SUM(julianday(i.due_at) < julianday(?)), 0) AS overdue
               FROM projects p LEFT JOIN items i ON i.project_id=p.id AND i.status NOT IN (?, ?, ?)
               WHERE p.enabled=1 GROUP BY p.id ORDER BY p.name COLLATE NOCASE, p.id""", (_now(), *CLOSED),
        ).fetchall()
        unassigned = db.execute(
            """SELECT COUNT(*) FROM items WHERE project_id IS NULL AND project_origin IS NOT 'user'
               AND status NOT IN (?, ?, ?)""", CLOSED).fetchone()[0]
    return {"projects": [dict(row) for row in rows], "unassigned": unassigned if rows else 0}


def scan(path: Path, value: str) -> dict:
    """列出目录本身和下一级里的 Git 仓库，只读取，不登记。"""
    parent = _directory(value)
    try:
        children = sorted((entry for entry in parent.iterdir() if entry.is_dir()), key=lambda entry: entry.name.lower())
    except OSError:
        raise ProjectError("project_path_invalid") from None
    found = []
    for entry in [parent, *children]:
        try:
            if git_info.is_repository(entry):
                found.append(entry)
        except OSError:
            continue

    def remotes(entry: Path) -> list[str]:
        try:
            return git_info.remotes(entry)
        except git_info.GitError:
            return []

    with ThreadPoolExecutor(8) as pool:
        details = list(pool.map(remotes, found[:SCAN_LIMIT]))
    with connect(path) as db:
        added = {_same_path(row["path"]) for row in db.execute("SELECT path FROM projects")}
    return {
        "repositories": [{"path": str(entry), "name": entry.name, "remotes": detail,
                          "added": _same_path(str(entry)) in added} for entry, detail in zip(found, details)],
        "omitted": max(0, len(found) - SCAN_LIMIT),
    }


def _save_remotes(db, project_id: str, remotes: list[str], primary: bool) -> None:
    previous = {row["remote"]: bool(row["is_default"]) for row in db.execute(
        "SELECT remote, is_default FROM project_remotes WHERE project_id=?", (project_id,))}
    db.execute("DELETE FROM project_remotes WHERE project_id=?", (project_id,))
    for remote in remotes:
        if primary:
            db.execute("UPDATE project_remotes SET is_default=0 WHERE remote=?", (remote,))
        taken = db.execute("SELECT 1 FROM project_remotes WHERE remote=? AND is_default=1", (remote,)).fetchone()
        db.execute("INSERT INTO project_remotes (project_id, remote, is_default) VALUES (?, ?, ?)",
                   (project_id, remote, primary or previous.get(remote, False) or not taken))


def _promote_remotes(db, remotes: list[str]) -> None:
    # 默认目录被移除后，同一仓库的另一份接替，避免仓库没有默认目录。
    for remote in remotes:
        if not db.execute("SELECT 1 FROM project_remotes WHERE remote=? AND is_default=1", (remote,)).fetchone():
            db.execute("""UPDATE project_remotes SET is_default=1 WHERE rowid=
                          (SELECT rowid FROM project_remotes WHERE remote=? ORDER BY rowid LIMIT 1)""", (remote,))


def _read_repository(path: Path) -> tuple[list[str], str | None]:
    try:
        return git_info.remotes(path), git_info.default_branch(path)
    except git_info.GitError:
        raise ProjectError("project_git_failed") from None


def add(path: Path, value: str) -> dict:
    directory = _directory(value)
    remotes, branch = _read_repository(directory) if git_info.is_repository(directory) else ([], None)
    now = _now()
    project_id = str(uuid4())
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if any(_same_path(row["path"]) == _same_path(str(directory)) for row in db.execute("SELECT path FROM projects")):
            raise ProjectError("project_exists")
        db.execute(
            """INSERT INTO projects (id, name, path, aliases, default_branch, created_at, updated_at)
               VALUES (?, ?, ?, '[]', ?, ?, ?)""",
            (project_id, directory.name or str(directory), str(directory), branch, now, now),
        )
        _save_remotes(db, project_id, remotes, False)
        reassign(db)
        return _view(db, _get(db, project_id))


def update(path: Path, project_id: str, *, version: int, name: str, aliases: list[str], default_branch: str | None,
           setup_command: str | None, test_command: str | None, enabled: bool, primary: bool = False) -> dict:
    name = _text(name)
    if name is None or len(name) > 60:
        raise ValueError("invalid_project")
    aliases = _aliases(aliases)
    with connect(path) as db:
        directory = Path(_get(db, project_id)["path"])
    # 目录暂时不可用时仍可改名或停用，仓库地址保留上次读到的。
    remotes = _read_repository(directory)[0] if git_info.is_repository(directory) else None
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if _get(db, project_id)["version"] != version:
            raise ProjectError("stale_version")
        db.execute(
            """UPDATE projects SET name=?, aliases=?, default_branch=?, setup_command=?, test_command=?, enabled=?,
               version=version+1, updated_at=? WHERE id=?""",
            (name, json.dumps(aliases, ensure_ascii=False), _text(default_branch), _text(setup_command),
             _text(test_command), enabled, _now(), project_id),
        )
        previous = [row["remote"] for row in db.execute(
            "SELECT remote FROM project_remotes WHERE project_id=? ORDER BY rowid", (project_id,))]
        _save_remotes(db, project_id, previous if remotes is None else remotes, primary)
        _promote_remotes(db, previous)
        reassign(db)
        return _view(db, _get(db, project_id))


def remove(path: Path, project_id: str) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        _get(db, project_id)
        if db.execute("SELECT 1 FROM items WHERE project_id=? AND (project_origin='user' OR status IN (?, ?, ?))",
                      (project_id, *CLOSED)).fetchone():
            raise ProjectError("project_in_use")
        remotes = [row["remote"] for row in db.execute(
            "SELECT remote FROM project_remotes WHERE project_id=?", (project_id,))]
        for table in ("project_remotes", "project_bindings"):
            db.execute(f"DELETE FROM {table} WHERE project_id=?", (project_id,))
        db.execute("DELETE FROM projects WHERE id=?", (project_id,))
        _promote_remotes(db, remotes)
        reassign(db)
    return {"id": project_id}


def remove_binding(path: Path, binding_id: str) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("DELETE FROM project_bindings WHERE id=?", (binding_id,)).rowcount:
            raise LookupError()
        reassign(db)
    return {"id": binding_id}


def _links(text: str, remote: str) -> bool:
    # 仓库名必须完整一致，order 不能命中 order-api，也不能命中其他网址里的一段路径。
    pattern = (r"(?:(?<![a-z0-9_./@:-])|(?<=//)|(?<=//www\.)|(?<=@))" + re.escape(remote)
               + r"(?:\.git)?(?![a-z0-9_-]|\.[a-z0-9_])")
    return re.search(pattern, text) is not None


def _named(text: str, name: str) -> bool:
    name = name.lower()
    if len(name) < 2:
        return False
    if name.isascii():
        return re.search(r"(?<![a-z0-9_])" + re.escape(name) + r"(?![a-z0-9_])", text) is not None
    return name in text


def _domain(sender_id: str | None) -> str | None:
    match = re.fullmatch(r"[^@\s]+@([^@\s]+\.[^@\s]+)", sender_id or "")
    return match[1].lower() if match else None


def _identities(message) -> list[dict]:
    """这条来信可以用来记住项目的线索。"""
    if message["direction"] != "in":
        return []
    sender = (message["sender_id"] or message["sender"] or "").strip()
    domain = _domain(message["sender_id"])
    found = []
    if sender:
        found.append({"kind": "sender", "value": sender.lower(), "label": (message["sender"] or sender).strip()})
    if domain and domain not in PUBLIC_DOMAINS:
        found.append({"kind": "domain", "value": domain, "label": domain})
    return found


def _messages(db, item_id: str) -> list:
    return db.execute(
        """SELECT m.source, m.account_id, m.chat_id, m.chat_name, m.content, m.sender, m.sender_id, m.direction
           FROM item_messages im JOIN messages m ON m.id=im.message_id WHERE im.item_id=?
           ORDER BY im.role='primary' DESC, m.msg_time, m.id""", (item_id,)).fetchall()


def linked_issue(db, item_id: str):
    return db.execute(
        """SELECT m.id, m.chat_id, m.chat_name, m.account_id FROM messages m
           JOIN item_messages im ON im.message_id=m.id WHERE im.item_id=? AND m.source='github'
           AND m.external_id LIKE 'issue:%' AND m.bulk=0 AND m.sensitive=0
           ORDER BY m.received_at DESC, m.rowid DESC LIMIT 1""", (item_id,),
    ).fetchone()


def match(db, item) -> tuple[bool, list[dict]]:
    """按线索强弱依次匹配，命中即停。返回能否自动归属，以及候选项目和依据。"""
    projects = {row["id"]: row for row in db.execute("SELECT id, name, aliases FROM projects WHERE enabled=1")}
    if not projects:
        return False, []
    messages = _messages(db, item["id"])

    # 优先使用来源给出的仓库，避免把正文中提到的其他项目当成报错项目。
    found = {}
    for message in messages:
        if message["source"] == "github":
            remote = "github.com/" + message["chat_id"].split("#", 1)[0].lower()
            matches = db.execute("""SELECT r.project_id, r.is_default FROM project_remotes r
                                    JOIN projects p ON p.id=r.project_id WHERE r.remote=? AND p.enabled=1""",
                                 (remote,)).fetchall()
            for match in [row for row in matches if row["is_default"]] or matches:
                found[match["project_id"]] = "来自仓库：" + remote
    if found:
        return len(found) == 1, [{"id": key, "name": projects[key]["name"], "basis": basis}
                                 for key, basis in found.items()]

    # 手动粘贴的消息可能共用一个会话标识，不能据此推断是同一件事。
    for message in messages:
        if message["source"] == "manual":
            continue
        for row in db.execute(
            """SELECT DISTINCT i.project_id FROM messages m JOIN item_messages im ON im.message_id=m.id
               JOIN items i ON i.id=im.item_id WHERE m.source=? AND m.account_id=? AND m.chat_id=?
               AND i.id<>? AND i.project_origin='user' AND i.project_id IS NOT NULL""",
            (message["source"], message["account_id"], message["chat_id"], item["id"]),
        ):
            found[row["project_id"]] = "同一会话已归到这个项目"

    text = "\n".join([item["title"], item["note"] or "",
                      *(value for m in messages for value in (m["chat_name"] or "", m["content"]))]).lower()
    # SSH 写法 git@host:owner/repo 换成与登记地址一致的形式。
    text = re.sub(r"@([a-z0-9.-]+):(?!\d+/)", r"@\1/", text)
    if not found.keys() & projects.keys():
        linked = {}
        for row in db.execute("SELECT project_id, remote, is_default FROM project_remotes ORDER BY rowid"):
            if row["project_id"] in projects and _links(text, row["remote"]):
                linked.setdefault(row["remote"], []).append(row)
        for remote, rows in linked.items():
            # 同一仓库有多份目录时只取用户指定的默认目录。
            for row in [row for row in rows if row["is_default"]] or rows:
                found[row["project_id"]] = "正文含仓库链接：" + remote

    if not found.keys() & projects.keys():
        for message in messages:
            for clue in _identities(message):
                for row in db.execute("SELECT project_id FROM project_bindings WHERE kind=? AND source=? AND value=?",
                                      (clue["kind"], message["source"], clue["value"])):
                    label = "已记住发件人：" if clue["kind"] == "sender" else "已记住域名："
                    found.setdefault(row["project_id"], label + clue["label"])

    certain = found.keys() & projects.keys()
    if not certain:
        for project_id, project in projects.items():
            alias = next((name for name in [project["name"], *json.loads(project["aliases"])] if _named(text, name)), None)
            if alias:
                found[project_id] = "命中名称：" + alias
    candidates = [{"id": key, "name": projects[key]["name"], "basis": basis}
                  for key, basis in found.items() if key in projects]
    return len(certain) == 1, candidates


def assign(db, item_id: str) -> None:
    """重新判断一个事项的项目。用户选过的、或因合并而待选的不改动。"""
    item = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if item["project_origin"] in ("user", "conflict") or item["status"] in CLOSED:
        return
    certain, candidates = match(db, item)
    project_id, basis = (candidates[0]["id"], candidates[0]["basis"]) if certain else (None, None)
    if (project_id, basis) != (item["project_id"], item["project_basis"]):
        db.execute("UPDATE items SET project_id=?, project_origin=?, project_basis=? WHERE id=?",
                   (project_id, "auto" if certain else None, basis, item_id))


def reassign(db) -> None:
    for row in db.execute("SELECT id FROM items WHERE status NOT IN (?, ?, ?)", CLOSED).fetchall():
        assign(db, row["id"])


def choose(db, item, project_id: str | None, remember: str | None) -> None:
    """用户选定项目。项目为空表示不属于任何已登记项目。"""
    if project_id is not None and not _get(db, project_id)["enabled"]:
        raise ProjectError("project_disabled")
    if remember is not None:
        message = next(iter(_messages(db, item["id"])), None)
        clue = next((clue for clue in _identities(message) if clue["kind"] == remember), None) if message else None
        if project_id is None or clue is None:
            raise ValueError("invalid_project")
        db.execute(
            """INSERT INTO project_bindings (id, project_id, kind, source, value, label, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
            (str(uuid4()), project_id, clue["kind"], message["source"], clue["value"], clue["label"], _now()),
        )
    db.execute("""UPDATE items SET project_id=?, project_origin='user', project_basis='由你选定', touched=1,
                  version=version+1, updated_at=? WHERE id=?""", (project_id, _now(), item["id"]))
    reassign(db)


def merge(db, item_id: str, previous) -> None:
    """合并两个事项时，项目不同就交给用户重新选。"""
    item = db.execute("SELECT project_id FROM items WHERE id=?", (item_id,)).fetchone()
    if item["project_id"] and previous["project_id"] and item["project_id"] != previous["project_id"]:
        db.execute("UPDATE items SET project_id=NULL, project_origin='conflict', project_basis=NULL WHERE id=?", (item_id,))


def describe(db, item) -> dict:
    """事项详情里的项目信息：当前归属、候选，以及可以记住的线索。"""
    current = None
    if item["project_id"]:
        row = _get(db, item["project_id"])
        folder = Path(row["path"])
        current = {"id": row["id"], "name": row["name"], "path": row["path"], "available": folder.is_dir(),
                   "version": row["version"], "git": bool(row["enabled"]) and git_info.is_repository(folder),
                   "default_branch": row["default_branch"]}
    first = next(iter(_messages(db, item["id"])), None)
    return {
        "registered": db.execute("SELECT 1 FROM projects WHERE enabled=1").fetchone() is not None,
        "current": current, "origin": item["project_origin"], "basis": item["project_basis"],
        "candidates": [] if item["project_origin"] == "user" or current else match(db, item)[1],
        "remember": [{key: clue[key] for key in ("kind", "label")} for clue in _identities(first)] if first else [],
    }
