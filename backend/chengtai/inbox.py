from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from chengtai import attachments as attachment_store
from chengtai import learned, models, runs, settings, triage
from chengtai.db import connect
from chengtai.items import attach, linked_item, strengthen_protection
from chengtai.failures import classify


class IdentityConflict(ValueError):
    pass


@dataclass(frozen=True)
class Incoming:
    source: str
    account_id: str
    chat_id: str
    external_id: str
    content: str
    sensitive: bool = False
    msg_time: str | None = None
    sender: str | None = None
    chat_name: str | None = None
    source_sensitive: bool = False
    sender_id: str | None = None
    chat_type: str | None = None
    reply_to: str | None = None
    direction: str = "in"
    bulk: bool = False
    body_html: str | None = None
    attachments: tuple = ()


def mark_read(path: Path, message_id: str) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM messages WHERE id=?", (message_id,)).fetchone() is None:
            raise LookupError()
        db.execute(
            "INSERT INTO message_reads (message_id, read_at) VALUES (?, ?) ON CONFLICT(message_id) DO NOTHING",
            (message_id, datetime.now(timezone.utc).isoformat()),
        )
    return {"id": message_id, "read": True}


def _thread_item(db, thread: tuple[str, str, str]):
    # 对方常常回复用户自己发出的信，那封信不在库里，只能按会话找。有歧义时留给用户关联。
    rows = db.execute(
        """SELECT DISTINCT i.id, i.sensitive, i.status FROM messages m JOIN item_messages im ON m.id=im.message_id
           JOIN items i ON i.id=im.item_id
           WHERE m.source=? AND m.account_id=? AND m.chat_id=? AND i.status NOT IN ('skipped', 'cancelled')""",
        thread,
    ).fetchall()
    candidates = [row for row in rows if row["status"] != "done"] or rows
    return candidates[0] if len(candidates) == 1 else None


def ingest(path: Path, message: Incoming, model: models.Suggester | None = None, *,
           generation: tuple[str, int] | None = None, batch: bool = False, threaded: bool = False) -> dict:
    key = (message.source, message.account_id, message.chat_id, message.external_id)
    if any(not isinstance(part, str) or not part.strip() or "\x00" in part for part in key):
        raise ValueError("invalid_identity")
    if type(message.bulk) is not bool or type(message.sensitive) is not bool:
        raise ValueError("invalid_content")
    if message.body_html is not None:
        if (not isinstance(message.body_html, str) or not message.body_html.strip()
                or "\x00" in message.body_html or len(message.body_html) > 200000):
            raise ValueError("invalid_content")
    if not message.content.strip() or len(message.content) > 20000 or "\x00" in message.content:
        raise ValueError("invalid_content")
    if message.direction not in ("in", "out", "system") or message.chat_type not in (None, "p2p", "group"):
        raise ValueError("invalid_content")
    if any(value is not None and "\x00" in value for value in (
        message.sender, message.chat_name, message.sender_id, message.reply_to,
    )):
        raise ValueError("invalid_content")
    files = attachment_store.save_files(path, attachment_store.normalize(message.attachments))

    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if generation and not db.execute(
            "SELECT 1 FROM sources WHERE id=? AND generation=? AND enabled=1", generation,
        ).fetchone():
            return classify("endpoint_disabled")
        current = settings.get(db)
        scope = learned.scope_path(message.source, message.account_id, message.chat_id, message.chat_name)
        policy = settings.policy_for(current, scope)
        sensitive = triage.protected_fields(
            current["sensitive_keywords"], (message.content, message.sender, message.chat_name),
            message.sensitive or message.source_sensitive or policy == "sensitive",
        )
        row = db.execute(
            """SELECT id, content, sensitive, category, reason, body_html FROM messages
               WHERE source=? AND account_id=? AND chat_id=? AND external_id=?""",
            key,
        ).fetchone()
        if row is not None:
            if row["content"] != message.content:
                raise IdentityConflict("identity_conflict")
            if message.body_html and row["body_html"] is None:
                db.execute("UPDATE messages SET body_html=? WHERE id=?", (message.body_html, row["id"]))
            if files and not attachment_store.count(db, row["id"]):
                attachment_store.insert(db, row["id"], files)
            if sensitive and not row["sensitive"]:
                strengthen_protection(db, row["id"])
            item = linked_item(db, row["id"])
            return {
                "id": row["id"], "category": row["category"], "reason": row["reason"],
                "sensitive": bool(row["sensitive"]) or sensitive,
                "item_id": item["id"] if item else None, "replayed": True,
            }

        target = None
        if message.reply_to:
            target = db.execute(
                """SELECT i.id, i.sensitive FROM messages m JOIN item_messages im ON m.id=im.message_id
                   JOIN items i ON i.id=im.item_id
                   WHERE m.source=? AND m.account_id=? AND m.chat_id=? AND m.external_id=?""",
                (*key[:3], message.reply_to),
            ).fetchone()
            if target is None and threaded and not message.bulk:
                target = _thread_item(db, key[:3])
            if target and target["sensitive"]:
                sensitive = True
        material = triage.is_material(message.content, message.direction, bulk=message.bulk)
        if policy == "collect_only":
            result = triage.Decision("info", "policy")
        elif message.bulk:
            result = triage.Decision("info", "bulk")
        else:
            rules = [] if sensitive else learned.load_rules(db, path)
            result = triage.classify(message.content, scope, rules)
        configured = model is not None or current["triage_endpoint_id"] is not None
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        message_id = str(uuid4())
        db.execute(
            """INSERT INTO messages
               (id, source, account_id, chat_id, external_id, content, sensitive,
                msg_time, received_at, sender, chat_name, category, origin, reason, matched_term,
                sender_id, chat_type, reply_to, direction, material, bulk, body_html)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (message_id, *key, message.content, sensitive,
             message.msg_time or now, now, message.sender, message.chat_name,
             result.category, result.origin, result.reason, result.term,
             message.sender_id, message.chat_type, message.reply_to, message.direction, material, message.bulk,
             message.body_html),
        )
        if files:
            attachment_store.insert(db, message_id, files)

        if target:
            attach(db, target["id"], message_id, "auto")
        if not sensitive and not message.bulk and message.direction == "in":
            if material:
                db.execute("""UPDATE suggestions SET status='superseded',decided_at=? WHERE status='open'
                              AND source=? AND account_id=? AND chat_id=?""", (now, *key[:3]))
            if configured and not batch and result.reason == "unmatched":
                runs.queue_triage(db, message_id)
            if current["summary_endpoint_id"] is not None:
                from chengtai.digest import enqueue

                enqueue(db, datetime.now().date(), automatic=True)
    return {
        "id": message_id, "category": result.category, "reason": result.reason,
        "sensitive": sensitive, "item_id": target["id"] if target else None, "replayed": False,
    }
