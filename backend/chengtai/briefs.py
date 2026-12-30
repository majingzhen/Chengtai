import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from chengtai import agent_cli, attachments, learned, settings, tools, triage
from chengtai.db import connect
from chengtai.items import ChangeConflict


_JSON_FIELDS = ("inputs", "deliverables", "acceptance", "constraints", "permissions")


class BriefError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1, str_strip_whitespace=True)


class MessageInput(_Fields):
    kind: Literal["message"]
    id: str


class AttachmentInput(_Fields):
    kind: Literal["attachment"]
    id: str


class UploadInput(_Fields):
    kind: Literal["upload"]
    filename: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class ProjectInput(_Fields):
    kind: Literal["project"]
    id: str
    version: int = Field(ge=1)


class FileInput(_Fields):
    kind: Literal["file"]
    path: str


class Deliverable(_Fields):
    kind: Literal["text", "file"]
    name: str


class Manual(_Fields):
    id: str
    text: str
    type: Literal["manual"]


class Automatic(_Fields):
    id: str
    text: str
    type: Literal["auto"]
    target: str
    check: Literal["contains", "not_contains", "max_chars", "file_nonempty"]
    value: str | int | None = None


class Brief(_Fields):
    version: int = Field(ge=1)
    goal: str
    inputs: list[MessageInput | FileInput | AttachmentInput | UploadInput | ProjectInput]
    deliverables: list[Deliverable] = Field(min_length=1)
    acceptance: list[Manual | Automatic] = Field(min_length=1)
    constraints: dict = Field(default_factory=dict)
    permissions: list[str]


def get(db: sqlite3.Connection, item_id: str, version: int | None = None) -> dict | None:
    row = db.execute(
        """SELECT * FROM briefs WHERE item_id=? AND (? IS NULL OR version=?)
           ORDER BY version DESC LIMIT 1""", (item_id, version, version),
    ).fetchone()
    if row is None:
        return None
    return {**row, **{key: json.loads(row[key]) for key in _JSON_FIELDS}}


def project(db: sqlite3.Connection, item: sqlite3.Row, brief: dict) -> dict | None:
    ref = next((entry for entry in brief["inputs"] if entry["kind"] == "project"), None)
    if ref is None:
        return None
    row = db.execute("SELECT * FROM projects WHERE id=?", (ref["id"],)).fetchone()
    if not row or item["project_id"] != ref["id"] or row["version"] != ref["version"] or not row["enabled"]:
        raise BriefError("project_changed")
    if not (Path(row["path"]) / ".git").exists():
        raise BriefError("project_base_invalid")
    if triage.protected_fields(settings.get(db)["sensitive_keywords"],
                               [row["name"], row["path"], row["setup_command"], row["test_command"]]):
        raise BriefError("protected")
    return dict(row)


def _stored_file(db, item, reference, keywords):
    db_path = Path(db.execute("PRAGMA database_list").fetchone()["file"])
    if reference["kind"] == "attachment":
        row = db.execute(
            """SELECT a.filename, a.sha256, m.sensitive, m.bulk, m.content, m.sender, m.chat_name
               FROM message_attachments a JOIN messages m ON m.id=a.message_id
               JOIN item_messages im ON im.message_id=m.id WHERE im.item_id=? AND a.id=?""",
            (item["id"], reference["id"]),
        ).fetchone()
        if not row:
            raise BriefError("invalid_brief")
        if row["sensitive"] or row["bulk"] or triage.protected_fields(
                keywords, [row["filename"], row["content"], row["sender"], row["chat_name"]]):
            raise BriefError("protected")
        filename, digest = row["filename"], row["sha256"]
        path = attachments.file_path(db_path, digest)
    else:
        filename, digest = attachments.clean_name(reference["filename"]), reference["sha256"]
        path = attachments.input_path(db_path, item["id"], digest)
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(attachments.root(db_path).resolve()):
        raise BriefError("input_unavailable")
    return {"kind": "file", "path": str(path), "filename": filename, "sha256": digest}


def inputs(db: sqlite3.Connection, item: sqlite3.Row, brief: dict) -> list[dict]:
    current = settings.get(db)
    keywords = current["sensitive_keywords"]
    if current["policies"]:
        linked = db.execute("""SELECT m.* FROM item_messages im JOIN messages m ON m.id=im.message_id
                               WHERE im.item_id=?""", (item["id"],))
        if any(settings.policy_for(current, learned.message_scope(row)) == "sensitive" for row in linked):
            raise BriefError("protected")
    if (triage.protected_fields(keywords, (item["title"], item["note"]), bool(item["sensitive"]))
            or triage.protected_fields(keywords, triage.text_fields(brief))):
        raise BriefError("protected")
    inputs = []
    for reference in brief["inputs"]:
        if reference["kind"] == "project":
            project(db, item, brief)
            continue
        if reference["kind"] in ("attachment", "upload"):
            inputs.append(_stored_file(db, item, reference, keywords))
            continue
        if reference["kind"] == "file":
            path = Path(reference["path"])
            if not path.is_file():
                raise BriefError("invalid_brief")
            if triage.protected_fields(keywords, (str(path),), False):
                raise BriefError("protected")
            inputs.append({"kind": "file", "path": str(path)})
            continue
        row = db.execute(
            """SELECT m.id, m.content, m.sender, m.chat_name, m.sensitive, m.bulk FROM item_messages im
               JOIN messages m ON m.id=im.message_id WHERE im.item_id=? AND m.id=?""",
            (item["id"], reference["id"]),
        ).fetchone()
        if row is None:
            raise BriefError("invalid_brief")
        if row["bulk"] or triage.protected_fields(
            keywords, (row["content"], row["sender"], row["chat_name"]), bool(row["sensitive"]),
        ):
            raise BriefError("protected")
        inputs.append({"kind": "message", "id": row["id"], "content": row["content"]})
    return inputs


def validate(db: sqlite3.Connection, item: sqlite3.Row, data: dict) -> dict:
    if item["sensitive"]:
        raise BriefError("protected")
    if item["kind"] != "task" or item["status"] in ("done", "skipped", "cancelled"):
        raise ChangeConflict("invalid_state")
    try:
        form = Brief.model_validate(data)
    except ValidationError:
        raise BriefError("invalid_brief") from None
    if item["version"] != form.version:
        raise ChangeConflict("stale_version")
    brief = form.model_dump(exclude={"version"})
    if sum(i.kind == "project" for i in form.inputs) > 1:
        raise BriefError("invalid_brief")
    if any(i.kind == "project" for i in form.inputs) and any(d.name == "代码补丁" for d in form.deliverables):
        raise BriefError("invalid_brief")
    inputs(db, item, brief)
    if form.permissions == list(tools.REGISTRY):
        if any(d.kind == "file" for d in form.deliverables) or any(i.kind != "message" for i in form.inputs):
            raise BriefError("permission_unavailable")
    else:
        name = agent_cli.agent_name(form.permissions)
        if not name or not settings.agent_enabled(db, name):
            raise BriefError("permission_unavailable")
    budget = {**settings.get(db)["default_budget"], **form.constraints}
    if not settings.valid_budget(budget) or any("\x00" in text for text in triage.text_fields(brief)):
        raise BriefError("invalid_brief")
    brief["constraints"] = budget
    names = {d.name for d in form.deliverables}
    kinds = {d.name: d.kind for d in form.deliverables}
    if (len(names) != len(form.deliverables) or len({a.id for a in form.acceptance}) != len(form.acceptance)
            or len({entry.model_dump_json() for entry in form.inputs}) != len(form.inputs)):
        raise BriefError("invalid_brief")
    for criterion in form.acceptance:
        if isinstance(criterion, Manual):
            continue
        if criterion.target not in names:
            raise BriefError("invalid_brief")
        if criterion.check == "file_nonempty":
            if criterion.value is not None or kinds[criterion.target] != "file":
                raise BriefError("invalid_brief")
        elif criterion.check == "max_chars":
            if type(criterion.value) is not int or criterion.value <= 0 or kinds[criterion.target] != "text":
                raise BriefError("invalid_brief")
        elif not isinstance(criterion.value, str) or kinds[criterion.target] != "text":
            raise BriefError("invalid_brief")
    return brief


def put(path: Path, item_id: str, data: dict) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if item is None:
            raise LookupError()
        brief = validate(db, item, data)
        revision = db.execute("SELECT COALESCE(max(version),0)+1 FROM briefs WHERE item_id=?", (item_id,)).fetchone()[0]
        now = datetime.now(timezone.utc).isoformat()
        encoded = [json.dumps(brief[key], ensure_ascii=False) for key in _JSON_FIELDS]
        db.execute(
            """INSERT INTO briefs (item_id, version, goal, inputs, deliverables, acceptance, constraints, permissions, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (item_id, revision, brief["goal"], *encoded, now),
        )
        db.execute("UPDATE items SET version=version+1, updated_at=?, touched=1 WHERE id=?", (now, item_id))
        return {"id": item_id, "version": item["version"] + 1, "brief_version": revision}
