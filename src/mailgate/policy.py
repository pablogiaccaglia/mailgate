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
SEND_MODES: tuple[str, ...] = ("off", "open_in_mail", "confirm", "auto")
# Values written before the four send options; read with their old meaning (see parse_policy).
LEGACY_SEND_MODES: tuple[str, ...] = ("draft_only", "allowlist")
# How much a send option leaves to the agent. Open in Mail and Ask each time rank equal: the person acts on every
# message under both. Raising the rank of any recipient's option counts as widening access.
SEND_RANK: dict[str, int] = {"off": 0, "open_in_mail": 1, "confirm": 1, "auto": 2}
SEND_LABELS: dict[str, str] = {
    "off": "off (drafts only)",
    "open_in_mail": "open in Mail",
    "confirm": "ask each time",
    "auto": "send without asking",
}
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
    """What ``mail_send`` does: ``mode`` for any draft, ``trusted_mode`` for a draft whose recipients all match
    ``trusted`` (when a trusted list exists)."""

    mode: str = "off"
    trusted: tuple[str, ...] = ()
    trusted_mode: str | None = None

    def modes(self) -> frozenset[str]:
        """Every option this profile can apply to some draft."""
        return frozenset({self.mode} | ({self.trusted_mode} if self.trusted_mode is not None else set()))

    @property
    def sends(self) -> bool:
        """True when some draft can reach Mail's Send (so ``mail_send`` exists)."""
        return any(m != "off" for m in self.modes())

    def option_of(self, address: str) -> str:
        """The option for mail to this one address."""
        return self.trusted_mode if self.trusted_mode is not None and self.is_trusted(address) else self.mode

    def mode_for(self, recipients: Iterable[str]) -> str:
        """The option for a draft: the strictest option among its recipients, so adding a recipient never loosens it.

        Between two options of the same rank (open in Mail, ask each time) the profile's own option wins."""
        options = {self.option_of(r) for r in recipients} or {self.mode}
        return min(options, key=lambda m: (SEND_RANK[m], m != self.mode))

    def is_trusted(self, address: str) -> bool:
        """True when ``address`` matches one of the trusted patterns."""
        addr = address.strip().lower()
        for pattern in self.trusted:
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
        if not self.send.sends:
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


def _parse_patterns(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(r, str) for r in value):
        raise PolicyError(f"{where} must be a list of addresses, *@domain or *")
    bad = [r for r in value if not _RECIPIENT.match(r.strip())]
    if bad:
        raise PolicyError(f"{where}: {bad[0]!r} is not an address, *@domain or *")
    return tuple(r.strip() for r in value)


def _parse_send(raw: object, where: str) -> SendRules:
    """The send rules of one profile. Older values keep their meaning: ``draft_only`` is ``off``, and ``allowlist``
    with ``recipients`` is ``confirm`` with those recipients trusted under ``auto``."""
    body = _expect_keys(raw, where, {"mode"}, {"recipients", "trusted"})
    mode = body["mode"]
    if mode not in SEND_MODES + LEGACY_SEND_MODES:
        raise PolicyError(f"{where}: 'mode' must be one of {', '.join(SEND_MODES)}")
    if mode in LEGACY_SEND_MODES:
        if "trusted" in body:
            raise PolicyError(f"{where}: 'trusted' goes with the modes {', '.join(SEND_MODES)}, not {mode!r}")
        recips = _parse_patterns(body.get("recipients", []), f"{where}, 'recipients'")
        if mode == "draft_only":
            return SendRules("off")  # recipients meant nothing under draft_only
        if not recips:
            raise PolicyError(f"{where}: mode 'allowlist' needs at least one entry in 'recipients'")
        return SendRules("confirm", recips, "auto")
    if "recipients" in body and mode == "confirm" and "trusted" not in body:
        # Settings pages before the four options wrote the recipient list under every mode, and 'confirm' ignored
        # it: keep reading such files the same way.
        _parse_patterns(body["recipients"], f"{where}, 'recipients'")
        return SendRules("confirm")
    if "recipients" in body:
        raise PolicyError(f"{where}: list trusted recipients under 'trusted' (with their own 'mode')")
    if "trusted" not in body:
        return SendRules(mode)
    tbody = _expect_keys(body["trusted"], f"{where}, 'trusted'", {"recipients", "mode"}, set())
    if tbody["mode"] not in SEND_MODES:
        raise PolicyError(f"{where}, 'trusted': 'mode' must be one of {', '.join(SEND_MODES)}")
    trusted = _parse_patterns(tbody["recipients"], f"{where}, 'trusted', 'recipients'")
    if not trusted:
        raise PolicyError(f"{where}, 'trusted': 'recipients' needs at least one entry")
    return SendRules(mode, trusted, tbody["mode"])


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
            send = _parse_send(pbody["send"], f"{pwhere}, 'send'")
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
        out += [label + line for line in _send_wider(before.send if before is not None else SendRules(), profile.send)]
    if old is None or (new.save_folder and new.save_folder != old.save_folder):
        if new.save_folder:
            out.append(f"attachments are saved into {new.save_folder}")
    return out


def _sample_address(pattern: str) -> str:
    """An address that matches ``pattern`` and no narrower pattern a person would write."""
    if pattern == "*":
        return "someone@unlisted.example.net"
    if pattern.startswith("*@"):
        return "someone.else" + pattern[1:]
    return pattern


def _send_wider(old: SendRules, new: SendRules) -> list[str]:
    """Each way the new send rules leave more to the agent, for any recipient.

    A draft gets the strictest option among its recipients (``SendRules.mode_for``), so the rules are wider exactly
    when some single address gets a higher-ranked option. Every pattern of either list, and an address on neither,
    stands for the addresses it covers."""
    out = []
    what = {"open_in_mail": "opens in Mail", "confirm": "asks you each time", "auto": "is sent without asking"}
    if SEND_RANK[new.mode] > SEND_RANK[old.mode]:
        out.append(f"sending changes from {SEND_LABELS[old.mode]} to {SEND_LABELS[new.mode]}")
    raised: dict[str, list[str]] = {}
    for pattern in dict.fromkeys((*old.trusted, *new.trusted)):
        address = _sample_address(pattern)
        before, after = old.option_of(address), new.option_of(address)
        if SEND_RANK[after] > SEND_RANK[before] and not (after == new.mode and SEND_RANK[new.mode] > SEND_RANK[old.mode]
                                                         and before == old.mode):
            raised.setdefault(after, []).append(pattern)
    for option, patterns in raised.items():
        out.append(f"mail to {', '.join(patterns)} {what[option]}")
    other = "someone@unlisted.example.net"
    if not out and SEND_RANK[new.option_of(other)] > SEND_RANK[old.option_of(other)]:
        out.append(f"mail to recipients outside your trusted list {what[new.option_of(other)]}")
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
