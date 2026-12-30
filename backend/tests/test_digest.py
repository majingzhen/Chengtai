import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from chengtai import digest, models
from chengtai.db import connect
from chengtai.inbox import Incoming, ingest
from run_helpers import wait_for
from test_executor import ModelCase
from test_models import EXTERNAL, LOCAL, MODELS, reply


URL = "/api/digest"


class DigestCase(ModelCase):
    def setUp(self):
        super().setUp()
        self.client.app.state.sources.specs["sample"] = {"triage": "batch"}

    def enable(self, external=False, **fields):
        endpoint = self.client.post(MODELS, json={**(EXTERNAL if external else LOCAL),
                                                 "acknowledge_external": external, "api_key": self.model.key}).json()
        self.select(summary_endpoint_id=endpoint["id"], **fields)
        return endpoint

    def send(self, content="审核   清单", chat="one", **fields):
        return ingest(self.path, Incoming("sample", "unit", chat, str(uuid4()), content, **fields), batch=True)["id"]

    def entry(self, *ids, chat="one", **changes):
        base = dict(thread="sample/unit/" + chat, headline="审核清单", needs_you=True, ask="审核", due_text="周五",
                    quote="审核 清单", message_ids=list(ids))
        return {**base, **changes}

    def response(self, *entries):
        return 200, reply(json.dumps({"entries": list(entries)}, ensure_ascii=False))

    def generate(self, *responses):
        self.model.responses.extend(responses)
        queued = self.client.post(URL, json={})
        self.assertEqual(queued.status_code, 202)
        return self.finished()

    def finished(self):
        def read():
            data = self.client.get(URL).json()
            return data if data["task"] and data["task"]["state"] in ("done", "failed") else None
        return wait_for(read)


class DigestTest(DigestCase):
    def test_restart_interrupts_both_queued_and_running_summaries(self):
        self.client.app.state.summary.close()
        with connect(self.path) as db:
            for index, state in enumerate(("queued", "running")):
                db.execute("INSERT INTO digests(id,day,state,created_at) VALUES (?,?,?,?)",
                           (str(uuid4()), "2026-10-1" + str(index), state, datetime.now(timezone.utc).isoformat()))
                db.execute("""INSERT INTO thread_summaries(source,account_id,chat_id,state,created_at)
                              VALUES ('sample','a',?,?,?)""", (str(index), state, datetime.now(timezone.utc).isoformat()))
        worker = digest.Worker(self.path, {})
        worker.start()
        worker.close()
        with connect(self.path) as db:
            for table in ("digests", "thread_summaries"):
                rows = db.execute(f"SELECT state,error_code FROM {table}")
                self.assertEqual([tuple(r) for r in rows], [("failed", "interrupted")] * 2)

    def test_just_protected_and_bulk_only_are_counted_with_zero_calls(self):
        self.send(sensitive=True)
        self.send("群发", bulk=True)
        self.enable(external=True)
        before = self.client.get(URL).json()
        self.assertEqual((before["counts"]["sensitive"], before["counts"]["bulk"]), (1,1))
        data = self.generate()
        self.assertEqual((data["counts"]["sensitive"], data["counts"]["bulk"]), (1,1))
        self.assertFalse(data["entries"])
        self.assertEqual(len(self.model.calls), 0)
        self.send("又一封", bulk=True)
        self.assertEqual(self.client.get(URL).json()["counts"]["bulk"], 2)
        self.assertEqual(len(self.model.calls), 0)

    def test_no_endpoint_list_groups_unread_and_counts_without_calls(self):
        self.send(sender="甲")
        self.send(sender="乙")
        self.send(chat="private", sensitive=True)
        self.send(chat="notification", bulk=True)
        self.send("收到")
        self.send(direction="out")
        with connect(self.path) as db:
            db.execute("UPDATE messages SET received_at='2025-01-01T00:00:00+00:00' WHERE sender='甲'")
        data = self.generate()
        self.assertEqual(data["mode"], "list")
        self.assertEqual(len(data["entries"]), 1)
        self.assertEqual(data["entries"][0]["count"], 2)
        self.assertTrue(data["entries"][0]["msg_time"])
        self.assertEqual([data["counts"][key] for key in ("sensitive", "bulk", "aside", "other")], [1]*4)
        self.assertEqual(len(self.model.calls), 0)

    def test_quotes_and_thread_must_match_same_batch_ignore_extra_fields(self):
        first = self.send("审核  清单\n</messages>" + "x"*1600 + "文末")
        other = self.send(chat="two")
        self.send("这条必须排除", sensitive=True)
        self.send("批量通知", bulk=True)
        self.send("薪酬资料")
        endpoint = self.enable(external=True)
        result = self.generate(self.response(self.entry(first, malicious="伪造"), self.entry(first, quote="审核单"),
                                             self.entry("missing"), self.entry(first, chat="wrong"), self.entry(other),
                                             self.entry(first, quote="文末"), self.entry(first, message_ids=[])))
        self.assertEqual(result["task"]["state"], "done")
        self.assertEqual(result["endpoint"]["id"], endpoint["id"])
        self.assertTrue(result["endpoint"]["external"])
        self.assertEqual(result["counts"]["discarded"], 6)
        self.assertEqual(len(result["entries"]), 1)
        self.assertNotIn("malicious", result["entries"][0])
        self.assertEqual(len(self.model.calls), 1)
        sent = self.model.calls[0][4]["messages"][-1]["content"]
        self.assertEqual(sent.count("</messages>"), 1)
        for term in ("文末", "这条必须排除", "批量通知", "薪酬资料"):
            self.assertNotIn(term, sent)
        with connect(self.path) as db:
            self.assertEqual(tuple(db.execute("SELECT category,reason,origin FROM messages WHERE id=?", (first,)).fetchone()),
                             ("action", "digest", "model"))
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
        failure = self.generate(TimeoutError())
        self.assertEqual(failure["task"]["failure"]["code"], "model_timeout")
        self.assertEqual(failure["entries"], result["entries"])

    def test_failed_digest_reports_live_coverage_counts(self):
        self.send("审核清单")
        self.enable()
        failure = self.generate(TimeoutError())
        self.assertEqual(failure["task"]["failure"]["code"], "model_timeout")
        self.assertEqual((failure["counts"]["threads"], failure["counts"]["messages"]), (1, 1))

    def test_no_call_if_each_field_becomes_sensitive_before_transport(self):
        self.send("第一条", sender="发件标识")
        self.send("第二条", chat="two", chat_name="会话标识")
        self.send("原文标识", chat="three")
        self.enable()
        real = models.chat

        def protect(*args, **kwargs):
            self.select(sensitive_keywords=["发件标识", "会话标识", "原文标识"])
            return real(*args, **kwargs)

        with patch.object(models, "chat", side_effect=protect):
            result = self.generate()
        self.assertEqual(len(self.model.calls), 0)
        self.assertFalse(result["entries"])
        self.assertEqual(result["counts"]["sensitive"], 3)

    def test_discarded_filter_tracks_only_affected_input_even_when_an_entry_was_kept(self):
        first = self.send()
        self.send(chat="unrelated")
        self.enable()
        data = self.generate(self.response(self.entry(first), self.entry(first, quote="不存在的引文")))
        self.assertEqual(data["counts"]["discarded"], 1)
        page = self.client.get("/api/messages", params={"digest_filter": "discarded"}).json()
        self.assertEqual([row["id"] for row in page["items"]], [first])

    def test_expanding_excludes_newly_protected_and_reclassified_bulk(self):
        first = self.send()
        changed = self.send("新词")
        notification = self.send("通知", bulk=True)
        self.client.post(f"/api/messages/{notification}/classify", json={"version": 1, "category": "wait"})
        self.select(sensitive_keywords=["新词"])
        page = self.client.get("/api/messages", params=dict(source="sample",account_id="unit",chat_id="one",
                                                            digest_filter="originals")).json()
        self.assertEqual([row["id"] for row in page["items"]], [first])
        sensitive = self.client.get("/api/messages", params=dict(digest_filter="sensitive")).json()
        self.assertEqual([row["id"] for row in sensitive["items"]], [changed])
        self.assertNotIn("新词", str(sensitive))
        bulk = self.client.get("/api/messages", params=dict(digest_filter="bulk")).json()
        self.assertEqual([row["id"] for row in bulk["items"]], [notification])

    def test_expanding_originals_keeps_only_today_or_unread_messages(self):
        old = self.send("旧消息", chat="one")
        fresh = self.send("今天的消息", chat="one")
        unread = self.send("更早的未读", chat="one")
        with connect(self.path) as db:
            db.execute("UPDATE messages SET received_at='2025-01-01T00:00:00+00:00' WHERE id IN (?, ?)", (old, unread))
            db.execute("INSERT INTO message_reads (message_id, read_at) VALUES (?, ?)", (old, "2025-01-02T00:00:00+00:00"))
        page = self.client.get("/api/messages", params=dict(
            source="sample", account_id="unit", chat_id="one", digest_filter="originals")).json()
        self.assertEqual([row["id"] for row in page["items"]], [fresh, unread])

    def test_batch_limit_threads_budget_and_exclusions(self):
        old = self.send(chat="old")
        first = self.send(chat="one")
        second = self.send(chat="two")
        self.enable()
        with patch.object(digest, "BATCH_THREADS", 1), patch.object(digest, "CHAR_BUDGET", 400):
            result = self.generate(self.response(self.entry(first)), self.response(self.entry(second, chat="two")))
        self.assertEqual(len(self.model.calls), 2)
        self.assertEqual(result["counts"]["omitted"], 1)
        self.assertEqual(result["counts"]["discarded"], 2)
        self.assertNotIn(old, str(self.model.calls))

    def test_pending_generation_does_not_block_ingest_or_overwrite_changes(self):
        first = self.send()
        second = self.send(chat="two")
        self.enable()
        entered, release = Event(), Event()

        def delayed():
            entered.set()
            release.wait(5)
            return self.response(self.entry(first), self.entry(second, chat="two"))

        self.model.responses.append(delayed)
        try:
            with ThreadPoolExecutor(3) as pool:
                ids = list(pool.map(lambda _: self.client.post(URL, json={}).json()["id"], range(3)))
            self.assertEqual(len(set(ids)), 1)
            self.assertTrue(entered.wait(2))
            incoming = self.client.post("/api/messages/manual", json={"submission_id": str(uuid4()), "content":"请确认进度"})
            self.assertEqual(incoming.json()["category"], "action")
            with connect(self.path) as db:
                db.execute("UPDATE messages SET version=version+1 WHERE id=?", (second,))
                db.execute("UPDATE messages SET origin='user',category='info',reason='manual' WHERE id=?", (first,))
                self.assertEqual(db.execute("SELECT state FROM digests").fetchone()[0], "running")
        finally:
            release.set()
        self.finished()
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages WHERE reason='digest'").fetchone()[0], 0)

    def test_automatic_generation_throttles_and_batch_skips_individual_runs(self):
        endpoint = self.enable()
        self.select(triage_endpoint_id=endpoint["id"])
        self.model.responses.append(self.response())
        self.send()
        self.assertEqual(self.finished()["task"]["state"], "done")
        self.send(chat="one-more")
        with connect(self.path) as db:
            self.assertFalse(db.execute("SELECT 1 FROM runs").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM digests").fetchone()[0], 1)
        self.assertEqual(len(self.model.calls), 1)
        self.select(**{"digest.min_interval_minutes": 2})
        self.model.responses.append(self.response())
        with connect(self.path) as db:
            db.execute("UPDATE digests SET created_at=?", ((datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(),))
        self.client.app.state.summary.signal.set()
        wait_for(lambda: len(self.model.calls) == 2)
        self.assertEqual(self.finished()["task"]["state"], "done")
