"""The real backend: Mail's index for lists and searches, message files or scripts for bodies.

Membership follows the policy's rule. For a Gmail account Mail stores each message once, in All Mail, and links
it to its labels. Gmail's own labels (Important, Starred, Sent, Drafts, Spam, Trash) sit in the same parent folder
as All Mail (``[Gmail]/`` or ``[Google Mail]/``, whatever the language); INBOX and the user's labels sit outside
it. A Gmail message belongs to its INBOX and user labels; when it has none, to its Gmail labels; when it has none
of those either, to All Mail. Important and Starred therefore never hide an inbox message, while a message only in
Spam or Trash is governed by those mailboxes. For other accounts a message belongs to the one mailbox that holds
it.
"""

from __future__ import annotations

import glob
import time
from dataclasses import dataclass
from pathlib import Path

from .backend import Account, Mailbox, MailError, Message, Query, Summary
from .index import IndexReader, MailboxRow, attachments_from_names, build_filters, summary_from_row
from .sanitize import cap, parse_rfc822, read_emlx, tidy
from .scripts import run_script


@dataclass
class _Layout:
    """Accounts and mailboxes, refreshed together."""

    accounts: dict[str, Account]  # by name
    by_uuid: dict[str, str]  # account UUID to name
    boxes: dict[int, MailboxRow]
    by_account: dict[str, list[MailboxRow]]
    all_mail: dict[str, int]  # account name to its All Mail row (Gmail only)
    system: dict[str, frozenset[int]]  # account name to its Gmail-label rows (siblings of All Mail)


class AppleMail:
    LAYOUT_SECONDS = 60.0

    def __init__(self, index: IndexReader | None = None, mail_root: Path | None = None, clock=time.monotonic):
        self.index = index or IndexReader()
        self.mail_root = mail_root or self.index.path.parent.parent
        self._clock = clock
        self._layout: tuple[float, _Layout] | None = None

    # layout ---------------------------------------------------------------------------------------------------
    def _load(self) -> _Layout:
        now = self._clock()
        if self._layout is not None and now - self._layout[0] < self.LAYOUT_SECONDS:
            return self._layout[1]
        raw = run_script("accounts.js")
        boxes = {b.row: b for b in self.index.mailboxes()}
        sources = {b.source for b in boxes.values() if b.source}
        accounts: dict[str, Account] = {}
        by_uuid: dict[str, str] = {}
        by_account: dict[str, list[MailboxRow]] = {}
        all_mail: dict[str, int] = {}
        system: dict[str, frozenset[int]] = {}
        for item in raw:
            uuid = str(item["id"]).upper()
            rows = sorted((b for b in boxes.values() if b.account_uuid == uuid), key=lambda b: b.path.lower())
            gmail_all = [b.row for b in rows if b.row in sources]
            kind = "gmail" if gmail_all else _kind(item.get("type", ""))
            accounts[item["name"]] = Account(item["name"], uuid, kind, tuple(item.get("addresses") or ()))
            by_uuid[uuid] = item["name"]
            by_account[item["name"]] = rows
            if gmail_all:
                all_mail[item["name"]] = gmail_all[0]
                parent, sep, _ = boxes[gmail_all[0]].path.rpartition("/")
                system[item["name"]] = frozenset(
                    b.row for b in rows if sep and b.row != gmail_all[0] and b.path.startswith(parent + "/")
                )
        layout = _Layout(accounts, by_uuid, boxes, by_account, all_mail, system)
        self._layout = (now, layout)
        return layout

    def accounts(self) -> list[Account]:
        return list(self._load().accounts.values())

    def mailboxes(self, account: str) -> list[Mailbox]:
        lay = self._load()
        allm = lay.all_mail.get(account)
        return [
            Mailbox(account, b.path, b.total, b.unread, all_mail=(b.row == allm))
            for b in lay.by_account.get(account, [])
        ]

    # membership -----------------------------------------------------------------------------------------------
    def _summaries(self, raws) -> list[Summary]:
        lay = self._load()
        labels = self.index.labels_of([r[0] for r in raws])
        out = []
        for raw in raws:
            box = lay.boxes.get(raw[2])
            if box is None or box.account_uuid not in lay.by_uuid:
                continue
            account = lay.by_uuid[box.account_uuid]
            if lay.all_mail.get(account) == box.row:
                linked = [m for m in labels.get(raw[0], []) if m in lay.boxes]
                system = lay.system.get(account, frozenset())
                chosen = [m for m in linked if m not in system] or [m for m in linked if m in system]
                paths = tuple(lay.boxes[m].path for m in chosen) if chosen else (box.path,)
            else:
                paths = (box.path,)
            out.append(summary_from_row(raw, account, paths))
        return out

    def _scope_sql(self, query: Query) -> tuple[str, list]:
        lay = self._load()
        parts: list[str] = []
        params: list = []
        for account, visible_paths in query.scope.items():
            rows = lay.by_account.get(account, [])
            visible = [b.row for b in rows if b.path in visible_paths]
            if not visible:
                continue  # nothing of this account is visible (and SQL's "not in ()" would misbehave)
            allm = lay.all_mail.get(account)
            direct = [r for r in visible if r != allm]
            if direct:
                parts.append(f"m.mailbox in ({','.join('?' * len(direct))})")
                params += direct
            if allm is not None:
                # A Gmail message sits in All Mail. Its mailboxes are its user labels (INBOX included); when it
                # has none, its Gmail labels; when it has none of those, All Mail. Every one must be visible.
                sys_rows = sorted(lay.system.get(account, frozenset()))
                user_rows = [b.row for b in rows if b.row != allm and b.row not in lay.system.get(account, ())]
                has_user, p_user = _has_label(user_rows)
                has_sys, p_sys = _has_label(sys_rows)
                hidden_user, p_hu = _has_label(user_rows, outside=visible)
                hidden_sys, p_hs = _has_label(sys_rows, outside=visible)
                options = [
                    f"({has_user} and not {hidden_user})",
                    f"(not {has_user} and {has_sys} and not {hidden_sys})",
                ]
                opt_params = [*p_user, *p_hu, *p_user, *p_sys, *p_hs]
                if allm in visible:
                    options.append(f"(not {has_user} and not {has_sys})")
                    opt_params += [*p_user, *p_sys]
                parts.append(f"(m.mailbox = ? and ({' or '.join(options)}))")
                params += [allm, *opt_params]
        if not parts:
            return "0", []
        where = "(" + " or ".join(parts) + ")"
        if query.mailbox is not None:
            account, path = query.mailbox
            target = next((b for b in lay.by_account.get(account, []) if b.path == path), None)
            if target is None:
                return "0", []
            allm = lay.all_mail.get(account)
            if target.row == allm:
                where += " and m.mailbox = ?"
                params.append(allm)
            elif allm is not None and target.source == allm:
                where += " and exists(select 1 from labels l where l.message_id = m.ROWID and l.mailbox_id = ?)"
                params.append(target.row)
            else:
                where += " and m.mailbox = ?"
                params.append(target.row)
        return where, params

    # Backend --------------------------------------------------------------------------------------------------
    def search(self, query: Query) -> list[Summary]:
        where, params = self._scope_sql(query)
        filters, fparams = build_filters(query)
        clause = " and ".join([where, *filters])
        raws = self.index.summaries(
            clause, params + fparams, order="asc" if query.oldest_first else "desc", limit=query.limit,
            offset=query.offset,
        )
        return self._summaries(raws)

    def summary(self, row: int) -> Summary | None:
        found = self._summaries(self.index.summaries("m.ROWID = ?", [row], limit=1))
        return found[0] if found else None

    def rows_for_gid(self, gid: int, account: str) -> list[int]:
        out = []
        for row in self.index.rows_for_gid(gid):
            s = self.summary(row)
            if s is not None and s.account == account:
                out.append(row)
        return out

    def message(self, row: int, max_chars: int) -> Message:
        summary = self.summary(row)
        if summary is None:
            raise MailError("the message no longer exists")
        to, cc = self.index.recipients(row)
        lay = self._load()
        raw = self.index.summaries("m.ROWID = ?", [row], limit=1)[0]
        box = lay.boxes[raw[2]]
        file = self.message_file(box, row)
        if file is not None:
            parsed = parse_rfc822(read_emlx(file.read_bytes()))
            attachments = parsed.attachments or attachments_from_names(self.index.attachment_names(row))
            return Message(summary, to or parsed.to, cc or parsed.cc, cap(parsed.text, max_chars), attachments)
        result = run_script("message.js", summary.account, box.path, str(row))
        text = tidy(result.get("content") or "")
        return Message(
            summary, to or tuple(result.get("to") or ()), cc or tuple(result.get("cc") or ()), cap(text, max_chars)
        )

    # changes ----------------------------------------------------------------------------------------------------
    def script_mailbox(self, row: int) -> str:
        """The mailbox path a script addresses this message through (for Gmail, All Mail)."""
        raws = self.index.summaries("m.ROWID = ?", [row], limit=1)
        if not raws:
            raise MailError("the message no longer exists")
        return self._load().boxes[raws[0][2]].path

    def mark(self, account: str, row: int, read: bool | None, flagged: bool | None) -> None:
        flag = {True: "1", False: "0", None: ""}
        run_script("mark.js", account, self.script_mailbox(row), str(row), flag[read], flag[flagged],
                   writes_account=account)

    def move(self, account: str, row: int, via: str, target: str) -> None:
        run_script("move.js", account, via, str(row), target, writes_account=account)

    def create_mailbox(self, account: str, path: str) -> bool:
        result = run_script("create_mailbox.applescript", account, path, writes_account=account)
        self._layout = None
        return bool(result.get("created"))

    def save_draft(
        self, account: str, sender: str, subject: str, body: str, to: list[str], cc: list[str], bcc: list[str]
    ) -> None:
        run_script("draft.applescript", sender, subject, body, "\n".join(to), "\n".join(cc), "\n".join(bcc),
                   writes_account=account)

    def newest_row(self) -> int:
        return self.index.newest_row()

    def message_file(self, box: MailboxRow, row: int) -> Path | None:
        """Mail's file for a message: ``<account>/<a.mbox/b.mbox>/<store>/Data/<digits>/Messages/<row>.emlx``."""
        folder = self.mail_root / box.account_uuid
        for part in box.path.split("/"):
            folder = folder / f"{part}.mbox"
        quotient = row // 1000
        digits = "/".join(reversed(str(quotient))) + "/" if quotient else ""
        base = glob.escape(str(folder))
        for name in (f"{row}.emlx", f"{row}.partial.emlx"):
            hits = glob.glob(f"{base}/*/Data/{digits}Messages/{name}")
            if hits:
                return Path(hits[0])
        return None


def _has_label(rows: list[int], outside: list[int] | None = None) -> tuple[str, list[int]]:
    """SQL that is true when the message has a label among ``rows`` (and, with ``outside``, not among those)."""
    if not rows:
        return "0", []
    cond = f"l.mailbox_id in ({','.join('?' * len(rows))})"
    params = list(rows)
    if outside:
        cond += f" and l.mailbox_id not in ({','.join('?' * len(outside))})"
        params += outside
    return f"exists(select 1 from labels l where l.message_id = m.ROWID and {cond})", params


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
