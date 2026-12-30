import os
import shutil
from pathlib import Path


def _detect_ok(path: str) -> bool:
    if not path or not os.path.isfile(path):
        return False
    if os.name == "nt":
        return Path(path).suffix.lower() in (".exe", ".com")
    return os.access(path, os.X_OK)


def _package_version(name: str) -> tuple[int, ...]:
    version = name.removeprefix("OpenAI.Codex_").split("_", 1)[0]
    return tuple(int(piece) if piece.isdigit() else 0 for piece in version.split("."))


def _windows_package_paths() -> list[str]:
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    key_path = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path)
    except OSError:
        return []
    roots: list[tuple[str, str]] = []
    with key:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(key, index)
            except OSError:
                break
            index += 1
            if not name.startswith("OpenAI.Codex_"):
                continue
            try:
                with winreg.OpenKey(key, name) as sub:
                    root, _ = winreg.QueryValueEx(sub, "PackageRootFolder")
            except OSError:
                continue
            if isinstance(root, str) and root:
                roots.append((name, root))
    roots.sort(key=lambda item: _package_version(item[0]), reverse=True)
    return [str(Path(root) / "app" / "resources" / "codex.exe") for _, root in roots]


def _detect_candidates() -> list[str]:
    paths: list[str] = []
    for name in (("codex.exe", "codex.com") if os.name == "nt" else ("codex",)):
        found = shutil.which(name)
        if found:
            paths.append(found)
    if os.name == "nt":
        paths.extend(_windows_package_paths())
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            paths.extend([
                str(Path(local) / "Programs" / "Codex" / "codex.exe"),
                str(Path(local) / "Programs" / "codex" / "codex.exe"),
                str(Path(local) / "Microsoft" / "WinGet" / "Links" / "codex.exe"),
            ])
    else:
        home = Path.home()
        paths.extend([
            str(home / ".local" / "bin" / "codex"),
            str(home / ".codex" / "bin" / "codex"),
            "/usr/local/bin/codex",
            "/opt/homebrew/bin/codex",
        ])
    return paths


def detect() -> str | None:
    seen = set()
    for candidate in _detect_candidates():
        key = os.path.normcase(os.path.abspath(candidate))
        if key in seen:
            continue
        seen.add(key)
        if _detect_ok(candidate):
            return os.path.abspath(candidate)
    return None


def arguments(directory: str, session: str | None, *, probe: bool) -> list[str]:
    if probe:
        return ["exec", "--json", "--skip-git-repo-check", "-s", "read-only", "-C", directory, "-"]
    workspace = ["-s", "workspace-write", "-C", directory]
    output = ["--output-schema", "schema.json", "-o", "last.json"]
    if session:
        # 沙箱与目录是 exec 的参数，写在 resume 之后会被 Codex 拒绝。
        return ["exec", *workspace, "resume", "--json", "--skip-git-repo-check", *output, session, "-"]
    return ["exec", "--json", "--skip-git-repo-check", *workspace, *output, "-"]


def parse(stream, event: dict) -> list[dict]:
    kind = event.get("type")
    if kind == "thread.started":
        stream.identify(event.get("thread_id") or event.get("session_id") or event.get("id"))
    elif kind == "item.completed":
        item = event["item"] if isinstance(event.get("item"), dict) else event
        if item.get("type") in ("command_execution", "mcp_tool_call"):
            output = item.get("aggregated_output") or item.get("result") or item.get("error")
            if "app runtime provisioning service is unavailable" in str(output).lower():
                stream.workspace_unavailable = True
        return [item]
    elif kind == "turn.completed":
        stream.completed = True
        stream.add_usage(event.get("usage"))
    elif kind == "turn.failed":
        return stream.fail(event)
    elif kind == "error":
        # 临时连接错误后 Codex 可能自行恢复。
        return [{"type": "error", "summary": "Agent 报告错误"}]
    return []
