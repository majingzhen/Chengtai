import hashlib
import os
import re
import sqlite3
from pathlib import Path
from uuid import uuid4


MAX_COUNT = 50
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_NAME = 200
SAFE_TYPE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}$")


def text_for_check(data: bytes) -> str:
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"
    return data.decode(encoding, "replace")


def clean_name(value) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("invalid_content")
    name = value.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not name or not name.strip(".") or len(name) > MAX_NAME:
        raise ValueError("invalid_content")
    return name


def clean_type(value) -> str:
    if not isinstance(value, str):
        return "application/octet-stream"
    media = value.partition(";")[0].strip().lower()
    return media if SAFE_TYPE.match(media) else "application/octet-stream"


def normalize(items) -> list[dict]:
    if items is None:
        return []
    if not isinstance(items, (list, tuple)) or len(items) > MAX_COUNT:
        raise ValueError("invalid_content")
    result = []
    total = 0
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid_content")
        filename = clean_name(item.get("filename"))
        content_type = clean_type(item.get("content_type", ""))
        data = item.get("data")
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("invalid_content")
        data = bytes(data)
        total += len(data)
        if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("invalid_content")
        result.append({
            "filename": filename,
            "content_type": content_type,
            "data": data,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
    return result


def root(db_path: Path) -> Path:
    return db_path.parent / "attachments"


def file_path(db_path: Path, digest: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("invalid_content")
    return root(db_path) / digest[:2] / digest


def input_path(db_path: Path, item_id: str, digest: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", item_id) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("invalid_input")
    return root(db_path) / "inputs" / item_id / digest


def save_files(db_path: Path, items: list[dict], *, item_id: str | None = None) -> list[dict]:
    for item in items:
        target = input_path(db_path, item_id, item["sha256"]) if item_id else file_path(db_path, item["sha256"])
        if target.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f"{target.name}.{uuid4().hex}.tmp")
        try:
            temp.write_bytes(item["data"])
            os.replace(temp, target)
        except OSError:
            temp.unlink(missing_ok=True)
            if not target.is_file():
                raise
    return items


def insert(db: sqlite3.Connection, message_id: str, items: list[dict]) -> None:
    for position, item in enumerate(items):
        db.execute(
            """INSERT INTO message_attachments
               (id, message_id, position, filename, content_type, size, sha256)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (str(uuid4()), message_id, position, item["filename"], item["content_type"],
             item["size"], item["sha256"]),
        )


def count(db: sqlite3.Connection, message_id: str) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM message_attachments WHERE message_id=?", (message_id,),
    ).fetchone()[0]


def _public(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in ("id", "filename", "content_type", "size")}


def for_messages(db: sqlite3.Connection, message_ids: list[str]) -> dict[str, list[dict]]:
    if not message_ids:
        return {}
    marks = ",".join("?" for _ in message_ids)
    rows = db.execute(
        f"""SELECT id, message_id, filename, content_type, size FROM message_attachments
            WHERE message_id IN ({marks}) ORDER BY message_id, position, rowid""",
        message_ids,
    ).fetchall()
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["message_id"], []).append(_public(row))
    return grouped
