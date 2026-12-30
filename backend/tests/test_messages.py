import json
import os
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai.app import create_app
from chengtai.db import connect, default_path
from chengtai.plugins.manual import submit
from run_helpers import panel

BASE_URL = "http://127.0.0.1:8000"


class MessageTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "data" / "local.db"
        self.client = self.enterContext(panel(create_app(self.path), base_url=BASE_URL))
        self.payload = {"submission_id": str(uuid4()), "content": "  请确认清单\n今天回复  "}

    def assert_error(self, result, status, code):
        self.assertEqual(result.status_code, status)
        failure = result.json()
        self.assertEqual(set(failure), {"code", "message", "retryable", "fix", "detail"})
        self.assertEqual(failure["code"], code)
        self.assertTrue(failure["message"].strip())
        self.assertIs(failure["retryable"], status == 503)
        self.assertEqual(set(failure["fix"]), {"label", "action"})
        self.assertTrue(failure["fix"]["label"].strip())
        self.assertTrue(failure["fix"]["action"].strip())
        self.assertEqual(failure["detail"], {})

    def test_submit_replay_conflict_and_detail(self):
        first = self.client.post("/api/messages/manual", json=self.payload)
        self.assertEqual(first.status_code, 201)
        receipt = first.json()
        self.assertIsNone(receipt["item_id"])
        self.assertEqual(receipt, {
            "id": receipt["id"], "category": "action", "reason": "keyword",
            "sensitive": False, "replayed": False, "item_id": receipt["item_id"],
        })
        replay = self.client.post("/api/messages/manual", json=self.payload)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), {**receipt, "replayed": True})
        changed = {**self.payload, "content": "已修改"}
        self.assert_error(self.client.post("/api/messages/manual", json=changed), 409, "identity_conflict")

        detail = self.client.get(f"/api/messages/{receipt['id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json(), {
            "id": receipt["id"], "source": "manual", "received_at": detail.json()["received_at"],
            "sender": None, "chat_name": None, "msg_time": detail.json()["received_at"],
            "content": self.payload["content"], "sensitive": False, "category": "action",
            "reason": "keyword", "matched_term": "请确认", "version": 1, "read": False,
            "suggested_term": "清单", "learning_pending": False, "writing_preferences": [],
            "item": None, "candidates": [], "chat_id": "paste-" + self.payload["submission_id"], "account_id": "local",
            "sender_id": None, "chat_type": None, "direction": "in", "material": True,
            "hint": None, "builtin_term": None, "html": None, "attachments": [],
        })

    def test_sensitivity_is_monotonic_and_only_detail_reveals_sensitive_content(self):
        first = self.client.post("/api/messages/manual", json=self.payload).json()
        protected = {**self.payload, "sensitive": True}
        for payload in [protected, self.payload]:
            replay = self.client.post("/api/messages/manual", json=payload)
            self.assertEqual(replay.status_code, 200)
            self.assertIs(replay.json()["sensitive"], True)
        detail = self.client.get(f"/api/messages/{first['id']}").json()
        self.assertTrue(detail["sensitive"])
        self.assertEqual(detail["version"], 2)
        self.assertEqual(detail["content"], self.payload["content"])
        result = self.client.get("/api/messages")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), {
            "items": [{
                "id": first["id"], "source": "manual", "received_at": detail["received_at"],
                "sender": None, "chat_name": None, "msg_time": detail["msg_time"],
                "sensitive": True, "summary": "涉密内容", "category": "action", "read": False,
                "item_status": None,
            }],
            "total": 1,
            "next_cursor": None,
        })

    def test_suggested_term_ignores_mail_subject_prefix(self):
        from chengtai.triage import suggest_term
        self.assertEqual(suggest_term("主题：登录安全，也能按你的习惯来\n\n正文"), "登录安全")
        self.assertEqual(suggest_term("主题：新设备登录提醒\n\n新设备登录提醒\n\n正文"), "新设备登录提醒")
        self.assertEqual(suggest_term("主题：安全提醒"), "安全提醒")
        self.assertNotEqual(suggest_term("主题：任意邮件\n\n正文"), "主题")
        # 非邮件正文原有建议不变。
        self.assertEqual(suggest_term("  请确认清单\n今天回复  "), "清单")

    def test_invalid_requests_never_echo_input(self):
        for change in [
            {"submission_id": "不是 UUID"}, {"sensitive": "false"}, {"content": 3},
            {"content": "   \n"}, {"content": "甲\x00乙"}, {"content": "甲" * 20001},
            {"source": "other"},
        ]:
            with self.subTest(field=list(change)):
                result = self.client.post("/api/messages/manual", json={**self.payload, **change})
                self.assert_error(result, 422, "invalid_input")
        for content_type in ["text/plain", "application/json"]:
            response = self.client.post(
                "/api/messages/manual", content=b'{"content":"secret"',
                headers={"content-type": content_type},
            )
            self.assert_error(response, 422, "invalid_input")
        self.assertEqual(self.client.get("/api/messages").json()["total"], 0)

    def test_only_json_posts_and_local_origins(self):
        endpoint = "/api/messages/manual"
        for content_type in [None, "text/plain", "application/x-www-form-urlencoded"]:
            headers = {"content-type": content_type} if content_type else {}
            result = self.client.post(endpoint, headers=headers, content=json.dumps(self.payload))
            self.assert_error(result, 422, "invalid_input")
        for host, origin in [
            ("testserver", "http://testserver"),
            ("other.invalid", "http://other.invalid"),
            ("localhost.evil.invalid", "http://localhost.evil.invalid"),
            ("127.0.0.1:8000", "http://127.0.0.1:5173"),
            ("127.0.0.1:8000", "http://localhost:8000"),
            ("localhost", "null"),
        ]:
            headers = {"host": host, "origin": origin}
            self.assert_error(self.client.post(endpoint, json=self.payload, headers=headers), 401, "bad_token")
        self.assert_error(self.client.get("/api/messages", headers={"host": "bad.host"}), 401, "bad_token")
        for host, expected in [("127.0.0.1:5173", 201), ("localhost:8000", 200)]:
            headers = {"host": host, "origin": f"http://{host}"}
            result = self.client.post(endpoint, json=self.payload, headers=headers)
            self.assertEqual(result.status_code, expected)

    def test_not_found_and_query_validation(self):
        self.assert_error(self.client.get(f"/api/messages/{uuid4()}"), 404, "not_found")
        self.assert_error(self.client.get("/api/unknown"), 404, "not_found")
        for params in [
            {"cursor": "?"}, {"cursor": ""}, {"limit": "0"}, {"limit": "101"},
            {"category": "unknown"}, {"sensitive": "unknown"},
        ]:
            with self.subTest(params=params):
                self.assert_error(self.client.get("/api/messages", params=params), 422, "invalid_input")

    def test_cursor_compares_the_same_instant_across_timezones(self):
        receipt = submit(self.path, uuid4(), "上一页的消息")
        with connect(self.path) as db:
            db.execute("UPDATE messages SET received_at='2025-01-01T00:00:00.000000+00:00'")
        for timestamp in ["2025-01-01T00:00:00Z", "2025-01-01T08:00:00+08:00"]:
            with self.subTest(timestamp=timestamp):
                params = {"cursor": f"{timestamp},{receipt['id']}"}
                page = self.client.get("/api/messages", params=params)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(page.json()["items"], [])

    def test_cursor_rejects_naive_or_out_of_range_timestamps(self):
        for timestamp in [
            "2025-01-01T00:00:00", "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00",
        ]:
            with self.subTest(timestamp=timestamp):
                params = {"cursor": f"{timestamp},{uuid4()}"}
                self.assert_error(self.client.get("/api/messages", params=params), 422, "invalid_input")

    def test_list_filters_and_default_page_size(self):
        for i in range(31):
            submit(self.path, uuid4(), str(i))
        submit(self.path, uuid4(), "涉密消息", sensitive=True)
        params = {"source": "manual", "category": "pending", "sensitive": "false"}
        page = self.client.get("/api/messages", params=params).json()
        self.assertEqual(page["total"], 31)
        self.assertEqual(len(page["items"]), 30)
        self.assertIsInstance(page["next_cursor"], str)
        params["cursor"] = page["next_cursor"]
        last = self.client.get("/api/messages", params=params).json()
        self.assertEqual(last["total"], 31)
        self.assertEqual(len(last["items"]), 1)
        self.assertIsNone(last["next_cursor"])
        self.assertNotIn(last["items"][0], page["items"])
        result = self.client.get("/api/messages?limit=100&sensitive=true").json()
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["summary"], "涉密内容")

    def test_storage_busy_can_retry_with_same_id(self):
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            result = self.client.post("/api/messages/manual", json=self.payload)
            self.assert_error(result, 503, "storage_busy")
        result = self.client.post("/api/messages/manual", json=self.payload)
        self.assertEqual(result.status_code, 201)

    def test_storage_unavailable(self):
        with connect(self.path) as db:
            db.execute("DROP TABLE messages")
        self.assert_error(self.client.get("/api/messages"), 503, "storage_unavailable")


class StartupTest(TestCase):
    def test_default_database_lives_in_backend_data(self):
        backend = Path(__file__).resolve().parents[1]
        with patch.dict(os.environ, CHENGTAI_DB_PATH=""):
            self.assertEqual(default_path(), backend / "data" / "chengtai.db")

    def test_packaged_database_uses_local_app_data_unless_overridden(self):
        with TemporaryDirectory() as folder, patch("chengtai.db.FROZEN", True), \
                patch.dict(os.environ, LOCALAPPDATA=folder, CHENGTAI_DB_PATH=""):
            self.assertEqual(default_path(), Path(folder) / "Chengtai" / "data" / "chengtai.db")
            custom = Path(folder) / "other" / "work.db"
            os.environ["CHENGTAI_DB_PATH"] = str(custom)
            self.assertEqual(default_path(), custom)

    def test_command_serves_only_local_connections(self):
        with patch("uvicorn.run") as run:
            runpy.run_module("chengtai", run_name="__main__")
        self.assertEqual(run.call_args.kwargs["host"], "127.0.0.1")
        self.assertEqual(run.call_args.kwargs["port"], 8000)

    def test_static_files_and_api_share_the_local_origin(self):
        with TemporaryDirectory() as folder:
            dist = Path(folder) / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("澄台", encoding="utf-8")
            with patch("chengtai.app.FRONTEND_DIST", dist):
                app = create_app(Path(folder) / "inbox.db")
            with panel(app, base_url=BASE_URL) as client:
                self.assertEqual(client.get("/").text, "澄台")
                self.assertEqual(client.get("/api/messages").json()["total"], 0)

    def test_environment_path_and_restart(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "data" / "inbox.db"
            with patch.dict(os.environ, CHENGTAI_DB_PATH=str(path), CHENGTAI_LOCAL_MODEL=""):
                app = create_app()
                self.assertFalse(path.exists())
                with panel(app, base_url=BASE_URL) as client:
                    payload = {"submission_id": str(uuid4()), "content": "重启"}
                    result = client.post("/api/messages/manual", json=payload)
                    self.assertEqual(result.status_code, 201)
                self.assertTrue(path.is_file())
                with panel(create_app(), base_url=BASE_URL) as restarted:
                    self.assertEqual(restarted.get("/api/messages").json()["total"], 1)
