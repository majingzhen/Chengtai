"""输出 CodeBuddy / Claude Code / OpenCode 的典型逐行事件，供接口与桌面测试使用。"""
import json
import sys
from pathlib import Path

from fake_codex import emit, log, scenario, write_files


def main(argv):
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8")
    if argv == ["--version"]:
        print("2.5.1")
        return
    prompt = sys.stdin.read()
    log(argv, prompt)
    config = scenario()
    opencode = argv[0] == "run"
    if opencode:
        assert argv[:4] == ["run", "--format", "json", "--standalone"]
    else:
        assert argv[:4] == ["-p", "--output-format", "stream-json", "--verbose"]
    session = "ses_demo" if opencode else "e688b57a-211b-4f7f-a2c9-4a86033819e5"
    resume = "--session" if opencode else "--resume"
    if resume in argv:
        assert argv[argv.index(resume) + 1] == session
        config = config.get("resume", config)
    if opencode:
        emit({"type": "step_start", "sessionID": session})
    else:
        emit({"type": "system", "subtype": "init", "session_id": session})
    if config.get("failed"):
        emit({"type": "error" if opencode else "result", "is_error": True, "errors": ["Please sign in"]})
        return
    if Path("brief.md").is_file():
        if not opencode:
            assert "--permission-mode" in argv and "acceptEdits" in argv
        config.setdefault("files", {"draft.txt": "清单核对完毕。", "report.md": "回滚项已核对。"})
        config.setdefault("last", {"summary": "已核对", "artifacts": [
            {"name": "回复草稿", "path": "draft.txt"}, {"name": "核对表.md", "path": "report.md"},
        ]})
        if Path("project/.git").is_dir():
            config["files"]["project/status.txt"] = {"copy": "inputs/files/status.txt"}
        write_files(config["files"])
        if config.get("envelope"):
            write_files({"last.json": json.dumps(config["last"])})
        result = json.dumps(config["last"], ensure_ascii=False)
        args = {"command": "echo test"}
        if opencode:
            emit({"type": "tool_use", "sessionID": session, "part": {"tool": "bash", "state": {
                "status": "completed", "input": args, "metadata": {"exit": 0}, "output": "test"}}})
        else:
            emit({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "abc", "name": "Bash", "input": args}]}})
            emit({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "abc", "content": "test"}]}, "tool_use_result": {"exitCode": 0}})
    else:
        if not opencode:
            assert argv[-2:] == ["--tools", ""]
        result = "OK"
    if config.get("interrupted"):
        return
    if opencode:
        emit({"type": "text", "sessionID": session, "part": {"text": result}})
        emit({"type": "step_finish", "part": {"reason": "stop", "tokens": {"input": 4, "output": 2, "cache": {"read": 1}}}})
    else:
        emit({"type": "result", "subtype": "success", "is_error": False, "session_id": session,
              "usage": {"input_tokens": 4, "output_tokens": 2, "cache_read_input_tokens": 1}, "result": result})


if __name__ == "__main__":
    main(sys.argv[1:])
