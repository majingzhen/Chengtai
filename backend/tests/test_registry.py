import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

import fake_plugin
from chengtai.app import create_app
from chengtai.db import MIGRATIONS, _migrate, connect, initialize
from chengtai.plugins import registry
from run_helpers import panel


URL = "/api/settings/sources"
INCOMING = dict(chat_id="room", external_id="one", content="请确认方案")


class RegistryTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=""))
        self.enterContext(patch.object(registry, "ROOT", Path(__file__).parent))
        self.enterContext(patch.object(registry, "PACKAGE", ""))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.secret = uuid4().hex
        self.model = Mock()
        fake_plugin.instances.clear()

    def open(self):
        return panel(create_app(self.path, self.model), base_url="http://127.0.0.1")

    def body(self, name="A"):
        return dict(plugin="fake_plugin", account_id=name, config={"account": name}, secret=self.secret)

    def add(self, client, name="A"):
        result = client.post(URL, json=self.body(name))
        self.assertEqual(result.status_code, 201)
        self.assertFalse(self.secret in result.text)
        return result.json()

    def test_upgrade_preserves_runs_and_settings_version(self):
        with connect(self.path) as db:
            _migrate(db, self.path, sorted(MIGRATIONS.glob("*.sql"))[:5])
            db.execute("UPDATE settings SET version=8")
            before = db.execute("SELECT sql FROM sqlite_master WHERE name='runs'").fetchone()[0]
        initialize(self.path)
        with connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 13)
            self.assertEqual(db.execute("SELECT sql FROM sqlite_master WHERE name='runs'").fetchone()[0], before)
            for table in ("sources", "digests", "suggestions", "thread_summaries"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(dict(db.execute("SELECT key,value_json FROM settings WHERE version=8 AND key IN "
                                             "('summary_endpoint_id','digest.min_interval_minutes')")),
                             {"summary_endpoint_id": "null", "digest.min_interval_minutes": "30"})

    def test_account_and_conversation_filters_stack_with_unread(self):
        with self.open() as client:
            for account in ("A", "B"):
                self.add(client, account)
                fake_plugin.instances[account].emit(INCOMING)
                fake_plugin.instances[account].emit(dict(INCOMING, chat_id="elsewhere"))
            params = dict(source="fake_plugin", account_id="B", chat_id="room", unread=True, category="action")
            self.assertEqual(client.get("/api/messages", params=params).json()["total"], 1)

    def test_bound_receipt_replay_and_late_emission(self):
        with self.open() as client:
            source = self.add(client)
            channel = fake_plugin.instances["A"]
            receipt = channel.emit(dict(INCOMING, source="manual", account_id="x", mentions=[{}]))
            manual = client.post("/api/messages/manual", json={"submission_id": str(uuid4()),
                                                                "content": INCOMING["content"]}).json()
            self.assertEqual(dict(receipt, id=None), dict(manual, id=None))
            self.assertTrue(channel.emit(INCOMING)["replayed"])
            self.assertEqual(channel.emit(dict(INCOMING, content="异文"))["code"], "identity_conflict")
            result = client.put(URL + "/" + source["id"], json={"enabled": False, "version": 1})
            self.assertEqual(result.json()["state"], "stopped")
            self.assertTrue(channel.stopped)
            self.assertEqual(channel.late["code"], "endpoint_disabled")
            with connect(self.path) as db:
                self.assertEqual([tuple(row) for row in db.execute("SELECT source,account_id FROM messages "
                                                                   "WHERE source!='manual'")], [("fake_plugin", "A")])

    def test_restart_generation_progress_limits_and_missing_config(self):
        with self.open() as client:
            source = self.add(client)
            channel = fake_plugin.instances["A"]
            self.assertEqual(source["config"]["period"], 90)
            channel.emit(INCOMING)
            channel.state.put({"offset": 2})
            with self.assertRaises(ValueError):
                channel.state.put({"x": "中" * 22000})
        with self.open() as client:
            current = fake_plugin.instances["A"]
            self.assertIsNot(current, channel)
            self.assertEqual(current.state.get(), {"offset": 2})
            self.assertEqual(channel.emit(INCOMING)["code"], "endpoint_disabled")
            client.put(URL + "/" + source["id"], json={"secret": uuid4().hex, "version": 1})
            self.assertTrue(current.stopped)
            self.assertEqual(current.emit(INCOMING)["code"], "endpoint_disabled")
        with connect(self.path) as db:
            db.execute("UPDATE sources SET config=json_remove(config,'$.period')")
        with self.open() as client:
            self.assertEqual(client.get(URL).json()["sources"][0]["failure"]["code"], "source_failed")

    def test_secret_probe_validation_and_failure_isolation(self):
        with self.assertLogs(level=logging.INFO) as logs, self.open() as client:
            with patch.object(registry, "import_module", side_effect=ImportError(self.secret)):
                self.assertEqual(self.add(client, "bad")["failure"]["code"], "source_failed")
            with patch.object(fake_plugin.Channel, "start", side_effect=RuntimeError(self.secret)):
                self.assertEqual(self.add(client, "broken")["failure"]["code"], "source_failed")
            self.add(client, "offline")
            source = self.add(client)
            fake_plugin.instances["offline"].fail = True
            client.app.state.sources.poll()
            fake_plugin.instances["A"].emit(INCOMING)
            result = client.get(URL)
            self.assertFalse(self.secret in result.text)
            rows = {row["account_id"]: row for row in result.json()["sources"]}
            self.assertEqual(rows["offline"]["failure"]["code"], "source_failed")
            self.assertTrue(rows["A"]["last_ok_at"] and rows["A"]["has_secret"])
            self.assertNotIn("secret", rows["A"])
            self.assertNotIn("progress", rows["A"])
            self.assertEqual(client.post(URL + "/test", json={"id": source["id"]}).json(), {"ok": True})
            with patch.object(fake_plugin, "probe", side_effect=RuntimeError(self.secret)):
                probe = client.post(URL + "/test", json=self.body("test"))
                self.assertFalse(self.secret in probe.text)
                self.assertEqual(probe.json()["code"], "source_failed")
            invalid = client.post(URL, json=dict(self.body(), config={"account": "A", "period": 2}))
            self.assertEqual(invalid.json()["code"], "invalid_input")
            self.assertIn("周期", invalid.json()["message"])
            self.assertEqual(len(client.get(URL).json()["sources"]), 4)
        self.assertFalse(any(self.secret in line for line in logs.output))
        with patch.object(registry, "ROOT", self.path.parent), self.open() as client:
            self.assertTrue(all(row["failure"]["code"] == "source_failed" for row in client.get(URL).json()["sources"]))
            with connect(self.path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)

    def test_bulk_never_calls_model_and_keeps_protection(self):
        with self.open() as client:
            self.add(client)
            for protected in (False, True):
                result = fake_plugin.instances["A"].emit(dict(INCOMING, content="通知", external_id=str(protected),
                                                               bulk=True, sensitive=protected))
                self.assertEqual((result["category"], result["reason"], result["sensitive"]), ("info", "bulk", protected))
            with connect(self.path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM messages WHERE bulk=1 AND material=0").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
        self.assertEqual(self.model.suggest.call_count, 0)
