from pathlib import Path

from chengtai import settings, triage
from chengtai.db import connect


def pending(path: Path) -> dict:
    """只返回待处理事件的标识和跳转目标，通知文案由浏览器生成。"""
    items = []
    with connect(path) as db:
        db.execute("BEGIN")
        current = settings.get(db)
        keywords = current["sensitive_keywords"]
        for row in db.execute(
            """SELECT r.id, r.item_id, r.state, i.sensitive, i.title, i.note, r.summary,
                      json_extract(r.usage, '$.checkpoint.seq') AS seq,
                      json_extract(r.usage, '$.checkpoint.questions') AS questions
               FROM runs r JOIN items i ON i.id=r.item_id
               WHERE r.purpose='delegate' AND (r.state='waiting_human' OR (
                   r.state='succeeded' AND i.status='review'
                   AND r.attempt=(SELECT MAX(attempt) FROM runs WHERE item_id=i.id)
                   AND NOT EXISTS (SELECT 1 FROM verdicts WHERE run_id=r.id)))
               ORDER BY r.created_at, r.id"""
        ):
            waiting = row["state"] == "waiting_human"
            fields = (row["title"], row["note"], row["summary"], row["questions"])
            items.append({
                "id": f"{row['id']}:{row['seq'] or 0}" if waiting else row["id"],
                "kind": "checkpoint" if waiting else "review",
                "item_id": row["item_id"],
                "sensitive": triage.protected_fields(keywords, fields, bool(row["sensitive"])),
            })
        for row in db.execute(
            """SELECT id, version, plugin, account_id, last_ok_at FROM sources
               WHERE enabled=1 AND error_code IS NOT NULL ORDER BY id"""
        ):
            # 同一故障的重试共用标识。恢复收取或修改设置后再次出错才产生新提醒。
            items.append({
                "id": f"{row['id']}:{row['version']}:{row['last_ok_at'] or ''}",
                "kind": "source",
                "sensitive": settings.policy_for(current, row["plugin"]) == "sensitive"
                             or triage.protected_fields(keywords, (row["account_id"],)),
            })
    return {"items": items}
