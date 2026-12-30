import json
import sqlite3

from chengtai import review
from chengtai.learned import digest


def missed(db: sqlite3.Connection, operation: dict) -> bool:
    pins, params = operation["pins"], operation["params"]
    action = params["action"]
    expected = "done" if params["closed"] else "in_progress"
    if action == "reject":
        expected = "rejected"
    verdict = db.execute(
        """SELECT v.artifact_id, v.checklist, o.receipt FROM verdicts v
           JOIN items i ON i.id=v.item_id
           JOIN operations o ON o.id=v.operation_id
           WHERE v.operation_id=? AND v.action=? AND v.closed=? AND v.context_version=?
             AND v.run_id IS ? AND v.reason IS ? AND i.id=? AND i.status=?""",
        (operation["id"], action, params["closed"], pins["context_version"], params.get("run_id"), params.get("reason"),
         operation["target_id"], expected),
    ).fetchone()
    if verdict is None or ("checklist" in pins and json.loads(verdict["checklist"]) != pins["checklist"]):
        return True
    receipt = operation.get("receipt") or json.loads(verdict["receipt"] or "{}")
    ids = receipt.get("artifact_ids", [verdict["artifact_id"]])
    entries = pins.get("artifacts", [pins])
    if len(ids) != len(entries):
        return True
    for entry, artifact_id in zip(entries, ids):
        if entry["artifact_id"] == pins["artifact_id"] and artifact_id != verdict["artifact_id"]:
            return True
        edited = "edited_hash" in entry
        if not edited and artifact_id != entry["artifact_id"]:
            return True
        author = "user" if edited or action == "manual" else "agent"
        context = pins["context_version"] if edited else entry["context_version"]
        row = db.execute(
            """SELECT * FROM artifacts WHERE id=? AND item_id=? AND run_id IS ? AND name=? AND version=?
               AND author=? AND brief_version IS ? AND context_version=? AND sha256=?""",
            (artifact_id, operation["target_id"], params.get("run_id"), entry["name"], entry["artifact_version"] + int(edited),
             author, pins["brief_version"], context, entry.get("edited_hash", entry["sha256"])),
        ).fetchone()
        if row is None or ("kind" in entry and (entry["kind"] != row["kind"] or entry["path"] != row["path"])):
            return True
        if row["kind"] == "text":
            if row["body"] is None or digest(row["body"]) != row["sha256"]:
                return True
        elif row["kind"] != "file" or review.checked_file_size(db, row) is None:
            return True
    return False
