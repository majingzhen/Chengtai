from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from chengtai import items, runs, triage
from chengtai.db import MIGRATIONS, connect, initialize
from chengtai.inbox import Incoming, ingest
from chengtai.plugins.manual import submit
from chengtai.queries import message_detail


class TriageTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        initialize(self.path)

    def finish(self, receipt, model=None):
        run = runs.claim(self.path, "triage")
        self.assertEqual(run["message_id"], receipt["id"])
        runs.classify(self.path, run, model)
        detail = message_detail(self.path, receipt["id"])
        return {**detail, "item_id": detail["item"]["id"] if detail["item"] else None}

    def test_most_specific_scope_and_model_writeback_recheck(self):
        file = self.path.with_name("local.db.LEARNED.md")
        model = Mock()
        first = ingest(self.path, Incoming("feishu", "account", "team", "1", "本周排期"), model)
        file.write_text("- 分诊 | feishu | 排期 | 可等待\n"
                        "- 分诊 | feishu/account | 排期 | 需要处理 | 亲口\n"
                        "- 分诊 | feishu/account/team | 排期 | 仅供参考 | 亲口\n", encoding="utf8")
        model.suggest.return_value = triage.Decision("action", "model")
        self.assertEqual(self.finish(first, model)["category"], "info")
        for account, chat, expected in [("account", "team", "info"), ("account", "other", "action"),
                                        ("other", "team", "wait")]:
            result = ingest(self.path, Incoming("feishu", account, chat, "2", "本周排期"))
            self.assertEqual(result["category"], expected)

    def test_prd_examples(self):
        for text, category, reason, sensitive in [
            ("请确认新版上线清单", "action", "keyword", False),
            ("排期待定，等我通知", "wait", "keyword", False),
            ("仅供参考，附上会议纪要", "info", "keyword", False),
            ("暂时不用回复，稍后请回复", None, "conflict", False),
            ("清单有更新", None, "unmatched", False),
            ("薪酬清单，请核对人数", "action", "keyword", True),
            ("请回复，等我通知", None, "conflict", False),
        ]:
            with self.subTest(content=text):
                result = submit(self.path, uuid4(), text)
                self.assertEqual((result["category"], result["reason"], result["sensitive"]),
                                 (category, reason, sensitive))
                self.assertIsNone(result["item_id"])
        private = Incoming("other", "local", "test", "1", "项目消息", source_sensitive=True)
        self.assertTrue(ingest(self.path, private)["sensitive"])

    def test_legacy_migration_and_restart(self):
        old = self.path.with_name("old.db")
        with connect(old) as db:
            db.execute((MIGRATIONS / "001_inbox.sql").read_text(encoding="utf-8"))
            db.execute("PRAGMA user_version=1")
            for index, text in enumerate(("请确认进度", "薪酬清单", "公告")):
                db.execute(
                    """INSERT INTO messages (id,source,account_id,chat_id,external_id,content,msg_time,
                       received_at,sensitive) VALUES (?,'manual','local','paste',?,?, 't','t',0)""",
                    (str(index), str(index), text),
                )
        initialize(old)
        item = message_detail(old, "0")["item"]
        initialize(old)
        self.assertEqual(message_detail(old, "0")["item"], item)
        self.assertTrue(message_detail(old, "1")["sensitive"])
        self.assertIsNone(message_detail(old, "2")["category"])
        with connect(old) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM items").fetchone()[0], 1)

    def test_model_only_for_unmatched_ordinary_messages(self):
        model = Mock()
        model.suggest.return_value = triage.Decision("action", "model")
        for text in ("薪酬", "请确认清单", "无需操作，请回复"):
            submit(self.path, uuid4(), text, model=model)
        submit(self.path, uuid4(), "秘密", sensitive=True, model=model)
        model.suggest.assert_not_called()
        key = uuid4()
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: submit(self.path, key, "未知", model=model), range(6)))
        result = next(row for row in results if not row["replayed"])
        self.assertEqual(result["reason"], "unmatched")
        result = self.finish(result, model)
        model.suggest.assert_called_once_with("未知")
        self.assertIsNone(result["item_id"])
        self.assertEqual(result["reason"], "model")
        self.assertEqual(submit(self.path, key, "未知")["item_id"], result["item_id"])
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM items").fetchone()[0], 0)

    def test_migration_is_atomic_on_failure(self):
        old = self.path.with_name("old.db")
        with connect(old) as db:
            db.execute((MIGRATIONS / "001_inbox.sql").read_text(encoding="utf-8"))
            db.execute("PRAGMA user_version=1")
        with patch("chengtai.db._migrate_inbox", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                initialize(old)
        with connect(old) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='items'").fetchone())
        initialize(old)

    def test_model_cannot_overwrite_a_human_or_protection_change(self):
        key = uuid4()
        model = Mock()

        def correct(text):
            message_id = submit(self.path, key, text)["id"]
            items.reclassify(self.path, message_id, category="info", version=1)
            return triage.Decision("action", "model")

        model.suggest.side_effect = correct
        result = self.finish(submit(self.path, key, "新主题", model=model), model)
        self.assertEqual((result["category"], result["reason"], result["item_id"]), ("info", "manual", None))

        def mark(text):
            submit(self.path, key, text, sensitive=True)
            return triage.Decision("action", "model")

        key = uuid4()
        model.suggest.side_effect = mark
        result = self.finish(submit(self.path, key, "另一主题", model=model), model)
        self.assertTrue(result["sensitive"])
        self.assertIsNone(result["item_id"])

    def test_late_model_cannot_replace_explicit_conversion(self):
        key = uuid4()
        model = Mock()

        def convert(text):
            message_id = submit(self.path, key, text)["id"]
            items.reclassify(self.path, message_id, version=1, category="action", as_todo=True)
            return triage.Decision("wait", "model")

        model.suggest.side_effect = convert
        result = self.finish(submit(self.path, key, "新主题", model=model), model)
        self.assertEqual((result["category"], result["reason"]), ("action", "manual"))
        linked = message_detail(self.path, result["id"])["item"]
        self.assertEqual((linked["kind"], linked["id"]), ("todo", result["item_id"]))

    def test_model_response_validation(self):
        from chengtai import models, settings

        with connect(self.path) as db, patch("chengtai.models.HTTPConnection") as factory:
            db.execute("BEGIN IMMEDIATE")
            endpoint = models.save(db, name="测试", model="test", base_url="http://127.0.0.1:11434/v1")
            settings.put(db, version=1, triage_endpoint_id=endpoint["id"])
            db.commit()
            client = factory.return_value
            response = client.getresponse.return_value
            response.status = 200
            for body in (b'invalid', b'{}', b'{"choices":[{"message":{"content":"{}"}}]}'):
                response.read.return_value = body
                self.assertEqual(self.finish(submit(self.path, uuid4(), "sample"))["reason"], "model_unavailable")
            response.read.return_value = rb'{"choices":[{"message":{"content":"{\"category\":\"wait\"}"}}]}'
            self.assertEqual(self.finish(submit(self.path, uuid4(), "sample"))["category"], "wait")
            factory.assert_called_with("127.0.0.1", 11434, timeout=models.TIMEOUT)
            client.request.side_effect = TimeoutError()
            self.assertIsNone(self.finish(submit(self.path, uuid4(), "sample"))["category"])
            errors = db.execute("SELECT error_code FROM runs ORDER BY rowid").fetchall()
            self.assertEqual([row[0] for row in errors], ["invalid_output"] * 3 + [None, "model_timeout"])
