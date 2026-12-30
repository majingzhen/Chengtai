from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from chengtai.app import create_app
from chengtai.db import connect
from chengtai.items import ChangeConflict, ensure_todo
from run_helpers import panel


class FailureTest(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "chengtai.db"
        self.client = self.enterContext(panel(
            create_app(self.path), base_url="http://127.0.0.1:8000", raise_server_exceptions=False,
        ))

    def assert_failure(self, response, status, code, *, line=None):
        self.assertEqual(response.status_code, status)
        failure = response.json()
        self.assertEqual(set(failure), {"code", "message", "retryable", "fix", "detail"})
        self.assertEqual(failure["code"], code)
        self.assertTrue(failure["message"].strip())
        self.assertIs(failure["retryable"], status == 503)
        self.assertEqual(failure["detail"], {} if line is None else {"line": line})
        if code == "method_not_allowed":
            self.assertIsNone(failure["fix"])
        else:
            self.assertEqual(set(failure["fix"]), {"label", "action"})
            self.assertTrue(failure["fix"]["label"].strip())
            self.assertTrue(failure["fix"]["action"].strip())
        return failure

    def test_method_not_allowed_has_no_fix(self):
        self.assert_failure(self.client.delete("/api/messages"), 405, "method_not_allowed")

    def test_unknown_path_without_frontend_build_has_a_failure_body(self):
        with patch("chengtai.app.FRONTEND_DIST", self.path.parent / "missing"):
            app = create_app(self.path)
        with panel(app, base_url="http://127.0.0.1:8000", follow_redirects=False) as client:
            self.assert_failure(client.get("/api/messages/"), 404, "not_found")

    def test_request_checks_and_routing_never_echo_input(self):
        for response, status, code in [
            (self.client.get("/api/messages", headers={"Origin": "https://other.invalid"}), 401, "bad_token"),
            (self.client.get("/api/unknown"), 404, "not_found"),
            (self.client.post("/api/messages/manual", content="private-input"), 422, "invalid_input"),
            (self.client.post("/api/messages/manual", json={"content": "private-input"}), 422, "invalid_input"),
        ]:
            with self.subTest(code=code):
                self.assert_failure(response, status, code)
                self.assertNotIn("private-input", response.text)

    def test_message_and_item_conflicts_keep_their_codes(self):
        url = "/api/messages/manual"
        payload = {"submission_id": str(uuid4()), "content": "请确认清单"}
        receipt = self.client.post(url, json=payload).json()
        with connect(self.path) as db:
            item_id = ensure_todo(db, receipt["id"], payload["content"], False)
        classify = f"/api/messages/{receipt['id']}/classify"
        artifact = f"/api/items/{item_id}/artifacts"
        for response, code in [
            (self.client.post(url, json={**payload, "content": "修改后的清单"}), "identity_conflict"),
            (self.client.post(classify, json={"version": 2, "category": "info"}), "stale_version"),
            (self.client.post(classify, json={"version": 1, "category": "info"}), "confirm_skip"),
            (self.client.post(artifact, json={"version": 1, "name": "回复草稿", "body": "第一版"}), "invalid_state"),
        ]:
            with self.subTest(code=code):
                self.assert_failure(response, 409, code)

    def test_preferences_line_is_in_detail_and_in_the_server_message(self):
        url = "/api/settings/learned"
        revision = self.client.get(url).json()["revision"]
        response = self.client.put(url, json={"revision": revision, "content": "# 偏好\nprivate-input"})
        failure = self.assert_failure(response, 422, "invalid_preferences", line=2)
        self.assertIn("第 2 行", failure["message"])
        self.assertNotIn("private-input", response.text)

    def test_preferences_file_error_does_not_invent_a_line_number(self):
        url = "/api/settings/learned"
        revision = self.client.get(url).json()["revision"]
        response = self.client.put(url, json={"revision": revision, "content": "\x00"})
        failure = self.assert_failure(response, 422, "invalid_preferences", line=0)
        self.assertNotIn("第 0 行", failure["message"])

    def test_preferences_conflict(self):
        url = "/api/settings/learned"
        response = self.client.put(url, json={"revision": "old", "content": "# 偏好"})
        self.assert_failure(response, 409, "preferences_changed")

    def test_unreadable_preferences_are_retryable(self):
        self.path.with_name("LEARNED.md").write_bytes(b"\xff")
        self.assert_failure(self.client.get("/api/settings/learned"), 503, "preferences_unavailable")

    def test_unregistered_exceptions_never_expose_their_text(self):
        for error in [
            RuntimeError("private-input"), ChangeConflict("private-input"), HTTPException(500, "private-input"),
        ]:
            with self.subTest(error=type(error)), patch("chengtai.queries.inbox", side_effect=error):
                response = self.client.get("/api/messages")
                self.assert_failure(response, 503, "storage_unavailable")
                self.assertNotIn("private-input", response.text)

    def test_missing_record_and_unexpected_lookup_failures_are_distinct(self):
        for endpoint, handler, data in [
            ("/api/messages/missing/classify", "items.reclassify", {"version": 1, "category": "info"}),
            ("/api/items/missing/artifacts", "review.save_artifact", {"version": 1, "name": "回复草稿", "body": "第一版"}),
        ]:
            with self.subTest(endpoint=endpoint):
                self.assert_failure(self.client.post(endpoint, json=data), 404, "not_found")
                with patch(f"chengtai.{handler}", side_effect=KeyError("private-input")):
                    response = self.client.post(endpoint, json=data)
                self.assert_failure(response, 503, "storage_unavailable")
                self.assertNotIn("private-input", response.text)
