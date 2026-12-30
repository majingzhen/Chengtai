import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from sqlite3 import Row
from uuid import UUID

from chengtai import attachments as attachment_store
from chengtai import briefs, digest, learned, models, projects, runs, settings, triage
from chengtai.db import connect


def _message(row: Row) -> dict:
    return {**row, "sensitive": bool(row["sensitive"]), "read": bool(row["read"])}


def message_detail(path: Path, message_id: str) -> dict | None:
    with connect(path) as db:
        db.execute("BEGIN")
        row = db.execute(
            """SELECT id, source, sender, sender_id, chat_name, chat_type, direction, material,
                      account_id, chat_id, msg_time, received_at, content, body_html AS html, sensitive,
                      category, reason, matched_term, version, r.message_id IS NOT NULL AS read
               FROM messages LEFT JOIN message_reads r ON r.message_id=messages.id WHERE id = ?""",
            (message_id,),
        ).fetchone()
        if row is None:
            return None
        item = db.execute(
            """SELECT i.id, i.kind, i.status, i.title, i.due_at, i.version, a.body, a.version AS revision
               FROM item_messages im JOIN items i ON i.id=im.item_id
               LEFT JOIN artifacts a ON a.item_id=i.id AND a.name='回复草稿'
               WHERE im.message_id=? ORDER BY a.version DESC LIMIT 1""", (message_id,),
        ).fetchone()
        candidates = []
        if item is None and row["direction"] == "in":
            candidates = db.execute(
                """SELECT DISTINCT i.id, i.version, i.kind,
                          CASE WHEN i.sensitive THEN '涉密内容' ELSE i.title END AS title
                   FROM messages m JOIN item_messages im ON im.message_id=m.id JOIN items i ON i.id=im.item_id
                   WHERE m.source=:source AND m.account_id=:account_id AND m.chat_id=:chat_id
                     AND (m.source<>'manual' OR m.chat_name IS :chat_name)
                     AND CASE WHEN m.sender_id IS NOT NULL AND :sender_id IS NOT NULL
                         THEN m.sender_id=:sender_id ELSE trim(m.sender)<>'' AND m.sender=:sender END
                     AND i.status NOT IN ('done','skipped','cancelled') ORDER BY i.updated_at DESC, i.id""", dict(row),
            ).fetchall()
        pending = db.execute(
            """SELECT 1 FROM learning_evidence WHERE pending_rules IS NOT NULL AND (
                   (subject_kind='message' AND subject_id=?) OR
                   (subject_kind='item' AND subject_id=?) OR
                   (subject_kind='artifact' AND subject_id IN (SELECT id FROM artifacts WHERE item_id=?)))""",
            (message_id, item["id"] if item else None, item["id"] if item else None),
        ).fetchone()
        hint = None if row["sensitive"] else learned.hint(db, path, row)
        files = attachment_store.for_messages(db, [message_id]).get(message_id, [])
    detail = _message(row)
    detail["attachments"] = files
    detail["hint"] = hint
    detail["builtin_term"] = None
    if row["reason"] in ("learned", "learned_exact"):
        builtin = triage.classify(row["content"], row["source"], [])
        if builtin.category != row["category"]:
            detail["builtin_term"] = builtin.term
    detail["material"] = bool(row["material"])
    detail["candidates"] = [dict(c) for c in candidates]
    detail["item"] = dict(item) if item else None
    detail["learning_pending"] = bool(pending)
    detail["suggested_term"] = ""
    if not row["sensitive"] and row["reason"] != "learned_exact":
        if row["reason"] in ("learned", "manual"):
            detail["suggested_term"] = row["matched_term"] or ""
        else:
            detail["suggested_term"] = triage.suggest_term(row["content"])
    detail["writing_preferences"] = []
    if item and item["kind"] == "task" and not row["sensitive"]:
        detail["writing_preferences"] = learned.writing_preferences(path)
    return detail


def _cursor(value: str) -> tuple[str, str]:
    time, record_id = value.split(",")
    timestamp = datetime.fromisoformat(time)
    if timestamp.tzinfo is None:
        raise ValueError("invalid_cursor")
    try:
        utc = timestamp.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("invalid_cursor") from exc
    return utc.isoformat(timespec="microseconds"), str(UUID(record_id))


def inbox(
    path: Path,
    *,
    limit: int = 30,
    cursor: str | None = None,
    source: str | None = None,
    account_id: str | None = None,
    chat_id: str | None = None,
    digest_filter: str | None = None,
    category: str | None = None,
    sensitive: bool | None = None,
    unread: bool | None = None,
    project: str | None = None,
) -> dict:
    conditions = []
    params = {}
    for field, value in (("source", source), ("account_id", account_id), ("chat_id", chat_id)):
        if value is not None:
            conditions.append(f"{field} = :{field}")
            params[field] = value
    if project is not None:
        conditions.append("""messages.id IN (SELECT im.message_id FROM item_messages im
                          JOIN items i ON i.id=im.item_id WHERE i.project_id=:project)""")
        params["project"] = project
    if digest_filter == "bulk":
        conditions.append("bulk=1")
    elif digest_filter == "originals":
        if not source or not account_id or not chat_id:
            raise ValueError("invalid_input")
        conditions.append("bulk=0 AND direction='in'")
    elif digest_filter == "aside":
        conditions.append("bulk=0 AND direction='in' AND material=0")
    elif digest_filter == "other":
        conditions.append("bulk=0 AND direction<>'in'")
    elif digest_filter in ("omitted", "discarded"):
        conditions.append("""messages.id IN (SELECT value FROM json_each((SELECT basis FROM digests
                          WHERE day=:day AND state='done' ORDER BY rowid DESC LIMIT 1), :filter_path))""")
        params["day"] = datetime.now().date().isoformat()
        params["filter_path"] = "$." + digest_filter
    if category == "pending":
        conditions.append("category IS NULL")
    elif category is not None:
        conditions.append("category = :category")
        params["category"] = category
        if category == "action":
            conditions.append("""COALESCE((SELECT i.status FROM item_messages im JOIN items i ON i.id=im.item_id
                                   WHERE im.message_id=messages.id LIMIT 1), '') NOT IN ('done', 'skipped', 'cancelled')""")
    if digest_filter:
        conditions.append("is_protected(source,account_id,chat_id,chat_name,content,sender,sender_id,id,sensitive)=:marked")
        params["marked"] = digest_filter == "sensitive"
        conditions.append("(received_at>=:start OR r.message_id IS NULL)")
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        params["start"] = midnight.astimezone(timezone.utc).isoformat()
    if sensitive is not None and digest_filter != "sensitive":
        conditions.append("sensitive = :sensitive")
        params["sensitive"] = sensitive
    if unread is not None:
        conditions.append("r.message_id IS NULL" if unread else "r.message_id IS NOT NULL")

    filters = " AND ".join(conditions) or "1"
    page_filter = filters
    if cursor is not None:
        params["received_at"], params["id"] = _cursor(cursor)
        page_filter += " AND (received_at, id) < (:received_at, :id)"

    with connect(path) as db:
        # 同一读事务内统计和分页，避免两次查询之间的新消息影响计数。
        db.execute("BEGIN")
        source_table = "messages LEFT JOIN message_reads r ON r.message_id=messages.id"
        if digest_filter:
            current = settings.get(db)
            names = ("source", "account_id", "chat_id", "chat_name", "content", "sender", "sender_id", "id", "sensitive")
            db.create_function("is_protected", len(names), lambda *values: digest.protected(current, dict(zip(names, values))))
        total = db.execute(f"SELECT COUNT(*) FROM {source_table} WHERE {filters}", params).fetchone()[0]
        marked = "1" if digest_filter == "sensitive" else "sensitive"
        projection = ", content, body_html AS html" if digest_filter == "originals" else ""
        rows = db.execute(
            f"""SELECT id, source, received_at, msg_time, {marked} AS sensitive, category, r.message_id IS NOT NULL AS read,
                       (SELECT i.status FROM item_messages im JOIN items i ON i.id=im.item_id
                        WHERE im.message_id=messages.id LIMIT 1) AS item_status,
                       CASE WHEN NOT {marked} THEN sender END AS sender,
                       CASE WHEN NOT {marked} THEN chat_name END AS chat_name,
                       CASE WHEN {marked} THEN '涉密内容' ELSE substr(content, 1, 80) END AS summary {projection}
                FROM {source_table} WHERE {page_filter}
                ORDER BY received_at DESC, id DESC LIMIT :limit""",
            {**params, "limit": limit + 1},
        ).fetchall()
        page_items = [_message(row) for row in rows[:limit]]
        if digest_filter == "originals":
            grouped = attachment_store.for_messages(db, [item["id"] for item in page_items])
            for item in page_items:
                item["attachments"] = grouped.get(item["id"], [])

    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        timestamp = last["received_at"].replace("+00:00", "Z")
        next_cursor = f"{timestamp},{last['id']}"
    return {"items": page_items, "next_cursor": next_cursor, "total": total}


PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
ITEM_SORTS = ("created", "updated", "due", "priority")
DUE_FILTERS = ("overdue", "today", "week", "none")


def _item_cursor(cursor: str, sort: str):
    try:
        data = json.loads(cursor)
        if not isinstance(data, list) or not data or data[0] != sort:
            raise ValueError
        if sort in ("created", "updated"):
            if len(data) != 3 or not isinstance(data[1], str) or not isinstance(data[2], str):
                raise ValueError
            stamp = datetime.fromisoformat(data[1])
            if stamp.tzinfo is None:
                raise ValueError
            return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds"), str(UUID(data[2]))
        if sort == "due":
            if len(data) != 3 or not isinstance(data[2], str) or (
                    data[1] is not None and not isinstance(data[1], str)):
                raise ValueError
            value = None
            if data[1] is not None:
                stamp = datetime.fromisoformat(data[1])
                if stamp.tzinfo is None:
                    raise ValueError
                value = stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
            return value, str(UUID(data[2]))
        if sort == "priority":
            if (len(data) != 4 or not isinstance(data[1], int) or isinstance(data[1], bool)
                    or not isinstance(data[2], str) or not isinstance(data[3], str)):
                raise ValueError
            stamp = datetime.fromisoformat(data[2])
            if stamp.tzinfo is None:
                raise ValueError
            return data[1], stamp.astimezone(timezone.utc).isoformat(timespec="microseconds"), str(UUID(data[3]))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_cursor") from exc
    raise ValueError("invalid_cursor")


def items(path: Path, *, limit: int = 30, cursor: str | None = None, status: str | None = None,
          kind: str | None = None, waiting: bool | None = None, priority: str | None = None,
          due: str | None = None, sort: str = "created", project: str | None = None) -> dict:
    if sort not in ITEM_SORTS:
        raise ValueError("invalid_sort")
    if priority is not None and priority not in PRIORITY_RANK:
        raise ValueError("invalid_priority")
    if due is not None and due not in DUE_FILTERS:
        raise ValueError("invalid_due")
    conditions = []
    params = {}
    if status == "history":
        conditions.append("i.status IN ('done', 'skipped', 'cancelled')")
    elif status == "open":
        conditions.append("i.status NOT IN ('done', 'skipped', 'cancelled')")
    elif status is not None:
        conditions.append("i.status=:status")
        params["status"] = status
    if kind is not None:
        conditions.append("i.kind=:kind")
        params["kind"] = kind
    if waiting is not None:
        conditions.append("(i.waiting_since IS NOT NULL)=:waiting")
        params["waiting"] = waiting
    if project == "unassigned":
        conditions.append("i.project_id IS NULL AND i.project_origin IS NOT 'user'")
    elif project is not None:
        conditions.append("i.project_id=:project")
        params["project"] = project
    if priority is not None:
        conditions.append("i.priority=:priority")
        params["priority"] = priority
    if due is not None:
        local = datetime.now().astimezone()
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        if due == "overdue":
            conditions.append("i.due_at IS NOT NULL AND julianday(i.due_at) < julianday(:now) "
                              "AND i.status NOT IN ('done', 'skipped', 'cancelled')")
            params["now"] = local.astimezone(timezone.utc).isoformat()
        elif due == "none":
            conditions.append("i.due_at IS NULL")
        else:
            days = 1 if due == "today" else 7
            conditions.append("i.due_at IS NOT NULL AND julianday(i.due_at) >= julianday(:due_start) "
                              "AND julianday(i.due_at) < julianday(:due_end)")
            params["due_start"] = midnight.astimezone(timezone.utc).isoformat()
            params["due_end"] = (midnight + timedelta(days=days)).astimezone(timezone.utc).isoformat()
    filters = " AND ".join(conditions) if conditions else "1"
    page_filter = filters
    rank = "CASE i.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END"
    visible_due = "CASE WHEN NOT i.sensitive THEN i.due_at END"
    if sort == "created":
        order = "julianday(i.created_at) DESC, i.id DESC"
    elif sort == "updated":
        order = "julianday(i.updated_at) DESC, i.id DESC"
    elif sort == "due":
        order = f"({visible_due} IS NULL), julianday({visible_due}), i.id"
    else:
        order = f"{rank}, julianday(i.created_at) DESC, i.id DESC"
    if cursor is not None:
        if sort in ("created", "updated"):
            params["time"], params["item_id"] = _item_cursor(cursor, sort)
            field = "i.created_at" if sort == "created" else "i.updated_at"
            page_filter += f" AND (julianday({field}), i.id) < (julianday(:time), :item_id)"
        elif sort == "due":
            value, params["item_id"] = _item_cursor(cursor, sort)
            if value is None:
                page_filter += f" AND ({visible_due} IS NULL AND i.id > :item_id)"
            else:
                params["time"] = value
                page_filter += (f" AND ({visible_due} IS NULL OR julianday({visible_due}) > julianday(:time)"
                                f" OR (julianday({visible_due}) = julianday(:time) AND i.id > :item_id))")
        else:
            params["rank"], params["time"], params["item_id"] = _item_cursor(cursor, sort)
            page_filter += (f" AND ({rank} > :rank OR ({rank} = :rank"
                            f" AND (julianday(i.created_at), i.id) < (julianday(:time), :item_id)))")
    with connect(path) as db:
        db.execute("BEGIN")
        total = db.execute(f"SELECT count(*) FROM items i WHERE {filters}", params).fetchone()[0]
        rows = db.execute(
            f"""SELECT i.id, i.kind, i.status, i.origin, i.version, i.sensitive, i.priority,
                       i.created_at, i.updated_at, m.source,
                       CASE WHEN i.sensitive THEN '涉密内容' ELSE i.title END AS title,
                       {visible_due} AS due_at,
                       CASE WHEN NOT i.sensitive THEN i.waiting_who END AS waiting_who,
                       CASE WHEN NOT i.sensitive THEN p.name END AS project_name
                FROM items i LEFT JOIN item_messages im ON im.item_id=i.id AND im.role='primary'
                LEFT JOIN projects p ON p.id=i.project_id
                LEFT JOIN messages m ON m.id=im.message_id WHERE {page_filter}
                ORDER BY {order} LIMIT :limit""",
            {**params, "limit": limit + 1},
        ).fetchall()
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        if sort in ("created", "updated"):
            field = "created_at" if sort == "created" else "updated_at"
            payload = [sort, last[field], last["id"]]
        elif sort == "due":
            payload = [sort, last["due_at"], last["id"]]
        else:
            payload = [sort, PRIORITY_RANK[last["priority"]], last["created_at"], last["id"]]
        next_cursor = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return {
        "items": [{**row, "sensitive": bool(row["sensitive"])} for row in rows[:limit]],
        "next_cursor": next_cursor, "total": total,
    }


def item_detail(path: Path, item_id: str) -> dict:
    with connect(path) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise LookupError()
        latest = db.execute("SELECT id, usage FROM runs WHERE item_id=? ORDER BY attempt DESC LIMIT 1", (item_id,)).fetchone()
        run = runs.get(db, latest["id"]) if latest else None
        context_changed = run is not None and run["context_version"] != row["context_version"]
        before = set(json.loads(latest["usage"]).get("material_ids", [])) if context_changed else set()
        messages = db.execute(
            """SELECT m.id, m.source, m.account_id, m.chat_id, m.sender, m.chat_name, m.msg_time, m.received_at,
                      m.sensitive, m.content, m.body_html AS html, m.sender_id, m.material, m.direction, m.bulk, im.role, im.linked_by
               FROM item_messages im JOIN messages m ON m.id=im.message_id
               WHERE im.item_id=? ORDER BY m.msg_time, m.id""", (item_id,),
        ).fetchall()
        grouped = attachment_store.for_messages(db, [m["id"] for m in messages])
        detail = {**row, "sensitive": bool(row["sensitive"]), "touched": bool(row["touched"])}
        detail["messages"] = [{**m, "sensitive": bool(m["sensitive"]), "material": bool(m["material"]),
                               "attachments": grouped.get(m["id"], []),
                               "new_material": context_changed and bool(m["material"]) and m["id"] not in before,
                               "suggested_term": "" if m["sensitive"] else triage.suggest_term(m["content"])}
                              for m in messages]
        if not row["sensitive"] and any(m["source"] == "github" for m in messages):
            issue = projects.linked_issue(db, item_id)
            if issue:
                state = db.execute(
                    """SELECT external_id FROM messages WHERE source='github' AND account_id=? AND chat_id=?
                       AND direction='system' AND (external_id LIKE 'closed:%' OR external_id LIKE 'reopened:%')
                       ORDER BY received_at DESC, rowid DESC LIMIT 1""", (issue["account_id"], issue["chat_id"]),
                ).fetchone()
                detail["issue"] = {"key": issue["chat_id"], "title": issue["chat_name"] or row["title"],
                                   "message_id": issue["id"], "closed": bool(state and state[0].startswith("closed:"))}
        detail["project"] = projects.describe(db, row)
        detail["brief"] = briefs.get(db, item_id)
        detail["acceptance_suggestions"] = (learned.preference_values(path, "委托")
                                             if not row["sensitive"] and row["kind"] == "task" else [])
        detail["delegate_endpoint"] = models.delegate_endpoint(db)
        detail["default_budget"] = settings.get(db)["default_budget"]
        detail["enabled_agents"] = (settings.enabled_agents(db) if row["kind"] == "task" and not row["sensitive"] else [])
        detail["latest_run"] = run
        detail["active_run"] = run if run and run["state"] in runs.ACTIVE else None
        detail["source"] = next((m["source"] for m in detail["messages"] if m["role"] == "primary"), None)
        artifacts = db.execute(
            "SELECT * FROM artifacts WHERE item_id=? ORDER BY created_at, rowid", (item_id,),
        )
        detail["artifacts"] = [dict(artifact) for artifact in artifacts]
        verdicts = db.execute(
            """SELECT v.*, COALESCE(json_extract(o.receipt, '$.artifact_ids'), json_array(v.artifact_id)) AS artifact_ids
               FROM verdicts v JOIN operations o ON o.id=v.operation_id
               WHERE v.item_id=? ORDER BY v.decided_at, v.rowid""", (item_id,),
        )
        detail["verdicts"] = [
            {**v, "closed": bool(v["closed"]), "checklist": json.loads(v["checklist"]),
             "artifact_ids": json.loads(v["artifact_ids"])} for v in verdicts
        ]
        accepted = next((v for v in reversed(detail["verdicts"]) if v["action"] != "reject"), None)
        by_id = {a["id"]: a for a in detail["artifacts"]}
        detail["final"] = by_id.get(accepted["artifact_id"]) if accepted else None
        detail["finals"] = [by_id[key] for key in accepted["artifact_ids"] if key in by_id] if accepted else []
        return detail



def suggestions(path: Path, status: str, cursor: int, limit: int) -> dict:
    with connect(path) as db:
        db.execute("BEGIN")
        current = settings.get(db)
        visible = []
        for row in db.execute("SELECT * FROM suggestions WHERE status=? ORDER BY rowid DESC", (status,)):
            if status == "open" and digest._linked(db, digest._thread(row)):
                continue
            try:
                visible.append(digest.suggestion_data(db, row, current))
            except models.ModelError:
                continue
    end = cursor + limit
    return {"items": visible[cursor:end], "total": len(visible),
            "next_cursor": str(end) if end < len(visible) else None}


def review_queue(path: Path, cursor: int, limit: int) -> dict:
    with connect(path) as db:
        db.execute("BEGIN")
        query = """FROM items i JOIN runs r ON r.item_id=i.id
                   WHERE i.status='review' AND i.sensitive=0 AND r.state='succeeded'
                     AND r.attempt=(SELECT MAX(attempt) FROM runs WHERE item_id=i.id)
                     AND NOT EXISTS (SELECT 1 FROM verdicts WHERE run_id=r.id)"""
        total = db.execute("SELECT count(*) " + query).fetchone()[0]
        rows = db.execute("SELECT i.*, r.id AS run_id, r.usage " + query + " ORDER BY r.finished_at, i.id LIMIT ? OFFSET ?",
                          (limit, cursor))
        cards = []
        for row in rows:
            run = runs.get(db, row["run_id"])
            brief = briefs.get(db, row["id"], run["brief_version"])
            stale = []
            if brief["version"] != briefs.get(db, row["id"])["version"]:
                stale.append("brief_changed")
            changes = []
            if run["context_version"] != row["context_version"]:
                stale.append("context_changed")
                before = set(json.loads(row["usage"]).get("material_ids", []))
                messages = db.execute(
                    """SELECT m.id, m.content, m.body_html AS html, m.sender, m.chat_name, m.msg_time, m.material
                       FROM item_messages im JOIN messages m ON m.id=im.message_id
                       WHERE im.item_id=? AND m.sensitive=0 ORDER BY im.created_at, m.id""", (row["id"],),
                ).fetchall()
                grouped = attachment_store.for_messages(db, [m["id"] for m in messages])
                for message in messages:
                    if bool(message["material"]) != (message["id"] in before):
                        changes.append({**message, "material": bool(message["material"]),
                                        "attachments": grouped.get(message["id"], [])})
                    before.discard(message["id"])
                if before:
                    changes.append({"removed": len(before)})
            artifacts = db.execute(
                "SELECT * FROM artifacts WHERE run_id=? AND kind IN ('text','file') ORDER BY rowid", (row["run_id"],),
            )
            source = db.execute("SELECT 1 FROM item_messages WHERE item_id=?", (row["id"],)).fetchone()
            cards.append({"id": row["id"], "title": row["title"], "version": row["version"], "brief": brief,
                          "has_source": bool(source),
                          "run": run, "stale": stale, "context_version": row["context_version"],
                          "changed_messages": changes, "artifacts": [dict(a) for a in artifacts]})
        return {"items": cards, "total": total, "next_cursor": str(cursor + limit) if cursor + limit < total else None}


SECURITY_TZ_MIN = -720
SECURITY_TZ_MAX = 840


def _offset(now: datetime) -> int:
    offset = now.astimezone().utcoffset() or timedelta(0)
    return int(offset.total_seconds() // 60)


def _protected_item(current: dict, row: Row) -> bool:
    return bool(row["sensitive"]) or triage.protected_fields(current["sensitive_keywords"], (row["title"],), False)


def _due_rows(db, current: dict, start: datetime | None, end: datetime) -> list[dict]:
    found = []
    for row in db.execute(
        """SELECT i.id, i.kind, i.status, i.title, i.sensitive, i.due_at, i.priority, i.waiting_who, i.version,
                  (SELECT m.source FROM item_messages im JOIN messages m ON m.id=im.message_id
                   WHERE im.item_id=i.id AND im.role='primary' LIMIT 1) AS source
           FROM items i
           WHERE i.status NOT IN ('done', 'skipped', 'cancelled') AND i.due_at IS NOT NULL
             AND julianday(i.due_at) < julianday(:end) AND (:start IS NULL OR julianday(i.due_at) >= julianday(:start))
           ORDER BY julianday(i.due_at), i.id""",
        {"start": start.isoformat() if start else None, "end": end.isoformat()},
    ):
        protected = _protected_item(current, row)
        base = {"item_id": row["id"], "item_kind": row["kind"], "source": row["source"],
                "sensitive": protected, "version": row["version"]}
        if protected:
            base.update(title="涉密内容", status=None, due_at=None, priority=None, waiting_who=None)
        else:
            base.update(title=row["title"], status=row["status"], due_at=row["due_at"],
                        priority=row["priority"], waiting_who=row["waiting_who"])
        found.append(base)
    return found


def today(path: Path, tz: int | None = None) -> dict:
    now = datetime.now(timezone.utc)
    offset = _offset(now) if tz is None else tz
    if offset < SECURITY_TZ_MIN or offset > SECURITY_TZ_MAX:
        raise ValueError("invalid_input")
    zone = timezone(timedelta(minutes=offset))
    local_now = now.astimezone(zone)
    start = datetime.combine(local_now.date(), time.min, tzinfo=zone).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    with connect(path) as db:
        db.execute("BEGIN")
        current = settings.get(db)
        pending = []
        for row in db.execute("SELECT * FROM messages WHERE category IS NULL ORDER BY received_at DESC, id DESC"):
            if digest.protected(current, row):
                pending.append({"message_id": row["id"], "source": row["source"], "sensitive": True,
                                "summary": "涉密内容"})
            else:
                pending.append({"message_id": row["id"], "source": row["source"], "sensitive": False,
                                "summary": row["content"][:80], "sender": row["sender"],
                                "chat_name": row["chat_name"], "msg_time": row["msg_time"]})
        review = []
        for row in db.execute(
            """SELECT i.id, i.title, i.context_version,
                      (SELECT MAX(a.version) FROM artifacts a WHERE a.run_id=r.id) AS artifact_version,
                      r.context_version AS run_context_version, r.brief_version,
                      (SELECT MAX(b.version) FROM briefs b WHERE b.item_id=i.id) AS latest_brief_version
               FROM items i JOIN runs r ON r.item_id=i.id
               WHERE i.status='review' AND i.sensitive=0 AND r.state='succeeded'
                 AND r.attempt=(SELECT MAX(attempt) FROM runs WHERE item_id=i.id)
                 AND NOT EXISTS (SELECT 1 FROM verdicts WHERE run_id=r.id)
               ORDER BY r.finished_at, i.id""",
        ):
            stale = []
            if row["latest_brief_version"] is not None and row["brief_version"] != row["latest_brief_version"]:
                stale.append("brief_changed")
            if row["run_context_version"] != row["context_version"]:
                stale.append("context_changed")
            review.append({"item_id": row["id"], "title": row["title"],
                           "artifact_version": row["artifact_version"] or 1, "stale": stale})
        checkpoints = []
        for row in db.execute(
            """SELECT r.id AS run_id, r.item_id, i.kind AS item_kind, i.title, i.sensitive
               FROM runs r JOIN items i ON i.id=r.item_id
               WHERE r.purpose='delegate' AND r.state='waiting_human'
               ORDER BY r.started_at, r.id""",
        ):
            run = runs.get(db, row["run_id"])
            questions = [] if row["sensitive"] else run["open_questions"]
            checkpoints.append({
                "item_id": row["item_id"], "item_kind": row["item_kind"], "run_id": row["run_id"],
                "title": "涉密内容" if row["sensitive"] else row["title"],
                "question": questions[0] if questions else "", "questions": questions,
                "sensitive": bool(row["sensitive"]),
            })
        due = _due_rows(db, current, None, end)
        upcoming = _due_rows(db, current, end, end + timedelta(days=7))
        running = []
        for row in db.execute(
            """SELECT r.item_id, r.state, r.started_at, i.kind, i.title, i.sensitive
               FROM runs r JOIN items i ON i.id=r.item_id
               WHERE r.purpose='delegate' AND r.state IN ('queued', 'running')
               ORDER BY r.created_at, r.id""",
        ):
            protected = _protected_item(current, row)
            running.append({"item_id": row["item_id"], "item_kind": row["kind"], "state": row["state"],
                            "started_at": row["started_at"], "sensitive": protected,
                            "title": "涉密内容" if protected else row["title"]})
        woke = []
        for row in db.execute(
            """SELECT i.id, i.kind, i.status, i.title, i.sensitive, i.waiting_who, i.woke_message_id, i.version,
                      w.msg_time AS woke_time, w.sender AS woke_sender,
                      (SELECT m.source FROM item_messages im JOIN messages m ON m.id=im.message_id
                       WHERE im.item_id=i.id AND im.role='primary' LIMIT 1) AS source
               FROM items i LEFT JOIN messages w ON w.id=i.woke_message_id
               WHERE i.woke_message_id IS NOT NULL AND (i.status='done'
                 OR (i.status NOT IN ('skipped', 'cancelled') AND i.waiting_since IS NOT NULL))
               ORDER BY w.received_at DESC, i.id""",
        ):
            protected = _protected_item(current, row)
            base = {"item_id": row["id"], "item_kind": row["kind"], "source": row["source"],
                    "sensitive": protected, "version": row["version"]}
            if protected:
                base.update(title="涉密内容", status=None, waiting_who=None, woke_message_id=None,
                            woke_time=None, woke_sender=None)
            else:
                base.update(title=row["title"], status=row["status"], waiting_who=row["waiting_who"],
                            woke_message_id=row["woke_message_id"], woke_time=row["woke_time"],
                            woke_sender=row["woke_sender"])
            woke.append(base)
    return {
        "day": local_now.date().isoformat(),
        "tz": offset,
        "review": review,
        "checkpoints": checkpoints,
        "pending": pending,
        "due": due,
        "woke": woke,
        "running": running,
        "upcoming": upcoming,
        "counts": {
            "decide": len(review) + len(checkpoints) + len(pending),
            "review": len(review),
            "checkpoint": len(checkpoints),
            "pending": len(pending),
            "due": len(due),
            "woke": len(woke),
        },
    }


def _stamp(value: str) -> int:
    # SQLite 的日期函数只保留毫秒。以整数微秒排序，同时兼容无时区的历史时间（按 UTC 处理）。
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc)
    seconds = parsed.toordinal() * 86400 + parsed.hour * 3600 + parsed.minute * 60 + parsed.second
    return seconds * 1_000_000 + parsed.microsecond


def search(path: Path, query: str, *, cursor: str | None = None, limit: int = 30) -> dict:
    if not isinstance(query, str):
        raise ValueError("invalid_input")
    term = query.strip()
    if not term or len(term) > 200:
        raise ValueError("invalid_input")
    offset = 0
    if cursor is not None:
        if not isinstance(cursor, str) or not cursor.isdigit():
            raise ValueError("invalid_input")
        offset = min(int(cursor), 2**63 - 1)

    # SQLite 的 lower() 只转换 ASCII 字母，中文或数字查询可以直接匹配。
    pattern = "instr({}, :q)"
    if any(char.isascii() and char.isalpha() for char in term):
        pattern = "instr(lower({}), lower(:q))"
    with connect(path) as db:
        db.execute("BEGIN")
        db.create_function("search_stamp", 1, _stamp, deterministic=True)
        # 计数与分页共用一次匹配，只为当前页读正文和关联记录。越界页也保留总数。
        page = db.execute(
            f"""WITH matches(id, is_item, instant) AS MATERIALIZED (
                    SELECT id, 0, search_stamp(received_at) FROM messages
                    WHERE {pattern.format('content')} > 0 OR {pattern.format('sender')} > 0
                       OR {pattern.format('chat_name')} > 0
                    UNION ALL
                    SELECT id, 1, search_stamp(updated_at) FROM items WHERE {pattern.format('title')} > 0
                ), page AS (
                    SELECT * FROM matches
                    ORDER BY instant DESC, is_item DESC, id DESC LIMIT :limit OFFSET :offset
                )
                SELECT total, p.id, p.is_item, COALESCE(m.sensitive, i.sensitive) AS sensitive,
                       m.account_id, m.chat_id, m.chat_name, m.sender, m.sender_id, m.content, m.msg_time, m.category,
                       r.message_id IS NOT NULL AS read, {pattern.format('m.content')} AS hit,
                       (SELECT linked.status FROM item_messages im JOIN items linked ON linked.id=im.item_id
                        WHERE im.message_id=m.id LIMIT 1) AS item_status,
                       i.kind, i.title, i.status, i.due_at, i.priority, i.waiting_who,
                       COALESCE(m.source, (SELECT origin.source FROM item_messages im
                           JOIN messages origin ON origin.id=im.message_id
                           WHERE im.item_id=i.id AND im.role='primary' LIMIT 1)) AS source
                FROM (SELECT count(*) AS total FROM matches)
                LEFT JOIN page p ON TRUE
                LEFT JOIN messages m ON p.is_item=0 AND m.id=p.id
                LEFT JOIN message_reads r ON r.message_id=m.id
                LEFT JOIN items i ON p.is_item=1 AND i.id=p.id
                ORDER BY p.instant DESC, p.is_item DESC, p.id DESC""",
            {"q": term, "limit": limit, "offset": offset},
        ).fetchall()
        total = page[0]["total"]
        if page[0]["id"] is None:
            return {"items": [], "total": total, "next_cursor": None}
        current = settings.get(db)
    rows = []
    width = max(80, len(term) + 32)
    for row in page:
        if row["is_item"]:
            protected = _protected_item(current, row)
            entry = {"type": "item", "id": row["id"], "item_kind": row["kind"], "source": row["source"],
                     "sensitive": protected, "title": "涉密内容" if protected else row["title"]}
            if not protected:
                entry.update(status=row["status"], due_at=row["due_at"], priority=row["priority"],
                             waiting_who=row["waiting_who"])
        elif digest.protected(current, row):
            entry = {"type": "message", "id": row["id"], "source": row["source"], "sensitive": True,
                     "summary": "涉密内容"}
        else:
            content = row["content"]
            start = max(0, min(row["hit"] - 1 - (width - len(term)) // 2, len(content) - width))
            end = start + width
            summary = ("…" if start else "") + content[start:end] + ("…" if end < len(content) else "")
            entry = {"type": "message", "id": row["id"], "source": row["source"], "sensitive": False,
                     "summary": summary, "sender": row["sender"], "chat_name": row["chat_name"],
                     "msg_time": row["msg_time"], "category": row["category"],
                     "item_status": row["item_status"], "read": bool(row["read"])}
        rows.append(entry)
    end = offset + limit
    return {"items": rows, "total": total, "next_cursor": str(end) if end < total else None}
