from test_links import LinkCase


class WaitingTest(LinkCase):
    def setUp(self):
        super().setUp()
        self.url = self.convert(self.receive("请核对排期", external_id="root", sender_id="lin"))

    def detail(self):
        return self.client.get(self.url).json()

    def act(self, action="wait", **fields):
        return self.client.post(self.url + "/actions", json={
            "version": self.detail()["version"], "action": action, **fields,
        })

    def test_waiting_is_orthogonal_and_only_user_ends_it(self):
        self.act(waiting_who="林岚", waiting_what="确认排期", waiting_who_id="lin").raise_for_status()
        item = self.detail()
        self.assertEqual((item["status"], item["context_version"], item["version"]), ("pending", 1, 2))
        self.assertTrue(item["waiting_since"])
        self.assertEqual(self.client.get("/api/items?waiting=true").json()["total"], 1)
        for content, sender, identity in [("收到，谢谢", "林岚", "lin"), ("明天", "林岚", "other"), ("后天", "王敏", "wang")]:
            self.receive(content, sender=sender, sender_id=identity, reply_to="root")
            self.assertIsNone(self.detail()["woke_message_id"])
        reply = self.receive("排期改到周一", sender="新名字", sender_id="lin", reply_to="root")
        self.assertEqual(self.detail()["woke_message_id"], reply["id"])
        self.receive("周二", sender="王敏", reply_to="root")
        woke = self.detail()
        self.assertEqual(woke["waiting_who"], "林岚")
        self.assertEqual(woke["woke_message_id"], reply["id"])
        self.act().raise_for_status()
        self.assertIsNone(self.detail()["woke_message_id"])
        self.assertEqual(self.detail()["waiting_who_id"], "lin")
        self.assertEqual(self.detail()["waiting_what"], "确认排期")
        self.assertEqual(self.detail()["context_version"], woke["context_version"])
        self.act("stop_waiting").raise_for_status()
        stopped = self.detail()
        for field in ["waiting_who", "waiting_who_id", "waiting_since", "waiting_what", "woke_message_id"]:
            self.assertIsNone(stopped[field])
        self.assertEqual(stopped["context_version"], woke["context_version"])
        self.assertEqual(self.client.get("/api/items?waiting=true").json()["total"], 0)
        self.assertEqual(len(self.model.calls), 0)

    def test_name_fallback_relabel_and_unlink(self):
        self.act(waiting_who="林岚", waiting_what="回复").raise_for_status()
        reply = self.receive("好的")
        self.link(self.url, reply).raise_for_status()
        self.assertIsNone(self.detail()["woke_message_id"])
        self.classify(reply, material=True).raise_for_status()
        self.assertEqual(self.detail()["woke_message_id"], reply["id"])
        self.classify(reply, material=False).raise_for_status()
        self.assertIsNone(self.detail()["woke_message_id"])
        change = self.receive("有调整")
        self.link(self.url, change).raise_for_status()
        self.assertEqual(self.detail()["woke_message_id"], change["id"])
        self.unlink(self.url, change).raise_for_status()
        self.assertIsNone(self.detail()["woke_message_id"])
        self.assertEqual(self.detail()["waiting_who"], "林岚")

    def test_relabelling_a_message_already_linked_before_waiting_does_not_wake(self):
        old = self.receive("收到", reply_to="root")
        self.act(waiting_who="林岚").raise_for_status()
        self.classify(old, material=True).raise_for_status()
        self.assertIsNone(self.detail()["woke_message_id"])
        self.assertEqual(self.detail()["context_version"], 2)

    def test_invalid_wait_and_sensitive_wait_are_safe(self):
        self.assertEqual(self.act(waiting_who="  ").status_code, 422)
        self.assertEqual(self.act(waiting_who="林岚", title="改标题").status_code, 422)
        self.act(waiting_who="林岚", waiting_what="薪酬明细").raise_for_status()
        self.assertTrue(self.detail()["sensitive"])
        self.assertIsNone(self.client.get("/api/items?waiting=true").json()["items"][0]["waiting_who"])
        self.assertEqual(len(self.model.calls), 0)
