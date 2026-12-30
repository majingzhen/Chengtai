from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from chengtai.db import connect, initialize
from chengtai.plugins.manual import submit
from chengtai.queries import inbox, message_detail


class QueriesTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "local.db"
        initialize(self.path)

    def test_paging_ties_and_new_arrivals(self):
        ids = [submit(self.path, uuid4(), str(i))["id"] for i in range(5)]
        ids.sort(reverse=True)
        with connect(self.path) as db:
            db.execute("UPDATE messages SET received_at='2025-01-01T00:00:00.000000+00:00'")
        page = inbox(self.path, limit=2)
        self.assertEqual(page["total"], 5)
        seen = [item["id"] for item in page["items"]]
        self.assertEqual(seen, ids[:2])
        submit(self.path, uuid4(), "后来收到的消息")
        for size in [2, 1]:
            self.assertIsInstance(page["next_cursor"], str)
            page = inbox(self.path, limit=2, cursor=page["next_cursor"])
            self.assertEqual(page["total"], 6)
            self.assertEqual(len(page["items"]), size)
            seen.extend(item["id"] for item in page["items"])
        self.assertIsNone(page["next_cursor"])
        self.assertEqual(seen, ids)

    def test_categories_and_combined_filters(self):
        submit(self.path, uuid4(), "未分类")
        submit(self.path, uuid4(), "涉密消息", sensitive=True)
        with connect(self.path) as db:
            db.execute("UPDATE messages SET source='other' WHERE sensitive=1")
        for category in ["action", "wait", "info"]:
            receipt = submit(self.path, uuid4(), category)
            with connect(self.path) as db:
                db.execute("UPDATE messages SET category=? WHERE id=?", (category, receipt["id"]))
            page = inbox(self.path, category=category)
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["items"][0]["category"], category)
        page = inbox(self.path, category="pending", limit=1)
        self.assertEqual(page["total"], 2)
        self.assertIsInstance(page["next_cursor"], str)
        page = inbox(self.path, source="manual", category="pending", sensitive=False)
        self.assertEqual([item["summary"] for item in page["items"]], ["未分类"])
        page = inbox(self.path, source="manual", sensitive=True)
        self.assertEqual(page, {"total": 0, "items": [], "next_cursor": None})

    def test_summary_length_and_full_detail(self):
        content = "甲" * 80 + "正文仅见详情"
        receipt = submit(self.path, uuid4(), content)
        row = inbox(self.path)["items"][0]
        self.assertNotIn("content", row)
        self.assertEqual(row["summary"], content[:80])
        detail = message_detail(self.path, receipt["id"])
        self.assertEqual(detail["content"], content)
        self.assertIsNone(message_detail(self.path, str(uuid4())))
