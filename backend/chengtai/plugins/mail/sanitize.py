import re
from html import escape
from html.parser import HTMLParser


MAX_HTML = 200_000

VOID = {"br", "hr", "img", "col"}
UNWRAP = {"html", "head", "body"}
# 这些标签没有结束标记，即使被丢弃也不能进入隐藏栈，否则后续正文会一直不可见。
SELF_CLOSING = {"meta", "link", "base", "input", "area", "source", "track", "param", "embed"}
DROP_CONTENT = {
    "script", "noscript", "iframe", "frame", "frameset", "object", "embed", "applet",
    "svg", "math", "template", "canvas", "audio", "video", "title", "meta", "link",
    "base", "input", "select", "textarea", "button", "option", "optgroup", "map",
    "area", "source", "track", "param", "portal",
}
ALLOWED = {
    "div", "span", "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "dl", "dt", "dd",
    "table", "thead", "tbody", "tfoot", "tr", "td", "th", "caption", "colgroup", "col",
    "a", "b", "strong", "i", "em", "u", "s", "strike", "del", "ins", "small", "big",
    "sub", "sup", "blockquote", "pre", "code", "font", "center", "img", "section",
    "article", "header", "footer", "main", "aside", "nav", "figure", "figcaption",
    "mark", "abbr", "cite", "q", "time", "address", "details", "summary", "style",
}
GLOBAL_ATTRS = {
    "class", "id", "style", "title", "dir", "lang", "align", "valign", "width", "height",
    "bgcolor", "color", "face", "size", "border", "cellpadding", "cellspacing", "colspan",
    "rowspan", "nowrap", "alt",
}
TAG_ATTRS = {
    "a": {"href", "name"},
    "img": {"src", "alt", "width", "height", "align", "border"},
    "table": {"summary"},
    "ol": {"start", "type"},
    "ul": {"type"},
    "li": {"value"},
    "details": {"open"},
    "time": {"datetime"},
}

CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
CSS_IMPORT = re.compile(r"@import\b[^;]*;?", re.I)
CSS_URL = re.compile(r"""url\s*\(\s*(['"]?)(.*?)\1\s*\)""", re.I | re.S)
CSS_EXPRESSION = re.compile(r"expression\s*\(", re.I)
CSS_SCHEME = re.compile(r"(?:javascript|vbscript)\s*:", re.I)
CSS_BEHAVIOR = re.compile(r"(?:behavior|-moz-binding)\s*:[^;{}]*;?", re.I)
CSS_END = re.compile(r"</style", re.I)
SAFE_DATA_IMAGE = re.compile(r"^data:image/(?:png|jpe?g|gif|webp);base64,[a-z0-9+/=\s]+$", re.I)
SAFE_HREF = re.compile(r"^(?:https?://|mailto:|tel:|#[\w.:-]*$)", re.I)


def clean_css(value: str) -> str:
    value = CSS_COMMENT.sub("", value)
    value = CSS_IMPORT.sub("", value)

    def url(match):
        target = match.group(2).strip()
        return match.group(0) if SAFE_DATA_IMAGE.match(target) else "none"

    value = CSS_URL.sub(url, value)
    value = CSS_EXPRESSION.sub("(", value)
    value = CSS_SCHEME.sub("blocked:", value)
    value = CSS_BEHAVIOR.sub("", value)
    return CSS_END.sub("", value)


def _clean_href(value: str) -> str | None:
    value = "".join(ch for ch in value if ord(ch) > 31 and ord(ch) != 127).strip()
    return value if SAFE_HREF.match(value) else None


def _clean_attrs(tag: str, attrs: list[tuple[str, str | None]]) -> str:
    result = []
    seen = set()
    for name, value in attrs:
        name = name.lower()
        if name in seen or value is None:
            continue
        if name not in GLOBAL_ATTRS and name not in TAG_ATTRS.get(tag, ()):
            continue
        seen.add(name)
        if name == "style":
            value = clean_css(value)
            if not value.strip():
                continue
        elif name == "href":
            value = _clean_href(value)
            if value is None:
                continue
        elif name == "src":
            value = value.strip()
            if not SAFE_DATA_IMAGE.match(value):
                continue
        elif name == "id":
            value = re.sub(r"[^\w.:-]", "", value)[:128]
            if not value:
                continue
        result.append(f' {name}="{escape(value, quote=True)}"')
    if tag == "a" and any(part.startswith(' href="') for part in result):
        result.append(' target="_blank" rel="noopener noreferrer"')
    return "".join(result)


class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.hidden = []
        self.style = 0
        self.in_head = 0

    def _attrs(self, tag, attrs):
        return _clean_attrs(tag, attrs)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self.hidden:
            if tag in DROP_CONTENT and tag not in SELF_CLOSING:
                self.hidden.append(tag)
            return
        if tag in DROP_CONTENT:
            if tag not in SELF_CLOSING:
                self.hidden.append(tag)
            return
        if tag == "style":
            self.out.append("<style>")
            self.style += 1
            return
        if tag in UNWRAP:
            if tag == "head":
                self.in_head += 1
            return
        if tag not in ALLOWED:
            return
        if tag == "img" and not any(name == "src" for name, _ in attrs):
            return
        cleaned = self._attrs(tag, attrs)
        if tag == "img" and ' src="' not in cleaned:
            return
        self.out.append(f"<{tag}{cleaned}>")

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self.hidden or tag in DROP_CONTENT:
            return
        if tag == "style":
            return
        if tag in VOID:
            self.handle_starttag(tag, attrs)
            return
        if tag in UNWRAP or tag not in ALLOWED:
            return
        cleaned = self._attrs(tag, attrs)
        if tag == "img" and ' src="' not in cleaned:
            return
        self.out.append(f"<{tag}{cleaned}></{tag}>")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.hidden:
            if tag in DROP_CONTENT and self.hidden[-1] == tag:
                self.hidden.pop()
            return
        if tag == "style":
            if self.style:
                self.style -= 1
                self.out.append("</style>")
            return
        if tag in UNWRAP:
            if tag == "head" and self.in_head:
                self.in_head -= 1
            return
        if tag in VOID or tag not in ALLOWED:
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.hidden:
            return
        if self.style:
            self.out.append(clean_css(data))
            return
        if self.in_head and not data.strip():
            return
        self.out.append(escape(data.replace("\x00", ""), quote=False))

    def handle_entityref(self, name):
        if self.hidden:
            return
        if self.style:
            self.out.append(f"&{name};")
            return
        self.out.append(escape(f"&{name};", quote=False))

    def handle_charref(self, name):
        if self.hidden:
            return
        if self.style:
            self.out.append(f"&#{name};")
            return
        self.out.append(escape(f"&#{name};", quote=False))

    def handle_comment(self, data):
        return

    def handle_decl(self, decl):
        return

    def handle_pi(self, data):
        return

    def unknown_decl(self, data):
        return


def sanitize(raw: str) -> str | None:
    parser = _Sanitizer()
    parser.feed(raw.replace("\x00", ""))
    parser.close()
    result = "".join(parser.out).strip()
    if not result or len(result) > MAX_HTML:
        return None
    return result
