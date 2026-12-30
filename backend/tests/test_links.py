from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from chengtai.db import connect
from chengtai.inbox import Incoming, ingest
from test_executor import ModelCase, answer
from test_runs import prepare


class LinkCase(ModelCase):
    def receive(self, content, **options):
        fields = dict(source="feishu", account_id="work", chat_id="team", external_id=str(uuid4()), sender="林岚")
        return ingest(self.path, Incoming(**{**fields, **options}, content=content))

    def message(self, receipt):
        return self.client.get("/api/messages/" + receipt["id"]).json()

    def classify(self, receipt, **fields):
        return self.client.post("/api/messages/" + receipt["id"] + "/classify",
                                json={"version": self.message(receipt)["version"], **fields})

    def convert(self, receipt, kind="todo"):
        self.classify(receipt, category="action", **{"as_" + kind: True}).raise_for_status()
        return "/api/items/" + self.message(receipt)["item"]["id"]

    def link(self, url, receipt, **extra):
        payload = {"message_id": receipt["id"], "version": self.client.get(url).json()["version"], **extra}
        return self.client.post(url + "/messages", json=payload)

    def unlink(self, url, receipt):
        return self.client.delete(url + "/messages/" + receipt["id"],
                                  params={"version": self.client.get(url).json()["version"]})


class LinkTest(LinkCase):
    def test_two_items_three_letters_and_manual_material_changes(self):
        first = self.receive("请确认上线清单")
        second = self.receive("请回复采购单", sender="王敏")
        later = self.receive("清单改到 15 点半回复")
        url = self.convert(first, "task")
        self.convert(second)
        self.assertEqual(self.client.get("/api/items").json()["total"], 2)
        self.assertIsNone(self.message(later)["item"])
        self.assertEqual([c["id"] for c in self.message(later)["candidates"]], [url.split("/")[-1]])
        self.assertEqual(self.link(url, later).json()["context_version"], 2)
        self.assertEqual(len(self.client.get(url).json()["messages"]), 2)
        self.assertEqual(self.unlink(url, first).status_code, 409)
        for material, version in [(False, 3), (False, 3), (True, 4)]:
            self.classify(later, material=material).raise_for_status()
            self.assertIsNone(self.message(later)["category"])
            self.assertEqual(self.client.get(url).json()["context_version"], version)
        self.assertEqual(self.unlink(url, later).json()["context_version"], 5)
        self.assertIsNone(self.message(later)["item"])
        self.assertEqual(len(self.model.calls), 0)

    def test_only_substantive_inbound_messages_change_context(self):
        url = self.convert(self.receive("收到，谢谢"))
        for content, direction in [(" Ｏｋ！", "in"), ("好的。辛苦了", "in"), ("了解", "in"),
                                   ("请回复", "out"), ("请回复", "system")]:
            letter = self.receive(content, direction=direction)
            self.assertIs(self.message(letter)["material"], False)
            self.assertEqual(self.link(url, letter).json()["context_version"], 0)
            if direction != "in":
                self.assertEqual(self.classify(letter, material=True).status_code, 422)
            self.assertEqual(self.unlink(url, letter).json()["context_version"], 0)
        for content in ["谢谢，请核对", "收到，改期", "收到" * 7]:
            self.assertIs(self.message(self.receive(content))["material"], True)
        self.assertEqual(len(self.model.calls), 0)

    def test_reply_identity_dedup_and_protection(self):
        url = self.convert(self.receive("请核对", external_id="root", sender_id="1"))
        for other in [{"chat_id": "other"}, {"account_id": "other"}, {"source": "other"}]:
            letter = self.receive("收到", reply_to="root", **other)
            self.assertIsNone(letter["item_id"])
            self.assertFalse(self.message(letter)["candidates"])
        self.assertFalse(self.message(self.receive("新消息", sender_id="2"))["candidates"])
        for replay in [False, True]:
            letter = self.receive("改到周五", reply_to="root", external_id="reply", sensitive=True)
            self.assertEqual(letter["item_id"], url.split("/")[-1])
            self.assertEqual(letter["replayed"], replay)
        item = self.client.get(url).json()
        self.assertTrue(item["sensitive"])
        self.assertTrue(all(m["sensitive"] for m in item["messages"]))
        self.assertEqual(item["context_version"], 2)
        self.assertEqual(len(self.model.calls), 0)

    def test_concurrent_links_and_confirmed_merge(self):
        url = self.convert(self.receive("请核对合同"))
        later = self.receive("请核对时间")
        old = self.convert(later)
        with connect(self.path) as db:
            db.execute("UPDATE items SET origin='auto', touched=0 WHERE id=?", (old.split("/")[-1],))
        self.assertEqual(self.link(url, later).json()["code"], "confirm_merge")
        self.assertEqual(self.client.get(old).json()["status"], "pending")
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.link(url, later, confirm_merge=True, version=1), range(2)))
        self.assertEqual([r.json()["context_version"] for r in replies], [2, 2])
        self.assertEqual(self.client.get(old).json()["skip_reason"], "merged")
        self.assertEqual(self.link(url, self.receive("其他"), version=1).json()["code"], "stale_version")


class ContextTest(LinkCase):
    def setUp(self):
        super().setUp()
        self.configure(True)
        self.url = prepare(self.client)
        self.run = self.run_task(self.url, answer(True))

    def propose(self, **fields):
        return self.client.post("/api/operations", json={
            "kind": "verdict.decide", "target_kind": "item", "target_id": self.url.split("/")[-1],
            "params": {"action": "accept", "closed": False, "run_id": self.run["id"], "checklist": ["a"],
                       "artifact_id": self.run["artifacts"][0]["id"], **fields},
        })

    def confirm(self, proposal):
        return self.client.post("/api/operations/" + proposal.json()["id"] + "/confirm").json()

    def test_aside_title_and_deadline_leave_proposal_valid(self):
        pending = self.propose()
        link = self.link(self.url, self.receive("收到，谢谢")).json()
        self.assertEqual(link["context_version"], 0)
        self.client.post(self.url + "/actions", json={"action": "edit", "version": link["version"],
                         "title": "新标题", "due_at": "2027-01-01T00:00:00Z"}).raise_for_status()
        self.client.post(self.url + "/actions", json={"action": "wait", "version": link["version"] + 1,
                         "waiting_who": "林岚", "waiting_what": "确认"}).raise_for_status()
        self.assertEqual(self.confirm(pending)["status"], "done")

    def test_new_letter_invalidates_proposal_until_checked(self):
        pending = self.propose()
        self.link(self.url, self.receive("收到，谢谢")).raise_for_status()
        change = self.receive("改到 15 点半回复")
        self.assertEqual(self.link(self.url, change).json()["context_version"], 1)
        self.assertEqual(self.confirm(pending)["code"], "context_changed")
        card, = self.client.get("/api/review").json()["items"]
        self.assertEqual(card["stale"], ["context_changed"])
        self.assertEqual([m["content"] for m in card["changed_messages"]], ["改到 15 点半回复"])
        self.assertEqual(self.propose().json()["code"], "context_changed")
        self.assertEqual(self.propose(acknowledged_context=0).json()["code"], "context_changed")
        self.assertEqual(self.confirm(self.propose(acknowledged_context=1))["status"], "done")
        self.assertEqual(self.client.get(self.url).json()["verdicts"][0]["context_version"], 1)

    def test_rerun_uses_new_context(self):
        self.link(self.url, self.receive("下周三见")).raise_for_status()
        self.assertEqual(self.run_task(self.url, answer(True))["context_version"], 1)
        self.assertFalse(self.client.get("/api/review").json()["items"][0]["stale"])

    def test_rerun_identifies_only_new_material_for_the_brief(self):
        self.link(self.url, self.receive("请核对内部备忘")).raise_for_status()
        self.run_task(self.url, answer(True))
        new = self.receive("改到明天")
        self.link(self.url, new).raise_for_status()
        self.link(self.url, self.receive("收到")).raise_for_status()
        item = self.client.get(self.url).json()
        self.assertEqual([m["id"] for m in item["messages"] if m["new_material"]], [new["id"]])
        self.assertEqual(item["brief"]["inputs"], [])
