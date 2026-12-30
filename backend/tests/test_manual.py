from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from chengtai import digest
from chengtai.db import connect, initialize
from chengtai.inbox import IdentityConflict, Incoming, ingest
from chengtai.queries import message_detail
from chengtai.plugins.manual import submit


class ManualTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "local.db"
        self.key = uuid4()
        initialize(self.path)

    def test_retry_after_restart(self):
        text = "  请确认清单\n今天回复  "
        first = submit(self.path, self.key, text, sensitive=True)
        initialize(self.path)
        retry = submit(self.path, self.key, text, sensitive=True)
        other = submit(self.path, uuid4(), text, sensitive=True)
        self.assertFalse(first["replayed"])
        self.assertTrue(retry["replayed"])
        self.assertTrue(retry["sensitive"])
        self.assertEqual(first["id"], retry["id"])
        self.assertNotEqual(first["id"], other["id"])
        with connect(self.path) as db:
            rows = db.execute("SELECT content FROM messages").fetchall()
            self.assertEqual([row[0] for row in rows], [text, text])

    def test_changed_payload(self):
        submit(self.path, self.key, "原文")
        with self.assertRaises(IdentityConflict):
            submit(self.path, self.key, "另一段文字")
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT content FROM messages").fetchone()[0], "原文")

    def test_concurrent_retries(self):
        def send(_):
            return submit(self.path, self.key, "请确认清单")

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(send, range(10)))
        self.assertEqual(len({result["id"] for result in results}), 1)
        self.assertEqual(sum(not result["replayed"] for result in results), 1)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 1)

    def test_input_limits(self):
        for text in ["", " \n ", "甲" * 20001, "甲\x00乙"]:
            with self.subTest(size=len(text)), self.assertRaisesRegex(ValueError, "invalid_content"):
                submit(self.path, self.key, text)
        result = submit(self.path, self.key, "甲" * 20000)
        self.assertFalse(result["replayed"])

    def test_retry_can_only_strengthen_protection(self):
        submit(self.path, self.key, "项目清单")
        submit(self.path, self.key, "项目清单", sensitive=True)
        result = submit(self.path, self.key, "项目清单")
        self.assertTrue(result["sensitive"])

    def test_each_paste_is_its_own_conversation_and_retry_reuses_it(self):
        first_key, second_key = uuid4(), uuid4()
        first = submit(self.path, first_key, "写个元旦放假通知")
        second = submit(self.path, second_key, "材料同步时间修改为每10分钟一次")
        retry = submit(self.path, first_key, "写个元旦放假通知")
        self.assertEqual((first["replayed"], retry["replayed"], second["replayed"]), (False, True, False))
        with connect(self.path) as db:
            threads = {r["id"]: (r["source"], r["account_id"], r["chat_id"]) for r in db.execute("SELECT * FROM messages")}
        self.assertEqual(threads[first["id"]], ("manual", "local", f"paste-{first_key}"))
        self.assertEqual(threads[second["id"]], ("manual", "local", f"paste-{second_key}"))
        self.assertNotEqual(threads[first["id"]], threads[second["id"]])
        for message in (first, second):
            summary = digest.summary(self.path, threads[message["id"]])
            self.assertEqual(summary["count"], 1)

    def test_pastes_with_same_chat_name_share_conversation_and_retry_keeps_it(self):
        first_key, second_key = uuid4(), uuid4()
        first = submit(self.path, first_key, "请确认排期", chat_name="项目组")
        second = submit(self.path, second_key, "周五回复", chat_name="项目组")
        other = submit(self.path, uuid4(), "另一个话题", chat_name="周报组")
        retry = submit(self.path, first_key, "请确认排期", chat_name="别的名字")
        self.assertTrue(retry["replayed"])
        with connect(self.path) as db:
            rows = {r["id"]: r for r in db.execute("SELECT id, chat_id, chat_name FROM messages")}
        self.assertEqual(rows[first["id"]]["chat_id"], rows[second["id"]]["chat_id"])
        self.assertTrue(rows[first["id"]]["chat_id"].startswith("paste-c-"))
        self.assertNotEqual(rows[other["id"]]["chat_id"], rows[first["id"]]["chat_id"])
        self.assertEqual(rows[first["id"]]["chat_name"], "项目组")
        self.assertEqual(digest.summary(self.path, ("manual", "local", rows[first["id"]]["chat_id"]))["count"], 2)
        self.assertEqual(digest.summary(self.path, ("manual", "local", rows[other["id"]]["chat_id"]))["count"], 1)

    def test_manual_identity_and_initial_state(self):
        receipt = submit(self.path, self.key, "请确认项目清单")
        with connect(self.path) as db:
            row = db.execute("SELECT * FROM messages WHERE id=?", (receipt["id"],)).fetchone()
            self.assertEqual(row["source"], "manual")
            self.assertEqual(row["account_id"], "local")
            self.assertEqual(row["chat_id"], f"paste-{self.key}")
            self.assertEqual(row["external_id"], str(self.key))
            self.assertEqual(row["category"], "action")
            self.assertEqual(row["reason"], "keyword")
            self.assertIsNone(receipt["item_id"])
            self.assertEqual(row["version"], 1)

    def test_html_body_is_saved_and_backfilled_on_replay(self):
        message = Incoming("mail", "box@sample.invalid", "chat", "ext-1", "主题：HTML\n\nhi", body_html="<p>hi</p>")
        receipt = ingest(self.path, message)
        self.assertEqual(message_detail(self.path, receipt["id"])["html"], "<p>hi</p>")
        plain = Incoming("mail", "box@sample.invalid", "chat", "ext-2", "主题：old\n\nold")
        old = ingest(self.path, plain)
        self.assertIsNone(message_detail(self.path, old["id"])["html"])
        replay = ingest(self.path, Incoming("mail", "box@sample.invalid", "chat", "ext-2",
                                            "主题：old\n\nold", body_html="<b>old</b>"))
        self.assertTrue(replay["replayed"])
        self.assertEqual(message_detail(self.path, old["id"])["html"], "<b>old</b>")
        with self.assertRaisesRegex(ValueError, "invalid_content"):
            ingest(self.path, Incoming("manual", "local", "paste", str(uuid4()), "正文", body_html="<p>\x00</p>"))

    def test_identity_is_scoped_to_the_source_account_and_chat(self):
        ids = set()
        for source, account, chat in [
            ("manual", "local", "paste"),
            ("other", "local", "paste"),
            ("manual", "second", "paste"),
            ("manual", "local", "another"),
        ]:
            message = Incoming(source, account, chat, "same-id", "同一段文字")
            ids.add(ingest(self.path, message)["id"])
        self.assertEqual(len(ids), 4)
        with self.assertRaisesRegex(ValueError, "invalid_identity"):
            ingest(self.path, Incoming("manual", "local", " ", "same-id", "同一段文字"))
