from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai import items, learned, review
from chengtai.app import create_app
from chengtai.db import connect, initialize
from chengtai.inbox import Incoming, ingest
from chengtai.plugins.manual import submit
from chengtai.queries import message_detail
from run_helpers import panel


class LearnedTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "chengtai.db"
        self.client = self.enterContext(panel(create_app(self.path), base_url="http://127.0.0.1:8000"))
        self.url = "/api/settings/learned"
        self.file = Path(folder) / "LEARNED.md"

    def preferences(self):
        result = self.client.get(self.url)
        self.assertEqual(result.status_code, 200)
        return result.json()

    def change(self, message, category, version=1, **options):
        return self.client.post(f"/api/messages/{message['id']}/classify", json={
            "category": category, "version": version, **options,
        })

    def test_legacy_four_field_rules_keep_source_exact_and_keyword_behavior(self):
        content = ("# 我的偏好\n- 分诊 | manual | 周报 | 仅供参考\n"
                   f"- 同文 | manual | {learned.fingerprint('请确认周报')} | 可等待\n"
                   "- 写作 | 称呼 | 您好\n")
        self.file.write_text(content, encoding="utf8")
        for text, category, reason in [("本周周报", "info", "learned"), (" 请确认周报 ", "wait", "learned_exact"),
                                       ("请确认本月周报", "info", "learned"), ("无需请确认周报", None, "conflict")]:
            result = submit(self.path, uuid4(), text)
            self.assertEqual((result["category"], result["reason"]), (category, reason))
        other = ingest(self.path, Incoming("feishu", "a", "b", "1", "周报"))
        self.assertIsNone(other["category"])
        self.assertEqual(self.preferences()["content"], content)
        self.assertEqual(self.preferences()["count"], 3)

    def report(self, chat="team"):
        return ingest(self.path, Incoming("feishu", "work", chat, str(uuid4()), "请确认项目周报"))

    def correct_report(self, category="info"):
        message = self.report()
        self.change(message, category, term="项目周报").raise_for_status()
        return message

    def test_curve_scope_against_and_no_counts_in_file(self):
        for count in (1, 2):
            self.correct_report()
            next_one = self.report()
            self.assertEqual((next_one["category"], next_one["reason"]), ("action", "keyword"))
            self.assertIn("无需处理", message_detail(self.path, next_one["id"])["hint"])
            state = self.preferences()
            self.assertEqual(state["hypotheses"][0]["count"], count)
            self.assertNotIn("项目周报", self.file.read_text(encoding="utf8"))
        self.correct_report()
        active = self.report()
        self.assertEqual((active["category"], active["reason"]), ("info", "learned"))
        self.assertEqual(message_detail(self.path, active["id"])["builtin_term"], "请确认")
        self.assertEqual(self.report("other")["category"], "action")
        self.assertEqual(self.preferences()["hypotheses"], [])
        self.assertEqual(self.file.read_text(encoding="utf8").strip().splitlines()[-1],
                         "- 分诊 | feishu/work/team | 项目周报 | 无需处理 | 印证")
        self.correct_report("wait")
        self.assertEqual(self.report()["category"], "action")
        self.assertEqual(self.preferences()["hypotheses"][0]["count"], 2)
        self.assertNotIn("项目周报", self.file.read_text(encoding="utf8"))
        self.correct_report("wait")
        self.correct_report("wait")
        self.assertFalse(self.preferences()["hypotheses"])
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM learning_evidence WHERE direction='against'").fetchone()[0], 3)

    def test_failed_inferred_publication_is_retried_after_ingest_and_restart(self):
        self.correct_report()
        self.correct_report()
        third = self.report()
        with patch("chengtai.learned.os.replace", side_effect=OSError):
            result = self.change(third, "info", term="项目周报")
            self.assertEqual(result.json()["learning"], "pending")
            self.assertEqual(self.report()["category"], "action")
        initialize(self.path)
        self.assertEqual(self.report()["category"], "info")
        self.assertIn("印证", self.file.read_text(encoding="utf8"))

    def test_external_deletion_retires_evidence_and_requires_three_new_subjects(self):
        for _ in range(3):
            self.correct_report()
        self.assertIn("印证", self.file.read_text(encoding="utf8"))
        self.file.write_text("# 保留我的注释\n", encoding="utf8")
        initialize(self.path)
        self.assertEqual(self.report()["category"], "action")
        self.assertFalse(self.preferences()["hypotheses"])
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT SUM(retired) FROM learning_evidence").fetchone()[0], 3)
        self.correct_report()
        self.correct_report()
        self.assertEqual(self.report()["category"], "action")
        self.correct_report()
        self.assertEqual(self.report()["category"], "info")
        self.assertIn("保留我的注释", self.preferences()["content"])
        self.client.put(self.url, json={"revision": self.preferences()["revision"], "content": ""}).raise_for_status()
        self.assertEqual(self.report()["category"], "action")

    def test_repeated_subject_and_explicit_rule_priority(self):
        first = self.correct_report()
        for version, category in enumerate(["wait", "info", "wait", "info"], 2):
            self.change(first, category, version, term="项目周报").raise_for_status()
        self.assertEqual(self.preferences()["hypotheses"][0]["count"], 1)
        self.change(self.report(), "wait", term="项目周报", learn="always").raise_for_status()
        for _ in range(4):
            self.correct_report()
        self.assertEqual(self.report()["category"], "wait")
        self.assertIn("可等待 | 亲口", self.preferences()["content"])
        self.assertFalse(self.preferences()["hypotheses"])

    def test_exact_hypothesis_manual_chats_and_explicit_confirmation(self):
        def letter(chat):
            return submit(self.path, uuid4(), "例会提醒", chat_name=chat)
        self.assertEqual(self.change(letter("项目组"), "info", learn="always").status_code, 422)
        for _ in range(3):
            self.change(letter("项目组"), "wait").raise_for_status()
        self.assertEqual(letter("项目组")["reason"], "learned_exact")
        self.assertIsNone(letter("另一个组")["category"])
        self.assertNotIn("例会提醒", self.preferences()["content"])

    def test_writing_is_inferred_per_dimension_across_distinct_items(self):
        for i in range(3):
            item_id = str(uuid4())
            items.create(self.path, item_id, kind="task", title="写回复", note=None, due_at=None, sensitive=False)
            for version, body in enumerate(["第一版", "您好，第二版。", "您好，第三版。"], 1):
                review.save_artifact(self.path, item_id, version, "回复", body)
            if i < 2:
                self.assertNotIn("写作 |", self.preferences()["content"])
        self.assertIn("- 写作 | 称呼 | 您好 | 印证", self.preferences()["content"])

    def test_promote_and_discard_hypotheses_with_revision(self):
        self.correct_report()
        state = self.preferences()
        url = self.url + "/hypotheses"
        choice = {"key": state["hypotheses"][0]["key"], "revision": state["revision"], "action": "discard"}
        self.assertEqual(self.client.post(url, json={**choice, "revision": "stale"}).status_code, 409)
        self.client.post(url, json=choice).raise_for_status()
        self.assertFalse(self.preferences()["hypotheses"])
        self.assertEqual(self.report()["category"], "action")
        self.correct_report()
        choice.update(action="promote", key=self.preferences()["hypotheses"][0]["key"])
        self.client.post(url, json=choice).raise_for_status()
        self.assertIn("无需处理 | 亲口", self.preferences()["content"])
        self.assertFalse(self.preferences()["hypotheses"])
        self.assertEqual(self.report()["category"], "info")

    def test_skip_learns_from_original_or_only_records_metadata_for_manual_todo(self):
        first = self.report()
        self.change(first, "action", as_todo=True).raise_for_status()
        todo = message_detail(self.path, first["id"])["item"]
        self.client.post(f"/api/items/{todo['id']}/actions", json={
            "version": todo["version"], "action": "skip", "learn": "always", "term": "周报", "scope": "source",
        }).raise_for_status()
        self.assertEqual(self.report("elsewhere")["category"], "info")
        other = str(uuid4())
        items.create(self.path, other, kind="todo", title="只在本机", note=None, due_at=None, sensitive=False)
        items.act(self.path, other, action="skip", version=1)
        self.assertEqual(self.preferences()["corrections"]["skip"], 2)
        self.assertNotIn("只在本机", self.preferences()["content"])

    def test_correction_precedes_rules_and_model_until_deleted(self):
        key = uuid4()
        first = submit(self.path, key, "请确认项目周报")
        with connect(self.path) as db:
            legacy_id = items.ensure_todo(db, first["id"], "请确认项目周报", False)
        self.assertEqual(self.change(first, "info", term="项目周报").json()["code"], "confirm_skip")
        self.assertEqual(self.preferences()["corrections"], {})
        self.assertEqual(self.change(first, "info", term="项目周报", confirm_skip=True, learn="always").status_code, 200)
        self.assertEqual(message_detail(self.path, first["id"])["item"]["status"], "skipped")
        initialize(self.path)
        self.assertEqual(submit(self.path, key, "请确认项目周报")["reason"], "manual")
        model = Mock()
        for text in ["周五项目周报", "请确认项目周报，周五"]:
            receipt = submit(self.path, uuid4(), text, model=model)
            self.assertEqual((receipt["category"], receipt["reason"]), ("info", "learned"))
            self.assertIsNone(receipt["item_id"])
        model.suggest.assert_not_called()
        other = ingest(self.path, Incoming("other", "local", "paste", "1", "项目周报"))
        self.assertIsNone(other["category"])
        self.assertEqual(self.change(first, "action", version=2, term="项目周报", learn="always").status_code, 200)
        detail = message_detail(self.path, first["id"])
        self.assertEqual(detail["item"]["id"], legacy_id)
        self.assertEqual(detail["item"]["status"], "pending")
        state = self.preferences()
        self.assertEqual(state["count"], 1)
        self.assertEqual(state["corrections"], {"triage": 1})
        response = self.client.put(self.url, json={"revision": state["revision"], "content": "# 我的偏好\n"})
        self.assertEqual(response.status_code, 200)
        initialize(self.path)
        self.assertIsNone(submit(self.path, uuid4(), "项目周报")["category"])

    def test_exact_match_and_conflict(self):
        first = submit(self.path, uuid4(), "昨晚会议")
        self.assertEqual(self.change(first, "wait", learn="always", confirm_exact=True).status_code, 200)
        self.assertNotIn("昨晚会议", self.preferences()["content"])
        self.assertEqual(submit(self.path, uuid4(), " 昨晚会议 ")["reason"], "learned_exact")
        self.assertIsNone(submit(self.path, uuid4(), "昨晚会议纪要")["category"])
        self.file.write_text("- 分诊 | manual | 会议 | 可等待\n- 分诊 | manual | 纪要 | 仅供参考", encoding="utf8")
        self.assertEqual(submit(self.path, uuid4(), "会议纪要")["reason"], "preference_conflict")
        self.assertEqual(submit(self.path, uuid4(), "不用处理，请确认会议")["reason"], "conflict")

    def test_task_and_saved_edits_produce_separate_preferences(self):
        message = submit(self.path, uuid4(), "请确认项目周报")
        self.assertEqual(self.change(message, "action", as_task=True).status_code, 200)
        task = message_detail(self.path, message["id"])["item"]
        artifact_url = f"/api/items/{task['id']}/artifacts"
        def save(text, version):
            return self.client.post(artifact_url, json={"version": version, "name": "回复草稿", "body": text, "learn": "always"})
        self.assertEqual(save("第一版", task["version"]).json()["version"], 1)
        self.assertEqual(self.preferences()["corrections"], {})
        edit = "您好，\n内部排期周四前给您。"
        self.assertEqual(save(edit, task["version"] + 1).json()["learning"], "saved")
        self.assertEqual(save("重复编辑", task["version"] + 1).status_code, 409)
        self.assertEqual(save(edit, task["version"] + 2).json()["version"], 2)
        self.assertEqual(save("  ", task["version"] + 2).status_code, 422)
        self.assertEqual(self.change(message, "wait", version=4, term="项目周报", learn="always").status_code, 200)
        state = self.preferences()
        self.assertEqual(state["corrections"], {"draft": 1, "task": 1})
        self.assertIn("- 写作 | 称呼 | 您好", state["content"])
        self.assertNotIn("内部排期", state["content"])
        self.assertNotIn("第一版", state["content"])
        current = message_detail(self.path, message["id"])
        self.assertEqual(current["item"]["body"], edit)
        self.assertEqual(current["item"]["status"], "in_progress")
        self.assertIn("分段", current["writing_preferences"])
        self.assertEqual(submit(self.path, uuid4(), "请确认项目周报")["category"], "wait")

    def test_sensitive_events_are_counted_without_rule_export(self):
        message = submit(self.path, uuid4(), "薪酬项目周报")
        before = self.preferences()["content"]
        self.assertEqual(self.change(message, "action", as_task=True).status_code, 200)
        self.assertEqual(self.change(message, "info", version=2, term="薪酬").json()["learning"], "protected")
        self.assertEqual(self.preferences()["content"], before)
        self.assertEqual(self.preferences()["corrections"], {"triage": 1, "task": 1})
        self.assertIsNone(submit(self.path, uuid4(), "薪酬项目周报")["category"])

    def test_protected_classification_only_counts_even_with_requested_policy(self):
        message = submit(self.path, uuid4(), "请确认项目周报", sensitive=True, chat_name="内部会话")
        self.change(message, "wait", learn="policy", policy="collect_only").raise_for_status()
        self.assertEqual(self.client.get("/api/settings").json()["policies"], {})
        state = self.preferences()
        self.assertEqual(state["corrections"], {"triage": 1})
        self.assertFalse(state["hypotheses"])
        self.assertNotIn("内部会话", state["content"])

    def test_changed_greeting_then_protected_draft(self):
        message = submit(self.path, uuid4(), "请核对发票清单")
        self.change(message, "action", as_task=True)
        item_id = message_detail(self.path, message["id"])["item"]["id"]
        review.save_artifact(self.path, item_id, 2, "回复草稿", "您好，初稿")
        review.save_artifact(self.path, item_id, 3, "回复草稿", "周四回复。", learn="always")
        state = self.preferences()
        self.assertIn("省略称呼", state["writing_preferences"])
        result = review.save_artifact(self.path, item_id, 4, "回复草稿", "您好，薪酬明细周四回复！")
        self.assertEqual(result["learning"], "protected")
        self.assertEqual(self.preferences()["content"], state["content"])
        detail = message_detail(self.path, message["id"])
        self.assertTrue(detail["sensitive"])
        self.assertEqual(detail["writing_preferences"], [])
        self.assertEqual(self.client.get("/api/messages").json()["items"][0]["summary"], "涉密内容")

    def test_oversize_broken_file_and_custom_db_isolation(self):
        other = self.path.with_name("demo.db")
        initialize(other)
        self.file.write_bytes(b"\xff")
        self.assertEqual(self.client.get(self.url).status_code, 503)
        first = submit(self.path, uuid4(), "项目例会")
        self.assertEqual(self.change(first, "action", term="例会", learn="always").json()["learning"], "pending")
        self.file.write_bytes(b"#" * (learned.MAX_BYTES + 1))
        self.assertEqual(self.client.get(self.url).status_code, 503)
        self.file.write_text("# 已修复", encoding="utf8")
        initialize(self.path)
        learned_action = submit(self.path, uuid4(), "周四例会")
        self.assertEqual(learned_action["category"], "action")
        self.assertIsNone(learned_action["item_id"])
        self.assertIsNone(submit(other, uuid4(), "周四例会")["category"])
        self.assertEqual(self.preferences()["pending"], 0)

    def test_concurrent_file_change_and_bad_term_do_not_overwrite_edits(self):
        original = self.preferences()
        with patch("chengtai.learned._read", side_effect=[original["content"], "# 编辑器已更新"]):
            result = self.client.put(self.url, json={"revision": original["revision"], "content": "# 网页编辑"})
        self.assertEqual(result.status_code, 409)
        first = submit(self.path, uuid4(), "项目例会")
        self.assertEqual(self.change(first, "action", term="无关词").status_code, 422)
        self.assertIsNone(message_detail(self.path, first["id"])["item"])
        self.assertEqual(self.preferences()["corrections"], {})

    def test_io_failure_is_retried_and_repair_preserves_manual_comments(self):
        first = submit(self.path, uuid4(), "近期进度")
        with patch("chengtai.learned.os.replace", side_effect=OSError):
            self.assertEqual(self.change(first, "wait", term="进度", learn="always").json()["learning"], "pending")
        self.file.write_text("# 我的偏好\n- 坏行", encoding="utf8")
        state = self.preferences()
        self.assertEqual((state["invalid_line"], state["pending"]), (2, 1))
        self.assertIsNone(submit(self.path, uuid4(), "下周进度")["category"])
        response = self.client.put(self.url, json={"revision": state["revision"], "content": "# 我的偏好\n> 备注"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("> 备注", response.json()["content"])
        self.assertEqual(submit(self.path, uuid4(), "下周进度")["category"], "wait")
        self.assertEqual(self.preferences()["corrections"], {"triage": 1})

    def test_editor_validation_and_stale_write(self):
        revision = self.preferences()["revision"]
        for invalid in ["- 分诊 | manual |  | 可等待", "- 分诊 | manual | 会议 | 自动批准",
                        "- 写作 | 称呼 | 你好\n- 写作 | 称呼 | 您好", "正文\n- 未知"]:
            result = self.client.put(self.url, json={"revision": revision, "content": invalid})
            self.assertEqual(result.status_code, 422)
            self.assertIn("detail", result.json())
            self.assertGreaterEqual(result.json()["detail"]["line"], 1)
        self.assertEqual(self.preferences()["revision"], revision)
        content = "- 分诊 | manual | 会议 | 需要处理\n"
        self.file.write_text(content, encoding="utf8")
        result = self.client.put(self.url, json={"revision": revision, "content": ""})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.preferences()["content"], content)
        self.assertEqual(self.client.put(self.url, content="text").status_code, 422)
        result = self.client.get(self.url, headers={"Origin": "https://example.com"})
        self.assertEqual((result.status_code, result.json()["code"]), (401, "bad_token"))

    def test_racing_corrections_are_deduplicated(self):
        first = submit(self.path, uuid4(), "下周进度")
        def correct(_):
            try:
                return items.reclassify(self.path, first["id"], version=1, category="action", term="进度", learn="always")
            except items.ChangeConflict:
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(correct, range(6)))
        self.assertEqual(sum(result is not None for result in results), 1)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)
        self.assertEqual(self.preferences()["corrections"], {"triage": 1})
        self.assertEqual(len(learned.parse(self.preferences()["content"])), 1)
