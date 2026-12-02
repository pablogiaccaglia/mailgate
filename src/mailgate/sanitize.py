"""Turn a raw message into the plain text an agent reads.

Mail content is written by whoever sent the message, so it may carry instructions aimed at the agent or tricks
to hide them from the person. The agent gets plain text only: the text part when there is one, otherwise the
HTML rendered to text with scripts, styles, remote images and elements hidden by inline style removed, links
reduced to their visible text, and invisible Unicode characters (zero-width and direction controls) removed.
"""

from __future__ import annotations

import email
import email.policy
import re
from dataclasses import dataclass
from email.message import EmailMessage
from html.parser import HTMLParser

from .backend import Attachment

# Zero-width characters, direction overrides and similar marks that can hide or reorder text.
INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿­]")
HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])|opacity\s*:\s*0(?![.\d]*[1-9])"
    r"|max-height\s*:\s*0(?![.\d]*[1-9])|(?<![-\w])height\s*:\s*0(?![.\d]*[1-9])",
    re.IGNORECASE,
)
SKIP_TAGS = {"script", "style", "head", "title", "template", "noscript", "svg", "object", "iframe"}
VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "area", "base", "col", "embed", "source", "track", "wbr"}
BLOCK_TAGS = {
    "p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "section", "article",
    "header", "footer", "ul", "ol", "pre", "hr",
}


class _TextOf(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[tuple[str, bool]] = []  # (tag, hides its content)

    def _hidden(self) -> bool:
        return any(h for _, h in self.stack)

    def _newline(self) -> None:
        """Start a new line unless the text already ends with one, so adjacent blocks do not leave blank lines."""
        if not self._hidden() and self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        hides = tag in SKIP_TAGS or "hidden" in attrs or bool(HIDDEN_STYLE.search(attrs.get("style") or ""))
        if tag in BLOCK_TAGS:
            self._newline()
        if tag == "li" and not self._hidden():
            self.parts.append("- ")
        if tag in VOID_TAGS:
            return
        self.stack.append((tag, hides))

    def handle_startendtag(self, tag, attrs):
        if tag in BLOCK_TAGS:
            self._newline()

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if tag in BLOCK_TAGS:
            self._newline()

    def handle_data(self, data):
        if not self._hidden():
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextOf()
    parser.feed(html)
    parser.close()
    return tidy("".join(parser.parts))


def tidy(text: str) -> str:
    text = INVISIBLE.sub("", text).replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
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
    # The text part first; Mail saves drafts with an empty text part and the words in the HTML part, so an empty
    # text part falls through to the HTML one.
    for kind in ("plain", "html"):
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
    for part in msg.iter_attachments():
        payload = part.get_payload(decode=True)
        attachments.append(
            Attachment(tidy(part.get_filename() or "unnamed"), part.get_content_type(), len(payload) if payload else 0)
        )
    return Parsed(to, cc, text, tuple(attachments), _addresses(msg, "bcc"))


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
    for part in msg.iter_attachments():
        if tidy(part.get_filename() or "unnamed") == name:
            payload = part.get_payload(decode=True)
            return payload or None
    return None
