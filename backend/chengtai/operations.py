import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from chengtai import briefs, code_tasks, effects, failures, items, project_patch, review
from chengtai.db import connect
from chengtai.items import ChangeConflict


def _read(db: sqlite3.Connection, operation_id: str) -> dict:
    row = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
    if row is None:
        raise LookupError()
    operation = dict(row)
    for key in ("params", "pins", "receipt"):
        if row[key] is not None:
            operation[key] = json.loads(row[key])
    pins = operation["pins"]
    operation["preview"] = {
        "name": pins["name"], "version": pins["artifact_version"], "message_count": pins["message_count"],
        "closed": operation["params"]["closed"], "action": operation["params"]["action"],
    }
    if change := pins.get("code_change"):
        operation["preview"].update({key: change[key] for key in ("branch", "base", "project_name")})
    if "artifacts" in pins:
        operation["preview"]["artifacts"] = [
            {"name": entry["name"], "version": entry["artifact_version"], "edited": "edited_hash" in entry}
            for entry in pins["artifacts"]
        ]
    return operation


def get(path: Path, operation_id: str) -> dict:
    with connect(path) as db:
        return _read(db, operation_id)


def propose(path: Path, *, kind: str, target_kind: str, target_id: str, params: dict) -> dict:
    if kind != "verdict.decide" or target_kind != "item":
        raise ValueError("invalid_operation")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        target = review.target(db, target_id, params)
        pins = {
            "artifact_id": target["id"], "artifact_version": target["version"], "sha256": target["sha256"],
            "context_version": target["current_context"], "brief_version": target["brief_version"],
            "item_status": target["item_status"], "name": target["name"], "message_count": target["message_count"],
        }
        if params["action"] != "manual":
            pins["contract"] = target["current_brief"]
            pins["artifacts"] = target["artifacts"]
            pins["checklist"] = target["checklist"]
            code_tasks.pin(db, target_id, params, pins)
            selected = next(entry for entry in pins["artifacts"] if entry["artifact_id"] == pins["artifact_id"])
            if "edited_hash" in selected:
                pins["edited_hash"] = selected["edited_hash"]
        operation_id = str(uuid4())
        db.execute(
            """INSERT INTO operations (id, kind, target_kind, target_id, params, pins, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'proposed', ?)""",
            (operation_id, kind, target_kind, target_id, json.dumps(params), json.dumps(pins, ensure_ascii=False),
             datetime.now(timezone.utc).isoformat()),
        )
        return _read(db, operation_id)


def cancel(path: Path, operation_id: str) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        operation = _read(db, operation_id)
        if operation["status"] != "proposed":
            raise ChangeConflict("invalid_state")
        db.execute("UPDATE operations SET status='cancelled' WHERE id=?", (operation_id,))
        return _read(db, operation_id)


def _check_pins(db: sqlite3.Connection, operation: dict) -> None:
    pins = operation["pins"]
    target = review.target(db, operation["target_id"], operation["params"])
    if "contract" in pins and target["current_brief"] != pins["contract"]:
        raise ChangeConflict("brief_changed")
    if (target["id"] != pins["artifact_id"] or target["version"] != pins["artifact_version"]
            or target["sha256"] != pins["sha256"] or target["name"] != pins["name"]):
        raise ChangeConflict("artifact_changed")
    if target["current_context"] != pins["context_version"]:
        raise ChangeConflict("context_changed")
    if target["brief_version"] != pins["brief_version"]:
        raise ChangeConflict("brief_changed")
    if target["item_status"] != pins["item_status"]:
        raise ChangeConflict("invalid_state")
    if "artifacts" in pins:
        if target["artifacts"] != pins["artifacts"] or target["checklist"] != pins["checklist"]:
            raise ChangeConflict("artifact_changed")
    elif "artifacts" in target:
        # 升级前的提案只绑定了一份，不能据此追认同批其他交付物。
        if len(target["artifacts"]) != 1 or target["artifacts"][0].get("edited_hash") != pins.get("edited_hash"):
            raise ChangeConflict("artifact_changed")
        pins["artifacts"] = target["artifacts"]
        pins["checklist"] = target["checklist"]


def _prepare_commit(db, path: Path, operation: dict) -> None:
    pins = operation["pins"]
    change = pins["code_change"]
    repo = code_tasks.repository(db, operation["target_id"], pins)
    if project_patch.branch_commit(repo, change["branch"]):
        raise project_patch.PatchError("branch_exists")
    run_id = operation["params"]["run_id"]
    data = project_patch.read_patch(path.parent / "runs" / run_id, change["sha256"])
    change["commit"] = project_patch.create_commit(repo, change["base"], data, f"澄台 · {change['branch']}")
    # 先持久化提交编号。若更新分支后应用被关闭，重启时可按同一编号补全回执。
    db.execute("UPDATE operations SET pins=? WHERE id=?", (json.dumps(pins, ensure_ascii=False), operation["id"]))
    db.commit()


def _publish(db, operation: dict, receipt: dict) -> None:
    change = operation["pins"]["code_change"]
    repo = code_tasks.repository(db, operation["target_id"], operation["pins"])
    run_id = operation["params"]["run_id"]
    db.execute("""UPDATE runs SET usage=json_set(usage,'$.code_change.branch',?,'$.code_change.commit',?)
                  WHERE id=?""", (change["branch"], change["commit"], run_id))
    project_patch.publish(repo, change["branch"], change["commit"])
    receipt.update(branch=change["branch"], commit=change["commit"])


def recover(path: Path) -> None:
    with connect(path) as db:
        rows = db.execute("""SELECT id FROM operations WHERE status='proposed'
                             AND json_extract(pins, '$.code_change.commit') IS NOT NULL""").fetchall()
    for row in rows:
        try:
            with connect(path) as db:
                operation = _read(db, row["id"])
                change = operation["pins"]["code_change"]
                repo = code_tasks.repository(db, operation["target_id"], operation["pins"])
                published = project_patch.branch_commit(repo, change["branch"])
            if published == change["commit"]:
                confirm(path, row["id"])
        except (ChangeConflict, briefs.BriefError, project_patch.PatchError, LookupError):
            # 仓库离线、项目改动或资料变化时留给用户重新核对。
            continue


def confirm(path: Path, operation_id: str) -> dict:
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        operation = _read(db, operation_id)
        if operation["status"] in ("done", "running"):
            return {**operation, "duplicate": True}
        if operation["status"] == "cancelled":
            raise ChangeConflict("invalid_state")
        _check_pins(db, operation)
        change = operation["pins"].get("code_change")
        if change and not change.get("commit"):
            _prepare_commit(db, path, operation)
            db.execute("BEGIN IMMEDIATE")
            operation = _read(db, operation_id)
            if operation["status"] == "done":
                return {**operation, "duplicate": True}
            _check_pins(db, operation)
        claimed = db.execute(
            "UPDATE operations SET status='running' WHERE id=? AND status IN ('proposed', 'error')",
            (operation_id,),
        )
        if not claimed.rowcount:
            raise ChangeConflict("invalid_state")
        # 核对未通过时撤销决定和事项更新，在同一事务中保留失败回执。
        db.execute("SAVEPOINT decision")
        receipt = review.decide(db, operation)
        status = "done"
        error_code = None
        if effects.missed(db, {**operation, "receipt": receipt}):
            db.execute("ROLLBACK TO decision")
            status = "error"
            error_code = "effect_missed"
            receipt = failures.classify(error_code)
        elif change:
            _publish(db, operation, receipt)
        db.execute("RELEASE decision")
        db.execute(
            "UPDATE operations SET status=?, receipt=?, error_code=?, executed_at=? WHERE id=?",
            (status, json.dumps(receipt, ensure_ascii=False), error_code, datetime.now(timezone.utc).isoformat(),
             operation_id),
        )
        result = {**_read(db, operation_id), "duplicate": False}
    if status == "done" and operation["params"]["action"] in ("accept_with_edits", "reject"):
        items.sync_after_commit(path, False)
    return result
