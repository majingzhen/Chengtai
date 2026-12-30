import json
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from chengtai import agent_codex, failures
from chengtai.app import create_app
from chengtai.db import connect
from run_helpers import panel
from test_briefs import BRIEF, PANEL, create_task

FAKE_CODEX = Path(__file__).with_name("fake_codex.py")


class AgentSettingsTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.folder / "local.db"
        self.log = self.folder / "fake.log"
        self.detect = self.enterContext(patch.object(agent_codex, "detect", return_value=None))
        self.enterContext(patch.dict("os.environ", FAKE_CODEX_LOG=str(self.log)))
        self.client = self.enterContext(panel(create_app(self.path), base_url=PANEL))
        self.url = "/api/settings/agents/codex"

    def save(self, **fields):
        current = self.client.get(self.url).json()
        data = {"path": str(FAKE_CODEX), "enabled": False, "acknowledge_risk": False,
                "version": current["version"], **fields}
        return self.client.put(self.url, json=data)

    def enable(self):
        response = self.save(enabled=True, acknowledge_risk=True)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_initial_state_and_path_must_be_existing_executable_file(self):
        initial = self.client.get(self.url)
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json(), {
            "name": "codex", "path": None, "source": None, "enabled": False, "acknowledged_at": None,
            "acknowledged": False, "version": 1,
        })
        missing = self.folder / "没有这个程序.exe"
        text = self.folder / "说明.txt"
        text.write_text("不是可执行文件", encoding="utf-8")
        for bad in (str(missing), str(self.folder), str(text), "  "):
            with self.subTest(path=bad):
                current = self.client.get(self.url).json()
                response = self.client.put(self.url, json={
                    "path": bad, "enabled": False, "acknowledge_risk": False, "version": current["version"],
                })
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json(), failures.classify("invalid_input"))
        self.assertEqual(self.client.get(self.url).json()["version"], 1)

    def test_enable_requires_risk_acknowledgement_and_version_lock(self):
        refused = self.save(enabled=True)
        self.assertEqual(refused.status_code, 422)
        self.assertEqual(refused.json(), failures.classify("agent_unacknowledged"))
        self.assertFalse(self.client.get(self.url).json()["enabled"])
        enabled = self.enable()
        self.assertTrue(enabled["enabled"])
        self.assertIsNotNone(enabled["acknowledged_at"])
        self.assertEqual(enabled["path"], str(FAKE_CODEX))
        stale = self.save(enabled=False, version=1)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["code"], "stale_version")
        disabled = self.save(enabled=False)
        self.assertEqual((disabled.status_code, disabled.json()["enabled"]), (200, False))
        # 已确认过风险说明后再次启用无需重复确认。
        again = self.save(enabled=True, acknowledge_risk=False)
        self.assertEqual((again.status_code, again.json()["enabled"]), (200, True))

    def test_agent_state_survives_restart_and_does_not_leak_into_main_settings(self):
        enabled = self.enable()
        self.assertNotIn("codex", json.dumps(self.client.get("/api/settings").json()))
        restarted = create_app(self.path)
        with panel(restarted, base_url=PANEL) as client:
            self.assertEqual(client.get(self.url).json(), enabled)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM settings WHERE key='agent.codex'").fetchone()[0], 1)

    def test_connection_test_returns_version_or_failure_object(self):
        unconfigured = self.client.post(self.url + "/test")
        self.assertEqual(unconfigured.status_code, 503)
        self.assertEqual(unconfigured.json()["code"], "agent_unconfigured")
        self.enable()
        self.log.unlink(missing_ok=True)
        ok = self.client.post(self.url + "/test")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["version"], "codex 0.167.0-alpha.4.1")
        self.assertTrue(ok.json()["available"])
        self.assertIsNone(ok.json()["failure"])
        calls = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([call["argv"] for call in calls],
                         [["--version"], ["exec", "--json", "--skip-git-repo-check", "-s", "read-only", "-C", calls[1]["cwd"], "-"]])
        self.assertEqual(calls[1]["argv"][6], calls[1]["cwd"])
        self.assertNotEqual(calls[1]["cwd"], str(Path(__file__).parent))
        for mode in ("version", "exec"):
            with self.subTest(mode=mode), patch.dict("os.environ", FAKE_CODEX_FAIL=mode):
                failed = self.client.post(self.url + "/test")
                self.assertEqual(failed.status_code, 200)
                body = failed.json()
                self.assertFalse(body["available"])
                self.assertEqual(body["failure"], failures.classify("agent_unavailable"))
                if mode == "version":
                    self.assertIsNone(body["version"])
                else:
                    self.assertEqual(body["version"], "codex 0.167.0-alpha.4.1")

    def test_local_detection_saves_and_enables_without_path_input(self):
        self.detect.return_value = str(FAKE_CODEX)
        initial = self.client.get(self.url).json()
        self.assertEqual((initial["path"], initial["source"], initial["enabled"]), (str(FAKE_CODEX), "detected", False))
        saved = self.client.put(self.url, json={"enabled": False, "acknowledge_risk": False,
                                                "version": initial["version"]})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual((saved.json()["path"], saved.json()["source"]), (str(FAKE_CODEX), "saved"))
        refused = self.client.put(self.url, json={"enabled": True, "acknowledge_risk": False,
                                                  "version": saved.json()["version"]})
        self.assertEqual((refused.status_code, refused.json()["code"]), (422, "agent_unacknowledged"))
        self.detect.return_value = None
        enabled = self.client.put(self.url, json={"enabled": True, "acknowledge_risk": True,
                                                  "version": saved.json()["version"]})
        self.assertEqual(enabled.status_code, 200)
        self.assertEqual((enabled.json()["path"], enabled.json()["source"], enabled.json()["enabled"]),
                         (str(FAKE_CODEX), "saved", True))
        self.log.unlink(missing_ok=True)
        probe = self.client.post(self.url + "/test")
        self.assertEqual((probe.status_code, probe.json()["available"]), (200, True))

    def test_enable_without_detection_reports_unconfigured_and_can_still_disable(self):
        initial = self.client.get(self.url).json()
        refused = self.client.put(self.url, json={"enabled": True, "acknowledge_risk": True,
                                                  "version": initial["version"]})
        self.assertEqual(refused.status_code, 503)
        self.assertEqual(refused.json()["code"], "agent_unconfigured")
        self.assertEqual(self.client.get(self.url).json()["version"], 1)
        disabled = self.client.put(self.url, json={"enabled": False, "acknowledge_risk": False, "version": 1})
        self.assertEqual(disabled.status_code, 200)
        self.assertIsNone(disabled.json()["path"])
        probe = self.client.post(self.url + "/test")
        self.assertEqual((probe.status_code, probe.json()["code"]), (503, "agent_unconfigured"))

    def test_removed_saved_path_falls_back_to_local_detection(self):
        moved = self.folder / "codex-copy.py"
        shutil.copyfile(FAKE_CODEX, moved)
        saved = self.save(path=str(moved))
        self.assertEqual((saved.status_code, saved.json()["source"]), (200, "saved"))
        moved.unlink()
        self.detect.return_value = str(FAKE_CODEX)
        current = self.client.get(self.url).json()
        self.assertEqual((current["path"], current["source"]), (str(FAKE_CODEX), "detected"))
        enabled = self.client.put(self.url, json={"enabled": True, "acknowledge_risk": True,
                                                  "version": current["version"]})
        self.assertEqual(enabled.status_code, 200)
        self.assertEqual((enabled.json()["path"], enabled.json()["source"], enabled.json()["enabled"]),
                         (str(FAKE_CODEX), "saved", True))


class CodexDetectTest(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def executable(self, name: str = "codex.exe") -> Path:
        target = self.folder / name
        target.write_bytes(b"stub")
        if os.name != "nt":
            target.chmod(0o755)
        return target

    def test_detects_from_path_or_common_locations_and_skips_missing(self):
        exe = self.executable()
        with patch.object(agent_codex, "_windows_package_paths", return_value=[]), \
             patch.object(agent_codex.shutil, "which", side_effect=lambda name: str(exe) if name in ("codex.exe", "codex") else None), \
             patch.dict(os.environ, LOCALAPPDATA=str(self.folder / "empty")):
            self.assertEqual(os.path.normcase(agent_codex.detect()), os.path.normcase(str(exe)))
        missing = self.folder / "missing-codex.exe"
        with patch.object(agent_codex, "_windows_package_paths", return_value=[str(missing), str(exe)]), \
             patch.object(agent_codex.shutil, "which", return_value=None), \
             patch.dict(os.environ, LOCALAPPDATA=str(self.folder / "empty")):
            found = agent_codex.detect()
            if os.name == "nt":
                self.assertEqual(os.path.normcase(found), os.path.normcase(str(exe)))
            else:
                self.assertIsNone(found)
        with patch.object(agent_codex, "_windows_package_paths", return_value=[]), \
             patch.object(agent_codex.shutil, "which", return_value=None), \
             patch.dict(os.environ, LOCALAPPDATA=str(self.folder / "empty")):
            self.assertIsNone(agent_codex.detect())

    @skipUnless(os.name == "nt", "Windows 应用包注册表")
    def test_windows_package_lookup_finds_newest_codex_desktop(self):
        class Key:
            def __init__(self, names=None, values=None):
                self.names, self.values = names or {}, values or {}
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        packages = {
            "OpenAI.CodexPrimaryRuntime.v26-1215-218-0_26.1215.218.0_x64__3k8sg7r9htsxt": Key(values={
                "PackageRootFolder": (r"C:\Pkg\PrimaryRuntime", 1)}),
            "OpenAI.Codex_26.1200.1.0_x64__2p2nqsd0c76g0": Key(values={
                "PackageRootFolder": (r"C:\Pkg\OpenAI.Codex_26.1200.1.0_x64__2p2nqsd0c76g0", 1)}),
            "OpenAI.Codex_26.1215.8310.0_x64__2p2nqsd0c76g0": Key(values={
                "PackageRootFolder": (r"C:\Pkg\OpenAI.Codex_26.1215.8310.0_x64__2p2nqsd0c76g0", 1)}),
        }
        root = Key(names=packages)
        fake = type("FakeWinreg", (), {
            "HKEY_CURRENT_USER": object(),
            "OpenKey": staticmethod(lambda hive, path: packages[path] if path in packages else root),
            "EnumKey": staticmethod(lambda key, index: list(key.names)[index] if index < len(key.names) else (_ for _ in ()).throw(OSError())),
            "QueryValueEx": staticmethod(lambda key, name: key.values[name]),
        })
        with patch.dict(sys.modules, {"winreg": fake}):
            paths = agent_codex._windows_package_paths()
        self.assertEqual(paths, [
            str(Path(r"C:\Pkg\OpenAI.Codex_26.1215.8310.0_x64__2p2nqsd0c76g0") / "app" / "resources" / "codex.exe"),
            str(Path(r"C:\Pkg\OpenAI.Codex_26.1200.1.0_x64__2p2nqsd0c76g0") / "app" / "resources" / "codex.exe"),
        ])


class AgentBriefTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", CHENGTAI_LOCAL_MODEL=""))
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.folder / "brief.db"
        self.input_file = self.folder / "清单.md"
        self.input_file.write_text("清单内容", encoding="utf-8")
        self.client = self.enterContext(panel(create_app(self.path), base_url=PANEL))
        self.url = create_task(self.client)

    def enable(self):
        agent = self.client.get("/api/settings/agents/codex").json()
        response = self.client.put("/api/settings/agents/codex", json={
            "path": str(FAKE_CODEX), "enabled": True, "acknowledge_risk": True, "version": agent["version"],
        })
        response.raise_for_status()

    def save(self, **fields):
        return self.client.put(self.url + "/brief", json={**BRIEF, "version": 1, **fields})

    def test_agent_execution_requires_enabled_agent_and_allows_files(self):
        file_inputs = [{"kind": "file", "path": str(self.input_file)}]
        deliverables = [{"kind": "text", "name": "回复"}, {"kind": "file", "name": "核对表.md"}]
        acceptance = [*BRIEF["acceptance"], {"id": "c", "text": "文件非空", "type": "auto",
                                             "target": "核对表.md", "check": "file_nonempty"}]
        fields = {"inputs": file_inputs, "deliverables": deliverables, "acceptance": acceptance,
                  "permissions": ["agent.codex"]}
        refused = self.save(**fields)
        self.assertEqual(refused.status_code, 422)
        self.assertEqual(refused.json()["code"], "permission_unavailable")
        self.enable()
        saved = self.save(**fields)
        self.assertEqual(saved.status_code, 200, saved.text)
        brief = self.client.get(self.url).json()["brief"]
        self.assertEqual(brief["permissions"], ["agent.codex"])
        self.assertEqual(brief["inputs"], file_inputs)
        self.assertEqual(brief["deliverables"], deliverables)
        self.assertEqual(brief["acceptance"][-1]["check"], "file_nonempty")

    def test_model_execution_rejects_file_inputs_and_file_deliverables(self):
        self.assertEqual(self.save(inputs=[{"kind": "file", "path": str(self.input_file)}]).json()["code"],
                         "permission_unavailable")
        self.assertEqual(self.save(deliverables=[{"kind": "file", "name": "表.md"}]).json()["code"],
                         "permission_unavailable")
        # 模型执行方式下缺少文件同样先校验结构。
        self.assertEqual(self.save(inputs=[{"kind": "file", "path": str(self.folder / "缺失.md")}]).json()["code"],
                         "invalid_brief")

    def test_file_validation_checks_existence_protection_and_check_kinds(self):
        self.enable()
        agent = ["agent.codex"]
        self.assertEqual(self.save(permissions=agent, inputs=[{"kind": "file", "path": str(self.folder / "缺失.md")}])
                         .json()["code"], "invalid_brief")
        self.assertEqual(self.save(permissions=agent, inputs=[{"kind": "file", "path": str(self.folder)}])
                         .json()["code"], "invalid_brief")
        self.client.put("/api/settings", json={"version": 1, "sensitive_keywords": ["薪酬"]})
        private = self.folder / "薪酬名单.md"
        private.write_text("内容", encoding="utf-8")
        self.assertEqual(self.save(permissions=agent, inputs=[{"kind": "file", "path": str(private)}])
                         .json()["code"], "protected")
        self.client.put("/api/settings", json={"version": 2, "sensitive_keywords": ["薪酬"]})
        self.client.put("/api/settings", json={"version": 3, "sensitive_keywords": []})
        # 文件类交付物只能配 file_nonempty，文本类不能配 file_nonempty。
        bad_checks = [
            {"id": "c", "text": "非空", "type": "auto", "target": "回复", "check": "file_nonempty"},
            {"id": "c", "text": "非空", "type": "auto", "target": "核对表.md", "check": "file_nonempty", "value": "x"},
            {"id": "c", "text": "字数", "type": "auto", "target": "核对表.md", "check": "max_chars", "value": 10},
            {"id": "c", "text": "含", "type": "auto", "target": "核对表.md", "check": "contains", "value": "甲"},
            {"id": "c", "text": "未知", "type": "auto", "target": "回复", "check": "other", "value": 1},
        ]
        for criterion in bad_checks:
            with self.subTest(criterion=criterion):
                response = self.save(permissions=agent, deliverables=[
                    {"kind": "text", "name": "回复"}, {"kind": "file", "name": "核对表.md"}],
                    acceptance=[criterion])
                self.assertEqual(response.json()["code"], "invalid_brief")
        for permissions in ([], ["agent.codex", "model"], ["agent.claude"]):
            self.assertEqual(self.save(permissions=permissions).json()["code"], "permission_unavailable")
