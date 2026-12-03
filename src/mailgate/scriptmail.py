"""The scripting read path: every read goes through Mail's scripting, so macOS's Automation consent is enough.

Mail's scripting is slow and has no search, so this backend scans a bounded window instead of querying:

- A search reads the newest ``SCAN_LIMIT`` messages of each mailbox it covers, in pages of ``PAGE_SIZE`` by index
  range, with one request per field for the whole page (``page.applescript``). Filters run here, in Python.
- Without a named mailbox a search covers the inbox of each account in the query's scope. With ``drafts=True`` it
  covers the Drafts mailbox instead, and a conversation lookup covers the mailboxes its messages were listed from.
- A message is known only through a listing. Every summary a search returns is kept in memory with the account and
  mailbox it was listed from, and ``summary`` answers only from that memory. A row id is never looked up in a
  mailbox the listing did not report.
- Mail's scripting reports a Gmail message as being in All Mail whichever mailbox it was listed from, so the
  summary names the mailbox of the listing and ``knows_labels`` is False. Single messages of a Gmail account are
  addressed through All Mail, because addressing one through INBOX makes Mail resolve the whole inbox.

On a mailbox of about 86,000 messages every request costs several seconds whatever the range, so a page is limited
to the fields a summary needs (message size is not read and is reported as 0) and costs about 40 s there; on
mailboxes of a few thousand messages or fewer it costs a second or less (measured 3 Dec 2026).

Handles use Mail's message ``id`` as the row, and a number derived from the RFC ``Message-ID`` header as the gid.
Filters the scripting path cannot answer (``recipient`` and any unknown key of ``Query.extra``) make a search return
nothing: a filter that is silently dropped would widen the answer.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parseaddr

from .backend import Account, Backend, Mailbox, MailError, Message, Query, Summary
from .index import message_from_script
from .sanitize import tidy
from .scripts import run_script

GMAIL_PARENTS = ("[Gmail]/", "[Google Mail]/")

# Mail's scripting gives no role for a mailbox, so the roles Mail itself does not hide are recognised by name.
# Each set holds the lower-case names Gmail, IMAP servers and Exchange use in the languages seen so far; a mailbox
# with another name is not recognised. A Gmail account whose All Mail has another name is addressed through the
# mailbox it was listed from (slower), and an account whose Drafts has another name lists no drafts.
INBOX_NAMES = frozenset({
    "inbox", "posta in arrivo", "posteingang", "boîte de réception", "boite de reception", "bandeja de entrada",
    "caixa de entrada", "postvak in", "inkorgen", "indbakke",
})
DRAFTS_NAMES = frozenset({
    "drafts", "bozze", "entwürfe", "brouillons", "borradores", "rascunhos", "concepten", "utkast", "kladder",
})
ALL_MAIL_NAMES = frozenset({
    "all mail", "tutti i messaggi", "alle nachrichten", "tous les messages", "todos", "todo el correo",
    "todos os e-mails", "alle berichten", "all e-post", "al post",
})

_PREFIX = re.compile(r"^\s*(?:re|r|fwd|fw|i|inoltro)\s*:\s*", re.IGNORECASE)


def normalise_subject(subject: str) -> str:
    """The subject without leading reply and forward markers, whitespace collapsed, lower case."""
    text = subject
    while True:
        stripped = _PREFIX.sub("", text, count=1)
        if stripped == text:
            break
        text = stripped
    return re.sub(r"\s+", " ", text).strip().lower()


def _digest(text: str) -> int:
    # Handles carry the gid in at most 15 decimal digits (gate.HANDLE), so the hash is folded below 10**15.
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16) % 10**15 or 1


def gid_for(rfc_id: str, account: str, row: int) -> int:
    """A positive number stable for one RFC ``Message-ID``; a message without one is keyed by its row."""
    key = rfc_id.strip().strip("<>").strip()
    return _digest("mid:" + key) if key else _digest(f"row:{account}:{row}")


def conversation_for(subject: str) -> int:
    return _digest("subject:" + normalise_subject(subject))


def _leaf(path: str) -> tuple[bool, str] | None:
    """(is a Gmail system folder, lower-case name) of a top-level mailbox or a Gmail system folder, else None."""
    for parent in GMAIL_PARENTS:
        if path.startswith(parent):
            rest = path[len(parent):]
            return (True, rest.lower()) if rest and "/" not in rest else None
    return (False, path.lower()) if "/" not in path else None


def _is_gmail(paths: list[str]) -> bool:
    return any(p.startswith(GMAIL_PARENTS) for p in paths)


def _is_drafts(path: str) -> bool:
    leaf = _leaf(path)
    return leaf is not None and leaf[1] in DRAFTS_NAMES


def _is_all_mail(path: str) -> bool:
    leaf = _leaf(path)
    return leaf is not None and leaf[0] and leaf[1] in ALL_MAIL_NAMES


def _is_inbox(path: str) -> bool:
    leaf = _leaf(path)
    return leaf is not None and not leaf[0] and leaf[1] in INBOX_NAMES


def _kind(account_type: str) -> str:
    t = account_type.lower()
    if "icloud" in t:
        return "icloud"
    if "imap" in t:
        return "imap"
    if "ews" in t or "exchange" in t:
        return "exchange"
    if "pop" in t:
        return "pop"
    return "other"


@dataclass
class _Entry:
    summary: Summary
    account: str
    path: str  # the mailbox the message was listed from
    rfc_id: str


class ScriptMail:
    read_path = "scripts"
    knows_labels = False

    SCAN_LIMIT = 200
    PAGE_SIZE = 50
    LAYOUT_SECONDS = 60.0
    CACHE_LIMIT = 20_000
    PAGE_TIMEOUT = 240.0

    def __init__(self, runner=run_script, clock=time.monotonic):
        self._run = runner
        self._clock = clock
        self._accounts: tuple[float, dict[str, Account]] | None = None
        self._trees: dict[str, tuple[float, list[str]]] = {}
        self._cache: OrderedDict[int, _Entry] = OrderedDict()
        self._moved_to: dict[str, list[str]] = {}  # account -> mailboxes this process moved messages into, newest last

    # layout ---------------------------------------------------------------------------------------------------
    def _tree(self, account: str) -> list[str]:
        now = self._clock()
        hit = self._trees.get(account)
        if hit is not None and now - hit[0] < self.LAYOUT_SECONDS:
            return hit[1]
        paths = [str(p) for p in self._run("mailboxes.js", account)]
        self._trees[account] = (now, paths)
        return paths

    def _account_map(self) -> dict[str, Account]:
        """Accounts by name. An account is Gmail when its mailbox list holds a ``[Gmail]/`` or ``[Google Mail]/``
        folder (Mail reports a Gmail account as plain IMAP, so its type cannot tell)."""
        now = self._clock()
        if self._accounts is not None and now - self._accounts[0] < self.LAYOUT_SECONDS:
            return self._accounts[1]
        raw = self._run("accounts.js")
        names = [item["name"] for item in raw]
        out: dict[str, Account] = {}
        for item in raw:
            if names.count(item["name"]) > 1:
                continue  # two accounts with one name cannot be told apart by the policy: neither is used
            kind = _kind(str(item.get("type", "")))
            if kind == "imap" and _is_gmail(self._tree(item["name"])):
                kind = "gmail"
            out[item["name"]] = Account(item["name"], str(item["id"]).upper(), kind, tuple(item.get("addresses") or ()))
        self._accounts = (now, out)
        return out

    def accounts(self) -> list[Account]:
        return list(self._account_map().values())

    def mailboxes(self, account: str) -> list[Mailbox]:
        if account not in self._account_map():
            return []
        unread = self._run("unread.js", account)
        # Gmail's All Mail is not offered: scripts cannot see a message's labels, so a message trashed or marked as
        # spam a moment ago, still in Mail's local All Mail, would pass as an All Mail message. (Mail's index on the
        # development Mac held no Spam or Trash message in All Mail on 3 Dec 2026; this does not rely on it.) The
        # path is still used internally to address single Gmail messages.
        out = [
            Mailbox(account, path, 0, int(unread.get(path, 0)), all_mail=False)
            for path in self._tree(account) if not _is_all_mail(path)
        ]
        return sorted(out, key=lambda m: m.path.lower())

    def _drafts_path(self, account: str) -> str | None:
        return next((p for p in self._tree(account) if _is_drafts(p)), None)

    def _all_mail_path(self, account: str) -> str | None:
        return next((p for p in self._tree(account) if _is_all_mail(p)), None)

    # listing --------------------------------------------------------------------------------------------------
    def _targets(self, query: Query) -> list[tuple[str, str]]:
        """The (account, mailbox) pairs a search scans; only mailboxes in the scope of their account."""
        known = self._account_map()
        if query.mailbox is not None:
            account, path = query.mailbox
            if account in known and path in query.scope.get(account, frozenset()):
                return [(account, path)]
            return []
        if query.conversation is not None:
            seen = sorted({
                (e.account, e.path) for e in self._cache.values()
                if e.summary.conversation == query.conversation and e.path in query.scope.get(e.account, frozenset())
            })
            if seen:
                return seen
        out: list[tuple[str, str]] = []
        for account, visible in query.scope.items():
            if account not in known:
                continue
            tree = self._tree(account)
            if query.drafts is True:
                chosen = [p for p in tree if _is_drafts(p) and p in visible][:1]
            else:
                chosen = sorted((p for p in tree if _is_inbox(p) and p in visible), key=lambda p: p != "INBOX")[:1]
            out += [(account, p) for p in chosen]
        return out

    def _summary(self, fields: list, account: str, path: str, drafts: str | None) -> tuple[Summary, str]:
        row, rfc_id, subject, sender, date, read, flagged, attachments = fields
        name, address = parseaddr(str(sender or ""))
        stamp = datetime.fromtimestamp(float(date), tz=UTC) if date else None
        subject = tidy(str(subject or ""))
        return Summary(
            row=int(row),
            gid=gid_for(str(rfc_id or ""), account, int(row)),
            account=account,
            mailboxes=(path,),
            subject=subject,
            sender_name=tidy(name),
            sender_address=tidy(address),
            date_received=stamp,
            read=bool(read),
            flagged=bool(flagged),
            has_attachments=int(attachments or 0) > 0,
            conversation=conversation_for(subject),
            is_draft=drafts is not None and path == drafts,
        ), str(rfc_id or "")

    def _page(self, account: str, path: str, first: int) -> list[list]:
        last = first + self.PAGE_SIZE - 1
        rows = self._run("page.applescript", account, path, str(first), str(last), timeout=self.PAGE_TIMEOUT)
        if not isinstance(rows, list) or len(rows) > self.PAGE_SIZE or any(
            not isinstance(r, list) or len(r) != 8 for r in rows
        ):
            raise MailError("Mail's answer could not be read")
        return rows

    def _scan(self, query: Query, stop_after: int | None) -> list[tuple[Summary, str]]:
        """Matches of the query in the scanned window of every target mailbox, with their RFC ids, unordered."""
        if query.recipient or query.extra:
            return []  # filters this path cannot answer: nothing, never an unfiltered list
        found: list[tuple[Summary, str]] = []
        for account, path in self._targets(query):
            drafts = self._drafts_path(account)
            if query.drafts is not None and (path == drafts) != query.drafts:
                continue
            kept = 0
            for first in range(1, self.SCAN_LIMIT + 1, self.PAGE_SIZE):
                rows = self._page(account, path, first)
                for fields in rows:
                    item = self._summary(fields, account, path, drafts)
                    if _matches(query, item[0]):
                        found.append(item)
                        kept += 1
                if len(rows) < self.PAGE_SIZE or (stop_after is not None and kept >= stop_after):
                    break
        return found

    def _remember(self, summary: Summary, account: str, path: str, rfc_id: str) -> None:
        self._cache[summary.row] = _Entry(summary, account, path, rfc_id)
        self._cache.move_to_end(summary.row)
        while len(self._cache) > self.CACHE_LIMIT:
            self._cache.popitem(last=False)

    # Backend --------------------------------------------------------------------------------------------------
    def search(self, query: Query) -> list[Summary]:
        want = max(query.offset, 0) + query.limit
        found = self._scan(query, None if query.oldest_first else want)
        stamp = datetime.min.replace(tzinfo=UTC)
        found.sort(key=lambda item: (item[0].date_received or stamp, item[0].row), reverse=not query.oldest_first)
        page = found[max(query.offset, 0):want]
        for summary, rfc_id in page:
            self._remember(summary, summary.account, summary.mailboxes[0], rfc_id)
        return [s for s, _ in page]

    def count(self, query: Query) -> int:
        return len(self._scan(query, None))

    def _address(self, entry: _Entry) -> str:
        """The mailbox a script addresses the message through: All Mail for Gmail, else where it was listed."""
        if self._account_map().get(entry.account, Account("", "", "other")).kind == "gmail":
            return self._all_mail_path(entry.account) or entry.path
        return entry.path

    def summary(self, row: int) -> Summary | None:
        entry = self._cache.get(row)
        if entry is None:
            return None
        try:
            fields = self._run("one.js", entry.account, self._address(entry), str(row), timeout=60.0)
            fresh, rfc_id = self._summary(fields, entry.account, entry.path, self._drafts_path(entry.account))
        except (MailError, ValueError, TypeError):
            self._cache.pop(row, None)
            return None
        if fresh.row != row:
            self._cache.pop(row, None)
            return None
        self._remember(fresh, entry.account, entry.path, rfc_id or entry.rfc_id)
        return fresh

    def rows_for_gid(self, gid: int, account: str) -> list[int]:
        """Rows of the message with this gid in the mailboxes this process last moved messages into.

        A move on an IMAP server gives the message a new id in its new mailbox, and only the RFC Message-ID (hashed
        into the gid) stays, so the moved copy is looked for by gid in the scanned window of those mailboxes. Every
        mailbox searched is one the gate let a move target, so it is visible."""
        rows = {r for r, e in self._cache.items() if e.account == account and e.summary.gid == gid}
        for path in reversed(self._moved_to.get(account, [])):
            drafts = self._drafts_path(account)
            for first in range(1, self.SCAN_LIMIT + 1, self.PAGE_SIZE):
                page = self._page(account, path, first)
                for fields in page:
                    summary, rfc_id = self._summary(fields, account, path, drafts)
                    if summary.gid == gid:
                        self._remember(summary, account, path, rfc_id)
                        rows.add(summary.row)
                if len(page) < self.PAGE_SIZE:
                    break
            if rows:
                break
        return sorted(rows)

    def _entry(self, row: int) -> _Entry:
        entry = self._cache.get(row)
        if entry is None:
            raise MailError("the message is not available; search again")
        return entry

    def message(self, row: int, max_chars: int) -> Message:
        entry = self._entry(row)
        summary = self.summary(row)
        if summary is None:
            raise MailError("the message is not available; search again")
        result = self._run("message.js", entry.account, self._address(entry), str(row))
        return message_from_script(summary, result, max_chars)

    # changes --------------------------------------------------------------------------------------------------
    def script_mailbox(self, row: int) -> str:
        return self._address(self._entry(row))

    def mark(self, account: str, row: int, read: bool | None, flagged: bool | None, mailbox: str | None = None) -> None:
        flag = {True: "1", False: "0", None: ""}
        if row in self._cache:
            via = self.script_mailbox(row)
        elif mailbox:
            via = self._address(_Entry(None, account, mailbox, ""))  # type: ignore[arg-type]
        else:
            raise MailError("the message is not available; search again")
        self._run("mark.js", account, via, str(row), flag[read], flag[flagged], writes_account=account)

    def move(self, account: str, row: int, via: str, target: str) -> None:
        self._run("move.js", account, via, str(row), target, writes_account=account)
        recent = [p for p in self._moved_to.get(account, []) if p != target][-4:]
        self._moved_to[account] = [*recent, target]

    def create_mailbox(self, account: str, path: str) -> bool:
        result = self._run("create_mailbox.applescript", account, path, writes_account=account)
        self._trees.pop(account, None)
        self._accounts = None
        return bool(result.get("created"))

    def save_draft(
        self, account: str, sender: str, subject: str, body: str, to: list[str], cc: list[str], bcc: list[str]
    ) -> None:
        self._run("draft.applescript", sender, subject, body, "\n".join(to), "\n".join(cc), "\n".join(bcc),
                  writes_account=account)

    def newest_row(self, account: str = "") -> int:
        """The largest row this process has listed, and at least the newest message in the account's Drafts.

        Mail numbers messages in the order they arrive, so a draft saved after this call has a larger row than every
        draft already there, including one this process never listed. Drafts mailboxes are small, so one page is
        cheap."""
        newest = max(self._cache, default=0)
        drafts = self._drafts_path(account) if account else None
        if drafts is not None:
            rows = self._page(account, drafts, 1)
            newest = max([newest, *(int(r[0]) for r in rows)])
        return newest

    def attachment_bytes(self, row: int, name: str) -> bytes | None:
        self._entry(row)
        return None  # no message file on this path: the caller saves the attachment by script

    def save_attachment_by_script(self, account: str, row: int, name: str, dest: str) -> None:
        self._run("save_attachment.applescript", account, self.script_mailbox(row), str(row), name, dest,
                  timeout=60)

    def send_message(
        self, account: str, sender: str, subject: str, body: str, to: list[str], cc: list[str], bcc: list[str]
    ) -> None:
        result = self._run("send.applescript", sender, subject, body, "\n".join(to), "\n".join(cc), "\n".join(bcc),
                           timeout=60, writes_account=account)
        if result.get("sent") is not True:
            raise MailError("Mail did not accept the message for sending")

    def open_compose(
        self, account: str, sender: str, subject: str, body: str, to: list[str], cc: list[str], bcc: list[str]
    ) -> None:
        result = self._run("open_compose.applescript", sender, subject, body, "\n".join(to), "\n".join(cc),
                           "\n".join(bcc), timeout=60, writes_account=account)
        if result.get("opened") is not True:
            raise MailError("Mail did not open the message")

    def trash(self, account: str, row: int) -> None:
        self._run("trash.js", account, self.script_mailbox(row), str(row), writes_account=account)


def _matches(query: Query, s: Summary) -> bool:
    if query.text:
        needle = query.text.lower()
        if not any(needle in v.lower() for v in (s.subject, s.sender_name, s.sender_address)):
            return False
    if query.subject and query.subject.lower() not in s.subject.lower():
        return False
    if query.sender and not any(query.sender.lower() in v.lower() for v in (s.sender_name, s.sender_address)):
        return False
    if query.since and (s.date_received is None or s.date_received.timestamp() < query.since.timestamp()):
        return False
    if query.before and (s.date_received is None or s.date_received.timestamp() >= query.before.timestamp()):
        return False
    if query.unread is not None and s.read == query.unread:
        return False
    if query.flagged is not None and s.flagged != query.flagged:
        return False
    if query.has_attachments is not None and s.has_attachments != query.has_attachments:
        return False
    if query.drafts is not None and s.is_draft != query.drafts:
        return False
    return query.conversation is None or s.conversation == query.conversation


def default_backend() -> Backend:
    """The backend for this process: the scripting path when ``MAILGATE_READ_PATH`` is ``scripts``, otherwise the
    index when it can be opened, and the scripting path when it cannot."""
    if os.environ.get("MAILGATE_READ_PATH") == "scripts":
        return ScriptMail()
    from .applemail import AppleMail
    from .index import IndexUnavailable

    try:
        return AppleMail()
    except IndexUnavailable:
        return ScriptMail()
