"""把项目副本、补丁和验收绑定到同一次委托。"""

import json
from datetime import date
from pathlib import Path

from chengtai import briefs, project_patch, projects, runs
from chengtai.db import connect
from chengtai.items import ChangeConflict


def _previous(path: Path, run: dict, project: dict) -> tuple[str, bytes] | None:
    if not run.get("feedback"):
        return None
    with connect(path) as db:
        row = db.execute(
            """SELECT r.id, r.usage, a.sha256 FROM runs r JOIN verdicts v ON v.run_id=r.id
               JOIN artifacts a ON a.run_id=r.id AND a.path='changes.patch' AND a.name='代码补丁'
               WHERE r.item_id=? AND r.attempt=? AND v.action='reject'""",
            (run["item_id"], run["attempt"] - 1),
        ).fetchone()
    change = json.loads(row["usage"]).get("code_change") if row else None
    if not change or change["project_id"] != project["id"]:
        return None
    return change["base"], project_patch.read_patch(path.parent / "runs" / row["id"], row["sha256"])


def suggested_branch(path: Path, run: dict) -> str:
    with connect(path) as db:
        issue = projects.linked_issue(db, run["item_id"])
    if issue:
        number = issue["chat_id"].rpartition("#")[2]
        if number.isascii() and number.isdecimal():
            return "fix/issue-" + number
    return f"fix/{date.today():%Y%m%d}-{run['id'][:8]}"


def prepare(path: Path, run: dict, project: dict, run_dir: Path, usage: dict) -> None:
    repo = Path(project["path"])
    change = usage.get("code_change")
    previous = None
    if change:
        if change["project_id"] != project["id"]:
            raise briefs.BriefError("project_changed")
        if usage.get("workspace_sha"):
            previous = project_patch.read_patch(run_dir, usage["workspace_sha"])
        project_patch.cleanup(run_dir)
    else:
        rejected = _previous(path, run, project)
        if rejected:
            base, previous = rejected
        else:
            base = project_patch.resolve_base(repo, project["default_branch"])
        change = {"project_id": project["id"], "project_name": project["name"], "base": base,
                  "branch": suggested_branch(path, run)}
    _, state = runs.update_usage(path, run["id"], code_change=change, workspace_ready=False)
    if state != "running":
        raise ChangeConflict("invalid_state")
    project_patch.prepare(repo, run_dir, change["base"], previous)
    runs.update_usage(path, run["id"], workspace_ready=True)


def snapshot(path: Path, run_id: str, usage: dict, *, pause: bool) -> dict | None:
    run_dir = path.parent / "runs" / run_id
    patch = project_patch.collect(run_dir, usage["code_change"]["base"], allow_empty=pause)
    runs.update_usage(path, run_id, workspace_sha=patch["sha256"] if patch else None, workspace_ready=False)
    return patch


def recover(path: Path) -> None:
    with connect(path) as db:
        rows = db.execute("SELECT id, state, usage FROM runs WHERE json_type(usage, '$.code_change')='object'").fetchall()
    for row in rows:
        folder = path.parent / "runs" / row["id"]
        if not (folder / "project").exists():
            continue
        usage = json.loads(row["usage"])
        try:
            try:
                if row["state"] == "running" and usage.get("workspace_ready"):
                    snapshot(path, row["id"], usage, pause=True)
            finally:
                project_patch.cleanup(folder)
        except project_patch.PatchError as exc:
            if row["state"] == "running":
                runs.fail(path, row["id"], exc.code)


def preview(path: Path, run_id: str) -> list[dict]:
    with connect(path) as db:
        db.execute("BEGIN")
        run = runs.get(db, run_id)
        if not run.get("code_change") or run["state"] != "succeeded":
            raise LookupError()
        patch = next((a for a in run["artifacts"] if a["name"] == "代码补丁" and a["path"] == "changes.patch"), None)
        if not patch:
            raise ChangeConflict("artifact_changed")
        data = project_patch.read_patch(path.parent / "runs" / run_id, patch["sha256"])
        return project_patch.preview(data)


def repository(db, item_id: str, pins: dict) -> Path:
    item = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    brief = briefs.get(db, item_id, pins["brief_version"])
    project = briefs.project(db, item, brief)
    if not project or project["id"] != pins["code_change"]["project_id"]:
        raise briefs.BriefError("project_changed")
    return Path(project["path"])


def pin(db, item_id: str, params: dict, pins: dict) -> None:
    row = db.execute("SELECT usage FROM runs WHERE id=?", (params["run_id"],)).fetchone()
    change = json.loads(row["usage"]).get("code_change")
    branch = params.get("branch")
    if not change or params["action"] == "reject":
        if branch is not None:
            raise project_patch.PatchError("branch_invalid")
        return
    if not branch or branch != branch.strip():
        raise project_patch.PatchError("branch_invalid")
    patch = next((a for a in pins["artifacts"] if a["name"] == "代码补丁" and a["path"] == "changes.patch"), None)
    if not patch:
        raise ChangeConflict("artifact_changed")
    pins["code_change"] = {**change, "branch": branch, "sha256": patch["sha256"]}
    repo = repository(db, item_id, pins)
    if project_patch.branch_commit(repo, branch):
        raise project_patch.PatchError("branch_exists")
