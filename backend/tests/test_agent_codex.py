import ast
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai import agent_claude, agent_cli, agent_codex, agent_opencode, agent_workbuddy, briefs, executor, local_agent, runs
from chengtai.app import create_app
from chengtai.db import connect
from run_helpers import panel, wait_for
from test_briefs import PANEL, create_task

FAKE_CODEX = Path(__file__).with_name("fake_codex.py")
TEXT_ACCEPTANCE = [
    {"id": "a", "type": "manual", "text": "逐项核对"},
    {"id": "b", "type": "auto", "text": "不超过 50 字", "check": "max_chars", "target": "回复", "value": 50},
]
FILE_ACCEPTANCE = [
    {"id": "a", "type": "manual", "text": "逐项核对"},
    {"id": "b", "type": "auto", "text": "回复不超过 50 字", "check": "max_chars", "target": "回复", "value": 50},
    {"id": "c", "type": "auto", "text": "核对表非空", "check": "file_nonempty", "target": "核对表.md"},
]
DELIVERABLES = [{"kind": "text", "name": "回复"}, {"kind": "file", "name": "核对表.md"}]


class AgentCase(TestCase):
    app_running = True

    def enable_agent(self, client):
        agent = client.get("/api/settings/agents/codex").json()
        self.assertEqual(client.put("/api/settings/agents/codex", json={
            "path": str(FAKE_CODEX), "enabled": True, "acknowledge_risk": True, "version": agent["version"],
        }).status_code, 200)

    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.folder = Path(self.enterContext(TemporaryDirectory(ignore_cleanup_errors=True)))
        self.path = self.folder / "agent.db"
        self.log = self.folder / "fake.log"
        self.scenario_path = self.folder / "scenario.json"
        self.enterContext(patch.dict("os.environ", FAKE_CODEX_LOG=str(self.log), FAKE_CODEX_SCENARIO=str(self.scenario_path)))
        self.client = None
        if self.app_running:
            self.client = self.enterContext(panel(create_app(self.path), base_url=PANEL))
            self.enable_agent(self.client)
        else:
            with panel(create_app(self.path), base_url=PANEL) as client:
                self.enable_agent(client)

    def scenario(self, data):
        self.scenario_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def make_task(self, deliverables=None, acceptance=None, inputs=None, goal="核对上线清单",
                  constraints=None, title="清单", client=None, agent="codex"):
        client = client or self.client
        body = {"id": str(uuid4()), "kind": "task", "title": title}
        response = client.post("/api/items", json=body)
        response.raise_for_status()
        item_id = response.json()["id"]
        url = "/api/items/" + item_id
        brief = {
            "goal": goal, "inputs": inputs or [], "deliverables": deliverables or DELIVERABLES,
            "acceptance": acceptance or FILE_ACCEPTANCE, "permissions": [f"agent.{agent}"],
            "constraints": constraints or {},
        }
        saved = client.put(url + "/brief", json={**brief, "version": 1})
        self.assertEqual(saved.status_code, 200, saved.text)
        return url, saved.json()

    def start(self, url, brief_version=1):
        detail = self.client.get(url).json()
        response = self.client.post(url + "/runs", json={"version": detail["version"], "brief_version": brief_version})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["run_id"]

    def wait_run(self, run_id, states=("succeeded", "failed", "cancelled", "interrupted", "waiting_human")):
        return wait_for(lambda: (lambda r: r if r["state"] in states else None)(
            self.client.get("/api/runs/" + run_id).json()))

    def valid_last(self, text="已核对，清单无误。", file_content="| 项 | 结论 |\n| 回滚 | 已确认 |\n"):
        return {
            "summary": "已核对清单", "files": {"回复.txt": text, "核对表.md": file_content},
            "last": {"summary": "已核对完成", "artifacts": [
                {"name": "回复", "path": "回复.txt"}, {"name": "核对表.md", "path": "核对表.md"}],
                "self_check": ["已核对"], "open_questions": [], "waiting_on": None},
        }


class AgentRunTest(AgentCase):
    def test_workspace_events_deliverables_checks_and_usage(self):
        input_file = self.folder / "上线清单v2.md"
        input_file.write_text("原始清单内容", encoding="utf-8")
        receipt = self.client.post("/api/messages/manual", json={
            "submission_id": str(uuid4()), "content": "请核对上线清单"}).json()
        message = "/api/messages/" + receipt["id"]
        self.client.post(message + "/classify", json={"version": 1, "category": "action", "as_task": True})
        url = "/api/items/" + self.client.get(message).json()["item"]["id"]
        saved = self.client.put(url + "/brief", json={
            "version": self.client.get(url).json()["version"], "goal": "核对上线清单",
            "inputs": [{"kind": "message", "id": receipt["id"]}, {"kind": "file", "path": str(input_file)}],
            "deliverables": DELIVERABLES, "acceptance": FILE_ACCEPTANCE,
            "permissions": ["agent.codex"], "constraints": {"max_steps": 5},
        })
        saved.raise_for_status()
        data = self.valid_last()
        data["commands"] = [
            {"command": "Get-Content inputs/上线清单v2.md", "output": "原始清单内容", "exit_code": 0},
            {"command": "python check.py > 核对表.md", "output": "done", "exit_code": 0},
        ]
        data["messages"] = ["清单已逐项核对。"]
        data["reasoning"] = ["先读取输入文件"]
        data["usage"] = {"input_tokens": 100, "cached_input_tokens": 20, "output_tokens": 25}
        self.scenario(data)
        self.enterContext(patch.dict(os.environ, CHENGTAI_SECRET="不应传给子进程"))
        run_id = self.start(url)
        run = self.wait_run(run_id)
        self.assertEqual(run["state"], "succeeded", run)
        self.assertEqual(run["usage"]["session_id"], "fake-session-1")
        self.assertEqual((run["usage"]["steps"], run["usage"]["tokens"]), (2, 125))
        self.assertFalse(run["usage"]["estimated"])
        self.assertGreater(run["usage"]["seconds"], 0)
        item = self.client.get(url).json()
        self.assertEqual(item["status"], "review")
        artifacts = item["artifacts"]
        self.assertEqual([(a["name"], a["kind"]) for a in artifacts],
                         [("回复", "text"), ("核对表.md", "file")])
        text_artifact, file_artifact = artifacts
        self.assertEqual(text_artifact["body"], "已核对，清单无误。")
        self.assertEqual(text_artifact["sha256"], hashlib.sha256("已核对，清单无误。".encode()).hexdigest())
        self.assertEqual(file_artifact["path"], "核对表.md")
        self.assertIsNone(file_artifact["body"])
        self.assertEqual(file_artifact["sha256"], hashlib.sha256(
            "| 项 | 结论 |\n| 回滚 | 已确认 |\n".encode()).hexdigest())
        self.assertEqual([c["passed"] for c in run["checks"]], [True, True])
        run_dir = self.path.parent / "runs" / run_id
        self.assertEqual((run_dir / "brief.md").read_text(encoding="utf-8").count("核对上线清单"), 1)
        self.assertTrue((run_dir / "inputs" / "message-1.txt").is_file())
        self.assertEqual((run_dir / "inputs" / "message-1.txt").read_text(encoding="utf-8"), "请核对上线清单")
        self.assertEqual((run_dir / "inputs" / "files" / "上线清单v2.md").read_text(encoding="utf-8"), "原始清单内容")
        schema = json.loads((run_dir / "schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["required"], ["summary", "artifacts", "open_questions", "self_check", "waiting_on"])
        self.assertTrue((run_dir / "核对表.md").is_file())
        events = self.client.get(f"/api/runs/{run_id}/events?limit=100").json()["items"]
        self.assertEqual([e["type"] for e in events],
                         ["note", "tool_call", "tool_result", "tool_call", "tool_result", "model", "artifact"])
        tool_call = events[1]
        self.assertEqual(tool_call["payload"]["command"], "Get-Content inputs/上线清单v2.md")
        detail = self.client.get(f"/api/runs/{run_id}/events/{tool_call['seq']}").json()["detail"]
        self.assertEqual(detail["command"], "Get-Content inputs/上线清单v2.md")
        result_detail = self.client.get(f"/api/runs/{run_id}/events/{events[2]['seq']}").json()["detail"]
        self.assertEqual((result_detail["exit_code"], result_detail["output"]), (0, "原始清单内容"))
        self.assertEqual(events[2]["payload"]["output_summary"], "原始清单内容")
        for event in events:
            if event["ref"]:
                self.assertTrue((run_dir / "events" / f"{event['seq']}.json").is_file())
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call["argv"], [
            "exec", "--json", "--skip-git-repo-check", "-s", "workspace-write",
            "-C", str(run_dir.resolve()), "--output-schema", "schema.json", "-o", "last.json", "-",
        ])
        self.assertEqual(Path(call["cwd"]), run_dir.resolve())
        self.assertIn("核对上线清单", call["stdin"])
        brief_text = (run_dir / "brief.md").read_text(encoding="utf-8")
        self.assertIn("核对上线清单", brief_text)
        self.assertIn("inputs/message-1.txt", brief_text)
        self.assertIn("inputs/files/上线清单v2.md", brief_text)
        self.assertEqual(call["env"], {})
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0], 0)

    def test_feedback_comes_first_and_previous_file_is_copied_on_retry(self):
        data = self.valid_last()
        self.scenario(data)
        url, saved = self.make_task()
        first = self.wait_run(self.start(url))
        self.assertEqual(first["state"], "succeeded")
        item = self.client.get(url).json()
        # 打回后重做：新的运行与新的目录，上一轮文件复制到 previous/。
        saved = self.client.put(url + "/brief", json={
            "version": item["version"], "goal": "核对上线清单", "inputs": [],
            "deliverables": DELIVERABLES, "acceptance": FILE_ACCEPTANCE,
            "permissions": ["agent.codex"], "constraints": {},
        })
        saved.raise_for_status()
        # 直接构造打回原因：通过打回提案或者写 verdict 太绕，改用 runs 层面注入 feedback 验证顺序。
        from chengtai import runs as runs_module
        original = runs_module.dispatch

        def inject_feedback(path, run, model, delegate):
            run["feedback"] = "请补充回滚项"
            original(path, run, model, delegate)

        with patch.object(runs_module, "dispatch", side_effect=inject_feedback):
            second = self.wait_run(self.start(url, saved.json()["brief_version"]))
        self.assertEqual(second["state"], "succeeded", second)
        self.assertEqual(second["attempt"], 2)
        second_dir = self.path.parent / "runs" / second["id"]
        brief_text = (second_dir / "brief.md").read_text(encoding="utf-8")
        self.assertLess(brief_text.index("请补充回滚项"), brief_text.index("## 目标"))
        self.assertTrue((second_dir / "previous" / "核对表.md").is_file())
        self.assertEqual((second_dir / "previous" / "核对表.md").read_text(encoding="utf-8"),
                         "| 项 | 结论 |\n| 回滚 | 已确认 |\n")

    def test_sensitive_recheck_before_start_launches_zero_processes(self):
        # 提交后、启动前文件内容被改成涉密；提交接口拦不住内容变化，适配器启动前必须复查。
        source = self.folder / "资料.txt"
        source.write_text("普通内容", encoding="utf-8")
        self.scenario(self.valid_last())
        url, _ = self.make_task(goal="整理资料", title="资料", inputs=[{"kind": "file", "path": str(source)}])
        source.write_text("里面写着机密账号", encoding="utf-8")
        current = self.client.get("/api/settings").json()
        saved = self.client.put("/api/settings", json={
            "version": current["version"], "sensitive_keywords": ["机密"]})
        self.assertEqual(saved.status_code, 200, saved.text)
        run_id = self.start(url)
        run = self.wait_run(run_id)
        self.assertEqual((run["state"], run["error_code"]), ("failed", "protected"))
        self.assertEqual(run["failure"]["code"], "protected")
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.path.parent / "runs" / run_id).exists())
        self.assertEqual(self.client.get(url).json()["status"], "rejected")

    def test_sensitive_brief_is_rejected_at_submit(self):
        url, _ = self.make_task(goal="核对机密清单", title="资料")
        current = self.client.get("/api/settings").json()
        self.client.put("/api/settings", json={"version": current["version"], "sensitive_keywords": ["机密"]})
        detail = self.client.get(url).json()
        response = self.client.post(url + "/runs", json={
            "version": detail["version"], "brief_version": detail["brief"]["version"]})
        self.assertEqual((response.status_code, response.json()["code"]), (403, "protected"))
        self.assertEqual(self.calls(), [])

    def test_sensitive_input_message_and_file_contents_also_block_start(self):
        secret_file = self.folder / "内部资料.txt"
        secret_file.write_text("这里提到机密明细", encoding="utf-8")
        self.scenario(self.valid_last())
        url, _ = self.make_task(goal="整理资料", inputs=[{"kind": "file", "path": str(secret_file)}], title="资料")
        # 保存时允许（尚未设置敏感词），启动前加入敏感词后复查命中。
        self.client.put("/api/settings", json={"version": 1, "sensitive_keywords": ["机密"]})
        run = self.wait_run(self.start(url))
        self.assertEqual((run["state"], run["error_code"]), ("failed", "protected"))
        self.assertEqual(self.calls(), [])

    def test_out_of_workspace_artifacts_are_denied(self):
        outside = self.folder / "外部结果.txt"
        outside.write_text("目录外的文件", encoding="utf-8")
        outside_dir = self.folder / "外部目录"
        outside_dir.mkdir()
        (outside_dir / "外部结果.txt").write_text("目录外的文件", encoding="utf-8")
        cases = [
            ("absolute", str(outside), None),
            ("parent", "../../外部结果.txt", None),
            ("symlink", "链接目录/外部结果.txt", {"链接目录": {"symlink": str(outside_dir)}}),
        ]
        for name, path, files in cases:
            with self.subTest(name=name):
                scenario = self.valid_last()
                scenario["last"]["artifacts"] = [{"name": "回复", "path": path}, {"name": "核对表.md", "path": "核对表.md"}]
                if files:
                    scenario["files"] = {**scenario["files"], **files}
                self.scenario(scenario)
                url, _ = self.make_task()
                run = self.wait_run(self.start(url))
                self.assertEqual((run["state"], run["error_code"]), ("failed", "invalid_output"))
                self.assertEqual(run["artifacts"], [])
                events = self.client.get(f"/api/runs/{run['id']}/events?limit=100").json()["items"]
                denied = [e for e in events if e["type"] == "denied"]
                self.assertTrue(denied, events)
                self.assertIn("不在运行目录内", denied[0]["payload"]["message"])

    def test_new_deliverable_path_within_workspace_but_missing_file_is_denied(self):
        scenario = self.valid_last()
        scenario["last"]["artifacts"] = [{"name": "回复", "path": "不存在.txt"}, {"name": "核对表.md", "path": "核对表.md"}]
        self.scenario(scenario)
        url, _ = self.make_task()
        run = self.wait_run(self.start(url))
        self.assertEqual(run["error_code"], "invalid_output")
        events = self.client.get(f"/api/runs/{run['id']}/events?limit=100").json()["items"]
        denied = [e for e in events if e["type"] == "denied"]
        self.assertIn("不存在", denied[0]["payload"]["message"])

    def test_command_mentioning_panel_address_adds_denied_reminder(self):
        scenario = self.valid_last()
        scenario["commands"] = [{"command": "curl http://127.0.0.1:8000/api/settings", "output": "401", "exit_code": 1}]
        self.scenario(scenario)
        url, _ = self.make_task()
        run = self.wait_run(self.start(url))
        self.assertEqual(run["state"], "succeeded")
        events = self.client.get(f"/api/runs/{run['id']}/events?limit=100").json()["items"]
        reminder = [e for e in events if e["type"] == "denied" and "澄台" in e["payload"]["message"]]
        self.assertEqual(len(reminder), 1)
        self.assertEqual(run["panel_warning_seq"], reminder[0]["seq"])
        self.assertEqual(run["last_event_seq"], events[-1]["seq"])
        self.assertEqual(reminder[0]["payload"]["message"], "这次运行访问了澄台自身的接口")
        self.assertEqual(reminder[0]["payload"]["summary"], "访问了澄台自身的接口")

    def test_panel_address_check_follows_configured_port(self):
        def mentions(command):
            return local_agent.command_mentions_panel(self.path, "run", {"type": "command_execution", "command": command})

        with patch.dict("os.environ", CHENGTAI_PORT="8123"):
            for host in ("127.0.0.1", "LOCALHOST", "0.0.0.0", "[::1]", "127.1", "127.0.0.2"):
                self.assertTrue(mentions(f"curl http://{host}:8123/api/settings"), host)
            for other in ("127.0.0.1:8000", "127.0.0.1:81234", "example.com:8123"):
                self.assertFalse(mentions(f"curl http://{other}/"), other)

    def test_nonzero_exit_missing_or_invalid_last_json_give_distinct_error_codes(self):
        for scenario, code in [
            ({"exit_code": 3, "last": {"summary": "x", "artifacts": [], "open_questions": [], "self_check": [], "waiting_on": None}}, "agent_failed"),
            ({"exit_code": 0}, "invalid_output"),
            ({"exit_code": 0, "last": "not json"}, "invalid_output"),
            ({"exit_code": 0, "last": {"artifacts": []}}, "invalid_output"),
            ({"exit_code": 0, "last": {"summary": "x", "artifacts": [{"name": "回复", "path": 5}], "open_questions": [], "self_check": [], "waiting_on": None}}, "invalid_output"),
        ]:
            with self.subTest(code=code):
                self.scenario(scenario)
                url, _ = self.make_task()
                run = self.wait_run(self.start(url))
                self.assertEqual((run["state"], run["error_code"]), ("failed", code))
                self.assertEqual(run["failure"]["code"], code)

    def test_windows_workspace_failure_explains_missing_outputs_but_allows_recovery(self):
        error = {"command": "pwd", "exit_code": 1, "output": "app runtime provisioning service is unavailable"}
        for result in ({"exit_code": 1}, {}, {"last": {"summary": "无法写入", "artifacts": []}}, self.valid_last()):
            self.scenario({**result, "commands": [error]})
            url, _ = self.make_task()
            run = self.wait_run(self.start(url))
            if "files" in result:
                self.assertEqual(run["state"], "succeeded")
            else:
                self.assertEqual(run["error_code"], "agent_workspace_unavailable")

    def test_forged_completion_fields_are_ignored(self):
        scenario = self.valid_last()
        scenario["last"].update({"completed": True, "verdict": "accept", "accept": True, "closed": True})
        self.scenario(scenario)
        url, _ = self.make_task()
        run = self.wait_run(self.start(url))
        self.assertEqual(run["state"], "succeeded")
        item = self.client.get(url).json()
        self.assertEqual((item["status"], item["verdicts"], item["final"]), ("review", [], None))
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM operations").fetchone()[0], 0)

    def test_imports_and_registry_stay_restricted(self):
        for module in (executor, local_agent, agent_cli, agent_codex, agent_claude, agent_workbuddy, agent_opencode):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    name = node.module if isinstance(node, ast.ImportFrom) else ""
                    for entry in [name, *(item.name for item in node.names)]:
                        self.assertFalse({"operations", "review"}.intersection((entry or "").split(".")))
        self.assertEqual(set(local_agent.__dict__) & {"operations", "review"}, set())
