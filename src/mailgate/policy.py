"""The policy: which capabilities a profile has on which accounts and mailboxes.

The policy file has two layers. The top-level ``accounts`` block is the ceiling: every account an agent may
ever see, with the most any profile may do there. Each profile in ``profiles`` narrows the ceiling. Parsing
fails closed: any unknown key, unknown value or profile that exceeds the ceiling raises ``PolicyError``.

Everything here is a pure function of the parsed policy, so the decisions can be checked against the fixture
vectors in ``tests/vectors`` and, later, re-implemented elsewhere against the same vectors.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

CAPABILITIES: tuple[str, ...] = ("read", "save", "flag", "organize", "draft", "send", "trash")
SEND_MODES: tuple[str, ...] = ("draft_only", "confirm", "allowlist")
MAILBOX_MODES: tuple[str, ...] = ("all_except", "only")
GMAIL_PREFIXES: tuple[str, ...] = ("[Gmail]/", "[Google Mail]/")
INBOX = "INBOX"
SUPPORTED_VERSION = 1

DEFAULT_LIMITS: dict[str, int] = {
    "page_size": 25,
    "max_page_size": 100,
    "max_body_chars": 20000,
    "sends_per_hour": 10,
}

PRESETS: dict[str, tuple[str, ...]] = {
    "read_only": ("read",),
    "read_and_draft": ("read", "draft"),
    "assistant": ("read", "flag", "organize", "draft", "save"),
    "full": CAPABILITIES,
}

_RECIPIENT = re.compile(r"^(\*|\*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|[^@\s*]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})$")
_UUID = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


class PolicyError(ValueError):
    """The policy file cannot be used. The message says what is wrong, in words a person can act on."""


@dataclass(frozen=True)
class MailboxRule:
    """Which mailboxes of an account are visible: every one except ``names``, or only ``names``."""

    mode: str = "all_except"
    names: tuple[str, ...] = ()

    def visible(self, path: str) -> bool:
        listed = any(_covers(name, path) for name in self.names)
        return not listed if self.mode == "all_except" else listed


@dataclass(frozen=True)
class AccountGrant:
    """What one profile may do on one account."""

    capabilities: frozenset[str]
    mailboxes: MailboxRule = field(default_factory=MailboxRule)
    overrides: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def capabilities_in(self, path: str) -> frozenset[str]:
        """Capabilities on messages of one mailbox; empty when the mailbox is hidden."""
        if not self.mailboxes.visible(path):
            return frozenset()
        best: tuple[int, frozenset[str]] | None = None
        for name, caps in self.overrides.items():
            if _covers(name, path):
                depth = name.count("/")
                if best is None or depth > best[0]:
                    best = (depth, caps)
        return best[1] if best is not None else self.capabilities


@dataclass(frozen=True)
class SendRules:
    mode: str = "draft_only"
    recipients: tuple[str, ...] = ()

    def recipient_allowed(self, address: str) -> bool:
        """True when ``address`` matches one of the allow-list patterns (only meaningful in ``allowlist``)."""
        addr = address.strip().lower()
        for pattern in self.recipients:
            p = pattern.lower()
            if p == "*":
                return True
            if p.startswith("*@"):
                if addr.endswith(p[1:]):
                    return True
            elif addr == p:
                return True
        return False


@dataclass(frozen=True)
class Profile:
    name: str
    accounts: Mapping[str, AccountGrant]
    send: SendRules

    def account_names(self) -> tuple[str, ...]:
        return tuple(self.accounts)

    def capabilities_for(self, account: str, mailboxes: Iterable[str]) -> frozenset[str]:
        """Capabilities on a message of ``account`` that belongs to every mailbox in ``mailboxes``.

        A message is visible only when every mailbox it belongs to is visible, and the profile's capabilities on
        it are the intersection of the capability sets of those mailboxes. A message that belongs to no mailbox
        is not visible.
        """
        grant = self.accounts.get(account)
        if grant is None:
            return frozenset()
        result: frozenset[str] | None = None
        for path in mailboxes:
            caps = grant.capabilities_in(path)
            result = caps if result is None else result & caps
            if not result:
                return frozenset()
        if result is None or "read" not in result:
            return frozenset()
        return result

    def mailbox_capabilities(self, account: str, path: str) -> frozenset[str]:
        """Capabilities on the mailbox itself (for listing it, or as a move target)."""
        return self.capabilities_for(account, (path,))

    def granted(self) -> frozenset[str]:
        """Every capability this profile holds anywhere; used to decide which tools to register."""
        caps: set[str] = set()
        for grant in self.accounts.values():
            caps |= grant.capabilities
            for override in grant.overrides.values():
                caps |= override
        if self.send.mode == "draft_only":
            caps.discard("send")
        return frozenset(caps)


@dataclass(frozen=True)
class AccountCeiling:
    name: str
    uuid: str | None
    max: frozenset[str]


@dataclass(frozen=True)
class Policy:
    version: int
    accounts: Mapping[str, AccountCeiling]
    default_profile: str
    profiles: Mapping[str, Profile]
    save_folder: str | None
    limits: Mapping[str, int]

    def profile(self, name: str | None = None) -> Profile:
        key = name or self.default_profile
        if key not in self.profiles:
            known = ", ".join(sorted(self.profiles)) or "none"
            raise PolicyError(f"there is no profile named {key!r} in the policy (profiles: {known})")
        return self.profiles[key]


def _normal(path: str) -> str:
    """Write the inbox as INBOX whatever its letter case, as IMAP does, so 'Inbox/Receipts' matches 'INBOX'."""
    head, sep, rest = path.partition("/")
    return (INBOX + sep + rest) if head.upper() == INBOX else path


def _covers(name: str, path: str) -> bool:
    """True when the mailbox ``name`` is ``path`` or one of its parents.

    INBOX is the exception: it covers only the inbox. Some IMAP servers keep every folder under it
    (``INBOX/Sent``, ``INBOX/Trash``), so letting INBOX cover its children would expose the whole account.
    """
    name, path = _normal(name), _normal(path)
    if name == INBOX:
        return path == INBOX
    if path == name or path.startswith(name + "/"):
        return True
    # Gmail keeps its own mailboxes under "[Gmail]/" (or "[Google Mail]/"), and mailgate once listed them by their
    # short names, so policies written then say "Spam" for "[Gmail]/Spam". The short name still covers it; without
    # this, an "all except Spam" rule from those policies would leave Gmail's Spam visible.
    for prefix in GMAIL_PREFIXES:
        if path.startswith(prefix) and not name.startswith(prefix):
            rest = path[len(prefix):]
            return rest == name or rest.startswith(name + "/")
    return False


def _expect_keys(obj: object, where: str, required: set[str], optional: set[str]) -> dict:
    if not isinstance(obj, dict):
        raise PolicyError(f"{where} must be a JSON object")
    unknown = set(obj) - required - optional
    if unknown:
        raise PolicyError(f"{where} has unknown key(s): {', '.join(sorted(unknown))}")
    missing = required - set(obj)
    if missing:
        raise PolicyError(f"{where} is missing: {', '.join(sorted(missing))}")
    return obj


def _capability_set(value: object, where: str, ceiling: frozenset[str] | None = None) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise PolicyError(f"{where} must be a list of capability names")
    unknown = [v for v in value if v not in CAPABILITIES]
    if unknown:
        raise PolicyError(
            f"{where} has unknown capability {unknown[0]!r} (known: {', '.join(CAPABILITIES)})"
        )
    caps = frozenset(value)
    if caps and "read" not in caps:
        raise PolicyError(f"{where} must include 'read': an agent cannot act on mail it cannot see")
    if ceiling is not None and not caps <= ceiling:
        extra = ", ".join(sorted(caps - ceiling))
        raise PolicyError(f"{where} goes beyond the account's ceiling ('max'): {extra}")
    return caps


def _names(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise PolicyError(f"{where} must be a list of non-empty mailbox names")
    return tuple(v.strip().strip("/") for v in value)


def parse_policy(data: object) -> Policy:
    """Validate a decoded policy document and build the ``Policy``. Raises ``PolicyError``."""
    top = _expect_keys(
        data, "the policy", {"version", "accounts", "profiles", "default_profile"}, {"save_folder", "limits"}
    )
    if top["version"] != SUPPORTED_VERSION:
        raise PolicyError(f"the policy has version {top['version']!r}; this mailgate reads version 1")

    if not isinstance(top["accounts"], dict):
        raise PolicyError("'accounts' must be a JSON object keyed by Mail account name")
    ceilings: dict[str, AccountCeiling] = {}
    for name, body in top["accounts"].items():
        where = f"account {name!r}"
        if not name.strip():
            raise PolicyError("an account name in 'accounts' is empty")
        if not isinstance(body, dict) or "uuid" not in body:
            # Without Mail's identifier, a different account that later takes the same name would become visible.
            raise PolicyError(f"{where} is not pinned to Mail's identifier ('uuid'); run 'mailgate policy pin'")
        body = _expect_keys(body, where, {"max", "uuid"}, set())
        uuid = body["uuid"]
        if not isinstance(uuid, str) or not _UUID.match(uuid):
            raise PolicyError(f"{where}: 'uuid' must be the account identifier Mail shows, like 6F1C2A3B-…")
        ceilings[name] = AccountCeiling(name, uuid.upper(), _capability_set(body["max"], where))

    if not isinstance(top["profiles"], dict) or not top["profiles"]:
        raise PolicyError("'profiles' must be a JSON object with at least one profile")
    profiles: dict[str, Profile] = {}
    for pname, pbody in top["profiles"].items():
        pwhere = f"profile {pname!r}"
        pbody = _expect_keys(pbody, pwhere, {"accounts"}, {"send"})
        if not isinstance(pbody["accounts"], dict):
            raise PolicyError(f"{pwhere}: 'accounts' must be a JSON object keyed by account name")
        grants: dict[str, AccountGrant] = {}
        for aname, abody in pbody["accounts"].items():
            awhere = f"{pwhere}, account {aname!r}"
            if aname not in ceilings:
                raise PolicyError(f"{awhere}: the account is not listed in the top-level 'accounts'")
            ceiling = ceilings[aname].max
            abody = _expect_keys(abody, awhere, {"capabilities"}, {"mailboxes", "overrides"})
            caps = _capability_set(abody["capabilities"], f"{awhere}, 'capabilities'", ceiling)
            rule = MailboxRule()
            if "mailboxes" in abody:
                mb = _expect_keys(abody["mailboxes"], f"{awhere}, 'mailboxes'", {"mode", "names"}, set())
                if mb["mode"] not in MAILBOX_MODES:
                    raise PolicyError(f"{awhere}: mailboxes 'mode' must be 'all_except' or 'only'")
                rule = MailboxRule(mb["mode"], _names(mb["names"], f"{awhere}, mailboxes 'names'"))
            overrides: dict[str, frozenset[str]] = {}
            raw_over = abody.get("overrides", {})
            if not isinstance(raw_over, dict):
                raise PolicyError(f"{awhere}: 'overrides' must map mailbox names to capability lists")
            for path, oval in raw_over.items():
                key = path.strip().strip("/")
                if not key:
                    raise PolicyError(f"{awhere}: an override has an empty mailbox name")
                overrides[key] = _capability_set(oval, f"{awhere}, override {path!r}", ceiling)
            grants[aname] = AccountGrant(caps, rule, overrides)

        send = SendRules()
        if "send" in pbody:
            sbody = _expect_keys(pbody["send"], f"{pwhere}, 'send'", {"mode"}, {"recipients"})
            if sbody["mode"] not in SEND_MODES:
                raise PolicyError(f"{pwhere}: send 'mode' must be one of {', '.join(SEND_MODES)}")
            recips = sbody.get("recipients", [])
            if not isinstance(recips, list) or not all(isinstance(r, str) for r in recips):
                raise PolicyError(f"{pwhere}: send 'recipients' must be a list of addresses or *@domain")
            bad = [r for r in recips if not _RECIPIENT.match(r.strip())]
            if bad:
                raise PolicyError(f"{pwhere}: {bad[0]!r} is not an address, *@domain or *")
            if sbody["mode"] == "allowlist" and not recips:
                raise PolicyError(f"{pwhere}: send mode 'allowlist' needs at least one entry in 'recipients'")
            send = SendRules(sbody["mode"], tuple(r.strip() for r in recips))
        profiles[pname] = Profile(pname, grants, send)

    default = top["default_profile"]
    if not isinstance(default, str) or default not in profiles:
        raise PolicyError(f"'default_profile' must name one of the profiles ({', '.join(sorted(profiles))})")

    save_folder = top.get("save_folder")
    if save_folder is not None and (not isinstance(save_folder, str) or not save_folder.strip()):
        raise PolicyError("'save_folder' must be a folder path")

    limits = dict(DEFAULT_LIMITS)
    raw_limits = _expect_keys(top.get("limits", {}), "'limits'", set(), set(DEFAULT_LIMITS))
    for key, value in raw_limits.items():
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise PolicyError(f"limit {key!r} must be a whole number of at least 1")
        limits[key] = value
    if limits["page_size"] > limits["max_page_size"]:
        raise PolicyError("limit 'page_size' cannot be larger than 'max_page_size'")

    return Policy(SUPPORTED_VERSION, ceilings, default, profiles, save_folder, limits)


def default_path() -> Path:
    return Path.home() / ".config" / "mailgate" / "policy.json"


def load_policy(path: Path | None = None) -> Policy:
    """Read and validate the policy file. Raises ``PolicyError`` with a reason a person can act on."""
    target = path or default_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PolicyError(f"no policy file at {target}; run 'mailgate setup' to create one") from None
    except OSError as exc:
        raise PolicyError(f"the policy file {target} cannot be read: {exc.strerror}") from None
    except (UnicodeDecodeError, ValueError):
        raise PolicyError("the policy file is not UTF-8 text") from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PolicyError(f"the policy file is not valid JSON (line {exc.lineno}, column {exc.colno})") from None
    except (RecursionError, ValueError):
        raise PolicyError("the policy file is not valid JSON") from None
    try:
        return parse_policy(data)
    except PolicyError:
        raise
    except Exception as exc:  # noqa: BLE001 - any other failure must also fail closed
        raise PolicyError(f"the policy file cannot be used ({type(exc).__name__})") from None


SEND_ORDER = {"draft_only": 0, "confirm": 1, "allowlist": 2}


def widenings(old: Policy | None, new: Policy) -> list[str]:
    """What ``new`` lets agents do that ``old`` did not, in plain sentences; empty when nothing widens.

    Without a readable old policy everything in the new one counts as wider. Comparisons are per profile and
    account: a new account, a capability added, a mailbox that becomes visible, a looser send mode or a new
    recipient pattern each count. Mailboxes are compared through the names each rule lists, so a rule that switches
    from "only" to "all except" counts as wider.
    """
    out: list[str] = []
    for pname, profile in new.profiles.items():
        before = old.profiles.get(pname) if old is not None else None
        label = f"profile {pname!r}: " if len(new.profiles) > 1 else ""
        for aname, grant in profile.accounts.items():
            prev = before.accounts.get(aname) if before is not None else None
            if prev is None:
                caps = ", ".join(c for c in CAPABILITIES if c in grant.capabilities)
                out.append(f"{label}agents may now use {aname} ({caps})")
                continue
            added = grant.capabilities - prev.capabilities
            if added:
                out.append(f"{label}in {aname} agents may now also {', '.join(c for c in CAPABILITIES if c in added)}")
            if _mailboxes_wider(prev.mailboxes, grant.mailboxes):
                out.append(f"{label}in {aname} more mailboxes become visible")
            for path in sorted(set(grant.overrides) | set(prev.overrides)):
                # The effective rights on the override's mailbox, before and after (a removed override counts too).
                gained = grant.capabilities_in(path) - prev.capabilities_in(path)
                if gained:
                    out.append(f"{label}in {aname}/{path} agents may now also {', '.join(sorted(gained))}")
        if old is not None:
            for aname in profile.accounts:
                was_pin = old.accounts.get(aname)
                now_pin = new.accounts.get(aname)
                if was_pin is not None and now_pin is not None and was_pin.uuid != now_pin.uuid:
                    out.append(f"{label}{aname} now means a different account in Mail than before")
        prev_send = before.send if before is not None else SendRules()
        if SEND_ORDER[profile.send.mode] > SEND_ORDER[prev_send.mode]:
            was, now = prev_send.mode.replace("_", " "), profile.send.mode.replace("_", " ")
            out.append(f"{label}sending changes from {was} to {now}")
        new_recipients = set(profile.send.recipients) - set(prev_send.recipients)
        if profile.send.mode == "allowlist" and new_recipients:
            out.append(f"{label}mail to {', '.join(sorted(new_recipients))} may be sent without asking")
    if old is None or (new.save_folder and new.save_folder != old.save_folder):
        if new.save_folder:
            out.append(f"attachments are saved into {new.save_folder}")
    return out


def _mailboxes_wider(old: MailboxRule, new: MailboxRule) -> bool:
    if old.mode == "all_except" and new.mode == "all_except":
        return not set(new.names) >= set(old.names)  # a name removed from the hidden list
    if old.mode == "only" and new.mode == "only":
        return not set(new.names) <= set(old.names)  # a name added to the visible list
    if new.mode == "all_except":
        return True  # only -> all_except opens every unlisted mailbox
    # all_except -> only: wider when a listed mailbox was hidden before, or contains one that was
    return any(_covers(h, n) or _covers(n, h) for h in old.names for n in new.names)
