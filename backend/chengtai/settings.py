import json
import os
import re
import sqlite3
from datetime import datetime, timezone

from chengtai import agent_cli, learned


ENDPOINT_KEYS = ("triage_endpoint_id", "delegate_endpoint_id", "summary_endpoint_id")
BUDGET_KEYS = ("max_steps", "max_minutes", "max_output_chars", "max_tokens")


class VersionConflict(Exception):
    pass


class AgentError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


_AGENT_DEFAULT = {"path": None, "enabled": False, "acknowledged_at": None}


def valid_budget(value: object) -> bool:
    # 空值表示这一项不限。
    return (isinstance(value, dict) and value.keys() in (set(BUDGET_KEYS), {*BUDGET_KEYS, "max_file_bytes"})
            and all(number is None or (type(number) is int and number > 0) for number in value.values()))


def panel_port() -> int:
    value = os.environ.get("CHENGTAI_PORT", "8000").strip()
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise ValueError("CHENGTAI_PORT")
    return int(value)


def _validate(db: sqlite3.Connection, key: str, value: object) -> None:
    if key == "policies":
        if not isinstance(value, dict):
            raise ValueError(key)
        for scope, policy in value.items():
            if (policy not in ("collect_only", "sensitive") or not isinstance(scope, str)
                    or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}(?:/[^/|\s]+/[^/|\s]+)?", scope)
                    or (policy == "collect_only" and "/" not in scope)):
                raise ValueError(key)
    elif key == "sensitive_keywords":
        if not isinstance(value, list) or any(not isinstance(word, str) or not word.strip() for word in value):
            raise ValueError(key)
    elif key == "default_budget":
        if not valid_budget(value):
            raise ValueError(key)
    elif key == "digest.min_interval_minutes":
        if type(value) is not int or value < 1:
            raise ValueError(key)
    elif key in ENDPOINT_KEYS:
        if value is not None and (not isinstance(value, str) or not db.execute(
            "SELECT 1 FROM model_endpoints WHERE id=?", (value,),
        ).fetchone()):
            raise ValueError(key)
    else:
        raise ValueError(key)


def get(db: sqlite3.Connection) -> dict:
    if db.in_transaction:
        return _read(db)
    # 端点可能被另一页删除，设置与引用校验须读取同一份快照。
    with db:
        db.execute("BEGIN")
        return _read(db)


def _read(db: sqlite3.Connection) -> dict:
    rows = {row["key"]: row for row in db.execute("SELECT key, value_json, version FROM settings")}
    result = {}
    for key in ("sensitive_keywords", *ENDPOINT_KEYS, "default_budget", "digest.min_interval_minutes"):
        if key not in rows:
            raise RuntimeError(f"缺少必需设置 {key}")
        row = rows[key]
        if row["version"] != rows["sensitive_keywords"]["version"]:
            raise RuntimeError(f"设置 {key} 版本不一致")
        try:
            result[key] = json.loads(row["value_json"])
            _validate(db, key, result[key])
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"设置 {key} 格式错误") from exc
    result["version"] = rows["sensitive_keywords"]["version"]
    policies = {}
    for key, row in rows.items():
        if key.startswith("policy:"):
            if row["version"] != result["version"]:
                raise RuntimeError("设置 policies 版本不一致")
            try:
                policies[key.removeprefix("policy:")] = json.loads(row["value_json"])
            except ValueError as exc:
                raise RuntimeError("设置 policies 格式错误") from exc
    try:
        _validate(db, "policies", policies)
    except ValueError as exc:
        raise RuntimeError("设置 policies 格式错误") from exc
    result["policies"] = policies
    return result


def put(db: sqlite3.Connection, *, version: int, **changes) -> dict:
    current = get(db)
    if current.pop("version") != version:
        raise VersionConflict()
    if not changes:
        raise ValueError("settings")
    for key, value in changes.items():
        _validate(db, key, value)
    previous = current["policies"]
    current.update(changes)
    policies = current.pop("policies")
    # 面板按一份设置做乐观锁，部分更新也要同步所有设置行的版本。
    db.executemany(
        "UPDATE settings SET value_json=?, version=version+1 WHERE key=?",
        [(json.dumps(value, ensure_ascii=False), key) for key, value in current.items()],
    )
    for scope in previous.keys() - policies.keys():
        db.execute("DELETE FROM settings WHERE key=?", ("policy:" + scope,))
    db.executemany(
        """INSERT INTO settings (key, value_json, version) VALUES (?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, version=excluded.version""",
        [("policy:" + scope, json.dumps(policy), version + 1) for scope, policy in policies.items()],
    )
    added = {scope for scope, policy in policies.items() if policy == "sensitive" and previous.get(scope) != policy}
    if added:
        from chengtai.items import strengthen_protection

        rows = db.execute("SELECT id, source, account_id, chat_id, chat_name FROM messages WHERE sensitive=0").fetchall()
        for row in rows:
            if row["source"] in added or learned.message_scope(row) in added:
                strengthen_protection(db, row["id"])
    return {"version": version + 1, "policies": policies, **current}


def ensure_agent(db: sqlite3.Connection) -> None:
    db.executemany(
        "INSERT OR IGNORE INTO settings (key, value_json, version) VALUES (?, ?, 1)",
        [(f"agent.{name}", json.dumps(_AGENT_DEFAULT)) for name in agent_cli.NAMES],
    )


def _agent_value(key: str, value: object) -> dict:
    if (not isinstance(value, dict) or value.keys() != _AGENT_DEFAULT.keys()
            or (value["path"] is not None and (not isinstance(value["path"], str) or not value["path"]))
            or type(value["enabled"]) is not bool
            or (value["acknowledged_at"] is not None and not isinstance(value["acknowledged_at"], str))):
        raise RuntimeError(f"设置 {key} 格式错误")
    if value["enabled"] and not value["path"]:
        raise RuntimeError(f"设置 {key} 格式错误")
    return value


def get_agent(db: sqlite3.Connection, name: str = "codex") -> dict:
    if name not in agent_cli.NAMES:
        raise LookupError()
    key = f"agent.{name}"
    row = db.execute("SELECT value_json, version FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        raise RuntimeError(f"缺少必需设置 {key}")
    try:
        value = _agent_value(key, json.loads(row["value_json"]))
    except ValueError as exc:
        raise RuntimeError(f"设置 {key} 格式错误") from exc
    stored = value["path"]
    if stored and agent_cli.valid_path(name, stored):
        path, source = stored, "saved"
    else:
        path = agent_cli.detect(name)
        source = "detected" if path else None
    return {"name": name, "path": path, "source": source, "enabled": bool(value["enabled"] and path),
            "acknowledged_at": value["acknowledged_at"],
            "acknowledged": value["acknowledged_at"] is not None, "version": row["version"]}


def enabled_agents(db: sqlite3.Connection) -> list[str]:
    # 事项详情只需列出可委托的 Agent，避免为未启用的工具反复扫描安装目录。
    rows = db.execute("SELECT key, value_json FROM settings WHERE key LIKE 'agent.%'")
    enabled = {row["key"] for row in rows if json.loads(row["value_json"])["enabled"]}
    return [name for name in agent_cli.NAMES if f"agent.{name}" in enabled and agent_enabled(db, name)]


def save_agent(db: sqlite3.Connection, *, path: str | None = None, enabled: bool, acknowledge_risk: bool = False,
               version: int, name: str = "codex") -> dict:
    current = get_agent(db, name)
    if current["version"] != version:
        raise VersionConflict()
    if path is None:
        selected = current["path"]
    else:
        selected = path.strip()
        if not selected or not agent_cli.valid_path(name, selected):
            raise AgentError("invalid_input")
        selected = os.path.abspath(selected)
    if enabled and not selected:
        raise AgentError("agent_unconfigured")
    if enabled and not (acknowledge_risk is True or current["acknowledged_at"] is not None):
        raise AgentError("agent_unacknowledged")
    acknowledged_at = current["acknowledged_at"]
    if acknowledge_risk is True and acknowledged_at is None:
        acknowledged_at = datetime.now(timezone.utc).isoformat()
    updated = db.execute(
        "UPDATE settings SET value_json=?, version=version+1 WHERE key=? AND version=? RETURNING version",
        (json.dumps({"path": selected, "enabled": enabled, "acknowledged_at": acknowledged_at}, ensure_ascii=False),
         f"agent.{name}", version),
    ).fetchone()
    if updated is None:
        raise VersionConflict()
    return get_agent(db, name)


def agent_enabled(db: sqlite3.Connection, name: str = "codex") -> bool:
    return get_agent(db, name)["enabled"]


def policy_for(current: dict, scope: str) -> str | None:
    policies = current["policies"]
    if policies.get(scope.split("/", 1)[0]) == "sensitive":
        return "sensitive"
    return policies.get(scope)


def set_policy(db: sqlite3.Connection, message: sqlite3.Row, policy: str) -> None:
    current = get(db)
    scope = message["source"] if policy == "sensitive" else learned.message_scope(message)
    put(db, version=current["version"], policies={**current["policies"], scope: policy})
