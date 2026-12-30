import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from chengtai import items, models
from chengtai.db import connect
from run_helpers import wait_for
from test_digest import DigestCase
from test_models import reply


SUGGESTIONS = "/api/suggestions"
SUMMARY = "/api/threads/summary"
THREAD = dict(source="sample", account_id="unit", chat_id="one")


class SuggestionsTest(DigestCase):
    def suggestions(self, status="open"):
        return self.client.get(SUGGESTIONS, params={"status": status}).json()["items"]

    def test_accept_explicit_conversion_is_atomic_idempotent_and_links_all_references(self):
        older, anchor = self.send(), self.send()
        self.enable()
        response = self.response(self.entry(older, anchor))
        self.generate(response)
        result = self.generate(response)
        suggestion, = self.suggestions()
        self.assertEqual(suggestion["anchor_message_id"], anchor)
        self.assertEqual(result["entries"][0]["suggestion_id"], suggestion["id"])
        url = SUGGESTIONS + "/" + suggestion["id"] + "/accept"
        data = dict(kind="task", title="核对项目", due_at="2027-01-02T08:00:00+00:00")
        with patch.object(items, "attach", side_effect=ValueError()):
            self.assertEqual(self.client.post(url, json=data).json()["code"], "invalid_input")
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM items").fetchone()[0], 0)
        with ThreadPoolExecutor(2) as pool:
            receipts = list(pool.map(lambda _: self.client.post(url, json=data).json(), range(2)))
        self.assertEqual(receipts[0]["item_id"], receipts[1]["item_id"])
        item = self.client.get("/api/items/" + receipts[0]["item_id"]).json()
        self.assertEqual((item["kind"], item["title"], item["due_at"]), ("task", "核对项目", data["due_at"]))
        self.assertCountEqual([(m["id"],m["role"],m["linked_by"]) for m in item["messages"]],
                              [(anchor,"primary","user"), (older,"related","user")])
        self.assertEqual(len(self.suggestions("accepted")), 1)
        new = self.send()
        self.generate(self.response(self.entry(new)))
        self.assertFalse(self.suggestions())
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM items").fetchone()[0], 1)

    def test_dismiss_records_evidence_and_requires_new_material_anchor(self):
        first = self.send()
        self.enable()
        self.generate(self.response(self.entry(first)))
        old, = self.suggestions()
        url = SUGGESTIONS + "/" + old["id"] + "/dismiss"
        for _ in range(2):
            result = self.client.post(url, json={"learn":"once", "term":"审核", "scope":"chat"})
            self.assertEqual(result.status_code, 200)
        self.assertFalse(self.suggestions())
        with connect(self.path) as db:
            self.assertEqual(tuple(db.execute("SELECT category,reason FROM messages").fetchone()), ("info", "manual"))
            self.assertEqual(db.execute("SELECT count(*) FROM learning_evidence").fetchone()[0], 1)
        self.send("收到")
        self.assertFalse(self.generate(self.response(self.entry(first)))["entries"])
        self.assertFalse(self.generate(self.response(self.entry(first, needs_you=False)))["entries"])
        second = self.send()
        self.assertTrue(self.generate(self.response(self.entry(second, needs_you=False)))["entries"])
        self.generate(self.response(self.entry(second)))
        new, = self.suggestions()
        third = self.send()
        self.assertFalse(self.suggestions())
        self.assertEqual(self.suggestions("superseded")[0]["id"], new["id"])
        self.generate(self.response(self.entry(third)))
        self.assertEqual(self.suggestions()[0]["anchor_message_id"], third)
        self.assertEqual(self.suggestions("superseded")[0]["id"], new["id"])
        result = self.client.post(SUGGESTIONS + "/" + new["id"] + "/accept", json={"kind":"todo", "title":"待办"})
        self.assertEqual(result.json()["code"], "invalid_state")

    def test_same_anchor_uses_latest_references_and_dismiss_reuses_always(self):
        first, second = self.send(), self.send()
        self.enable()
        self.generate(self.response(self.entry(second)))
        original, = self.suggestions()
        self.generate(self.response(self.entry(first, second)))
        updated, = self.suggestions()
        self.assertEqual(original["id"], updated["id"])
        self.assertCountEqual(updated["message_ids"], [first, second])
        result = self.client.post(SUGGESTIONS + "/" + original["id"] + "/dismiss",
                                  json={"learn":"always", "scope":"source", "term":"审核"})
        self.assertEqual(result.json()["learning"], "saved")
        self.assertIn("sample | 审核 | 无需处理 | 亲口", self.client.get("/api/settings/learned").json()["content"])

    def test_existing_item_and_later_protection_block_suggestions(self):
        linked = self.send()
        self.client.post(f"/api/messages/{linked}/classify", json={"version":1,"category":"action","as_todo":True})
        another = self.send()
        other = self.send(chat="two")
        self.enable()
        self.generate(self.response(self.entry(another), self.entry(other, chat="two")))
        candidate, = self.suggestions()
        self.assertEqual(candidate["anchor_message_id"], other)
        self.select(sensitive_keywords=["审核"])
        self.assertFalse(self.suggestions())
        self.assertFalse(self.client.get("/api/digest").json()["entries"])
        result = self.client.post(SUGGESTIONS + "/" + candidate["id"] + "/accept", json={"kind":"todo", "title":"待办"})
        self.assertEqual(result.json()["code"], "protected")

    def test_thread_summary_on_demand_validates_points_and_marks_cache_stale(self):
        first = self.send()
        self.send("新的细节")
        self.send("通知排除", bulk=True)
        self.enable()
        self.assertFalse(self.client.get(SUMMARY, params=THREAD).json()["body"])
        self.assertEqual(len(self.model.calls), 0)
        point = dict(text="谁审核", message_ids=[first], quote="审核 清单", thread="sample/unit/one")
        self.model.responses.append((200, reply(json.dumps(dict(body="已收到清单", open_points=[
            point, dict(point, quote="伪造"), dict(point, message_ids=["fake"]), dict(point, thread="wrong")] )))))
        result = self.client.post(SUMMARY, json=THREAD)
        self.assertEqual(result.status_code, 202)

        def finished():
            data = self.client.get(SUMMARY, params=THREAD).json()
            return data if data["state"] == "done" else None

        data = wait_for(finished)
        self.assertEqual(data["body"], "已收到清单")
        self.assertEqual(len(data["open_points"]), 1)
        self.assertEqual(data["discarded"], 3)
        self.assertFalse(data["stale"])
        self.assertEqual(len(self.model.calls), 1)
        self.assertNotIn("通知排除", self.model.calls[0][4]["messages"][-1]["content"])
        self.select(summary_endpoint_id=None)
        self.send("又一条")
        self.assertTrue(finished()["stale"])
        self.assertEqual(len(self.model.calls), 1)

    def test_summary_rejects_excess_length_and_no_endpoint_never_calls(self):
        self.send()
        self.assertEqual(self.client.post(SUMMARY, json=THREAD).json()["code"], "model_unconfigured")
        self.assertFalse(self.model.calls)
        self.enable()
        self.model.responses.append((200, reply(json.dumps(dict(body="甲"*301, open_points=[])))))
        self.client.post(SUMMARY, json=THREAD)
        failure = wait_for(lambda: self.client.get(SUMMARY, params=THREAD).json()["failure"])
        self.assertEqual(failure["code"], "invalid_output")

    def test_summary_reads_full_nonbulk_messages_including_asides_within_budget(self):
        first = self.send("甲" * 1800 + "原文末尾")
        self.send("谢谢")
        self.enable()
        point = dict(thread="sample/unit/one", text="未决问题", quote="原文末尾", message_ids=[first])
        self.model.responses.append((200, reply(json.dumps(dict(body="已读", open_points=[point])))))
        self.client.post(SUMMARY, json=THREAD)
        wait_for(lambda: self.client.get(SUMMARY, params=THREAD).json()["body"])
        self.assertTrue("原文末尾" in self.model.calls[0][4]["messages"][-1]["content"])
        self.assertTrue("谢谢" in self.model.calls[0][4]["messages"][-1]["content"])
        self.assertEqual(self.client.get(SUMMARY, params=THREAD).json()["discarded"], 0)

    def test_protected_thread_and_protection_just_before_request_zero_calls(self):
        self.send()
        self.send("普通", sender="新涉密词")
        self.send("旧消息", chat="two", sensitive=True)
        self.enable()
        result = self.client.post(SUMMARY, json=dict(THREAD, chat_id="two"))
        self.assertEqual((result.status_code, result.json()["code"]), (403,"protected"))
        real = models.chat

        def protect(*args, **kwargs):
            self.select(sensitive_keywords=["新涉密词"])
            return real(*args, **kwargs)

        def failed():
            with connect(self.path) as db:
                return db.execute("SELECT error_code FROM thread_summaries WHERE state='failed'").fetchone()

        with patch.object(models, "chat", side_effect=protect):
            self.assertEqual(self.client.post(SUMMARY, json=THREAD).status_code, 202)
            self.assertEqual(wait_for(failed)[0], "protected")
        self.assertEqual(len(self.model.calls), 0)
