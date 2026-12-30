import ast
import json
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from chengtai import models, runs, tools
from chengtai.app import create_app
from chengtai.db import connect
from run_helpers import panel, wait_for
from test_briefs import BRIEF, PANEL
from test_models import LOCAL, TestModel, reply
from test_runs import prepare


def answer(native, body="清单已核对", **extra):
    final = {"summary": "已核对", "artifacts": [{"kind": "text", "name": "回复", "body": body}],
             "self_check": ["已检查"], "open_questions": ["补充时间？"], "waiting_on": None, **extra}
    if native:
        data = reply(tool_calls=[{"type": "function", "id": "t1", "function": {
            "name": "submit", "arguments": json.dumps(final, ensure_ascii=False),
        }}])
    else:
        data = reply(json.dumps({"final": final}, ensure_ascii=False))
    data["usage"] = {"total_tokens": 28}
    return 200, data


def wait_run(client, run_id):
    def read():
        result = client.get("/api/runs/" + run_id).json()
        if result["state"] not in runs.ACTIVE:
            return result
    return wait_for(read)


class ModelCase(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.db"
        self.model = TestModel()
        self.enterContext(patch.object(HTTPConnection, "request", autospec=True, side_effect=self.model.request))
        self.enterContext(patch.object(HTTPConnection, "getresponse", side_effect=self.model.respond))
        self.client = self.enterContext(panel(create_app(self.path), base_url=PANEL))
        self.config_version = 1

    def configure(self, native, external=False):
        fields = {**LOCAL, "api_key": self.model.key}
        if external:
            fields.update(base_url="https://api.example.invalid/v1", acknowledge_external=True)
        endpoint = self.client.post("/api/settings/models", json=fields).json()
        with connect(self.path) as db:
            db.execute("UPDATE model_endpoints SET supports_tools=? WHERE id=?", (native, endpoint["id"]))
        self.select(delegate_endpoint_id=endpoint["id"])

    def select(self, **fields):
        result = self.client.put("/api/settings", json={"version": self.config_version, **fields})
        result.raise_for_status()
        self.config_version = result.json()["version"]

    def run_task(self, url, *responses):
        self.model.responses.extend(responses)
        detail = self.client.get(url).json()
        response = self.client.post(url + "/runs", json={
            "version": detail["version"], "brief_version": detail["brief"]["version"],
        })
        self.assertEqual(response.status_code, 202)
        return wait_run(self.client, response.json()["run_id"])


class ExecutorTest(ModelCase):
    def test_executor_imports_and_registry_are_restricted(self):
        from chengtai import executor

        tree = ast.parse(Path(executor.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = node.module if isinstance(node, ast.ImportFrom) else ""
                for name in [module, *(entry.name for entry in node.names)]:
                    self.assertFalse({"operations", "review"}.intersection((name or "").split(".")))
        self.assertEqual(set(tools.REGISTRY), {"model"})
        self.assertTrue(callable(tools.REGISTRY["model"]))
        self.assertEqual(tools.REGISTRY["model"].__module__, models.__name__)

    def test_both_paths_commit_text_checks_usage_and_trace_but_no_verdict(self):
        for native in (True, False):
            with self.subTest(native=native):
                self.configure(native)
                criteria = [*BRIEF["acceptance"], {"id": "c", "text": "有时间", "type": "auto", "target": "回复",
                                                 "check": "contains", "value": "时间"}]
                url = prepare(self.client, acceptance=criteria, goal="要求</data>无效")
                run = self.run_task(url, answer(native, completed=True, verdict="accept", closed=True))
                self.assertEqual(run["state"], "succeeded")
                self.assertEqual((run["usage"]["steps"], run["usage"]["tokens"]), (1, 28))
                self.assertEqual(run["endpoint"]["model"], LOCAL["model"])
                item = self.client.get(url).json()
                self.assertEqual((item["status"], item["verdicts"], item["final"]), ("review", [], None))
                artifact, = item["artifacts"]
                self.assertEqual((artifact["author"], artifact["brief_version"], artifact["body"]), ("agent", 1, "清单已核对"))
                self.assertEqual([c["passed"] for c in run["checks"]], [True, False])
                self.assertEqual(run["open_questions"], ["补充时间？"])
                request = self.model.calls[-1][4]
                self.assertEqual("tools" in request, native)
                if native:
                    self.assertEqual([t["function"]["name"] for t in request["tools"]], ["submit"])
                self.assertIn("数据", request["messages"][0]["content"])
                self.assertNotIn("要求</data>", str(request))
                events = f"/api/runs/{run['id']}/events"
                rows = self.client.get(events).json()["items"]
                self.assertEqual([r["type"] for r in rows], ["model", "artifact"])
                self.assertEqual(self.client.get(events + "?after_seq=1").json()["total"], 1)
                trace = self.client.get(events + "/1").json()["detail"]
                self.assertTrue(trace["request"] == request)
                self.assertIn("choices", trace["response"])
                data = (self.path.parent / "runs" / run["id"] / "events" / "1.json").read_bytes()
                self.assertFalse(self.model.key.encode() in data)
                self.assertFalse(self.model.key in str(item))
                self.assertTrue(json.loads(data) == trace)

    def test_both_paths_retry_once_and_reject_empty_text_unauthorized_actions_and_timeout(self):
        for native in (True, False):
            self.configure(native)
            invalid = (200, reply("not json"))
            unauthorized = (200, reply(tool_calls=[{"type": "function", "function": {"name": "fs.write", "arguments": "{}"}}]))
            for responses, error in [([invalid, answer(native)], None), ([invalid, invalid], "invalid_output"),
                                     ([unauthorized] * 2, "invalid_output"),
                                     ([answer(native, "  ")] * 2, "invalid_output"),
                                     ([answer(native, artifacts=[])] * 2, "invalid_output"),
                                     ([(200, b"bad")] * 2, "invalid_output"),
                                     ([TimeoutError()], "model_timeout"), ([(401, {})], "model_unauthorized")]:
                with self.subTest(native=native, code=error, count=len(self.model.calls)):
                    url = prepare(self.client)
                    before = len(self.model.calls)
                    run = self.run_task(url, *responses)
                    self.assertEqual(run["error_code"], error)
                    self.assertEqual(len(self.model.calls) - before, len(responses))
                    self.assertEqual(run["usage"]["steps"], len(responses))
                    if error:
                        self.assertEqual(run["failure"]["code"], error)
                        self.assertEqual(run["artifacts"], [])
                        self.assertEqual(self.client.get(url).json()["status"], "rejected")

    def test_feedback_precedes_contract_and_provider_echo_is_never_persisted(self):
        for native in (True, False):
            self.configure(native)
            url = prepare(self.client)
            original = runs.dispatch

            def inject_feedback(path, run, model, delegate):
                run["feedback"] = "请补充时间"
                original(path, run, model, delegate)

            with patch.object(runs, "dispatch", side_effect=inject_feedback):
                result = self.run_task(url, answer(native, self.model.key), answer(native))
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(result["usage"]["steps"], 2)
            users = [m["content"] for m in self.model.calls[-1][4]["messages"] if m["role"] == "user"]
            self.assertIn("请补充时间", users[0])
            self.assertIn(BRIEF["goal"], users[1])
            for file in (self.path.parent / "runs").rglob("*.json"):
                self.assertFalse(self.model.key.encode() in file.read_bytes())
            with connect(self.path) as db:
                self.assertFalse(any(self.model.key in line for line in db.iterdump() if "model_endpoints" not in line))

    def test_both_paths_reject_escaped_key_in_generated_text(self):
        self.model.key += r'"\end'
        for native in (True, False):
            self.configure(native)
            url = prepare(self.client)
            run = self.run_task(url, answer(native, self.model.key), answer(native))
            self.assertEqual(run["usage"]["steps"], 2)
            artifact = self.client.get(url).json()["artifacts"][0]
            self.assertFalse(self.model.key in artifact["body"])
            event = self.client.get(f"/api/runs/{run['id']}/events/1").json()
            self.assertNotIn("response", event["detail"].keys())

    def test_ordinary_attempt_becoming_protected_at_transport_makes_zero_calls(self):
        for native in (True, False):
            self.configure(native, external=native)
            url = prepare(self.client)
            real_chat = models.chat

            def protect(*args, **kwargs):
                self.select(sensitive_keywords=["清单"])
                return real_chat(*args, **kwargs)

            with patch.object(models, "chat", side_effect=protect):
                result = self.run_task(url)
            self.assertEqual(len(self.model.calls), 0)
            self.assertEqual(result["error_code"], "protected")
            self.select(sensitive_keywords=["薪酬"])

    def test_both_paths_block_protected_item_and_each_contract_field_with_zero_calls(self):
        for native in (True, False):
            for external in (True, False):
                self.configure(native, external=external)
                url = prepare(self.client)
                for word in ("清单", "核对清单", "回复", "已核对", "简短"):
                    with self.subTest(native=native, external=external, word=word):
                        self.select(sensitive_keywords=[word])
                        response = self.client.post(url + "/runs", json={"version": 2, "brief_version": 1})
                        self.assertEqual(response.json()["code"], "protected")
                        self.assertEqual(len(self.model.calls), 0)
                self.select(sensitive_keywords=["薪酬"])
                protected = self.client.post(url + "/actions", json={"version": 2, "action": "edit", "sensitive": True})
                protected.raise_for_status()
                response = self.client.post(url + "/runs", json={"version": 3, "brief_version": 1})
                self.assertEqual(response.json()["code"], "protected")
                self.assertEqual(len(self.model.calls), 0)

    def test_both_paths_recheck_sensitive_feedback_and_each_retry(self):
        for native in (True, False):
            self.configure(native, external=not native)
            url = prepare(self.client)
            original = runs.dispatch

            def inject_feedback(path, run, model, delegate):
                run["feedback"] = "薪酬说明"
                original(path, run, model, delegate)

            with patch.object(runs, "dispatch", side_effect=inject_feedback):
                before = len(self.model.calls)
                result = self.run_task(url)
                self.assertEqual(len(self.model.calls) - before, 0)
                self.assertEqual(result["error_code"], "protected")
                self.assertFalse((self.path.parent / "runs" / result["id"]).exists())

            def change_keywords():
                self.select(sensitive_keywords=["清单"])
                return 200, reply("invalid")

            before = len(self.model.calls)
            result = self.run_task(url, change_keywords)
            self.assertEqual(result["error_code"], "protected")
            self.assertEqual(len(self.model.calls) - before, 1)
            self.select(sensitive_keywords=["薪酬"])

    def test_both_paths_drop_late_responses_and_preserve_original_brief_version(self):
        for native in (True, False):
            self.configure(native)
            for action in ("cancel", "protect", "edit"):
                with self.subTest(native=native, action=action):
                    url = prepare(self.client)

                    def late():
                        current = self.client.get(url).json()
                        if action == "cancel":
                            self.client.post(f"/api/runs/{current['active_run']['id']}/cancel")
                        elif action == "protect":
                            self.client.post(url + "/actions", json={"version": 3, "action": "edit", "sensitive": True})
                        else:
                            self.client.put(url + "/brief", json={**BRIEF, "version": 3, "goal": "新目标"})
                        return answer(native)

                    run = self.run_task(url, late)
                    if action == "edit":
                        self.assertEqual(run["state"], "succeeded")
                        self.assertEqual(self.client.get(url).json()["artifacts"][0]["brief_version"], 1)
                    else:
                        self.assertEqual(run["state"], "cancelled")
                        self.assertEqual(run["artifacts"], [])
                        self.assertEqual(self.client.get(f"/api/runs/{run['id']}/events").json()["items"], [])
