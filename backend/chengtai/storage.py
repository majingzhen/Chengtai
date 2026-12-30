"""统计本机材料，按运行目录归档已结束任务的输入副本和轨迹。"""
import os
import shutil
import stat
from collections.abc import Iterator
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from chengtai import attachments
from chengtai.db import connect


def _finished(path: Path) -> set[str]:
    if not path.is_file():
        raise FileNotFoundError(path)
    with connect(path) as db:
        rows = db.execute(
            """SELECT r.id FROM runs r
               LEFT JOIN items i ON i.id=r.item_id LEFT JOIN messages m ON m.id=r.message_id
               WHERE COALESCE(i.sensitive, m.sensitive)=0 AND (
                   r.state IN ('succeeded', 'failed', 'cancelled') OR
                   (r.state='interrupted' AND COALESCE(json_extract(r.usage, '$.session_id'), '')='')
               )"""
        )
        return {row["id"] for row in rows}


def _local_stat(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None  # 运行结束时临时副本可能刚刚清理。
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return info


def _archivable(relative: Path, finished: set[str]) -> bool:
    parts = relative.parts
    return len(parts) >= 3 and parts[0] in finished and parts[1] in ("inputs", "events")


def _files(root: Path, *, finished: set[str] | None = None) -> Iterator[tuple[Path, os.stat_result]]:
    """只遍历实际目录。归档时从入口就跳过工作副本、交付物和未结束的运行。"""
    pending = [Path()]
    while pending:
        relative = pending.pop()
        path = root / relative
        info = _local_stat(path)
        if info is None:
            continue
        if stat.S_ISREG(info.st_mode):
            if finished is None or _archivable(relative, finished):
                yield relative, info
        elif stat.S_ISDIR(info.st_mode):
            if finished is not None and len(relative.parts) == 1:
                pending.extend((relative / "events", relative / "inputs"))
                continue
            try:
                for child in path.iterdir():
                    if finished is None or relative.parts or child.name in finished:
                        pending.append(relative / child.name)
            except FileNotFoundError:
                continue


def summary(path: Path) -> dict:
    finished = _finished(path)
    database_bytes = 0
    for suffix in ("", "-wal", "-shm", "-journal"):
        info = _local_stat(path.with_name(path.name + suffix))
        if info and stat.S_ISREG(info.st_mode):
            database_bytes += info.st_size
    run_bytes = archivable_bytes = 0
    archivable_runs = set()
    for relative, info in _files(path.parent / "runs"):
        run_bytes += info.st_size
        if _archivable(relative, finished):
            archivable_runs.add(relative.parts[0])
            archivable_bytes += info.st_size
    return {
        "database_bytes": database_bytes,
        "attachment_bytes": sum(info.st_size for _, info in _files(attachments.root(path))),
        "run_bytes": run_bytes,
        "archivable_bytes": archivable_bytes,
        "archivable_runs": len(archivable_runs),
    }


def _destination(path: Path, target: Path) -> Path:
    if (not target.is_absolute() or target.suffix.lower() != ".zip" or "\x00" in str(target)
            or target.drive.startswith("\\\\") or os.path.lexists(target)):
        raise ValueError("invalid_archive_target")
    try:
        destination = target.resolve()
        if destination.is_relative_to(path.parent.resolve()) or target.is_relative_to(path.parent.absolute()):
            raise ValueError("invalid_archive_target")
    except (RuntimeError, NotADirectoryError) as exc:
        raise ValueError("invalid_archive_target") from exc
    return destination


def _write(output: ZipFile, root: Path, relative: Path, info: os.stat_result) -> None:
    file = root / relative
    entry = ZipInfo.from_file(file, (Path("runs") / relative).as_posix(), strict_timestamps=False)
    entry.compress_type = ZIP_DEFLATED
    with file.open("rb") as source:
        if not os.path.samestat(info, os.fstat(source.fileno())):
            raise OSError("运行材料已变化")
        with output.open(entry, "w") as member:
            shutil.copyfileobj(source, member)
        current = os.fstat(source.fileno())
        if info.st_mtime_ns != current.st_mtime_ns or info.st_size != current.st_size:
            raise OSError("运行材料已变化")


def archive(path: Path, target: Path) -> dict:
    destination = _destination(path, target)
    root = path.parent / "runs"
    files = _files(root, finished=_finished(path))
    first = next(files, None)
    if first is None:
        raise ValueError("archive_empty")
    included = set()
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError) as exc:
        raise ValueError("invalid_archive_target") from exc
    pending = NamedTemporaryFile(dir=destination.parent, delete=False)
    stage = Path(pending.name)
    try:
        with pending, ZipFile(pending, "w") as output:
            for relative, info in chain([first], files):
                _write(output, root, relative, info)
                included.add(relative.parts[0])
            count = len(output.filelist)
        # 压缩期间若事项改为涉密，整包撤销。
        if not included.issubset(_finished(path)):
            raise OSError("运行材料已变化")
        size = stage.stat().st_size
        # 同目录发布，不能覆盖检查后由另一次归档创建的目标。
        try:
            if os.name == "nt":
                stage.rename(destination)
            else:
                os.link(stage, destination)
        except FileExistsError as exc:
            raise ValueError("invalid_archive_target") from exc
    finally:
        stage.unlink(missing_ok=True)
    return {"target": str(destination), "runs": len(included), "files": count, "bytes": size}
