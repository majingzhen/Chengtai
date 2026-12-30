import json
import os
import sqlite3
from datetime import datetime
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from chengtai import failures, models, secret_store, settings
from chengtai.app import create_app
from chengtai.db import MIGRATIONS, _migrate, connect, initialize
from chengtai.inbox import Incoming, ingest
from run_helpers import panel, triaged


MODELS = "/api/settings/models"
LOCAL = {"name": "本机分诊", "base_url": "http://127.0.0.1:11434/v1", "model": "sample"}
EXTERNAL = {"name": "自定义", "base_url": "https://api.example.invalid:8443/ai/v1", "model": "other"}
PANEL = "http://127.0.0.1:8000"


def reply(content=None, **fields):
    message = {"role": "assistant", "content": content, **fields}
    return {"choices": [{"index": 0, "message": message}]}


class TestModel:
    def __init__(self):
        self.calls = []
        self.responses = []
        self.key = uuid4().hex

    def request(self, connection, method, path, body, headers):
        authorized = headers.get("Authorization") == "Bearer " + self.key
        self.calls.append((connection.host, connection.port, method, path, json.loads(body), authorized))

    def respond(self):
        response = self.responses.pop(0)
        if callable(response):
            response = response()
        if isinstance(response, Exception):
            raise response
        status, body = response
        stream = BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
        stream.status = status
        return stream


class ModelTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.enterContext(patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=""))
        self.model = TestModel()
        self.enterContext(patch.object(HTTPConnection, "request", autospec=True, side_effect=self.model.request))
        self.enterContext(patch.object(HTTPConnection, "getresponse", side_effect=self.model.respond))
        self.client = self.enterContext(panel(create_app(self.path), base_url=PANEL))

    def save(self, fields=LOCAL, **options):
        response = self.client.post(MODELS, json={**fields, **options})
        self.assertEqual(response.status_code, 201)
        self.assertFalse(self.model.key in response.text)
        result = response.json()
        self.assertNotIn("api_key", result.keys())
        UUID(result["id"])
        return result

    def endpoints(self):
        response = self.client.get(MODELS)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.model.key in response.text)
        return response.json()["items"]

    def select(self, **fields):
        version = self.client.get("/api/settings").json()["version"]
        response = self.client.put("/api/settings", json={"version": version, **fields})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def send(self, content, **fields):
        response = self.client.post("/api/messages/manual", json={
            "submission_id": str(uuid4()), "content": content, **fields,
        })
        self.assertEqual(response.status_code, 201)
        return response.json()

    def probe(self, endpoint):
        response = self.client.post(f"{MODELS}/{endpoint['id']}/test")
        self.assertFalse(self.model.key in response.text)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_unconfigured_is_off_and_manual_final_is_retrievable(self):
        self.assertEqual(self.endpoints(), [])
        self.assertIsNone(self.send("清单有更新")["category"])
        self.assertFalse(self.client.get("/api/settings/learned").json()["model_enabled"])
        item = str(uuid4())
        self.client.post("/api/items", json={"kind": "task", "title": "手写", "id": item})
        saved = self.client.post(f"/api/items/{item}/artifacts", json={
            "version": 1, "name": "回复", "body": "已核对",
        }).json()
        proposal = self.client.post("/api/operations", json={
            "kind": "verdict.decide", "target_kind": "item", "target_id": item,
            "params": {"artifact_id": saved["artifact_id"], "action": "manual", "closed": True},
        }).json()
        self.client.post(f"/api/operations/{proposal['id']}/confirm")
        detail = self.client.get(f"/api/items/{item}").json()
        self.assertEqual((detail["status"], detail["final"]["body"]), ("done", "已核对"))
        self.assertEqual(len(self.model.calls), 0)

    def test_only_loopback_is_local_and_external_confirmation_is_checked_on_every_save(self):
        for host in ["127.0.0.1", "127.1.2.3", "localhost", "[::1]"]:
            local = self.save(base_url=f"http://{host}:8123/v1/")
            self.assertIs(local["external"], False)
            self.assertIsNone(local["acknowledged_at"])
        for host in ["localhost.example.invalid", "127.0.0.1.example.invalid", "192.168.1.2", "[2001:db8::1]"]:
            response = self.client.post(MODELS, json={**LOCAL, "base_url": f"https://{host}/v1"})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json(), failures.classify("external_unacknowledged"))
        url = f"{MODELS}/{local['id']}"
        for confirmation in [False, "true", 1]:
            refused = self.client.put(url, json={**EXTERNAL, "version": 1, "acknowledge_external": confirmation})
            self.assertEqual(refused.status_code, 422)
        self.assertEqual(len(self.endpoints()), 4)
        saved = self.client.put(url, json={**EXTERNAL, "version": 1, "acknowledge_external": True}).json()
        self.assertIs(saved["external"], True)
        self.assertIsNotNone(datetime.fromisoformat(saved["acknowledged_at"]).tzinfo)
        self.assertEqual(self.client.put(url, json={**EXTERNAL, "version": 2}).json()["code"],
                         "external_unacknowledged")
        self.assertEqual(len(self.model.calls), 0)

    def test_input_validation_and_secret_never_echoed(self):
        for address in ["file:///etc", "http://", "https://api.invalid:99999/v1", "http://localhost:0",
                        "https://user:pass@api.invalid/v1", "http://127.0.0.1/v1?key=x", "https://host/v1#x",
                        "http://127.0.0.1\\@other.invalid/v1", "http://localhost\n.example.invalid"]:
            response = self.client.post(MODELS, json={**LOCAL, "base_url": address, "acknowledge_external": True})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json(), failures.classify("invalid_input"))
        for change in [{"name": " "}, {"model": ""}, {"api_key": self.model.key + "\r\n"}, {"external": False}]:
            response = self.client.post(MODELS, json={**LOCAL, "api_key": self.model.key, **change})
            self.assertEqual(response.status_code, 422)
            self.assertFalse(self.model.key in response.text)
        self.assertEqual(self.endpoints(), [])

    def test_request_object_cannot_print_the_key(self):
        from chengtai.app import NewEndpoint

        data = NewEndpoint(**LOCAL, api_key=self.model.key)
        self.assertFalse(self.model.key in repr(data))
        self.assertFalse(self.model.key in data.model_dump_json())

    def test_custom_address_key_and_model_probe_and_secret_confinement(self):
        with self.assertLogs(level="DEBUG") as logs:
            saved = self.save(EXTERNAL, api_key=self.model.key, acknowledge_external=True)
            self.assertIs(saved["has_key"], True)
            self.assertIsNone(saved["supports_tools"])
            self.assertEqual(saved["version"], 1)
            self.assertEqual(self.client.post(f"{MODELS}/{saved['id']}/test", json={"text": "禁止自选"}).status_code, 422)
            self.model.responses.append((200, reply(tool_calls=[{
                "type": "function", "id": "c1", "function": {"name": "probe", "arguments": "{}"},
            }])))
            result = self.probe(saved)
            self.assertTrue(result["ok"])
            self.assertIsNone(result["failure"])
            self.assertIs(result["supports_tools"], True)
            self.assertEqual(len(self.model.calls), 1)
            host, port, method, path, body, authorized = self.model.calls[0]
            self.assertEqual((host, port, method, path), ("api.example.invalid", 8443, "POST", "/ai/v1/chat/completions"))
            self.assertTrue(authorized)
            self.assertFalse(self.model.key in str(body))
            self.assertEqual(body["model"], "other")
            self.assertEqual(body["tools"][0]["function"]["name"], "probe")
            initialize(self.path)
            endpoint, = self.endpoints()
            self.assertNotIn("api_key", endpoint.keys())
            self.assertIs(endpoint["supports_tools"], True)
            self.assertEqual(endpoint["version"], 2)
            self.assertIsNotNone(datetime.fromisoformat(endpoint["last_ok_at"]).tzinfo)
            for url in ("/api/settings", "/api/settings/learned", "/api/messages", "/api/items", "/openapi.json"):
                self.assertFalse(self.model.key in self.client.get(url).text)
            self.model.responses.append((401, {"error": self.model.key}))
            failure = self.probe(saved)
            self.assertEqual(failure["failure"], failures.classify("model_unauthorized"))
            self.assertFalse(failure["failure"]["retryable"])
            self.model.responses.append(OSError(self.model.key))
            self.assertEqual(self.probe(saved)["failure"]["code"], "model_unavailable")
            with connect(self.path) as db:
                saved_key = db.execute("SELECT api_key FROM model_endpoints").fetchone()[0]
                self.assertTrue(secret_store.reveal(saved_key) == self.model.key)
                self.assertEqual(sum(line.count(self.model.key) for line in db.iterdump()), 0 if os.name == "nt" else 1)
        self.assertFalse(any(self.model.key in line for line in logs.output))

    def test_key_omission_replacement_clearing_and_address_change(self):
        endpoint = self.save(api_key=self.model.key)
        url = f"{MODELS}/{endpoint['id']}"
        self.model.responses.append((200, reply("OK")))
        self.assertIs(self.probe(endpoint)["supports_tools"], False)
        stale = self.client.put(url, json={**LOCAL, "name": "旧记录", "version": 1})
        self.assertEqual(stale.json()["code"], "stale_version")
        updated = self.client.put(url, json={**LOCAL, "name": "改名", "version": 2})
        self.assertFalse(self.model.key in updated.text)
        self.assertTrue(updated.json()["has_key"])
        self.assertIs(updated.json()["supports_tools"], False)
        self.model.key = uuid4().hex
        updated = self.client.put(url, json={**LOCAL, "api_key": self.model.key, "version": 3})
        self.assertFalse(self.model.key in updated.text)
        self.assertIsNone(updated.json()["supports_tools"])
        self.assertIsNone(updated.json()["last_ok_at"])
        self.model.responses.append((200, reply("OK")))
        self.probe(endpoint)
        self.assertTrue(self.model.calls[-1][-1])
        self.assertFalse(self.client.put(url, json={**LOCAL, "version": 5, "api_key": ""}).json()["has_key"])
        self.client.put(url, json={**LOCAL, "version": 6, "api_key": self.model.key})
        moved = self.client.put(url, json={**EXTERNAL, "version": 7, "acknowledge_external": True})
        self.assertFalse(moved.json()["has_key"])

    def test_tool_rejection_falls_back_to_text_and_records_capability(self):
        saved = self.save()
        self.model.responses.extend([(400, {"error": "tools unsupported"}), (200, reply("OK"))])
        result = self.probe(saved)
        self.assertTrue(result["ok"])
        self.assertIs(result["supports_tools"], False)
        self.assertEqual(len(self.model.calls), 2)
        self.assertIn("tools", self.model.calls[0][4])
        self.assertNotIn("tools", self.model.calls[1][4])
        self.assertIs(self.endpoints()[0]["supports_tools"], False)
        renamed = self.client.put(f"{MODELS}/{saved['id']}", json={
            **LOCAL, "version": result["version"], "name": "改名", "api_key": "",
        }).json()
        self.assertIs(renamed["supports_tools"], False)
        self.assertEqual(renamed["last_ok_at"], result["last_ok_at"])

    def test_probe_failures_have_only_registered_codes_and_do_not_follow_redirects(self):
        endpoint = self.save()
        for response, code in [(TimeoutError(), "model_timeout"), ((503, {}), "model_unavailable"),
                               ((302, {}), "model_unavailable"), ((200, {}), "invalid_output"),
                               ((200, b"{bad"), "invalid_output"), ((200, reply("")), "invalid_output"),
                               ((200, reply("x" * 70000)), "invalid_output")]:
            with self.subTest(code=code):
                self.model.responses.append(response)
                count = len(self.model.calls)
                result = self.probe(endpoint)
                self.assertFalse(result["ok"])
                self.assertEqual(result["failure"], failures.classify(code))
                self.assertTrue(result["failure"]["retryable"])
                self.assertEqual(self.endpoints()[0]["error_code"], code)
                self.assertEqual(len(self.model.calls), count + 1)
        self.model.responses.append((200, reply("OK")))
        self.assertTrue(self.probe(endpoint)["ok"])
        self.assertIsNone(self.endpoints()[0]["error_code"])

    def test_slow_probe_cannot_overwrite_an_edit_or_hold_a_write_lock(self):
        saved = self.save()
        url = f"{MODELS}/{saved['id']}"

        def edit():
            response = self.client.put(url, json={**LOCAL, "model": "changed", "version": 1})
            self.assertEqual(response.status_code, 200)
            return 200, reply("OK")

        self.model.responses.append(edit)
        response = self.client.post(url + "/test")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "stale_version")
        latest, = self.endpoints()
        self.assertEqual((latest["model"], latest["last_ok_at"], latest["supports_tools"]), ("changed", None, None))

    def test_two_selections_are_independent_persistent_and_deletion_detaches_only_the_selected_endpoint(self):
        local = self.save()["id"]
        remote = self.save(EXTERNAL, acknowledge_external=True)["id"]
        self.select(triage_endpoint_id=remote, delegate_endpoint_id=local)
        updated = self.select(sensitive_keywords=["内部"])
        initialize(self.path)
        self.assertEqual(self.client.get("/api/settings").json(), updated)
        self.assertEqual((updated["triage_endpoint_id"], updated["delegate_endpoint_id"]), (remote, local))
        self.assertTrue(self.client.get("/api/settings/learned").json()["model_enabled"])
        self.model.responses.append((200, reply(json.dumps({"category": "wait", "completed": True}))))
        received = self.send("普通内容", sender="发件人", chat_name="会话名")
        self.assertIsNone(received["category"])
        received = triaged(self.path, received["id"])
        self.assertEqual((received["category"], received["reason"]), ("wait", "model"))
        host, _, _, _, body, _ = self.model.calls[0]
        self.assertEqual((host, body["model"]), ("api.example.invalid", "other"))
        self.assertIn("数据", body["messages"][0]["content"])
        wrapped = body["messages"][1]["content"]
        self.assertIn("普通内容", wrapped)
        self.assertNotEqual(wrapped, "普通内容")
        self.assertNotIn("发件人", wrapped)
        for field in ("triage_endpoint_id", "delegate_endpoint_id"):
            invalid = self.client.put("/api/settings", json={**updated, field: str(uuid4())})
            self.assertEqual(invalid.status_code, 422)
        self.assertEqual(self.client.get("/api/settings").json(), updated)
        self.assertEqual(self.client.delete(f"{MODELS}/{remote}").status_code, 200)
        after = self.client.get("/api/settings").json()
        self.assertIsNone(after["triage_endpoint_id"])
        self.assertEqual(after["delegate_endpoint_id"], local)
        self.assertEqual(after["version"], updated["version"] + 1)
        self.assertEqual(self.send("另一条普通内容")["reason"], "unmatched")
        self.assertEqual(len(self.model.calls), 1)
        self.assertEqual(self.client.post(f"{MODELS}/{remote}/test").status_code, 404)

    def test_sensitive_inputs_make_zero_calls_on_local_and_external_endpoints(self):
        for endpoint in (self.save(), self.save(EXTERNAL, acknowledge_external=True)):
            with self.subTest(external=endpoint["external"]):
                self.select(triage_endpoint_id=endpoint["id"], delegate_endpoint_id=endpoint["id"])
                self.assertTrue(self.send("薪酬明细")["sensitive"])
                self.assertTrue(self.send("手动保护", sensitive=True)["sensitive"])
                self.assertTrue(self.send("申请记录", sender="薪酬组")["sensitive"])
                self.assertTrue(self.send("申请记录", chat_name="薪酬讨论")["sensitive"])
                private = Incoming("other", "local", "test", str(uuid4()), "来源保护", source_sensitive=True)
                self.assertTrue(ingest(self.path, private)["sensitive"])
                self.assertEqual(len(self.model.calls), 0)

    def test_last_check_sees_a_keyword_added_after_the_first_triage_decision(self):
        endpoint = self.save()
        self.select(triage_endpoint_id=endpoint["id"])
        real_chat = models.chat

        def protect_now(*args, **kwargs):
            self.select(sensitive_keywords=["后补"])
            return real_chat(*args, **kwargs)

        with patch.object(models, "chat", side_effect=protect_now):
            self.assertTrue(triaged(self.path, self.send("后补词表")["id"])["sensitive"])
        self.assertEqual(len(self.model.calls), 0)

    def test_disabling_triage_before_dispatch_stops_the_request(self):
        endpoint = self.save(EXTERNAL, acknowledge_external=True)
        self.select(triage_endpoint_id=endpoint["id"])
        real_chat = models.chat

        def turn_off(*args, **kwargs):
            self.select(triage_endpoint_id=None)
            return real_chat(*args, **kwargs)

        with patch.object(models, "chat", side_effect=turn_off):
            receipt = self.send("普通来信")
            triaged(self.path, receipt["id"])
        self.assertEqual(len(self.model.calls), 0)
        self.assertEqual(receipt["reason"], "unmatched")

    def test_reading_settings_during_deletion_uses_one_snapshot(self):
        endpoint = self.save()
        self.select(triage_endpoint_id=endpoint["id"])
        deletions = []

        def delete_during_read(statement):
            if "FROM model_endpoints" in statement and not deletions:
                deletions.append(self.client.delete(f"{MODELS}/{endpoint['id']}").status_code)

        with connect(self.path) as db:
            db.set_trace_callback(delete_during_read)
            self.assertEqual(settings.get(db)["triage_endpoint_id"], endpoint["id"])
            self.assertEqual(deletions, [200])
            self.assertIsNone(settings.get(db)["triage_endpoint_id"])

    def test_each_field_is_rechecked_including_before_a_second_probe_request(self):
        endpoint = self.save()

        with connect(self.path) as db:
            for field in ["薪酬", [{"text": "薪酬"}], {"nested": ["薪酬"]}, {"薪酬": "普通"}, ("薪酬",)]:
                with self.assertRaises(models.ModelError) as error:
                    models.chat(db, endpoint["id"], [{"role": "user", "content": "普通"},
                                                     {"role": "user", "content": field}])
                self.assertEqual(error.exception.code, "protected")
        self.assertEqual(len(self.model.calls), 0)

        def change_keywords():
            self.select(sensitive_keywords=[LOCAL["model"]])
            return 422, {}

        self.model.responses.append(change_keywords)
        result = self.probe(endpoint)
        self.assertEqual(result["failure"]["code"], "protected")
        self.assertEqual(len(self.model.calls), 1)

    def test_required_selection_settings_cannot_disappear_or_be_corrupt(self):
        self.assertIn("triage_endpoint_id", self.client.get("/api/settings").json())
        with connect(self.path) as db:
            db.execute("UPDATE settings SET value_json='1' WHERE key='delegate_endpoint_id'")
        with self.assertRaisesRegex(RuntimeError, "delegate_endpoint_id"):
            initialize(self.path)
        with connect(self.path) as db:
            db.execute("UPDATE settings SET value_json='null' WHERE key='delegate_endpoint_id'")
            db.execute("DELETE FROM settings WHERE key='triage_endpoint_id'")
        with self.assertRaisesRegex(RuntimeError, "triage_endpoint_id"):
            initialize(self.path)


class LegacyModelTest(TestCase):
    def test_v4_environment_becomes_one_local_triage_endpoint_exactly_once(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "legacy.db"
        with connect(path) as db:
            _migrate(db, path, sorted(MIGRATIONS.glob("*.sql"))[:4])
            db.execute("UPDATE settings SET version=7")
        with patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=" test-chat ", CHENGTAI_MODEL_PORT="8282"):
            initialize(path)
        with patch.dict(os.environ, CHENGTAI_LOCAL_MODEL="second", CHENGTAI_MODEL_PORT="invalid"):
            initialize(path)
        with connect(path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 13)
            endpoint, = db.execute("SELECT id, base_url, model, external FROM model_endpoints")
            self.assertEqual(tuple(endpoint)[1:], ("http://127.0.0.1:8282/v1", "test-chat", 0))
            current = settings.get(db)
            self.assertEqual(current["triage_endpoint_id"], endpoint["id"])
            self.assertIsNone(current["delegate_endpoint_id"])
            self.assertEqual(current["version"], 7)
        backup, = path.parent.glob("legacy_v4_*.db")
        with connect(backup) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='model_endpoints'").fetchone())

    def test_first_start_retains_legacy_default_port_and_enforces_one_active_run_per_target(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "first.db"
        with patch.dict(os.environ, CHENGTAI_LOCAL_MODEL="test-chat"):
            os.environ.pop("CHENGTAI_MODEL_PORT", None)
            initialize(path)
        with connect(path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 13)
            self.assertEqual(db.execute("SELECT base_url FROM model_endpoints").fetchone()[0], LOCAL["base_url"])
            db.execute("""INSERT INTO messages (id,source,account_id,chat_id,external_id,content,msg_time,
                       received_at,sensitive) VALUES ('m','manual','local','paste','e','正文','t','t',0)""")
            insert = """INSERT INTO runs (id, purpose, message_id, attempt, state, context_version, budget, usage, created_at)
                        VALUES (?, 'triage', 'm', ?, ?, 1, '{}', '{}', 't')"""
            db.execute(insert, (str(uuid4()), 1, "cancelled"))
            db.execute(insert, (str(uuid4()), 2, "running"))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, (str(uuid4()), 3, "queued"))
            db.execute("""INSERT INTO items (id, kind, status, title, origin, sensitive, context_version,
                       created_at, updated_at) VALUES ('i','task','pending','任务','user',0,0,'t','t')""")
            db.execute("INSERT INTO briefs VALUES ('i',1,'任务','[]','[]','[]','{}','[]','t')")
            delegate = """INSERT INTO runs (id, purpose, item_id, brief_version, attempt, state, context_version,
                          budget, usage, created_at) VALUES (?, 'delegate', 'i', 1, ?, ?, 0, '{}', '{}', 't')"""
            db.execute(delegate, (str(uuid4()), 1, "succeeded"))
            db.execute(delegate, (str(uuid4()), 2, "waiting_human"))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(delegate, (str(uuid4()), 3, "queued"))
