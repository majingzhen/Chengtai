import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from chengtai import models, secret_store
from chengtai.db import connect
from chengtai.inbox import Incoming, ingest


WINDOW_SECONDS = 300
_PAYLOAD_STRINGS = ("chat_id", "external_id", "content", "msg_time", "sender", "sender_id", "chat_name", "reply_to")


class Rejected(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _text(payload: dict, name: str, *, required: bool = False) -> str | None:
    value = payload.get(name)
    if value is None:
        if required:
            raise Rejected("invalid_input")
        return None
    if not isinstance(value, str) or "\x00" in value or (required and not value.strip()):
        raise Rejected("invalid_input")
    return value


def _flag(payload: dict, name: str) -> bool:
    value = payload.get(name, False)
    if type(value) is not bool:
        raise Rejected("invalid_input")
    return value


def _message(payload: dict, account_id: str) -> Incoming:
    direction = payload.get("direction", "in")
    if direction not in ("in", "out", "system"):
        raise Rejected("invalid_input")
    chat_type = payload.get("chat_type")
    if chat_type is not None and chat_type not in ("p2p", "group"):
        raise Rejected("invalid_input")
    values = {name: _text(payload, name, required=name in ("chat_id", "external_id", "content"))
              for name in _PAYLOAD_STRINGS}
    if values["msg_time"] == "":
        values["msg_time"] = None
    return Incoming(
        source="push",
        account_id=account_id,
        chat_id=values["chat_id"],
        external_id=values["external_id"],
        content=values["content"],
        sensitive=_flag(payload, "sensitive"),
        msg_time=values["msg_time"],
        sender=values["sender"],
        chat_name=values["chat_name"],
        sender_id=values["sender_id"],
        chat_type=chat_type,
        reply_to=values["reply_to"],
        direction=direction,
        bulk=_flag(payload, "bulk"),
    )


def _verify(secret: str, timestamp: str | None, signature: str | None, body: bytes) -> None:
    if not secret or not isinstance(timestamp, str) or not isinstance(signature, str):
        raise Rejected("bad_signature")
    if not re.fullmatch(r"\d{1,12}", timestamp) or not re.fullmatch(r"[0-9a-fA-F]{64}", signature):
        raise Rejected("bad_signature")
    if abs(time.time() - int(timestamp)) > WINDOW_SECONDS:
        raise Rejected("bad_signature")
    expected = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.lower(), expected):
        raise Rejected("bad_signature")


def take(path: Path, endpoint_id: str, timestamp: str | None, signature: str | None, body: bytes,
         model: models.Suggester | None = None) -> dict:
    with connect(path) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT * FROM sources WHERE id=? AND plugin='push'", (endpoint_id,)).fetchone()
    if row is None:
        raise LookupError()
    try:
        secret = secret_store.reveal(row["secret"])
    except secret_store.SecretUnreadable:
        raise Rejected("bad_signature") from None
    _verify(secret or "", timestamp, signature, body)
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise Rejected("invalid_input") from exc
    if not isinstance(payload, dict):
        raise Rejected("invalid_input")
    message = _message(payload, row["account_id"])
    receipt = ingest(path, message, model, generation=(row["id"], row["generation"]))
    if receipt.get("replayed") is None:
        raise Rejected(receipt.get("code", "endpoint_disabled"))
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE sources SET last_ok_at=?, error_code=NULL WHERE id=? AND enabled=1",
                   (datetime.now(timezone.utc).isoformat(), endpoint_id))
    return receipt
