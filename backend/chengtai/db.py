import json
import os
import shutil
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from time import sleep
from uuid import uuid4

from chengtai import FROZEN, learned, models, secret_store, settings, triage


MIGRATIONS = Path(__file__).parent / "migrations"
DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "chengtai.db"
_STARTUP_LOCK = Lock()


def default_path() -> Path:
    if configured := os.environ.get("CHENGTAI_DB_PATH"):
        return Path(configured)
    if FROZEN:
        # 单文件版每次都解压到临时目录，用户数据需独立于程序文件存放。
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return local / "Chengtai" / "data" / "chengtai.db"
    return DEFAULT_DB


class _Database:
    """在 Windows 上频繁开关 WAL 连接时，SQLite 偶尔把可重试的瞬时文件访问错误报成只读。

    不在事务中时换一条新连接再试，已在事务中时直接抛出，避免丢失事务状态。
    """

    def __init__(self, path: Path):
        self._path = path
        self._raw = self._open()

    def _open(self):
        raw = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys = ON")
        return raw

    def _reopen(self):
        try:
            self._raw.close()
        except sqlite3.Error:
            pass
        self._raw = self._open()

    def _retry(self, action):
        for attempt in range(6):
            try:
                return action()
            except sqlite3.OperationalError as exc:
                if "readonly" not in str(exc).lower() or self._raw.in_transaction or attempt == 5:
                    raise
                sleep(0.05 * (attempt + 1))
                self._reopen()

    def execute(self, sql, parameters=()):
        return self._retry(lambda: self._raw.execute(sql, parameters))

    def executemany(self, sql, parameters):
        return self._retry(lambda: self._raw.executemany(sql, parameters))

    def backup(self, target):
        self._raw.backup(target._raw if isinstance(target, _Database) else target)

    def __enter__(self):
        self._raw.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._raw.__exit__(exc_type, exc, tb)

    def __getattr__(self, name):
        return getattr(self._raw, name)


@contextmanager
def connect(path: Path):
    with closing(_Database(path)) as db:
        with db:
            yield db


def _backup(path: Path, version: int) -> None:
    backup = path.with_name(f"{path.stem}_v{version}_{uuid4().hex}.db")
    # 迁移连接持有写锁，用独立连接读取包含 WAL 在内的已提交快照。
    try:
        with connect(path) as source, connect(backup) as target:
            source.backup(target)
    except BaseException:
        backup.unlink(missing_ok=True)
        raise


def _execute_migration(db: sqlite3.Connection, file: Path) -> None:
    # executescript 会提前提交事务，逐句执行才能一起回滚。
    statement = ""
    for line in file.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        db.execute(statement)


def _migrate(db: sqlite3.Connection, path: Path, files: list[Path]) -> None:
    db.execute("PRAGMA foreign_keys = OFF")
    db.execute("BEGIN IMMEDIATE")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > len(files):
        raise RuntimeError("Database is newer than this application")
    # S2-1 已创建版本 5 的四张表，旧库还没有委托单的只追加约束与预算设置。
    upgrade_briefs = version == 5 and not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='briefs_append_only'",
    ).fetchone()
    if version == len(files) and not upgrade_briefs:
        return
    if version or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        _backup(path, version)
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("原库存在无效外键")
    db.create_function("uuid4", 0, lambda: str(uuid4()))
    db.create_function("sha256", 1, learned.digest)
    if upgrade_briefs:
        _init_briefs(db)
    for number, file in enumerate(files[version:], start=version + 1):
        _execute_migration(db, file)
        if number == 5:
            models.import_legacy(db)
            _init_briefs(db)
        db.execute(f"PRAGMA user_version = {number}")
    if version == 1:
        _migrate_inbox(db)
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise sqlite3.IntegrityError("迁移后存在无效外键")


def _init_briefs(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TRIGGER briefs_append_only BEFORE UPDATE ON briefs
                  BEGIN SELECT RAISE(ABORT, 'briefs_append_only'); END""")
    db.execute("""INSERT INTO settings (key, value_json, version)
                  SELECT 'default_budget', '{"max_steps":12,"max_minutes":10,"max_output_chars":20000,"max_tokens":60000}',
                         version FROM settings WHERE key='sensitive_keywords'""")


def _protect_secrets(path: Path, latest: int) -> None:
    """把旧版本以明文保存的密钥就地加密。放在迁移之前，迁移副本里就不会再有明文。"""
    changed = False
    with connect(path) as db:
        # 覆写被替换的旧值，否则明文仍留在数据库的空闲空间里。
        db.execute("PRAGMA secure_delete = ON")
        if db.execute("PRAGMA user_version").fetchone()[0] > latest:
            return
        for table, column in (("sources", "secret"), ("model_endpoints", "api_key")):
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            for row in db.execute(f"SELECT id, {column} AS value FROM {table}").fetchall():
                if secret_store.needs_protection(row["value"]):
                    if not changed:
                        db.execute("BEGIN IMMEDIATE")
                    db.execute(f"UPDATE {table} SET {column}=? WHERE id=?",
                               (secret_store.protect(row["value"]), row["id"]))
                    changed = True
    if changed:
        with connect(path) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def initialize(path: Path) -> None:
    files = sorted(MIGRATIONS.glob("*.sql"))
    if not files or any(not file.name.startswith(f"{n:03d}_") for n, file in enumerate(files, 1)):
        raise RuntimeError("数据库迁移文件缺失或编号不连续")
    path.parent.mkdir(parents=True, exist_ok=True)
    # 切换 WAL 需要独占锁，升级提交后再切换，避免备份前改写旧库。
    with _STARTUP_LOCK:
        _protect_secrets(path, len(files))
        with connect(path) as db:
            _migrate(db, path, files)
            settings.ensure_agent(db)
            settings.get(db)
        with connect(path) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("BEGIN IMMEDIATE")
            learned.load_rules(db, path)


def _migrate_inbox(db: sqlite3.Connection) -> None:
    from chengtai.items import ensure_todo

    for row in db.execute("SELECT * FROM messages"):
        sensitive = triage.protected(db, row["content"], bool(row["sensitive"]))
        category = row["category"]
        if category is None and row["origin"] is None:
            result = triage.classify(row["content"], row["source"], [])
            category = result.category
            db.execute(
                "UPDATE messages SET category=?, origin=?, reason=?, matched_term=? WHERE id=?",
                (category, result.origin, result.reason, result.term, row["id"]),
            )
        if sensitive != row["sensitive"] or category != row["category"]:
            db.execute("UPDATE messages SET sensitive=?, version=version+1 WHERE id=?", (sensitive, row["id"]))
        if category == "action":
            ensure_todo(db, row["id"], row["content"], sensitive)


BACKUP_NOTE = r"""澄台备份说明

本目录包含澄台的数据库、偏好文件、运行目录，如存在附件目录也会一并复制。
数据库含消息原文，以及邮箱授权码、GitHub Token、模型密钥和推送密钥，本备份与数据目录同等敏感。
请存放在受保护的位置，不要发送给他人，也不要放入公开的同步目录。

在 Windows 上，密钥由当前系统账号加密。恢复到其他电脑或其他系统账号后，
消息和事项仍可使用，但需要重新填写授权码、GitHub Token 和模型密钥，并重新创建推送端点。
早期版本留下的备份可能仍含明文密钥。

请先停止澄台服务，把下方的 <本备份目录> 替换为备份文件夹完整路径。
Windows 单文件版在程序所在目录执行，默认恢复到 %LOCALAPPDATA%\Chengtai\data。
  .\Chengtai.exe restore "<本备份目录>"
源码版在仓库根目录执行，默认恢复到 backend/data。
  .\backend\.venv\Scripts\python.exe -m chengtai restore "<本备份目录>"
环境变量 CHENGTAI_DB_PATH 可指定目标数据库文件。目标已有数据时，使用新的空目录，或加 --force 覆盖。
"""


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def backup(path: Path, target: Path) -> dict:
    path = Path(path)
    target = Path(target)
    if not path.is_file():
        raise FileNotFoundError(path)
    if not str(target).strip():
        raise ValueError("invalid_backup_target")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("invalid_backup_target")
    parent = path.parent
    runs = parent / "runs"
    attachments = parent / "attachments"
    if target.resolve() == parent.resolve() or _inside(target, runs) or _inside(target, attachments):
        raise ValueError("invalid_backup_target")
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = target.parent / f".{target.name}.{uuid4().hex}.tmp"
    stage.mkdir()
    try:
        created_at = datetime.now(timezone.utc).isoformat()
        with connect(path) as source, connect(stage / path.name) as destination:
            source.backup(destination)
        preferences = learned.file_path(path)
        has_preferences = preferences.is_file()
        if has_preferences:
            shutil.copy2(preferences, stage / preferences.name)
        has_runs = runs.is_dir()
        if has_runs:
            def exclude_workspace(directory, names):
                folder = Path(directory)
                if folder.parent == runs and "project" in names:
                    with connect(path) as source:
                        code = source.execute("""SELECT 1 FROM runs WHERE id=?
                                                 AND json_type(usage, '$.code_change')='object'""", (folder.name,))
                        if code.fetchone():
                            return {"project"}
                return set()

            shutil.copytree(runs, stage / "runs", ignore=exclude_workspace)
        has_attachments = attachments.is_dir()
        if has_attachments:
            shutil.copytree(attachments, stage / "attachments")
        (stage / "备份说明.txt").write_text(BACKUP_NOTE, encoding="utf-8")
        manifest = {
            "format": 1, "database": path.name,
            "preferences": preferences.name if has_preferences else None,
            "runs": "runs" if has_runs else None,
            "attachments": "attachments" if has_attachments else None,
            "created_at": created_at,
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        if target.exists():
            target.rmdir()
        stage.replace(target)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return {"target": str(target.resolve()), "database": path.name, "preferences": has_preferences,
            "runs": has_runs, "attachments": has_attachments, "created_at": created_at}


def restore(backup_dir: Path, path: Path, *, force: bool = False) -> dict:
    backup_dir = Path(backup_dir)
    path = Path(path)
    manifest_file = backup_dir / "manifest.json"
    if not backup_dir.is_dir() or not manifest_file.is_file():
        raise ValueError("invalid_backup")
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError("invalid_backup") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != 1:
        raise ValueError("invalid_backup")

    def member(key: str, *, required: bool = False) -> Path | None:
        name = manifest.get(key)
        if name is None and not required:
            return None
        if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
            raise ValueError("invalid_backup")
        item = backup_dir / name
        if not item.exists():
            raise ValueError("invalid_backup")
        return item

    source_db = member("database", required=True)
    if source_db is None or not source_db.is_file():
        raise ValueError("invalid_backup")
    prefs_name = manifest.get("preferences")
    source_prefs = member("preferences") if prefs_name is not None else None
    if source_prefs is not None and not source_prefs.is_file():
        raise ValueError("invalid_backup")
    runs_name = manifest.get("runs")
    source_runs = member("runs") if runs_name is not None else None
    if source_runs is not None and not source_runs.is_dir():
        raise ValueError("invalid_backup")
    attachments_name = manifest.get("attachments")
    source_attachments = member("attachments") if attachments_name is not None else None
    if source_attachments is not None and not source_attachments.is_dir():
        raise ValueError("invalid_backup")
    try:
        with connect(source_db) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("invalid_backup")
    except sqlite3.DatabaseError as exc:
        raise ValueError("invalid_backup") from exc
    if path.exists() and path.is_dir():
        raise ValueError("invalid_backup_target")
    parent = path.parent
    target_prefs = learned.file_path(path)
    target_runs = parent / "runs"
    target_attachments = parent / "attachments"
    managed = (path, target_prefs, target_runs, target_attachments)
    existing = next((item for item in managed if item.exists()), None)
    if not force and existing is not None:
        raise FileExistsError(str(existing))
    parent.mkdir(parents=True, exist_ok=True)
    stage = parent / f".restore-new-{uuid4().hex}"
    trash = parent / f".restore-old-{uuid4().hex}"
    stage.mkdir()
    try:
        with connect(source_db) as source, connect(stage / path.name) as target:
            source.backup(target)
        staged_prefs = stage / target_prefs.name
        has_preferences = source_prefs is not None
        if source_prefs is not None:
            shutil.copy2(source_prefs, staged_prefs)
        has_runs = source_runs is not None
        if source_runs is not None:
            shutil.copytree(source_runs, stage / "runs")
        has_attachments = source_attachments is not None
        if source_attachments is not None:
            shutil.copytree(source_attachments, stage / "attachments")
        trash.mkdir()
        moved: list[tuple[Path, Path]] = []
        placed: list[Path] = []
        try:
            for index, item in enumerate(managed):
                if item.exists():
                    saved = trash / str(index)
                    item.replace(saved)
                    moved.append((item, saved))
            for item, staged in ((path, stage / path.name), (target_prefs, staged_prefs),
                                 (target_runs, stage / "runs"), (target_attachments, stage / "attachments")):
                if staged.exists():
                    staged.replace(item)
                    placed.append(item)
        except BaseException:
            for item in placed:
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
            for item, saved in moved:
                if saved.exists():
                    saved.replace(item)
            raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(trash, ignore_errors=True)
    return {"database": str(path.resolve()), "preferences": has_preferences, "runs": has_runs,
            "attachments": has_attachments}
