"""Turn a raw message into the plain text an agent reads.

Mail content is written by whoever sent the message, so it may carry instructions aimed at the agent, hidden from
the person who reads the same message in Mail. The agent gets plain text rendered from what Mail shows: the HTML
part when there is one (a text part can say something the HTML does not show), otherwise the text part. Rendering
drops scripts, styles, images, link targets and elements hidden by inline styles, by class or id rules in the
message's own style sheet, or by tricks such as tiny or transparent text and off-screen positions; invisible
Unicode characters are removed everywhere. This is a best effort against hiding: the structural limits (tools that
are absent, dialogs for sending and Trash) do not depend on it.
"""

from __future__ import annotations

import email
import email.policy
import re
import unicodedata
from dataclasses import dataclass
from email.message import EmailMessage
from html.parser import HTMLParser

from .backend import Attachment

# Characters that draw nothing, beyond Unicode's format category (Cf): variation selectors, Hangul fillers and
# combining grapheme joiners, which can carry or hide text.
_EXTRA_INVISIBLE = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180e\u3164\uffa0\ufe00-\ufe0f"
                              "\U000e0100-\U000e01ef]")
SKIP_TAGS = {"script", "style", "head", "title", "template", "noscript", "svg", "object", "iframe"}
VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "area", "base", "col", "embed", "source", "track", "wbr"}
BLOCK_TAGS = {
    "p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "section", "article",
    "header", "footer", "ul", "ol", "pre", "hr",
}
CELL_TAGS = {"td", "th", "tr", "table", "tbody", "thead", "tfoot"}


def strip_invisible(text: str) -> str:
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return _EXTRA_INVISIBLE.sub("", text)


def _normalise_css(css: str) -> str:
    """Lower-case CSS without comments, escapes or spaces, so `display:/**/none` and `display:\\6e one` read plainly."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"\\([0-9a-fA-F]{1,6})\s?", lambda m: chr(int(m.group(1), 16)), css)
    css = css.replace("\\", "")
    return re.sub(r"\s+", "", css.lower())


def _number(value: str) -> float | None:
    m = re.match(r"(-?\d*\.?\d+)", value)
    return float(m.group(1)) if m else None


def hides(declarations: str) -> bool:
    """True when a list of CSS declarations makes its element invisible or unreadable."""
    css = _normalise_css(declarations)
    props: dict[str, str] = {}
    for decl in css.split(";"):
        if ":" in decl:
            key, _, value = decl.partition(":")
            props[key] = value.replace("!important", "")
    def num(key):
        return _number(props.get(key, ""))
    if props.get("display") == "none" or props.get("visibility") in ("hidden", "collapse"):
        return True
    if props.get("mso-hide") == "all" or props.get("color") == "transparent":
        return True
    size = num("font-size")
    if size is not None and size <= 1:
        return True
    if num("opacity") is not None and num("opacity") <= 0.05:
        return True
    for key in ("max-height", "height", "width", "max-width"):
        if num(key) == 0 and (props.get("overflow") == "hidden" or key.startswith("max")):
            return True
    if props.get("position") in ("absolute", "fixed"):
        for key in ("left", "top", "right", "bottom", "text-indent"):
            if num(key) is not None and num(key) <= -500:
                return True
    if num("text-indent") is not None and num("text-indent") <= -500:
        return True
    if "scale(0" in props.get("transform", "") or props.get("clip-path", "").startswith(("inset(50%", "inset(100%")):
        return True
    if props.get("clip", "").startswith("rect(0") and props.get("position") in ("absolute", "fixed"):
        return True
    return False


def hidden_selectors(css: str) -> tuple[set[str], set[str]]:
    """Classes and ids that a message's own style sheet hides (simple selectors only)."""
    classes, ids = set(), set()
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        if not hides(body):
            continue
        for sel in selectors.split(","):
            sel = sel.strip()
            for m in re.finditer(r"\.([\w-]+)", sel):
                classes.add(m.group(1).lower())
            for m in re.finditer(r"#([\w-]+)", sel):
                ids.add(m.group(1).lower())
    return classes, ids


class _TextOf(HTMLParser):
    def __init__(self, hidden_classes: set[str], hidden_ids: set[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[tuple[str, bool]] = []  # (tag, hides its content)
        self.hidden_classes = hidden_classes
        self.hidden_ids = hidden_ids

    def _hidden(self) -> bool:
        return any(h for _, h in self.stack)

    def _newline(self) -> None:
        """Start a new line unless the text already ends with one, so adjacent blocks do not leave blank lines."""
        if not self._hidden() and self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def _hides(self, tag: str, attrs: dict) -> bool:
        if tag in SKIP_TAGS or "hidden" in attrs or attrs.get("aria-hidden") == "true":
            return True
        if hides(attrs.get("style") or ""):
            return True
        classes = {c.lower() for c in (attrs.get("class") or "").split()}
        return bool(classes & self.hidden_classes) or (attrs.get("id") or "").lower() in self.hidden_ids

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        hides_it = self._hides(tag, attrs)
        if tag in BLOCK_TAGS:
            self._newline()
        if tag == "li" and not self._hidden():
            self.parts.append("- ")
        if tag in VOID_TAGS:
            return
        self.stack.append((tag, hides_it))

    def handle_startendtag(self, tag, attrs):
        # Browsers ignore "/>" on an element that is not void, so <div style="display:none"/> still opens a div.
        if tag not in VOID_TAGS:
            return self.handle_starttag(tag, attrs)
        if tag in BLOCK_TAGS:
            self._newline()

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            open_tag = self.stack[i][0]
            if open_tag == tag:
                del self.stack[i:]
                break
            if open_tag in CELL_TAGS and tag not in CELL_TAGS:
                break  # an end tag does not close an element outside the table cell it appears in
        if tag in BLOCK_TAGS:
            self._newline()

    def handle_data(self, data):
        if not self._hidden():
            self.parts.append(data)


def html_to_text(html: str) -> str:
    styles = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html, flags=re.S | re.I))
    parser = _TextOf(*hidden_selectors(styles))
    parser.feed(html)
    parser.close()
    return tidy("".join(parser.parts))


def tidy(text: str) -> str:
    text = strip_invisible(text).replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def cap(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n[cut by mailgate: the message has {len(text)} characters, {limit} shown]"


@dataclass(frozen=True)
class Parsed:
    to: tuple[str, ...]
    cc: tuple[str, ...]
    text: str
    attachments: tuple[Attachment, ...]
    bcc: tuple[str, ...] = ()


def parse_rfc822(raw: bytes) -> Parsed:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)
    to = _addresses(msg, "to")
    cc = _addresses(msg, "cc")
    text = ""
    # The HTML part first, because it is what Mail shows the person; the text part when there is no HTML or it
    # renders to nothing.
    for kind in ("html", "plain"):
        body = msg.get_body(preferencelist=(kind,))
        if body is None:
            continue
        try:
            content = body.get_content()
        except (LookupError, ValueError):
            payload = body.get_payload(decode=True)
            content = payload.decode("utf-8", "replace") if payload else ""
        text = html_to_text(content) if kind == "html" else tidy(content)
        if text:
            break
    attachments = []
    for part in _attachment_parts(msg):
        payload = part.get_payload(decode=True)
        attachments.append(
            Attachment(tidy(part.get_filename() or "unnamed"), part.get_content_type(), len(payload) if payload else 0)
        )
    return Parsed(to, cc, text, tuple(attachments), _addresses(msg, "bcc"))


def _attachment_parts(msg: EmailMessage) -> list[EmailMessage]:
    """The message's attachments: what the standard library calls attachments, plus every part at any depth that
    carries a file name or is marked ``Content-Disposition: attachment``. Mail nests files inside
    ``multipart/alternative`` and ``multipart/related`` and marks images and PDFs ``inline``, where the standard
    library does not look. A send must see every one of them, or it would drop them instead of refusing."""
    parts = list(msg.iter_attachments())
    for part in msg.walk():
        if part.is_multipart() or any(part is p for p in parts):
            continue
        if part.get_content_disposition() == "attachment" or part.get_filename():
            parts.append(part)
    return parts


def _addresses(msg: EmailMessage, header: str) -> tuple[str, ...]:
    out: list[str] = []
    for value in msg.get_all(header) or []:
        addrs = getattr(value, "addresses", None)
        out.extend(str(a) for a in addrs) if addrs else out.append(str(value))
    return tuple(out)


def read_emlx(data: bytes) -> bytes:
    """The RFC 822 message inside an ``.emlx`` file: the first line gives its length in bytes."""
    first, _, rest = data.partition(b"\n")
    try:
        length = int(first.strip())
    except ValueError:
        return data
    return rest[:length]


def attachment_payload(raw: bytes, name: str) -> bytes | None:
    """The decoded bytes of the attachment called ``name``, or None when the message does not carry them."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)
    for part in _attachment_parts(msg):
        if tidy(part.get_filename() or "unnamed") == name:
            payload = part.get_payload(decode=True)
            return payload or None
    return None
