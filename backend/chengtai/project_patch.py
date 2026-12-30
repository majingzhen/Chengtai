"""从本机提交建立独立副本，验收后用临时索引生成本地分支。"""
import codecs
import hashlib
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from chengtai import git_info


_PATCH = "changes.patch"
_PREVIEW_BYTES = 1024 * 1024
_FILE_BYTES = 96 * 1024
_FILE_LIMIT = 500
_TRUNCATED = "\n… 预览已截断，请下载完整补丁查看 …"


class PatchError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _git(path: Path, *args: str, data: bytes = b"", code: str = "project_git_failed",
         missing_ok: bool = False, **extra: str) -> bytes:
    # 不继承启动器的 Git 配置、索引或仓库路径。只有提交时才需要用户的 Git 身份。
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GIT_", "CHENGTAI_"))}
    if args[0] != "commit-tree":
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
               GIT_ALLOW_PROTOCOL="file" if args[0] == "fetch" else "", GIT_NO_LAZY_FETCH="1",
               GIT_ATTR_NOSYSTEM="1", **extra)
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "--git-dir=.git", "-c", "core.hooksPath=/dev/null",
             "-c", "core.fsmonitor=false", "-c", "core.longpaths=true", "-c", "core.autocrlf=false",
             "-c", "core.quotePath=false", *args],
            input=data, capture_output=True, timeout=120, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PatchError("project_git_failed") from exc
    except ValueError as exc:
        raise PatchError(code) from exc
    if result.returncode and not (missing_ok and result.returncode == 1):
        raise PatchError(code)
    return result.stdout


def _branch_ref(repo: Path, branch: str, code: str) -> str:
    checked = _git(repo, "check-ref-format", "--branch", branch, code=code).decode("utf-8").rstrip("\n")
    if checked != branch or branch == "@":  # 拒绝 @{-1} 等依赖当前工作树的简写。
        raise PatchError(code)
    return "refs/heads/" + branch


def _refs(repo: Path, *refs: str) -> dict[str, str]:
    raw = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)", *refs)
    return dict(line.decode("utf-8", "replace").split(" ", 1) for line in raw.splitlines())


def resolve_base(repo: Path, branch: str | None) -> str:
    """优先本地分支，缺失时只查已缓存在本机的 origin 引用。"""
    if not git_info.is_repository(repo):
        raise PatchError("project_git_failed")
    if branch is None or branch == "HEAD":
        return _git(repo, "rev-parse", "--verify", "HEAD^{commit}", code="project_base_invalid").decode().strip()
    local = _branch_ref(repo, branch, "project_base_invalid")
    cached = "refs/remotes/origin/" + branch
    refs = _refs(repo, local, cached)
    base = refs.get(local) or refs.get(cached)
    if not base:
        raise PatchError("project_base_invalid")
    return base


def _check_oid(value: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", value) or not value.strip("0"):
        raise PatchError("project_base_invalid")


def _init(path: Path, base: str) -> None:
    _check_oid(base)
    algorithm = "sha1" if len(base) == 40 else "sha256"
    _git(path, "init", "--template=", "--object-format=" + algorithm)


def prepare(repo: Path, run_dir: Path, base: str, previous: bytes | None = None) -> None:
    """只复制基准提交所需的对象，不注册 worktree、不共享对象、不配置远程。"""
    if not git_info.is_repository(repo):
        raise PatchError("project_git_failed")
    project = run_dir / "project"
    try:
        project.mkdir(parents=True)
    except OSError as exc:
        raise PatchError("storage_unavailable") from exc
    try:
        _init(project, base)
        if os.name == "nt":
            _git(project, "config", "--local", "core.longpaths", "true")
        _git(project, "fetch", "--depth=1", "--no-tags", "--no-auto-maintenance", "--no-recurse-submodules",
             "--no-write-fetch-head", "--", str(repo.resolve()), base, code="project_base_invalid")
        _git(project, "checkout", "--detach", base)
        if previous is not None:
            _git(project, "apply", "--binary", "--whitespace=nowarn", "-", data=previous, code="artifact_changed")
    except Exception:
        cleanup(run_dir)
        raise


def _remove_readonly(function, filename, error) -> None:
    # Windows 上 Git 对象有只读属性。
    if os.name != "nt" or not isinstance(error[1], PermissionError):
        raise error[1]
    os.chmod(filename, stat.S_IWRITE)
    function(filename)


def cleanup(run_dir: Path) -> None:
    project = run_dir / "project"
    try:
        if run_dir.resolve() != run_dir.parent.resolve() / run_dir.name:
            raise PatchError("storage_unavailable")
        if project.is_symlink() or project.is_file():
            project.unlink()
        elif project.exists():
            if project.resolve() != run_dir.resolve() / "project":
                project.rmdir()  # Windows 目录联接只删除联接本身。
                return
            shutil.rmtree(project, onerror=_remove_readonly)
    except FileNotFoundError:
        if project.exists():
            raise PatchError("storage_unavailable") from None
    except (OSError, RuntimeError) as exc:
        raise PatchError("storage_unavailable") from exc


def collect(run_dir: Path, base: str, *, allow_empty: bool = False) -> dict | None:
    """对比实际文件和原基准，忽略 Agent 的提交、暂存区、Git 配置和自行撰写的补丁。"""
    project = run_dir / "project"
    target = run_dir / _PATCH
    try:
        objects = project / ".git" / "objects"
        if not objects.is_dir() or objects.resolve() != run_dir.resolve() / "project" / ".git" / "objects":
            raise PatchError("project_git_failed")
        # 暂存对象也放在副本内，程序中断后可随副本一起清理。
        with TemporaryDirectory(dir=objects.parent) as folder:
            staging = Path(folder)
            _init(staging, base)
            env = {"GIT_WORK_TREE": str(project.resolve()),
                   "GIT_ALTERNATE_OBJECT_DIRECTORIES": '"' + objects.resolve().as_posix() + '"'}
            _git(staging, "read-tree", base, **env)
            _git(staging, "add", "--all", **env)
            data = _git(staging, "diff", "--cached", "--binary", "--full-index", "--no-renames",
                        "--no-ext-diff", "--no-textconv", base, "--", **env)
            if not data:
                target.unlink(missing_ok=True)
                if allow_empty:
                    return None
                raise PatchError("patch_empty")
            pending = staging / _PATCH
            pending.write_bytes(data)
            pending.replace(target)
    except OSError as exc:
        raise PatchError("storage_unavailable") from exc
    return {"name": "代码补丁", "kind": "file", "path": _PATCH, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def read_patch(run_dir: Path, sha256: str) -> bytes:
    file = run_dir / _PATCH
    try:
        if file.is_symlink() or not file.is_file():
            raise PatchError("artifact_changed")
        data = file.read_bytes()
    except OSError as exc:
        raise PatchError("artifact_changed") from exc
    if not data or hashlib.sha256(data).hexdigest() != sha256:
        raise PatchError("artifact_changed")
    return data


def preview(data: bytes) -> list[dict]:
    """从收取时的 --no-renames 补丁按文件拆分，二进制只显示文件头。"""
    files = []
    start = 0
    remaining = _PREVIEW_BYTES
    while start < len(data):
        if len(files) == _FILE_LIMIT:
            files[-1]["diff"] += "\n… 文件列表已截断，请下载完整补丁查看 …"
            break
        header_end = data.find(b"\n", start)
        # 每个文件头都是同一路径重复两次，文件名本身也可能含有「 b/」。
        paths = data[start + len(b"diff --git "):header_end]
        first = paths[:len(paths) // 2]
        if first.startswith(b'"'):
            first = codecs.escape_decode(first[1:-1])[0]
        path = first[2:].decode("utf-8", "replace")
        body = header_end + 1
        status = "M"
        if data.startswith(b"new file mode ", body):
            status = "A"
        elif data.startswith(b"deleted file mode ", body):
            status = "D"
        boundary = data.find(b"\ndiff --git ", body)
        end = boundary + 1 if boundary >= 0 else len(data)
        binary_at = data.find(b"\nGIT binary patch\n", body, end)
        content_end = binary_at if binary_at >= 0 else end
        stop = min(content_end, start + _FILE_BYTES, start + remaining)
        diff = data[start:stop].decode("utf-8", "replace")
        if stop < content_end:
            diff += _TRUNCATED
        files.append({"path": path, "status": status, "binary": binary_at >= 0, "diff": diff})
        remaining -= stop - start
        start = end
    return files


def create_commit(repo: Path, base: str, data: bytes, message: str) -> str:
    """只写入 Git 对象，调用方持久化提交号后才能发布分支。"""
    _check_oid(base)
    if not data:
        raise PatchError("patch_empty")
    try:
        with TemporaryDirectory() as folder:
            index = str(Path(folder) / "index")
            _git(repo, "read-tree", base, GIT_INDEX_FILE=index)
            _git(repo, "apply", "--cached", "--binary", "--whitespace=nowarn", "-", GIT_INDEX_FILE=index,
                 data=data, code="artifact_changed")
            tree = _git(repo, "write-tree", GIT_INDEX_FILE=index).decode().strip()
    except OSError as exc:
        raise PatchError("storage_unavailable") from exc
    if tree == _git(repo, "rev-parse", base + "^{tree}").decode().strip():
        raise PatchError("patch_empty")
    return _git(repo, "commit-tree", tree, "-p", base, "--no-gpg-sign",
                data=(message.rstrip() + "\n").encode("utf-8")).decode().strip()


def branch_commit(repo: Path, branch: str) -> str | None:
    ref = _branch_ref(repo, branch, "branch_invalid")
    return _refs(repo, ref).get(ref)


def publish(repo: Path, branch: str, commit: str) -> None:
    """空旧值让 Git 原子地拒绝覆盖，包括预检后被其他进程抢占的分支。"""
    _check_oid(commit)
    ref = _branch_ref(repo, branch, "branch_invalid")
    # 新建但还没有提交的分支也可能被用户的工作树占用。
    worktrees = _git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0")
    occupied = any(Path(line[7:].decode("utf-8", "replace")) == Path(ref)
                   for line in worktrees if line.startswith(b"branch "))
    if occupied and _refs(repo, ref).get(ref) != commit:
        raise PatchError("branch_exists")
    if _git(repo, "symbolic-ref", "--quiet", "--no-recurse", ref, missing_ok=True):
        raise PatchError("branch_exists")
    try:
        _git(repo, "update-ref", "--no-deref", ref, commit, "")
    except PatchError:
        refs = _refs(repo, "refs/heads")
        if refs.get(ref) == commit:
            return
        if any(Path(name).is_relative_to(ref) or Path(ref).is_relative_to(name) for name in refs):
            raise PatchError("branch_exists") from None
        raise
