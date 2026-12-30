from pathlib import Path
from uuid import UUID

from chengtai import learned
from chengtai.db import connect
from chengtai.inbox import Incoming, ingest
from chengtai.models import Suggester


def _chat_id(path: Path, submission_id: UUID, chat_name: str | None) -> str:
    # 重试沿用首次落库的会话；同一会话名的多次粘贴归入同一会话，未填会话名则每条独立。
    key = str(submission_id)
    with connect(path) as db:
        existing = db.execute(
            "SELECT chat_id FROM messages WHERE source='manual' AND account_id='local' AND external_id=? LIMIT 1",
            (key,),
        ).fetchone()
    if existing is not None:
        return existing["chat_id"]
    name = (chat_name or "").strip()
    if name:
        return "paste-c-" + learned.digest(name)[:16]
    return f"paste-{key}"


def submit(path: Path, submission_id: UUID, content: str, sensitive: bool = False,
           model: Suggester | None = None, *, sender: str | None = None, chat_name: str | None = None) -> dict:
    message = Incoming(
        source="manual",
        account_id="local",
        chat_id=_chat_id(path, submission_id, chat_name),
        external_id=str(submission_id),
        content=content,
        sensitive=sensitive,
        sender=sender,
        chat_name=chat_name,
    )
    return ingest(path, message, model)
