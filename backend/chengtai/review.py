import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from chengtai import briefs, items, learned, runs, settings, triage
from chengtai.db import connect
from chengtai.items import ChangeConflict


def save_artifact(path: Path, item_id: str, version: int, name: str, body: str, learn: str = "once") -> dict:
    name = name.strip()
    if not name or not body.strip() or "\x00" in name or "\x00" in body or len(body) > 20000:
        raise ValueError("invalid_artifact")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if item is None:
            raise LookupError()
        if item["version"] != version:
            raise ChangeConflict("stale_version")
        if runs.active(db, item_id):
            raise ChangeConflict("run_active")
        if item["kind"] != "task" or item["status"] not in ("pending", "in_progress", "rejected", "review"):
            raise ChangeConflict("invalid_state")
        previous = db.execute(
            "SELECT * FROM artifacts WHERE item_id=? AND name=? ORDER BY version DESC LIMIT 1",
            (item_id, name),
        ).fetchone()
        sensitive = triage.protected(db, body, bool(item["sensitive"])) or triage.protected(db, name)
        brief = briefs.get(db, item_id)
        if item["status"] == "review":
            latest = db.execute("SELECT brief_version FROM runs WHERE item_id=? ORDER BY attempt DESC LIMIT 1",
                                (item_id,)).fetchone()
            if latest is None or brief is None or latest["brief_version"] != brief["version"]:
                raise ChangeConflict("brief_changed")
        checks = runs.checks(brief, {name: body}) if brief else []
        if (previous and previous["author"] == "user" and previous["body"] == body
                and item["status"] == "in_progress" and previous["context_version"] == item["context_version"]):
            if sensitive and not item["sensitive"]:
                db.execute(
                    "UPDATE items SET sensitive=1, version=version+1, updated_at=? WHERE id=?",
                    (datetime.now(timezone.utc).isoformat(), item_id),
                )
                items.protect_messages(db, item_id)
            return {
                "artifact_id": previous["id"], "version": previous["version"], "checks": checks,
                "learning": "unchanged", "created": False,
            }
        artifact_id = str(uuid4())
        revision = previous["version"] + 1 if previous else 1
        now = datetime.now(timezone.utc).isoformat()
        db.execute(
            """INSERT INTO artifacts (id, item_id, author, kind, name, version, body, sha256, context_version, created_at)
               VALUES (?, ?, 'user', 'text', ?, ?, ?, ?, ?, ?)""",
            (artifact_id, item_id, name, revision, body, learned.digest(body), item["context_version"], now),
        )
        db.execute(
            """UPDATE items SET status='in_progress', sensitive=?, touched=1, version=version+1,
               updated_at=? WHERE id=?""", (sensitive, now, item_id),
        )
        # 消息详情包含最新回复草稿，旧页面保存改判时仍需校验消息版本。
        db.execute(
            """UPDATE messages SET sensitive=MAX(sensitive, ?), version=version+1 WHERE id IN
               (SELECT message_id FROM item_messages WHERE item_id=? AND role='primary')""",
            (sensitive, item_id),
        )
        if sensitive:
            items.protect_messages(db, item_id)
        edited = previous is not None and previous["body"] != body
        if edited:
            rules = [] if sensitive else learned.writing_rules(previous["body"], body)
            learned.record_artifact(db, artifact_id, rules, learn)
    learning = items.sync_after_commit(path, sensitive) if edited else "unchanged"
    return {"artifact_id": artifact_id, "version": revision, "checks": checks, "learning": learning, "created": True}


def manual_target(db: sqlite3.Connection, item_id: str, artifact_id: str) -> sqlite3.Row:
    if runs.active(db, item_id):
        raise ChangeConflict("run_active")
    row = db.execute(
        """SELECT i.kind AS item_kind, i.status AS item_status, i.context_version AS current_context,
                  a.id, a.version, a.context_version, a.brief_version, a.name, a.author, a.kind, a.sha256, a.body,
                  (SELECT COUNT(*) FROM item_messages WHERE item_id=i.id) AS message_count
           FROM items i LEFT JOIN artifacts a ON a.item_id=i.id AND a.id=?
           WHERE i.id=?""", (artifact_id, item_id),
    ).fetchone()
    if row is None:
        raise LookupError()
    if row["item_kind"] != "task" or row["item_status"] != "in_progress":
        raise ChangeConflict("invalid_state")
    if row["id"] is None or row["author"] != "user" or row["kind"] != "text":
        raise ChangeConflict("artifact_changed")
    newer = db.execute(
        "SELECT 1 FROM artifacts WHERE item_id=? AND name=? AND version>?",
        (item_id, row["name"], row["version"]),
    ).fetchone()
    if newer or not row["body"] or not row["body"].strip() or learned.digest(row["body"]) != row["sha256"]:
        raise ChangeConflict("artifact_changed")
    if row["current_context"] != row["context_version"]:
        raise ChangeConflict("context_changed")
    if row["brief_version"] is not None:
        raise ChangeConflict("brief_changed")
    if db.execute("SELECT 1 FROM verdicts WHERE artifact_id=?", (artifact_id,)).fetchone():
        raise ChangeConflict("invalid_state")
    return row


def _database_dir(db: sqlite3.Connection) -> Path | None:
    row = db.execute("PRAGMA database_list").fetchone()
    file = row["file"] if row is not None else ""
    return Path(file).parent if file else None


def _run_file(db: sqlite3.Connection, artifact: sqlite3.Row) -> Path | None:
    base = _database_dir(db)
    if base is None or not artifact["path"] or not artifact["run_id"]:
        return None
    root = (base / "runs" / artifact["run_id"]).resolve()
    try:
        target = (root / artifact["path"]).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


def checked_file_size(db: sqlite3.Connection, artifact: sqlite3.Row) -> int | None:
    target = _run_file(db, artifact)
    if target is None:
        return None
    try:
        with target.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != artifact["sha256"]:
                return None
            return stream.seek(0, 2)
    except OSError:
        return None


def _checklist(brief: dict, params: dict, values: dict, kinds: dict) -> list[dict]:
    automatic = {c["id"]: c for c in runs.checks(brief, values, kinds)}
    confirmed = set(params["checklist"])
    if confirmed.difference(c["id"] for c in brief["acceptance"]):
        raise ValueError("checklist")
    result = []
    for criterion in brief["acceptance"]:
        key = criterion["id"]
        entry = {"id": key, "confirmed": key in confirmed}
        if key in automatic:
            entry.update(automatic[key])
        if params["action"] != "reject" and not entry["confirmed"] and not entry.get("passed"):
            raise ValueError("checklist")
        result.append(entry)
    return result


def _edits(params: dict) -> dict[str, str]:
    if params.get("artifacts") is None:
        return {params["artifact_id"]: params["body"]} if params.get("body") is not None else {}
    if params.get("body") is not None:
        raise ValueError("body")
    return {entry["artifact_id"]: entry["body"] for entry in params["artifacts"] if entry.get("body") is not None}


def _artifacts(db: sqlite3.Connection, run: sqlite3.Row, brief: dict, params: dict) -> tuple[list[dict], list[dict]]:
    rows = db.execute(
        """SELECT a.*, EXISTS (SELECT 1 FROM artifacts newer WHERE newer.item_id=a.item_id
                  AND newer.name=a.name AND newer.version>a.version) AS superseded
           FROM artifacts a WHERE a.run_id=? AND a.kind IN ('text', 'file') ORDER BY a.rowid""",
        (run["id"],),
    ).fetchall()
    kinds = {row["name"]: row["kind"] for row in rows}
    if len(kinds) != len(rows) or any(kinds.get(d["name"]) != d["kind"] for d in brief["deliverables"]):
        raise ChangeConflict("artifact_changed")

    # 旧客户端只指明当前预览的一份，提案仍须绑定此次运行的全部交付物。
    submitted = params.get("artifacts")
    if submitted is not None:
        expected = {(row["id"], row["version"], row["sha256"]) for row in rows}
        actual = {(entry["artifact_id"], entry["version"], entry["sha256"]) for entry in submitted}
        if len(submitted) != len(rows) or actual != expected:
            raise ChangeConflict("artifact_changed")
    edits = _edits(params)
    if bool(edits) != (params["action"] == "accept_with_edits"):
        raise ValueError("body")

    pins = []
    values = {}
    for row in rows:
        if (row["author"] != "agent" or row["item_id"] != run["item_id"] or row["superseded"]
                or row["brief_version"] != run["brief_version"] or row["context_version"] != run["context_version"]):
            raise ChangeConflict("artifact_changed")
        entry = {"artifact_id": row["id"], "artifact_version": row["version"], "sha256": row["sha256"],
                 "name": row["name"], "kind": row["kind"], "path": row["path"], "context_version": row["context_version"]}
        if row["kind"] == "file":
            size = checked_file_size(db, row)
            if size is None:
                raise ChangeConflict("artifact_changed")
            values[row["name"]] = size
        else:
            if not row["body"] or learned.digest(row["body"]) != row["sha256"]:
                raise ChangeConflict("artifact_changed")
            values[row["name"]] = row["body"]
        if row["id"] in edits:
            body = edits[row["id"]]
            if (row["kind"] != "text" or not body.strip() or body == row["body"]
                    or len(body) > 20000 or "\x00" in body):
                raise ValueError("body")
            if triage.protected(db, body):
                raise briefs.BriefError("protected")
            values[row["name"]] = body
            entry["edited_hash"] = learned.digest(body)
        pins.append(entry)
    return pins, _checklist(brief, params, values, kinds)


def target(db: sqlite3.Connection, item_id: str, params: dict) -> dict:
    action = params["action"]
    if action == "manual":
        return dict(manual_target(db, item_id, params["artifact_id"]))
    if action not in ("accept", "accept_with_edits", "reject"):
        raise ValueError("action")
    row = db.execute(
        """SELECT i.status AS item_status, i.sensitive, i.context_version AS current_context, a.*,
                  (SELECT MAX(version) FROM briefs WHERE item_id=i.id) AS current_brief,
                  (SELECT count(*) FROM item_messages WHERE item_id=i.id) AS message_count
           FROM items i LEFT JOIN artifacts a ON a.item_id=i.id AND a.id=? WHERE i.id=?""",
        (params["artifact_id"], item_id),
    ).fetchone()
    if row is None:
        raise LookupError()
    if row["sensitive"]:
        raise briefs.BriefError("protected")
    if row["item_status"] != "review":
        raise ChangeConflict("invalid_state")
    if (row["author"] != "agent" or row["run_id"] != params["run_id"] or row["kind"] not in ("text", "file")):
        raise ChangeConflict("artifact_changed")
    latest = db.execute("SELECT * FROM runs WHERE item_id=? ORDER BY attempt DESC LIMIT 1", (item_id,)).fetchone()
    if latest is None or latest["id"] != row["run_id"] or latest["state"] != "succeeded":
        raise ChangeConflict("artifact_changed")
    reason = params["reason"]
    mode = params.get("learn", "once")
    if (mode == "policy") != bool(params.get("policy")) or (mode != "once" and action == "accept"):
        raise ValueError("invalid_learning")
    if mode == "policy" and not items.original_message(db, item_id):
        raise ValueError("missing_source")
    if action == "reject":
        if params["closed"] or not reason or not reason.strip() or "\x00" in reason:
            raise ValueError("reason")
        if mode == "always" and ("|" in reason or len(reason.strip().splitlines()) != 1):
            raise ValueError("invalid_rule")
    else:
        if row["brief_version"] != row["current_brief"]:
            raise ChangeConflict("brief_changed")
        if (row["context_version"] != row["current_context"]
                and params["acknowledged_context"] != row["current_context"]):
            raise ChangeConflict("context_changed")
        if reason is not None:
            raise ValueError("reason")
    if reason is not None and triage.protected(db, reason):
        raise briefs.BriefError("protected")
    brief = briefs.get(db, item_id, latest["brief_version"])
    artifacts, checklist = _artifacts(db, latest, brief, params)
    return {**row, "artifacts": artifacts, "checklist": checklist}


def decide(db: sqlite3.Connection, operation: dict) -> dict:
    item_id = operation["target_id"]
    params, pins = operation["params"], operation["pins"]
    action = params["action"]
    verdict_id = str(uuid4())
    status = "done" if params["closed"] else "in_progress"
    if action == "reject":
        status = "rejected"
    now = datetime.now(timezone.utc).isoformat()
    mode = params.get("learn", "once")
    if mode == "policy":
        settings.set_policy(db, items.original_message(db, item_id), params["policy"])
    elif action == "reject":
        rules = [learned.Rule("委托", "", "验收", params["reason"].strip())] if mode == "always" else []
        learned.record(db, "item", item_id, "verdict", rules, mode)
    edits = _edits(params)
    final_ids = {}
    for entry in pins.get("artifacts", [pins]):
        original_id = entry["artifact_id"]
        final_ids[original_id] = original_id
        if original_id not in edits:
            continue
        body = edits[original_id]
        edited_id = str(uuid4())
        db.execute(
            """INSERT INTO artifacts (id, item_id, run_id, author, kind, name, version, body, sha256,
                                       brief_version, context_version, created_at)
               VALUES (?, ?, ?, 'user', 'text', ?, ?, ?, ?, ?, ?, ?)""",
            (edited_id, item_id, params["run_id"], entry["name"], entry["artifact_version"] + 1, body,
             entry["edited_hash"], pins["brief_version"], pins["context_version"], now),
        )
        if mode != "policy":
            previous = db.execute("SELECT body FROM artifacts WHERE id=?", (original_id,)).fetchone()[0]
            learned.record_artifact(db, edited_id, learned.writing_rules(previous, body), mode)
        final_ids[original_id] = edited_id

    artifact_id = final_ids[params["artifact_id"]]
    db.execute(
        """INSERT INTO verdicts (id, item_id, run_id, artifact_id, action, closed, reason, checklist, context_version,
                                 operation_id, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (verdict_id, item_id, params.get("run_id"), artifact_id, action, params["closed"], params.get("reason"),
         json.dumps(pins.get("checklist", []), ensure_ascii=False), pins["context_version"], operation["id"], now),
    )
    db.execute("""UPDATE items SET status=?, version=version+1, updated_at=?,
                  woke_message_id=CASE WHEN ? THEN NULL ELSE woke_message_id END WHERE id=?""",
               (status, now, status == "done", item_id))
    return {"verdict_id": verdict_id, "item_id": item_id, "artifact_id": artifact_id,
            "artifact_ids": list(final_ids.values()), "status": status}
