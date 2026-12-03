from datetime import datetime

import pytest
from fake_mail import sample_mail

from mailgate.gate import NOT_VISIBLE, Gate, Refused, make_handle, parse_handle
from mailgate.policy import parse_policy

POLICY = {
    "version": 1,
    "accounts": {
        "Work": {"uuid": "6F1C2A3B-0000-4000-8000-000000000001", "max": ["read", "flag", "organize", "draft"]},
        "Personal": {"uuid": "6F1C2A3B-0000-4000-8000-000000000002", "max": ["read"]},
        "Gmail": {"uuid": "6F1C2A3B-0000-4000-8000-000000000003", "max": ["read", "draft"]},
    },
    "default_profile": "assistant",
    "profiles": {
        "assistant": {
            "accounts": {
                "Work": {
                    "capabilities": ["read", "flag", "organize", "draft"],
                    "mailboxes": {"mode": "all_except", "names": ["Junk", "HR"]},
                    "overrides": {"Clients/ACME": ["read"]},
                },
                "Gmail": {
                    "capabilities": ["read", "draft"],
                    "mailboxes": {"mode": "all_except", "names": ["Medical", "[Gmail]/All Mail"]},
                },
            }
        },
        "reader": {"accounts": {"Work": {"capabilities": ["read"], "mailboxes": {"mode": "only", "names": ["INBOX"]}}}},
    },
    "limits": {"page_size": 10, "max_page_size": 20},
}


@pytest.fixture
def mail():
    m = sample_mail()
    m.rows = {
        "work_inbox": m.add_message("Work", ("INBOX",), subject="Invoice 12", days=1),
        "work_hr": m.add_message("Work", ("HR",), subject="Salary review", days=2),
        "work_acme": m.add_message("Work", ("Clients/ACME",), subject="ACME order", days=3),
        "personal": m.add_message("Personal", ("INBOX",), subject="Dinner", days=4),
        "gmail_inbox": m.add_message("Gmail", ("INBOX",), subject="Newsletter", days=5),
        "gmail_medical": m.add_message("Gmail", ("INBOX", "Medical"), subject="Lab results", days=6),
        "gmail_archived": m.add_message("Gmail", ("[Gmail]/All Mail",), subject="Old receipt", days=7),
    }
    return m


def gate(mail, profile=None, policy=POLICY):
    return Gate(parse_policy(policy), mail, profile)


def handle(mail, key):
    return make_handle(mail.summary(mail.rows[key]))


def subjects(results):
    return sorted(v.summary.subject for v in results)


def test_accounts_lists_only_profile_accounts(mail):
    assert [a.name for a in gate(mail).accounts()] == ["Work", "Gmail"]
    assert [a.name for a in gate(mail, "reader").accounts()] == ["Work"]


def test_pinned_uuid_mismatch_hides_the_account(mail):
    policy = {**POLICY, "accounts": {**POLICY["accounts"], "Work": {"uuid": "6F1C2A3B-0000-4000-8000-0000000000FF",
                                                                    "max": ["read", "flag", "organize", "draft"]}}}
    g = gate(mail, policy=policy)
    assert [a.name for a in g.accounts()] == ["Gmail"]
    assert any("identifier changed" in p for p in g.account_problems())


def test_missing_account_is_reported(mail):
    mail.accounts_ = [a for a in mail.accounts_ if a.name != "Gmail"]
    assert any("Mail does not have" in p for p in gate(mail).account_problems())


def test_mailboxes_hide_hidden_ones(mail):
    paths = [mb.path for mb, _ in gate(mail).mailboxes("Work")]
    assert "HR" not in paths and "Junk" not in paths
    caps = dict((mb.path, c) for mb, c in gate(mail).mailboxes("Work"))
    assert caps["Clients/ACME"] == frozenset({"read"})


def test_mailboxes_of_an_invisible_account_are_refused(mail):
    with pytest.raises(Refused, match="no visible account"):
        gate(mail).mailboxes("Personal")


def test_search_without_account_covers_only_the_visible_scope(mail):
    got = subjects(gate(mail).search())
    assert got == ["ACME order", "Invoice 12", "Newsletter"]


def test_gmail_message_with_a_hidden_label_is_hidden(mail):
    assert "Lab results" not in subjects(gate(mail).search(account="Gmail"))


def test_gmail_archived_message_follows_all_mail_visibility(mail):
    assert "Old receipt" not in subjects(gate(mail).search(account="Gmail"))
    policy = {**POLICY, "profiles": {**POLICY["profiles"], "assistant": {"accounts": {
        "Gmail": {"capabilities": ["read"], "mailboxes": {"mode": "all_except", "names": ["Medical"]}}}}}}
    assert "Old receipt" in subjects(gate(mail, policy=policy).search(account="Gmail"))


def test_search_in_a_named_mailbox(mail):
    assert subjects(gate(mail).search(account="Work", mailbox="inbox")) == ["Invoice 12"]


def test_search_in_a_hidden_mailbox_is_refused(mail):
    with pytest.raises(Refused, match="no visible mailbox 'HR'"):
        gate(mail).search(account="Work", mailbox="HR")


def test_search_mailbox_needs_account(mail):
    with pytest.raises(Refused, match="name the account"):
        gate(mail).search(mailbox="INBOX")


def test_search_page_size_is_capped(mail):
    with pytest.raises(Refused, match="between 1 and 20"):
        gate(mail).search(page_size=21)


def test_search_paging(mail):
    g = gate(mail)
    first = subjects(g.search(page_size=2, page=1))
    second = subjects(g.search(page_size=2, page=2))
    assert len(first) == 2 and len(second) == 1 and not set(first) & set(second)


def test_search_filters_pass_through(mail):
    assert subjects(gate(mail).search(subject="invoice")) == ["Invoice 12"]
    assert subjects(gate(mail).search(since=datetime(2026, 11, 4))) == ["ACME order", "Newsletter"]


def test_search_rechecks_rows_the_backend_returns(mail):
    leaky = mail.search

    def search_everything(query):
        query.scope.update({name: frozenset({"INBOX", "HR", "Medical", "[Gmail]/All Mail"})
                            for name in ("Work", "Personal", "Gmail")})
        return leaky(query)

    mail.search = search_everything
    got = subjects(gate(mail).search())
    assert "Salary review" not in got and "Dinner" not in got and "Lab results" not in got


def test_resolve_gives_capabilities(mail):
    seen = gate(mail).resolve(handle(mail, "work_inbox"), "organize")
    assert seen.capabilities == frozenset({"read", "flag", "organize", "draft"})


def test_resolve_refuses_a_capability_the_mailbox_lacks(mail):
    with pytest.raises(Refused, match="may not move"):
        gate(mail).resolve(handle(mail, "work_acme"), "organize")


@pytest.mark.parametrize("key", ["work_hr", "personal", "gmail_medical", "gmail_archived"])
def test_hidden_message_and_missing_message_get_the_same_answer(mail, key):
    with pytest.raises(Refused) as hidden:
        gate(mail).resolve(handle(mail, key))
    with pytest.raises(Refused) as missing:
        gate(mail).resolve("m1-999999-1")
    assert str(hidden.value) == str(missing.value) == NOT_VISIBLE


def test_forged_handle_with_wrong_gid_is_refused(mail):
    row = mail.rows["work_inbox"]
    with pytest.raises(Refused, match="no visible message"):
        gate(mail).resolve(f"m1-{row}-123")


@pytest.mark.parametrize("bad", ["", "abc", "m1-1", "m2-1-2", "m1--1-2", "m1-1-2; drop", 7])
def test_malformed_handles_are_refused(bad):
    with pytest.raises(Refused, match="not a message handle"):
        parse_handle(bad)


def test_handle_is_not_followed_to_a_new_row(mail):
    old = handle(mail, "work_inbox")
    mail.move_row(mail.rows["work_inbox"], 5000)
    with pytest.raises(Refused, match="no visible message"):
        gate(mail).resolve(old)


def test_page_number_is_capped(mail):
    with pytest.raises(Refused, match="between 1 and 1000"):
        gate(mail).search(page=1001)


def test_message_body_is_capped_by_policy(mail):
    mail.messages_[mail.rows["work_inbox"]].text = "x" * 50
    policy = {**POLICY, "limits": {"page_size": 10, "max_page_size": 20, "max_body_chars": 20}}
    _, msg = gate(mail, policy=policy).message(handle(mail, "work_inbox"), max_chars=1000)
    assert len(msg.text) == 20


def test_thread_returns_only_visible_messages_oldest_first(mail):
    conv = 77
    a = mail.add_message("Work", ("INBOX",), subject="Re: plan", days=10, conversation=conv)
    mail.add_message("Work", ("HR",), subject="Re: plan (HR copy)", days=11, conversation=conv)
    mail.add_message("Work", ("Sent Messages",), subject="Re: plan (sent)", days=9, conversation=conv)
    got = gate(mail).thread(make_handle(mail.summary(a)))
    assert [v.summary.subject for v in got] == ["Re: plan (sent)", "Re: plan"]


def test_accounts_and_mailboxes_are_cached_briefly(mail):
    now = [0.0]
    g = Gate(parse_policy(POLICY), mail, clock=lambda: now[0])
    g.search()
    g.search()
    assert mail.calls.count("accounts") == 1
    now[0] = 11.0
    g.search()
    assert mail.calls.count("accounts") == 2


def test_hidden_row_is_not_followed_to_a_visible_copy(mail):
    shared = 4242
    hidden = mail.add_message("Personal", ("INBOX",), subject="Sent to both", gid=shared)
    mail.add_message("Work", ("INBOX",), subject="Sent to both", gid=shared)
    with pytest.raises(Refused, match="no visible message"):
        gate(mail).resolve(make_handle(mail.summary(hidden)))


def test_mailbox_counts_leave_out_messages_in_hidden_mailboxes(mail):
    mail.add_message("Gmail", ("INBOX",), subject="Plain", days=8)
    counts = {mb.path: (total, unread) for mb, _, total, unread in gate(mail).mailbox_counts("Gmail")}
    # The fixture's Gmail INBOX holds "Newsletter", "Lab results" (also in hidden Medical) and "Plain".
    assert counts["INBOX"] == (2, 2)


def scripting_gate(mail, gmail_rule, overrides=None):
    """A gate over a backend that cannot see Gmail labels (the scripting read path)."""
    import copy

    mail.knows_labels = False
    mail.add_mailbox("Gmail", "[Gmail]/Spam")
    mail.add_mailbox("Gmail", "[Gmail]/Trash")
    policy = copy.deepcopy(POLICY)
    grant = policy["profiles"]["assistant"]["accounts"]["Gmail"]
    grant["mailboxes"] = gmail_rule
    if overrides:
        grant["overrides"] = overrides
    return Gate(parse_policy(policy), mail)


@pytest.mark.parametrize(
    ("rule", "overrides", "usable"),
    [
        ({"mode": "all_except", "names": []}, None, True),
        ({"mode": "all_except", "names": ["[Gmail]/Spam", "[Gmail]/Trash"]}, None, True),
        ({"mode": "all_except", "names": ["Spam"]}, None, True),  # a short name from an older policy
        ({"mode": "all_except", "names": ["Medical"]}, None, False),
        ({"mode": "all_except", "names": ["[Gmail]/All Mail"]}, None, False),
        ({"mode": "only", "names": ["INBOX"]}, None, False),
        ({"mode": "all_except", "names": []}, {"Medical": ["read"]}, False),
    ],
    ids=["all visible", "Spam and Trash hidden", "short Spam name", "a label hidden", "All Mail hidden", "only INBOX",
         "an override"],
)
def test_scripting_path_leaves_out_gmail_rules_that_need_labels(mail, rule, overrides, usable):
    gate = scripting_gate(mail, rule, overrides)
    names = [a.name for a in gate.accounts()]
    assert ("Gmail" in names) is usable
    assert "Work" in names  # IMAP accounts keep any rule: a message there is in one mailbox
    problems = gate.account_problems()
    assert any("Gmail labels" in p for p in problems) is (not usable)
    if not usable:
        with pytest.raises(Refused):
            gate.search(account="Gmail")


def test_index_path_keeps_label_rules(mail):
    gate = Gate(parse_policy(POLICY), mail)
    assert "Gmail" in [a.name for a in gate.accounts()]


def test_scripting_path_counts_come_from_mail_without_scanning(mail):
    # With a hidden mailbox the index path counts through the scope; the scripting path must not scan at all.
    mail.knows_labels = False
    mail.count = lambda q: pytest.fail("counted through the scope on the scripting path")
    gate = Gate(parse_policy(POLICY), mail)
    assert gate.mailbox_counts("Work")


def test_scripting_path_refuses_a_search_of_gmail_all_mail():
    from test_scriptmail import FakeRunner, fields

    from mailgate.scriptmail import ScriptMail

    runner = FakeRunner()
    uuid = "6F1C2A3B-0000-4000-8000-0000000000AA"
    runner.accounts[1]["id"] = uuid
    runner.boxes[("Gmail", "[Gmail]/All Mail")] = [fields(70, "Trashed a moment ago")]
    policy = parse_policy({"version": 1, "accounts": {"Gmail": {"uuid": uuid, "max": ["read"]}},
                           "default_profile": "p", "profiles": {"p": {"accounts": {"Gmail": {
                               "capabilities": ["read"], "mailboxes": {"mode": "all_except",
                                                                       "names": ["[Gmail]/Spam"]}}}}}})
    gate = Gate(policy, ScriptMail(runner))
    assert [a.name for a in gate.accounts()] == ["Gmail"]  # the account qualifies; only All Mail is withheld
    with pytest.raises(Refused):
        gate.search(account="Gmail", mailbox="[Gmail]/All Mail")
    assert not runner.pages("Gmail", "[Gmail]/All Mail")
