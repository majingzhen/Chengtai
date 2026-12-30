import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from chengtai import items, storage
from chengtai.app import create_app
from chengtai.db import connect, initialize
from run_helpers import panel


class StorageTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=""))
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.data = self.root / "data"
        self.path = self.data / "storage.db"
        self.target = self.root / "本机归档.zip"
        initialize(self.path)

    def add_run(self, name, state="succeeded", *, session=None, sensitive=False):
        items.create(self.path, name, kind="task", title="测试任务", note=None, due_at=None, sensitive=sensitive)
        with connect(self.path) as db:
            db.execute(
                """INSERT INTO briefs (item_id, version, goal, inputs, deliverables, acceptance,
                                       constraints, permissions, created_at)
                   VALUES (?, 1, '任务', '[]', '[]', '[]', '{}', '["agent.codex"]', 'now')""", (name,))
            db.execute(
                """INSERT INTO runs (id, purpose, item_id, brief_version, attempt, state,
                                     context_version, budget, usage, created_at)
                   VALUES (?, 'delegate', ?, 1, 1, ?, 1, '{}', ?, 'now')""",
                (name, name, state, json.dumps({"session_id": session} if session else {})))

    def put(self, relative, data):
        file = self.data / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def test_storage_counts_all_materials_but_archives_only_completed_safe_runs(self):
        selected = {
            "runs/finished/events/1.json": b'{"step": 1}',
            "runs/finished/inputs/message-1.txt": "消息原文".encode(),
            "runs/finished/inputs/files/截图.png": b"\0binary\xff",
            "runs/cancelled/events/1.json": b"cancelled",
            "runs/failed/events/2.json": b"failed",
            "runs/ended/inputs/files/empty": b"",
        }
        self.add_run("finished", session="completed")
        self.add_run("cancelled", "cancelled")
        self.add_run("failed", "failed")
        self.add_run("ended", "interrupted")
        self.add_run("resumable", "interrupted", session="resume")
        self.add_run("protected", sensitive=True)
        extra = {
            "runs/finished/brief.md": b"brief",
            "runs/finished/changes.patch": b"patch",
            "runs/finished/previous/inputs/message.txt": b"old",
            "runs/finished/project/file": b"project",
            "runs/finished/output.txt": b"deliverable",
            "runs/unknown/inputs/message.txt": b"orphan",
            "runs/protected/inputs/message.txt": b"private",
            "runs/resumable/events/1.json": b"interrupted",
        }
        for state in ("queued", "running", "waiting_human"):
            self.add_run(state, state)
            extra[f"runs/{state}/events/1.json"] = b"active"
        materials = {**selected, **extra}
        for name, content in materials.items():
            self.put(name, content)
        self.put("attachments/ab/abc", b"original attachment")
        self.put("attachments/inputs/finished/456", b"upload")
        summary = storage.summary(self.path)
        self.assertGreaterEqual(summary["database_bytes"], self.path.stat().st_size)
        self.assertEqual(summary["attachment_bytes"], len(b"original attachmentupload"))
        self.assertEqual(summary["run_bytes"], sum(map(len, materials.values())))
        self.assertEqual(summary["archivable_bytes"], sum(map(len, selected.values())))
        self.assertEqual(summary["archivable_runs"], 4)
        receipt = storage.archive(self.path, self.target)
        self.assertEqual(receipt, {"target": str(self.target), "runs": 4, "files": len(selected),
                                   "bytes": self.target.stat().st_size})
        with ZipFile(self.target) as archive:
            self.assertEqual({name: archive.read(name) for name in archive.namelist()}, selected)
        for name, content in materials.items():
            self.assertEqual((self.data / name).read_bytes(), content)

    def test_panel_reports_empty_storage_and_rejects_existing_or_internal_destinations(self):
        client = self.enterContext(panel(create_app(self.path)))
        summary = client.get("/api/storage").json()
        for field in ("attachment_bytes", "run_bytes", "archivable_bytes", "archivable_runs"):
            self.assertEqual(summary[field], 0)
        response = client.post("/api/storage/archive", json={"target": str(self.target)})
        self.assertEqual((response.status_code, response.json()["code"]), (422, "archive_empty"))
        self.assertFalse(self.target.exists())
        self.add_run("done")
        self.put("runs/done/events/1.json", b"trace")
        response = client.post("/api/storage/archive", json={"target": str(self.target)})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["files"], 1)
        original = self.target.read_bytes()
        for target in (self.target, self.data / "inner.zip", self.data / "runs" / "new.zip",
                       self.root / "archive.txt", Path("relative.zip")):
            with self.subTest(target=target):
                response = client.post("/api/storage/archive", json={"target": str(target)})
                self.assertEqual((response.status_code, response.json()["code"]), (422, "invalid_archive_target"))
        self.assertEqual(self.target.read_bytes(), original)

    def test_links_and_junctions_are_not_followed(self):
        self.add_run("done")
        self.put("runs/done/events/1.json", b"trace")
        other = self.root / "outside"
        other.mkdir()
        (other / "ignored.txt").write_bytes(b"outside file")
        inputs = self.data / "runs" / "done" / "inputs"
        alias = self.root / "alias"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(other), str(inputs))
            _winapi.CreateJunction(str(self.data), str(alias))
        else:
            inputs.symlink_to(other, target_is_directory=True)
            alias.symlink_to(self.data, target_is_directory=True)
            (inputs.parent / "events" / "other.json").symlink_to(other / "ignored.txt")
        self.assertEqual(storage.summary(self.path)["run_bytes"], len(b"trace"))
        with self.assertRaisesRegex(ValueError, "invalid_archive_target"):
            storage.archive(self.path, alias / "nested.zip")
        storage.archive(self.path, self.target)
        with ZipFile(self.target) as archive:
            self.assertEqual(archive.namelist(), ["runs/done/events/1.json"])

    def test_partial_write_and_competing_archive_leave_no_staging_files(self):
        self.add_run("done")
        original = self.put("runs/done/inputs/files/a.txt", b"input")
        with patch("chengtai.storage.shutil.copyfileobj", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                storage.archive(self.path, self.target)
        self.assertEqual(list(self.root.iterdir()), [self.data])

        def racing_copy(source, member):
            member.write(source.read())
            self.target.write_bytes(b"another export")

        with patch("chengtai.storage.shutil.copyfileobj", side_effect=racing_copy):
            with self.assertRaisesRegex(ValueError, "invalid_archive_target"):
                storage.archive(self.path, self.target)
        self.assertEqual(self.target.read_bytes(), b"another export")
        self.assertCountEqual(self.root.iterdir(), [self.data, self.target])
        self.assertEqual(original.read_bytes(), b"input")
