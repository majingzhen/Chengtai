from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai import items, review, triage
from chengtai.app import create_app
from chengtai.db import connect, initialize
from chengtai.plugins.manual import submit
from chengtai.queries import message_detail
from run_helpers import panel, triaged


class SettingsTest(TestCase):
    disabled = {
        "policies": {},
        "triage_endpoint_id": None, "delegate_endpoint_id": None,
        "summary_endpoint_id": None, "digest.min_interval_minutes": 30,
        "default_budget": {"max_steps": None, "max_minutes": None, "max_output_chars": None, "max_tokens": None},
    }

    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.model = Mock()
        self.model.suggest.return_value = triage.Decision("info", "model")
        self.client = self.enterContext(panel(create_app(self.path, self.model), base_url="http://127.0.0.1:8000"))

    def save_keywords(self, words, version=1):
        return self.client.put("/api/settings", json={"version": version, "sensitive_keywords": words})

    def send(self, content):
        result = self.client.post("/api/messages/manual", json={"submission_id": str(uuid4()), "content": content})
        self.assertEqual(result.status_code, 201)
        receipt = result.json()
        if not receipt["sensitive"] and receipt["reason"] == "unmatched":
            triaged(self.path, receipt["id"])
            return message_detail(self.path, receipt["id"])
        return receipt

    def test_collect_only_and_source_protection_are_reversible_and_skip_models(self):
        def paste(chat, text):
            return self.client.post("/api/messages/manual", json={
                "submission_id": str(uuid4()), "content": text, "chat_name": chat,
            }).json()

        def apply(message, policy):
            self.client.post(f"/api/messages/{message['id']}/classify", json={
                "version": 1, "category": "info", "learn": "policy", "policy": policy,
            }).raise_for_status()

        original = self.client.get("/api/settings/learned").json()["content"]
        apply(paste("项目组", "请确认排期"), "collect_only")
        initialize(self.path)
        for text in ["无关键词", "请确认上线", "无需请回复"]:
            receipt = paste("项目组", text)
            self.assertEqual((receipt["category"], receipt["reason"], receipt["item_id"]), ("info", "policy", None))
        other = paste("周报组", "请核对周报")
        self.assertEqual(other["category"], "action")
        apply(other, "sensitive")
        self.assertTrue(paste("第三组", "另一个话题")["sensitive"])
        self.assertTrue(paste("项目组", "改期")["sensitive"])
        state = self.client.get("/api/settings").json()
        self.assertEqual(len(state["policies"]), 2)
        self.assertEqual(self.client.get("/api/settings/learned").json()["content"], original)
        self.client.put("/api/settings", json={"version": state["version"], "policies": {}}).raise_for_status()
        self.assertEqual(paste("项目组", "请回复")["category"], "action")
        self.assertFalse(paste("周报组", "请确认")["sensitive"])
        self.assertEqual(self.model.suggest.call_count, 0)

    def test_new_sensitive_policy_protects_existing_link_and_removal_keeps_protection(self):
        source = self.send("请确认预算")
        items.reclassify(self.path, source["id"], version=1, category="action", as_task=True)
        task = message_detail(self.path, source["id"])["item"]
        trigger = self.send("请核对时间")
        self.client.post(f"/api/messages/{trigger['id']}/classify", json={
            "version": 1, "category": "wait", "learn": "policy", "policy": "sensitive",
        }).raise_for_status()
        self.assertTrue(message_detail(self.path, source["id"])["sensitive"])
        self.client.put("/api/settings", json={"version": 2, "policies": {}}).raise_for_status()
        self.assertTrue(self.client.get("/api/items/" + task["id"]).json()["sensitive"])
        self.assertEqual(self.model.suggest.call_count, 0)

    def test_initial_keywords_and_versioned_edit_survive_restart(self):
        initial = self.client.get("/api/settings")
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json(), {"version": 1, "sensitive_keywords": ["薪酬"], **self.disabled})
        updated = self.save_keywords(["预算", "员工名单"])
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json(), {"version": 2, "sensitive_keywords": ["预算", "员工名单"], **self.disabled})
        conflict = self.save_keywords(["已过期"])
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["code"], "stale_version")
        initialize(self.path)
        self.assertEqual(self.client.get("/api/settings").json(), updated.json())

    def test_missing_setting_stops_startup_with_the_key_name(self):
        self.assertEqual(self.client.get("/api/settings").status_code, 200)
        with connect(self.path) as db:
            db.execute("DELETE FROM settings WHERE key='sensitive_keywords'")
        with self.assertRaisesRegex(RuntimeError, "sensitive_keywords"):
            with panel(create_app(self.path), base_url="http://127.0.0.1:8000"):
                self.fail("必需设置缺失时仍启动了应用")
        response = self.client.get("/api/settings")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "storage_unavailable")
        self.assertTrue(response.json()["retryable"])
        self.assertEqual(self.client.post("/api/messages/manual", json={
            "submission_id": str(uuid4()), "content": "普通消息",
        }).status_code, 503)
        self.model.suggest.assert_not_called()
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_invalid_settings_are_rejected_without_changing_the_version(self):
        for value in [None, "名单", [1], ["   "], [""]]:
            with self.subTest(value=value):
                response = self.save_keywords(value)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["code"], "invalid_input")
        self.assertEqual(self.client.get("/api/settings").json(),
                         {"version": 1, "sensitive_keywords": ["薪酬"], **self.disabled})

    def test_corrupt_setting_reports_its_key_instead_of_using_a_default(self):
        for raw in ['null', '"薪酬"', '[""]', '[1]', '[']:
            with self.subTest(raw=raw):
                with connect(self.path) as db:
                    db.execute("UPDATE settings SET value_json=? WHERE key='sensitive_keywords'", (raw,))
                with self.assertRaisesRegex(RuntimeError, "sensitive_keywords"):
                    initialize(self.path)
                response = self.client.get("/api/settings")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["code"], "storage_unavailable")

    def test_changes_apply_to_new_messages_and_removal_never_unprotects(self):
        first = self.send("薪酬明细")
        self.assertTrue(first["sensitive"])
        self.assertEqual(self.save_keywords(["预算"]).status_code, 200)
        protected = self.send("预算明细")
        self.assertTrue(protected["sensitive"])
        self.model.suggest.assert_not_called()
        self.assertFalse(self.send("薪酬明细")["sensitive"])
        self.model.suggest.assert_called_once_with("薪酬明细")
        self.assertEqual(self.save_keywords([], version=2).status_code, 200)
        initialize(self.path)
        self.assertFalse(self.send("预算明细")["sensitive"])
        for original in (first, protected):
            self.assertTrue(message_detail(self.path, original["id"])["sensitive"])

    def test_replay_and_draft_use_the_current_database_keywords(self):
        submission = uuid4()
        first = submit(self.path, submission, "请确认预算")
        items.reclassify(self.path, first["id"], version=1, category="action", as_todo=True)
        todo_id = message_detail(self.path, first["id"])["item"]["id"]
        task = submit(self.path, uuid4(), "请确认清单")
        items.reclassify(self.path, task["id"], version=1, category="action", as_task=True)
        task_id = message_detail(self.path, task["id"])["item"]["id"]
        self.assertEqual(self.save_keywords(["预算"]).status_code, 200)
        replay = submit(self.path, submission, "请确认预算")
        self.assertEqual(replay["item_id"], todo_id)
        self.assertTrue(replay["sensitive"])
        review.save_artifact(self.path, task_id, 2, "回复草稿", "预算已核对")
        self.assertTrue(message_detail(self.path, task["id"])["sensitive"])
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM items WHERE sensitive=1").fetchone()[0], 2)
        other = self.path.with_name("other.db")
        initialize(other)
        self.assertFalse(submit(other, uuid4(), "请确认预算")["sensitive"])

    def test_updated_keywords_discard_a_late_model_result(self):
        def change_keywords(content):
            self.assertEqual(self.save_keywords(["预算"]).status_code, 200)
            return triage.Decision("action", "model")

        self.model.suggest.side_effect = change_keywords
        receipt = self.send("预算明细")
        self.model.suggest.assert_called_once_with("预算明细")
        self.assertTrue(receipt["sensitive"])
        self.assertIsNone(receipt["item"])
        self.assertIsNone(receipt["category"])
