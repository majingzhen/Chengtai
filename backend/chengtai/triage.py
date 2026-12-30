import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from chengtai import settings
from chengtai.learned import CATEGORIES, Rule, fingerprint, valid_term


KEYWORDS = {
    "action": ("请确认", "请核对", "请回复"),
    "wait": ("等我通知", "待定"),
    "info": ("无需处理", "仅供参考", "周知"),
}
NEGATIONS = ("不用", "无需", "不必", "暂不")
ACKNOWLEDGEMENTS = re.compile(r"(?:收到|已收到|好的|好|谢谢|谢谢你|了解|明白|知道了|辛苦了|ok)+")


def is_material(content: str, direction: str, *, bulk: bool = False) -> bool:
    if direction != "in" or bulk:
        return False
    normalized = unicodedata.normalize("NFKC", content).casefold()
    compact = "".join(c for c in normalized if not c.isspace() and not unicodedata.category(c).startswith("P"))
    return (len(compact) > 12 or any(word in compact for words in KEYWORDS.values() for word in words)
            or not ACKNOWLEDGEMENTS.fullmatch(compact))


@dataclass(frozen=True)
class Decision:
    category: str | None = None
    reason: str = "unmatched"
    term: str | None = None

    @property
    def origin(self) -> str | None:
        if not self.category:
            return None
        return "model" if self.reason in ("model", "digest") else "rule"


def protected(db: sqlite3.Connection, content: str, marked: bool = False, *, source_sensitive: bool = False) -> bool:
    return protected_fields(settings.get(db)["sensitive_keywords"], (content,), marked or source_sensitive)


def protected_fields(keywords: list[str], fields: Iterable[str | None], marked: bool = False) -> bool:
    return marked or any(word in field for field in fields if field is not None for word in keywords)


def text_fields(data: object) -> Iterator[str]:
    if isinstance(data, str):
        yield data
    elif isinstance(data, dict):
        for key, value in data.items():
            if isinstance(key, str):
                yield key
            yield from text_fields(value)
    elif isinstance(data, (list, tuple)):
        for value in data:
            yield from text_fields(value)


def suggest_term(content: str) -> str:
    """Suggest a short topic the user can narrow or clear before saving."""
    title = re.match(r"\s*【([^】]+)】", content)
    if title and valid_term(title[1].strip()):
        return title[1].strip()
    original = content.strip()
    text = re.sub(r"^\s*主题[：:]\s*", "", original)
    first = re.split(r"[，。！？、；：,;!?\n]", text.strip(), maxsplit=1)[0]
    topic = re.sub(r"^(?:麻烦|请确认|请核对|请回复|关于|周知|无需处理|仅供参考)\s*", "", first)
    topic = re.sub(r"(?:已更新|有更新|已发布|已发送|待定)$", "", topic).strip()
    if (topic != text.strip() or text != original) and 2 <= len(topic) <= 12 and valid_term(topic):
        return topic
    return ""


def classify(content: str, source: str, preferences: list[Rule]) -> Decision:
    hits = {category: word for category, words in KEYWORDS.items() for word in words if word in content}
    if len(hits) > 1 or ("action" in hits and any(word in content for word in NEGATIONS)):
        return Decision(reason="conflict")

    matches = []
    normalized = content.casefold()
    exact = fingerprint(content) if preferences else None
    for rule in sorted(preferences, key=lambda rule: rule.source.count("/"), reverse=True):
        if rule.source != source and not source.startswith(rule.source + "/"):
            continue
        if rule.kind == "同文" and rule.term == exact:
            return Decision(CATEGORIES[rule.value], "learned_exact")
        if (rule.kind == "分诊" and rule.term.casefold() in normalized
                and (not matches or matches[0].source == rule.source)):
            matches.append(rule)
    if matches:
        if len({rule.value for rule in matches}) > 1:
            return Decision(reason="preference_conflict")
        rule = max(matches, key=lambda entry: len(entry.term))
        return Decision(CATEGORIES[rule.value], "learned", rule.term)
    if hits:
        category, word = next(iter(hits.items()))
        return Decision(category, "keyword", word)
    return Decision()
