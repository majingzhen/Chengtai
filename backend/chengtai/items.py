import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from chengtai import learned, projects, settings, triage
from chengtai.db import connect


class ChangeConflict(Exception):
    pass


def linked_item(db: sqlite3.Connection, message_id: str) -> sqlite3.Row | None:
    return db.execute(
        """SELECT i.*, im.role FROM items i JOIN item_messages im ON im.item_id=i.id
           WHERE im.message_id=?""", (message_id,),
    ).fetchone()


def ensure_todo(db: sqlite3.Connection, message_id: str, content: str, sensitive: bool,
                *, origin: str = "auto") -> str:
    item = linked_item(db, message_id)
    if item is not None:
        if item["origin"] == "auto" and item["status"] == "skipped" and item["skip_reason"] == "reclassified":
            db.execute(
                "UPDATE items SET status='pending', skip_reason=NULL, version=version+1, updated_at=? WHERE id=?",
                (datetime.now(timezone.utc).isoformat(), item["id"]),
            )
        return item["id"]
    item_id = str(uuid4())
    title = content.strip().splitlines()[0][:60]
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        """INSERT INTO items (id, title, kind, status, origin, touched, sensitive, context_version, created_at, updated_at)
           SELECT ?, ?, 'todo', 'pending', ?, ?, ?, material, ?, ? FROM messages WHERE id=?""",
        (item_id, title, origin, origin == "user", sensitive, now, now, message_id),
    )
    db.execute(
        """INSERT INTO item_messages (item_id, message_id, role, linked_by, created_at)
           VALUES (?, ?, 'primary', ?, ?)""",
        (item_id, message_id, origin, now),
    )
    projects.assign(db, item_id)
    # 首次轮询可能已经同时收到问题、评论和状态事件。补齐建事项前到达的同一问题的消息。
    thread = db.execute("SELECT account_id, chat_id FROM messages WHERE id=? AND source='github'", (message_id,)).fetchone()
    if thread:
        replies = db.execute(
            """SELECT id FROM messages m WHERE source='github' AND account_id=? AND chat_id=? AND bulk=0
               AND NOT EXISTS (SELECT 1 FROM item_messages im WHERE im.message_id=m.id)
               ORDER BY received_at, rowid""", (thread["account_id"], thread["chat_id"]),
        ).fetchall()
        for reply in replies:
            attach(db, item_id, reply["id"], "auto")
    return item_id


def strengthen_protection(db: sqlite3.Connection, message_id: str) -> None:
    item = linked_item(db, message_id)
    if item is None:
        _protect_message(db, message_id)
        return
    db.execute(
        "UPDATE items SET sensitive=1, version=version+1, updated_at=? WHERE id=? AND sensitive=0",
        (datetime.now(timezone.utc).isoformat(), item["id"]),
    )
    protect_messages(db, item["id"])


def _protect_message(db: sqlite3.Connection, message_id: str) -> None:
    _cancel_triage(db, message_id)
    db.execute("UPDATE messages SET sensitive=1, version=version+1 WHERE id=? AND sensitive=0", (message_id,))
    learned.clear_pending(db, message_id)


def _cancel_triage(db: sqlite3.Connection, message_id: str) -> None:
    db.execute("""UPDATE runs SET state='cancelled', finished_at=? WHERE message_id=?
                  AND state IN ('queued','running')""", (datetime.now(timezone.utc).isoformat(), message_id))


def protect_messages(db: sqlite3.Connection, item_id: str) -> None:
    cancelled = db.execute(
        """UPDATE runs SET state='cancelled', error_code='protected', finished_at=? WHERE item_id=?
           AND state IN ('queued','running','waiting_human')""", (datetime.now(timezone.utc).isoformat(), item_id),
    )
    if cancelled.rowcount:
        db.execute("UPDATE items SET status='rejected' WHERE id=?", (item_id,))
    else:
        db.execute("UPDATE items SET status='rejected' WHERE id=? AND status='review'", (item_id,))
    for row in db.execute("SELECT message_id FROM item_messages WHERE item_id=?", (item_id,)):
        _protect_message(db, row["message_id"])
    learned.clear_pending_artifacts(db, item_id)


def _touch_context(db: sqlite3.Connection, item_id: str, material: bool) -> dict:
    row = db.execute(
        """UPDATE items SET context_version=context_version+?, version=version+1, updated_at=?
           WHERE id=? RETURNING id, version, context_version""",
        (int(material), datetime.now(timezone.utc).isoformat(), item_id),
    ).fetchone()
    return dict(row)


def _wake(db: sqlite3.Connection, item_id: str, message: sqlite3.Row, material: bool) -> None:
    if not material:
        db.execute("UPDATE items SET woke_message_id=NULL WHERE id=? AND woke_message_id=?", (item_id, message["id"]))
        return
    db.execute(
        """UPDATE items SET woke_message_id=:id WHERE id=:item_id AND waiting_since IS NOT NULL
           AND EXISTS (SELECT 1 FROM item_messages WHERE item_id=:item_id AND message_id=:id
                       AND created_at>=items.waiting_since)
           AND CASE WHEN waiting_who_id IS NOT NULL AND :sender_id IS NOT NULL THEN waiting_who_id=:sender_id
                    ELSE waiting_who=trim(:sender) END""", {**message, "item_id": item_id},
    )


def attach(db: sqlite3.Connection, item_id: str, message_id: str, linked_by: str) -> dict:
    message = db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
    if message is None:
        raise LookupError()
    db.execute(
        """INSERT INTO item_messages (item_id, message_id, role, linked_by, created_at)
           VALUES (?, ?, 'related', ?, ?)""",
        (item_id, message_id, linked_by, datetime.now(timezone.utc).isoformat()),
    )
    if message["sensitive"] or db.execute("SELECT sensitive FROM items WHERE id=?", (item_id,)).fetchone()[0]:
        db.execute("UPDATE items SET sensitive=1 WHERE id=?", (item_id,))
        protect_messages(db, item_id)
    _wake(db, item_id, message, message["material"])
    if message["material"]:
        # 已完成的事项又收到实质来信，记下来提醒用户决定是否重新打开。
        db.execute("UPDATE items SET woke_message_id=? WHERE id=? AND status='done'", (message_id, item_id))
    projects.assign(db, item_id)
    return _touch_context(db, item_id, message["material"])


def _link_target(db: sqlite3.Connection, item_id: str, version: int) -> None:
    item = db.execute("SELECT status, version FROM items WHERE id=?", (item_id,)).fetchone()
    if item is None:
        raise LookupError()
    if item["version"] != version:
        raise ChangeConflict("stale_version")
    if item["status"] in ("done", "skipped", "cancelled"):
        raise ChangeConflict("invalid_state")


def link(path: Path, item_id: str, message_id: str, version: int, confirm_merge: bool = False) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        previous = linked_item(db, message_id)
        if previous and previous["id"] == item_id:
            return {key: previous[key] for key in ("id", "version", "context_version")}
        _link_target(db, item_id, version)
        if previous:
            if previous["kind"] != "todo" or previous["status"] not in ("pending", "in_progress"):
                raise ChangeConflict("invalid_state")
            if previous["role"] != "primary" or db.execute(
                "SELECT 1 FROM item_messages WHERE item_id=? AND message_id<>?", (previous["id"], message_id),
            ).fetchone():
                raise ChangeConflict("invalid_state")
            if not confirm_merge:
                raise ChangeConflict("confirm_merge")
            db.execute("DELETE FROM item_messages WHERE message_id=?", (message_id,))
            db.execute("UPDATE items SET status='skipped', skip_reason='merged', woke_message_id=NULL WHERE id=?",
                       (previous["id"],))
            projects.merge(db, item_id, previous)
            material = db.execute("SELECT material FROM messages WHERE id=?", (message_id,)).fetchone()[0]
            _touch_context(db, previous["id"], material)
        return attach(db, item_id, message_id, "user")


def unlink(path: Path, item_id: str, message_id: str, version: int) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        _link_target(db, item_id, version)
        item = linked_item(db, message_id)
        if not item or item["id"] != item_id:
            raise LookupError()
        if item["role"] == "primary":
            raise ChangeConflict("invalid_state")
        db.execute("DELETE FROM item_messages WHERE message_id=?", (message_id,))
        message = db.execute("SELECT id, material FROM messages WHERE id=?", (message_id,)).fetchone()
        _wake(db, item_id, message, False)
        projects.assign(db, item_id)
        return _touch_context(db, item_id, message["material"])


def _deadline(value: str | None) -> str | None:
    if value is None:
        return None
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("invalid_due_at")
    try:
        return timestamp.astimezone(timezone.utc).isoformat()
    except OverflowError as exc:
        raise ValueError("invalid_due_at") from exc


def _sensitive(db: sqlite3.Connection, title: str, note: str | None, marked: bool) -> bool:
    if not title or not title.strip() or "\x00" in title or marked is None:
        raise ValueError("invalid_item")
    if note is not None and "\x00" in note:
        raise ValueError("invalid_item")
    return triage.protected(db, title, marked) or (note is not None and triage.protected(db, note))


def create(path: Path, item_id: str, *, kind: str, title: str, note: str | None,
           due_at: str | None, sensitive: bool, priority: str = "medium") -> tuple[dict, bool]:
    if priority not in ("high", "medium", "low"):
        raise ValueError("invalid_item")
    due_at = _deadline(due_at)
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        sensitive = _sensitive(db, title, note, sensitive)
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        existing = db.execute(
            "SELECT origin, kind, title, note, due_at, sensitive, priority, version FROM items WHERE id=?", (item_id,),
        ).fetchone()
        if existing is not None:
            if tuple(existing) != ("user", kind, title, note, due_at, sensitive, priority, 1):
                raise ChangeConflict("identity_conflict")
            return {"id": item_id, "version": 1}, True
        db.execute(
            """INSERT INTO items (id, kind, title, note, due_at, sensitive, origin, status, touched,
                                  context_version, created_at, updated_at, priority)
               VALUES (?, ?, ?, ?, ?, ?, 'user', 'pending', 1, 0, ?, ?, ?)""",
            (item_id, kind, title, note, due_at, sensitive, now, now, priority),
        )
        projects.assign(db, item_id)
    return {"id": item_id, "version": 1}, False


def _promote(db: sqlite3.Connection, item_id: str) -> None:
    updated = db.execute(
        """UPDATE items SET kind='task', touched=1, version=version+1, updated_at=?
           WHERE id=? AND kind='todo' AND status IN ('pending','in_progress')""",
        (datetime.now(timezone.utc).isoformat(), item_id),
    )
    if not updated.rowcount:
        raise ChangeConflict("invalid_state")


def _edit(db: sqlite3.Connection, item: sqlite3.Row, fields: dict) -> None:
    if not fields:
        raise ValueError("invalid_item")
    title = fields.get("title", item["title"])
    note = fields.get("note", item["note"])
    due_at = _deadline(fields["due_at"]) if "due_at" in fields else item["due_at"]
    marked = fields.get("sensitive", False)
    sensitive = _sensitive(db, title, note, marked) or bool(item["sensitive"])
    priority = fields.get("priority", item["priority"])
    if priority not in ("high", "medium", "low"):
        raise ValueError("invalid_item")
    db.execute(
        """UPDATE items SET title=?, note=?, due_at=?, priority=?, sensitive=?, touched=1, updated_at=?,
           version=version+1 WHERE id=?""",
        (title, note, due_at, priority, sensitive, datetime.now(timezone.utc).isoformat(), item["id"]),
    )
    projects.assign(db, item["id"])
    if sensitive and not item["sensitive"]:
        protect_messages(db, item["id"])


def set_waiting(db: sqlite3.Connection, item: sqlite3.Row, stop: bool, fields: dict) -> None:
    now = datetime.now(timezone.utc).isoformat()
    who = identity = what = since = None
    sensitive = bool(item["sensitive"])
    if not stop:
        if not fields and item["waiting_since"]:
            fields = {name: item[name] for name in ("waiting_who", "waiting_who_id", "waiting_what")}
        if any(value and "\x00" in value for value in fields.values()):
            raise ValueError("invalid_wait")
        who = (fields.get("waiting_who") or "").strip()
        if not who:
            raise ValueError("invalid_wait")
        identity = (fields.get("waiting_who_id") or "").strip() or None
        what = (fields.get("waiting_what") or "").strip() or None
        since = now
        sensitive = sensitive or _sensitive(db, who, what, False)
    db.execute(
        """UPDATE items SET waiting_who=?, waiting_who_id=?, waiting_what=?, waiting_since=?, woke_message_id=NULL,
           version=version+1, touched=1, updated_at=?, sensitive=? WHERE id=?""",
        (who, identity, what, since, now, sensitive, item["id"]),
    )
    if sensitive and not item["sensitive"]:
        protect_messages(db, item["id"])


def original_message(db: sqlite3.Connection, item_id: str) -> sqlite3.Row | None:
    return db.execute(
        """SELECT m.* FROM messages m JOIN item_messages im ON im.message_id=m.id
           WHERE im.item_id=? ORDER BY im.role='primary' DESC, m.msg_time, m.id LIMIT 1""", (item_id,),
    ).fetchone()


def _learn_classification(db: sqlite3.Connection, message: sqlite3.Row | None, subject_id: str, kind: str,
                          category: str, *, learn: str = "once", term: str = "", scope: str = "chat",
                          policy: str | None = None, confirm_exact: bool = False) -> None:
    subject = "item" if kind == "skip" else "message"
    if message and message["sensitive"]:
        learned.record(db, subject, subject_id, kind, [])
        return
    if learn == "policy":
        if not message or not policy:
            raise ValueError("invalid_policy")
        settings.set_policy(db, message, policy)
        return
    if policy is not None or (learn == "always" and message is None):
        raise ValueError("invalid_learning")
    rules = []
    if message:
        if learn == "always" and not term.strip() and not confirm_exact:
            raise ValueError("confirm_exact")
        rules.append(learned.classification_rule(message, category, term, scope))
    learned.record(db, subject, subject_id, kind, rules, learn)


def act(path: Path, item_id: str, *, version: int, action: str, **fields) -> dict:
    allowed = {
        "edit": {"title", "note", "due_at", "sensitive", "priority"},
        "wait": {"waiting_who", "waiting_who_id", "waiting_what"},
        "set_project": {"project_id", "remember"},
        "skip": {"learn", "scope", "term", "confirm_exact", "policy"},
    }
    if fields.keys() - allowed.get(action, set()) or (action == "set_project" and "project_id" not in fields):
        raise ValueError("invalid_action")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if item is None:
            raise LookupError()
        if action == "complete" and item["kind"] == "task":
            raise ChangeConflict("needs_verdict")
        if item["version"] != version:
            raise ChangeConflict("stale_version")
        if item["status"] == "cancelled" or (item["status"] in ("done", "skipped")
                                             and action not in ("stop_waiting", "reopen")):
            raise ChangeConflict("invalid_state")
        if action == "reopen":
            if item["status"] != "done":
                raise ChangeConflict("invalid_state")
            db.execute(
                """UPDATE items SET status='in_progress', waiting_who=NULL, waiting_who_id=NULL, waiting_what=NULL,
                   waiting_since=NULL, woke_message_id=NULL, touched=1, version=version+1, updated_at=? WHERE id=?""",
                (datetime.now(timezone.utc).isoformat(), item_id),
            )
        elif action in ("wait", "stop_waiting"):
            set_waiting(db, item, action == "stop_waiting", fields)
        elif action == "edit":
            _edit(db, item, fields)
        elif action == "promote":
            _promote(db, item_id)
        elif action == "set_project":
            projects.choose(db, item, fields["project_id"], fields.get("remember"))
        else:
            if action == "start" and item["status"] == "pending":
                status = "in_progress"
            elif (action in ("complete", "skip") and item["kind"] == "todo"
                  and item["status"] in ("pending", "in_progress")):
                status = "done" if action == "complete" else "skipped"
            else:
                raise ChangeConflict("invalid_state")
            if action == "skip":
                _learn_classification(db, original_message(db, item_id), item_id, "skip", "info", **fields)
            db.execute(
                """UPDATE items SET status=?, skip_reason=?, touched=1, version=version+1,
                   woke_message_id=CASE WHEN ? THEN woke_message_id END, updated_at=? WHERE id=?""",
                (status, "user" if action == "skip" else None, status == "in_progress",
                 datetime.now(timezone.utc).isoformat(), item_id),
            )
        saved_version = db.execute("SELECT version FROM items WHERE id=?", (item_id,)).fetchone()[0]
    result = {"id": item_id, "version": saved_version}
    if action == "skip" and (item["sensitive"] or fields.get("learn") != "policy"):
        result["learning"] = sync_after_commit(path, item["sensitive"])
    return result


def cancel(path: Path, item_id: str, *, version: int) -> tuple[dict, list[str]]:
    """取消待办或任务：终止活动运行、清空等待，事项进入不可再操作的结束状态。"""
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if item is None:
            raise LookupError()
        if item["version"] != version:
            raise ChangeConflict("stale_version")
        if item["status"] in ("done", "skipped", "cancelled"):
            raise ChangeConflict("invalid_state")
        now = datetime.now(timezone.utc).isoformat()
        summarize = []
        for row in db.execute(
            """SELECT id, state FROM runs WHERE item_id=? AND state IN ('queued','running','waiting_human')""",
            (item_id,),
        ).fetchall():
            updated = db.execute(
                """UPDATE runs SET state='cancelled', finished_at=?
                   WHERE id=? AND state IN ('queued','running','waiting_human')""", (now, row["id"]),
            )
            if updated.rowcount and row["state"] in ("queued", "waiting_human"):
                summarize.append(row["id"])
        db.execute(
            """UPDATE items SET status='cancelled', skip_reason=NULL, waiting_who=NULL, waiting_who_id=NULL,
               waiting_what=NULL, waiting_since=NULL, woke_message_id=NULL, touched=1,
               version=version+1, updated_at=? WHERE id=?""",
            (now, item_id),
        )
        saved_version = db.execute("SELECT version FROM items WHERE id=?", (item_id,)).fetchone()[0]
    return {"id": item_id, "version": saved_version}, summarize


def sync_after_commit(path: Path, protected: bool) -> str:
    if protected:
        return "protected"
    try:
        with connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            state = learned.sync(db, path)
        return "pending" if state["pending"] else "saved"
    except (OSError, UnicodeError, sqlite3.DatabaseError, learned.PreferenceConflict):
        return "pending"


def reclassify_in_transaction(db: sqlite3.Connection, message_id: str, *, version: int,
                              category: str | None = None, term: str = "", material: bool | None = None,
                              learn: str = "once", scope: str = "chat", confirm_exact: bool = False,
                              policy: str | None = None, confirm_skip: bool = False,
                              as_todo: bool = False, as_task: bool = False) -> str:
    if category is None and material is None:
        raise ValueError("invalid_category")
    if as_todo and as_task:
        raise ValueError("invalid_conversion")
    target = "todo" if as_todo else "task" if as_task else None
    if target and category != "action":
        raise ValueError("invalid_category")
    message = db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
    if message is None:
        raise LookupError()
    item = linked_item(db, message_id)
    is_task = item is not None and item["kind"] == "task"
    changed = category is not None and message["category"] != category
    relabel = material is not None and message["material"] != material
    if message["version"] != version:
        if version < message["version"] and not changed and not relabel and item and item["kind"] == target:
            return "unchanged"
        raise ChangeConflict("stale_version")
    if relabel:
        if message["direction"] != "in":
            raise ValueError("invalid_material")
        db.execute("UPDATE messages SET material=? WHERE id=?", (material, message_id))
        if item:
            _wake(db, item["id"], message, material)
            _touch_context(db, item["id"], True)
    if not relabel and not changed and (not target or is_task or (as_todo and item)):
        return "unchanged"
    if category == "action" and (changed or target):
        if target or item:
            item_id = ensure_todo(db, message_id, message["content"], message["sensitive"], origin="user")
            if as_task and not is_task:
                _promote(db, item_id)
    elif (changed and item and item["role"] == "primary" and item["origin"] == "auto"
          and item["status"] == "pending" and not item["touched"] and not is_task):
        if not confirm_skip:
            raise ChangeConflict("confirm_skip")
        db.execute(
            """UPDATE items SET status='skipped', skip_reason='reclassified', version=version+1,
               updated_at=? WHERE id=?""",
            (datetime.now(timezone.utc).isoformat(), item["id"]),
        )
    _cancel_triage(db, message_id)
    if changed:
        _learn_classification(db, message, message_id, "task" if is_task else "triage", category,
                              learn=learn, term=term, scope=scope, confirm_exact=confirm_exact, policy=policy)
        matched = term.strip() if not message["sensitive"] and learn != "policy" else None
        db.execute(
            """UPDATE messages SET category=?, origin='user', reason='manual', matched_term=?,
               version=version+1 WHERE id=?""", (category, matched, message_id),
        )
    else:
        db.execute("UPDATE messages SET version=version+1 WHERE id=?", (message_id,))
    if changed and message["sensitive"]:
        return "protected"
    return "pending" if changed and learn != "policy" else "unchanged"


def reclassify(path: Path, message_id: str, **changes) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        status = reclassify_in_transaction(db, message_id, **changes)
    return {"id": message_id, "learning": sync_after_commit(path, False) if status == "pending" else status}


def convert_suggestion(db, suggestion, *, kind, title, due_at):
    anchor = suggestion["anchor_message_id"]
    version = db.execute("SELECT version FROM messages WHERE id=?", (anchor,)).fetchone()[0]
    status = reclassify_in_transaction(db, anchor, version=version, category="action", as_task=kind == "task",
                                       as_todo=kind == "todo")
    item = linked_item(db, anchor)
    _edit(db, item, {"title": title, "due_at": due_at})
    for message_id in suggestion["message_ids"]:
        if message_id != anchor:
            existing = linked_item(db, message_id)
            if existing is None or existing["id"] != item["id"]:
                attach(db, item["id"], message_id, "user")
    return item["id"], status
