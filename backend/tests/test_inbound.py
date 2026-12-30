import hashlib
import hmac
import json
import logging
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai.app import create_app
from chengtai.db import connect
from run_helpers import panel


URL = "/api/settings/sources"
PUSH = "push"


class PushCase(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.app = create_app(self.path)
        self.client = panel(self.app, base_url="http://127.0.0.1")
        self.enterContext(self.client)

    def endpoint(self, account="laptop", client=None):
        response = (client or self.client).post(URL, json={"plugin": PUSH, "account_id": account, "config": {}})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def payload(self, **overrides):
        return {"chat_id": "room-1", "external_id": "msg-1", "content": "请确认新版上线清单", **overrides}

    def sign(self, secret, body, timestamp=None, *, raw=None):
        raw = raw if raw is not None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        stamp = str(int(time.time()) if timestamp is None else timestamp)
        digest = hmac.new(secret.encode("utf-8"), stamp.encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
        return raw, {"X-Chengtai-Timestamp": stamp, "X-Chengtai-Signature": digest,
                     "Content-Type": "application/json"}

    def push(self, endpoint_id, secret, body=None, *, timestamp=None, signature=None, headers=None, raw=None,
             client=None):
        raw, signed = self.sign(secret, body if body is not None else self.payload(), timestamp, raw=raw)
        if signature is not None:
            signed["X-Chengtai-Signature"] = signature
        signed.update(headers or {})
        target = client or self.client
        return target.post("/api/inbound/push/" + endpoint_id, content=raw, headers=signed)

    def messages(self):
        with connect(self.path) as db:
            return db.execute("SELECT * FROM messages ORDER BY received_at, rowid").fetchall()

    def test_creation_shows_secret_once_and_endpoint_is_listed_as_plugin(self):
        created = self.endpoint()
        secret = created.pop("secret")
        self.assertTrue(secret and len(secret) >= 32)
        self.assertEqual((created["plugin"], created["account_id"], created["enabled"], created["has_secret"]),
                         (PUSH, "laptop", True, True))
        listing = self.client.get(URL)
        self.assertNotIn(secret, listing.text)
        self.assertIn(PUSH, [spec["id"] for spec in listing.json()["plugins"]])
        spec = next(spec for spec in listing.json()["plugins"] if spec["id"] == PUSH)
        self.assertTrue(spec["generated_secret"])
        row = listing.json()["sources"][0]
        self.assertEqual((row["state"], row["failure"]), ("running", None))
        self.assertNotIn("secret", row)
        updated = self.client.put(URL + "/" + created["id"], json={"enabled": False, "version": 1})
        self.assertEqual(updated.status_code, 200)
        self.assertNotIn(secret, updated.text)
        probe = self.client.post(URL + "/test", json={"id": created["id"]})
        self.assertEqual(probe.json(), {"ok": True})
        self.assertNotIn(secret, probe.text)
        duplicate = self.client.post(URL, json={"plugin": PUSH, "account_id": "laptop", "config": {}})
        self.assertEqual(duplicate.status_code, 422)
        self.assertEqual(duplicate.json()["code"], "invalid_input")

    def test_invalid_signature_or_stale_timestamp_writes_nothing(self):
        source = self.endpoint()
        secret = source["secret"]
        body = self.payload()
        cases = [
            ("缺签名", self.push(source["id"], secret, body, signature="")),
            ("错签名", self.push(source["id"], secret, body, signature="0" * 64)),
            ("错密钥", self.push(source["id"], uuid4().hex, body)),
            ("旧时间戳", self.push(source["id"], secret, body, timestamp=int(time.time()) - 301)),
            ("未来时间戳", self.push(source["id"], secret, body, timestamp=int(time.time()) + 301)),
            ("非数字时间戳", self.push(source["id"], secret, body, timestamp="now")),
        ]
        for name, response in cases:
            with self.subTest(name):
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["code"], "bad_signature")
                self.assertFalse(response.json()["retryable"])
                self.assertEqual(response.json()["fix"], {"label": "核对端点密钥", "action": "open_endpoint_secret"})
        self.assertEqual(self.messages(), [])
        with connect(self.path) as db:
            for table in ("runs", "suggestions", "digests"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        raw, signed = self.sign(secret, body)
        tampered = raw.replace("确认".encode(), "取消".encode())
        response = self.client.post("/api/inbound/push/" + source["id"], content=tampered, headers=signed)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.messages(), [])
        inside = self.push(source["id"], secret, body, timestamp=int(time.time()) - 299)
        self.assertEqual(inside.status_code, 201)

    def test_receipt_matches_manual_deduplication_and_ignored_identity_fields(self):
        source = self.endpoint()
        content = "请确认方案"
        manual = self.client.post("/api/messages/manual", json={"submission_id": str(uuid4()), "content": content}).json()
        body = self.payload(content=content, source="manual", account_id="evil", thread_id="ignored", mentions=[{}])
        first = self.push(source["id"], source["secret"], body)
        self.assertEqual(first.status_code, 201)
        receipt = first.json()
        self.assertEqual(set(receipt), {"id", "category", "reason", "sensitive", "item_id", "replayed"})
        self.assertEqual({key: receipt[key] for key in ("category", "reason", "sensitive", "item_id", "replayed")},
                         {key: manual[key] for key in ("category", "reason", "sensitive", "item_id", "replayed")})
        stored = next(row for row in self.messages() if row["source"] == PUSH)
        self.assertEqual((stored["source"], stored["account_id"], stored["external_id"]), (PUSH, "laptop", "msg-1"))
        replay = self.push(source["id"], source["secret"], body)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), dict(receipt, replayed=True))
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 2)
        conflict_body = self.payload(content="完全不同的内容", external_id="msg-1")
        conflict = self.push(source["id"], source["secret"], conflict_body)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["code"], "identity_conflict")
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE source='push'").fetchone()[0], 1)
            last_ok = db.execute("SELECT last_ok_at FROM sources WHERE id=?", (source["id"],)).fetchone()[0]
        self.assertTrue(last_ok)

    def test_two_endpoints_same_external_id_are_independent_and_no_panel_token_needed(self):
        first, second = self.endpoint("first"), self.endpoint("second")
        self.assertNotEqual(first["secret"], second["secret"])
        raw = TestClient(self.app, base_url="http://127.0.0.1")
        a = self.push(first["id"], first["secret"], self.payload(content="同一编号甲"), client=raw,
                      headers={"Origin": "https://evil.invalid"})
        b = self.push(second["id"], second["secret"], self.payload(content="同一编号乙"), client=raw)
        self.assertEqual((a.status_code, b.status_code), (201, 201))
        self.assertNotEqual(a.json()["id"], b.json()["id"])
        rows = self.messages()
        self.assertEqual([(row["account_id"], row["external_id"], row["content"]) for row in rows],
                         [("first", "msg-1", "同一编号甲"), ("second", "msg-1", "同一编号乙")])
        bad = self.push(second["id"], first["secret"], self.payload(content="串密钥"), client=raw)
        self.assertEqual(bad.status_code, 401)
        unknown = self.push(str(uuid4()), first["secret"], self.payload(content="未知端点"), client=raw)
        self.assertEqual(unknown.status_code, 404)

    def test_disabled_endpoint_rejects_and_history_remains(self):
        source = self.endpoint()
        self.assertEqual(self.push(source["id"], source["secret"], self.payload()).status_code, 201)
        stopped = self.client.put(URL + "/" + source["id"], json={"enabled": False, "version": 1})
        self.assertEqual(stopped.json()["state"], "stopped")
        rejected = self.push(source["id"], source["secret"], self.payload(external_id="msg-2", content="停用后"))
        self.assertEqual(rejected.status_code, 403)
        self.assertEqual(rejected.json()["code"], "endpoint_disabled")
        history = self.client.get("/api/messages", params={"source": PUSH}).json()
        self.assertEqual(history["total"], 1)
        self.assertEqual(history["items"][0]["id"], self.messages()[0]["id"])
        enabled = self.client.put(URL + "/" + source["id"], json={"enabled": True, "version": 2})
        self.assertEqual(enabled.json()["state"], "running")
        accepted = self.push(source["id"], source["secret"], self.payload(external_id="msg-3", content="恢复后"))
        self.assertEqual(accepted.status_code, 201)

    def test_invalid_payload_is_rejected_without_trace_and_secret_never_logged(self):
        source = self.endpoint()
        for body in ({"chat_id": "room", "external_id": "x"}, self.payload(content=""), self.payload(sensitive="yes"),
                     self.payload(direction="sideways"), self.payload(chat_type="channel")):
            with self.subTest(body=body):
                response = self.push(source["id"], source["secret"], body)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["code"], "invalid_input")
        raw, headers = self.sign(source["secret"], None, raw=b"{")
        malformed = self.client.post("/api/inbound/push/" + source["id"], content=raw, headers=headers)
        self.assertEqual(malformed.status_code, 422)
        with self.assertLogs(level=logging.INFO) as logs:
            ok = self.push(source["id"], source["secret"], self.payload(content="请确认日志"))
            self.assertEqual(ok.status_code, 201)
        self.assertFalse(any(source["secret"] in line for line in logs.output))
        self.assertEqual(len(self.messages()), 1)

    def test_push_endpoint_survives_restart_and_sensitive_flag_is_kept(self):
        source = self.endpoint()
        self.assertEqual(self.push(source["id"], source["secret"], self.payload(sensitive=True)).status_code, 201)
        self.app.state.sources.close()
        reopened = create_app(self.path)
        with panel(reopened, base_url="http://127.0.0.1") as client:
            rows = client.get(URL).json()["sources"]
            self.assertEqual((rows[0]["state"], rows[0]["failure"]), ("running", None))
            replay = self.push(source["id"], source["secret"], self.payload(sensitive=True), client=client)
            self.assertEqual(replay.status_code, 200)
            self.assertTrue(replay.json()["sensitive"])
        message = self.messages()[0]
        self.assertEqual((message["sensitive"], message["category"]), (1, "action"))
