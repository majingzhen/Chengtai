from unittest.mock import patch

from chengtai import db, operations, project_patch, runs
from run_helpers import git, wait_for
from test_agent_codex import AgentCase, DELIVERABLES, FILE_ACCEPTANCE
from test_briefs import create_task


class CodeTaskTest(AgentCase):
    def git(self, *args):
        return git(self.repo, *args).decode().strip()

    def setUp(self):
        super().setUp()
        self.repo = self.folder / "demo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Demo")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "sample.txt").write_text("old", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "original")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "sample.txt").write_text("unsaved", encoding="utf-8")
        project = self.client.post("/api/settings/projects", json={"path": str(self.repo)})
        project.raise_for_status()
        self.url = create_task(self.client)
        self.client.post(self.url + "/actions", json={"version": 1, "action": "set_project",
                                                     "project_id": project.json()["id"]}).raise_for_status()
        item = self.client.get(self.url).json()
        current = item["project"]["current"]
        self.client.put(self.url + "/brief", json={
            "version": item["version"], "goal": "修改 sample.txt",
            "inputs": [{"kind": "project", "id": current["id"], "version": current["version"]}],
            "deliverables": DELIVERABLES, "acceptance": FILE_ACCEPTANCE, "permissions": ["agent.codex"],
        }).raise_for_status()

    def deliver(self, **files):
        scenario = self.valid_last()
        scenario["files"].update(files or {"project/sample.txt": "new"})
        self.scenario(scenario)
        run = self.wait_run(self.start(self.url))
        self.assertEqual(run["state"], "succeeded", run["error_code"])
        self.assertEqual(run["code_change"]["base"], self.base)
        self.assertEqual(run["artifacts"][-1]["name"], "代码补丁")
        wait_for(lambda: not (self.folder / "runs" / run["id"] / "project").exists())
        return run

    def propose(self, run, branch="fix/test", reject=False):
        params = {"run_id": run["id"], "artifact_id": run["artifacts"][0]["id"], "checklist": ["a"],
                  "action": "reject" if reject else "accept", "closed": not reject}
        if reject:
            params["reason"] = "请补齐测试说明"
        else:
            params["branch"] = branch
        return self.client.post("/api/operations", json={"kind": "verdict.decide", "target_kind": "item",
                                "target_id": self.url.split("/")[-1], "params": params})

    def test_full_batch_rework_preserves_base_and_publishes_once(self):
        run = self.deliver()
        files = self.client.get(f"/api/runs/{run['id']}/patch").json()["files"]
        self.assertEqual([f["path"] for f in files], ["sample.txt"])
        self.assertIn("-old", files[0]["diff"])
        self.assertIn("+new", files[0]["diff"])
        rejected = self.propose(run, reject=True).json()
        self.client.post(f"/api/operations/{rejected['id']}/confirm").raise_for_status()
        self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")
        self.git("commit", "--allow-empty", "-m", "advanced main")
        retry = self.deliver(**{"project/second.txt": {"copy": "project/sample.txt"}})
        self.assertEqual(self.propose(retry, "main").json()["code"], "branch_exists")
        self.assertEqual(self.propose(retry, "../bad").json()["code"], "branch_invalid")
        proposal = self.propose(retry).json()
        self.assertEqual(proposal["preview"]["branch"], "fix/test")
        self.assertIsNone(project_patch.branch_commit(self.repo, "fix/test"))
        url = f"/api/operations/{proposal['id']}/confirm"
        first = self.client.post(url).json()
        self.assertEqual(first["status"], "done")
        self.assertTrue(self.client.post(url).json()["duplicate"])
        item = self.client.get(self.url).json()
        self.assertEqual(len(item["finals"]), 3)
        self.assertEqual(item["latest_run"]["code_change"]["commit"], self.git("rev-parse", "fix/test"))
        self.assertEqual(self.git("rev-parse", "fix/test^"), self.base)
        self.assertEqual(self.git("show", "fix/test:second.txt"), "new")
        self.assertEqual(self.git("branch", "--show-current"), "main")
        self.assertEqual((self.repo / "sample.txt").read_text(), "unsaved")

    def test_tampered_patch_and_branch_race_leave_the_item_in_review(self):
        run = self.deliver()
        proposal = self.propose(run).json()
        url = f"/api/operations/{proposal['id']}/confirm"
        target = self.folder / "runs" / run["id"] / "changes.patch"
        original = target.read_bytes()
        target.write_bytes(b"edited")
        self.assertEqual(self.client.get(f"/api/runs/{run['id']}/patch").json()["code"], "artifact_changed")
        self.assertEqual(self.client.post(url).json()["code"], "artifact_changed")
        target.write_bytes(original)
        self.git("branch", "fix/test")
        self.assertEqual(self.client.post(url).json()["code"], "branch_exists")
        self.assertEqual(self.client.get(self.url).json()["status"], "review")
        self.assertEqual(self.git("rev-parse", "fix/test"), self.base)

    def test_recovery_finishes_only_published_decision(self):
        run = self.deliver()
        proposal = self.propose(run).json()
        publish = project_patch.publish

        def interrupt(*args):
            publish(*args)
            raise OSError("simulated interruption after ref update")

        with patch.object(project_patch, "publish", side_effect=interrupt), self.assertRaises(OSError):
            operations.confirm(self.path, proposal["id"])
        self.assertEqual(self.client.get(self.url).json()["status"], "review")
        operations.recover(self.path)
        operations.recover(self.path)
        item = self.client.get(self.url).json()
        self.assertEqual((item["status"], len(item["verdicts"])), ("done", 1))

    def test_cancel_during_project_preparation_removes_copy_before_launch(self):
        prepare = project_patch.prepare

        def cancel_copy(repo, folder, *args):
            prepare(repo, folder, *args)
            runs.cancel(self.path, folder.name)

        with patch.object(project_patch, "prepare", side_effect=cancel_copy):
            run = self.wait_run(self.start(self.url))
            self.assertEqual(run["state"], "cancelled")
            wait_for(lambda: not (self.folder / "runs" / run["id"] / "project").exists())
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")
        self.assertEqual((self.repo / "sample.txt").read_text(), "unsaved")

    def test_restart_preserves_interrupted_project_edits_for_resume(self):
        self.scenario({"last": {"summary": "请确认", "open_questions": ["继续吗？"]}})
        run_id = self.start(self.url)
        self.assertEqual(self.wait_run(run_id)["state"], "waiting_human")
        folder = self.folder / "runs" / run_id
        wait_for(lambda: not (folder / "project").exists())
        project_patch.prepare(self.repo, folder, self.base)
        (folder / "project" / "sample.txt").write_text("saved progress", encoding="utf-8")
        runs.update_usage(self.path, run_id, workspace_ready=True, process=None)
        with db.connect(self.path) as conn:
            conn.execute("UPDATE runs SET state='running' WHERE id=?", (run_id,))
        runs.recover(self.path)
        runs.recover(self.path)
        self.assertEqual(self.wait_run(run_id)["state"], "interrupted")
        self.assertFalse((folder / "project").exists())
        self.scenario({"resume": self.valid_last()})
        self.client.post(f"/api/runs/{run_id}/resume").raise_for_status()
        self.assertEqual(self.wait_run(run_id)["state"], "succeeded")
        self.assertIn(b"+saved progress", (folder / "changes.patch").read_bytes())
        self.assertEqual((self.repo / "sample.txt").read_text(), "unsaved")

    def test_checkpoint_resumes_with_patch_and_backup_omits_only_workspace(self):
        self.scenario({"last": {"summary": "请确认", "open_questions": ["继续吗？"]},
                       "files": {"project/sample.txt": "in progress"}, "resume": self.valid_last()})
        run_id = self.start(self.url)
        run = self.wait_run(run_id)
        self.assertEqual(run["state"], "waiting_human")
        folder = self.folder / "runs" / run_id
        wait_for(lambda: not (folder / "project").exists())
        project_patch.prepare(self.repo, folder, self.base)
        target = self.folder / "backup"
        db.backup(self.path, target)
        self.assertFalse((target / "runs" / run_id / "project").exists())
        self.assertTrue((target / "runs" / run_id / "changes.patch").is_file())
        seq = run["usage"]["checkpoint"]["seq"]
        self.client.post(f"/api/runs/{run_id}/checkpoints/{seq}", json={"answer": "继续"}).raise_for_status()
        self.assertEqual(self.wait_run(run_id)["state"], "succeeded")
        self.assertIn(b"+in progress", (folder / "changes.patch").read_bytes())
