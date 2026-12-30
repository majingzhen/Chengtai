import json
import re
import secrets
import sqlite3
from dataclasses import fields
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Protocol
from uuid import uuid4

from chengtai import failures, secret_store, settings
from chengtai.db import connect
from chengtai.inbox import IdentityConflict, Incoming, ingest


ROOT = Path(__file__).parent
PACKAGE = __package__ + "."
ERRORS = ("source_unauthorized", "source_unavailable", "source_rate_limited", "source_failed")
MESSAGE_FIELDS = {f.name for f in fields(Incoming)} - {"source", "account_id", "source_sensitive"}


class ChannelPlugin(Protocol):
    def start(self, emit): ...
    def stop(self) -> None: ...
    def health(self) -> dict: ...


class SourceError(Exception):
    def __init__(self, code="source_failed", field=None):
        self.failure = failures.classify(code)
        if field:
            self.failure["message"] = f"请检查「{field}」。"
        super().__init__(code)


class State:
    def __init__(self, path, generation):
        self._path = path
        self._generation = generation

    def get(self) -> dict:
        with connect(self._path) as db:
            row = db.execute("SELECT state FROM sources WHERE id=? AND generation=? AND enabled=1",
                             self._generation).fetchone()
        if not row:
            raise SourceError("endpoint_disabled")
        return json.loads(row[0])

    def put(self, value: dict) -> None:
        data = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if not isinstance(value, dict) or len(data.encode()) > 65536:
            raise ValueError("invalid_progress")
        with connect(self._path) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("UPDATE sources SET state=? WHERE id=? AND generation=? AND enabled=1",
                              (data, *self._generation)).rowcount:
                raise SourceError("endpoint_disabled")


def _manifests():
    manifests = {}
    for file in sorted(ROOT.glob("*/manifest.json")):
        try:
            spec = json.loads(file.read_text(encoding="utf-8"))
            name = spec["id"]
            if name != file.parent.name or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
                continue
            if spec["triage"] not in ("each", "batch") or type(spec["requires_secret"]) is not bool:
                continue
            if any(type(spec.get(flag, False)) is not bool for flag in ("generated_secret", "threaded")):
                continue
            if not spec["name"] or not spec["description"] or not isinstance(spec["fields"], list):
                continue
            if all(f["name"] != "secret" and f["type"] in ("integer", "text", "select") and f["label"]
                   and (f["type"] != "select" or (f["options"] and all(
                       isinstance(option["value"], str) and option["label"] for option in f["options"])))
                   and type(f["required"]) is bool for f in spec["fields"]):
                manifests[name] = spec
        except (KeyError, TypeError, ValueError, OSError):
            continue
    return manifests


def _validate(spec, config, secret, *, adding=False):
    if spec.get("builtin") or not isinstance(config, dict):
        raise SourceError("invalid_input", "来源")
    if spec["requires_secret"] and (not secret or not secret.strip() or re.search(r"[\r\n\0]", secret)):
        raise SourceError("invalid_input", spec.get("secret_label", "密钥"))
    if config.keys() - {f["name"] for f in spec["fields"]}:
        raise SourceError("invalid_input", "配置项")
    result = {}
    for field in spec["fields"]:
        key = field["name"]
        if adding and key not in config and "initial" in field:
            result[key] = field["initial"]
        elif key in config:
            result[key] = config[key]
        elif field["required"]:
            raise SourceError("invalid_input", field["label"])
        else:
            continue
        value = result[key]
        if field["type"] == "integer":
            if (type(value) is not int or ("min" in field and value < field["min"])
                    or ("max" in field and value > field["max"])):
                raise SourceError("invalid_input", field["label"])
        else:
            if value == "" and not field["required"]:
                del result[key]
                continue
            forbidden = r"\0" if field.get("multiline") else r"[\r\n\0]"
            if (not isinstance(value, str) or re.search(forbidden, value) or not value.strip()
                    or (field["type"] == "select" and value not in {opt["value"] for opt in field["options"]})
                    or ("pattern" in field and not re.fullmatch(field["pattern"], value))):
                raise SourceError("invalid_input", field["label"])
            if field.get("lowercase"):
                result[key] = value.lower()
    if spec.get("custom_validation"):
        try:
            result = import_module(PACKAGE + spec["id"]).validate(result)
        except ValueError as exc:
            labels = {field["label"] for field in spec["fields"]}
            raise SourceError("invalid_input", str(exc) if str(exc) in labels else "配置项") from None
    return result


def _reveal(value):
    try:
        return secret_store.reveal(value)
    except secret_store.SecretUnreadable:
        raise SourceError("source_unauthorized") from None


def _source(db, source_id):
    row = db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    if row is None:
        raise LookupError()
    return row


def _public(row):
    code = row["error_code"]
    return dict(id=row["id"], plugin=row["plugin"], account_id=row["account_id"], config=json.loads(row["config"]),
                has_secret=bool(row["secret"]), enabled=bool(row["enabled"]), version=row["version"],
                state="error" if code else "running" if row["enabled"] else "stopped",
                last_ok_at=row["last_ok_at"], failure=failures.classify(code) if code else None)


class Registry:
    def __init__(self, path, model, notify):
        self.path = path
        self.model = model
        self.notify = notify
        self.specs = _manifests()
        self.channels: dict[str, ChannelPlugin] = {}
        self.lock = Lock()
        self.closed = Event()
        self.monitor = Thread(target=self._monitor, name="sources", daemon=True)

    def list(self):
        with connect(self.path) as db:
            sources = [_public(row) for row in db.execute("SELECT * FROM sources ORDER BY created_at")]
        return {"plugins": list(self.specs.values()), "sources": sources}

    def probe(self, *, id=None, plugin=None, config=None, secret=None, account_id=None):
        if id is not None:
            if any(value is not None for value in (plugin, config, secret, account_id)):
                raise SourceError("invalid_input")
            with connect(self.path) as db:
                row = _source(db, id)
            plugin, config, secret = row["plugin"], json.loads(row["config"]), _reveal(row["secret"])
        if plugin not in self.specs:
            raise SourceError("invalid_input", "来源")
        config = _validate(self.specs[plugin], config, secret, adding=id is None)
        code = "source_failed"
        try:
            result = import_module(PACKAGE + plugin).probe(config, secret)
            if result.get("ok") is True:
                return {"ok": True}
            if result.get("code") in ERRORS:
                code = result["code"]
        except Exception:
            pass
        raise SourceError(code)

    def save(self, source_id=None, *, version=None, plugin=None, account_id=None, **changes):
        with self.lock:
            with connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                adding = source_id is None
                if adding:
                    source_id = str(uuid4())
                    enabled, config = True, changes["config"]
                    if self.specs.get(plugin, {}).get("generated_secret"):
                        secret = secrets.token_urlsafe(32)
                    else:
                        secret = changes.get("secret")
                    stored = secret_store.protect(secret)
                else:
                    row = _source(db, source_id)
                    if row["version"] != version:
                        raise settings.VersionConflict()
                    if not changes or None in changes.values():
                        raise SourceError("invalid_input")
                    plugin, account_id = row["plugin"], row["account_id"]
                    enabled = changes.get("enabled", row["enabled"])
                    secret = changes.get("secret")
                    stored = secret_store.protect(secret) if "secret" in changes else row["secret"]
                    previous_config = json.loads(row["config"])
                    config = changes.get("config", previous_config)
                if adding or enabled or changes.keys() != {"enabled"}:
                    if plugin not in self.specs:
                        raise SourceError("invalid_input", "来源")
                    spec = self.specs[plugin]
                    # 只停用来源时不解密，密钥失效也能停用。
                    if not adding and "secret" not in changes:
                        secret = _reveal(stored)
                    config = _validate(spec, config, secret, adding=adding)
                    if not account_id.strip() or re.search(r"[\r\n\0]", account_id):
                        raise SourceError("invalid_input", "账号")
                    if "account_field" in spec:
                        account = config[spec["account_field"]]
                        if account_id != account and (not adding or account_id.lower() != account):
                            raise SourceError("invalid_input", "账号")
                        account_id = account
                if adding:
                    if db.execute("SELECT 1 FROM sources WHERE plugin=? AND account_id=?", (plugin, account_id)).fetchone():
                        raise SourceError("invalid_input", "账号已存在")
                    db.execute("""INSERT INTO sources (id,plugin,account_id,config,secret,enabled,generation,created_at)
                                  VALUES (?,?,?,?,?,1,1,?)""", (source_id, plugin, account_id, json.dumps(config),
                                                               stored, datetime.now(timezone.utc).isoformat()))
                else:
                    reset = any(f.get("reset_progress") and config.get(f["name"]) != previous_config.get(f["name"])
                                for f in self.specs.get(plugin, {}).get("fields", []))
                    db.execute("""UPDATE sources SET enabled=?,config=?,secret=?,generation=generation+1,
                                  state=CASE WHEN ? THEN '{}' ELSE state END,version=version+1,error_code=NULL
                                  WHERE id=?""", (enabled, json.dumps(config), stored, reset, source_id))
            self._stop(source_id)
            if enabled:
                self._start(source_id)
            with connect(self.path) as db:
                result = _public(_source(db, source_id))
            if adding and self.specs.get(plugin, {}).get("generated_secret"):
                result["secret"] = secret
            return result

    def _start(self, source_id):
        with connect(self.path) as db:
            row = _source(db, source_id)
        plugin, account = row["plugin"], row["account_id"]
        generation = (source_id, row["generation"])

        def emit(data):
            try:
                message = Incoming(plugin, account, **{k: v for k, v in data.items() if k in MESSAGE_FIELDS})
                receipt = ingest(self.path, message, self.model, generation=generation,
                                 batch=self.specs[plugin]["triage"] == "batch",
                                 threaded=self.specs[plugin].get("threaded") is True)
                self.notify()
                return receipt
            except IdentityConflict:
                return failures.classify("identity_conflict")
            except (AttributeError, TypeError, ValueError):
                return failures.classify("invalid_input")
            except sqlite3.DatabaseError as exc:
                busy = getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                return failures.classify("storage_busy" if busy else "storage_unavailable")

        code = "source_failed"
        try:
            try:
                secret = secret_store.reveal(row["secret"])
            except secret_store.SecretUnreadable:
                code = "source_unauthorized"
                raise
            config = _validate(self.specs[plugin], json.loads(row["config"]), secret)
            channel = import_module(PACKAGE + plugin).create(config, secret, State(self.path, generation))
            self.channels[source_id] = channel
            channel.start(emit)
        except Exception:
            with connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE sources SET error_code=?,generation=generation+1 WHERE id=?", (code, source_id))
            self._stop(source_id)

    def _stop(self, source_id):
        channel = self.channels.pop(source_id, None)
        if channel:
            try:
                channel.stop()
            except Exception:
                with connect(self.path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("UPDATE sources SET error_code='source_failed' WHERE id=?", (source_id,))

    def poll(self):
        with self.lock:
            for source_id, channel in self.channels.items():
                try:
                    status = channel.health()
                    code = status["error_code"]
                    if code not in ERRORS:
                        code = None if code is None and status["state"] == "running" else "source_failed"
                    stamp = status["last_ok_at"]
                    if stamp is not None:
                        stamp = datetime.fromisoformat(stamp).isoformat()
                except Exception:
                    code, stamp = "source_failed", None
                with connect(self.path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("UPDATE sources SET error_code=?,last_ok_at=coalesce(?,last_ok_at) WHERE id=?",
                               (code, stamp, source_id))

    def _monitor(self):
        while not self.closed.wait(30):
            try:
                self.poll()
            except sqlite3.DatabaseError:
                continue

    def start(self):
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            ids = db.execute("UPDATE sources SET generation=generation+1,error_code=NULL WHERE enabled=1 RETURNING id").fetchall()
        for row in ids:
            self._start(row[0])
        self.monitor.start()

    def close(self):
        self.closed.set()
        self.monitor.join()
        with self.lock:
            with connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE sources SET generation=generation+1 WHERE enabled=1")
            for source_id in list(self.channels):
                self._stop(source_id)
