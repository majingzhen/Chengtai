from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai import failures
from chengtai.app import create_app
from chengtai.db import connect, initialize
from legacy_schema import before_sources
from run_helpers import panel


class ReadStateTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "local.db"
        self.client = self.enterContext(panel(create_app(self.path), base_url="http://127.0.0.1"))

    def submit(self, content, sensitive=False):
        data = {"submission_id": str(uuid4()), "content": content, "sensitive": sensitive}
        response = self.client.post("/api/messages/manual", json=data)
        self.assertEqual(response.status_code, 201)
        return response.json()["id"]

    def test_version_three_upgrade_keeps_messages_and_starts_unread(self):
        message_id = self.submit("请确认上线清单")
        with connect(self.path) as db:
            before_sources(db)
            before = dict(db.execute("SELECT * FROM messages").fetchone())
            for table in ("run_events", "runs", "briefs", "model_endpoints"):
                db.execute(f"DROP TABLE IF EXISTS {table}")
            db.execute("DELETE FROM settings WHERE key IN ('triage_endpoint_id', 'delegate_endpoint_id', 'default_budget')")
            db.execute("DROP TABLE IF EXISTS message_reads")
            db.execute("PRAGMA user_version=3")
        initialize(self.path)
        with connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 13)
            self.assertEqual(dict(db.execute("SELECT * FROM messages").fetchone()), dict(before, bulk=0, body_html=None))
            self.assertEqual(db.execute("SELECT count(*) FROM message_reads").fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            foreign_key = db.execute("PRAGMA foreign_key_list(message_reads)").fetchone()
            self.assertEqual(tuple(foreign_key)[2:5], ("messages", "message_id", "id"))
        backup, = self.path.parent.glob("local_v3_*.db")
        with connect(backup) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(dict(db.execute("SELECT * FROM messages").fetchone()), before)
        self.assertIs(self.client.get(f"/api/messages/{message_id}").json()["read"], False)

    def test_read_is_explicit_idempotent_and_survives_replay_and_restart(self):
        data = {"submission_id": str(uuid4()), "content": "请确认新版上线清单"}
        receipt = self.client.post("/api/messages/manual", json=data).json()
        url = "/api/messages/" + receipt["id"]
        before = self.client.get(url).json()
        self.assertIs(before["read"], False)
        self.assertIs(self.client.get("/api/messages").json()["items"][0]["read"], False)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM message_reads").fetchone()[0], 0)
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: self.client.put(url + "/read", json={}), range(10)))
        for result in results:
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json(), {"id": receipt["id"], "read": True})
        with connect(self.path) as db:
            first, = db.execute("SELECT read_at FROM message_reads").fetchall()
            self.assertIsNotNone(datetime.fromisoformat(first[0]).tzinfo)
        self.assertEqual(self.client.put(url + "/read", json={}).status_code, 200)
        self.assertTrue(self.client.post("/api/messages/manual", json=data).json()["replayed"])
        with panel(create_app(self.path), base_url="http://127.0.0.1") as restarted:
            self.assertEqual(restarted.get(url).json(), {**before, "read": True})
            self.assertIs(restarted.get("/api/messages").json()["items"][0]["read"], True)
        with connect(self.path) as db:
            self.assertEqual([row[0] for row in db.execute("SELECT read_at FROM message_reads")], [first[0]])

    def test_unread_and_pending_counts_filters_and_pagination(self):
        first = self.submit("清单有更新")
        second = self.submit("会议纪要有更新")
        third = self.submit("项目有调整")
        self.submit("内部通知", sensitive=True)
        self.submit("等我通知")
        self.assertEqual(self.client.put(f"/api/messages/{second}/read", json={}).status_code, 200)
        url = "/api/messages"
        self.assertEqual(self.client.get(url + "?unread=true").json()["total"], 4)
        self.assertEqual(self.client.get(url + "?category=pending").json()["total"], 4)
        query = {"source": "manual", "unread": True, "sensitive": False, "category": "pending", "limit": 1}
        page = self.client.get(url, params=query).json()
        self.assertEqual(page["total"], 2)
        self.assertEqual([row["id"] for row in page["items"]], [third])
        next_page = self.client.get(url, params={**query, "cursor": page["next_cursor"]}).json()
        self.assertEqual([row["id"] for row in next_page["items"]], [first])
        self.assertIsNone(next_page["next_cursor"])
        self.assertEqual(self.client.get(url, params={**query, "source": "other"}).json()["total"], 0)
        self.assertEqual(self.client.get(url, params={**query, "unread": False}).json()["items"][0]["id"], second)
        self.assertEqual(self.client.put(f"/api/messages/{third}/read", json={}).status_code, 200)
        self.assertEqual(self.client.get(url + "?unread=true").json()["total"], 3)
        self.assertEqual(self.client.get(url + "?category=pending").json()["total"], 4)

    def test_read_validates_empty_object_and_missing_message(self):
        message_id = self.submit("仅供参考")
        url = f"/api/messages/{message_id}/read"
        for body in [{"read": True}, [], None]:
            response = self.client.put(url, json=body, headers={"content-type": "application/json"})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json(), failures.classify("invalid_input"))
        response = self.client.put(f"/api/messages/{uuid4()}/read", json={})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), failures.classify("not_found"))
        self.assertIs(self.client.get(f"/api/messages/{message_id}").json()["read"], False)
