"""Read Mail's index database (``Envelope Index``) in read-only mode.

Mail keeps one SQLite database with a row for every message it knows. Listing and searching through it takes
milliseconds where scripts take tens of seconds on a large mailbox (measured in ``program/STATUS.md``). The schema
is undocumented, so ``IndexReader`` checks at start that every column it uses exists and refuses to work
otherwise; the backend then falls back to scripts.

Reading the database needs Full Disk Access for the process that opens it.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .backend import Attachment, MailError, Message, Query, Summary
from .sanitize import tidy

MAIL_ROOT = Path.home() / "Library" / "Mail"

REQUIRED_COLUMNS: dict[str, set[str]] = {
    "messages": {
        "ROWID", "global_message_id", "sender", "subject", "summary", "date_received", "mailbox", "read",
        "flagged", "deleted", "size", "conversation_id", "flags", "subject_prefix",
    },
    "mailboxes": {"ROWID", "url", "total_count", "unread_count", "source"},
    "labels": {"message_id", "mailbox_id"},
    "subjects": {"ROWID", "subject"},
    "addresses": {"ROWID", "address", "comment"},
    "summaries": {"ROWID", "summary"},
    "recipients": {"message", "address", "type", "position"},
    "attachments": {"message", "name"},
}

RECIPIENT_TO, RECIPIENT_CC = 0, 1
DRAFT_FLAG = 64  # bit of messages.flags that Mail sets on drafts (checked on saved drafts, 2 Dec 2026)


class IndexUnavailable(RuntimeError):
    """The index cannot be used: no Full Disk Access, missing file, or a schema this version does not know."""


@dataclass(frozen=True)
class MailboxRow:
    row: int
    account_uuid: str
    path: str
    total: int
    unread: int
    source: int | None


def find_index(root: Path = MAIL_ROOT) -> Path:
    """The newest ``V*/MailData/Envelope Index`` under ``~/Library/Mail``."""
    try:
        versions = sorted(
            (p for p in root.glob("V*") if p.name[1:].isdigit()), key=lambda p: int(p.name[1:]), reverse=True
        )
    except PermissionError as exc:
        raise IndexUnavailable("macOS refused to list ~/Library/Mail: this process lacks Full Disk Access") from exc
    for version in versions:
        candidate = version / "MailData" / "Envelope Index"
        if candidate.exists():
            return candidate
    raise IndexUnavailable("no Mail index found under ~/Library/Mail (is Mail set up, and is Full Disk Access on?)")


def parse_mailbox_url(url: str) -> tuple[str, str] | None:
    """``imap://<account UUID>/<URL-encoded path>`` to (UUID, path); None for anything else."""
    if "://" not in url:
        return None
    rest = url.split("://", 1)[1]
    host, sep, path = rest.partition("/")
    if not sep or not host:
        return None
    return host.upper(), urllib.parse.unquote(path)


def _ts(value: int | None) -> datetime | None:
    return datetime.fromtimestamp(value, tz=UTC) if value else None


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class IndexReader:
    def __init__(self, path: Path | None = None):
        self.path = path or find_index()
        uri = f"file:{urllib.parse.quote(str(self.path))}?mode=ro"
        try:
            self.db = sqlite3.connect(uri, uri=True, check_same_thread=False)
            self.db.execute("select 1 from messages limit 1").fetchall()
        except sqlite3.Error as exc:
            raise IndexUnavailable(
                f"Mail's index cannot be opened read-only ({exc}); Full Disk Access is needed"
            ) from exc
        self._check_schema()

    def _check_schema(self) -> None:
        for table, needed in REQUIRED_COLUMNS.items():
            cols = {row[1] for row in self.db.execute(f"pragma table_info('{table}')")}
            if not cols:
                raise IndexUnavailable(f"Mail's index has no table {table!r}; this macOS version is not supported")
            missing = needed - cols
            if missing:
                raise IndexUnavailable(
                    f"Mail's index table {table!r} lacks {', '.join(sorted(missing))};"
                    " this macOS version is not supported"
                )

    # mailboxes ------------------------------------------------------------------------------------------------
    def mailboxes(self) -> list[MailboxRow]:
        out = []
        for row, url, total, unread, source in self.db.execute(
            "select ROWID, url, total_count, unread_count, source from mailboxes"
        ):
            parsed = parse_mailbox_url(url)
            if parsed is None:
                continue
            out.append(MailboxRow(row, parsed[0], parsed[1], total, unread, source))
        return out

    # messages -------------------------------------------------------------------------------------------------
    _SUMMARY_SQL = """
        select m.ROWID, m.global_message_id, m.mailbox, s.subject, a.address, a.comment, m.date_received,
               m.read, m.flagged, m.conversation_id, m.size,
               exists(select 1 from attachments t where t.message = m.ROWID), m.flags, m.subject_prefix
        from messages m
        left join subjects s on s.ROWID = m.subject
        left join addresses a on a.ROWID = m.sender
    """

    def labels_of(self, rows: list[int]) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for start in range(0, len(rows), 500):
            chunk = rows[start : start + 500]
            marks = ",".join("?" * len(chunk))
            for message, mailbox in self.db.execute(
                f"select message_id, mailbox_id from labels where message_id in ({marks})", chunk
            ):
                out.setdefault(message, []).append(mailbox)
        return out

    def summaries(self, where: str, params: list, order: str = "desc", limit: int = 25, offset: int = 0):
        """Raw rows: (row, gid, mailbox row, subject, address, name, date, read, flagged, conversation, size, att)."""
        sql = (
            f"{self._SUMMARY_SQL} where m.deleted = 0 and ({where}) "
            f"order by m.date_received {order}, m.ROWID {order} limit ? offset ?"
        )
        return self.db.execute(sql, [*params, limit, offset]).fetchall()

    def other_rows_of(self, rows_gids: list[tuple[int, int]]) -> dict[int, list[int]]:
        """For each (row, gid), the mailbox rows of the other rows that share the gid (any account)."""
        out: dict[int, list[int]] = {}
        for row, gid in rows_gids:
            out[row] = [mb for (mb,) in self.db.execute(
                "select mailbox from messages where global_message_id = ? and ROWID != ? and deleted = 0", (gid, row))]
        return out

    def newest_row(self) -> int:
        return self.db.execute("select ifnull(max(ROWID), 0) from messages").fetchone()[0]

    def count(self, where: str, params: list) -> int:
        sql = f"select count(*) from messages m where m.deleted = 0 and ({where})"
        return self.db.execute(sql, params).fetchone()[0]

    def rows_for_gid(self, gid: int) -> list[int]:
        return [r for (r,) in self.db.execute("select ROWID from messages where global_message_id = ? and deleted = 0",
                                              (gid,))]

    def recipients(self, row: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        to, cc = [], []
        for address, comment, kind in self.db.execute(
            "select a.address, a.comment, r.type from recipients r join addresses a on a.ROWID = r.address "
            "where r.message = ? order by r.type, r.position",
            (row,),
        ):
            shown = tidy(f"{comment} <{address}>" if comment else address)
            (to if kind == RECIPIENT_TO else cc if kind == RECIPIENT_CC else []).append(shown)
        return tuple(to), tuple(cc)

    def attachment_names(self, row: int) -> list[str]:
        return [n for (n,) in self.db.execute("select name from attachments where message = ? order by ROWID", (row,))
                if n]


def summary_from_row(raw, account: str, mailboxes: tuple[str, ...]) -> Summary:
    row, gid, _mb, subject, address, name, date, read, flagged, conversation, size, has_att, flags, prefix = raw
    return Summary(
        row=row,
        gid=gid,
        account=account,
        mailboxes=mailboxes,
        subject=tidy((prefix or "") + (subject or "")),  # Mail keeps "Re: " and "Fwd: " in a separate column
        sender_name=tidy(name or ""),
        sender_address=tidy(address or ""),
        date_received=_ts(date),
        read=bool(read),
        flagged=bool(flagged),
        has_attachments=bool(has_att),
        conversation=conversation or 0,
        size=size or 0,
        is_draft=bool((flags or 0) & DRAFT_FLAG),
    )


def build_filters(query: Query) -> tuple[list[str], list]:
    """SQL conditions for the content filters of a query (scope is handled by the caller)."""
    where: list[str] = []
    params: list = []
    if query.text:
        where.append(
            "(m.subject in (select ROWID from subjects where subject like ? escape '\\')"
            " or m.sender in (select ROWID from addresses"
            " where address like ? escape '\\' or comment like ? escape '\\')"
            " or m.summary in (select ROWID from summaries where summary like ? escape '\\'))"
        )
        params += [_like(query.text)] * 4
    if query.subject:
        where.append("m.subject in (select ROWID from subjects where subject like ? escape '\\')")
        params.append(_like(query.subject))
    if query.sender:
        where.append(
            "m.sender in (select ROWID from addresses where address like ? escape '\\' or comment like ? escape '\\')"
        )
        params += [_like(query.sender)] * 2
    if query.recipient:
        where.append(
            "exists(select 1 from recipients r join addresses a on a.ROWID = r.address where r.message = m.ROWID"
            " and (a.address like ? escape '\\' or a.comment like ? escape '\\'))"
        )
        params += [_like(query.recipient)] * 2
    if query.since:
        where.append("m.date_received >= ?")
        params.append(int(query.since.timestamp()))
    if query.before:
        where.append("m.date_received < ?")
        params.append(int(query.before.timestamp()))
    if query.unread is not None:
        where.append("m.read = ?")
        params.append(0 if query.unread else 1)
    if query.flagged is not None:
        where.append("m.flagged = ?")
        params.append(1 if query.flagged else 0)
    if query.has_attachments is not None:
        negate = "" if query.has_attachments else "not "
        where.append(negate + "exists(select 1 from attachments t where t.message = m.ROWID)")
    if query.drafts is not None:
        where.append(f"(m.flags & {DRAFT_FLAG}) {'!=' if query.drafts else '='} 0")
    if query.conversation is not None:
        where.append("m.conversation_id = ?")
        params.append(query.conversation)
    return where, params


def attachments_from_names(names: list[str]) -> tuple[Attachment, ...]:
    return tuple(Attachment(n, "", 0) for n in names)


def message_from_script(summary: Summary, result: dict, max_chars: int, to: tuple[str, ...] = (),
                        cc: tuple[str, ...] = ()) -> Message:
    """A message from message.js's answer: text, To, Cc, Bcc and attachment names. A field missing from the answer
    raises, because a send that silently dropped Bcc recipients or attachments would not be the draft the person
    wrote."""
    from .sanitize import cap

    missing = [k for k in ("content", "to", "cc", "bcc", "attachments") if not isinstance(result.get(k), (str, list))]
    if missing:
        raise MailError(f"Mail's answer for the message lacks {', '.join(missing)}")
    text = cap(tidy(result["content"]), max_chars)
    return Message(summary, to or tuple(result["to"]), cc or tuple(result["cc"]), text,
                   attachments_from_names([str(n) for n in result["attachments"]]), tuple(result["bcc"]))
