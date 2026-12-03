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
    mail.add_mailbox("Work", "Projects")
    row = mail.add_message("Work", ("INBOX", "Clients"), subject="Two labels")
    handle = make_handle(mail.summary(row))
    with pytest.raises(Refused, match="say which one"):
        actions(mail).move([handle], "Projects")
    out = actions(mail).move([handle], "Projects", from_mailbox="inbox")
    assert sorted(out[0]["mailboxes"]) == ["Clients", "Projects"]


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


# sending ------------------------------------------------------------------------------------------------------
def send_policy(mode="confirm", recipients=None, caps=("read", "draft", "send", "trash"), sends_per_hour=10,
                trusted=None):
    policy = copy.deepcopy(POLICY)
    policy["accounts"]["Work"]["max"] += ["send", "trash"]
    policy["profiles"]["assistant"]["accounts"]["Work"]["capabilities"] = list(caps)
    send = {"mode": mode}
    if recipients is not None:
        send["recipients"] = recipients
    if trusted is not None:
        send["trusted"] = {"recipients": trusted[0], "mode": trusted[1]}
    policy["profiles"]["assistant"]["send"] = send
    policy["limits"] = {**policy["limits"], "sends_per_hour": sends_per_hour}
    return policy


class Asker:
    def __init__(self, answer="confirm"):
        self.answer = answer
        self.asked = []

    def __call__(self, title, text, label):
        self.asked.append((title, text, label))
        return self.answer


def sender_actions(mail, policy, answer="confirm"):
    clock = Clock()
    asker = Asker(answer)
    acts = Actions(Gate(parse_policy(policy), mail, None, clock=clock), sleep=clock.sleep, clock=clock, ask=asker)
    return acts, asker


def a_draft(acts, to=("bob@example.com",)):
    return acts.draft("Work", list(to), "Quarterly numbers", "See attached figures.")["handle"]


def test_confirm_mode_shows_the_dialog_and_sends(mail):
    acts, asker = sender_actions(mail, send_policy("confirm"))
    out = acts.send(a_draft(acts))
    assert out["outcome"] == "sent" and out["from"] == "me@example.com" and out["warning"] is None
    title, text, label = asker.asked[0]
    assert "To: bob@example.com" in text and "Subject: Quarterly numbers" in text and label == "Send"
    assert mail.sent[0]["to"] == ["bob@example.com"] and "trash:" in " ".join(mail.calls)


@pytest.mark.parametrize("answer", ["cancel", "timeout"])
def test_no_confirmation_means_no_send(mail, answer):
    acts, _ = sender_actions(mail, send_policy("confirm"), answer=answer)
    with pytest.raises(Refused, match="did not confirm"):
        acts.send(a_draft(acts))
    assert mail.sent == []
    assert journal.changes()[0]["outcome"] == f"not_confirmed:{answer}"


def test_allowlist_sends_known_recipients_without_asking(mail):
    acts, asker = sender_actions(mail, send_policy("allowlist", ["*@example.com"]))
    acts.send(a_draft(acts))
    assert asker.asked == [] and len(mail.sent) == 1


def test_allowlist_asks_for_an_unknown_recipient(mail):
    acts, asker = sender_actions(mail, send_policy("allowlist", ["bob@example.com"]), answer="cancel")
    with pytest.raises(Refused, match="did not confirm"):
        acts.send(a_draft(acts, to=("bob@example.com", "eve@example.org")))
    assert "Not on your list of trusted recipients: eve@example.org" in asker.asked[0][1]
    assert mail.sent == []


def test_send_without_asking_sends_at_once(mail):
    acts, asker = sender_actions(mail, send_policy("auto"))
    out = acts.send(a_draft(acts))
    assert out["outcome"] == "sent" and asker.asked == [] and len(mail.sent) == 1
    assert journal.changes()[0]["outcome"] == "sent"


def test_open_in_mail_opens_a_window_and_sends_nothing(mail):
    acts, asker = sender_actions(mail, send_policy("open_in_mail"))
    handle = a_draft(acts)
    out = acts.send(handle)
    assert out["outcome"] == "opened in Mail" and "review and send" in out["note"]
    assert asker.asked == [] and mail.sent == []
    assert mail.opened[0]["to"] == ["bob@example.com"] and mail.opened[0]["subject"] == "Quarterly numbers"
    assert any(c.startswith("trash:") for c in mail.calls)  # the open window holds the message now
    assert journal.changes()[0]["outcome"] == "opened"


def test_opened_windows_count_towards_the_hourly_cap(mail):
    acts, _ = sender_actions(mail, send_policy("open_in_mail", sends_per_hour=1))
    acts.send(a_draft(acts))
    with pytest.raises(Refused, match="sends per hour"):
        acts.send(a_draft(acts))


def test_trusted_recipients_get_their_own_option(mail):
    acts, asker = sender_actions(mail, send_policy("confirm", trusted=(["*@example.com"], "auto")), answer="cancel")
    acts.send(a_draft(acts, to=("bob@example.com", "ann@example.com")))
    assert asker.asked == [] and len(mail.sent) == 1
    with pytest.raises(Refused, match="did not confirm"):
        acts.send(a_draft(acts, to=("bob@example.com", "eve@example.org")))
    assert "Not on your list of trusted recipients: eve@example.org" in asker.asked[0][1]
    assert len(mail.sent) == 1


def test_off_with_trusted_recipients_refuses_everyone_else(mail):
    acts, _ = sender_actions(mail, send_policy("off", trusted=(["bob@example.com"], "open_in_mail")))
    with pytest.raises(Refused, match="sending to these recipients is off"):
        acts.send(a_draft(acts, to=("eve@example.org",)))
    assert acts.send(a_draft(acts))["outcome"] == "opened in Mail"
    assert mail.sent == []


def test_draft_only_refuses_send(mail):
    acts, _ = sender_actions(mail, send_policy("draft_only"))
    with pytest.raises(Refused, match="sending is off"):
        acts.send(a_draft(acts))


def test_only_drafts_can_be_sent(mail):
    acts, _ = sender_actions(mail, send_policy("confirm"))
    with pytest.raises(Refused, match="sends a draft"):
        acts.send(h(mail, "inbox"))


def test_send_needs_the_send_capability(mail):
    acts, _ = sender_actions(mail, send_policy("confirm", caps=("read", "draft")))
    with pytest.raises(Refused, match="may not send"):
        acts.send(a_draft(acts))


def test_hourly_cap(mail):
    acts, _ = sender_actions(mail, send_policy("allowlist", ["*@example.com"], sends_per_hour=2))
    acts.send(a_draft(acts))
    acts.send(a_draft(acts))
    with pytest.raises(Refused, match="2 sends per hour"):
        acts.send(a_draft(acts))
    assert len(mail.sent) == 2


def test_a_different_from_address_is_reported(mail):
    acts, _ = sender_actions(mail, send_policy("allowlist", ["*@example.com"]))
    real_send = mail.send_message

    def send_from_elsewhere(account, sender, *rest):
        real_send(account, "other@example.org", *rest)

    mail.send_message = send_from_elsewhere
    out = acts.send(a_draft(acts))
    assert out["from"] == "other@example.org" and "not from me@example.com" in out["warning"]


# trash --------------------------------------------------------------------------------------------------------
def test_trash_asks_once_and_moves(mail):
    acts, asker = sender_actions(mail, send_policy("confirm"))
    out = acts.trash([h(mail, "inbox")])
    assert out[0]["outcome"] == "moved to Trash" and len(asker.asked) == 1
    assert "Invoice 12" in asker.asked[0][1] and asker.asked[0][2] == "Move to Trash"


def test_trash_without_confirmation_changes_nothing(mail):
    acts, _ = sender_actions(mail, send_policy("confirm"), answer="cancel")
    with pytest.raises(Refused, match="nothing changed"):
        acts.trash([h(mail, "inbox")])
    assert not [c for c in mail.calls if c.startswith("trash:")]


def test_trash_needs_the_capability(mail):
    acts, asker = sender_actions(mail, send_policy("confirm", caps=("read", "send")))
    with pytest.raises(Refused, match="may not move to Trash"):
        acts.trash([h(mail, "inbox")])
    assert asker.asked == []


def test_a_draft_with_attachments_is_not_sent(mail):
    acts, asker = sender_actions(mail, send_policy("confirm"))
    handle = a_draft(acts)
    row = int(handle.split("-")[1])
    mail.messages_[row].attachments = (Attachment("photo.jpg", "image/jpeg", 10),)
    with pytest.raises(Refused, match="has attachments"):
        acts.send(handle)
    assert asker.asked == [] and mail.sent == []


def test_dialog_says_when_the_text_is_longer_than_shown(mail):
    acts, asker = sender_actions(mail, send_policy("confirm"))
    handle = acts.draft("Work", ["bob@example.com"], "Long", "word " * 400)["handle"]
    acts.send(handle)
    assert "2000 characters; the first 600 are shown" in asker.asked[0][1]


# audit fixes ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("target", ["Sent Messages", "Drafts"])
def test_moves_into_mails_own_mailboxes_are_refused(mail, target):
    with pytest.raises(Refused, match="use mail_trash"):
        actions(mail).move([h(mail, "inbox")], target)
    assert not [c for c in mail.calls if c.startswith("move:")]


@pytest.mark.parametrize("path", ["Trash", "Deleted Messages", "INBOX/Junk", "Cestino", "[Gmail]/Spam", "Spam"])
def test_special_mailbox_names(path):
    from mailgate.actions import is_special_mailbox
    assert is_special_mailbox(path)


def test_ordinary_mailboxes_are_not_special():
    from mailgate.actions import is_special_mailbox
    assert not any(is_special_mailbox(p) for p in ("INBOX", "Clients", "Clients/Sentinel", "Trash talk"))


def test_too_many_recipients_are_refused(mail):
    acts, asker = sender_actions(mail, send_policy("confirm"))
    to = [f"person{n}@example.com" for n in range(21)]
    with pytest.raises(Refused, match="at most 20 recipients"):
        acts.send(acts.draft("Work", to, "Many", "Body")["handle"])
    assert asker.asked == [] and mail.sent == []


def test_dialog_never_cuts_recipient_lines(mail):
    acts, asker = sender_actions(mail, send_policy("confirm"))
    to = [f"a.rather.long.colleague.address.number{n}@example.com" for n in range(19)] + ["last@example.org"]
    acts.send(acts.draft("Work", to, "Many", "word " * 300)["handle"])
    text = asker.asked[0][1]
    assert "last@example.org" in text and len(text) <= 1700 and "characters; the first" in text


def test_address_with_direction_override_is_refused(mail):
    with pytest.raises(Refused, match="not an email address"):
        actions(mail).draft("Work", ["alice\u202emoc.elpmaxe@example.org"], "Hi", "Body")


def test_declines_stop_further_dialogs(mail):
    acts, asker = sender_actions(mail, send_policy("confirm"), answer="cancel")
    for _ in range(3):
        with pytest.raises(Refused, match="did not confirm"):
            acts.send(a_draft(acts))
    with pytest.raises(Refused, match="declined several requests"):
        acts.send(a_draft(acts))
    assert len(asker.asked) == 3


def test_a_send_from_another_address_still_counts_for_the_cap(mail):
    acts, _ = sender_actions(mail, send_policy("allowlist", ["*@example.com"], sends_per_hour=1))
    real_send = mail.send_message
    mail.send_message = lambda account, sender, *rest: real_send(account, "other@example.org", *rest)
    acts.send(a_draft(acts))
    with pytest.raises(Refused, match="1 sends per hour"):
        acts.send(a_draft(acts))


def test_sent_from_ignores_hidden_mailboxes(mail):
    acts, _ = sender_actions(mail, send_policy("allowlist", ["*@example.com"]))

    def lands_in_hr(account, sender, subject, *rest):
        mail.add_message(account, ("HR",), subject=subject, sender="hidden.sender@example.org")

    mail.send_message = lands_in_hr
    out = acts.send(a_draft(acts))
    assert "hidden.sender" not in str(out)


def test_parallel_sends_cannot_both_pass_a_cap_of_one(mail):
    import threading

    acts, _ = sender_actions(mail, send_policy("confirm", sends_per_hour=1))
    drafts = [a_draft(acts), a_draft(acts)]
    results = []

    def run(handle):
        try:
            results.append(acts.send(handle)["outcome"])
        except Refused as exc:
            results.append(str(exc))

    threads = [threading.Thread(target=run, args=(d,)) for d in drafts]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert results.count("sent") == 1 and len(mail.sent) == 1


def test_saved_attachment_is_quarantined(mail, tmp_path, monkeypatch):
    import mailgate.actions as actions_module
    marked = []
    monkeypatch.setattr(actions_module, "_quarantine", lambda path: marked.append(path))
    with_attachment(mail)
    out = actions(mail, save_policy(tmp_path)).save_attachment(h(mail, "inbox"), "bill.pdf")
    assert [str(p) for p in marked] == [out["saved_to"]]


@pytest.mark.parametrize("subject", ["Two  spaces", "Emoji \u2764\ufe0f here", "Tab\there"])
def test_draft_is_found_whatever_the_subject_holds(mail, subject):
    assert actions(mail).draft("Work", ["bob@example.com"], subject, "Body")["handle"]


def test_scripting_path_skips_the_sent_copy_lookup(mail):
    # Without the index the lookup would poll the inbox, where the sent copy is not; the reply names the sender asked.
    acts, _ = sender_actions(mail, send_policy("allowlist", ["*@example.com"]))
    mail.read_path = "scripts"
    real_send = mail.send_message
    mail.send_message = lambda account, sender, *rest: real_send(account, "other@example.org", *rest)
    searched = []
    real_search = mail.search
    mail.search = lambda q: searched.append(q) or real_search(q)
    out = acts.send(a_draft(acts))
    assert out["outcome"] == "sent" and out["warning"] is None
    assert not [q for q in searched if q.subject and not q.drafts]


def test_gmail_move_on_the_scripting_path_does_not_wait_for_labels(mail):
    policy = copy.deepcopy(POLICY)
    policy["accounts"]["Gmail"]["max"].append("organize")
    policy["profiles"]["assistant"]["accounts"]["Gmail"] = {"capabilities": ["read", "organize"]}
    mail.knows_labels = False
    acts = actions(mail, policy)
    seen = acts.gate.search(account="Gmail", mailbox="INBOX", page_size=1)[0]
    acts._wait = lambda *a, **k: pytest.fail("waited for a label the backend cannot see")
    out = acts.move([seen.handle], "Medical", from_mailbox="INBOX")[0]
    assert "cannot see labels" in out["outcome"] and out["new_handle"] == seen.handle
