import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai import triage
from chengtai.app import create_app
from chengtai.db import connect, initialize
from run_helpers import panel, triaged, wait_for
from test_briefs import BRIEF, PANEL, create_task
from test_models import LOCAL


def prepare(client, **fields):
    url = create_task(client)
    response = client.put(url + "/brief", json={**BRIEF, "version": 1, **fields})
    response.raise_for_status()
    return url


def configure(client):
    endpoint = client.post("/api/settings/models", json=LOCAL).json()
    response = client.put("/api/settings", json={"version": 1, "delegate_endpoint_id": endpoint["id"]})
    response.raise_for_status()
    return endpoint


class RunTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.enterContext(patch("http.client.HTTPConnection.request", side_effect=AssertionError))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.db"
        self.started = threading.Event()
        self.release = threading.Event()
        self.model = Mock()
        self.model.suggest.return_value = triage.Decision("wait", "model")

    def slow(self, *args):
        self.started.set()
        if not self.release.wait(5):
            raise AssertionError("超时")
        return triage.Decision("info", "model")

    def start(self):
        self.client = self.enterContext(panel(create_app(self.path, self.model, delegate=self.slow), base_url=PANEL))
        self.addCleanup(self.release.set)
        configure(self.client)

    def send(self):
        return self.client.post("/api/messages/manual", json={"submission_id": str(uuid4()), "content": "普通内容"}).json()

    def test_receipt_does_not_wait_and_manual_choice_wins(self):
        self.start()
        self.model.suggest.side_effect = self.slow
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.send)
            self.assertTrue(self.started.wait(3))
            receipt = future.result(timeout=1)
            self.assertIsNone(receipt["category"])
            response = self.client.post(f"/api/messages/{receipt['id']}/classify", json={"category": "action", "version": 1})
            self.assertEqual(response.status_code, 200)
            self.release.set()
        row = triaged(self.path, receipt["id"])
        self.assertEqual((row["state"], row["category"], row["reason"]), ("cancelled", "action", "manual"))

    def test_one_active_run_while_triage_progresses_and_cancel_is_idempotent(self):
        self.start()
        url = prepare(self.client)
        with ThreadPoolExecutor(4) as pool:
            responses = list(pool.map(lambda _: self.client.post(url + "/runs", json={"version": 2, "brief_version": 1}), range(4)))
        self.assertCountEqual([r.status_code for r in responses], [202, 409, 409, 409])
        self.assertTrue(all(r.json()["code"] == "run_active" for r in responses if r.status_code == 409))
        run_id = next(r.json()["run_id"] for r in responses if r.status_code == 202)
        self.assertTrue(self.started.wait(2))
        run = "/api/runs/" + run_id
        self.assertEqual(self.client.get(run).json()["state"], "running")
        self.assertEqual(self.client.get(url).json()["active_run"]["id"], run_id)
        row = triaged(self.path, self.send()["id"])
        self.assertEqual((row["state"], row["category"]), ("succeeded", "wait"))
        for _ in range(2):
            self.assertEqual(self.client.post(run + "/cancel").json()["state"], "cancelled")
        self.release.set()
        detail = self.client.get(url).json()
        self.assertEqual(detail["status"], "rejected")
        self.assertIsNone(detail["active_run"])
        self.assertEqual(detail["artifacts"], [])

    def test_cancelling_item_cancels_active_run_and_discards_late_output(self):
        self.start()
        url = prepare(self.client)
        run_id = self.client.post(url + "/runs", json={"version": 2, "brief_version": 1}).json()["run_id"]
        self.assertTrue(self.started.wait(3))
        item = self.client.get(url).json()
        self.assertEqual((item["status"], item["active_run"]["id"]), ("in_progress", run_id))
        response = self.client.post(url + "/actions", json={"version": item["version"], "action": "cancel"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/runs/" + run_id).json()["state"], "cancelled")
        self.assertEqual(self.client.get(url).json()["status"], "cancelled")
        self.release.set()
        detail = self.client.get(url).json()
        self.assertEqual((detail["status"], detail["active_run"], detail["artifacts"]), ("cancelled", None, []))
        blocked = self.client.post(url + "/runs", json={"version": detail["version"], "brief_version": 1})
        self.assertEqual((blocked.status_code, blocked.json()["code"]), (409, "invalid_state"))

    def test_protection_cancels_in_same_transaction_and_blocks_new_runs(self):
        self.start()
        url = prepare(self.client)
        run_id = self.client.post(url + "/runs", json={"version": 2, "brief_version": 1}).json()["run_id"]
        self.assertTrue(self.started.wait(3))
        change = self.client.post(url + "/actions", json={"version": 3, "action": "edit", "note": "薪酬"})
        self.assertEqual(change.status_code, 200)
        self.assertEqual(self.client.get("/api/runs/" + run_id).json()["state"], "cancelled")
        self.release.set()
        item = self.client.get(url).json()
        self.assertTrue(item["sensitive"])
        self.assertEqual(item["artifacts"], [])
        self.assertEqual(self.client.post(url + "/runs", json={"version": item["version"], "brief_version": 1}).json()["code"], "protected")

    def test_recovery_interrupts_running_retains_queue_and_rechecks_input(self):
        from chengtai import runs

        initialize(self.path)
        with panel(create_app(self.path), base_url=PANEL) as client:
            configure(client)
            url = prepare(client)
            other = prepare(client, goal="后补规则")
        first = runs.enqueue(self.path, url.split("/")[-1], version=2, brief_version=1)["run_id"]
        second = runs.enqueue(self.path, other.split("/")[-1], version=2, brief_version=1)["run_id"]
        self.assertEqual(runs.claim(self.path, "delegate")["id"], first)
        with connect(self.path) as db:
            db.execute("UPDATE settings SET value_json='[\"后补\"]' WHERE key='sensitive_keywords'")
        with panel(create_app(self.path, delegate=self.slow), base_url=PANEL) as client:
            self.assertEqual(client.get("/api/runs/" + first).json()["state"], "interrupted")
            self.assertEqual(client.get(url).json()["status"], "rejected")
            wait_for(lambda: client.get("/api/runs/" + second).json()["error_code"] == "protected")
            self.assertFalse(self.started.is_set())
