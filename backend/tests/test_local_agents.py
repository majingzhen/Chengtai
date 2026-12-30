from pathlib import Path
from unittest.mock import patch

from chengtai import agent_cli, agent_opencode, agent_workbuddy
from chengtai.app import create_app
from run_helpers import panel
from test_agent_codex import AgentCase
from test_briefs import BRIEF, create_task


FAKE = Path(__file__).with_name("fake_local_agent.py")
AGENTS = ("workbuddy", "claude", "opencode")


class LocalAgentsTest(AgentCase):
    def enable_agent(self, client):
        self.enterContext(patch.object(agent_cli, "detect", return_value=None))
        self.scenario({})

    def configure(self, name, enabled=True, acknowledge=True):
        url = "/api/settings/agents/" + name
        current = self.client.get(url).json()
        return self.client.put(url, json={"path": str(FAKE), "enabled": enabled,
                                          "acknowledge_risk": acknowledge, "version": current["version"]})

    def test_settings_versions_acknowledgement_and_availability_are_independent(self):
        all_agents = self.client.get("/api/settings/agents").json()
        self.assertEqual([a["name"] for a in all_agents], ["codex", *AGENTS])
        self.assertFalse(any(a["enabled"] or a["acknowledged"] for a in all_agents))
        self.assertEqual(self.client.get("/api/settings/agents/other").status_code, 404)
        self.configure("workbuddy").raise_for_status()
        self.assertEqual(self.configure("claude", acknowledge=False).json()["code"], "agent_unacknowledged")
        saved = self.configure("claude").json()
        self.assertEqual(saved["version"], 2)
        self.configure("workbuddy", False).raise_for_status()
        with panel(create_app(self.path)) as client:
            self.assertEqual(client.get("/api/settings/agents/claude").json(), saved)
            self.assertEqual(client.get("/api/settings/agents/opencode").json()["version"], 1)
        url = create_task(self.client)
        self.assertEqual(self.client.get(url).json()["enabled_agents"], ["claude"])
        for permissions in (["agent.workbuddy"], ["agent.claude", "agent.opencode"], ["agent.unknown"]):
            bad = self.client.put(url + "/brief", json={**BRIEF, "version": 1, "permissions": permissions})
            self.assertEqual(bad.json()["code"], "permission_unavailable")

    def test_probe_checks_json_errors_even_when_exit_is_zero(self):
        for name in AGENTS:
            with self.subTest(name=name):
                self.configure(name, enabled=False).raise_for_status()
                url = f"/api/settings/agents/{name}/test"
                self.scenario({})
                self.assertTrue(self.client.post(url).json()["available"])
                self.scenario({"failed": True})
                probe = self.client.post(url).json()
                self.assertFalse(probe["available"])
                self.assertEqual(probe["failure"]["code"], "agent_login_required")

    def test_file_delivery_checkpoint_and_resume_follow_the_original_agent(self):
        source = self.folder / "输入.txt"
        source.write_text("示例", encoding="utf-8")
        for name in AGENTS:
            with self.subTest(name=name):
                self.configure(name).raise_for_status()
                self.scenario({"last": {"summary": "提问", "open_questions": ["确认吗？"]},
                               "resume": {**self.valid_last(), "envelope": name == "workbuddy"}})
                url, _ = self.make_task(agent=name, inputs=[{"kind": "file", "path": str(source)}])
                run_id = self.start(url)
                waiting = self.wait_run(run_id)
                self.assertEqual((waiting["agent"], waiting["state"], waiting["endpoint"]), (name, "waiting_human", None))
                seq = waiting["usage"]["checkpoint"]["seq"]
                checkpoint = f"/api/runs/{run_id}/checkpoints/{seq}"
                self.configure(name, False).raise_for_status()
                refused = self.client.post(checkpoint, json={"answer": "确认"})
                self.assertEqual(refused.json()["code"], "agent_unconfigured")
                self.configure(name).raise_for_status()
                self.client.post(checkpoint, json={"answer": "确认继续"}).raise_for_status()
                done = self.wait_run(run_id, ("succeeded", "failed"))
                self.assertEqual((done["state"], done["attempt"], done["agent"]), ("succeeded", 1, name))
                self.assertEqual((done["usage"]["steps"], done["usage"]["tokens"]), (2, 14))
                self.assertEqual([x["passed"] for x in done["checks"]], [True, True])
                self.assertEqual([x["kind"] for x in done["artifacts"]], ["text", "file"])
                first, last = self.calls()[-2:]
                self.assertIn("inputs/files/输入.txt", first["stdin"])
                self.assertIn("确认继续", last["stdin"])
                self.assertIn(waiting["usage"]["session_id"], last["argv"])
                self.assertEqual(first["cwd"], last["cwd"])
                self.assertEqual(last["env"], {})
                self.assertEqual(self.client.get(url).json()["status"], "review")
                changed = self.client.put(url + "/brief", json={**BRIEF, "version": self.client.get(url).json()["version"]})
                changed.raise_for_status()
                self.assertEqual(self.client.get(url).json()["latest_run"]["agent"], name)

    def test_disabled_protected_and_over_budget_runs_never_deliver(self):
        self.configure("claude").raise_for_status()
        self.configure("opencode").raise_for_status()
        url, saved = self.make_task(agent="opencode")
        self.configure("opencode", False).raise_for_status()
        response = self.client.post(url + "/runs", json={"version": saved["version"], "brief_version": 1})
        self.assertEqual(response.json()["code"], "agent_unconfigured")
        source = self.folder / "输入.txt"
        source.write_text("薪酬", encoding="utf-8")
        url, _ = self.make_task(agent="claude", inputs=[{"kind": "file", "path": str(source)}])
        self.client.put("/api/settings", json={"version": 1, "sensitive_keywords": ["薪酬"]}).raise_for_status()
        self.assertEqual(self.wait_run(self.start(url))["error_code"], "protected")
        self.assertEqual(self.calls(), [])
        for name in AGENTS:
            self.configure(name).raise_for_status()
            self.scenario(self.valid_last())
            url, _ = self.make_task(agent=name, constraints={"max_tokens": 6})
            run = self.wait_run(self.start(url))
            self.assertEqual((run["error_code"], run["artifacts"]), ("budget_exceeded", []))

    def test_partial_result_without_a_completion_event_is_not_submitted(self):
        for name in AGENTS:
            with self.subTest(name=name):
                self.configure(name).raise_for_status()
                self.scenario({**self.valid_last(), "envelope": True, "interrupted": True})
                url, _ = self.make_task(agent=name)
                run = self.wait_run(self.start(url))
                self.assertEqual((run["error_code"], run["artifacts"]), ("agent_failed", []))

    def test_cli_versions_and_discovery(self):
        self.assertNotIn("--standalone", agent_opencode.arguments(None, "1.8.0"))
        self.assertIn("--standalone", agent_opencode.arguments(None, "opencode v2.5.1"))
        for version in ("5.9.2", "5.13.2", ".5.13.2.stub"):
            (self.folder / "versions" / version).mkdir(parents=True)
        newest = next(agent_workbuddy._bundles(self.folder))
        self.assertIn("5.13.2", newest.parts)
        self.assertEqual(newest.name, "codebuddy-lite-wb.mjs")
        self.assertFalse(agent_cli.valid_session("--continue"))
