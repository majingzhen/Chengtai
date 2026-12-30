from concurrent.futures import ThreadPoolExecutor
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


PANEL = "http://127.0.0.1:8000"
BUDGET = {"max_steps": None, "max_minutes": None, "max_output_chars": None, "max_tokens": None}
BRIEF = {
    "goal": "核对清单", "inputs": [], "deliverables": [{"kind": "text", "name": "回复"}],
    "acceptance": [{"id": "a", "type": "manual", "text": "已核对"},
                   {"id": "b", "type": "auto", "text": "简短", "target": "回复", "check": "max_chars", "value": 30}],
    "constraints": {"max_steps": 3}, "permissions": ["model"],
}


def create_task(client, **fields):
    item_id = str(uuid4())
    response = client.post("/api/items", json={"id": item_id, "title": "清单", "kind": "task", **fields})
    response.raise_for_status()
    return f"/api/items/{item_id}"


class BriefTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.transport = self.enterContext(patch("http.client.HTTPConnection.request", side_effect=AssertionError))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "brief.db"
        self.client = self.enterContext(panel(create_app(self.path), base_url=PANEL))
        self.url = create_task(self.client)

    def save(self, **fields):
        return self.client.put(self.url + "/brief", json={**BRIEF, "version": 1, **fields})

    def test_invalid_contracts_and_unavailable_permissions(self):
        for fields in [{"goal": " "}, {"acceptance": []}, {"deliverables": []}, {"acceptance": [{}]},
                       {"acceptance": [BRIEF["acceptance"][0]] * 2}, {"deliverables": BRIEF["deliverables"] * 2},
                       {"constraints": {"max_tokens": False}}, {"constraints": {"max_minutes": 0}},
                       {"acceptance": [{**BRIEF["acceptance"][1], "target": "未知"}]},
                       {"acceptance": [{**BRIEF["acceptance"][1], "check": "other"}]},
                       {"acceptance": [{**BRIEF["acceptance"][1], "check": "contains"}]}]:
            with self.subTest(fields=fields):
                self.assertEqual(self.save(**fields).json(), failures.classify("invalid_brief"))
        for permissions in [[], ["model", "fs.read"], ["web.fetch"], ["msg.search"], ["verdict.decide"]]:
            self.assertEqual(self.save(permissions=permissions).json()["code"], "permission_unavailable")
        self.assertIsNone(self.client.get(self.url).json()["brief"])
        self.assertEqual(self.save().status_code, 200)
        self.url = create_task(self.client, kind="todo")
        self.assertEqual(self.save().json()["code"], "invalid_state")

    def test_linked_input_and_late_protection(self):
        receipt = self.client.post("/api/messages/manual", json={
            "content": "请确认清单\n原文有名单", "submission_id": str(uuid4()),
        }).json()
        message = "/api/messages/" + receipt["id"]
        self.client.post(message + "/classify", json={"version": 1, "category": "action", "as_task": True})
        inputs = [{"kind": "message", "id": receipt["id"]}]
        self.assertEqual(self.save(inputs=inputs).json()["code"], "invalid_brief")
        self.url = "/api/items/" + self.client.get(message).json()["item"]["id"]
        self.assertEqual(self.save(inputs=inputs, version=2).json()["brief_version"], 1)
        self.client.put("/api/settings", json={"version": 1, "sensitive_keywords": ["名单"]})
        self.assertEqual(self.save(inputs=inputs, version=3).json()["code"], "protected")
        self.assertEqual(self.transport.call_count, 0)

    def test_sensitive_item_and_each_text_field_are_refused_without_a_run(self):
        for fields in [{"goal": "薪酬"}, {"deliverables": [{"name": "薪酬", "kind": "text"}]},
                       {"acceptance": [{**BRIEF["acceptance"][0], "text": "薪酬"}]}]:
            response = self.save(**fields)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json(), failures.classify("protected"))
        self.url = create_task(self.client, sensitive=True)
        self.assertEqual(self.save().json()["code"], "protected")
        self.url = create_task(self.client, note="内部说明")
        self.client.put("/api/settings", json={"version": 1, "sensitive_keywords": ["内部"]})
        self.assertEqual(self.save().json()["code"], "protected")
        with connect(self.path) as db:
            for table in ["briefs", "runs"]:
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.transport.call_count, 0)

    def test_versions_append_and_default_budget_comes_from_settings(self):
        self.assertEqual(self.client.get("/api/settings").json()["default_budget"], BUDGET)
        updated = self.client.put("/api/settings", json={"version": 1, "default_budget": {**BUDGET, "max_minutes": 9}})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(self.save().json()["brief_version"], 1)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.save(version=2, goal="新目标"), range(2)))
        self.assertCountEqual([r.status_code for r in results], [200, 409])
        detail = self.client.get(self.url).json()
        self.assertEqual((detail["version"], detail["brief"]["version"], detail["brief"]["goal"]), (3, 2, "新目标"))
        self.assertEqual(detail["brief"]["constraints"], {**BUDGET, "max_steps": 3, "max_minutes": 9})
        with connect(self.path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT goal FROM briefs ORDER BY version")], ["核对清单", "新目标"])

    def test_previous_v5_upgrades_once_and_missing_budget_is_an_error(self):
        with connect(self.path) as db:
            before_sources(db)
            db.execute("DROP TRIGGER IF EXISTS briefs_append_only")
            db.execute("DELETE FROM settings WHERE key='default_budget'")
        initialize(self.path)
        self.assertEqual(self.client.get("/api/settings").json()["default_budget"], BUDGET)
        with connect(self.path) as db:
            db.execute("DELETE FROM settings WHERE key='default_budget'")
        with self.assertRaisesRegex(RuntimeError, "default_budget"):
            initialize(self.path)
