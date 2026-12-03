"""The single point every tool call passes.

The gate turns the policy and the active profile into concrete answers about Mail: which accounts and mailboxes
are visible, which messages a search may return, and whether a handle names a message the profile may act on.
It re-checks every message it returns or acts on, so a backend error or a forged handle cannot widen the scope.
A refused handle gets the same answer whether the message is hidden or does not exist, so an agent cannot use
refusals to learn about hidden mail.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime

from .backend import Account, Backend, Mailbox, Message, Query, Summary
from .policy import Policy, Profile

UNKNOWN_MAILBOX = "<unknown mailbox"
MAX_PAGE = 1000
HANDLE = re.compile(r"^m1-(\d{1,12})-(\d{1,15})$")


class Refused(Exception):
    """The policy does not allow the call. The message is safe to show to the agent."""


def make_handle(summary: Summary) -> str:
    return f"m1-{summary.row}-{summary.gid}"


def parse_handle(handle: str) -> tuple[int, int]:
    match = HANDLE.match(handle.strip()) if isinstance(handle, str) else None
    if not match:
        raise Refused("that is not a message handle; use one returned by mail_search or mail_thread")
    return int(match.group(1)), int(match.group(2))


@dataclass(frozen=True)
class Visible:
    """A message the profile can see, with what the profile may do on it."""

    summary: Summary
    capabilities: frozenset[str]

    @property
    def handle(self) -> str:
        return make_handle(self.summary)


NOT_VISIBLE = "no visible message for this handle; it may have been moved, deleted or be outside what you may see"


class Gate:
    # Accounts and mailbox lists are read again after this many seconds, so one tool call that checks many
    # messages asks Mail once, and a mailbox created or renamed in Mail shows up within seconds.
    CACHE_SECONDS = 10.0

    def __init__(self, policy: Policy, backend: Backend, profile: str | None = None, clock=time.monotonic):
        self.policy = policy
        self.profile: Profile = policy.profile(profile)
        self.backend = backend
        self._clock = clock
        self._cache: dict[str, tuple[float, object]] = {}

    def _cached(self, key: str, fetch):
        now = self._clock()
        hit = self._cache.get(key)
        if hit is not None and now - hit[0] < self.CACHE_SECONDS:
            return hit[1]
        value = fetch()
        self._cache[key] = (now, value)
        return value

    def forget(self) -> None:
        """Drop cached accounts and mailbox lists, for example after a change made through the gate."""
        self._cache.clear()

    # accounts and mailboxes -----------------------------------------------------------------------------------
    def accounts(self) -> list[Account]:
        """Accounts the profile lists that exist in Mail with the identifier the policy pinned, if any."""
        out = []
        for acct in self._cached("accounts", self.backend.accounts):
            if acct.name not in self.profile.accounts:
                continue
            pinned = self.policy.accounts[acct.name].uuid
            if pinned is not None and pinned != acct.uuid.upper():
                continue
            if self._needs_labels(acct):
                continue
            out.append(acct)
        return out

    def _needs_labels(self, acct: Account) -> bool:
        """True when this Gmail account's rule depends on labels the backend cannot see.

        Mail's scripting reports every Gmail message as being in All Mail, whatever its labels, so on that read path
        the every-mailbox rule can only be honoured when the rule hides nothing a message in a visible mailbox could
        also carry. Gmail keeps Spam and Trash apart from every other label, so hiding only those is safe; anything
        else (a hidden label, an "only" list, a mailbox with its own capabilities) leaves the account out.
        """
        if self.backend.knows_labels or acct.kind != "gmail":
            return False
        from .actions import is_junk_or_trash
        from .policy import GMAIL_PREFIXES

        grant = self.profile.accounts[acct.name]
        if grant.overrides:
            return True
        boxes = self._cached(f"mailboxes:{acct.name}", lambda: self.backend.mailboxes(acct.name))
        hidden = [mb.path for mb in boxes if not grant.mailboxes.visible(mb.path)]
        return any(not (p.startswith(GMAIL_PREFIXES) and is_junk_or_trash(p)) for p in hidden)

    def account_problems(self) -> list[str]:
        """Accounts named in the profile that Mail does not have, or whose identifier changed."""
        present = {a.name: a for a in self._cached("accounts", self.backend.accounts)}
        problems = []
        for name in self.profile.accounts:
            acct = present.get(name)
            pinned = self.policy.accounts[name].uuid
            if acct is None:
                problems.append(f"the policy names account {name!r}, which Mail does not have")
            elif pinned is not None and pinned != acct.uuid.upper():
                problems.append(f"account {name!r} in Mail is not the one the policy pinned (identifier changed)")
            elif self._needs_labels(acct):
                problems.append(f"account {name!r} is left out: its mailbox rule depends on Gmail labels, which"
                                " mailgate can honour only when it reads Mail's index (Full Disk Access)")
        return problems

    def label_rule_accounts(self) -> list[str]:
        """Accounts of the profile left out only because their mailbox rule depends on Gmail labels this read path
        cannot see (the last kind of problem ``account_problems`` reports)."""
        present = {a.name: a for a in self._cached("accounts", self.backend.accounts)}
        out = []
        for name in self.profile.accounts:
            acct, pinned = present.get(name), self.policy.accounts[name].uuid
            if acct is not None and (pinned is None or pinned == acct.uuid.upper()) and self._needs_labels(acct):
                out.append(name)
        return out

    def _account(self, name: str) -> Account:
        for acct in self.accounts():
            if acct.name == name:
                return acct
        raise Refused(f"there is no visible account named {name!r}; mail_accounts lists the ones you may use")

    def mailboxes(self, account: str) -> list[tuple[Mailbox, frozenset[str]]]:
        """Visible mailboxes of a visible account, each with the capabilities the profile has on it."""
        self._account(account)
        out = []
        for mb in self._cached(f"mailboxes:{account}", lambda: self.backend.mailboxes(account)):
            caps = self.profile.mailbox_capabilities(account, mb.path)
            if "read" in caps:
                out.append((mb, caps))
        return out

    def mailbox_counts(self, account: str) -> list[tuple[Mailbox, frozenset[str], int, int]]:
        """Visible mailboxes with the number of visible messages and of visible unread ones in each. Mail's own
        totals would count messages that also sit in a hidden mailbox."""
        visible = self.mailboxes(account)
        everything = self._cached(f"mailboxes:{account}", lambda: self.backend.mailboxes(account))
        if not getattr(self.backend, "knows_labels", True):
            # Scripting path: a message sits in one mailbox (Gmail qualifies only when its hidden mailboxes carry
            # no other label), so Mail's unread counts are exact; totals are unknown, and counting through the
            # scope would scan every mailbox twice at minutes per page on a large one.
            return [(mb, caps, mb.total, mb.unread) for mb, caps in visible]
        if len(visible) == len(everything):
            # Nothing of the account is hidden, so Mail's own totals are exact (and counting 90,000 labelled
            # messages through the scope takes seconds).
            return [(mb, caps, mb.total, mb.unread) for mb, caps in visible]
        scope = {account: frozenset(mb.path for mb, _ in visible)}
        out = []
        for mb, caps in visible:
            q = Query(scope=scope, mailbox=(account, mb.path), limit=1)
            out.append((mb, caps, self.backend.count(q), self.backend.count(Query(**{**q.__dict__, "unread": True}))))
        return out

    def scope(self, account: str | None = None) -> dict[str, frozenset[str]]:
        """Readable mailbox paths per visible account (one account when ``account`` is given)."""
        names = [account] if account else [a.name for a in self.accounts()]
        return {name: frozenset(mb.path for mb, _ in self.mailboxes(name)) for name in names}

    # messages ------------------------------------------------------------------------------------------------
    def check(self, summary: Summary | None) -> Visible | None:
        """The profile's view of one message, or None when it is not visible."""
        if summary is None or summary.account not in {a.name for a in self.accounts()}:
            return None
        if any(path.startswith(UNKNOWN_MAILBOX) for path in summary.mailboxes):
            return None  # a mailbox Mail's index names but the backend could not place: never visible
        caps = self.profile.capabilities_for(summary.account, summary.mailboxes)
        return Visible(summary, caps) if "read" in caps else None

    def search(
        self,
        account: str | None = None,
        mailbox: str | None = None,
        page: int = 1,
        page_size: int | None = None,
        **filters,
    ) -> list[Visible]:
        size = page_size or self.policy.limits["page_size"]
        if size < 1 or size > self.policy.limits["max_page_size"]:
            raise Refused(f"page_size must be between 1 and {self.policy.limits['max_page_size']}")
        if page < 1 or page > MAX_PAGE:
            raise Refused(f"page must be between 1 and {MAX_PAGE}; narrow the search instead")
        if mailbox is not None and account is None:
            raise Refused("name the account when you name a mailbox")
        scope = self.scope(account)
        target = None
        if mailbox is not None:
            path = _find_path(mailbox, scope[account])
            if path is None:
                raise Refused(f"there is no visible mailbox {mailbox!r} in {account!r}; see mail_mailboxes")
            target = (account, path)
        for key in ("since", "before"):
            if key in filters and filters[key] is not None and not isinstance(filters[key], datetime):
                raise Refused(f"{key} must be a date")
        query = Query(scope=scope, mailbox=target, offset=(page - 1) * size, limit=size, **filters)
        results = []
        for summary in self.backend.search(query):
            seen = self.check(summary)
            if seen is not None:
                results.append(seen)
        return results

    def resolve(self, handle: str, capability: str = "read") -> Visible:
        """The message a handle names, if the profile may do ``capability`` on it."""
        row, gid = parse_handle(handle)
        summary = self.backend.summary(row)
        # A handle names one row. It is not followed to another row with the same gid: whether that follow succeeds
        # would tell an agent which rows exist in hidden accounts. A move returns the message's new handle instead.
        seen = self.check(summary) if summary is not None and summary.gid == gid else None
        if seen is None:
            raise Refused(NOT_VISIBLE)
        if capability not in seen.capabilities:
            raise Refused(f"you may not {_verb(capability)} this message under the active policy")
        return seen

    def message(self, handle: str, max_chars: int | None = None) -> tuple[Visible, Message]:
        seen = self.resolve(handle, "read")
        limit = min(max_chars or self.policy.limits["max_body_chars"], self.policy.limits["max_body_chars"])
        if limit < 1:
            raise Refused("max_chars must be at least 1")
        return seen, self.backend.message(seen.summary.row, limit)

    def thread(self, handle: str, limit: int | None = None) -> list[Visible]:
        seen = self.resolve(handle, "read")
        size = min(limit or self.policy.limits["max_page_size"], self.policy.limits["max_page_size"])
        query = Query(
            scope=self.scope(seen.summary.account),
            conversation=seen.summary.conversation,
            limit=size,
            oldest_first=True,
        )
        return [v for s in self.backend.search(query) if (v := self.check(s)) is not None]


def _find_path(name: str, visible: frozenset[str]) -> str | None:
    """The visible mailbox path ``name`` refers to; the inbox matches in any letter case."""
    path = name.strip().strip("/")
    if path in visible:
        return path
    if path.upper() == "INBOX":
        return next((p for p in visible if p.upper() == "INBOX"), None)
    return None


def _verb(capability: str) -> str:
    return {
        "read": "read",
        "save": "save attachments of",
        "flag": "mark or flag",
        "organize": "move",
        "draft": "draft a reply to or forward",
        "send": "send",
        "trash": "move to Trash",
    }.get(capability, capability)
