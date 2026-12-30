from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai.app import create_app
from chengtai.db import connect, initialize
from chengtai.items import ensure_todo
from run_helpers import panel


class ItemTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.client = self.enterContext(panel(create_app(self.path), base_url="http://127.0.0.1:8000"))

    def create(self, kind="todo", **fields):
        payload = {"id": str(uuid4()), "kind": kind, "title": "核对清单", **fields}
        response = self.client.post("/api/items", json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["id"], payload["id"])
        return self.detail(payload["id"])

    def detail(self, item_id):
        response = self.client.get(f"/api/items/{item_id}")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def act(self, item, action, **fields):
        return self.client.post(f"/api/items/{item['id']}/actions", json={
            "version": item["version"], "action": action, **fields,
        })

    def paste(self, content="请确认清单", **fields):
        response = self.client.post("/api/messages/manual", json={
            "submission_id": str(uuid4()), "content": content, **fields,
        })
        self.assertEqual(response.status_code, 201)
        return response.json()

    def convert(self, message, kind="todo", version=1):
        url = f"/api/messages/{message['id']}"
        response = self.client.post(url + "/classify", json={
            "version": version, "category": "action", f"as_{kind}": True,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], message["id"])
        return self.detail(self.client.get(url).json()["item"]["id"])

    def conflict(self, response, code):
        self.assertEqual(response.status_code, 409)
        failure = response.json()
        self.assertEqual(set(failure), {"code", "message", "retryable", "fix", "detail"})
        self.assertEqual(failure["code"], code)
        self.assertFalse(failure["retryable"])
        self.assertTrue(failure["message"])
        self.assertTrue(failure["fix"]["action"])

    def test_manual_todo_and_task_have_no_message_and_survive_restart(self):
        for kind in ["todo", "task"]:
            with self.subTest(kind=kind):
                item = self.create(kind, note="原样\n保存", due_at="2026-12-19T16:00:00+08:00")
                self.assertEqual((item["kind"], item["origin"], item["status"]), (kind, "user", "pending"))
                self.assertEqual((item["context_version"], item["version"]), (0, 1))
                self.assertEqual(item["messages"], [])
                self.assertIsNone(item["source"])
                self.assertEqual(item["note"], "原样\n保存")
                self.assertEqual(item["due_at"], "2026-12-19T08:00:00+00:00")
                initialize(self.path)
                self.assertEqual(self.detail(item["id"]), item)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM item_messages").fetchone()[0], 0)

    def test_completed_todo_and_skipped_todo_enter_history(self):
        for action, expected in [("complete", "done"), ("skip", "skipped")]:
            for start in [False, True]:
                item = self.create()
                if start:
                    self.assertEqual(self.act(item, "start").status_code, 200)
                    item = self.detail(item["id"])
                    self.assertEqual(item["status"], "in_progress")
                    self.conflict(self.act(item, "start"), "invalid_state")
                self.assertEqual(self.act(item, action).status_code, 200)
                final = self.detail(item["id"])
                self.assertEqual(final["status"], expected)
                self.assertEqual(final["skip_reason"], "user" if action == "skip" else None)
                self.conflict(self.act(final, "promote"), "invalid_state")
        self.assertEqual(self.client.get("/api/items?status=history").json()["total"], 4)
        self.assertEqual(self.client.get("/api/items?status=pending").json()["total"], 0)

    def test_cancel_todo_and_task_enter_history_and_block_later_actions(self):
        for kind in ("todo", "task"):
            with self.subTest(kind=kind):
                item = self.create(kind)
                if kind == "todo":
                    self.assertEqual(self.act(item, "start").status_code, 200)
                    item = self.detail(item["id"])
                response = self.act(item, "cancel")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"id": item["id"], "version": item["version"] + 1})
                final = self.detail(item["id"])
                self.assertEqual((final["status"], final["skip_reason"]), ("cancelled", None))
                self.assertIsNone(final["waiting_who"])
                for action in ("edit", "start", "complete", "skip", "promote", "wait", "stop_waiting", "cancel"):
                    fields = {"title": "改名"} if action == "edit" else {"waiting_who": "林岚"} if action == "wait" else {}
                    result = self.act(final, action, **fields)
                    self.assertEqual(result.status_code, 409, (kind, action))
                    if result.json()["code"] != "needs_verdict":
                        self.assertEqual(result.json()["code"], "invalid_state", (kind, action))
                self.assertEqual(self.detail(item["id"]), final)
        history = self.client.get("/api/items?status=history").json()
        self.assertEqual(history["total"], 2)
        pending = self.client.get("/api/items?status=pending").json()
        self.assertEqual(pending["total"], 0)
        listed = self.client.get("/api/items?status=cancelled").json()
        self.assertEqual(listed["total"], 2)

    def test_cancel_linked_item_hides_message_from_action_filter(self):
        message = self.paste("请确认新版上线清单")
        item = self.convert(message)
        self.assertEqual(self.client.get("/api/messages?category=action").json()["total"], 1)
        self.assertEqual(self.act(item, "cancel").status_code, 200)
        row = next(row for row in self.client.get("/api/messages").json()["items"] if row["id"] == message["id"])
        self.assertEqual((row["category"], row["item_status"]), ("action", "cancelled"))
        self.assertEqual(self.client.get("/api/messages?category=action").json()["total"], 0)
        self.assertIn(message["id"], [row["id"] for row in self.client.get("/api/messages").json()["items"]])

    def test_inbox_reflects_finished_linked_item_and_excludes_it_from_action_filter(self):
        for action, expected in [("complete", "done"), ("skip", "skipped")]:
            with self.subTest(action=action):
                message = self.paste("写个元旦放假通知")
                item = self.convert(message)
                def listed(message_id):
                    return next(row for row in self.client.get("/api/messages").json()["items"] if row["id"] == message_id)
                self.assertEqual((listed(message["id"])["category"], listed(message["id"])["item_status"]), ("action", "pending"))
                self.assertEqual(self.client.get("/api/messages?category=action").json()["total"], 1)
                self.assertEqual(self.act(item, action).status_code, 200)
                self.assertEqual((listed(message["id"])["category"], listed(message["id"])["item_status"]), ("action", expected))
                self.assertEqual(self.client.get("/api/messages?category=action").json()["total"], 0)
                self.assertIn(message["id"], [row["id"] for row in self.client.get("/api/messages").json()["items"]])

    def test_retry_manual_creation_keeps_one_item_and_rejects_different_content(self):
        payload = {"id": str(uuid4()), "kind": "todo", "title": "复核清单", "note": "下午处理"}
        first = self.client.post("/api/items", json=payload)
        self.assertEqual(first.status_code, 201)
        retry = self.client.post("/api/items", json=payload)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), first.json())
        self.conflict(self.client.post("/api/items", json={**payload, "title": "新内容"}), "identity_conflict")
        self.assertEqual(self.detail(payload["id"])["title"], payload["title"])
        self.assertEqual(self.client.get("/api/items").json()["total"], 1)

    def test_task_complete_always_requires_verdict(self):
        task = self.create("task")
        self.conflict(self.act(task, "complete"), "needs_verdict")
        self.conflict(self.act(task, "skip"), "invalid_state")
        self.assertEqual(self.detail(task["id"]), task)
        self.assertEqual(self.act(task, "start").status_code, 200)
        active = self.detail(task["id"])
        self.conflict(self.act(active, "complete"), "needs_verdict")
        self.assertEqual(self.detail(task["id"]), active)

    def test_two_pages_promote_once_preserving_progress_deadline_and_source(self):
        message = self.paste(sender="林岚", chat_name="项目群")
        item = self.convert(message)
        self.assertEqual(item["source"], "manual")
        original, = item["messages"]
        self.assertEqual((original["sender"], original["chat_name"], original["content"]), ("林岚", "项目群", "请确认清单"))
        self.assertEqual(original["id"], message["id"])
        self.assertEqual(original["role"], "primary")
        self.assertEqual(self.act(item, "edit", title="新版清单", due_at="2026-12-19T16:00:00+08:00").status_code, 200)
        edited = self.detail(item["id"])
        self.assertEqual(self.act(edited, "start").status_code, 200)
        active = self.detail(item["id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.act(active, "promote"), range(2)))
        self.assertCountEqual([r.status_code for r in results], [200, 409])
        self.conflict(next(r for r in results if r.status_code == 409), "stale_version")
        task = self.detail(item["id"])
        self.assertEqual((task["kind"], task["status"], task["version"]), ("task", "in_progress", 4))
        for key in ["id", "source", "origin", "messages", "context_version", "title", "due_at"]:
            self.assertEqual(task[key], active[key])
        self.assertEqual(task["due_at"], "2026-12-19T08:00:00+00:00")
        self.assertEqual(self.client.get("/api/items").json()["total"], 1)
        self.conflict(self.act(task, "complete"), "needs_verdict")

    def test_two_pages_classify_as_task_and_retry_create_one_link(self):
        message = self.paste("清单有更新")
        url = f"/api/messages/{message['id']}/classify"
        payload = {"version": 1, "category": "action", "as_task": True}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.client.post(url, json=payload), range(2)))
        self.assertEqual([r.status_code for r in results], [200, 200])
        for version in (1, 2):
            replay = self.client.post(url, json={**payload, "version": version})
            self.assertEqual(replay.json(), {"id": message["id"], "learning": "unchanged"})
        task, = self.client.get("/api/items").json()["items"]
        self.assertEqual(task["kind"], "task")
        self.assertEqual([m["id"] for m in self.detail(task["id"])["messages"]], [message["id"]])

    def test_classification_requires_explicit_valid_conversion_flags(self):
        message = self.paste("清单有更新")
        url = f"/api/messages/{message['id']}"
        for fields in [
            {"as_task": True, "as_todo": True}, {"category": "wait", "as_todo": True},
            {"category": "info", "as_task": True}, {"as_todo": 1}, {"as_task": "true"}, {"as_todo": None},
        ]:
            with self.subTest(fields=fields):
                payload = {"version": 1, "category": "action", **fields}
                result = self.client.post(url + "/classify", json=payload)
                self.assertEqual((result.status_code, result.json()["code"]), (422, "invalid_input"))
        payload = {"version": 1, "category": "action", "as_todo": False, "as_task": False}
        self.assertEqual(self.client.post(url + "/classify", json=payload).status_code, 200)
        detail = self.client.get(url).json()
        self.assertEqual((detail["category"], detail["version"], detail["item"]), ("action", 2, None))
        self.assertEqual(self.client.get("/api/items").json()["total"], 0)
        self.assertEqual(self.convert(message, version=2)["kind"], "todo")

    def test_two_pages_convert_sensitive_message_and_keep_original_after_reclassification(self):
        content = "请确认薪酬清单\n保留第二行"
        message = self.paste(content)
        url = f"/api/messages/{message['id']}"
        payload = {"version": 1, "category": "action", "as_todo": True}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.client.post(url + "/classify", json=payload), range(2)))
        self.assertEqual([r.status_code for r in results], [200, 200])
        detail = self.client.get(url).json()
        self.assertEqual((detail["version"], detail["category"]), (2, "action"))
        todo = self.detail(detail["item"]["id"])
        self.assertEqual((todo["kind"], todo["origin"], todo["sensitive"]), ("todo", "user", True))
        original, = todo["messages"]
        self.assertEqual((original["id"], original["content"]), (message["id"], content))
        with connect(self.path) as db:
            link, = db.execute("SELECT role, linked_by FROM item_messages")
            self.assertEqual(tuple(link), ("primary", "user"))
        for change in [{"category": "action", "as_task": True}, {"category": "wait"}]:
            self.conflict(self.client.post(url + "/classify", json={"version": 1, **change}), "stale_version")
        self.assertEqual(self.client.post(url + "/classify", json={"version": 2, "category": "info"}).status_code, 200)
        self.conflict(self.client.post(url + "/classify", json=payload), "stale_version")
        self.assertEqual(self.detail(todo["id"]), todo)
        task = self.convert(message, "task", version=3)
        self.assertEqual((task["id"], task["kind"], task["sensitive"]), (todo["id"], "task", True))
        self.assertEqual(self.convert(message, version=4), task)
        self.assertEqual(self.client.get("/api/items").json()["total"], 1)

    def test_explicit_conversion_restores_legacy_reclassified_todo_only(self):
        for user_skip in (False, True):
            content = f"请确认清单 {user_skip}"
            message = self.paste(content)
            with connect(self.path) as db:
                item_id = ensure_todo(db, message["id"], content, False)
            if user_skip:
                self.assertEqual(self.act(self.detail(item_id), "skip").status_code, 200)
            url = f"/api/messages/{message['id']}/classify"
            payload = {"version": 1, "category": "info", "confirm_skip": True}
            self.assertEqual(self.client.post(url, json=payload).status_code, 200)
            restored = self.convert(message, version=2)
            self.assertEqual(restored["id"], item_id)
            self.assertEqual(restored["status"], "skipped" if user_skip else "pending")
            self.assertEqual(restored["skip_reason"], "user" if user_skip else None)

    def test_only_skips_caused_by_reclassification_are_restored(self):
        for action, expected in [(None, "pending"), ("skip", "skipped"), ("edit", "pending"), ("start", "in_progress")]:
            with self.subTest(action=action):
                content = f"请确认清单 {action}"
                message = self.paste(content)
                with connect(self.path) as db:
                    item_id = ensure_todo(db, message["id"], content, False)
                item = self.detail(item_id)
                url = f"/api/messages/{message['id']}/classify"
                change = {"category": "info", "version": 1}
                if action is None:
                    self.conflict(self.client.post(url, json=change), "confirm_skip")
                    change["confirm_skip"] = True
                else:
                    fields = {"note": "已看过"} if action == "edit" else {}
                    self.assertEqual(self.act(item, action, **fields).status_code, 200)
                self.assertEqual(self.client.post(url, json=change).status_code, 200)
                after = self.detail(item["id"])
                if action is None:
                    self.assertEqual((after["status"], after["skip_reason"]), ("skipped", "reclassified"))
                else:
                    self.assertEqual(after["status"], expected)
                self.assertEqual(self.client.post(url, json={"category": "action", "version": 2}).status_code, 200)
                restored = self.detail(item["id"])
                self.assertEqual(restored["status"], expected)
                self.assertEqual(restored["skip_reason"], "user" if action == "skip" else None)
        self.assertEqual(self.client.get("/api/items").json()["total"], 4)

    def test_sensitivity_propagates_to_original_and_masks_both_lists(self):
        message = self.paste(sender="林岚", chat_name="项目群")
        item = self.convert(message)
        self.assertEqual(self.act(item, "edit", note="薪酬调整").status_code, 200)
        protected = self.detail(item["id"])
        self.assertTrue(protected["sensitive"])
        self.assertEqual(protected["context_version"], item["context_version"])
        self.assertEqual(protected["version"], 2)
        self.assertEqual(self.act(protected, "edit", note="已看过", sensitive=False).status_code, 200)
        self.assertTrue(self.detail(item["id"])["sensitive"])
        detail = self.client.get(f"/api/messages/{message['id']}").json()
        self.assertTrue(detail["sensitive"])
        self.assertEqual((detail["sender"], detail["chat_name"]), ("林岚", "项目群"))
        self.assertTrue(self.create(title="薪酬复核")["sensitive"])
        self.assertTrue(self.create(sensitive=True)["sensitive"])
        for url in ["/api/messages", "/api/items"]:
            result = self.client.get(url)
            for secret in ["薪酬", "清单", "林岚", "项目群", "已看过"]:
                self.assertNotIn(secret, result.text)
            self.assertIn("涉密内容", result.text)

    def test_replayed_manual_submission_keeps_metadata_and_unique_item(self):
        data = {"submission_id": str(uuid4()), "content": "请核对人数", "sender": "林岚", "chat_name": "项目群"}
        with ThreadPoolExecutor(max_workers=10) as pool:
            responses = list(pool.map(lambda _: self.client.post("/api/messages/manual", json=data), range(10)))
        self.assertCountEqual([r.status_code for r in responses], [201] + [200] * 9)
        self.assertEqual({r.json()["item_id"] for r in responses}, {None})
        self.assertEqual(self.client.get("/api/items").json()["total"], 0)
        item = self.convert(responses[0].json())
        initialize(self.path)
        replay = self.client.post("/api/messages/manual", json={**data, "sender": "其他人"})
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()["item_id"], item["id"])
        self.assertEqual(self.client.get("/api/items").json()["total"], 1)
        listing, = self.client.get("/api/messages").json()["items"]
        self.assertEqual((listing["sender"], listing["chat_name"]), ("林岚", "项目群"))
        self.assertEqual(listing["msg_time"], listing["received_at"])
        self.assertEqual(self.paste("请核对人数")["replayed"], False)
        self.assertEqual(self.client.get("/api/items").json()["total"], 1)

    def test_edit_conflict_invalid_input_and_missing_item(self):
        item = self.create(due_at="2026-12-19T10:00:00Z", note="待确认")
        for edit in [{"title": "  "}, {"due_at": "明天"}, {"due_at": "2026-12-19T08:00"}, {"sensitive": None}, {}]:
            self.assertEqual(self.act(item, "edit", **edit).status_code, 422)
        self.assertEqual(self.act(item, "start", title="改写").status_code, 422)
        self.assertEqual(self.act(item, "edit", due_at=None).status_code, 200)
        self.conflict(self.act(item, "edit", note="旧页覆盖"), "stale_version")
        current = self.detail(item["id"])
        self.assertEqual((current["note"], current["due_at"]), ("待确认", None))
        self.assertEqual(self.act({"id": str(uuid4()), "version": 1}, "start").status_code, 404)
        self.assertEqual(self.client.get(f"/api/items/{uuid4()}").status_code, 404)
        for field in [{"title": ""}, {"kind": "other"}, {"id": "bad"}, {"sensitive": "true"}]:
            payload = {"id": str(uuid4()), "kind": "todo", "title": "核对", **field}
            self.assertEqual(self.client.post("/api/items", json=payload).status_code, 422)

    def test_waiting_filter_and_visible_contact_are_scoped_to_kind(self):
        todo = self.create()
        private = self.create(sensitive=True)
        task = self.create("task")
        self.create()
        with connect(self.path) as db:
            db.executemany(
                "UPDATE items SET waiting_who=?, waiting_since=updated_at WHERE id=?",
                [("林岚", todo["id"]), ("保密联系人", private["id"]), ("李明", task["id"])],
            )
        page = self.client.get("/api/items?kind=todo&waiting=true").json()
        self.assertEqual(page["total"], 2)
        contacts = {row["id"]: row["waiting_who"] for row in page["items"]}
        self.assertEqual(contacts, {todo["id"]: "林岚", private["id"]: None})
        self.assertNotIn("保密联系人", str(page))
        tasks = self.client.get("/api/items?kind=task&waiting=true").json()
        self.assertEqual(tasks["total"], 1)
        self.assertEqual(tasks["items"][0]["waiting_who"], "李明")

    def test_list_filters_and_cursor_handle_equal_timestamps(self):
        ids = [self.create("task")["id"] for _ in range(3)]
        self.create()
        with connect(self.path) as db:
            db.execute("UPDATE items SET created_at='2026-12-18T00:00:00+00:00'")
        params = {"status": "pending", "kind": "task", "limit": 2}
        first = self.client.get("/api/items", params=params).json()
        self.assertEqual(first["total"], 3)
        second = self.client.get("/api/items", params={**params, "cursor": first["next_cursor"]}).json()
        self.assertIsNone(second["next_cursor"])
        self.assertEqual([row["id"] for row in first["items"] + second["items"]], sorted(ids, reverse=True))
        for invalid in ["status=other", "kind=bad", "limit=101", "cursor=bad"]:
            self.assertEqual(self.client.get(f"/api/items?{invalid}").status_code, 422)

    def test_priority_defaults_edit_and_replay(self):
        default = self.create()
        self.assertEqual(default["priority"], "medium")
        high = self.create(priority="high", title="紧急事项")
        self.assertEqual(high["priority"], "high")
        payload = {"id": str(uuid4()), "kind": "todo", "title": "重放", "priority": "low"}
        first = self.client.post("/api/items", json=payload)
        self.assertEqual((first.status_code, first.json()["version"]), (201, 1))
        self.assertEqual(self.client.post("/api/items", json=payload).status_code, 200)
        self.conflict(self.client.post("/api/items", json={**payload, "priority": "high"}), "identity_conflict")
        self.assertEqual(self.client.post("/api/items", json={"id": str(uuid4()), "kind": "todo",
                                                              "title": "坏优先级", "priority": "urgent"}).status_code, 422)
        changed = self.act(high, "edit", priority="low")
        self.assertEqual(changed.status_code, 200)
        edited = self.detail(high["id"])
        self.assertEqual((edited["priority"], edited["version"]), ("low", 2))
        self.assertEqual(self.act(edited, "edit", priority=None).status_code, 422)
        self.assertEqual(self.act(edited, "complete", priority="high").status_code, 422)
        self.assertEqual(self.detail(high["id"])["priority"], "low")
        self.assertEqual(edited["created_at"], high["created_at"])
        self.assertGreaterEqual(edited["updated_at"], edited["created_at"])

    def test_list_priority_due_filter_sort_and_cursor(self):
        local = datetime.now().astimezone()
        yesterday = (local - timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        today_end = local.replace(hour=23, minute=59, second=0, microsecond=0)
        if today_end <= local:
            today_end = local + timedelta(minutes=1)
        in_week = local + timedelta(days=3)
        far = local + timedelta(days=20)
        overdue = self.create(title="已逾期", priority="high", due_at=yesterday.isoformat())
        today = self.create(title="今天到期", priority="low", due_at=today_end.isoformat())
        week = self.create(title="本周到期", priority="high", due_at=in_week.isoformat())
        far_item = self.create(title="远期", priority="medium", due_at=far.isoformat())
        no_due = self.create(title="无截止", priority="medium")
        listed = self.client.get("/api/items", params={"kind": "todo"}).json()
        self.assertEqual(listed["total"], 5)
        row = next(item for item in listed["items"] if item["id"] == today["id"])
        self.assertEqual((row["priority"], row["due_at"]), ("low", today["due_at"]))
        self.assertIn("created_at", row)
        self.assertIn("updated_at", row)

        def ids(**params):
            page = self.client.get("/api/items", params={"kind": "todo", **params}).json()
            return [item["id"] for item in page["items"]]

        self.assertEqual(ids(priority="high"), [week["id"], overdue["id"]])
        self.assertEqual(ids(due="overdue"), [overdue["id"]])
        self.assertEqual(ids(due="today"), [today["id"]])
        self.assertEqual(set(ids(due="week")), {today["id"], week["id"]})
        self.assertEqual(set(ids(due="week", priority="high")), {week["id"]})
        self.assertEqual(ids(due="none"), [no_due["id"]])
        self.assertEqual(ids(sort="due"), [overdue["id"], today["id"], week["id"], far_item["id"], no_due["id"]])
        priority_order = [next(i for i in listed["items"] if i["id"] == item_id)["priority"]
                          for item_id in ids(sort="priority")]
        self.assertEqual(priority_order, ["high", "high", "medium", "medium", "low"])

        for sort, expected in [
            ("due", [overdue["id"], today["id"], week["id"], far_item["id"], no_due["id"]]),
            ("priority", None),
            ("created", None),
            ("updated", None),
        ]:
            seen = []
            cursor = None
            while True:
                params = {"kind": "todo", "sort": sort, "limit": 2}
                if cursor:
                    params["cursor"] = cursor
                page = self.client.get("/api/items", params=params).json()
                seen.extend(item["id"] for item in page["items"])
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            self.assertEqual(set(seen), set(expected) if expected else {
                overdue["id"], today["id"], week["id"], far_item["id"], no_due["id"]})
            self.assertEqual(len(seen), 5)

        edited = self.act(listed["items"][-1], "edit", priority="high").json()
        self.assertEqual(ids(sort="updated")[0], listed["items"][-1]["id"])
        for query in ["priority=urgent", "due=bad", "sort=bad", "sort=due&cursor=bad", "priority=high&cursor=bad"]:
            self.assertEqual(self.client.get(f"/api/items?{query}").status_code, 422)
