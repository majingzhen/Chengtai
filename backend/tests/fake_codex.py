"""模拟 Codex 命令行：按真实 Codex 的逐行 JSON 事件结构输出，不联网。

场景由环境变量控制（适配器只去掉 CHENGTAI_ 开头的变量，测试可用 FAKE_CODEX_*）：
FAKE_CODEX_LOG       追加一行 JSON，记录每次启动的参数、工作目录与标准输入
FAKE_CODEX_FAIL      version 或 exec，模拟对应调用失败
FAKE_CODEX_SCENARIO  场景 JSON 文件路径，控制命令、答复、文件与退出码
FAKE_CODEX_CHILD_PID 子进程编号写入的文件路径
"""
import base64
import json
import os
import subprocess
import sys
import time


def emit(event):
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(argv, prompt):
    target = os.environ.get("FAKE_CODEX_LOG")
    if target:
        leaked = {key: value for key, value in os.environ.items() if key.startswith("CHENGTAI_")}
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "stdin": prompt, "env": leaked},
                                    ensure_ascii=False) + "\n")


def scenario():
    path = os.environ.get("FAKE_CODEX_SCENARIO")
    if not path:
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_files(files):
    for relative, spec in (files or {}).items():
        target = os.path.join(os.getcwd(), relative)
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if isinstance(spec, dict) and "symlink" in spec:
            if os.path.lexists(target):
                os.remove(target)
            try:
                os.symlink(spec["symlink"], target)
            except OSError:
                # Windows 未开启开发者模式时无法建符号链接，退回目录联接。
                if os.name != "nt":
                    raise
                import _winapi
                _winapi.CreateJunction(spec["symlink"], target)
        elif isinstance(spec, dict) and "base64" in spec:
            with open(target, "wb") as handle:
                handle.write(base64.b64decode(spec["base64"]))
        elif isinstance(spec, dict) and "copy" in spec:
            with open(spec["copy"], "rb") as source, open(target, "wb") as handle:
                handle.write(source.read())
        else:
            text = spec.get("text", "") if isinstance(spec, dict) else spec
            with open(target, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)


def start_child():
    marker = os.environ.get("FAKE_CODEX_CHILD_PID")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    if marker:
        with open(marker, "w", encoding="utf-8") as handle:
            handle.write(str(child.pid))
    return child


# 与真实 Codex 0.180 一致：沙箱和目录只属于 exec，写在 resume 之后会报错。
EXEC_OPTIONS = {"--json": 0, "--skip-git-repo-check": 0, "-s": 1, "-C": 1, "--output-schema": 1, "-o": 1}
RESUME_OPTIONS = {"--json": 0, "--skip-git-repo-check": 0, "--output-schema": 1, "-o": 1}


def unexpected(argv):
    options = EXEC_OPTIONS
    index = 1
    while index < len(argv):
        value = argv[index]
        if value == "resume" and options is EXEC_OPTIONS:
            options = RESUME_OPTIONS
        elif value.startswith("-") and value != "-":
            if value not in options:
                return value
            index += options[value]
        index += 1
    return None


def main(argv):
    # Windows 中文环境的默认编码不是 UTF-8，真实 Codex 始终按 UTF-8 读写。
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    fail = os.environ.get("FAKE_CODEX_FAIL", "")
    if "--version" in argv:
        log(argv, "")
        if fail == "version":
            print("version failed", file=sys.stderr)
            return 1
        print("codex 0.167.0-alpha.4.1", flush=True)
        return 0
    if not argv or argv[0] != "exec":
        log(argv, "")
        print("usage: fake_codex exec ...", file=sys.stderr)
        return 2
    if unexpected(argv):
        print(f"error: unexpected argument '{unexpected(argv)}' found", file=sys.stderr)
        return 2
    prompt = ""
    if not sys.stdin.isatty():
        try:
            prompt = sys.stdin.read()
        except (OSError, ValueError):
            prompt = ""
    log(argv, prompt)
    if fail == "exec":
        print("exec failed", file=sys.stderr)
        return 1
    resumed = "resume" in argv
    config = scenario()
    if resumed and isinstance(config.get("resume"), dict):
        config = {**config, **config["resume"]}
    child = None
    try:
        if config.get("spawn_child"):
            child = start_child()
        if config.get("sleep_before"):
            time.sleep(float(config["sleep_before"]))
        if config.get("files"):
            write_files(config["files"])
        session = config.get("thread_id", "fake-session-1")
        emit({"type": "thread.started", "thread_id": session})
        emit({"type": "turn.started"})
        for text in config.get("reasoning", []):
            emit({"type": "item.completed", "item": {"id": "r", "type": "reasoning", "text": text}})
        for index, command in enumerate(config.get("commands", [])):
            if command.get("sleep"):
                time.sleep(float(command["sleep"]))
            if command.get("denied"):
                emit({"type": "item.completed", "item": {
                    "id": f"cmd-{index}", "type": "command_execution", "command": command["command"],
                    "aggregated_output": command.get("output", ""), "exit_code": command.get("exit_code", 0)}})
                continue
            emit({"type": "item.completed", "item": {
                "id": f"cmd-{index}", "type": "command_execution", "command": command["command"],
                "aggregated_output": command.get("output", ""), "exit_code": command.get("exit_code", 0)}})
        for text in config.get("messages", []):
            emit({"type": "item.completed", "item": {"id": "msg", "type": "agent_message", "text": text}})
        if config.get("last") is not None:
            write_files({"last.json": config["last"] if isinstance(config["last"], str)
                         else json.dumps(config["last"], ensure_ascii=False)})
        usage = config.get("usage", {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 1})
        if isinstance(usage, list):
            for entry in usage:
                emit({"type": "turn.completed", "usage": entry})
        else:
            emit({"type": "turn.completed", "usage": usage})
        if config.get("sleep_after"):
            time.sleep(float(config["sleep_after"]))
        return int(config.get("exit_code", 0))
    finally:
        if child is not None and child.poll() is None:
            child.kill()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
