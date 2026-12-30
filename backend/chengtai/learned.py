"""已生效偏好以本地文件为准，假设由独立修正现算。"""

import hashlib
import json
import os
import re
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4


LABELS = {"action": "需要处理", "wait": "可等待", "info": "无需处理"}
CATEGORIES = {label: key for key, label in LABELS.items()}
# 旧版偏好文件里的分类名，读入时换算成当前名称。
ALIASES = {"仅供参考": "info"}
STYLES = {
    "篇幅": ("简短", "适中", "详细"),
    "排版": ("单段", "分段", "分行列点"),
    "称呼": ("您好", "你好", "省略称呼"),
    "句末": ("句号", "感叹号", "问号", "省略标点"),
}
TEMPLATE = "# 澄台 · 已学习偏好\n\n## 分诊与写作\n"
MAX_BYTES = 256 * 1024
AUTO_AT = 3


class InvalidPreferences(ValueError):
    def __init__(self, line: int):
        self.line = line


class PreferenceConflict(Exception):
    pass


@dataclass(frozen=True)
class Rule:
    kind: str
    source: str
    term: str
    value: str
    effect: str = "亲口"

    @property
    def key(self) -> tuple[str, str, str]:
        return self.kind, self.source, (self.value if self.kind == "委托" else self.term).casefold()

    @property
    def evidence_key(self) -> str:
        return json.dumps(self.key, ensure_ascii=False)

    def markdown(self) -> str:
        prefix = self.kind if self.kind in ("写作", "委托") else f"{self.kind} | {self.source}"
        return f"- {prefix} | {self.term} | {self.value} | {self.effect}"


def file_path(path: Path) -> Path:
    name = "LEARNED.md" if path.name == "chengtai.db" else f"{path.name}.LEARNED.md"
    return path.with_name(name)


def digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def fingerprint(content: str) -> str:
    return digest(" ".join(content.casefold().split()))[:24]


def valid_term(term: str) -> bool:
    return 2 <= len(term) <= 32 and all(c.isprintable() and c != "|" for c in term)


def parse(content: str) -> dict[tuple[str, str, str], tuple[int, Rule]]:
    if len(content.encode("utf-8")) > MAX_BYTES or "\x00" in content:
        raise InvalidPreferences(0)
    rules = {}
    for number, line in enumerate(content.splitlines(), 1):
        text = line.strip()
        if not text or text.startswith(("#", ">")):
            continue
        fields = [field.strip() for field in text.split("|")]
        effect = "亲口"
        expected = 3 if fields[0] in ("- 写作", "- 委托") else 4
        if len(fields) == expected + 1 and fields[-1] in ("亲口", "印证"):
            effect = fields.pop()
        if len(fields) == 3 and fields[0] == "- 写作":
            _, term, value = fields
            if value not in STYLES.get(term, ()):
                raise InvalidPreferences(number)
            rule = Rule("写作", "", term, value, effect)
        elif len(fields) == 3 and fields[:2] == ["- 委托", "验收"] and fields[2] and effect == "亲口":
            rule = Rule("委托", "", "验收", fields[2])
        elif len(fields) == 4 and fields[0] in ("- 分诊", "- 同文"):
            kind, source, term, value = fields
            category = CATEGORIES.get(value) or ALIASES.get(value)
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}(?:/[^/|\s]+){0,2}", source) or category is None:
                raise InvalidPreferences(number)
            value = LABELS[category]
            if kind == "- 分诊" and not valid_term(term):
                raise InvalidPreferences(number)
            if kind == "- 同文" and not re.fullmatch(r"[a-f0-9]{24}", term):
                raise InvalidPreferences(number)
            rule = Rule(kind[2:], source, term, value, effect)
        else:
            raise InvalidPreferences(number)
        if rule.key in rules:
            raise InvalidPreferences(number)
        rules[rule.key] = (number, rule)
    return rules


def scope_path(source: str, account_id: str, chat_id: str, chat_name: str | None) -> str:
    def component(text: str) -> str:
        return "".join(c if c.isalnum() or c in "_.-:" else f"%{ord(c):04X}" for c in text)
    if source == "manual":
        # 手动粘贴每条各自成会话，但偏好与策略仍沿用来源级或可选会话名分组的历史作用域。
        chat_id = "paste" + (":" + chat_name if chat_name else "")
    return f"{source}/{component(account_id)}/{component(chat_id)}"


def message_scope(message: sqlite3.Row) -> str:
    return scope_path(message["source"], message["account_id"], message["chat_id"], message["chat_name"])


def classification_rule(message: sqlite3.Row, category: str, term: str, scope: str = "chat") -> Rule:
    path = message_scope(message)
    scopes = {"source": message["source"], "account": path.rsplit("/", 1)[0], "chat": path}
    if scope not in scopes:
        raise ValueError("invalid_scope")
    term = term.strip()
    if term:
        if not valid_term(term) or term.casefold() not in message["content"].casefold():
            raise ValueError("invalid_term")
        return Rule("分诊", scopes[scope], term, LABELS[category])
    return Rule("同文", scopes[scope], fingerprint(message["content"]), LABELS[category])


def writing_rules(previous: str, body: str) -> list[Rule]:
    text = body.strip()
    length = len(text)
    size = "简短" if length <= 60 else "适中" if length <= 200 else "详细"
    layout = "分段" if "\n" in text else "单段"
    if re.search(r"(?m)^\s*(?:[-*•]|\d+[.、])\s*\S", text):
        layout = "分行列点"
    rules = [Rule("写作", "", "篇幅", size), Rule("写作", "", "排版", layout)]
    greetings = ("您好", "你好")
    if text.startswith(greetings):
        rules.append(Rule("写作", "", "称呼", text[:2]))
    elif previous.lstrip().startswith(greetings):
        rules.append(Rule("写作", "", "称呼", "省略称呼"))
    endings = {"。": "句号", ".": "句号", "？": "问号", "?": "问号", "！": "感叹号", "!": "感叹号"}
    if text[-1] in endings or text[-1].isalnum():
        rules.append(Rule("写作", "", "句末", endings.get(text[-1], "省略标点")))
    return rules


def _active(db: sqlite3.Connection, key: str | None = None) -> dict[str, list[sqlite3.Row]]:
    sql = """SELECT * FROM learning_evidence WHERE retired=0 AND mode='once' AND rule_key LIKE '[%'"""
    params = ()
    if key is not None:
        sql += " AND rule_key=?"
        params = (key,)
    groups = {}
    for row in db.execute(sql + " ORDER BY created_at, rowid", params):
        groups.setdefault(row["rule_key"], []).append(row)
    return groups


def _candidate(rows: list[sqlite3.Row]) -> tuple[Rule, int]:
    rule = Rule(**json.loads(rows[0]["value"])["rule"])
    count = sum(1 if row["direction"] == "support" else -1 for row in rows)
    return rule, count


def retire(db: sqlite3.Connection, key: str) -> None:
    db.execute("UPDATE learning_evidence SET retired=1, pending_rules=NULL WHERE rule_key=? AND retired=0", (key,))


def record(db: sqlite3.Connection, subject_kind: str, subject_id: str, kind: str,
           rules: list[Rule], mode: str = "once") -> None:
    now = datetime.now(timezone.utc).isoformat()
    if not rules:
        db.execute(
            """INSERT INTO learning_evidence (id, rule_key, value, subject_kind, subject_id, kind, mode, direction, created_at)
               VALUES (?, ?, '{}', ?, ?, ?, ?, 'support', ?)""",
            (str(uuid4()), "metadata:" + str(uuid4()), subject_kind, subject_id, kind, mode, now),
        )
        return
    for choice in rules:
        key = choice.evidence_key
        direction = "support"
        published = False
        if mode == "always":
            retire(db, key)
            rule = replace(choice, effect="亲口")
        else:
            rows = _active(db, key).get(key, [])
            rule = replace(choice, effect="印证")
            others = [r for r in rows if (r["subject_kind"], r["subject_id"]) != (subject_kind, subject_id)]
            if others:
                rule, _ = _candidate(others)
                if choice.value != rule.value:
                    direction = "against"
            published = any(json.loads(r["value"])["published"] for r in rows)
        value = json.dumps({"rule": asdict(rule), "published": published}, ensure_ascii=False)
        db.execute(
            """INSERT INTO learning_evidence
               (id, rule_key, value, subject_kind, subject_id, kind, mode, direction, pending_rules, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(rule_key, subject_kind, subject_id) DO UPDATE SET
                  value=excluded.value, kind=excluded.kind, mode=excluded.mode, direction=excluded.direction,
                  pending_rules=excluded.pending_rules, retired=0, created_at=excluded.created_at""",
            (str(uuid4()), key, value, subject_kind, subject_id, kind, mode, direction, rule.markdown(), now),
        )


def clear_pending(db: sqlite3.Connection, message_id: str) -> None:
    db.execute(
        """UPDATE learning_evidence SET pending_rules=NULL, retired=1, value='{}'
           WHERE subject_kind='message' AND subject_id=?""", (message_id,),
    )


def clear_pending_artifacts(db: sqlite3.Connection, item_id: str) -> None:
    db.execute(
        """UPDATE learning_evidence SET pending_rules=NULL, retired=1, value='{}'
           WHERE (subject_kind='item' AND subject_id=?) OR (subject_kind='artifact'
           AND subject_id IN (SELECT id FROM artifacts WHERE item_id=?))""", (item_id, item_id),
    )


def record_artifact(db: sqlite3.Connection, artifact_id: str, rules: list[Rule], mode: str = "once") -> None:
    if rules:
        item_id = db.execute("SELECT item_id FROM artifacts WHERE id=?", (artifact_id,)).fetchone()[0]
        record(db, "item", item_id, "artifact", rules, mode)
    else:
        record(db, "artifact", artifact_id, "artifact", [], mode)


def hypotheses(db: sqlite3.Connection, rules: list[Rule]) -> list[dict]:
    active = {rule.key for rule in rules}
    result = []
    for key, rows in _active(db).items():
        rule, count = _candidate(rows)
        if rule.key in active or not 0 < count < AUTO_AT:
            continue
        result.append({"key": key, **asdict(rule), "count": count,
                       "sources": [{"kind": row["kind"], "id": row["subject_id"], "direction": row["direction"],
                                    "created_at": row["created_at"]} for row in rows]})
    return result


def hint(db: sqlite3.Connection, path: Path, message: sqlite3.Row) -> str | None:
    try:
        active = [rule for _, rule in parse(_read(file_path(path))).values()]
    except (OSError, UnicodeError, InvalidPreferences):
        return None
    scope = message_scope(message)
    text = message["content"]
    candidates = sorted(hypotheses(db, active), key=lambda h: h["source"].count("/"), reverse=True)
    for h in candidates:
        if scope != h["source"] and not scope.startswith(h["source"] + "/"):
            continue
        if ((h["kind"] == "同文" and h["term"] == fingerprint(text))
                or (h["kind"] == "分诊" and h["term"].casefold() in text.casefold())):
            return f"你曾把同类消息改成了{h['value']}（{h['count']} / {AUTO_AT}）"
    return None


def _read(file: Path) -> str:
    if not file.exists():
        return TEMPLATE
    if file.stat().st_size > MAX_BYTES:
        raise OSError("preferences_too_large")
    return file.read_text(encoding="utf-8-sig")


def preference_values(path: Path, kind: str) -> list[str]:
    try:
        rules = parse(_read(file_path(path)))
        return [rule.value for _, rule in rules.values() if rule.kind == kind]
    except (OSError, UnicodeError, InvalidPreferences):
        return []


def writing_preferences(path: Path) -> list[str]:
    return preference_values(path, "写作")


def resolve(db: sqlite3.Connection, path: Path, *, key: str, action: str, revision: str) -> None:
    text = _read(file_path(path))
    rules = [rule for _, rule in parse(text).values()]
    if digest(text) != revision or not any(h["key"] == key for h in hypotheses(db, rules)):
        raise PreferenceConflict()
    rule, _ = _candidate(_active(db, key)[key])
    retire(db, key)
    if action == "promote":
        updated = text.rstrip("\n") + "\n" + replace(rule, effect="亲口").markdown() + "\n"
        sync(db, path, content=updated, revision=revision)


def _replace(file: Path, original: str, content: str) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(dir=file.parent, delete=False, suffix=".tmp") as stream:
            temporary = Path(stream.name)
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        if _read(file) != original:
            raise PreferenceConflict()
        os.replace(temporary, file)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _merge(db: sqlite3.Connection, content: str, pending: list[sqlite3.Row]) -> str:
    current = parse(content)
    lines = content.splitlines()
    edits = {}
    for row in pending:
        if row["mode"] == "always":
            for key, (_, rule) in parse(row["pending_rules"]).items():
                edits[key] = rule
    for key, rows in _active(db).items():
        candidate, count = _candidate(rows)
        existing = current.get(candidate.key)
        if candidate.key in edits or (existing and existing[1].effect == "亲口"):
            retire(db, key)
            continue
        published = any(json.loads(row["value"])["published"] for row in rows)
        if published and not existing:
            retire(db, key)
            continue
        if count >= AUTO_AT:
            if not existing:
                edits[candidate.key] = candidate
        elif existing:
            edits[candidate.key] = None
        if count <= 0:
            retire(db, key)
        elif published != (count >= AUTO_AT) or (published and any(row["pending_rules"] for row in rows)):
            db.execute("""UPDATE learning_evidence SET value=json_set(value, '$.published', ?)
                          WHERE rule_key=? AND retired=0""", (count >= AUTO_AT, key))
    if not edits:
        return content
    for key, rule in edits.items():
        if key in current:
            number, _ = current[key]
            lines[number - 1] = rule.markdown() if rule else None
        elif rule:
            lines.append(rule.markdown())
    return "\n".join(line for line in lines if line is not None) + "\n"


def sync(db: sqlite3.Connection, path: Path, *, content: str | None = None,
         revision: str | None = None) -> dict:
    """Call in an immediate transaction to serialize editor saves and correction retries."""
    file = file_path(path)
    original = _read(file)
    if content is not None:
        if revision != digest(original):
            raise PreferenceConflict()
    pending = db.execute(
        "SELECT mode, pending_rules FROM learning_evidence WHERE pending_rules IS NOT NULL ORDER BY created_at, rowid"
    ).fetchall()
    text = content if content is not None else original
    invalid_line = None
    # 收件时允许文件故障降级为内置规则，证据的发布状态必须随失败一起回滚。
    db.execute("SAVEPOINT sync_preferences")
    try:
        text = _merge(db, text, pending)
        rules = parse(text)
        if not file.exists() or text != original:
            _replace(file, original, text)
        if pending:
            db.execute("UPDATE learning_evidence SET pending_rules=NULL WHERE pending_rules IS NOT NULL")
    except InvalidPreferences as exc:
        db.execute("ROLLBACK TO sync_preferences")
        if content is not None:
            raise
        text = original
        invalid_line = exc.line
        rules = {}
    except (OSError, UnicodeError, PreferenceConflict):
        db.execute("ROLLBACK TO sync_preferences")
        raise
    finally:
        db.execute("RELEASE sync_preferences")
    return {
        "content": text, "revision": digest(text), "invalid_line": invalid_line,
        "count": len(rules), "pending": len(pending) if invalid_line is not None else 0,
        "filename": file.name,
        "effects": {name: sum(rule.effect == name for _, rule in rules.values()) for name in ("亲口", "印证")},
        "rules": [rule for _, rule in rules.values()],
    }


def load_rules(db: sqlite3.Connection, path: Path) -> list[Rule]:
    try:
        return sync(db, path)["rules"]
    except (OSError, UnicodeError, PreferenceConflict):
        return []
