import hashlib
import json
import re
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser

from .sanitize import sanitize


PREFIX = re.compile(r"^\s*(回复|答复|转发|re|fw|fwd)\s*[:：]\s*", re.I)
BOUNDARY = re.compile(r"^(?:在\s*.+写道\s*[:：]|On .+ wrote:|-{2,}\s*(?:原始邮件|Original Message)\s*-{2,}|发件人\s*[:：])", re.I)
NOTIFIERS = {"noreply", "no-reply", "donotreply", "notification", "notifications", "mailer-daemon"}
MAX_CONTENT = 20000
TRUNCATED = "\n正文过长，已截断"


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.hidden += 1
        if not self.hidden and tag in ("div", "br", "p", "li", "tr", "section", "h1", "h2", "blockquote"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.hidden = max(0, self.hidden - 1)
        if not self.hidden and tag in ("p", "div", "li", "tr"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _decode(part):
    raw = part.get_payload(decode=True) or b""
    for charset in (part.get_content_charset(), "utf-8", "gb18030"):
        if charset:
            try:
                return raw.decode(charset)
            except (LookupError, UnicodeError, ValueError):
                continue
    return raw.decode("utf-8", errors="replace")


def _attachment_data(part):
    data = part.get_payload(decode=True)
    if isinstance(data, bytes):
        return data
    if part.get_content_maintype() == "message" or part.is_multipart():
        return part.as_bytes(policy=policy.default)
    return b""


def _body(message):
    names = []
    attachments = []
    alternatives = {}

    def visit(part):
        name = part.get_filename()
        if name or part.get_content_disposition() == "attachment":
            if name:
                names.append(" ".join(name.split()))
                attachments.append({
                    "filename": name, "content_type": part.get_content_type(),
                    "data": _attachment_data(part),
                })
        elif part.get_content_maintype() == "multipart" and part.is_multipart():
            for child in part.iter_parts():
                visit(child)
        elif part.get_content_type() in ("text/plain", "text/html"):
            alternatives.setdefault(part.get_content_type(), part)

    visit(message)
    decoded_html = _decode(alternatives["text/html"]) if "text/html" in alternatives else None
    text = ""
    if "text/plain" in alternatives:
        text = _decode(alternatives["text/plain"])
    elif decoded_html is not None:
        parser = _Text()
        parser.feed(decoded_html)
        parser.close()
        text = re.sub(r"\n+", "\n", "".join(parser.parts))
    lines = []
    for line in text.splitlines():
        if BOUNDARY.match(line.strip()):
            break
        if line.lstrip().startswith(">"):
            continue
        if line.strip() or (lines and lines[-1]):
            lines.append(line.rstrip())
    body = "\n".join(lines).strip()
    if names:
        body += "\n附件：" + "、".join(names)
    return body, sanitize(decoded_html) if decoded_html is not None else None, attachments


def _id(header):
    found = re.search(r"<[^<>\s]+>", header)
    return found.group() if found else next(iter(header.split()), None)


def parse(raw: bytes, account: str, received_at: datetime, *, oversized=False) -> dict:
    message = BytesParser(policy=policy.default).parsebytes(raw)

    def header(key):
        return str(message.get(key, "")).replace("\x00", "").strip()

    subject = " ".join(header("Subject").split())
    topic = subject
    replied = False
    while match := PREFIX.match(topic):
        replied |= match[1].lower() in ("re", "回复", "答复")
        topic = topic[match.end():].strip()
    sender = header("From")
    senders = getaddresses([sender])
    display, address = senders[0] if senders else ("", "")
    address = address.lower()
    recipients = [value for key in ("To", "Cc") for value in message.get_all(key, [])]
    count = sum(bool(addr) for _, addr in getaddresses(recipients))
    bulk = ("List-Unsubscribe" in message or "List-Id" in message
            or header("Precedence").lower() in ("bulk", "list", "junk")
            or ("Auto-Submitted" in message and header("Auto-Submitted").split(";", 1)[0].strip().lower() != "no")
            or address.partition("@")[0] in NOTIFIERS)
    date = header("Date")
    try:
        stamp = parsedate_to_datetime(date)
    except (ValueError, TypeError, OverflowError):
        stamp = received_at
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if oversized:
        body, body_html, attachments = "邮件过大，仅收录主题", None, []
    else:
        body, body_html, attachments = _body(message)
        body = body.replace("\x00", "")
    content = f"主题：{subject}\n\n{body}"
    if len(content) > MAX_CONTENT:
        content = content[:MAX_CONTENT - len(TRUNCATED)] + TRUNCATED
    external = _id(header("Message-ID"))
    if not external:
        data = json.dumps([date, sender, subject, body], ensure_ascii=False, separators=(",", ":"))
        external = "nomid:" + hashlib.sha256(data.encode()).hexdigest()
    parent = _id(header("In-Reply-To"))
    root = _id(header("References")) or parent
    if not root:
        root = "subject:" + topic.casefold() if replied and topic else external
    return dict(chat_id=root, external_id=external, sender_id=address, sender=display or address,
                chat_name=topic, chat_type="p2p" if count == 1 else "group", reply_to=parent,
                direction="out" if address == account.lower() else "in", msg_time=stamp.astimezone(timezone.utc).isoformat(),
                bulk=bulk, content=content, body_html=body_html, attachments=attachments)
