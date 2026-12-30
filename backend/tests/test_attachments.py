import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai import attachments
from chengtai.app import create_app
from chengtai.db import connect, initialize
from chengtai.inbox import Incoming, ingest
from chengtai.queries import message_detail
from run_helpers import panel


BASE_URL = "http://127.0.0.1:8000"


class AttachmentTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=""))
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.folder / "data" / "local.db"
        initialize(self.path)

    def incoming(self, key="msg-1", content="正文", **extra):
        return Incoming("manual", "local", "paste", key, content, **extra)

    def test_attachment_is_saved_downloadable_and_backfilled_on_replay(self):
        data = b"%PDF-1.4 sample attachment"
        receipt = ingest(self.path, self.incoming())
        detail = message_detail(self.path, receipt["id"])
        self.assertEqual(detail["attachments"], [])

        replay = ingest(self.path, self.incoming(attachments=[{
            "filename": "../../报告 2026.pdf", "content_type": "application/pdf; name=x", "data": data,
        }]))
        self.assertTrue(replay["replayed"])
        detail = message_detail(self.path, receipt["id"])
        self.assertEqual(len(detail["attachments"]), 1)
        attachment = detail["attachments"][0]
        self.assertEqual(set(attachment), {"id", "filename", "content_type", "size"})
        self.assertEqual(attachment["filename"], "报告 2026.pdf")
        self.assertEqual(attachment["content_type"], "application/pdf")
        self.assertEqual(attachment["size"], len(data))
        stored = attachments.file_path(self.path, hashlib.sha256(data).hexdigest())
        self.assertEqual(stored.read_bytes(), data)
        self.assertEqual(stored.parent, self.folder / "data" / "attachments" / hashlib.sha256(data).hexdigest()[:2])

        replay = ingest(self.path, self.incoming(attachments=[{
            "filename": "报告 2026.pdf", "content_type": "application/pdf", "data": data,
        }]))
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(message_detail(self.path, receipt["id"])["attachments"]), 1)

        client = self.enterContext(panel(create_app(self.path), base_url=BASE_URL))
        response = client.get(f"/api/attachments/{attachment['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, data)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        disposition = response.headers["content-disposition"]
        self.assertTrue(disposition.startswith("attachment;"), disposition)
        self.assertIn("filename*=utf-8''", disposition)
        missing = client.get(f"/api/attachments/{uuid4()}")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["code"], "not_found")
        self.assertEqual(attachments.file_path(self.path, "0" * 64).exists(), False)

    def test_invalid_attachments_are_rejected_without_writing(self):
        cases = [
            "not-a-list",
            [{"filename": "a.txt", "data": "text"}],
            [{"filename": "", "data": b"x"}],
            [{"filename": "..", "data": b"x"}],
            [{"filename": "a\x00b", "data": b"x"}],
            [{"filename": "x" * (attachments.MAX_NAME + 1), "data": b"x"}],
            [{"filename": f"{i}.txt", "data": b"x"} for i in range(attachments.MAX_COUNT + 1)],
            [{"filename": "big.bin", "data": b"x" * (attachments.MAX_FILE_BYTES + 1)}],
        ]
        for index, value in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaisesRegex(ValueError, "invalid_content"):
                    ingest(self.path, self.incoming(key=f"bad-{index}", attachments=value))
        root = self.folder / "data" / "attachments"
        self.assertEqual(list(root.rglob("*")) if root.exists() else [], [])

    def test_unsafe_content_type_falls_back_and_empty_file_is_kept(self):
        receipt = ingest(self.path, self.incoming(attachments=[
            {"filename": "empty.bin", "content_type": "text/html\r\nX-Evil: 1", "data": b""},
            {"filename": "page.html", "content_type": "text/html", "data": b"<script>alert(1)</script>"},
        ]))
        detail = message_detail(self.path, receipt["id"])
        self.assertEqual([(a["filename"], a["content_type"], a["size"]) for a in detail["attachments"]], [
            ("empty.bin", "application/octet-stream", 0),
            ("page.html", "text/html", 25),
        ])
        client = self.enterContext(panel(create_app(self.path), base_url=BASE_URL))
        response = client.get(f"/api/attachments/{detail['attachments'][1]['id']}")
        self.assertEqual(response.content, b"<script>alert(1)</script>")
        self.assertTrue(response.headers["content-disposition"].startswith("attachment;"))
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_identical_files_share_one_stored_copy(self):
        first = ingest(self.path, self.incoming(key="one", attachments=[{
            "filename": "a.txt", "content_type": "text/plain", "data": b"same bytes",
        }]))
        second = ingest(self.path, self.incoming(key="two", attachments=[{
            "filename": "b.txt", "content_type": "text/plain", "data": b"same bytes",
        }]))
        digest = hashlib.sha256(b"same bytes").hexdigest()
        files = [p for p in (self.folder / "data" / "attachments").rglob("*") if p.is_file()]
        self.assertEqual([p.name for p in files], [digest])
        self.assertEqual(message_detail(self.path, first["id"])["attachments"][0]["filename"], "a.txt")
        self.assertEqual(message_detail(self.path, second["id"])["attachments"][0]["filename"], "b.txt")
