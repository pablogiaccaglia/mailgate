import copy

import pytest

from mailgate.policy import parse_policy, widenings

BASE = {
    "version": 1,
    "accounts": {"Work": {"uuid": "6F1C2A3B-0000-4000-8000-000000000001", "max": ["read", "draft", "send", "flag"]},
                 "Home": {"uuid": "6F1C2A3B-0000-4000-8000-000000000002", "max": ["read"]}},
    "default_profile": "p",
    "profiles": {"p": {"accounts": {
        "Work": {"capabilities": ["read"], "mailboxes": {"mode": "only", "names": ["INBOX"]}},
    }}},
}


def changed(fn):
    data = copy.deepcopy(BASE)
    fn(data)
    return widenings(parse_policy(BASE), parse_policy(data))


def test_identical_policy_is_not_wider():
    assert changed(lambda d: None) == []


def test_new_account_is_wider():
    out = changed(lambda d: d["profiles"]["p"]["accounts"].update(Home={"capabilities": ["read"]}))
    assert out == ["agents may now use Home (read)"]


def test_added_capability_is_wider():
    out = changed(lambda d: d["profiles"]["p"]["accounts"]["Work"].update(capabilities=["read", "draft"]))
    assert out == ["in Work agents may now also draft"]


def test_removed_capability_is_narrower():
    data = copy.deepcopy(BASE)
    data["profiles"]["p"]["accounts"]["Work"]["capabilities"] = ["read", "flag"]
    assert widenings(parse_policy(data), parse_policy(BASE)) == []


def work(d):
    return d["profiles"]["p"]["accounts"]["Work"]


def test_more_visible_mailboxes_are_wider():
    assert changed(lambda d: work(d)["mailboxes"].update(names=["INBOX", "HR"]))
    assert changed(lambda d: work(d).update(mailboxes={"mode": "all_except", "names": []}))


def test_fewer_visible_mailboxes_are_narrower():
    assert changed(lambda d: work(d)["mailboxes"].update(names=[])) == []


def test_hidden_list_shrinking_is_wider():
    before = copy.deepcopy(BASE)
    before["profiles"]["p"]["accounts"]["Work"]["mailboxes"] = {"mode": "all_except", "names": ["HR", "Junk"]}
    after = copy.deepcopy(before)
    after["profiles"]["p"]["accounts"]["Work"]["mailboxes"]["names"] = ["Junk"]
    assert widenings(parse_policy(before), parse_policy(after)) == ["in Work more mailboxes become visible"]
    assert widenings(parse_policy(after), parse_policy(before)) == []


def test_looser_send_mode_and_new_recipients_are_wider():
    def go(d):
        d["profiles"]["p"]["accounts"]["Work"]["capabilities"] = ["read", "send"]
        d["profiles"]["p"]["send"] = {"mode": "allowlist", "recipients": ["*@example.com"]}
    out = changed(go)
    assert "sending changes from off (drafts only) to ask each time" in out
    assert "mail to *@example.com is sent without asking" in out


def send_policy(send):
    d = copy.deepcopy(BASE)
    d["profiles"]["p"]["accounts"]["Work"]["capabilities"] = ["read", "send"]
    d["profiles"]["p"]["send"] = send
    return parse_policy(d)


@pytest.mark.parametrize(
    ("before", "after", "expect"),
    [
        ({"mode": "off"}, {"mode": "open_in_mail"}, ["sending changes from off (drafts only) to open in Mail"]),
        ({"mode": "open_in_mail"}, {"mode": "confirm"}, []),
        ({"mode": "confirm"}, {"mode": "open_in_mail"}, []),
        ({"mode": "confirm"}, {"mode": "auto"}, ["sending changes from ask each time to send without asking"]),
        ({"mode": "auto"}, {"mode": "confirm"}, []),
        ({"mode": "confirm"}, {"mode": "confirm", "trusted": {"recipients": ["*@example.com"], "mode": "auto"}},
         ["mail to *@example.com is sent without asking"]),
        ({"mode": "confirm", "trusted": {"recipients": ["*@example.com"], "mode": "auto"}},
         {"mode": "confirm", "trusted": {"recipients": ["*@example.com", "a@example.org"], "mode": "auto"}},
         ["mail to a@example.org is sent without asking"]),
        ({"mode": "confirm", "trusted": {"recipients": ["*@example.com"], "mode": "auto"}},
         {"mode": "confirm"}, []),
        ({"mode": "allowlist", "recipients": ["*@example.com"]},
         {"mode": "confirm", "trusted": {"recipients": ["*@example.com"], "mode": "auto"}}, []),
        ({"mode": "off"}, {"mode": "off", "trusted": {"recipients": ["a@example.com"], "mode": "open_in_mail"}},
         ["mail to a@example.com opens in Mail"]),
        ({"mode": "auto", "trusted": {"recipients": ["*"], "mode": "confirm"}}, {"mode": "auto"},
         ["mail to * is sent without asking"]),
        ({"mode": "auto", "trusted": {"recipients": ["a@example.com", "b@example.com"], "mode": "confirm"}},
         {"mode": "auto", "trusted": {"recipients": ["a@example.com"], "mode": "confirm"}},
         ["mail to b@example.com is sent without asking"]),
        ({"mode": "auto", "trusted": {"recipients": ["boss@example.com"], "mode": "off"}}, {"mode": "auto"},
         ["mail to boss@example.com is sent without asking"]),
        ({"mode": "auto", "trusted": {"recipients": ["boss@example.com"], "mode": "off"}},
         {"mode": "auto", "trusted": {"recipients": ["boss@example.com"], "mode": "confirm"}},
         ["mail to boss@example.com asks you each time"]),
        ({"mode": "confirm", "trusted": {"recipients": ["a@example.com"], "mode": "auto"}},
         {"mode": "confirm", "trusted": {"recipients": ["*@example.com"], "mode": "auto"}},
         ["mail to *@example.com is sent without asking"]),
    ],
    ids=["off to open", "open to confirm", "confirm to open", "confirm to auto", "auto to confirm", "trusted added",
         "trusted pattern added", "trusted removed", "allowlist to its new form", "trusted open under off",
         "stricter list for everyone removed", "pattern left a stricter list", "never-send list removed",
         "never-send list loosened", "address widened to its domain"],
)
def test_send_option_widenings(before, after, expect):
    assert widenings(send_policy(before), send_policy(after)) == expect


def test_no_old_policy_counts_everything():
    assert widenings(None, parse_policy(BASE)) == ["agents may now use Work (read)"]


def test_repinned_account_is_wider():
    out = changed(lambda d: d["accounts"]["Work"].update(uuid="6F1C2A3B-0000-4000-8000-0000000000AA"))
    assert out == ["Work now means a different account in Mail than before"]


def test_switch_from_all_except_to_only_is_wider_when_a_hidden_mailbox_is_listed():
    before = copy.deepcopy(BASE)
    work(before)["mailboxes"] = {"mode": "all_except", "names": ["HR"]}
    listed_hidden = copy.deepcopy(before)
    work(listed_hidden)["mailboxes"] = {"mode": "only", "names": ["INBOX", "HR"]}
    listed_visible = copy.deepcopy(before)
    work(listed_visible)["mailboxes"] = {"mode": "only", "names": ["INBOX"]}
    assert widenings(parse_policy(before), parse_policy(listed_hidden)) == ["in Work more mailboxes become visible"]
    assert widenings(parse_policy(before), parse_policy(listed_visible)) == []


def test_removing_a_narrowing_override_is_wider():
    before = copy.deepcopy(BASE)
    work(before).update(capabilities=["read", "draft"], mailboxes={"mode": "all_except", "names": []},
                        overrides={"Legal": ["read"]})
    after = copy.deepcopy(before)
    del work(after)["overrides"]
    assert widenings(parse_policy(before), parse_policy(after)) == ["in Work/Legal agents may now also draft"]
