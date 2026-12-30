from uuid import uuid4

from chengtai.inbox import Incoming, ingest
from test_links import LinkCase


class FollowupTest(LinkCase):
    def mail(self, content, threaded=True, **options):
        fields = dict(source="mail", account_id="me@example.com", chat_id="root", external_id=str(uuid4()),
                      sender="林岚", sender_id="lin@example.com")
        return ingest(self.path, Incoming(**{**fields, **options}, content=content), batch=True, threaded=threaded)

    def item(self, url):
        return self.client.get(url).json()

    def act(self, url, action, **fields):
        return self.client.post(url + "/actions", json={"version": self.item(url)["version"], "action": action, **fields})

    def test_reply_to_my_own_mail_joins_the_only_open_item(self):
        url = self.convert(self.mail("订单导出报错，麻烦看一下", external_id="root"))
        reply = self.mail("按你说的试过了，仍然报错", reply_to="sent-by-me")
        self.assertEqual(reply["item_id"], url.split("/")[-1])
        self.assertEqual(self.item(url)["context_version"], 2)
        # 群聊会话里引用一条没见过的消息，不能据此归入事项。
        self.assertIsNone(self.mail("另一件事请看看", threaded=False, reply_to="unknown")["item_id"])
        self.assertIsNone(self.mail("同一会话的新来信，没有回复关系")["item_id"])
        self.assertIsNone(self.mail("自动回复：我正在休假", reply_to="sent-by-me", bulk=True)["item_id"])
        self.assertIsNone(self.mail("别的会话里的回复", chat_id="other", reply_to="sent-by-me")["item_id"])

    def test_ambiguous_thread_is_left_to_the_user_and_open_item_wins_over_done(self):
        first = self.convert(self.mail("订单导出报错，麻烦看一下", external_id="root"))
        second = self.convert(self.mail("另外报表也打不开了"))
        self.assertIsNone(self.mail("仍然不行，请再看看", reply_to="sent-by-me")["item_id"])
        self.act(first, "complete").raise_for_status()
        self.assertEqual(self.mail("仍然不行，请再看看", reply_to="sent-by-me")["item_id"], second.split("/")[-1])

    def test_done_item_reports_followup_and_can_be_reopened(self):
        url = self.convert(self.mail("订单导出报错，麻烦看一下", external_id="root"))
        self.act(url, "complete").raise_for_status()
        self.mail("好的，谢谢", reply_to="root")
        self.assertIsNone(self.item(url)["woke_message_id"])
        reply = self.mail("问题又出现了，麻烦再看看", reply_to="root")
        self.assertEqual((self.item(url)["status"], self.item(url)["woke_message_id"]), ("done", reply["id"]))
        row, = self.client.get("/api/today").json()["woke"]
        self.assertEqual((row["status"], row["woke_sender"], row["woke_message_id"]), ("done", "林岚", reply["id"]))
        self.act(url, "reopen").raise_for_status()
        self.assertEqual((self.item(url)["status"], self.item(url)["woke_message_id"]), ("in_progress", None))
        self.assertEqual(self.client.get("/api/today").json()["woke"], [])
        self.assertEqual(self.act(url, "reopen").json()["code"], "invalid_state")

    def test_done_followup_can_be_dismissed_and_completion_clears_old_wake(self):
        url = self.convert(self.mail("订单导出报错，麻烦看一下", external_id="root"))
        self.act(url, "wait", waiting_who="林岚").raise_for_status()
        self.mail("日志已经发你了，请看", reply_to="root")
        self.assertEqual(len(self.client.get("/api/today").json()["woke"]), 1)
        self.act(url, "complete").raise_for_status()
        self.assertEqual(self.client.get("/api/today").json()["woke"], [])
        self.mail("问题又出现了，麻烦再看看", reply_to="root")
        self.assertEqual(len(self.client.get("/api/today").json()["woke"]), 1)
        self.act(url, "stop_waiting").raise_for_status()
        self.assertEqual(self.client.get("/api/today").json()["woke"], [])
        self.assertEqual(self.item(url)["status"], "done")
