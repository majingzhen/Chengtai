"""本地 Agent 的白名单、启动参数和逐行输出。每次调用有独立的解析状态。"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from chengtai import FROZEN, agent_claude, agent_codex, agent_opencode, agent_workbuddy


_ADAPTERS = {
    "codex": agent_codex,
    "workbuddy": agent_workbuddy,
    "claude": agent_claude,
    "opencode": agent_opencode,
}
NAMES = tuple(_ADAPTERS)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if FROZEN else 0
_PERMISSIONS = {f"agent.{name}": name for name in NAMES}


def agent_name(permissions: list[str]) -> str | None:
    return _PERMISSIONS.get(permissions[0]) if len(permissions) == 1 else None


def _python() -> str | None:
    # 单文件版的 sys.executable 指向澄台自身。
    if FROZEN:
        return shutil.which("py") or shutil.which("python")
    return sys.executable


def valid_path(name: str, value: str) -> bool:
    path = Path(value)
    if not path.is_file():
        return False
    if path.suffix.lower() == ".py":
        return _python() is not None
    if path.suffix.lower() in (".js", ".cjs", ".mjs"):
        return name != "codex" and bool(shutil.which("node"))
    if name == "workbuddy" and path.name.lower() in ("workbuddy.exe", "workbuddy-app.exe"):
        # 桌面启动器会打开窗口，不接受无界面委托。
        return False
    if os.name == "nt":
        return path.suffix.lower() in (".exe", ".com", ".cmd", ".bat")
    return os.access(path, os.X_OK)


def detect(name: str) -> str | None:
    if name == "codex":
        return agent_codex.detect()
    adapter = _ADAPTERS[name]
    for path in adapter.candidates():
        if path and valid_path(name, path):
            return os.path.abspath(path)
    return None


def prefix(path: str) -> list[str]:
    suffix = Path(path).suffix.lower()
    if suffix == ".py":
        return [_python() or "python", path]
    if suffix in (".js", ".cjs", ".mjs"):
        return [shutil.which("node") or "node", path]
    return [path]


def command(name: str, path: str, directory: str, session: str | None = None, *,
            probe: bool = False, version: str | None = None) -> list[str]:
    if session and not valid_session(session):
        raise ValueError("无效的会话编号")
    if name == "codex":
        args = agent_codex.arguments(directory, session, probe=probe)
    elif name == "opencode":
        if version is None:
            # OpenCode 2 默认将任务交给常驻服务，使用独立服务才能随子进程一起取消。
            version = cli_version(path, directory)
        args = agent_opencode.arguments(session, version)
    else:
        args = _ADAPTERS[name].arguments(session, probe=probe)
    return [*prefix(path), *args]


def environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("CHENGTAI_")}


def cli_version(path: str, directory: str) -> str:
    result = subprocess.run([*prefix(path), "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                            check=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                            env=environment(), cwd=directory, creationflags=NO_WINDOW)
    lines = (result.stdout + "\n" + result.stderr).splitlines()
    version = next((line.strip() for line in lines if line.strip()), None)
    if not version:
        raise subprocess.SubprocessError("命令行没有报告版本")
    return version


def valid_session(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}", value))


class Output:
    def __init__(self, name: str):
        self.adapter = _ADAPTERS[name]
        self.session: str | None = None
        self.tokens = 0
        self.completed = False
        self.failure: str | None = None
        self.workspace_unavailable = False
        self.final: str | dict | None = None
        self.pending: dict[str, dict] = {}

    def identify(self, value: object) -> None:
        if not self.session and valid_session(value):
            self.session = value

    def add_usage(self, usage: object) -> None:
        if not isinstance(usage, dict):
            return
        total = usage.get("total_tokens", usage.get("total"))
        if isinstance(total, int):
            self.tokens += max(0, total)
            return
        keys = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                "input", "output", "reasoning")
        self.tokens += sum(max(usage[k], 0) for k in keys if isinstance(usage.get(k), int))
        cache = usage.get("cache")
        if isinstance(cache, dict):
            self.tokens += sum(max(cache[k], 0) for k in ("read", "write") if isinstance(cache.get(k), int))

    def fail(self, event: dict) -> list[dict]:
        # 厂商的原始失败信息中可能带有账号和服务配置，只向面板提供可操作的原因。
        error = json.dumps(event, ensure_ascii=False).lower()
        login = any(word in error for word in ("login", "log in", "sign in", "unauthorized", "authentication_error", "登录"))
        self.failure = "agent_login_required" if login else "agent_failed"
        return [{"type": "error", "summary": "命令行需要登录" if login else "Agent 报告错误"}]

    def feed(self, event: dict) -> list[dict]:
        return self.adapter.parse(self, event)

    def answer(self) -> dict | None:
        if isinstance(self.final, dict):
            return self.final
        if not isinstance(self.final, str):
            return None
        text = self.final.strip()
        if text.startswith("```") and text.endswith("```"):
            text = text[3:-3].removeprefix("json").strip()
        value = json.loads(text)
        return value if isinstance(value, dict) else None
