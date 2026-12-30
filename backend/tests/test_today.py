from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from chengtai import runs
from chengtai.app import create_app
from chengtai.db import connect
from run_helpers import panel


class TodayCase(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(panel(self.app, base_url="http://127.0.0.1:8000"))

    def manual(self, content, **fields):
        response = self.client.post("/api/messages/manual", json={
            "submission_id": str(uuid4()), "content": content, **fields,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def create_item(self, kind="todo", **fields):
        payload = {"id": str(uuid4()), "kind": kind, "title": "核对清单", **fields}
        response = self.client.post("/api/items", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        return payload["id"]

    def item(self, item_id):
        response = self.client.get(f"/api/items/{item_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def act(self, item_id, action, **fields):
        response = self.client.post(f"/api/items/{item_id}/actions", json={
            "version": self.item(item_id)["version"], "action": action, **fields,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def convert(self, receipt, kind="todo"):
        detail = self.client.get(f"/api/messages/{receipt['id']}").json()
        response = self.client.post(f"/api/messages/{receipt['id']}/classify", json={
            "version": detail["version"], "category": "action", f"as_{kind}": True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return self.client.get(f"/api/messages/{receipt['id']}").json()["item"]["id"]

    def link(self, item_id, message_id):
        response = self.client.post(f"/api/items/{item_id}/messages", json={
            "version": self.item(item_id)["version"], "message_id": message_id,
        })
        self.assertEqual(response.status_code, 200, response.text)

    def add_run(self, item_id, state, *, context_version=1, brief_version=1, artifact_version=None):
        now = datetime.now(timezone.utc).isoformat()
        run_id = str(uuid4())
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO briefs (item_id, version, goal, inputs, deliverables, acceptance,
                                              constraints, permissions, created_at)
                          VALUES (?, ?, '核对', '[]', '[]', '[]', '{}', '["model"]', ?)""",
                       (item_id, brief_version, now))
            db.execute("""INSERT INTO runs (id, purpose, item_id, brief_version, attempt, state, context_version,
                                           budget, usage, created_at, started_at, finished_at)
                          VALUES (?, 'delegate', ?, ?, 1, ?, ?, '{}', '{}', ?, ?, ?)""",
                       (run_id, item_id, brief_version, state, context_version, now, now,
                        now if state in ("succeeded", "failed", "cancelled", "interrupted") else None))
            if artifact_version is not None:
                db.execute("""INSERT INTO artifacts (id, item_id, run_id, author, kind, name, version, body, path,
                                                     sha256, brief_version, context_version, created_at)
                              VALUES (?, ?, ?, 'agent', 'text', '回复草稿', ?, '定稿', NULL, 'sha', ?, ?, ?)""",
                           (str(uuid4()), item_id, run_id, artifact_version, brief_version, context_version, now))
        return run_id

    def review_item(self, title="确认新版上线清单", *, artifact_version=2, stale_context=False):
        item_id = self.create_item("task", title=title)
        context_version = 2 if stale_context else 1
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE items SET status='review', context_version=? WHERE id=?", (context_version, item_id))
        self.add_run(item_id, "succeeded", context_version=1, artifact_version=artifact_version)
        return item_id

    def checkpoint_item(self, title="整理评审会结论", questions=("Agent 想知道回滚负责人",)):
        item_id = self.create_item("task", title=title)
        self.act(item_id, "start")
        run_id = self.add_run(item_id, "running")
        seq = runs.set_waiting(self.path, run_id, list(questions), {"note": "等待回答"})
        self.assertIsNotNone(seq)
        return item_id, run_id

    def woken_item(self, title="等林岚回复排期"):
        receipt = self.manual("请核对排期", sender="我", chat_name="项目群")
        item_id = self.convert(receipt)
        self.act(item_id, "edit", title=title)
        self.act(item_id, "wait", waiting_who="林岚", waiting_what="排期")
        reply = self.manual("排期改到周一", sender="林岚", chat_name="项目群")
        self.link(item_id, reply["id"])
        self.assertEqual(self.item(item_id)["woke_message_id"], reply["id"])
        return item_id, reply["id"]

    def today(self, **params):
        response = self.client.get("/api/today", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def search(self, query, **extra):
        return self.client.post("/api/search", json={"query": query, **extra})

    def notifications(self):
        response = self.client.get("/api/notifications")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["items"]

    def test_notifications_identify_each_delivery_and_checkpoint_without_content(self):
        self.assertEqual(self.notifications(), [])
        task, run = self.checkpoint_item(questions=("交付物发送给谁？",))
        first, = self.notifications()
        self.assertEqual(first, {"id": f"{run}:1", "kind": "checkpoint", "item_id": task, "sensitive": False})
        self.assertEqual(self.notifications(), [first])
        with connect(self.path) as db:
            db.execute("UPDATE runs SET state='running' WHERE id=?", (run,))
        self.assertEqual(self.notifications(), [])
        runs.set_waiting(self.path, run, ["薪酬资料需要核对吗？"], {})
        second, = self.notifications()
        self.assertEqual(second, {"id": f"{run}:2", "kind": "checkpoint", "item_id": task, "sensitive": True})
        with connect(self.path) as db:
            runs.finish(db, run, "succeeded", summary="已交付内容")
        delivery, = self.notifications()
        self.assertEqual(delivery["kind"], "review")
        self.assertEqual(delivery["id"], run)
        self.assertNotIn("已交付内容", str(delivery))
        with connect(self.path) as db:
            db.execute("UPDATE items SET status='done' WHERE id=?", (task,))
        self.assertEqual(self.notifications(), [])

    def test_source_notifications_ignore_disabled_and_group_consecutive_failures(self):
        with connect(self.path) as db:
            db.execute("""INSERT INTO sources(id,plugin,account_id,config,enabled,generation,created_at,error_code)
                          VALUES ('sample','mail','private@example.invalid','{}',1,1,?,'source_failed')""", (runs.now(),))
            first, = self.notifications()
            self.assertEqual(first, {"id": "sample:1:", "kind": "source", "sensitive": False})
            db.execute("UPDATE sources SET error_code='source_unauthorized'")
            self.assertEqual(self.notifications(), [first])
            db.execute("UPDATE sources SET error_code=NULL, last_ok_at=?", (runs.now(),))
            self.assertEqual(self.notifications(), [])
            db.execute("UPDATE sources SET error_code='source_failed'")
            self.assertNotEqual(self.notifications()[0]["id"], first["id"])
            db.execute("UPDATE sources SET enabled=0")
            self.assertEqual(self.notifications(), [])

    def test_first_use_ends_after_creating_an_item_without_a_message(self):
        self.assertTrue(self.client.get("/api/digest").json()["first_use"])
        item = self.create_item()
        self.act(item, "complete")
        self.assertFalse(self.client.get("/api/digest").json()["first_use"])

    def test_search_centers_late_match_and_never_exposes_sensitive_context(self):
        phrase = "AB.+[1]" + "项目" * 47
        self.manual("前文" * 120 + phrase + "后文" * 120)
        self.manual("薪酬资料" + "前文" * 120 + phrase)
        result = self.search(phrase.lower()).json()
        self.assertEqual(result["total"], 2)
        public, = [row for row in result["items"] if not row["sensitive"]]
        self.assertEqual(public["summary"], "…" + "前文" * 8 + phrase + "后文" * 8 + "…")
        hidden, = [row for row in result["items"] if row["sensitive"]]
        self.assertEqual(hidden["summary"], "涉密内容")

    def test_search_orders_pages_by_instant_to_the_microsecond_then_type_and_id(self):
        newest = self.manual("日报 Alpha")
        tied = [self.manual("日报 Alpha") for _ in range(2)]
        linked = self.convert(tied[0])
        oldest = self.create_item(title="日报 Alpha")
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany("UPDATE messages SET received_at=? WHERE id=?", [
                ("2026-12-29T00:00:00.000002Z", newest["id"]),
                ("2026-12-29T08:00:00.000001+08:00", tied[0]["id"]),
                ("2026-12-28T19:00:00.000001-05:00", tied[1]["id"]),
            ])
            db.execute("UPDATE items SET updated_at='2026-12-29T00:00:00.000001' WHERE id=?", (linked,))
            db.execute("UPDATE items SET updated_at='2026-12-29T11:00:00+11:00' WHERE id=?", (oldest,))
            db.execute("INSERT OR IGNORE INTO message_reads VALUES (?, ?)", (tied[0]["id"], runs.now()))
        pages = [self.search("aLpHa", limit=2, cursor=cursor).json() for cursor in ("0", "2", "4")]
        self.assertEqual([(page["total"], page["next_cursor"]) for page in pages], [(5, "2"), (5, "4"), (5, None)])
        ordered = [entry for page in pages for entry in page["items"]]
        self.assertEqual([row["id"] for row in ordered],
                         [newest["id"], linked, *sorted((m["id"] for m in tied), reverse=True), oldest])
        self.assertEqual(ordered[1]["source"], "manual")
        message = next(row for row in ordered if row["id"] == tied[0]["id"])
        self.assertEqual((message["item_status"], message["read"]), ("pending", True))
        self.assertEqual(self.search("日报", limit=2, cursor=str(2**64)).json(),
                         {"items": [], "total": 5, "next_cursor": None})

    def test_search_reads_and_checks_only_the_requested_page_of_matching_messages(self):
        for _ in range(5):
            self.manual("回滚申请")
        with patch("chengtai.queries.digest.protected", return_value=False) as check:
            page = self.search("回滚", limit=2, cursor="2").json()
        self.assertEqual((page["total"], page["next_cursor"], len(page["items"])), (5, "4", 2))
        self.assertEqual(check.call_count, 2)

    def local_end(self, offset):
        now = datetime.now(timezone.utc)
        zone = timezone(timedelta(minutes=offset))
        day = now.astimezone(zone).date()
        return datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone).astimezone(timezone.utc)

    def test_today_due_boundary_timezone_overdue_no_due_and_done(self):
        end_a, end_b = self.local_end(-720), self.local_end(840)
        self.assertNotEqual(end_a, end_b)
        later, earlier = max(end_a, end_b), min(end_a, end_b)
        boundary = earlier + (later - earlier) / 2
        tz_with = -720 if end_a == later else 840
        tz_without = 840 if tz_with == -720 else -720
        due_today = self.create_item("task", title="刚好今天到期", due_at=boundary.isoformat())
        due_overdue = self.create_item("todo", title="已经逾期", due_at=(datetime.now(timezone.utc) - timedelta(days=2)).isoformat())
        due_far = self.create_item("todo", title="下周到期", due_at=(later + timedelta(days=5)).isoformat())
        no_due = self.create_item("todo", title="没有期限")
        done = self.create_item("todo", title="已完成但到期", due_at=boundary.isoformat())
        self.act(done, "complete")
        skipped = self.create_item("todo", title="已跳过但到期", due_at=boundary.isoformat())
        self.act(skipped, "skip")
        data = self.today(tz=tz_with)
        ids = [row["item_id"] for row in data["due"]]
        self.assertIn(due_today, ids)
        self.assertIn(due_overdue, ids)
        self.assertNotIn(due_far, ids)
        self.assertNotIn(no_due, ids)
        self.assertNotIn(done, ids)
        self.assertNotIn(skipped, ids)
        self.assertEqual(ids.index(due_overdue) < ids.index(due_today), True)
        self.assertEqual(data["counts"]["due"], len(data["due"]))
        self.assertEqual(self.today(tz=tz_without)["counts"]["due"], 1)
        self.assertEqual(self.today(tz=tz_without)["due"][0]["item_id"], due_overdue)
        self.assertEqual(data["day"], datetime.now(timezone(timedelta(minutes=tz_with))).date().isoformat())
        self.assertEqual(data["tz"], tz_with)
        for row in data["due"]:
            detail = self.item(row["item_id"])
            self.assertNotIn(detail["status"], ("done", "skipped"))
            self.assertEqual(row["title"], detail["title"])
            self.assertEqual(row["item_kind"], detail["kind"])
            self.assertEqual(row["version"], detail["version"])
        for bad in ("abc", 900, -721):
            self.assertEqual(self.client.get("/api/today", params={"tz": bad}).status_code, 422)

    def test_pending_review_checkpoint_counts_match_destinations(self):
        pending = self.manual("清单有更新", sender="陈默", chat_name="评审会群")
        sensitive = self.manual("薪酬资料", sender="王敏", chat_name="财务群")
        review_id = self.review_item()
        stale_review = self.review_item("关联过期", artifact_version=1, stale_context=True)
        checkpoint_id, run_id = self.checkpoint_item()
        data = self.today(tz=480)
        self.assertEqual([row["message_id"] for row in data["pending"]], [sensitive["id"], pending["id"]])
        pending_rows = self.client.get("/api/messages", params={"category": "pending"}).json()
        self.assertEqual(data["counts"]["pending"], pending_rows["total"])
        self.assertEqual(set(row["message_id"] for row in data["pending"]), set(row["id"] for row in pending_rows["items"]))
        (plain,) = [row for row in data["pending"] if row["message_id"] == pending["id"]]
        self.assertEqual((plain["source"], plain["sensitive"], plain["summary"], plain["sender"], plain["chat_name"]),
                         ("manual", False, "清单有更新", "陈默", "评审会群"))
        review = self.client.get("/api/review").json()
        self.assertEqual(data["counts"]["review"], review["total"])
        self.assertEqual({row["item_id"] for row in data["review"]}, {row["id"] for row in review["items"]})
        current = next(row for row in data["review"] if row["item_id"] == review_id)
        self.assertEqual((current["title"], current["artifact_version"], current["stale"]), ("确认新版上线清单", 2, []))
        stale = next(row for row in data["review"] if row["item_id"] == stale_review)
        self.assertEqual(stale["stale"], ["context_changed"])
        self.assertEqual(len(data["checkpoints"]), 1)
        checkpoint = data["checkpoints"][0]
        self.assertEqual((checkpoint["item_id"], checkpoint["run_id"], checkpoint["question"], checkpoint["title"]),
                         (checkpoint_id, run_id, "Agent 想知道回滚负责人", "整理评审会结论"))
        self.assertEqual(data["counts"]["checkpoint"], 1)
        detail = self.item(checkpoint_id)
        self.assertEqual(detail["active_run"]["state"], "waiting_human")
        self.assertEqual(detail["active_run"]["id"], run_id)
        self.assertEqual(data["counts"]["decide"], data["counts"]["pending"] + data["counts"]["review"] + data["counts"]["checkpoint"])
        self.assertEqual(data["counts"]["woke"], 0)
        self.assertEqual(data["woke"], [])

    def test_upcoming_week_and_running_work_are_listed_separately(self):
        now = datetime.now(timezone.utc)
        days = {day: self.create_item("todo", title=f"第 {day} 天", due_at=(now + timedelta(days=day)).isoformat())
                for day in (0, 1, 3, 6, 9)}
        secret = self.create_item("todo", title="薪酬清单", due_at=(now + timedelta(days=2)).isoformat())
        task = self.create_item("task", title="修复导出")
        with connect(self.path) as db:
            db.execute("INSERT INTO briefs VALUES (?, 1, '目标', '[]', '[]', '[]', '{}', '[]', ?)", (task, now.isoformat()))
            db.execute("""INSERT INTO runs (id, purpose, item_id, brief_version, attempt, state, context_version, budget, usage, created_at, started_at)
                          VALUES ('r', 'delegate', ?, 1, 1, 'running', 0, '{}', '{}', ?, ?)""", (task, now.isoformat(), now.isoformat()))
        data = self.today(tz=0)
        self.assertEqual([row["item_id"] for row in data["due"]], [days[0]])
        self.assertEqual([row["item_id"] for row in data["upcoming"]], [days[1], secret, days[3], days[6]])
        hidden = data["upcoming"][1]
        self.assertEqual((hidden["title"], hidden["due_at"], hidden["sensitive"]), ("涉密内容", None, True))
        self.assertEqual([(row["item_id"], row["title"], row["state"]) for row in data["running"]],
                         [(task, "修复导出", "running")])

    def test_woken_waiting_returns_and_ends_with_user_action(self):
        item_id, reply_id = self.woken_item()
        data = self.today(tz=480)
        self.assertEqual(data["counts"]["woke"], 1)
        (row,) = data["woke"]
        self.assertEqual((row["item_id"], row["title"], row["waiting_who"], row["woke_message_id"], row["item_kind"]),
                         (item_id, "等林岚回复排期", "林岚", reply_id, "todo"))
        self.assertEqual(row["woke_time"], self.item(item_id)["messages"][1]["msg_time"])
        self.assertNotIn(item_id, [entry["item_id"] for entry in data["due"]])
        self.act(item_id, "stop_waiting")
        self.assertEqual(self.today(tz=480)["counts"]["woke"], 0)
        self.assertEqual(self.today(tz=480)["woke"], [])

    def test_today_hides_sensitive_text_source_only(self):
        secret = self.manual("薪酬资料原文", sender="王敏", chat_name="财务群")
        due = self.create_item("todo", title="薪酬清单今天交",
                               due_at=datetime.now(timezone.utc).isoformat())
        woken_receipt = self.manual("请核对薪酬安排", sender="林岚", chat_name="财务群")
        item_id = self.convert(woken_receipt)
        self.act(item_id, "wait", waiting_who="林岚", waiting_what="薪酬")
        self.assertTrue(self.item(item_id)["sensitive"])
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            now = datetime.now(timezone.utc).isoformat()
            db.execute("UPDATE items SET waiting_since=?, woke_message_id=? WHERE id=?",
                       (now, woken_receipt["id"], item_id))
        response = self.client.get("/api/today", params={"tz": 480})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        for secret_text in ("薪酬资料原文", "王敏", "财务群", "薪酬清单今天交", "薪酬安排"):
            self.assertNotIn(secret_text, response.text)
        pending_row = next(row for row in data["pending"] if row["message_id"] == secret["id"])
        self.assertEqual((pending_row["sensitive"], pending_row["summary"], pending_row["source"]),
                         (True, "涉密内容", "manual"))
        self.assertNotIn("sender", pending_row)
        self.assertNotIn("chat_name", pending_row)
        due_row = next(row for row in data["due"] if row["item_id"] == due)
        self.assertEqual((due_row["sensitive"], due_row["title"], due_row["source"]), (True, "涉密内容", None))
        self.assertIsNone(due_row["due_at"])
        self.assertIsNone(due_row["waiting_who"])
        woke_row = next(row for row in data["woke"] if row["item_id"] == item_id)
        self.assertEqual((woke_row["sensitive"], woke_row["title"], woke_row["source"]),
                         (True, "涉密内容", "manual"))
        self.assertIsNone(woke_row["waiting_who"])
        self.assertIsNone(woke_row["woke_time"])
        listing = self.client.get("/api/messages")
        self.assertNotIn("薪酬资料原文", listing.text)

    def test_search_scope_pagination_and_hidden_sensitive(self):
        first = self.manual("苹果采购清单，周五确认", sender="林岚", chat_name="项目群")
        second = self.manual("香蕉安排", sender="苹果师傅", chat_name="后勤群")
        third = self.manual("普通内容", sender="陈默", chat_name="苹果讨论组")
        secret = self.manual("苹果薪酬明细", sender="王敏", chat_name="财务群")
        item_one = self.create_item("todo", title="苹果事项一")
        item_secret = self.create_item("task", title="苹果薪酬事项")
        response = self.search("苹果")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["total"], 6)
        ids = [row["id"] for row in data["items"]]
        self.assertEqual(len(ids), 6)
        self.assertEqual(len(set(ids)), 6)
        self.assertEqual(data["next_cursor"], None)
        self.assertCountEqual(ids, [first["id"], second["id"], third["id"], secret["id"], item_one, item_secret])
        for_text = response.text
        for hidden in ("苹果薪酬明细", "王敏", "财务群", "苹果薪酬事项"):
            self.assertNotIn(hidden, for_text)
        secret_row = next(row for row in data["items"] if row["id"] == secret["id"])
        self.assertEqual(secret_row, {"type": "message", "id": secret["id"], "source": "manual",
                                      "sensitive": True, "summary": "涉密内容"})
        secret_item = next(row for row in data["items"] if row["id"] == item_secret)
        self.assertEqual(secret_item, {"type": "item", "id": item_secret, "item_kind": "task", "source": None,
                                       "sensitive": True, "title": "涉密内容"})
        plain_message = next(row for row in data["items"] if row["id"] == first["id"])
        self.assertEqual((plain_message["summary"], plain_message["sender"], plain_message["chat_name"]),
                         ("苹果采购清单，周五确认", "林岚", "项目群"))
        plain_item = next(row for row in data["items"] if row["id"] == item_one)
        self.assertEqual((plain_item["title"], plain_item["item_kind"], plain_item["sensitive"]),
                         ("苹果事项一", "todo", False))
        seen = []
        cursor = None
        while True:
            page = self.search("苹果", limit=2, **({"cursor": cursor} if cursor else {}))
            self.assertEqual(page.status_code, 200, page.text)
            body = page.json()
            seen.extend(row["id"] for row in body["items"])
            cursor = body["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(len(seen), 6)
        self.assertEqual(len(set(seen)), 6)
        self.assertCountEqual(seen, ids)
        self.assertEqual(self.search("不存在的内容").json(),
                         {"items": [], "total": 0, "next_cursor": None})
        for bad in [{"query": "  "}, {"query": ""}, {"query": "苹果", "cursor": "x"}, {"query": "x" * 201}]:
            self.assertEqual(self.client.post("/api/search", json=bad).status_code, 422)
        self.assertEqual(self.search("苹果", cursor="999").json(),
                         {"items": [], "total": 6, "next_cursor": None})
