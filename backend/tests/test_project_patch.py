import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from chengtai import project_patch
from chengtai.project_patch import PatchError
from run_helpers import git


class ProjectPatchTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.repo = self.root / "本地 仓库"
        self.repo.mkdir()
        self.run = self.root / "runs" / "first"
        self.project = self.run / "project"
        git(self.repo, "init", "--template=", "-b", "main")
        git(self.repo, "config", "user.name", "测试开发者")
        git(self.repo, "config", "user.email", "dev@example.org")
        (self.repo / "hello.txt").write_bytes(b"committed\n")
        (self.repo / "obsolete").write_bytes(b"delete this\n")
        (self.repo / "existing.bin").write_bytes(b"\x00first")
        (self.repo / ".gitignore").write_bytes(b"ignored\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD").decode().strip()

    def test_local_base_prefers_the_saved_branch_and_ignores_inherited_git_settings(self):
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)
        git(self.repo, "update-ref", "refs/remotes/origin/topic/fix", self.base)
        git(self.repo, "commit", "--allow-empty", "-m", "advance main")
        latest = git(self.repo, "rev-parse", "HEAD").decode().strip()
        git(self.repo, "switch", "--detach", self.base)
        with patch.dict(os.environ, GIT_CONFIG_COUNT="not-a-number", GIT_DIR=str(self.root),
                        GIT_INDEX_FILE=str(self.root / "bad-index")):
            self.assertEqual(project_patch.resolve_base(self.repo, "main"), latest)
            self.assertEqual(project_patch.resolve_base(self.repo, "topic/fix"), self.base)
            self.assertEqual(project_patch.resolve_base(self.repo, None), self.base)
            self.assertEqual(project_patch.resolve_base(self.repo, "HEAD"), self.base)
            for branch in ("nonexistent", "main~1", "@{-1}", "main\x00", "--help"):
                with self.subTest(branch=branch), self.assertRaisesRegex(PatchError, "project_base_invalid"):
                    project_patch.resolve_base(self.repo, branch)
            project_patch.prepare(self.repo, self.run, self.base)
            self.assertIsNone(project_patch.collect(self.run, self.base, allow_empty=True))
            project_patch.cleanup(self.run)
        self.assertFalse((self.root / "bad-index").exists())
        with self.assertRaisesRegex(PatchError, "project_git_failed"):
            project_patch.resolve_base(self.root, "main")

    def test_change_preview_and_accept_leave_the_dirty_checkout_and_index_intact(self):
        git(self.repo, "remote", "add", "origin", str(self.root / "absent"))
        git(self.repo, "switch", "-c", "development")
        git(self.repo, "config", "commit.gpgSign", "true")
        (self.repo / "hello.txt").write_bytes(b"developer's staged content\n")
        git(self.repo, "add", "hello.txt")
        (self.repo / "hello.txt").write_bytes(b"developer's further edits\n")
        (self.repo / "private.env").write_bytes(b"untracked")
        (self.repo / "ignored").write_bytes(b"ignored")
        hook = self.repo / ".git" / "hooks" / "reference-transaction"
        hook.parent.mkdir()
        hook.write_bytes(b"#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        before = self._developer_state()

        project_patch.prepare(self.repo, self.run, self.base)
        self.assertEqual(git(self.project, "rev-parse", "--abbrev-ref", "HEAD"), b"HEAD\n")
        self.assertEqual(git(self.project, "remote"), b"")
        self.assertEqual(git(self.project, "status", "--porcelain"), b"")
        self.assertEqual((self.project / "hello.txt").read_bytes(), b"committed\n")
        self.assertFalse((self.project / "private.env").exists())
        self.assertFalse((self.project / "ignored").exists())
        (self.project / "obsolete").unlink()
        (self.project / "hello.txt").write_bytes(b"intermediate\n")
        git(self.project, "add", "--all")
        git(self.project, "-c", "user.name=Agent", "-c", "user.email=agent@example.org", "commit", "-m", "local")
        (self.project / "hello.txt").write_bytes(b"final\r\n")
        (self.project / "目录 b").mkdir()
        (self.project / "目录 b" / "说明 文件.md").write_bytes("说明\n".encode())
        (self.project / "existing.bin").write_bytes(b"\x00edited\xff")
        (self.project / "new.bin").write_bytes(b"\x00new\x00")
        (self.project / "ignored").write_bytes(b"not a change")
        (self.run / "changes.patch").write_bytes(b"untrusted patch")
        git(self.project, "config", "core.worktree", str(self.repo))
        artifact = project_patch.collect(self.run, self.base)
        project_patch.cleanup(self.run)
        project_patch.cleanup(self.run)
        self.assertFalse(self.project.exists())
        data = project_patch.read_patch(self.run, artifact["sha256"])
        self.assertEqual(artifact, {"name": "代码补丁", "kind": "file", "path": "changes.patch",
                                    "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        self.assertIn(b"GIT binary patch", data)
        files = {file["path"]: file for file in project_patch.preview(data)}
        self.assertEqual({path: file["status"] for path, file in files.items()},
                         {"hello.txt": "M", "obsolete": "D", "目录 b/说明 文件.md": "A",
                          "existing.bin": "M", "new.bin": "A"})
        self.assertIn("+final\r\n", files["hello.txt"]["diff"])
        self.assertIn("+说明", files["目录 b/说明 文件.md"]["diff"])
        self.assertTrue(files["existing.bin"]["binary"])
        self.assertTrue(files["new.bin"]["binary"])
        self.assertNotIn("literal", files["new.bin"]["diff"])
        self.assertFalse(files["hello.txt"]["binary"])

        commit = project_patch.create_commit(self.repo, self.base, data, "修复导出")
        branch = "fix/修复导出"
        self.assertIsNone(project_patch.branch_commit(self.repo, branch))
        project_patch.publish(self.repo, branch, commit)
        project_patch.publish(self.repo, branch, commit)
        self.assertEqual(project_patch.branch_commit(self.repo, branch), commit)
        self.assertEqual(git(self.repo, "show", "-s", "--format=%P %an %ae %s", branch).decode().strip(),
                         f"{self.base} 测试开发者 dev@example.org 修复导出")
        self.assertEqual(git(self.repo, "show", branch + ":hello.txt"), b"final\r\n")
        self.assertEqual(git(self.repo, "show", branch + ":existing.bin"), b"\x00edited\xff")
        self.assertEqual(git(self.repo, "show", branch + ":new.bin"), b"\x00new\x00")
        self.assertEqual(git(self.repo, "ls-tree", branch, "--", "obsolete"), b"")
        self.assertEqual(self._developer_state(), before)

    def _developer_state(self):
        return (git(self.repo, "symbolic-ref", "HEAD"), git(self.repo, "rev-parse", "HEAD"),
                git(self.repo, "worktree", "list", "--porcelain"), git(self.repo, "status", "--porcelain"),
                (self.repo / ".git" / "index").read_bytes(), (self.repo / "hello.txt").read_bytes(),
                (self.repo / "private.env").read_bytes(), (self.repo / "ignored").read_bytes())

    def test_pause_redo_and_tampering_use_only_the_saved_patch_on_its_original_base(self):
        project_patch.prepare(self.repo, self.run, self.base)
        with self.assertRaisesRegex(PatchError, "patch_empty"):
            project_patch.collect(self.run, self.base)
        (self.project / "hello.txt").write_bytes(b"edited\n")
        (self.project / "new.bin").write_bytes(b"\x00\xff\x01")
        (self.project / "obsolete").unlink()
        artifact = project_patch.collect(self.run, self.base, allow_empty=True)
        project_patch.cleanup(self.run)
        (self.repo / "hello.txt").write_bytes(b"different content\n")
        git(self.repo, "commit", "-am", "advance main")
        previous = project_patch.read_patch(self.run, artifact["sha256"])
        project_patch.prepare(self.repo, self.run, self.base, previous)
        self.assertEqual(git(self.project, "rev-parse", "HEAD").decode().strip(), self.base)
        self.assertEqual((self.project / "hello.txt").read_bytes(), b"edited\n")
        self.assertEqual((self.project / "new.bin").read_bytes(), b"\x00\xff\x01")
        self.assertFalse((self.project / "obsolete").exists())
        self.assertEqual(project_patch.collect(self.run, self.base), artifact)
        (self.run / "changes.patch").write_bytes(previous + b"changed")
        with self.assertRaisesRegex(PatchError, "artifact_changed"):
            project_patch.read_patch(self.run, artifact["sha256"])
        (self.project / "new.bin").unlink()
        git(self.project, "restore", ".")
        self.assertIsNone(project_patch.collect(self.run, self.base, allow_empty=True))
        self.assertFalse((self.run / "changes.patch").exists())
        with self.assertRaisesRegex(PatchError, "artifact_changed"):
            project_patch.read_patch(self.run, artifact["sha256"])
        project_patch.cleanup(self.run)
        new_base = project_patch.resolve_base(self.repo, "main")
        with self.assertRaisesRegex(PatchError, "artifact_changed"):
            project_patch.prepare(self.repo, self.run, new_base, previous)
        self.assertFalse(self.project.exists())
        with self.assertRaisesRegex(PatchError, "patch_empty"):
            project_patch.create_commit(self.repo, self.base, b"", "empty")
        with self.assertRaisesRegex(PatchError, "artifact_changed"):
            project_patch.create_commit(self.repo, new_base, previous, "conflict")

    def test_branches_cannot_be_overwritten_even_with_concurrent_or_unborn_targets(self):
        git(self.repo, "commit", "--allow-empty", "-m", "another commit")
        latest = project_patch.resolve_base(self.repo, None)
        for branch in ("", "-force", "refs/../danger", "bad name", "@{-1}", "HEAD"):
            with self.subTest(branch=branch), self.assertRaisesRegex(PatchError, "branch_invalid"):
                project_patch.publish(self.repo, branch, self.base)
        git(self.repo, "switch", "--orphan", "empty")
        git(self.repo, "symbolic-ref", "refs/heads/alias", "refs/heads/absent")
        for branch in ("main", "main/nested", "empty", "alias"):
            with self.subTest(branch=branch), self.assertRaisesRegex(PatchError, "branch_exists"):
                project_patch.publish(self.repo, branch, self.base)
        self.assertEqual(git(self.repo, "symbolic-ref", "HEAD"), b"refs/heads/empty\n")
        self.assertIsNone(project_patch.branch_commit(self.repo, "empty"))
        self.assertEqual(project_patch.branch_commit(self.repo, "main"), latest)
        self.assertEqual(git(self.repo, "symbolic-ref", "refs/heads/alias"), b"refs/heads/absent\n")

        def publish_once(commit):
            try:
                project_patch.publish(self.repo, "fix/concurrent", commit)
                return commit
            except PatchError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(publish_once, [latest, self.base]))
        chosen = project_patch.branch_commit(self.repo, "fix/concurrent")
        self.assertCountEqual(results, ["branch_exists", chosen])
        self.assertIn(chosen, (latest, self.base))
        self.assertEqual(publish_once(chosen), chosen)
        with self.assertRaisesRegex(PatchError, "branch_exists"):
            project_patch.publish(self.repo, "fix", latest)

    def test_long_path_and_large_diff_have_a_bounded_preview_and_complete_patch(self):
        project_patch.prepare(self.repo, self.run, self.base)
        name = "/".join(["subdirectory"] * 22 + ["long.txt"])
        long_file = self.project / name
        long_file.parent.mkdir(parents=True)
        body = b"long\n" * 60000 + b"last line\n"
        long_file.write_bytes(body)
        artifact = project_patch.collect(self.run, self.base)
        data = project_patch.read_patch(self.run, artifact["sha256"])
        file, = project_patch.preview(data)
        self.assertEqual(file["path"], name)
        self.assertIn("预览已截断", file["diff"])
        self.assertNotIn("last line", file["diff"])
        self.assertIn(b"+last line", data)
        project_patch.cleanup(self.run)
        commit = project_patch.create_commit(self.repo, self.base, data, "long path")
        self.assertEqual(git(self.repo, "cat-file", "blob", commit + ":" + name), body)
