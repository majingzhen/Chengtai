from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai.app import create_app
from chengtai.db import connect, initialize
from run_helpers import panel


class OperationsTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.client = self.enterContext(panel(create_app(self.path), base_url="http://127.0.0.1:8000"))
        self.item_id = str(uuid4())
        self.item_url = f"/api/items/{self.item_id}"
        created = self.client.post("/api/items", json={"id": self.item_id, "title": "核对清单", "kind": "task"})
        self.assertEqual(created.status_code, 201)
        result = self.client.post(self.item_url + "/artifacts", json={"version": 1, "name": "答复", "body": "已核对"})
        self.assertEqual(result.status_code, 201)
        self.payload = {
            "kind": "verdict.decide", "target_kind": "item", "target_id": self.item_id,
            "params": {"action": "manual", "artifact_id": result.json()["artifact_id"], "closed": True},
        }

    def propose(self):
        response = self.client.post("/api/operations", json=self.payload)
        self.assertEqual(response.status_code, 201)
        return "/api/operations/" + response.json()["id"]

    def evidence(self):
        with connect(self.path) as db:
            return [dict(row) for row in db.execute("SELECT * FROM learning_evidence ORDER BY rowid")]

    def assert_no_verdict(self, evidence=()):
        item = self.client.get(self.item_url).json()
        self.assertEqual(item["verdicts"], [])
        self.assertIsNone(item["final"])
        self.assertEqual(item["status"], "in_progress")
        self.assertEqual(self.evidence(), list(evidence))

    def test_pins_and_preview_are_immutable_and_deadline_edit_does_not_invalidate(self):
        url = self.propose()
        operation = self.client.get(url).json()
        self.assertEqual(operation["status"], "proposed")
        self.assertEqual(operation["params"], self.payload["params"])
        self.assertEqual(operation["preview"]["name"], "答复")
        self.assertTrue(operation["preview"]["closed"])
        pins = operation["pins"]
        self.assertEqual(pins["artifact_id"], self.payload["params"]["artifact_id"])
        self.assertEqual(pins["artifact_version"], 1)
        self.assertEqual(pins["context_version"], 0)
        self.assertEqual(pins["item_status"], "in_progress")
        self.assertIsNone(pins["brief_version"])
        self.assertNotIn("item_version", pins)
        self.assertEqual(self.client.put(url, json={"closed": False}).status_code, 405)
        self.assertEqual(self.client.post(url + "/confirm", json={"closed": False}).status_code, 422)
        self.assertEqual(self.client.post(self.item_url + "/actions", json={
            "version": 2, "action": "edit", "due_at": "2026-12-19T08:00:00Z",
        }).status_code, 200)
        self.assertEqual(self.client.get(url).json(), operation)
        self.assertEqual(self.client.post(url + "/confirm").status_code, 200)
        item = self.client.get(self.item_url).json()
        self.assertEqual(item["status"], "done")
        self.assertEqual(item["due_at"], "2026-12-19T08:00:00+00:00")

    def test_concurrent_confirm_and_restart_replay_the_same_receipt(self):
        url = self.propose()
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: self.client.post(url + "/confirm"), range(4)))
        self.assertTrue(all(response.status_code == 200 for response in responses))
        replies = [r.json() for r in responses]
        self.assertEqual(sum(not r["duplicate"] for r in replies), 1)
        initialize(self.path)
        repeated = self.client.post(url + "/confirm").json()
        self.assertTrue(repeated["duplicate"])
        operation = self.client.get(url).json()
        self.assertEqual(operation["status"], "done")
        for result in [*replies, repeated]:
            self.assertEqual(result["receipt"], operation["receipt"])
        item = self.client.get(self.item_url).json()
        verdict, = item["verdicts"]
        self.assertEqual(verdict["operation_id"], operation["id"])
        self.assertEqual(verdict["id"], operation["receipt"]["verdict_id"])
        self.assertEqual(item["version"], 3)
        self.assertEqual(self.client.post(url + "/cancel").json()["code"], "invalid_state")

    def test_two_proposals_for_the_same_manual_artifact_only_decide_once(self):
        self.payload["params"]["closed"] = False
        urls = [self.propose(), self.propose()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda url: self.client.post(url + "/confirm"), urls))
        self.assertCountEqual([r.status_code for r in results], [200, 409])
        self.assertEqual(next(r for r in results if r.status_code == 409).json()["code"], "invalid_state")
        self.assertEqual(len(self.client.get(self.item_url).json()["verdicts"]), 1)

    def test_cancel_and_create_a_new_proposal_with_a_different_decision(self):
        original = self.propose()
        cancelled = self.client.post(original + "/cancel")
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.json()["status"], "cancelled")
        self.assertEqual(self.client.post(original + "/confirm").json()["code"], "invalid_state")
        self.assert_no_verdict()
        self.payload["params"]["closed"] = False
        other = self.propose()
        self.assertNotEqual(other, original)
        self.assertEqual(self.client.post(other + "/confirm").json()["status"], "done")
        self.assertEqual(self.client.get(self.item_url).json()["status"], "in_progress")
        self.assertTrue(self.client.get(original).json()["params"]["closed"])

    def test_new_version_and_other_pin_changes_leave_proposal_visible(self):
        url = self.propose()
        for sql, error, restore in [
            ("UPDATE items SET context_version=1", "context_changed", "UPDATE items SET context_version=0"),
            ("UPDATE artifacts SET brief_version=2", "brief_changed", "UPDATE artifacts SET brief_version=NULL"),
            ("UPDATE items SET status='done'", "invalid_state", "UPDATE items SET status='in_progress'"),
        ]:
            with self.subTest(code=error):
                with connect(self.path) as db:
                    db.execute(sql)
                response = self.client.post(url + "/confirm")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], error)
                self.assertEqual(self.client.get(url).json()["status"], "proposed")
                with connect(self.path) as db:
                    db.execute(restore)
        self.client.post(self.item_url + "/artifacts", json={"version": 2, "name": "答复", "body": "新内容"})
        evidence = self.evidence()
        self.assertEqual([row["kind"] for row in evidence], ["artifact"] * 3)
        self.assertEqual(len({row["rule_key"] for row in evidence}), 3)
        changed = self.client.post(url + "/confirm")
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(changed.json()["code"], "artifact_changed")
        self.assertEqual(self.client.get(url).json()["status"], "proposed")
        self.assert_no_verdict(evidence)

    def test_effect_missed_rolls_back_partial_decision_and_is_retryable(self):
        url = self.propose()
        with connect(self.path) as db:
            db.execute("""CREATE TRIGGER no_completion BEFORE UPDATE OF status ON items
                          WHEN NEW.status='done' BEGIN SELECT RAISE(IGNORE); END""")
        response = self.client.post(url + "/confirm")
        self.assertEqual(response.status_code, 200)
        failed = response.json()
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["receipt"]["code"], "effect_missed")
        self.assertTrue(failed["receipt"]["retryable"])
        self.assertEqual(set(failed["receipt"]), {"code", "message", "retryable", "fix", "detail"})
        self.assertEqual(self.client.get(url).json()["receipt"], failed["receipt"])
        self.assert_no_verdict()
        with connect(self.path) as db:
            db.execute("DROP TRIGGER no_completion")
        retry = self.client.post(url + "/confirm").json()
        self.assertEqual(retry["status"], "done")
        self.assertEqual(len(self.client.get(self.item_url).json()["verdicts"]), 1)

    def test_hash_change_during_execution_is_detected_and_reverted(self):
        url = self.propose()
        with connect(self.path) as db:
            db.execute("""CREATE TRIGGER change_body AFTER INSERT ON verdicts
                          BEGIN UPDATE artifacts SET body='已变动' WHERE id=NEW.artifact_id; END""")
        result = self.client.post(url + "/confirm").json()
        self.assertEqual(result["receipt"]["code"], "effect_missed")
        self.assert_no_verdict()
        self.assertEqual(self.client.get(self.item_url).json()["artifacts"][0]["body"], "已核对")

    def test_failure_after_decision_write_rolls_back_before_retry(self):
        url = self.propose()
        with patch("chengtai.effects.missed", side_effect=RuntimeError("interrupted")):
            failed = self.client.post(url + "/confirm")
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(failed.json()["code"], "storage_unavailable")
        self.assertEqual(self.client.get(url).json()["status"], "proposed")
        self.assert_no_verdict()
        self.assertEqual(self.client.post(url + "/confirm").json()["status"], "done")

    def test_only_supported_manual_params_and_bodyless_actions_are_accepted(self):
        for invalid in [{"kind": "unknown"}, {"pins": {}}, {"target_kind": "message"},
                        {"params": {**self.payload["params"], "action": "accept"}},
                        {"params": {**self.payload["params"], "closed": 1}}]:
            response = self.client.post("/api/operations", json={**self.payload, **invalid})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.post("/api/operations").status_code, 422)
        self.assertEqual(self.client.post("/api/operations/missing/confirm").status_code, 404)
        self.assertEqual(self.client.get("/api/operations/missing").status_code, 404)
        url = self.propose()
        self.assertEqual(self.client.post(url + "/cancel", content="x").status_code, 422)
        self.assertEqual(self.client.get(url).json()["status"], "proposed")
