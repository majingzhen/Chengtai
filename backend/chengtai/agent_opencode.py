"""OpenCode run --format json。"""
import os
import re
import shutil
from pathlib import Path


def candidates():
    yield shutil.which("opencode.exe" if os.name == "nt" else "opencode")
    if os.name == "nt":
        if root := os.environ.get("APPDATA"):
            yield Path(root) / "npm/node_modules/@opencode/cli/bin/opencode.exe"
        yield shutil.which("opencode.cmd")
    else:
        yield Path.home() / ".opencode/bin/opencode"
        yield Path.home() / ".local/bin/opencode"
        yield Path("/opt/homebrew/bin/opencode")
        yield Path("/usr/local/bin/opencode")


def arguments(session: str | None, version: str) -> list[str]:
    args = ["run", "--format", "json"]
    match = re.search(r"\b[vV]?(\d+)\.", version)
    if match and int(match[1]) >= 2:
        args.append("--standalone")
    if session:
        args.extend(["--session", session])
    return args


def parse(stream, event: dict) -> list[dict]:
    kind = event.get("type")
    part = event.get("part")
    part = part if isinstance(part, dict) else {}
    stream.identify(event.get("sessionID") or part.get("sessionID"))
    if kind == "error":
        return stream.fail(event)
    if kind == "step_finish":
        stream.add_usage(part.get("tokens"))
        if part.get("reason") in ("error", "content-filter", "length"):
            return stream.fail(event)
        stream.completed = part.get("reason") not in ("tool-calls", "tool_use")
    if kind == "text" and isinstance(part.get("text"), str):
        stream.final = part["text"]
        return [{"type": "agent_message", "text": part["text"]}]
    if kind != "tool_use":
        return []
    state = part.get("state")
    if not isinstance(state, dict) or state.get("status") not in ("completed", "error"):
        return []
    params = state.get("input")
    params = params if isinstance(params, dict) else {}
    target = params.get("filePath") or params.get("path") or state.get("title", "")
    command = params.get("command") or f"{part.get('tool', '工具')} {target}".strip()
    metadata = state.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("metadata"), dict):
        metadata = metadata["metadata"]
    code = metadata.get("exit") if isinstance(metadata, dict) else None
    item = {"type": "command_execution", "command": command, "exit_code": code,
            "output": state.get("output", state.get("error", "")), "failed": state["status"] == "error"}
    timing = state.get("time")
    if isinstance(timing, dict) and all(isinstance(timing.get(k), (int, float)) for k in ("start", "end")):
        item["duration_ms"] = max(0, timing["end"] - timing["start"])
    return [item]
