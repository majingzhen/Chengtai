"""Claude Code 的无界面命令和 stream-json 事件。WorkBuddy 的 CodeBuddy CLI 也使用此协议。"""
import os
import shutil
from pathlib import Path


def candidates():
    yield shutil.which("claude.exe" if os.name == "nt" else "claude")
    home = Path.home()
    yield home / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    if os.name == "nt":
        if root := os.environ.get("APPDATA"):
            yield Path(root) / "npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
        yield shutil.which("claude.cmd")
    else:
        yield home / ".claude/local/claude"
        yield Path("/opt/homebrew/bin/claude")
        yield Path("/usr/local/bin/claude")


def arguments(session: str | None, *, probe: bool) -> list[str]:
    args = ["-p", "--output-format", "stream-json", "--verbose"]
    if probe:
        return [*args, "--tools", ""]
    args.extend(["--permission-mode", "acceptEdits"])
    if session:
        args.extend(["--resume", session])
    return args


def _tool_result(call: dict, block: dict, result: object) -> dict:
    params = call.get("input")
    params = params if isinstance(params, dict) else {}
    name = call.get("name", "工具")
    command = params.get("command") or f"{name} {params.get('file_path', params.get('path', ''))}".strip()
    exit_code = result.get("exitCode", result.get("exit_code")) if isinstance(result, dict) else None
    return {"type": "command_execution", "command": command, "output": block.get("content", ""),
            "exit_code": exit_code, "failed": bool(block.get("is_error"))}


def parse(stream, event: dict) -> list[dict]:
    if event.get("parent_tool_use_id"):
        return []
    stream.identify(event.get("session_id"))
    kind = event.get("type")
    if kind == "error" or (kind == "result" and (event.get("is_error") or event.get("subtype", "success") != "success")):
        return stream.fail(event)
    if kind == "result":
        stream.completed = True
        stream.add_usage(event.get("usage"))
        stream.final = event.get("structured_output") or event.get("result") or stream.final
        return []
    message = event.get("message")
    if kind not in ("assistant", "user") or not isinstance(message, dict) or event.get("is_api_error_message"):
        return []
    blocks = message.get("content")
    if not isinstance(blocks, list):
        return []
    items = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
            stream.pending[block["id"]] = block
        elif block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
            call = stream.pending.pop(block["tool_use_id"], None)
            if call:
                items.append(_tool_result(call, block, event.get("tool_use_result")))
        elif kind == "assistant" and block.get("type") == "text" and isinstance(block.get("text"), str):
            stream.final = block["text"]
            items.append({"type": "agent_message", "text": block["text"]})
    return items
