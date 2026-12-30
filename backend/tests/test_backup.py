import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from chengtai import db as database
from chengtai import learned, secret_store
from chengtai.app import create_app
from chengtai.db import connect
from run_helpers import panel


class BackupCase(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=""))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "data" / "chengtai.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(panel(self.app, base_url="http://127.0.0.1:8000"))
        self.item_id = str(uuid4())
        self.message_id = self.client.post("/api/messages/manual", json={
            "submission_id": str(uuid4()), "content": "请核对上线清单，周五回复。",
        }).json()["id"]
        response = self.client.post("/api/items", json={
            "id": self.item_id, "kind": "task", "title": "核对上线清单",
        })
        self.assertEqual(response.status_code, 201, response.text)
        artifact = self.client.post(f"/api/items/{self.item_id}/artifacts", json={
            "version": 1, "name": "回复草稿", "body": "定稿内容：已核对回滚项。",
        })
        self.assertEqual(artifact.status_code, 201, artifact.text)
        artifact_id = artifact.json()["artifact_id"]
        proposal = self.client.post("/api/operations", json={
            "kind": "verdict.decide", "target_kind": "item", "target_id": self.item_id,
            "params": {"action": "manual", "artifact_id": artifact_id, "closed": True},
        })
        self.assertEqual(proposal.status_code, 201, proposal.text)
        confirm = self.client.post(f"/api/operations/{proposal.json()['id']}/confirm")
        self.assertEqual(confirm.status_code, 200, confirm.text)
        final = self.client.get(f"/api/items/{self.item_id}").json()["final"]
        self.assertEqual(final["body"], "定稿内容：已核对回滚项。")
        prefs = self.client.get("/api/settings/learned").json()
        saved = self.client.put("/api/settings/learned", json={
            "content": "- 分诊 | manual | 项目周报 | 仅供参考 | 亲口\n", "revision": prefs["revision"],
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        source = self.client.post("/api/settings/sources", json={
            "plugin": "push", "account_id": "laptop", "config": {},
        })
        self.assertEqual(source.status_code, 201, source.text)
        self.secret = source.json()["secret"]
        self.run_id = str(uuid4())
        self.run_dir = self.path.parent / "runs" / self.run_id
        (self.run_dir / "events").mkdir(parents=True)
        (self.run_dir / "brief.md").write_text("交付物文件内容\n", encoding="utf-8")
        (self.run_dir / "events" / "1.json").write_text('{"step":1}', encoding="utf-8")
        metadata = self.client.post("/api/settings/models", json={
            "name": "本机模型", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5", "api_key": "secret-key-123",
        })
        self.assertEqual(metadata.status_code, 201, metadata.text)

    def backup(self, target):
        return self.client.post("/api/backup", json={"target": str(target)})

    def assert_backup_matches(self, backup_dir: Path):
        manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["format"], 1)
        warning = (backup_dir / "备份说明.txt").read_text(encoding="utf-8")
        for word in ("邮箱授权码", "模型密钥", "推送密钥"):
            self.assertIn(word, warning)
        self.assertTrue((backup_dir / "runs" / self.run_id / "brief.md").is_file())
        with connect(backup_dir / "chengtai.db") as backup, connect(self.path) as source:
            for table in ("messages", "items", "artifacts", "verdicts", "operations", "sources", "model_endpoints"):
                self.assertEqual(backup.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                                 source.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], table)
            saved_secret = backup.execute("SELECT secret FROM sources").fetchone()[0]
            self.assertEqual(secret_store.reveal(saved_secret), self.secret)
            endpoints = backup.execute("SELECT api_key FROM model_endpoints").fetchall()
            self.assertIn("secret-key-123", [secret_store.reveal(row[0]) for row in endpoints])
        if os.name == "nt":
            content = (backup_dir / "chengtai.db").read_bytes()
            self.assertNotIn(self.secret.encode(), content)
            self.assertNotIn(b"secret-key-123", content)
        self.assertEqual((backup_dir / "LEARNED.md").read_text(encoding="utf-8"),
                         learned.file_path(self.path).read_text(encoding="utf-8"))
        self.assertEqual((backup_dir / "runs" / self.run_id / "brief.md").read_text(encoding="utf-8"), "交付物文件内容\n")
        self.assertEqual(manifest["database"], "chengtai.db")

    def test_backup_copies_database_preferences_runs_and_warning(self):
        target = self.root / "backup-1"
        response = self.backup(target)
        self.assertEqual(response.status_code, 201, response.text)
        data = response.json()
        self.assertEqual(Path(data["target"]), target.resolve())
        self.assertEqual((data["runs"], data["preferences"]), (True, True))
        self.assert_backup_matches(target)
        self.assertNotIn(self.secret, response.text)

        empty = self.root / "backup-empty"
        empty.mkdir()
        self.assertEqual(self.backup(empty).status_code, 201)
        self.assert_backup_matches(empty)
        self.assertEqual(self.backup(target).status_code, 422)
        self.assertEqual(self.backup(self.path.parent).status_code, 422)
        self.assertEqual(self.backup(self.path).status_code, 422)
        self.assertEqual(self.backup(self.root / "missing" / "nested").status_code, 201)
        for body in [{"target": ""}, {"target": "  "}, {"target": 1}, {}]:
            self.assertEqual(self.client.post("/api/backup", json=body).status_code, 422)
        file_target = self.root / "not-a-directory"
        file_target.write_text("x", encoding="utf-8")
        self.assertEqual(self.backup(file_target).status_code, 422)

    def test_restore_into_new_directory_matches_final_preferences_and_files(self):
        target = self.root / "backup-2"
        self.assertEqual(self.backup(target).status_code, 201)
        restored_db = self.root / "restored" / "chengtai.db"
        result = database.restore(target, restored_db)
        self.assertEqual(result["database"], str(restored_db.resolve()))
        self.assertEqual((restored_db.parent / "LEARNED.md").read_text(encoding="utf-8"),
                         learned.file_path(self.path).read_text(encoding="utf-8"))
        self.assertEqual((restored_db.parent / "runs" / self.run_id / "brief.md").read_text(encoding="utf-8"),
                         "交付物文件内容\n")
        self.assertEqual((restored_db.parent / "runs" / self.run_id / "events" / "1.json").read_text(encoding="utf-8"),
                         '{"step":1}')
        maybe = create_app(restored_db)
        with panel(maybe, base_url="http://127.0.0.1:8000") as client:
            detail = client.get(f"/api/items/{self.item_id}").json()
            self.assertEqual(detail["status"], "done")
            self.assertEqual(detail["final"]["body"], "定稿内容：已核对回滚项。")
            self.assertEqual(detail["verdicts"][0]["action"], "manual")
            prefs = client.get("/api/settings/learned").json()
            self.assertIn("- 分诊 | manual | 项目周报 | 仅供参考 | 亲口", prefs["content"])
            self.assertEqual(client.get("/api/messages").json()["total"], 1)
            self.assertEqual(client.post("/api/settings/sources", json={
                "plugin": "push", "account_id": "laptop-2", "config": {},
            }).status_code, 201)
        with self.assertRaises(FileExistsError):
            database.restore(target, restored_db)
        database.restore(target, restored_db, force=True)
        self.assertEqual(database.restore(target, restored_db, force=True)["database"], str(restored_db.resolve()))
        backup_dir = self.root / "bad-backup"
        backup_dir.mkdir()
        with self.assertRaises(ValueError):
            database.restore(backup_dir, self.root / "x" / "chengtai.db")
        manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
        manifest["database"] = "../escape.db"
        (backup_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(ValueError):
            database.restore(backup_dir, self.root / "y" / "chengtai.db")

    def test_cli_backup_and_restore_use_configured_data_path(self):
        target = self.root / "cli-backup"
        env = {**os.environ, "CHENGTAI_DB_PATH": str(self.path), "CHENGTAI_LOCAL_MODEL": "",
               "PYTHONIOENCODING": "utf-8"}
        done = subprocess.run([sys.executable, "-m", "chengtai", "backup", str(target)],
                              cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("备份已保存", done.stdout)
        self.assertIn("密钥", done.stdout)
        self.assert_backup_matches(target)
        restored_db = self.root / "cli-restored" / "chengtai.db"
        env_restore = {**env, "CHENGTAI_DB_PATH": str(restored_db)}
        restore = subprocess.run([sys.executable, "-m", "chengtai", "restore", str(target)],
                                 cwd=Path(__file__).resolve().parents[1], env=env_restore,
                                 capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(restore.returncode, 0, restore.stderr)
        self.assertIn("已恢复", restore.stdout)
        self.assertEqual((restored_db.parent / "runs" / self.run_id / "brief.md").read_text(encoding="utf-8"),
                         "交付物文件内容\n")
        again = subprocess.run([sys.executable, "-m", "chengtai", "restore", str(target)],
                               cwd=Path(__file__).resolve().parents[1], env=env_restore,
                               capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("已有数据", again.stderr)
        forced = subprocess.run([sys.executable, "-m", "chengtai", "restore", str(target), "--force"],
                                cwd=Path(__file__).resolve().parents[1], env=env_restore,
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        bad = subprocess.run([sys.executable, "-m", "chengtai", "restore", str(self.root / "nope")],
                             cwd=Path(__file__).resolve().parents[1], env=env_restore,
                             capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(bad.returncode, 0)
        self.assertTrue((restored_db.parent / "runs" / self.run_id / "brief.md").is_file())
        self.assertTrue((restored_db.parent / "LEARNED.md").is_file())
        self.assertEqual((restored_db.parent / "LEARNED.md").read_text(encoding="utf-8"),
                         learned.file_path(self.path).read_text(encoding="utf-8"))
