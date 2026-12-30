import contextlib
import io
import json
import os
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from chengtai import failures
from chengtai.app import create_app
from chengtai.db import connect, initialize
from run_helpers import panel


BASE_URL = "http://127.0.0.1:8000"


class TokenTest(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.folder / "data" / "local.db"

    def test_missing_wrong_and_forged_origin_requests_are_bad_token(self):
        app = create_app(self.path, token="known-token-value")
        with TestClient(app, base_url=BASE_URL) as raw:
            for headers in ({}, {"X-Chengtai-Token": "wrong"},
                            {"Origin": "https://evil.invalid"},
                            {"Origin": "http://127.0.0.1:5173", "X-Chengtai-Token": "known-token-value"}):
                for method, url in [("GET", "/api/messages"), ("POST", "/api/messages/manual")]:
                    with self.subTest(method=method, headers=headers):
                        if method == "POST":
                            response = raw.post(url, json={}, headers=headers)
                        else:
                            response = raw.get(url, headers=headers)
                        self.assertEqual(response.status_code, 401)
                        self.assertEqual(response.json(), failures.classify("bad_token"))
            # 推送路径不走面板令牌。
            pushed = raw.post("/api/inbound/push/any", json={}, headers={"Origin": "https://evil.invalid"})
            self.assertNotEqual(pushed.status_code, 401)
            self.assertNotEqual(pushed.json().get("code"), "bad_token")
        with panel(app, base_url=BASE_URL) as client:
            self.assertEqual(client.get("/api/messages").status_code, 200)

    def test_token_only_lives_in_startup_link_and_memory(self):
        token = "unique-panel-token-0123456789abcdef"
        dist = self.folder / "dist"
        dist.mkdir()
        (dist / "index.html").write_text("<html><body>panel</body></html>", encoding="utf-8")
        with patch("chengtai.app.FRONTEND_DIST", dist), self.assertLogs(level="DEBUG") as logs:
            app = create_app(self.path, token=token)
            with panel(app, base_url=BASE_URL) as client:
                self.assertNotIn(token, client.get("/").text)
                for url in ["/api/messages", "/api/items", "/api/settings", "/api/settings/learned",
                            "/api/settings/models", "/api/settings/sources", "/api/digest", "/api/review"]:
                    response = client.get(url)
                    self.assertNotIn(token, response.text, url)
                created = client.post("/api/messages/manual", json={
                    "submission_id": "11111111-1111-4111-8111-111111111111", "content": "普通消息",
                })
                self.assertNotIn(token, created.text)
            self.assertTrue(app.state.token == token)
            with connect(self.path) as db:
                self.assertFalse(any(token in line for line in db.iterdump()))
            for file in self.folder.rglob("*"):
                if file.is_file():
                    try:
                        self.assertNotIn(token, file.read_text(encoding="utf-8"))
                    except UnicodeDecodeError:
                        pass
            self.assertFalse(any(token in value for value in os.environ.values()))
            self.assertFalse(any(token in line for line in logs.output))
        # 启动窗口只打印带令牌的链接。
        from chengtai.app import app as runtime_app
        output = io.StringIO()
        with patch("uvicorn.run") as run, contextlib.redirect_stdout(output):
            runpy.run_module("chengtai", run_name="__main__")
        printed = output.getvalue()
        startup_token = runtime_app.state.token
        link = next(line for line in printed.splitlines() if provided_token(line, startup_token))
        self.assertIn(f"http://127.0.0.1:8000/#k={startup_token}", link)
        self.assertEqual(printed.count(startup_token), 1)
        self.assertNotIn(token, printed)
        self.assertEqual(run.call_args.kwargs["host"], "127.0.0.1")
        self.assertEqual(run.call_args.kwargs["port"], 8000)
        self.assertFalse(run.call_args.kwargs.get("access_log", True))

    def test_restart_changes_token_and_old_page_is_rejected(self):
        initialize(self.path)
        first = create_app(self.path)
        second = create_app(self.path)
        self.assertNotEqual(first.state.token, second.state.token)
        self.assertGreaterEqual(len(first.state.token), 20)
        with TestClient(second, base_url=BASE_URL,
                        headers={"X-Chengtai-Token": first.state.token}) as stale:
            response = stale.get("/api/messages")
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json()["code"], "bad_token")
        with panel(second, base_url=BASE_URL) as current:
            self.assertEqual(current.get("/api/messages").status_code, 200)


def provided_token(line, token):
    return token in line
