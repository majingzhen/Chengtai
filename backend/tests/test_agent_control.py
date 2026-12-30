import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from chengtai import executor, local_agent, runs, settings
from chengtai.app import create_app
from chengtai.db import connect
from run_helpers import panel, wait_for
from test_agent_codex import FAKE_CODEX, AgentCase, FILE_ACCEPTANCE, DELIVERABLES


def run_wait(case, run_id, states, timeout=15):
    until = time.monotonic() + timeout
    last = None
    while time.monotonic() < until:
        last = case.client.get("/api/runs/" + run_id).json()
        if last["state"] in states:
            return last
        time.sleep(0.02)
    raise AssertionError(f"等待运行进入 {states} 超时：{last}")


def dead(pid):
    return local_agent._creation_time(pid) is None


def wait_dead(pid, timeout=20):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if dead(pid):
            return True
        time.sleep(0.05)
    return False


class ControlCase(AgentCase):
    def setUp(self):
        super().setUp()
        self.child_file = self.folder / "child.pid"
        self.enterContext(patch.dict(os.environ, FAKE_CODEX_CHILD_PID=str(self.child_file)))

    def child_pid(self):
        return int(wait_for(lambda: self.child_file.read_text(encoding="utf-8").strip()
                            if self.child_file.exists() and self.child_file.read_text(encoding="utf-8").strip()
                            else None))

    def process(self, run_id):
        with connect(self.path) as db:
            db.execute("BEGIN")
            usage = json.loads(db.execute("SELECT usage FROM runs WHERE id=?", (run_id,)).fetchone()["usage"])
        return usage.get("process") or {}

    def child_alive_file(self):
        return self.child_file.exists() and self.child_file.read_text(encoding="utf-8").strip() != ""


class BudgetTest(ControlCase):
    def test_steps_over_budget_kills_process_tree(self):
        scenario = self.valid_last()
        scenario.update({
            "spawn_child": True, "sleep_after": 30,
            "commands": [
                {"command": "echo one", "output": "one", "exit_code": 0},
                {"command": "echo two", "output": "two", "exit_code": 0},
            ],
        })
        self.scenario(scenario)
        url, _ = self.make_task(constraints={"max_steps": 1})
        run_id = self.start(url)
        run = run_wait(self, run_id, ("failed", "succeeded", "cancelled"))
        self.assertEqual((run["state"], run["error_code"]), ("failed", "budget_exceeded"))
        self.assertEqual(run["failure"]["code"], "budget_exceeded")
        child = self.child_pid()
        process = self.process(run_id)
        self.assertTrue(wait_dead(child), "子进程应随进程树一起终止")
        self.assertTrue(wait_dead(process["pid"]), "假程序进程应已终止")
        self.assertTrue((self.path.parent / "runs" / run_id / "last.json").exists(), "运行目录里已有文件保留")
        self.assertEqual(self.client.get(url).json()["status"], "rejected")

    def test_minutes_over_budget_kills_process_tree(self):
        scenario = self.valid_last()
        scenario.update({"spawn_child": True, "sleep_before": 30})
        self.scenario(scenario)
        url, _ = self.make_task(constraints={"max_minutes": 1})
        clock = {"now": 0.0}
        with patch.object(local_agent, "monotonic", lambda: clock["now"]):
            run_id = self.start(url)
            child = self.child_pid()
            clock["now"] = 1000.0
            run = run_wait(self, run_id, ("failed", "succeeded", "cancelled"))
        self.assertEqual((run["state"], run["error_code"]), ("failed", "budget_exceeded"))
        process = self.process(run_id)
        self.assertTrue(wait_dead(child))
        self.assertTrue(wait_dead(process["pid"]))

    def test_tokens_over_budget_does_not_submit(self):
        scenario = self.valid_last()
        scenario["usage"] = {"input_tokens": 100, "cached_input_tokens": 20, "output_tokens": 25}
        self.scenario(scenario)
        url, _ = self.make_task(constraints={"max_tokens": 10})
        run_id = self.start(url)
        run = run_wait(self, run_id, ("failed", "succeeded"))
        self.assertEqual((run["state"], run["error_code"]), ("failed", "budget_exceeded"))
        self.assertEqual(run["usage"]["tokens"], 125)
        self.assertEqual(run["artifacts"], [])
        events = self.client.get(f"/api/runs/{run_id}/events?limit=100").json()["items"]
        self.assertFalse([event for event in events if event["type"] == "artifact"])
        item = self.client.get(url).json()
        self.assertEqual((item["status"], item["artifacts"]), ("rejected", []))
        self.assertTrue((self.path.parent / "runs" / run_id / "last.json").exists())

    def test_default_has_no_limits(self):
        scenario = self.valid_last()
        scenario["usage"] = {"input_tokens": 90_000_000, "output_tokens": 1}
        scenario["commands"] = [{"command": f"echo {i}", "output": "", "exit_code": 0} for i in range(30)]
        self.scenario(scenario)
        url, _ = self.make_task(constraints={})
        run = run_wait(self, self.start(url), ("failed", "succeeded"))
        self.assertEqual(run["state"], "succeeded", run)
        self.assertEqual(set(run["budget"].values()), {None})
        self.assertEqual((run["usage"]["steps"], run["usage"]["tokens"]), (30, 90_000_001))
        brief = (self.path.parent / "runs" / run["id"] / "brief.md").read_text(encoding="utf-8")
        self.assertNotIn("预算", brief)

    def test_output_chars_over_budget_does_not_submit(self):
        self.scenario(self.valid_last())
        url, _ = self.make_task(constraints={"max_output_chars": 10})
        run_id = self.start(url)
        run = run_wait(self, run_id, ("failed", "succeeded"))
        self.assertEqual((run["state"], run["error_code"]), ("failed", "budget_exceeded"))
        self.assertEqual(run["artifacts"], [])
        events = self.client.get(f"/api/runs/{run_id}/events?limit=100").json()["items"]
        self.assertFalse([event for event in events if event["type"] == "artifact"])
        self.assertEqual(self.client.get(url).json()["status"], "rejected")
        self.assertTrue((self.path.parent / "runs" / run_id / "核对表.md").is_file())


class CancelTest(ControlCase):
    def test_cancel_is_idempotent_discards_late_output_and_writes_summary(self):
        scenario = self.valid_last()
        scenario.update({
            "spawn_child": True,
            "commands": [
                {"command": "echo one", "output": "one", "exit_code": 0},
                {"command": "echo two", "output": "two", "exit_code": 0, "sleep": 5},
            ],
        })
        self.scenario(scenario)
        url, _ = self.make_task()
        run_id = self.start(url)
        child = self.child_pid()
        wait_for(lambda: len(self.client.get(f"/api/runs/{run_id}/events?limit=100").json()["items"]) >= 2)
        result = self.client.post(f"/api/runs/{run_id}/cancel")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["state"], "cancelled")
        again = self.client.post(f"/api/runs/{run_id}/cancel")
        self.assertEqual((again.status_code, again.json().get("state")), (200, "cancelled"), again.text)
        process = self.process(run_id)
        self.assertTrue(wait_dead(child))
        self.assertTrue(wait_dead(process["pid"]))
        time.sleep(0.4)
        run = self.client.get("/api/runs/" + run_id).json()
        self.assertEqual(run["state"], "cancelled")
        events = self.client.get(f"/api/runs/{run_id}/events?limit=100").json()["items"]
        calls = [event for event in events if event["type"] == "tool_call"]
        self.assertEqual([event["payload"]["command"] for event in calls], ["echo one"])
        self.assertFalse([event for event in events if event["type"] == "artifact"])
        self.assertEqual(len(self.calls()), 1)
        item = self.client.get(url).json()
        self.assertEqual(item["status"], "rejected")
        summaries = [a for a in item["artifacts"] if a["kind"] == "summary"]
        self.assertEqual(len(summaries), 1)
        summary = summaries[0]
        self.assertEqual((summary["name"], summary["author"]), ("运行小结", "agent"))
        self.assertIn("运行已取消", summary["body"])
        self.assertIn("echo one", summary["body"])
        self.assertIn("退出码 0", summary["body"])
        elapsed = re.search(r"用时 ([0-9.]+) 秒", summary["body"])
        self.assertIsNotNone(elapsed)
        self.assertGreater(float(elapsed.group(1)), 0, summary["body"])
        # 再次取消不重复写小结。
        self.client.post(f"/api/runs/{run_id}/cancel")
        summaries = [a for a in self.client.get(url).json()["artifacts"] if a["kind"] == "summary"]
        self.assertEqual(len(summaries), 1)

    def test_cancel_waiting_run_writes_summary_without_spawning_again(self):
        self.scenario({"last": {
            "summary": "需要确认", "artifacts": [], "open_questions": ["继续吗？"],
            "self_check": [], "waiting_on": None}})
        url, _ = self.make_task()
        run_id = self.start(url)
        run = run_wait(self, run_id, ("waiting_human",))
        self.assertEqual(run["state"], "waiting_human")
        cancelled = self.client.post(f"/api/runs/{run_id}/cancel").json()
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(len(self.calls()), 1)
        item = self.client.get(url).json()
        summaries = [a for a in item["artifacts"] if a["kind"] == "summary"]
        self.assertEqual(len(summaries), 1)
        self.assertIn("运行已取消", summaries[0]["body"])


class CheckpointTest(ControlCase):
    FIRST = {"last": {
        "summary": "需要确认", "artifacts": [], "open_questions": ["需要确认回滚窗口吗？"],
        "self_check": ["已读清单"], "waiting_on": None}}

    def waiting_run(self, title="清单"):
        self.scenario(self.FIRST)
        url, _ = self.make_task(title=title)
        run_id = self.start(url)
        run = run_wait(self, run_id, ("waiting_human", "failed"))
        self.assertEqual(run["state"], "waiting_human", run)
        return url, run_id, run

    def test_checkpoint_pauses_releases_channel_resumes_same_session_and_rejects_second_answer(self):
        url, run_id, waiting = self.waiting_run("清单一")
        self.assertEqual(waiting["open_questions"], ["需要确认回滚窗口吗？"])
        self.assertEqual(waiting["attempt"], 1)
        self.assertEqual(waiting["usage"]["session_id"], "fake-session-1")
        self.assertEqual(self.client.get(url).json()["status"], "in_progress")
        events = self.client.get(f"/api/runs/{run_id}/events?limit=100").json()["items"]
        checkpoint_events = [event for event in events if event["type"] == "checkpoint"]
        self.assertEqual(len(checkpoint_events), 1)
        seq = checkpoint_events[0]["seq"]
        self.assertEqual(waiting["usage"]["checkpoint"], {"seq": seq, "questions": ["需要确认回滚窗口吗？"]})

        # 等待期间不占着委托通道：另一个事项可以照常跑完。
        self.scenario(self.valid_last())
        other_url, _ = self.make_task(title="清单二")
        other = run_wait(self, self.start(other_url), ("succeeded", "failed"))
        self.assertEqual(other["state"], "succeeded", other)
        self.assertEqual(self.client.get("/api/runs/" + run_id).json()["state"], "waiting_human")

        # 回答其他序号或空回答都不接受。
        bad = self.client.post(f"/api/runs/{run_id}/checkpoints/{seq + 1}", json={"answer": "不对的序号"})
        self.assertEqual((bad.status_code, bad.json()["code"]), (409, "invalid_state"))
        empty = self.client.post(f"/api/runs/{run_id}/checkpoints/{seq}", json={"answer": "   "})
        self.assertEqual((empty.status_code, empty.json()["code"]), (422, "invalid_input"))
        self.assertEqual(self.client.get("/api/runs/" + run_id).json()["state"], "waiting_human")

        seconds_before = self.client.get("/api/runs/" + run_id).json()["usage"]["seconds"]
        time.sleep(0.3)
        self.assertEqual(self.client.get("/api/runs/" + run_id).json()["usage"]["seconds"], seconds_before)

        resumed_scenario = self.valid_last(text="回答后完成，可以按窗口回滚。")
        resumed_scenario["commands"] = [{"command": "echo resumed", "output": "resumed", "exit_code": 0}]
        self.scenario({"resume": resumed_scenario})
        answer = self.client.post(f"/api/runs/{run_id}/checkpoints/{seq}", json={"answer": "可以，窗口 10 分钟"})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual((answer.json()["recorded"], answer.json()["answer"]), (False, "可以，窗口 10 分钟"))
        run = run_wait(self, run_id, ("succeeded", "failed"))
        self.assertEqual(run["state"], "succeeded", run)
        self.assertEqual(run["attempt"], 1)
        self.assertEqual(
            [(a["name"], a["kind"]) for a in run["artifacts"]], [("回复", "text"), ("核对表.md", "file")])
        self.assertEqual([c["passed"] for c in run["checks"]], [True, True])

        calls = self.calls()
        self.assertEqual(len(calls), 3)
        resume_call = calls[-1]
        self.assertEqual(resume_call["argv"][:6], ["exec", "-s", "workspace-write", "-C", resume_call["cwd"], "resume"])
        self.assertEqual(resume_call["argv"][-2:], ["fake-session-1", "-"])
        self.assertEqual(Path(resume_call["cwd"]), (self.path.parent / "runs" / run_id).resolve())
        self.assertIn("可以，窗口 10 分钟", resume_call["stdin"])
        self.assertIn("继续", resume_call["stdin"])
        self.assertNotIn("可以，窗口 10 分钟", " ".join(resume_call["argv"]))
        events = self.client.get(f"/api/runs/{run_id}/events?limit=100").json()["items"]
        self.assertEqual([e["payload"]["command"] for e in events if e["type"] == "tool_call"],
                         ["echo resumed"])
        self.assertEqual(len([e for e in events if e["type"] == "artifact"]), 1)

        # 同一检查点第二次回答不生效：返回已记录的回答，不再启动进程。
        second = self.client.post(f"/api/runs/{run_id}/checkpoints/{seq}", json={"answer": "换一个回答"})
        self.assertEqual(second.status_code, 200)
        self.assertEqual((second.json()["recorded"], second.json()["answer"]), (True, "可以，窗口 10 分钟"))
        self.assertEqual(second.json()["state"], "succeeded")
        time.sleep(0.3)
        self.assertEqual(len(self.calls()), 3)
        self.assertEqual(self.client.get("/api/runs/" + run_id).json()["attempt"], 1)

    def test_answer_with_sensitive_word_fails_without_spawning(self):
        url, run_id, waiting = self.waiting_run()
        seq = waiting["usage"]["checkpoint"]["seq"]
        current = self.client.get("/api/settings").json()
        self.client.put("/api/settings", json={"version": current["version"], "sensitive_keywords": ["机密"]})
        answer = self.client.post(f"/api/runs/{run_id}/checkpoints/{seq}", json={"answer": "这是机密内容"})
        self.assertEqual((answer.status_code, answer.json()["code"]), (403, "protected"))
        run = self.client.get("/api/runs/" + run_id).json()
        self.assertEqual((run["state"], run["error_code"]), ("failed", "protected"))
        self.assertEqual(run["failure"]["code"], "protected")
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.client.get(url).json()["status"], "rejected")


def spawn_tree(child_file):
    code = (
        "import subprocess,sys,time\n"
        "c=subprocess.Popen([sys.executable,'-c','import time; time.sleep(300)'])\n"
        "open(sys.argv[1],'w').write(str(c.pid))\n"
        "time.sleep(300)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", code, str(child_file)])
    return parent, int(wait_for(lambda: child_file.read_text().strip() if child_file.exists() else None))


class RestartTest(ControlCase):
    app_running = False

    def open(self, delegate=None):
        app = create_app(self.path, delegate=delegate) if delegate else create_app(self.path)
        return panel(app, base_url="http://127.0.0.1:8000")

    def test_waiting_human_survives_restart_and_can_be_answered(self):
        self.scenario(CheckpointTest.FIRST)
        with self.open() as client:
            url, _ = self.make_task(title="重启保持", client=client)
            run_id = self.start_in(client, url)
            run = wait_for(lambda: (lambda r: r if r["state"] == "waiting_human" else None)(
                client.get("/api/runs/" + run_id).json()))
            seq = run["usage"]["checkpoint"]["seq"]
        with self.open() as client:
            again = client.get("/api/runs/" + run_id).json()
            self.assertEqual(again["state"], "waiting_human")
            self.assertEqual(again["open_questions"], ["需要确认回滚窗口吗？"])
            self.assertEqual(len(self.calls()), 1)
            self.scenario({"resume": self.valid_last()})
            answer = client.post(f"/api/runs/{run_id}/checkpoints/{seq}", json={"answer": "确认"})
            self.assertEqual(answer.status_code, 200, answer.text)
            done = wait_for(lambda: (lambda r: r if r["state"] in ("succeeded", "failed") else None)(
                client.get("/api/runs/" + run_id).json()))
        self.assertEqual((done["state"], done["attempt"]), ("succeeded", 1))

    def test_resume_rechecks_sensitive_input_before_spawning(self):
        self.scenario(CheckpointTest.FIRST)
        with self.open() as client:
            url, _ = self.make_task(title="续接复查", client=client)
            run_id = self.start_in(client, url)
            run = wait_for(lambda: (lambda r: r if r["state"] == "waiting_human" else None)(
                client.get("/api/runs/" + run_id).json()))
            seq = run["usage"]["checkpoint"]["seq"]
        # 应用已关闭：直接记录回答，再在续接前加入敏感词。
        result, recorded = runs.answer_checkpoint(self.path, run_id, seq, "确认回滚窗口")
        self.assertFalse(recorded)
        with connect(self.path) as db:
            current = settings.get(db)
            settings.put(db, version=current["version"], sensitive_keywords=["回滚"])
        claimed = runs.claim(self.path, "delegate")
        self.assertEqual(claimed["id"], run_id)
        runs.dispatch(self.path, claimed, None, executor.run_once)
        with connect(self.path) as db:
            final = runs.get(db, run_id)
        self.assertEqual((final["state"], final["error_code"]), ("failed", "protected"))
        self.assertEqual(len(self.calls()), 1)

    def test_stale_process_tree_is_killed_on_restart_and_run_can_resume(self):
        child_file = self.folder / "stale_child.pid"
        parent, child = spawn_tree(child_file)

        def cleanup():
            if parent.poll() is None:
                local_agent.kill_tree(parent.pid)
                parent.wait(timeout=15)
            if not dead(child):
                local_agent.kill_tree(child)

        self.addCleanup(cleanup)
        created = local_agent._creation_time(parent.pid)
        self.assertIsInstance(created, int)
        with self.open(delegate=lambda path, run: None) as client:
            url, _ = self.make_task(title="中断续跑", client=client)
            run_id = self.start_in(client, url)
            wait_for(lambda: (lambda r: r if r["state"] == "running" else None)(
                client.get("/api/runs/" + run_id).json()))
            with connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                usage = json.loads(db.execute("SELECT usage FROM runs WHERE id=?", (run_id,)).fetchone()["usage"])
                usage["process"] = {"pid": parent.pid, "created": created}
                usage["session_id"] = "fake-session-1"
                db.execute("UPDATE runs SET usage=? WHERE id=?", (json.dumps(usage), run_id))
            run_dir = self.path.parent / "runs" / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "brief.md").write_text("# 任务说明\n", encoding="utf-8")
        # 重启应用：遗留进程树被杀掉，运行标为中断。
        self.scenario({"resume": self.valid_last()})
        with self.open() as client:
            interrupted = wait_for(lambda: (lambda r: r if r["state"] == "interrupted" else None)(
                client.get("/api/runs/" + run_id).json()))
            self.assertEqual(interrupted["error_code"], "interrupted")
            self.assertTrue(wait_dead(child, 20), "遗留子进程应被终止")
            self.assertTrue(wait_for(lambda: parent.poll() is not None), "遗留父进程应被终止")
            self.assertEqual(client.get(url).json()["status"], "rejected")

            resumed = client.post(f"/api/runs/{run_id}/resume")
            self.assertEqual(resumed.status_code, 200, resumed.text)
            self.assertEqual(resumed.json()["state"], "queued")
            done = wait_for(lambda: (lambda r: r if r["state"] in ("succeeded", "failed") else None)(
                client.get("/api/runs/" + run_id).json()))
            self.assertEqual(done["state"], "succeeded", done)
            self.assertEqual(done["attempt"], 1)
            self.assertEqual([(a["name"], a["kind"]) for a in done["artifacts"]],
                             [("回复", "text"), ("核对表.md", "file")])
            calls = self.calls()
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["argv"][:6],
                         ["exec", "-s", "workspace-write", "-C", calls[0]["cwd"], "resume"])
            self.assertEqual(calls[0]["argv"][-2:], ["fake-session-1", "-"])
            self.assertIn("继续完成任务", calls[0]["stdin"])
            # 已结束的运行不能再续跑。
            again = client.post(f"/api/runs/{run_id}/resume")
            self.assertEqual((again.status_code, again.json()["code"]), (409, "invalid_state"))

    def test_restart_does_not_kill_process_with_different_creation_time(self):
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])

        def cleanup_other():
            if other.poll() is None:
                local_agent.kill_tree(other.pid)
                other.wait(timeout=15)

        self.addCleanup(cleanup_other)
        with self.open(delegate=lambda path, run: None) as client:
            url, _ = self.make_task(title="不匹配进程", client=client)
            run_id = self.start_in(client, url)
            wait_for(lambda: (lambda r: r if r["state"] == "running" else None)(
                client.get("/api/runs/" + run_id).json()))
            with connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                usage = json.loads(db.execute("SELECT usage FROM runs WHERE id=?", (run_id,)).fetchone()["usage"])
                usage["process"] = {"pid": other.pid, "created": 12345}
                usage["session_id"] = "fake-session-1"
                db.execute("UPDATE runs SET usage=? WHERE id=?", (json.dumps(usage), run_id))
        with self.open() as client:
            interrupted = wait_for(lambda: (lambda r: r if r["state"] == "interrupted" else None)(
                client.get("/api/runs/" + run_id).json()))
            self.assertEqual(interrupted["state"], "interrupted")
            time.sleep(0.3)
            self.assertIsNone(other.poll(), "创建时间不一致的进程不应被终止")
            self.assertFalse(local_agent.terminate_stale({"process": {"pid": other.pid, "created": 12345}}))

    def start_in(self, client, url):
        detail = client.get(url).json()
        response = client.post(url + "/runs", json={
            "version": detail["version"], "brief_version": detail["brief"]["version"]})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["run_id"]
