"""An in-memory Mail for tests. It follows the same rules as the real backend: a message matches a query only
when every mailbox it belongs to is in the scope of its account."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from mailgate.backend import Account, Attachment, Mailbox, MailError, Message, Query, Summary

T0 = datetime(2026, 11, 1, 9, 0, 0)


@dataclass
class FakeMessage:
    summary: Summary
    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()
    text: str = ""
    attachments: tuple[Attachment, ...] = ()


@dataclass
class FakeMail:
    accounts_: list[Account] = field(default_factory=list)
    mailboxes_: list[Mailbox] = field(default_factory=list)
    messages_: dict[int, FakeMessage] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    _next_row: int = 1000
    read_path: str = "index"
    knows_labels: bool = True

    # building ---------------------------------------------------------------------------------------------------
    def add_account(self, name: str, kind: str = "imap", uuid: str | None = None, addresses=()) -> Account:
        acct = Account(name, uuid or f"6F1C2A3B-0000-4000-8000-{len(self.accounts_) + 1:012d}", kind, tuple(addresses))
        self.accounts_.append(acct)
        return acct

    def add_mailbox(self, account: str, path: str, all_mail: bool = False) -> None:
        self.mailboxes_.append(Mailbox(account, path, all_mail=all_mail))

    def add_message(
        self,
        account: str,
        mailboxes: tuple[str, ...],
        subject: str = "Hello",
        sender: str = "anna@example.com",
        text: str = "Body",
        days: int = 0,
        read: bool = False,
        flagged: bool = False,
        gid: int | None = None,
        conversation: int | None = None,
        attachments: tuple[Attachment, ...] = (),
        to: tuple[str, ...] = ("me@example.com",),
    ) -> int:
        self._next_row += 1
        row = self._next_row
        summary = Summary(
            row=row,
            gid=gid if gid is not None else row * 10,
            account=account,
            mailboxes=tuple(mailboxes),
            subject=subject,
            sender_name=sender.split("@")[0].title(),
            sender_address=sender,
            date_received=T0 + timedelta(days=days),
            read=read,
            flagged=flagged,
            has_attachments=bool(attachments),
            conversation=conversation if conversation is not None else row,
        )
        self.messages_[row] = FakeMessage(summary, to=to, text=text, attachments=attachments)
        return row

    def move_row(self, row: int, new_row: int) -> None:
        """Simulate a move that gives the message a new row, as IMAP servers other than Gmail may."""
        msg = self.messages_.pop(row)
        msg.summary = replace(msg.summary, row=new_row)
        self.messages_[new_row] = msg

    # Backend ----------------------------------------------------------------------------------------------------
    def accounts(self) -> list[Account]:
        self.calls.append("accounts")
        return list(self.accounts_)

    def mailboxes(self, account: str) -> list[Mailbox]:
        self.calls.append(f"mailboxes:{account}")
        out = []
        for mb in self.mailboxes_:
            if mb.account != account:
                continue
            members = [
                m for m in self.messages_.values()
                if m.summary.account == account and mb.path in m.summary.mailboxes
            ]
            out.append(replace(mb, total=len(members), unread=sum(not m.summary.read for m in members)))
        return out

    def search(self, query: Query) -> list[Summary]:
        self.calls.append("search")
        hits = []
        for m in self.messages_.values():
            s = m.summary
            visible = query.scope.get(s.account)
            if visible is None or not s.mailboxes or not set(s.mailboxes) <= visible:
                continue
            if query.mailbox and (s.account != query.mailbox[0] or query.mailbox[1] not in s.mailboxes):
                continue
            if query.text and not any(query.text.lower() in f.lower() for f in (s.subject, s.sender_address, m.text)):
                continue
            if query.sender and query.sender.lower() not in s.sender_address.lower():
                continue
            if query.subject and query.subject.lower() not in s.subject.lower():
                continue
            if query.recipient and not any(query.recipient.lower() in r.lower() for r in m.to + m.cc):
                continue
            if query.since and s.date_received and s.date_received < query.since:
                continue
            if query.before and s.date_received and s.date_received >= query.before:
                continue
            if query.unread is not None and s.read == query.unread:
                continue
            if query.flagged is not None and s.flagged != query.flagged:
                continue
            if query.has_attachments is not None and s.has_attachments != query.has_attachments:
                continue
            if query.conversation is not None and s.conversation != query.conversation:
                continue
            if query.drafts is not None and s.is_draft != query.drafts:
                continue
            hits.append(s)
        hits.sort(key=lambda s: (s.date_received, s.row), reverse=not query.oldest_first)
        return hits[query.offset : query.offset + query.limit]

    def count(self, query: Query) -> int:
        return len(self.search(replace(query, offset=0, limit=10**9)))

    def summary(self, row: int) -> Summary | None:
        self.calls.append(f"summary:{row}")
        m = self.messages_.get(row)
        return m.summary if m else None

    def rows_for_gid(self, gid: int, account: str) -> list[int]:
        return [r for r, m in self.messages_.items() if m.summary.gid == gid and m.summary.account == account]

    # changes ------------------------------------------------------------------------------------------------------
    # gmail_keeps_source: simulate Gmail, where a scripted move added the target label and kept the source.
    gmail_keeps_source: bool = False

    def script_mailbox(self, row: int) -> str:
        return self.messages_[row].summary.mailboxes[0]

    def mark(self, account: str, row: int, read, flagged, mailbox=None) -> None:
        self.calls.append(f"mark:{row}")
        m = self.messages_[row]
        m.summary = replace(m.summary, read=m.summary.read if read is None else read,
                            flagged=m.summary.flagged if flagged is None else flagged)

    def move(self, account: str, row: int, via: str, target: str) -> None:
        self.calls.append(f"move:{row}:{via}->{target}")
        m = self.messages_[row]
        boxes = list(m.summary.mailboxes)
        if not self.gmail_keeps_source:
            boxes.remove(via)
        boxes.append(target)
        m.summary = replace(m.summary, mailboxes=tuple(boxes))

    def create_mailbox(self, account: str, path: str) -> bool:
        self.calls.append(f"create:{account}:{path}")
        if any(mb.account == account and mb.path == path for mb in self.mailboxes_):
            return False
        self.add_mailbox(account, path)
        return True

    def save_draft(self, account, sender, subject, body, to, cc, bcc) -> None:
        self.calls.append(f"draft:{account}")
        from mailgate.sanitize import tidy  # Mail's index stores the subject; mailgate reads it back cleaned
        row = self.add_message(account, ("Drafts",), subject=tidy(subject), sender=sender, text=body, read=True,
                               to=tuple(to))
        m = self.messages_[row]
        m.summary = replace(m.summary, is_draft=True)
        m.cc = tuple(cc)
        self.last_draft = {"sender": sender, "to": to, "cc": cc, "bcc": bcc, "subject": subject, "body": body}

    def newest_row(self, account: str = "") -> int:
        return self._next_row

    attachment_data: dict = field(default_factory=dict)  # (row, name) -> bytes held in the "message file"

    def attachment_bytes(self, row: int, name: str):
        return self.attachment_data.get((row, name))

    sent: list = field(default_factory=list)
    opened: list = field(default_factory=list)

    def send_message(self, account, sender, subject, body, to, cc, bcc) -> None:
        self.calls.append(f"send:{account}")
        self.sent.append({"account": account, "sender": sender, "subject": subject, "body": body, "to": to,
                          "cc": cc, "bcc": bcc})
        row = self.add_message(account, ("Sent Messages",), subject=subject, sender=sender, text=body, read=True,
                               to=tuple(to))
        self.messages_[row].cc = tuple(cc)

    def open_compose(self, account, sender, subject, body, to, cc, bcc) -> None:
        self.calls.append(f"open_compose:{account}")
        self.opened.append({"account": account, "sender": sender, "subject": subject, "body": body, "to": to,
                            "cc": cc, "bcc": bcc})

    def trash(self, account: str, row: int) -> None:
        self.calls.append(f"trash:{row}")
        m = self.messages_[row]
        m.summary = replace(m.summary, mailboxes=("Trash",))

    def save_attachment_by_script(self, account, row, name, dest) -> None:
        self.calls.append(f"save_by_script:{row}:{name}")
        with open(dest, "wb") as fh:
            fh.write(b"from-script")

    def message(self, row: int, max_chars: int) -> Message:
        self.calls.append(f"message:{row}")
        m = self.messages_.get(row)
        if m is None:
            raise MailError("the message no longer exists")
        return Message(m.summary, m.to, m.cc, m.text[:max_chars], m.attachments)


def sample_mail() -> FakeMail:
    """Two IMAP accounts and one Gmail account, with messages placed to exercise every visibility rule."""
    mail = FakeMail()
    mail.add_account("Work", addresses=("me@example.com",))
    mail.add_account("Personal", kind="icloud", addresses=("me@example.org",))
    mail.add_account("Gmail", kind="gmail", addresses=("me@example.net",))
    for path in ("INBOX", "Sent Messages", "Drafts", "Junk", "HR", "Clients", "Clients/ACME"):
        mail.add_mailbox("Work", path)
    for path in ("INBOX", "Family"):
        mail.add_mailbox("Personal", path)
    for path in ("INBOX", "Medical"):
        mail.add_mailbox("Gmail", path)
    mail.add_mailbox("Gmail", "[Gmail]/All Mail", all_mail=True)
    return mail
