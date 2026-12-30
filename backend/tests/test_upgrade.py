import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID, uuid4

from chengtai import learned, review
from chengtai.db import MIGRATIONS, _migrate, connect, initialize
from chengtai.plugins.manual import submit
from chengtai.queries import message_detail


class UpgradeTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "chengtai.db"
        self.preferences = self.path.with_name("LEARNED.md")

    def make_v2(self):
        self.preferences.write_text("- 分诊 | manual | 周报 | 仅供参考\n", encoding="utf-8")
        message_id, item_id = str(uuid4()), str(uuid4())
        created = "2026-12-10T10:00:00+00:00"
        with connect(self.path) as db:
            db.execute((MIGRATIONS / "001_inbox.sql").read_text(encoding="utf-8"))
            db.executescript((MIGRATIONS / "002_items.sql").read_text(encoding="utf-8"))
            db.execute("PRAGMA user_version=2")
            db.execute(
                """INSERT INTO messages (id, source, account_id, chat_id, external_id, content,
                   msg_time, received_at, sensitive, category, origin, reason, version, matched_term)
                   VALUES (?, 'manual', 'local', 'paste', ?, '请确认清单', ?, ?, 0, 'action', 'user',
                           'manual', 6, '清单')""", (message_id, str(uuid4()), created, created),
            )
            db.execute(
                "INSERT INTO items VALUES (?, ?, '清单', 'task', 'in_progress', 0, 1, NULL, 6)",
                (item_id, message_id),
            )
            db.execute("INSERT INTO items VALUES (?, NULL, '独立事项', 'todo', 'skipped', 1, 1, 'user', 2)",
                       (str(uuid4()),))
            db.executemany("INSERT INTO drafts VALUES (?, ?, ?, ?)", [
                (item_id, 1, "第一版", created), (item_id, 2, "  第二版\n保留换行  ", created),
            ])
            db.executemany("INSERT INTO preference_events VALUES (?, ?, ?, ?, ?, ?, ?, NULL)", [
                (2, message_id, 2, "triage", created, "action", "info"),
                (4, message_id, 3, "triage", created, "info", "action"),
                (5, message_id, 4, "task", created, "action", "wait"),
                (8, message_id, 6, "draft", created, "wait", "wait"),
            ])
        return message_id, item_id

    def snapshot(self, path):
        with connect(path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            return {
                table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("messages", "items", "drafts", "preference_events")
            }

    def check_upgrade(self, before):
        with connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 13)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            messages = [dict(row) for row in db.execute("SELECT * FROM messages ORDER BY rowid")]
            self.assertEqual(messages, [
                dict(row, chat_id="paste-" + row["external_id"], sender_id=None, chat_type=None, reply_to=None,
                     direction="in", material=1, bulk=0, body_html=None)
                for row in before["messages"]
            ])
            records = db.execute(
                """SELECT i.id, im.message_id, i.title, i.kind, i.status, i.sensitive, i.touched,
                          i.skip_reason, i.version FROM items i LEFT JOIN item_messages im ON im.item_id=i.id"""
            )
            self.assertCountEqual([dict(row) for row in records], before["items"])
            links = db.execute("SELECT item_id, message_id, role, linked_by FROM item_messages")
            self.assertCountEqual([tuple(row) for row in links], [
                (row["id"], row["message_id"], "primary", "auto") for row in before["items"]
                if row["message_id"] is not None
            ])
            drafts = db.execute("SELECT * FROM artifacts ORDER BY item_id, version").fetchall()
            self.assertEqual(len(drafts), len(before["drafts"]))
            for row in drafts:
                UUID(row["id"])
                self.assertEqual((row["author"], row["kind"], row["run_id"]), ("user", "text", None))
                self.assertEqual(row["sha256"], hashlib.sha256(row["body"].encode()).hexdigest())
            self.assertCountEqual([
                (row["item_id"], row["version"], row["body"], row["created_at"]) for row in drafts
            ], [(row["item_id"], row["revision"], row["body"], row["created_at"]) for row in before["drafts"]])
            history = []
            for row in db.execute("SELECT * FROM learning_evidence"):
                UUID(row["id"])
                self.assertEqual(row["subject_kind"], "message")
                kind = "draft" if row["kind"] == "artifact" else row["kind"]
                history.append(dict(json.loads(row["value"]), message_id=row["subject_id"], kind=kind,
                                    pending_rules=row["pending_rules"], created_at=row["created_at"]))
            self.assertCountEqual(history, before["preference_events"])

    def test_upgrade_preserves_every_row_and_leaves_a_readable_backup(self):
        message_id, item_id = self.make_v2()
        before = self.snapshot(self.path)
        original = self.preferences.read_bytes()
        initialize(self.path)
        self.check_upgrade(before)
        backup, = self.path.parent.glob("chengtai_v2_*.db")
        self.assertEqual(self.snapshot(backup), before)
        initialize(self.path)
        self.assertEqual(list(self.path.parent.glob("chengtai_v2_*.db")), [backup])
        self.check_upgrade(before)
        self.assertEqual(self.preferences.read_bytes(), original)
        self.assertEqual(submit(self.path, uuid4(), "周报已更新")["category"], "info")
        self.assertEqual(message_detail(self.path, message_id)["item"]["body"], "  第二版\n保留换行  ")
        self.assertEqual(review.save_artifact(self.path, item_id, 6, "回复草稿", "第三版")["version"], 3)

    def test_pending_rules_survive_upgrade_and_sync_after_repair(self):
        self.make_v2()
        self.preferences.write_text("- 坏行", encoding="utf-8")
        with connect(self.path) as db:
            db.execute("UPDATE preference_events SET pending_rules='- 写作 | 称呼 | 您好' WHERE id=8")
        before = self.snapshot(self.path)
        initialize(self.path)
        self.check_upgrade(before)
        self.preferences.write_text("# 偏好", encoding="utf-8")
        initialize(self.path)
        self.assertEqual(learned.writing_preferences(self.path), ["您好"])

    def test_unlinked_task_with_drafts_uses_first_and_last_draft_times(self):
        _, item_id = self.make_v2()
        with connect(self.path) as db:
            db.execute("UPDATE items SET message_id=NULL WHERE id=?", (item_id,))
            db.execute("UPDATE drafts SET created_at='2026-12-11T10:00:00+00:00' WHERE revision=2")
        before = self.snapshot(self.path)
        initialize(self.path)
        self.check_upgrade(before)
        with connect(self.path) as db:
            item = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
            self.assertEqual((item["origin"], item["context_version"]), ("user", 0))
            self.assertEqual(item["created_at"], before["drafts"][0]["created_at"])
            self.assertEqual(item["updated_at"], before["drafts"][1]["created_at"])

    def test_backup_includes_committed_wal_rows(self):
        self.make_v2()
        with connect(self.path) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE items SET title='刚提交的事项' WHERE message_id IS NOT NULL")
            before = self.snapshot(self.path)
            initialize(self.path)
            backup, = self.path.parent.glob("chengtai_v2_*.db")
            self.assertEqual(self.snapshot(backup), before)
            self.check_upgrade(before)

    def test_backup_failure_stops_before_migration(self):
        self.make_v2()
        before = self.snapshot(self.path)
        original = self.path.read_bytes()

        class BrokenBackup(sqlite3.Connection):
            def backup(self, target, **kwargs):
                raise sqlite3.OperationalError("backup failed")

        with patch("sqlite3.connect", partial(sqlite3.connect, factory=BrokenBackup)):
            with self.assertRaisesRegex(sqlite3.OperationalError, "backup failed"):
                initialize(self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(list(self.path.parent.glob("chengtai_v*_*.db")), [])
        initialize(self.path)
        self.check_upgrade(before)

    def test_concurrent_startup_upgrades_and_backs_up_once(self):
        self.make_v2()
        before = self.snapshot(self.path)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(initialize, [self.path] * 4))
        self.check_upgrade(before)
        backup, = self.path.parent.glob("chengtai_v2_*.db")
        self.assertEqual(self.snapshot(backup), before)

    def test_manual_thread_migration_splits_messages_and_repairs_cached_threads(self):
        with connect(self.path) as db:
            _migrate(db, self.path, sorted(MIGRATIONS.glob("*.sql"))[:8])
        old_id, new_id, named_id = str(uuid4()), str(uuid4()), str(uuid4())
        old_ext, new_ext, named_ext = str(uuid4()), str(uuid4()), str(uuid4())
        digest_id, suggestion_id = str(uuid4()), str(uuid4())
        created = "2026-12-22T05:08:27+00:00"
        named_chat = "paste-c-" + learned.digest("项目组")[:16]
        entries = [
            {"thread": "mail/a/1", "source": "mail", "account_id": "a", "chat_id": "1", "message_ids": ["m"]},
            {"thread": "manual/local/paste", "source": "manual", "account_id": "local", "chat_id": "paste",
             "message_ids": [old_id]},
        ]
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            for mid, ext, text in ((old_id, old_ext, "旧粘贴"), (new_id, new_ext, "新粘贴")):
                db.execute("""INSERT INTO messages (id, source, account_id, chat_id, external_id, content,
                              msg_time, received_at, sensitive, category, origin, reason)
                              VALUES (?, 'manual', 'local', 'paste', ?, ?, ?, ?, 0, 'action', 'user', 'manual')""",
                           (mid, ext, text, created, created))
            db.execute("""INSERT INTO messages (id, source, account_id, chat_id, external_id, chat_name, content,
                          msg_time, received_at, sensitive, category, origin, reason)
                          VALUES (?, 'manual', 'local', 'paste', ?, '项目组', '旧会话粘贴', ?, ?, 0, 'action', 'user', 'manual')""",
                       (named_id, named_ext, created, created))
            db.execute("""INSERT INTO digests (id, day, state, basis, entries, usage, created_at)
                          VALUES (?, '2026-12-22', 'done', ?, ?, '{}', ?)""",
                       (digest_id, json.dumps({"threads": {"manual/local/paste": [old_id]}}),
                        json.dumps(entries, ensure_ascii=False), created))
            db.execute("""INSERT INTO suggestions (id, source, account_id, chat_id, anchor_message_id, message_ids,
                          title, ask, quote, status, digest_id, created_at)
                          VALUES (?, 'manual', 'local', 'paste', ?, ?, '写通知', '写', '旧粘贴', 'open', ?, ?)""",
                       (suggestion_id, old_id, json.dumps([old_id]), digest_id, created))
            db.execute("""INSERT INTO thread_summaries (source, account_id, chat_id, state, body, created_at)
                          VALUES ('manual', 'local', 'paste', 'done', '混入三条', ?)""", (created,))
        initialize(self.path)
        with connect(self.path) as db:
            chats = dict(db.execute("SELECT id, chat_id FROM messages").fetchall())
            self.assertEqual(chats, {old_id: f"paste-{old_ext}", new_id: f"paste-{new_ext}", named_id: named_chat})
            self.assertIsNone(db.execute("SELECT 1 FROM thread_summaries").fetchone())
            self.assertEqual(db.execute("SELECT chat_id FROM suggestions WHERE id=?", (suggestion_id,)).fetchone()[0],
                             f"paste-{old_ext}")
            stored_entries = json.loads(db.execute("SELECT entries FROM digests WHERE id=?", (digest_id,)).fetchone()[0])
            self.assertEqual(stored_entries[0], entries[0])
            self.assertEqual(stored_entries[1]["chat_id"], f"paste-{old_ext}")
            self.assertEqual(stored_entries[1]["thread"], "manual/local/paste")
            self.assertEqual(json.loads(db.execute("SELECT basis FROM digests WHERE id=?", (digest_id,)).fetchone()[0]),
                             {"threads": {"manual/local/paste": [old_id]}})
            self.assertEqual(db.execute("SELECT count(*) FROM messages WHERE chat_id='paste'").fetchone()[0], 0)

    def test_empty_database_has_only_version_six_tables(self):
        initialize(self.path)
        with connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 13)
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertEqual(names, {"messages", "items", "item_messages", "artifacts", "learning_evidence",
                                     "settings", "operations", "verdicts", "message_reads",
                                     "briefs", "runs", "run_events", "model_endpoints", "sources", "digests",
                                     "suggestions", "thread_summaries", "message_attachments",
                                     "projects", "project_remotes", "project_bindings"})
            self.assertNotIn("message_id", {r[1] for r in db.execute("PRAGMA table_info(items)")})
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(list(self.path.parent.glob("chengtai_v*_*.db")), [])

    def test_failure_at_each_stage_rolls_back_and_retains_the_backup(self):
        self.make_v2()
        before = self.snapshot(self.path)
        for operation, name in [
            (sqlite3.SQLITE_ALTER_TABLE, "messages"), (sqlite3.SQLITE_CREATE_TABLE, "item_messages"),
            (sqlite3.SQLITE_DROP_TABLE, "drafts"), (sqlite3.SQLITE_DROP_TABLE, "preference_events"),
            (sqlite3.SQLITE_INSERT, "settings"), (sqlite3.SQLITE_PRAGMA, "foreign_key_check"),
            (sqlite3.SQLITE_CREATE_TABLE, "message_reads"), (sqlite3.SQLITE_CREATE_TABLE, "model_endpoints"),
            (sqlite3.SQLITE_TRANSACTION, "COMMIT"),
        ]:
            def interrupt(action, first, second, database, trigger):
                if action == operation and name in (first, second):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            @contextmanager
            def failing_connect(path):
                with connect(path) as db:
                    db.set_authorizer(interrupt)
                    yield db

            with self.subTest(step=name):
                previous = set(self.path.parent.glob("chengtai_v2_*.db"))
                with patch("chengtai.db.connect", failing_connect), self.assertRaises(sqlite3.DatabaseError):
                    initialize(self.path)
                self.assertEqual(self.snapshot(self.path), before)
                backups = set(self.path.parent.glob("chengtai_v2_*.db")) - previous
                self.assertEqual(len(backups), 1)
                backup = backups.pop()
                self.assertEqual(self.snapshot(backup), before)
                with connect(self.path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("UPDATE items SET title=title")
        initialize(self.path)
        self.check_upgrade(before)

    def test_invalid_reference_is_detected_before_commit(self):
        self.make_v2()
        with connect(self.path) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("INSERT INTO drafts VALUES ('missing', 1, '旧草稿', '2026-12-10T10:00:00+00:00')")
        before = self.snapshot(self.path)
        with self.assertRaises(sqlite3.IntegrityError):
            initialize(self.path)
        self.assertEqual(self.snapshot(self.path), before)
