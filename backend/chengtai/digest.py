import json
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from chengtai import failures, items, learned, models, runs, settings, triage
from chengtai.db import connect


CHAR_BUDGET = 48000
BATCH_THREADS = 4
PER_THREAD = 5
PER_MESSAGE = 1500
PROMPT = (
    '每个会话至多一条。返回 {"entries":[{"thread":"输入的会话标识","headline":"一句话要点",'
    '"needs_you":true,"ask":"要求","due_text":"原文期限或空串","quote":"所引单封原文连续片段",'
    '"message_ids":["对应消息编号"]}]}。不得虚构编号、期限和引文。'
)


def _task(row):
    if row is None:
        return None
    code = row["error_code"]
    return dict(id=row["id"], state=row["state"], failure=failures.classify(code) if code else None)


def enqueue(db, day, *, automatic=False):
    current = settings.get(db)
    day = day.isoformat()
    latest = db.execute("SELECT * FROM digests WHERE day=? ORDER BY rowid DESC LIMIT 1", (day,)).fetchone()
    now = datetime.now(timezone.utc)
    if latest:
        if automatic and latest["state"] != "queued":
            db.execute("UPDATE digests SET basis=json_set(basis,'$.pending',1) WHERE id=?", (latest["id"],))
        if latest["state"] in ("running", "queued"):
            return _task(latest)
        elapsed = now - datetime.fromisoformat(latest["created_at"])
        if automatic and elapsed < timedelta(minutes=current["digest.min_interval_minutes"]):
            return None
    endpoint = models.summary_endpoint(db)
    row = db.execute("""INSERT INTO digests(id,day,state,endpoint_id,basis,created_at)
                        VALUES (?,?,'queued',?,?,?) RETURNING *""",
                     (str(uuid4()), day, current["summary_endpoint_id"], json.dumps({"endpoint": endpoint}),
                      now.isoformat())).fetchone()
    return _task(row)


def _thread(row):
    return (row["source"], row["account_id"], row["chat_id"])


def _key(row):
    return "/".join(part.replace("%", "%25").replace("/", "%2F") for part in _thread(row))


def protected(current, row):
    if row["sensitive"] or settings.policy_for(current, learned.message_scope(row)) == "sensitive":
        return True
    return triage.protected_fields(current["sensitive_keywords"], (
        row["content"], row["sender"], row["chat_name"], row["sender_id"], row["id"], *_thread(row), _key(row),
    ))


def _counts():
    return dict(sensitive=0, bulk=0, other=0, aside=0, omitted=0, discarded=0, threads=0, messages=0)


def _collect(db, day):
    current = settings.get(db)
    start = datetime.combine(day, time.min)
    lower, upper = (value.astimezone(timezone.utc).isoformat(timespec="microseconds")
                    for value in (start, start + timedelta(days=1)))
    rows = db.execute("""SELECT m.* FROM messages m LEFT JOIN message_reads r ON r.message_id=m.id
                         WHERE received_at<? AND (received_at>=? OR r.message_id IS NULL)
                         ORDER BY received_at DESC,m.rowid DESC""", (upper, lower))
    counts = _counts()
    threads = {}
    for row in rows:
        if protected(current, row):
            counts["sensitive"] += 1
        elif row["bulk"]:
            counts["bulk"] += 1
        elif row["direction"] != "in":
            counts["other"] += 1
        elif not row["material"]:
            counts["aside"] += 1
        else:
            threads.setdefault(_key(row), []).append(row)
    return threads, counts


def _reference(key, rows):
    row = rows[0]
    return dict(thread=key, source=row["source"], account_id=row["account_id"], chat_id=row["chat_id"],
                chat_name=row["chat_name"], sender=row["sender"], count=len(rows), category=row["category"],
                msg_time=row["msg_time"])


def _listing(threads, counts):
    counts["threads"] = len(threads)
    counts["messages"] = sum(len(rows) for rows in threads.values())
    return [_reference(key, rows) for key, rows in threads.items()]


def _input(key, rows, limit=PER_MESSAGE):
    return {"thread": key, "messages": [dict(id=row["id"], sender=row["sender"], chat_name=row["chat_name"],
                                           content=row["content"][:limit]) for row in rows]}


def _length(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c"))


def _budget(threads, counts):
    left = CHAR_BUDGET
    selected = {}
    for key, rows in threads.items():
        subset = rows[:PER_THREAD]
        size = _length(_input(key, subset)) + 2
        if size > left:
            counts["omitted"] += 1
            continue
        left -= size
        selected[key] = subset
    return selected


def _normalize(text):
    return " ".join(text.split())


def _valid_quote(entry, batch, limit=PER_MESSAGE):
    if not isinstance(entry, dict) or not isinstance(entry.get("thread"), str) or entry["thread"] not in batch:
        return None
    if not isinstance(entry.get("message_ids"), list) or not isinstance(entry.get("quote"), str):
        return None
    ids = entry["message_ids"]
    rows = batch[entry["thread"]]
    allowed = {row["id"]: row for row in rows}
    if not ids or not all(isinstance(mid, str) and mid in allowed for mid in ids) or len(set(ids)) != len(ids):
        return None
    quote = _normalize(entry["quote"])
    if not quote or not any(
        quote in _normalize(allowed[mid]["content"][:limit]) for mid in ids
    ):
        return None
    return [row for row in rows if row["id"] in ids]


def _valid_entry(entry, batch):
    cited = _valid_quote(entry, batch)
    if not cited or type(entry.get("needs_you")) is not bool:
        return None
    if not all(isinstance(entry.get(k), str) for k in ("headline", "ask")) or not entry["headline"].strip():
        return None
    if entry.get("due_text") is not None and not isinstance(entry["due_text"], str):
        return None
    result = _reference(entry["thread"], cited)
    result.update({key: entry.get(key) for key in ("headline", "ask", "due_text", "needs_you", "quote", "message_ids")})
    return result


def _latest_rows(db, rows):
    return [db.execute("SELECT * FROM messages WHERE id=?", (row["id"],)).fetchone() for row in rows]


def _safe_rows(db, rows, current):
    return [row for row in _latest_rows(db, rows) if not protected(current, row)
            and not row["bulk"] and row["direction"] == "in" and row["material"]]


def _verify(db, endpoint, batch):
    current = settings.get(db)
    if current["summary_endpoint_id"] != endpoint["id"]:
        raise models.ModelError("model_unconfigured")
    for key, rows in batch.items():
        safe = _safe_rows(db, rows, current)
        if _input(key, safe) != _input(key, rows):
            raise models.ModelError("protected")


def _discarded_ids(value, batch):
    if not isinstance(value, dict):
        return []
    key = value.get("thread")
    if isinstance(key, str) and key in batch:
        return [row["id"] for row in batch[key]]
    ids = value.get("message_ids")
    if not isinstance(ids, list):
        return []
    return [row["id"] for rows in batch.values() for row in rows if row["id"] in ids]


def _summarize(db, endpoint, selected, counts):
    entries = []
    included = {}
    discarded = set()
    tokens = 0
    keys = list(selected)
    for index in range(0, len(keys), BATCH_THREADS):
        batch = {key: selected[key] for key in keys[index:index+BATCH_THREADS]}
        while batch:
            try:
                result, usage = models.summarize(db, endpoint, PROMPT, [_input(k, v) for k, v in batch.items()],
                                                 lambda: _verify(db, endpoint, batch))
                tokens += usage
                break
            except models.ModelError as exc:
                if exc.code != "protected":
                    raise
                current = settings.get(db)
                safe = {key: _safe_rows(db, rows, current) for key, rows in batch.items()}
                removed = sum(len(batch[k]) - len(safe[k]) for k in batch)
                if not removed:
                    raise
                counts["sensitive"] += removed
                batch = {k: v for k, v in safe.items() if v}
        if not batch:
            continue
        values = result.get("entries") if isinstance(result, dict) else result
        if not isinstance(values, list):
            raise models.ModelError("invalid_output")
        included.update(batch)
        seen = set()
        for value in values:
            entry = _valid_entry(value, batch)
            if entry is None or entry["thread"] in seen:
                counts["discarded"] += 1
                discarded.update(_discarded_ids(value, batch))
                continue
            seen.add(entry["thread"])
            entries.append(entry)
    counts["threads"] = len(included)
    counts["messages"] = sum(len(rows) for rows in included.values())
    return entries, included, sorted(discarded), {"total_tokens": tokens}


def _write_triage(db, path, specs, entry, rows):
    spec = specs.get(entry["source"])
    if not spec or spec["triage"] != "batch":
        return
    for row in rows:
        if row["id"] in entry["message_ids"]:
            target = runs.triage_target(db, row["id"], row["version"])
            if target:
                result = triage.Decision("action" if entry["needs_you"] else "info", "digest")
                runs.apply_triage(db, path, target, result)


def _linked(db, thread):
    return db.execute("""SELECT 1 FROM messages m JOIN item_messages im ON im.message_id=m.id
                         WHERE m.source=? AND m.account_id=? AND m.chat_id=? LIMIT 1""", thread).fetchone()


def _suggest(db, digest_id, entry, rows):
    thread = _thread(entry)
    if _linked(db, thread):
        return
    anchor = next(row for row in rows if row["id"] in entry["message_ids"])
    if db.execute("""SELECT 1 FROM messages WHERE source=? AND account_id=? AND chat_id=? AND direction='in'
                     AND material=1 AND bulk=0 AND sensitive=0 AND received_at>? LIMIT 1""",
                  (*thread, rows[0]["received_at"])).fetchone():
        return
    previous = db.execute("""SELECT s.*,m.received_at,m.rowid AS position FROM suggestions s
                             JOIN messages m ON m.id=s.anchor_message_id
                             WHERE s.source=? AND s.account_id=? AND s.chat_id=?
                             ORDER BY m.received_at DESC,m.rowid DESC LIMIT 1""", thread).fetchone()
    if previous:
        if previous["anchor_message_id"] == anchor["id"]:
            if previous["status"] == "open":
                db.execute("""UPDATE suggestions SET message_ids=?,title=?,ask=?,due_text=?,quote=?,digest_id=?
                              WHERE id=?""", (json.dumps(entry["message_ids"]), entry["headline"], entry["ask"],
                                             entry["due_text"], entry["quote"], digest_id, previous["id"]))
            entry["suggestion_id"] = previous["id"]
            return
        if previous["status"] == "dismissed" and anchor["received_at"] <= previous["decided_at"]:
            return
        if not db.execute("""SELECT 1 FROM messages WHERE id=? AND material=1 AND
                             (received_at,rowid)>(?,?)""",
                          (anchor["id"], previous["received_at"], previous["position"])).fetchone():
            return
        db.execute("UPDATE suggestions SET status='superseded',decided_at=? WHERE id=? AND status='open'",
                   (runs.now(), previous["id"]))
    suggestion_id = str(uuid4())
    db.execute("""INSERT INTO suggestions(id,source,account_id,chat_id,anchor_message_id,message_ids,
                  title,ask,due_text,quote,status,digest_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,'open',?,?)""",
               (suggestion_id, *thread, anchor["id"], json.dumps(entry["message_ids"]), entry["headline"],
                entry["ask"], entry["due_text"], entry["quote"], digest_id, runs.now()))
    entry["suggestion_id"] = suggestion_id


def _visible(db, entry, rows):
    if "suggestion_id" not in entry:
        latest = max(row["received_at"] for row in rows if row["id"] in entry["message_ids"])
        return not db.execute("""SELECT 1 FROM suggestions WHERE source=? AND account_id=? AND chat_id=?
                                 AND status='dismissed' AND decided_at>=?""", (*_thread(entry), latest)).fetchone()
    suggestion = db.execute("SELECT * FROM suggestions WHERE id=?", (entry["suggestion_id"],)).fetchone()
    if not suggestion or suggestion["status"] != "open" or _linked(db, _thread(entry)):
        return False
    entry["anchor_message_id"] = suggestion["anchor_message_id"]
    return True


def suggestion_data(db, row, current):
    ids = json.loads(row["message_ids"])
    cited = _latest_rows(db, [{"id": mid} for mid in ids])
    if any(protected(current, message) or message["bulk"] for message in cited):
        raise models.ModelError("protected")
    return {**row, "message_ids": ids}


def decide(path, suggestion_id, *, accept, **fields):
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM suggestions WHERE id=?", (suggestion_id,)).fetchone()
        if row is None:
            raise LookupError()
        if accept and row["status"] == "accepted":
            return {"item_id": row["item_id"]}
        if not accept and row["status"] == "dismissed":
            return {"status": "dismissed"}
        if row["status"] != "open" or _linked(db, _thread(row)):
            raise items.ChangeConflict("invalid_state")
        suggestion = suggestion_data(db, row, settings.get(db))
        if accept:
            item_id, learning = items.convert_suggestion(db, suggestion, **fields)
            status = "accepted"
        else:
            anchor = row["anchor_message_id"]
            version = db.execute("SELECT version FROM messages WHERE id=?", (anchor,)).fetchone()[0]
            learning = items.reclassify_in_transaction(db, anchor, version=version, category="info", **fields)
            status, item_id = "dismissed", None
        db.execute("UPDATE suggestions SET status=?,item_id=?,decided_at=? WHERE id=?",
                   (status, item_id, runs.now(), suggestion_id))
    if learning == "pending":
        learning = items.sync_after_commit(path, False)
    return {"item_id": item_id} if accept else {"status": status, "learning": learning}


def _generate(path, specs, task):
    endpoint = json.loads(task["basis"])["endpoint"]
    with connect(path) as db:
        threads, counts = _collect(db, date.fromisoformat(task["day"]))
        if endpoint is not None:
            selected = _budget(threads, counts)
            omitted = [r["id"] for k, rows in threads.items() if k not in selected for r in rows]
            entries, included, discarded, usage = _summarize(db, endpoint, selected, counts)
        else:
            entries, included, usage = _listing(threads, counts), threads, {}
            omitted, discarded = [], []
        db.execute("BEGIN IMMEDIATE")
        current = settings.get(db)
        if endpoint != models.summary_endpoint(db):
            raise models.ModelError("model_unconfigured")
        if endpoint is not None:
            safe_entries = []
            for entry in entries:
                rows = included[entry["thread"]]
                if len(_safe_rows(db, rows, current)) < len(rows):
                    counts["sensitive"] += 1
                    continue
                _write_triage(db, path, specs, entry, rows)
                if entry["needs_you"]:
                    _suggest(db, task["id"], entry, rows)
                safe_entries.append(entry)
            entries = safe_entries
        basis = dict(endpoint=endpoint, counts=counts, omitted=omitted, discarded=discarded,
                     threads={k: [r["id"] for r in rows] for k, rows in included.items()})
        db.execute("""UPDATE digests SET state='done',basis=json_set(?,'$.pending',json_extract(basis,'$.pending')),
                      entries=?,usage=?,finished_at=?
                      WHERE id=? AND state='running'""",
                   (json.dumps(basis), json.dumps(entries), json.dumps(usage), runs.now(), task["id"]))


def read(path, day):
    with connect(path) as db:
        db.execute("BEGIN")
        current = settings.get(db)
        last = db.execute("SELECT * FROM digests WHERE day=? ORDER BY rowid DESC LIMIT 1", (day.isoformat(),)).fetchone()
        done = db.execute("SELECT * FROM digests WHERE day=? AND state='done' ORDER BY rowid DESC LIMIT 1",
                          (day.isoformat(),)).fetchone()
        endpoint = models.summary_endpoint(db)
        entries, finished_at = [], None
        threads, live = _collect(db, day)
        counts = {**live, "threads": len(threads), "messages": sum(len(rows) for rows in threads.values())}
        if endpoint is None:
            entries = _listing(threads, counts)
            if done and not done["endpoint_id"]:
                finished_at = done["finished_at"]
        elif done and done["endpoint_id"]:
            basis = json.loads(done["basis"])
            counts, endpoint, finished_at = basis["counts"], basis["endpoint"], done["finished_at"]
            for entry in json.loads(done["entries"]):
                ids = basis["threads"][entry["thread"]]
                rows = _latest_rows(db, [{"id": mid} for mid in ids])
                if any(protected(current, row) or row["bulk"] for row in rows):
                    continue
                if not _visible(db, entry, rows):
                    continue
                if not entry.get("msg_time") and rows:
                    entry["msg_time"] = rows[0]["msg_time"]
                entries.append(entry)
        for key in ("sensitive", "bulk", "aside", "other"):
            counts[key] = live[key]
        first_use = db.execute("SELECT 1 FROM messages UNION ALL SELECT 1 FROM items LIMIT 1").fetchone() is None
        return dict(day=day.isoformat(), mode="list" if endpoint is None else "digest", endpoint=endpoint, first_use=first_use,
                    entries=entries, counts=counts, finished_at=finished_at, task=_task(last))


SUMMARY_PROMPT = (
    '总结本会话，返回 {"body":"300字以内的经过","open_points":[{"thread":"输入的会话标识",'
    '"text":"未决点","message_ids":["对应消息编号"],"quote":"所引单封原文连续片段"}]}。'
)


def _conversation(db, thread):
    rows = db.execute("""SELECT * FROM messages WHERE source=? AND account_id=? AND chat_id=?
                         ORDER BY received_at DESC,rowid DESC""", thread).fetchall()
    if not rows:
        raise LookupError()
    current = settings.get(db)
    if any(protected(current, row) for row in rows):
        raise models.ModelError("protected")
    return rows


def summary(path, thread, *, generate=False):
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE" if generate else "BEGIN")
        messages = _conversation(db, thread)
        row = db.execute("SELECT * FROM thread_summaries WHERE source=? AND account_id=? AND chat_id=?", thread).fetchone()
        endpoint = models.summary_endpoint(db)
        basis = json.loads(row["basis"]) if row else {}
        latest = messages[0]["id"]
        stale = bool(row and (basis["latest"] != latest or basis["count"] != len(messages)))
        if generate and (not row or row["state"] == "failed" or (row["state"] == "done" and stale)):
            if endpoint is None:
                raise models.ModelError("model_unconfigured")
            basis = dict(endpoint=endpoint, latest=latest, count=len(messages), discarded=0)
            row = db.execute("""INSERT INTO thread_summaries(source,account_id,chat_id,state,basis,endpoint_id,created_at)
                                VALUES (?,?,?,'queued',?,?,?) ON CONFLICT(source,account_id,chat_id) DO UPDATE SET
                                state='queued',basis=excluded.basis,endpoint_id=excluded.endpoint_id,body=NULL,
                                open_points='[]',error_code=NULL,created_at=excluded.created_at RETURNING *""",
                             (*thread, json.dumps(basis), endpoint["id"], runs.now())).fetchone()
            stale = False
        code = row["error_code"] if row else None
        return dict(state=row["state"] if row else None, body=row["body"] if row else None,
                    open_points=json.loads(row["open_points"]) if row else [], stale=stale,
                    created_at=row["created_at"] if row else None, count=len(messages),
                    endpoint=basis["endpoint"] if row else endpoint, configured=endpoint is not None,
                    failure=failures.classify(code) if code else None, discarded=basis.get("discarded", 0))


def _generate_thread(path, task):
    thread = _thread(task)
    with connect(path) as db:
        basis = json.loads(task["basis"])
        endpoint = basis["endpoint"]
        messages = _conversation(db, thread)
        basis.update(latest=messages[0]["id"], count=len(messages))
        key = _key(messages[0])
        selected = []
        remaining = CHAR_BUDGET - _length({"thread": key, "messages": []})
        for message in messages:
            if message["bulk"] or message["direction"] != "in":
                continue
            cost = _length(_input(key, [message], None)["messages"][0]) + 1
            if cost > remaining:
                continue
            selected.append(message)
            remaining -= cost
        if not selected:
            raise models.ModelError("invalid_state")

        def verify():
            _conversation(db, thread)
            if models.summary_endpoint(db) != endpoint:
                raise models.ModelError("model_unconfigured")

        result, _ = models.summarize(db, endpoint, SUMMARY_PROMPT, _input(key, selected, None), verify)
        if (not isinstance(result, dict) or not isinstance(result.get("body"), str)
                or not 0 < len(result["body"].strip()) <= 300 or not isinstance(result.get("open_points"), list)):
            raise models.ModelError("invalid_output")
        points = []
        for point in result["open_points"]:
            if (not _valid_quote(point, {key: selected}, None) or not isinstance(point.get("text"), str)
                    or not point["text"].strip()):
                basis["discarded"] += 1
                continue
            points.append({field: point[field] for field in ("text", "quote", "message_ids")})
        db.execute("BEGIN IMMEDIATE")
        verify()
        db.execute("""UPDATE thread_summaries SET state='done',body=?,open_points=?,basis=?,created_at=?
                      WHERE source=? AND account_id=? AND chat_id=? AND state='running'""",
                   (result["body"], json.dumps(points), json.dumps(basis), runs.now(), *thread))


class Worker:
    def __init__(self, path: Path, specs):
        self.path = path
        self.specs = specs
        self.signal = Event()
        self.stopping = Event()
        self.thread = Thread(target=self._work, name="summary", daemon=True)

    def start(self):
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE thread_summaries SET state='failed',error_code='interrupted'
                          WHERE state IN ('queued','running')""")
            db.execute("""UPDATE digests SET state='failed',error_code='interrupted',finished_at=?,
                          basis=json_remove(basis,'$.pending') WHERE state IN ('queued','running')""", (runs.now(),))
        self.thread.start()

    def close(self):
        self.stopping.set()
        self.signal.set()
        self.thread.join()

    def _claim(self):
        with connect(self.path) as db:
            day = date.today()
            latest = db.execute("SELECT * FROM digests WHERE day=? ORDER BY rowid DESC LIMIT 1", (day.isoformat(),)).fetchone()
            if latest and latest["state"] in ("done", "failed") and json.loads(latest["basis"]).get("pending"):
                current = settings.get(db)
                elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(latest["created_at"])
                if current["summary_endpoint_id"] and elapsed >= timedelta(minutes=current["digest.min_interval_minutes"]):
                    db.execute("BEGIN IMMEDIATE")
                    enqueue(db, day, automatic=True)
            if db.execute("SELECT 1 FROM thread_summaries WHERE state='queued'").fetchone():
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                return db.execute("""UPDATE thread_summaries SET state='running' WHERE rowid=(SELECT rowid FROM
                                   thread_summaries WHERE state='queued' ORDER BY created_at LIMIT 1) RETURNING *""").fetchone()
            if not db.in_transaction:
                if not db.execute("SELECT 1 FROM digests WHERE state='queued'").fetchone():
                    return None
                db.execute("BEGIN IMMEDIATE")
            return db.execute("""UPDATE digests SET state='running' WHERE id=(
                              SELECT id FROM digests WHERE state='queued' ORDER BY created_at LIMIT 1) RETURNING *""").fetchone()

    def _work(self):
        while not self.stopping.is_set():
            self.signal.clear()
            try:
                task = self._claim()
                if task is None:
                    self.signal.wait(1)
                    continue
                try:
                    if "day" in task.keys():
                        _generate(self.path, self.specs, task)
                    else:
                        _generate_thread(self.path, task)
                    continue
                except models.ModelError as exc:
                    code = exc.code
                except settings.VersionConflict:
                    code = "model_unconfigured"
                except Exception:
                    code = "storage_unavailable"
                with connect(self.path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    if "day" in task.keys():
                        db.execute("UPDATE digests SET state='failed',error_code=?,finished_at=? WHERE id=?",
                                   (code, runs.now(), task["id"]))
                    else:
                        db.execute("""UPDATE thread_summaries SET state='failed',error_code=?
                                      WHERE source=? AND account_id=? AND chat_id=?""", (code, *_thread(task)))
            except sqlite3.DatabaseError:
                self.signal.wait(1)
