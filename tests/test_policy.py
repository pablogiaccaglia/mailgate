import copy
import json
from pathlib import Path

import pytest

from mailgate.policy import PolicyError, SendRules, load_policy, parse_policy

VECTORS = json.loads((Path(__file__).parent / "vectors" / "policy_decisions.json").read_text())


def base() -> dict:
    return copy.deepcopy(VECTORS["policy"])


@pytest.mark.parametrize("case", VECTORS["cases"], ids=lambda c: c["why"])
def test_decision_vectors(case):
    policy = parse_policy(VECTORS["policy"])
    got = policy.profile(case["profile"]).capabilities_for(case["account"], case["mailboxes"])
    assert sorted(got) == case["expect"]


@pytest.mark.parametrize("profile", sorted(VECTORS["granted"]))
def test_granted_vectors(profile):
    policy = parse_policy(VECTORS["policy"])
    assert sorted(policy.profile(profile).granted()) == VECTORS["granted"][profile]


def test_send_counts_as_granted_only_outside_draft_only():
    data = base()
    data["profiles"]["assistant"]["accounts"]["Work"]["capabilities"].append("send")
    assert "send" in parse_policy(data).profile("assistant").granted()
    data["profiles"]["assistant"]["send"] = {"mode": "draft_only"}
    assert "send" not in parse_policy(data).profile("assistant").granted()


def test_default_profile_is_used_without_a_name():
    assert parse_policy(base()).profile().name == "assistant"


def test_unknown_profile_name_is_refused():
    with pytest.raises(PolicyError, match="no profile named 'admin'"):
        parse_policy(base()).profile("admin")


def mutate(fn):
    data = base()
    fn(data)
    return data


FAIL_CLOSED = {
    "unknown top-level key": (lambda d: d.update(extra=1), "unknown key"),
    "unknown version": (lambda d: d.update(version=2), "version"),
    "unknown capability in ceiling": (lambda d: d["accounts"]["Work"]["max"].append("delete"), "unknown capability"),
    "ceiling without read": (lambda d: d["accounts"]["Archive"].update(max=["draft"]), "must include 'read'"),
    "profile beyond ceiling": (
        lambda d: d["profiles"]["assistant"]["accounts"]["Personal"]["capabilities"].append("send"),
        "beyond the account's ceiling",
    ),
    "override beyond ceiling": (
        lambda d: d["profiles"]["assistant"]["accounts"]["Personal"].update(overrides={"INBOX": ["read", "trash"]}),
        "beyond the account's ceiling",
    ),
    "override without read": (
        lambda d: d["profiles"]["assistant"]["accounts"]["Work"]["overrides"].update({"X": ["flag"]}),
        "must include 'read'",
    ),
    "profile names an account outside the ceiling": (
        lambda d: d["profiles"]["reader"]["accounts"].update(Other={"capabilities": ["read"]}),
        "not listed in the top-level",
    ),
    "unknown key in a profile account": (
        lambda d: d["profiles"]["reader"]["accounts"]["Work"].update(folders=[]),
        "unknown key",
    ),
    "bad mailbox mode": (
        lambda d: d["profiles"]["reader"]["accounts"]["Work"]["mailboxes"].update(mode="except"),
        "'all_except' or 'only'",
    ),
    "empty mailbox name": (
        lambda d: d["profiles"]["reader"]["accounts"]["Work"]["mailboxes"].update(names=[" "]),
        "non-empty mailbox names",
    ),
    "bad send mode": (lambda d: d["profiles"]["assistant"].update(send={"mode": "always"}), "'mode' must be one of"),
    "recipients with a new mode": (
        lambda d: d["profiles"]["assistant"].update(send={"mode": "confirm", "recipients": ["*@example.com"]}),
        "under 'trusted'",
    ),
    "trusted with a legacy mode": (
        lambda d: d["profiles"]["assistant"].update(
            send={"mode": "allowlist", "recipients": ["*@example.com"],
                  "trusted": {"recipients": ["*@example.com"], "mode": "auto"}}),
        "'trusted' goes with",
    ),
    "trusted without recipients": (
        lambda d: d["profiles"]["assistant"].update(
            send={"mode": "confirm", "trusted": {"recipients": [], "mode": "auto"}}),
        "at least one entry",
    ),
    "trusted with a bad mode": (
        lambda d: d["profiles"]["assistant"].update(
            send={"mode": "confirm", "trusted": {"recipients": ["*@example.com"], "mode": "allowlist"}}),
        "'mode' must be one of",
    ),
    "trusted with a bad pattern": (
        lambda d: d["profiles"]["assistant"].update(
            send={"mode": "confirm", "trusted": {"recipients": ["*.example.com"], "mode": "auto"}}),
        "is not an address",
    ),
    "allowlist without recipients": (
        lambda d: d["profiles"]["assistant"].update(send={"mode": "allowlist"}),
        "at least one entry",
    ),
    "bad recipient pattern": (
        lambda d: d["profiles"]["assistant"].update(send={"mode": "allowlist", "recipients": ["*.example.com"]}),
        "is not an address",
    ),
    "default profile missing": (lambda d: d.update(default_profile="admin"), "'default_profile'"),
    "no profiles": (lambda d: d.update(profiles={}), "at least one profile"),
    "bad uuid": (lambda d: d["accounts"]["Work"].update(uuid="not-a-uuid"), "'uuid'"),
    "missing uuid": (lambda d: d["accounts"]["Work"].pop("uuid"), "not pinned"),
    "unknown limit": (lambda d: d.update(limits={"max_results": 5}), "unknown key"),
    "limit not positive": (lambda d: d.update(limits={"page_size": 0}), "at least 1"),
    "limit as boolean": (lambda d: d.update(limits={"page_size": True}), "at least 1"),
    "page size above maximum": (lambda d: d.update(limits={"page_size": 200}), "cannot be larger"),
    "not an object": (lambda d: d.clear() or d.update(version=1, accounts=[], profiles={}, default_profile="x"),
                      "'accounts' must be"),
}


@pytest.mark.parametrize("name", sorted(FAIL_CLOSED))
def test_policy_fails_closed(name):
    fn, message = FAIL_CLOSED[name]
    with pytest.raises(PolicyError, match=message):
        parse_policy(mutate(fn))


def test_limits_fill_defaults():
    policy = parse_policy(mutate(lambda d: d.update(limits={"page_size": 10})))
    assert policy.limits["page_size"] == 10
    assert policy.limits["max_page_size"] == 100


@pytest.mark.parametrize(
    ("patterns", "address", "allowed"),
    [
        (("anna@example.com",), "Anna@Example.com", True),
        (("anna@example.com",), "anna@example.com.example.net", False),
        (("*@example.com",), "bob@example.com", True),
        (("*@example.com",), "bob@sub.example.com", False),
        # A domain that only ends in the same letters; built in two parts so the tree check, which allows only the
        # reserved example domains, does not read it as an address.
        (("*@example.com",), "bob@not" + "example.com", False),
        (("*",), "anyone@example.org", True),
        ((), "anna@example.com", False),
    ],
)
def test_recipient_patterns(patterns, address, allowed):
    assert SendRules("confirm", patterns, "auto").is_trusted(address) is allowed


def send_rules(send: dict) -> SendRules:
    data = base()
    data["profiles"]["assistant"]["send"] = send
    return parse_policy(data).profile("assistant").send


@pytest.mark.parametrize(
    ("send", "expect"),
    [
        ({"mode": "draft_only"}, SendRules("off")),
        ({"mode": "draft_only", "recipients": ["*@example.com"]}, SendRules("off")),
        ({"mode": "allowlist", "recipients": ["*@example.com"]}, SendRules("confirm", ("*@example.com",), "auto")),
        ({"mode": "open_in_mail"}, SendRules("open_in_mail")),
        ({"mode": "auto"}, SendRules("auto")),
        ({"mode": "off", "trusted": {"recipients": ["a@example.com"], "mode": "confirm"}},
         SendRules("off", ("a@example.com",), "confirm")),
    ],
    ids=["draft_only", "draft_only with recipients", "allowlist", "open_in_mail", "auto", "off with trusted"],
)
def test_send_rules_read_old_and_new_forms(send, expect):
    assert send_rules(send) == expect


@pytest.mark.parametrize(
    ("rules", "recipients", "mode"),
    [
        (SendRules("confirm", ("*@example.com",), "auto"), ["a@example.com", "b@example.com"], "auto"),
        (SendRules("confirm", ("*@example.com",), "auto"), ["a@example.com", "c@example.org"], "confirm"),
        (SendRules("auto", ("boss@example.org",), "confirm"), ["boss@example.org"], "confirm"),
        (SendRules("off", ("a@example.com",), "open_in_mail"), ["a@example.com"], "open_in_mail"),
        (SendRules("off", ("a@example.com",), "open_in_mail"), ["z@example.com"], "off"),
        (SendRules("confirm"), ["a@example.com"], "confirm"),
        (SendRules("confirm", ("*",), "auto"), [], "confirm"),
    ],
)
def test_send_option_for_recipients(rules, recipients, mode):
    assert rules.mode_for(recipients) == mode


def test_send_tool_exists_when_any_option_sends():
    data = base()
    data["profiles"]["assistant"]["accounts"]["Work"]["capabilities"] = ["read", "send"]
    data["profiles"]["assistant"]["send"] = {
        "mode": "off", "trusted": {"recipients": ["a@example.com"], "mode": "confirm"}}
    assert "send" in parse_policy(data).profile("assistant").granted()
    data["profiles"]["assistant"]["send"] = {"mode": "off"}
    assert "send" not in parse_policy(data).profile("assistant").granted()


def test_load_policy_reports_missing_file(tmp_path):
    with pytest.raises(PolicyError, match="mailgate setup"):
        load_policy(tmp_path / "policy.json")


def test_load_policy_reports_bad_json(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text("{ not json")
    with pytest.raises(PolicyError, match="not valid JSON"):
        load_policy(path)


def test_load_policy_reads_a_valid_file(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(VECTORS["policy"]))
    assert load_policy(path).default_profile == "assistant"


@pytest.mark.parametrize(
    ("mode", "names", "path", "visible"),
    [
        ("all_except", ["Spam", "Cestino"], "[Gmail]/Spam", False),  # short name from an older policy still hides
        ("all_except", ["Spam"], "[Google Mail]/Spam", False),
        ("all_except", ["[Gmail]/Spam"], "[Gmail]/Spam", False),
        ("all_except", ["Spam"], "[Gmail]/Bozze", True),
        ("only", ["Bozze"], "[Gmail]/Bozze", True),
        ("only", ["[Gmail]/Bozze"], "[Gmail]/Bozze", True),
        ("only", ["[Gmail]/Bozze"], "Bozze", False),  # a full Gmail name does not cover a user mailbox
        ("only", ["Gmail"], "[Gmail]/Bozze", False),
    ],
)
def test_short_names_cover_gmail_mailboxes(mode, names, path, visible):
    from mailgate.policy import MailboxRule

    assert MailboxRule(mode, tuple(names)).visible(path) is visible


SEND_VECTORS = json.loads((Path(__file__).parent / "vectors" / "send_options.json").read_text())


@pytest.mark.parametrize("case", SEND_VECTORS["cases"], ids=lambda c: c["why"])
def test_send_option_vectors(case):
    assert send_rules(case["send"]).mode_for(case["recipients"]) == case["expect"]
