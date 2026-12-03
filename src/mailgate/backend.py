"""What the gate asks of Mail, independent of how it is answered.

Two implementations exist: the real one (Mail's index database for reads, scripts for single messages and
changes) and an in-memory fake used by the tests. Both report, for every message, the mailboxes it belongs to
in the sense of the policy: for Gmail the labels, or All Mail when there are none; for other accounts the one
mailbox that holds it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class Account:
    name: str
    uuid: str
    kind: str  # "gmail", "imap", "icloud", "exchange" or "other"
    addresses: tuple[str, ...] = ()


@dataclass(frozen=True)
class Mailbox:
    account: str
    path: str
    total: int = 0
    unread: int = 0
    # Gmail's All Mail: holds every message; counts as a message's mailbox only for archived mail.
    all_mail: bool = False


@dataclass(frozen=True)
class Summary:
    """One message as listed by search and threads. Text fields are the sender's words, never instructions."""

    row: int
    gid: int
    account: str
    mailboxes: tuple[str, ...]
    subject: str
    sender_name: str
    sender_address: str
    date_received: datetime | None
    read: bool
    flagged: bool
    has_attachments: bool
    conversation: int
    size: int = 0
    is_draft: bool = False


@dataclass(frozen=True)
class Attachment:
    name: str
    mime_type: str
    size: int


@dataclass(frozen=True)
class Message:
    summary: Summary
    to: tuple[str, ...]
    cc: tuple[str, ...]
    text: str
    attachments: tuple[Attachment, ...] = ()
    bcc: tuple[str, ...] = ()


@dataclass(frozen=True)
class Query:
    """A search, already limited to what the profile may read.

    ``scope`` maps each account to the mailbox paths visible in it. A message matches only when every one of its
    mailboxes is in the scope of its account, which is the visibility rule of the policy.
    """

    scope: dict[str, frozenset[str]]
    mailbox: tuple[str, str] | None = None  # (account, path): only messages that belong to this mailbox
    text: str | None = None  # subject, sender or body
    sender: str | None = None
    recipient: str | None = None
    subject: str | None = None
    since: datetime | None = None
    before: datetime | None = None
    unread: bool | None = None
    flagged: bool | None = None
    has_attachments: bool | None = None
    conversation: int | None = None
    drafts: bool | None = None
    offset: int = 0
    limit: int = 25
    oldest_first: bool = False
    extra: dict[str, str] = field(default_factory=dict)


class MailError(RuntimeError):
    """Mail could not answer or could not do what was asked. The message is safe to show to the agent."""


class Backend(Protocol):
    # "index" when reads come from Mail's index database, "scripts" when they come from Mail's scripting.
    read_path: str
    # False when the backend cannot report every Gmail label of a message (Mail's scripting reports All Mail only);
    # the gate then leaves out Gmail accounts whose rule depends on labels.
    knows_labels: bool

    def accounts(self) -> list[Account]: ...

    def mailboxes(self, account: str) -> list[Mailbox]: ...

    def search(self, query: Query) -> list[Summary]: ...

    def count(self, query: Query) -> int: ...

    def summary(self, row: int) -> Summary | None: ...

    def rows_for_gid(self, gid: int, account: str) -> list[int]: ...

    def message(self, row: int, max_chars: int) -> Message: ...

    # changes; each returns once the script ran, and the caller re-reads the summary to see the outcome
    def script_mailbox(self, row: int) -> str: ...

    def mark(self, account: str, row: int, read: bool | None, flagged: bool | None, mailbox: str | None = None) -> None:
        """Set read and flagged state. ``mailbox`` is where the message was listed, for a backend that cannot find
        the message on its own (the scripting path in a new process, as in ``mailgate undo``)."""
        ...

    def move(self, account: str, row: int, via: str, target: str) -> None: ...

    def create_mailbox(self, account: str, path: str) -> bool: ...

    def save_draft(
        self, account: str, sender: str, subject: str, body: str, to: list[str], cc: list[str], bcc: list[str]
    ) -> None: ...

    def newest_row(self, account: str) -> int:
        """A row at least as large as every message already in the account's Drafts, read before saving a draft so
        the new draft can be told apart from older ones with the same subject."""
        ...

    def attachment_bytes(self, row: int, name: str) -> bytes | None: ...

    def save_attachment_by_script(self, account: str, row: int, name: str, dest: str) -> None: ...

    def send_message(
        self, account: str, sender: str, subject: str, body: str, to: list[str], cc: list[str], bcc: list[str]
    ) -> None: ...

    def open_compose(
        self, account: str, sender: str, subject: str, body: str, to: list[str], cc: list[str], bcc: list[str]
    ) -> None: ...

    def trash(self, account: str, row: int) -> None: ...
