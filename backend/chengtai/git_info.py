import os
import re
import subprocess
from pathlib import Path


_SCP = re.compile(r"(?:[^@/\s]+@)?([^:/\s]+):(?!//)(.+)")
_URL = re.compile(r"(?:https?|ssh|git)://(?:[^@/\s]+@)?([^:/\s]+)(?::\d+)?/(.+)", re.IGNORECASE)


class GitError(Exception):
    pass


def _git(path: Path, *args: str) -> str | None:
    # 只读取仓库配置，参数固定，不经过命令行解释器，也不弹出凭据窗口。
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args], capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitError() from exc
    if result.returncode == 1:
        # 退出码 1 表示没有这项配置。
        return None
    if result.returncode:
        raise GitError()
    return result.stdout.decode("utf-8", "replace")


def is_repository(path: Path) -> bool:
    return (path / ".git").exists()


def normalize_remote(url: str) -> str | None:
    """HTTPS 与 SSH 地址统一成 host/owner/repo。地址里的账号和令牌在这里丢弃。"""
    url = url.strip()
    match = _URL.fullmatch(url) or (_SCP.fullmatch(url) if "://" not in url and "\\" not in url else None)
    if match is None or len(match[1]) < 2:
        return None
    name = match[2].strip("/").removesuffix(".git").strip("/")
    return f"{match[1]}/{name}".lower() if name else None


def remotes(path: Path) -> list[str]:
    output = _git(path, "config", "--local", "--get-regexp", r"^remote\..*\.url$") or ""
    found = [normalize_remote(line.partition(" ")[2]) for line in output.splitlines()]
    return list(dict.fromkeys(remote for remote in found if remote))


def default_branch(path: Path) -> str | None:
    output = _git(path, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if output and output.strip():
        return output.strip().removeprefix("origin/")
    return (_git(path, "symbolic-ref", "--quiet", "--short", "HEAD") or "").strip() or None
