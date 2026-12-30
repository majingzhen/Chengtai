from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from chengtai import learned
from chengtai.app import create_app
from chengtai.db import connect, initialize
from test_briefs import BRIEF
from test_executor import ModelCase, answer
from test_runs import prepare
from run_helpers import panel


class ReviewTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.client = self.enterContext(panel(create_app(self.path), base_url="http://127.0.0.1:8000"))
        self.item_id = str(uuid4())
        task = self.client.post("/api/items", json={"id": self.item_id, "kind": "task", "title": "核对清单"})
        self.assertEqual(task.status_code, 201)
        self.url = f"/api/items/{self.item_id}"

    def save(self, body, version=1, name="回复草稿", **extra):
        return self.client.post(self.url + "/artifacts", json={
            "version": version, "name": name, "body": body, **extra,
        })

    def test_empty_or_forged_artifacts_never_change_the_task(self):
        for response in [self.save(""), self.save("  \n "), self.save("正文", name=" "), self.save("甲\x00乙"),
                         self.save("正文", author="agent"), self.save("正文", kind="file"), self.save("正文", closed=True)]:
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["code"], "invalid_input")
        detail = self.client.get(self.url).json()
        self.assertEqual((detail["version"], detail["status"], detail["artifacts"]), (1, "pending", []))
        self.assertIsNone(detail["final"])

    def test_same_name_appends_only_changed_versions_and_preserves_text(self):
        text = "  第一版\n请核对  "
        first = self.save(text)
        self.assertEqual(first.status_code, 201)
        artifact = first.json()
        UUID(artifact["artifact_id"])
        self.assertEqual(artifact["version"], 1)
        self.assertEqual(artifact["checks"], [])
        same = self.save(text, 2)
        self.assertEqual(same.status_code, 200)
        self.assertEqual(same.json()["artifact_id"], artifact["artifact_id"])
        self.assertEqual(self.save("互不影响", 2, "核对表").json()["version"], 1)
        self.assertEqual(self.save("旧页覆盖", 2).json()["code"], "stale_version")
        self.assertEqual(self.save("第二版", 3).json()["version"], 2)
        initialize(self.path)
        item = self.client.get(self.url).json()
        self.assertEqual((item["version"], item["status"]), (4, "in_progress"))
        self.assertCountEqual([(a["name"], a["body"], a["version"]) for a in item["artifacts"]], [
            ("回复草稿", text, 1), ("核对表", "互不影响", 1), ("回复草稿", "第二版", 2),
        ])
        self.assertIsNone(item["final"])
        self.assertEqual(item["verdicts"], [])
        for row in item["artifacts"]:
            self.assertEqual((row["author"], row["kind"], row["context_version"]), ("user", "text", 0))
            self.assertIsNone(row["run_id"])
            self.assertIsNone(row["brief_version"])

    def test_rechecking_unchanged_handwriting_does_not_teach_writing_preferences(self):
        body = "您好，已核对。"
        self.save(body).raise_for_status()
        letter = self.client.post("/api/messages/manual", json={
            "submission_id": str(uuid4()), "content": "请核对改期后的清单",
        }).json()
        linked = self.client.post(self.url + "/messages", json={"message_id": letter["id"], "version": 2}).json()
        saved = self.save(body, linked["version"])
        self.assertEqual(saved.status_code, 201)
        self.assertEqual(saved.json()["version"], 2)
        item = self.client.get(self.url).json()
        self.assertEqual(item["artifacts"][-1]["context_version"], linked["context_version"])
        self.assertEqual(saved.json()["learning"], "unchanged")
        self.assertEqual(self.client.get("/api/settings/learned").json()["hypotheses"], [])

    def test_sensitive_handwritten_artifact_on_unlinked_task_stays_local(self):
        original = self.client.get("/api/settings/learned").json()["content"]
        self.assertEqual(self.save("初稿").status_code, 201)
        self.assertEqual(self.save("您好，薪酬清单。", 2).json()["learning"], "protected")
        self.assertTrue(self.client.get(self.url).json()["sensitive"])
        self.assertNotIn("核对清单", self.client.get("/api/items").text)
        self.assertEqual(self.client.get("/api/settings/learned").json()["content"], original)
        with connect(self.path) as db:
            event, = db.execute("SELECT * FROM learning_evidence")
            self.assertEqual((event["subject_kind"], event["kind"]), ("artifact", "artifact"))
            self.assertIsNone(event["pending_rules"])
            self.assertNotIn("薪酬", str(dict(event)))

    def test_sensitive_replay_discards_pending_writing_rules_before_repair(self):
        message = {"submission_id": str(uuid4()), "content": "请确认清单"}
        receipt = self.client.post("/api/messages/manual", json=message).json()
        detail_url = f"/api/messages/{receipt['id']}"
        self.client.post(detail_url + "/classify", json={"version": 1, "category": "action", "as_todo": True})
        self.url = f"/api/items/{self.client.get(detail_url).json()['item']['id']}"
        self.client.post(self.url + "/actions", json={"version": 1, "action": "promote"})
        self.assertEqual(self.save("初稿", 2).status_code, 201)
        file = learned.file_path(self.path)
        file.write_text("- 坏行", encoding="utf-8")
        self.assertEqual(self.save("您好，内容已核对。", 3).json()["learning"], "pending")
        self.assertTrue(self.client.get(detail_url).json()["learning_pending"])
        self.assertEqual(self.client.post("/api/messages/manual", json={**message, "sensitive": True}).status_code, 200)
        self.assertFalse(self.client.get(detail_url).json()["learning_pending"])
        file.write_text("# 已修复", encoding="utf-8")
        initialize(self.path)
        self.assertEqual(learned.writing_preferences(self.path), [])

    def test_manual_verdict_accepts_one_version_and_preserves_final_after_restart(self):
        for version, closed in [(1, False), (3, True)]:
            saved = self.save(f"答复 {version}", version)
            self.assertEqual(saved.status_code, 201)
            artifact_id = saved.json()["artifact_id"]
            prior = self.client.get(self.url).json()["final"]
            if version == 1:
                self.assertIsNone(prior)
            else:
                self.assertEqual(prior["body"], "答复 1")
            proposed = self.client.post("/api/operations", json={
                "kind": "verdict.decide", "target_kind": "item", "target_id": self.item_id,
                "params": {"action": "manual", "artifact_id": artifact_id, "closed": closed},
            })
            self.assertEqual(proposed.status_code, 201)
            self.assertEqual(self.client.get(self.url).json()["final"], prior)
            result = self.client.post(f"/api/operations/{proposed.json()['id']}/confirm")
            self.assertEqual(result.status_code, 200)
            initialize(self.path)
            item = self.client.get(self.url).json()
            self.assertEqual(item["final"]["id"], artifact_id)
            self.assertEqual(item["final"]["body"], f"答复 {version}")
            self.assertEqual(item["status"], "done" if closed else "in_progress")
            self.assertEqual(len(item["verdicts"]), 2 if closed else 1)
            verdict = item["verdicts"][-1]
            self.assertEqual(verdict["artifact_id"], artifact_id)
            self.assertEqual(verdict["action"], "manual")
            self.assertIsNone(verdict["run_id"])
            self.assertIs(verdict["closed"], closed)
        self.assertEqual(self.save("另写一版", 5).json()["code"], "invalid_state")

    def test_wrong_item_and_non_latest_artifact_are_rejected(self):
        first = self.save("第一版")
        self.assertEqual(first.status_code, 201)
        other = str(uuid4())
        self.client.post("/api/items", json={"id": other, "kind": "task", "title": "另一个事项"})
        self.client.post(f"/api/items/{other}/artifacts", json={"version": 1, "name": "答复", "body": "另一事项"})
        self.assertEqual(self.save("第二版", 2).status_code, 201)
        for target in [other, self.item_id]:
            response = self.client.post("/api/operations", json={
                "kind": "verdict.decide", "target_kind": "item", "target_id": target,
                "params": {"action": "manual", "artifact_id": first.json()["artifact_id"], "closed": True},
            })
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["code"], "artifact_changed")
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM operations").fetchone()[0], 0)



class DelegatedReviewTest(ModelCase):
    def setUp(self):
        super().setUp()
        self.configure(True)
        self.url = prepare(self.client)
        self.run_result = self.run_task(self.url, answer(True))

    def propose(self, **changes):
        params = {"action": "accept", "run_id": self.run_result["id"], "closed": False,
                  "artifact_id": self.run_result["artifacts"][0]["id"], "checklist": ["a"], **changes}
        return self.client.post("/api/operations", json={"target_kind": "item", "target_id": self.url.split("/")[-1],
                                                         "kind": "verdict.decide", "params": params})

    def confirm(self, **changes):
        proposed = self.propose(**changes)
        self.assertEqual(proposed.status_code, 201)
        url = "/api/operations/" + proposed.json()["id"] + "/confirm"
        reply = self.client.post(url).json()
        self.assertEqual(reply["status"], "done")
        self.assertEqual(self.client.post(url).json()["receipt"], reply["receipt"])
        return self.client.get(self.url).json()

    def test_explicit_rejection_teaches_only_after_confirmation_and_suggests_for_new_brief(self):
        reason = "上线清单类回复必须包含回滚项"
        proposal = self.propose(action="reject", reason=reason, learn="always")
        self.assertEqual(proposal.status_code, 201)
        prefs = "/api/settings/learned"
        self.assertNotIn(reason, self.client.get(prefs).json()["content"])
        self.client.post(f"/api/operations/{proposal.json()['id']}/confirm").raise_for_status()
        self.assertIn("- 委托 | 验收 | " + reason + " | 亲口", self.client.get(prefs).json()["content"])
        self.assertEqual(self.client.get(self.url).json()["acceptance_suggestions"], [reason])

    def test_once_reject_and_always_accept_edits_have_distinct_effects(self):
        reason = "缺少回滚项"
        self.confirm(action="reject", reason=reason)
        self.run_result = self.run_task(self.url, answer(True))
        self.confirm(action="accept_with_edits", body="您好，检查完毕。", learn="always")
        content = self.client.get("/api/settings/learned").json()["content"]
        self.assertNotIn(reason, content)
        self.assertIn("写作 | 称呼 | 您好 | 亲口", content)

    def test_accept_keeps_task_open_and_queue_advances(self):
        result = self.client.get("/api/review").json()
        self.assertEqual(result["total"], 1)
        card, = result["items"]
        self.assertEqual(card["brief"]["goal"], BRIEF["goal"])
        self.assertEqual(card["run"]["checks"][0]["id"], "b")
        self.assertEqual(self.propose(checklist=[]).status_code, 422)
        item = self.confirm()
        self.assertEqual(item["status"], "in_progress")
        self.assertEqual(item["final"]["body"], "清单已核对")
        self.assertEqual(item["verdicts"][0]["run_id"], self.run_result["id"])
        self.assertEqual(self.client.get("/api/review").json()["total"], 0)

    def test_reopened_task_keeps_final_and_can_run_again(self):
        item = self.confirm(closed=True)
        self.assertEqual(item["status"], "done")
        reopened = self.client.post(self.url + "/actions", json={"version": item["version"], "action": "reopen"})
        self.assertEqual(reopened.status_code, 200, reopened.text)
        item = self.client.get(self.url).json()
        self.assertEqual((item["status"], item["final"]["body"]), ("in_progress", "清单已核对"))
        self.run_result = self.run_task(self.url, answer(True))
        self.assertEqual(self.client.get(self.url).json()["status"], "review")
        self.assertEqual(self.confirm(closed=True)["status"], "done")

    def test_accept_with_edits_rechecks_criteria_hash_and_rollback(self):
        edited = "新的核对意见" * 8
        change = {"action": "accept_with_edits", "body": edited, "closed": True}
        self.assertEqual(self.propose(**change).status_code, 422)
        change["checklist"] = ["a", "b"]
        proposal = self.propose(**change).json()
        with connect(self.path) as db:
            db.execute("""CREATE TRIGGER corrupt AFTER INSERT ON verdicts
                          BEGIN UPDATE artifacts SET body='其他' WHERE id=NEW.artifact_id; END""")
        url = f"/api/operations/{proposal['id']}/confirm"
        self.assertEqual(self.client.post(url).json()["receipt"]["code"], "effect_missed")
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_evidence").fetchone()[0], 0)
            db.execute("DROP TRIGGER corrupt")
        self.assertEqual(self.client.post(url).json()["status"], "done")
        item = self.client.get(self.url).json()
        self.assertEqual((item["status"], item["final"]["body"], item["final"]["version"]), ("done", edited, 2))
        self.assertEqual([a["author"] for a in item["artifacts"]], ["agent", "user"])
        self.assertEqual(item["verdicts"][0]["action"], "accept_with_edits")
        self.assertFalse(item["verdicts"][0]["checklist"][1]["passed"])

    def test_two_concurrent_proposals_only_one_can_close_task(self):
        urls = [f"/api/operations/{self.propose(closed=True).json()['id']}/confirm" for _ in range(2)]
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(self.client.post, urls))
        self.assertCountEqual([r.status_code for r in replies], [200, 409])
        item = self.client.get(self.url).json()
        self.assertEqual(item["status"], "done")
        self.assertEqual(len(item["verdicts"]), 1)
        self.assertEqual(item["final"]["id"], self.run_result["artifacts"][0]["id"])

    def test_changed_brief_blocks_old_and_new_accept_but_allows_reject_and_retry(self):
        pending = self.propose().json()
        self.assertEqual(self.propose(action="reject", reason="  ").status_code, 422)
        self.assertEqual(self.propose(action="reject", reason="薪酬明细").json()["code"], "protected")
        self.client.put(self.url + "/brief", json={**BRIEF, "version": 4, "goal": "仔细核对"}).raise_for_status()
        self.assertIn("brief_changed", self.client.get("/api/review").json()["items"][0]["stale"])
        self.assertEqual(self.client.post(f"/api/operations/{pending['id']}/confirm").json()["code"], "brief_changed")
        self.assertEqual(self.propose().json()["code"], "brief_changed")
        manual = self.client.post(self.url + "/artifacts", json={"name": "回复", "body": "改写", "version": 5})
        self.assertEqual(manual.status_code, 409)
        self.assertEqual(manual.json()["code"], "brief_changed")
        reason = "请核对时间"
        rejected = self.confirm(action="reject", reason=reason, checklist=[])
        self.assertEqual(rejected["status"], "rejected")
        self.assertIsNone(rejected["final"])
        self.run_result = self.run_task(self.url, answer(True, "新交付物"))
        self.assertEqual(self.run_result["attempt"], 2)
        user = next(m for m in self.model.calls[-1][4]["messages"] if m["role"] == "user")
        self.assertIn(reason, user["content"])
        item = self.confirm(action="accept_with_edits", body="人工改写")
        self.assertEqual(item["status"], "in_progress")
        self.assertEqual([a["body"] for a in item["artifacts"]], ["清单已核对", "新交付物", "人工改写"])
        self.assertEqual([v["action"] for v in item["verdicts"]], ["reject", "accept_with_edits"])

    def test_timeout_and_transfer_to_manual_can_finish_without_another_model_call(self):
        self.run_task(self.url, TimeoutError())
        current = self.client.get(self.url).json()
        saved = self.client.post(self.url + "/artifacts", json={
            "name": "回复", "body": "手写定稿", "version": current["version"],
        }).json()
        self.assertTrue(saved["checks"][0]["passed"])
        proposal = self.client.post("/api/operations", json={
            "kind": "verdict.decide", "target_kind": "item", "target_id": current["id"],
            "params": {"action": "manual", "artifact_id": saved["artifact_id"], "closed": True},
        }).json()
        self.assertEqual(self.client.post(f"/api/operations/{proposal['id']}/confirm").json()["status"], "done")
        self.assertEqual(self.client.get(self.url).json()["final"]["body"], "手写定稿")
        self.assertEqual(len(self.model.calls), 2)

    def test_multiple_deliverables_check_the_right_text_and_pin_selected_version(self):
        self.url = prepare(self.client, deliverables=[*BRIEF["deliverables"], {"name": "结论", "kind": "text"}])
        self.run_result = self.run_task(self.url, answer(True, artifacts=[
            {"name": "回复", "body": "回复正文"}, {"name": "结论", "body": "结论正文"},
        ]))
        selected = self.run_result["artifacts"][1]["id"]
        item = self.confirm(artifact_id=selected, closed=True, action="accept_with_edits", body="修改后的结论")
        self.assertEqual((item["final"]["name"], item["final"]["body"]), ("结论", "修改后的结论"))
        self.assertEqual(len(item["artifacts"]), 3)

    def test_protection_after_proposal_blocks_confirmation_and_keeps_manual_path(self):
        proposal = self.propose().json()
        self.client.post(self.url + "/actions", json={"version": 4, "action": "edit", "sensitive": True}).raise_for_status()
        self.assertEqual(self.client.post(f"/api/operations/{proposal['id']}/confirm").json()["code"], "protected")
        self.assertEqual(self.client.get("/api/review").json()["total"], 0)
        self.assertEqual(self.client.get(self.url).json()["status"], "rejected")
        run_url = "/api/runs/" + self.run_result["id"]
        run = self.client.get(run_url).json()
        self.assertIsNone(run["summary"])
        self.assertEqual(run["open_questions"], [])
        self.assertEqual(self.client.get(run_url + "/events").json()["items"], [])
        detail = self.client.get(run_url + "/events/1")
        self.assertEqual(detail.status_code, 403)
        self.assertEqual(detail.json()["code"], "protected")
        self.assertEqual(self.client.post(self.url + "/artifacts", json={
            "version": 5, "name": "回复", "body": "人工接手",
        }).status_code, 201)

    def test_reject_reason_rechecked_before_enqueue_and_after_pinning(self):
        reason = "请补充联系方式"
        proposal = self.propose(action="reject", reason=reason).json()
        self.select(sensitive_keywords=["联系方式"])
        self.assertEqual(self.client.post(f"/api/operations/{proposal['id']}/confirm").json()["code"], "protected")
        self.select(sensitive_keywords=[])
        item = self.confirm(action="reject", reason=reason)
        self.select(sensitive_keywords=["联系方式"])
        response = self.client.post(self.url + "/runs", json={"version": item["version"], "brief_version": 1})
        self.assertEqual(response.json()["code"], "protected")
        self.assertEqual(len(self.model.calls), 1)
