import copy
import pathlib

import pytest
from fake_mail import sample_mail
from test_gate import POLICY

import mailgate.scripts as scripts
from mailgate import journal
from mailgate.actions import Actions
from mailgate.backend import Attachment
from mailgate.gate import Gate, Refused, make_handle
from mailgate.policy import parse_policy


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(scripts, "STATE_DIR", tmp_path / "state")


@pytest.fixture
def mail():
    m = sample_mail()
    m.rows = {
        "inbox": m.add_message("Work", ("INBOX",), subject="Invoice 12", sender="anna@example.com",
                               text="Please pay.\nThanks", to=("me@example.com", "bob@example.com"), days=1),
        "acme": m.add_message("Work", ("Clients/ACME",), subject="ACME order", days=2),
        "hr": m.add_message("Work", ("HR",), subject="Salary review", days=3),
        "gmail": m.add_message("Gmail", ("INBOX",), subject="Newsletter", days=4),
    }
    return m


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def actions(mail, policy=POLICY, profile=None):
    clock = Clock()
    return Actions(Gate(parse_policy(policy), mail, profile, clock=clock), sleep=clock.sleep, clock=clock)


def h(mail, key):
    return make_handle(mail.summary(mail.rows[key]))


# marks --------------------------------------------------------------------------------------------------------
def test_mark_changes_state_and_journals_before_and_after(mail):
    out = actions(mail).mark([h(mail, "inbox")], read=True, flagged=True)
    assert out[0]["outcome"] == "done" and out[0]["read"] is True and out[0]["flagged"] is True
    change = journal.changes()[0]
    assert change["action"] == "mark" and change["before"]["read"] is False and change["after"]["read"] is True


def test_mark_needs_something_to_change(mail):
    with pytest.raises(Refused, match="say what to change"):
        actions(mail).mark([h(mail, "inbox")])


def test_one_forbidden_handle_changes_nothing(mail):
    with pytest.raises(Refused, match="may not mark"):
        actions(mail).mark([h(mail, "inbox"), h(mail, "acme")], read=True)
    assert not [c for c in mail.calls if c.startswith("mark:")]
    assert journal.changes() == []


def test_hidden_message_cannot_be_marked(mail):
    with pytest.raises(Refused, match="no visible message"):
        actions(mail).mark([h(mail, "hr")], read=True)


def test_too_many_handles(mail):
    with pytest.raises(Refused, match="at most 20"):
        actions(mail).mark([h(mail, "inbox")] * 21, read=True)


# moves --------------------------------------------------------------------------------------------------------
def test_move_into_a_visible_mailbox(mail):
    out = actions(mail).move([h(mail, "inbox")], "Clients")
    assert out[0]["outcome"] == "moved" and out[0]["mailboxes"] == ["Clients"]
    assert mail.summary(mail.rows["inbox"]).mailboxes == ("Clients",)
    assert journal.changes()[0]["source"] == "INBOX"


@pytest.mark.parametrize(("target", "reason"), [("HR", "no visible mailbox"), ("Clients/ACME", "may not move")])
def test_move_into_hidden_or_read_only_mailbox_is_refused(mail, target, reason):
    with pytest.raises(Refused, match=reason):
        actions(mail).move([h(mail, "inbox")], target)
    assert not [c for c in mail.calls if c.startswith("move:")]


def test_move_out_of_a_read_only_mailbox_is_refused(mail):
    with pytest.raises(Refused, match="may not move"):
        actions(mail).move([h(mail, "acme")], "INBOX")


def test_gmail_keeping_the_source_label_is_reported(mail):
    mail.gmail_keeps_source = True
    out = actions(mail).move([h(mail, "inbox")], "Clients")
    assert "still in 'INBOX'" in out[0]["outcome"]
    assert sorted(out[0]["mailboxes"]) == ["Clients", "INBOX"]


def test_message_in_several_mailboxes_needs_from_mailbox(mail):
    row = mail.add_message("Work", ("INBOX", "Clients"), subject="Two labels")
    handle = make_handle(mail.summary(row))
    with pytest.raises(Refused, match="say which one"):
        actions(mail).move([handle], "Sent Messages")
    out = actions(mail).move([handle], "Sent Messages", from_mailbox="inbox")
    assert sorted(out[0]["mailboxes"]) == ["Clients", "Sent Messages"]


def test_move_across_accounts_is_refused(mail):
    policy = copy.deepcopy(POLICY)
    policy["accounts"]["Gmail"]["max"].append("organize")
    policy["profiles"]["assistant"]["accounts"]["Gmail"]["capabilities"].append("organize")
    with pytest.raises(Refused, match="one account per call"):
        actions(mail, policy).move([h(mail, "inbox"), h(mail, "gmail")], "INBOX")


def test_move_to_the_same_mailbox_is_refused(mail):
    with pytest.raises(Refused, match="already in"):
        actions(mail).move([h(mail, "inbox")], "INBOX")


# mailboxes ----------------------------------------------------------------------------------------------------
def test_create_mailbox_at_top_and_inside_a_parent(mail):
    assert actions(mail).create_mailbox("Work", "Projects")["outcome"] == "created"
    assert actions(mail).create_mailbox("Work", "2026", parent="Clients")["mailbox"] == "Clients/2026"
    assert "create:Work:Clients/2026" in mail.calls


@pytest.mark.parametrize("name", ["", "a/b", "x" * 101, "bad\nname"])
def test_create_mailbox_rejects_bad_names(mail, name):
    with pytest.raises(Refused, match="1 to 100 characters"):
        actions(mail).create_mailbox("Work", name)


def test_create_mailbox_needs_organize(mail):
    with pytest.raises(Refused, match="may not create mailboxes"):
        actions(mail).create_mailbox("Gmail", "New")
    with pytest.raises(Refused, match="may not move messages into"):
        actions(mail).create_mailbox("Work", "Sub", parent="Clients/ACME")


def test_create_mailbox_that_would_be_invisible_is_refused(mail):
    policy = copy.deepcopy(POLICY)
    policy["profiles"]["assistant"]["accounts"]["Work"]["mailboxes"] = {"mode": "only", "names": ["INBOX", "Clients"]}
    with pytest.raises(Refused, match="would not be visible"):
        actions(mail, policy).create_mailbox("Work", "Elsewhere")


# drafts -------------------------------------------------------------------------------------------------------
def test_draft_is_saved_with_the_account_address_and_a_handle(mail):
    out = actions(mail).draft("Work", ["bob@example.com"], "Hello", "Body")
    assert out["handle"] and "nothing was sent" in out["outcome"]
    assert mail.last_draft["sender"] == "me@example.com" and mail.last_draft["to"] == ["bob@example.com"]
    assert journal.changes()[0]["action"] == "draft"


@pytest.mark.parametrize(
    ("to", "reason"),
    [([], "at least one recipient"), (["not an address"], "not an email address"), (["a@b"], "not an email address")],
)
def test_draft_checks_recipients(mail, to, reason):
    with pytest.raises(Refused, match=reason):
        actions(mail).draft("Work", to, "Hello", "Body")


def test_draft_in_an_account_without_draft_is_refused(mail):
    with pytest.raises(Refused, match="may not write drafts"):
        actions(mail, profile="reader").draft("Work", ["bob@example.com"], "Hello", "Body")
    with pytest.raises(Refused, match="no visible account"):
        actions(mail).draft("Personal", ["bob@example.com"], "Hello", "Body")


def test_reply_draft_quotes_and_addresses_the_sender(mail):
    out = actions(mail).reply(h(mail, "inbox"), "Paid today.")
    draft = mail.last_draft
    assert out["handle"] and draft["subject"] == "Re: Invoice 12" and draft["to"] == ["anna@example.com"]
    assert draft["body"].startswith("Paid today.\n\nOn ") and "> Please pay.\n> Thanks" in draft["body"]
    assert draft["cc"] == []


def test_reply_all_copies_others_but_not_the_account_itself(mail):
    actions(mail).reply(h(mail, "inbox"), "Noted.", reply_all=True)
    assert mail.last_draft["cc"] == ["bob@example.com"]


def test_reply_to_a_read_only_message_is_refused(mail):
    with pytest.raises(Refused, match="may not draft a reply"):
        actions(mail).reply(h(mail, "acme"), "Hi")


def test_forward_draft_mentions_left_out_attachments(mail):
    mail.messages_[mail.rows["inbox"]].attachments = (Attachment("bill.pdf", "application/pdf", 10),)
    actions(mail).forward(h(mail, "inbox"), ["carol@example.com"], "FYI")
    draft = mail.last_draft
    assert draft["subject"] == "Fwd: Invoice 12" and draft["to"] == ["carol@example.com"]
    assert "Forwarded message" in draft["body"] and "1 attachment(s), not included" in draft["body"]


def test_drafts_lists_only_drafts(mail):
    a = actions(mail)
    a.draft("Work", ["bob@example.com"], "Draft one", "Body")
    assert [v.summary.subject for v in a.drafts("Work")] == ["Draft one"]


# attachments --------------------------------------------------------------------------------------------------
def save_policy(folder, caps=("read", "save")):
    policy = copy.deepcopy(POLICY)
    policy["accounts"]["Work"]["max"].append("save")
    policy["profiles"]["assistant"]["accounts"]["Work"]["capabilities"] = list(caps)
    policy["save_folder"] = str(folder)
    return policy


def with_attachment(mail, name="bill.pdf", data=b"%PDF"):
    row = mail.rows["inbox"]
    mail.messages_[row].attachments = (Attachment(name, "application/pdf", len(data or b"")),)
    if data is not None:
        mail.attachment_data[(row, name)] = data
    return row


def test_save_attachment_writes_into_the_save_folder(mail, tmp_path):
    with_attachment(mail)
    out = actions(mail, save_policy(tmp_path / "saved")).save_attachment(h(mail, "inbox"), "bill.pdf")
    assert out["saved_to"] == str((tmp_path / "saved" / "bill.pdf").resolve()) and out["size"] == 4


def test_save_attachment_never_overwrites(mail, tmp_path):
    with_attachment(mail)
    a = actions(mail, save_policy(tmp_path))
    a.save_attachment(h(mail, "inbox"), "bill.pdf")
    second = a.save_attachment(h(mail, "inbox"), "bill.pdf")
    assert second["saved_to"].endswith("bill (2).pdf")


@pytest.mark.parametrize("name", ["../../.ssh/authorized_keys", "/etc/passwd", "..", ".hidden"])
def test_save_attachment_keeps_hostile_names_inside_the_folder(mail, tmp_path, name):
    with_attachment(mail, name=name)
    out = actions(mail, save_policy(tmp_path / "saved")).save_attachment(h(mail, "inbox"), name)
    assert pathlib.Path(out["saved_to"]).parent == (tmp_path / "saved").resolve()


def test_save_attachment_falls_back_to_mail(mail, tmp_path):
    with_attachment(mail, data=None)
    out = actions(mail, save_policy(tmp_path)).save_attachment(h(mail, "inbox"), "bill.pdf")
    assert out["size"] == len(b"from-script") and any(c.startswith("save_by_script") for c in mail.calls)


def test_save_attachment_needs_save_and_a_folder(mail, tmp_path):
    with_attachment(mail)
    with pytest.raises(Refused, match="may not save"):
        actions(mail, save_policy(tmp_path, caps=("read",))).save_attachment(h(mail, "inbox"), "bill.pdf")
    policy = save_policy(tmp_path)
    del policy["save_folder"]
    with pytest.raises(Refused, match="no save_folder"):
        actions(mail, policy).save_attachment(h(mail, "inbox"), "bill.pdf")


def test_save_attachment_needs_an_existing_name(mail, tmp_path):
    with_attachment(mail)
    with pytest.raises(Refused, match="no attachment named"):
        actions(mail, save_policy(tmp_path)).save_attachment(h(mail, "inbox"), "other.pdf")
