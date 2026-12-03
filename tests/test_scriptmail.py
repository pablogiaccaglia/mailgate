"""The scripting read backend with a fake script runner: no Mail, no scripts."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

import mailgate.applemail as applemail
import mailgate.scriptmail as scriptmail
from mailgate.backend import MailError, Query
from mailgate.index import IndexUnavailable
from mailgate.scriptmail import ScriptMail, conversation_for, default_backend, gid_for, normalise_subject

EPOCH = datetime(2026, 11, 1, 9, 0, tzinfo=UTC).timestamp()


def fields(row, subject="Hello", sender="Ann Example <ann@example.com>", minutes=0, read=1, flagged=0, rfc=None,
           attachments=0):
    """One message as page.applescript reports it; a bigger ``minutes`` is an older message."""
    return [row, rfc if rfc is not None else f"<{row}@example.com>", subject, sender, EPOCH - minutes * 60, read,
            flagged, attachments]


class FakeRunner:
    """Canned answers per script name. ``boxes`` maps (account, path) to its messages, newest first."""

    def __init__(self):
        self.accounts = [
            {"name": "Work", "id": "aaaa-1", "type": "imap", "addresses": ["me@example.com"]},
            {"name": "Gmail", "id": "aaaa-2", "type": "imap", "addresses": ["me@example.org"]},
        ]
        self.trees = {
            "Work": ["INBOX", "Drafts", "HR", "Archive"],
            "Gmail": ["INBOX", "[Gmail]/All Mail", "[Gmail]/Drafts", "[Gmail]/Spam", "Medical"],
        }
        self.boxes: dict[tuple[str, str], list[list]] = {}
        self.bcc: list[str] = []
        self.attachments: list[str] = []
        self.calls: list[tuple] = []
        self.one: dict[tuple[str, str, int], list] = {}
        self.fail_one = False

    def __call__(self, name, *args, timeout=30.0, writes_account=None):
        self.calls.append((name, *args))
        if name == "accounts.js":
            return self.accounts
        if name == "mailboxes.js":
            return self.trees[args[0]]
        if name == "unread.js":
            return {p: 2 for p in self.trees[args[0]]}
        if name == "page.applescript":
            account, path, first, last = args[0], args[1], int(args[2]), int(args[3])
            assert last - first <= 49, "a page is at most 50 messages"
            return self.boxes.get((account, path), [])[first - 1:last]
        if name == "one.js":
            if self.fail_one:
                raise MailError("Mail has no such object")
            account, path, row = args[0], args[1], int(args[2])
            if (account, path, row) in self.one:
                return self.one[(account, path, row)]
            for message in self.boxes.get((account, path), []):
                if message[0] == row:
                    return message
            raise MailError("Mail has no such object")
        if name == "message.js":
            return {"content": "  Body\n\n\n text ", "to": ["me@example.com"], "cc": [], "bcc": self.bcc,
                    "attachments": self.attachments}
        if name == "create_mailbox.applescript":
            return {"created": True}
        if name == "send.applescript":
            return {"sent": True}
        if name == "open_compose.applescript":
            return {"opened": True}
        return {}

    def pages(self, account=None, path=None):
        return [c for c in self.calls if c[0] == "page.applescript" and (account is None or c[1:3] == (account, path))]


@pytest.fixture
def runner():
    r = FakeRunner()
    r.boxes[("Work", "INBOX")] = [fields(1000 - i, f"Msg {i}", minutes=i) for i in range(500)]
    return r


def scope(**kw):
    return {name: frozenset(paths) for name, paths in kw.items()}


def test_scope_only_work_inbox(runner):
    mail = ScriptMail(runner)
    found = mail.search(Query(scope=scope(Work={"INBOX"}), limit=5))
    assert [s.row for s in found] == [1000, 999, 998, 997, 996]
    assert {c[1] for c in runner.pages()} == {"Work"}


def test_mailbox_outside_scope_is_never_scanned(runner):
    runner.boxes[("Work", "HR")] = [fields(5, "secret")]
    mail = ScriptMail(runner)
    assert mail.search(Query(scope=scope(Work={"INBOX"}), mailbox=("Work", "HR"))) == []
    assert mail.search(Query(scope=scope(Work={"HR"}), mailbox=("Gmail", "INBOX"))) == []
    assert mail.search(Query(scope={}, mailbox=("Work", "HR"))) == []
    assert runner.pages() == []


def test_account_outside_scope_is_never_scanned(runner):
    runner.boxes[("Gmail", "INBOX")] = [fields(7, "gmail")]
    mail = ScriptMail(runner)
    mail.search(Query(scope=scope(Work={"INBOX"})))
    assert runner.pages("Gmail", "INBOX") == []


def test_inbox_hidden_by_scope_is_not_scanned(runner):
    mail = ScriptMail(runner)
    assert mail.search(Query(scope=scope(Work={"HR"}))) == []
    assert runner.pages() == []


def test_window_is_200_in_pages_of_50(runner):
    mail = ScriptMail(runner)
    assert mail.count(Query(scope=scope(Work={"INBOX"}))) == 200
    pages = runner.pages("Work", "INBOX")
    assert [(int(c[3]), int(c[4])) for c in pages] == [(1, 50), (51, 100), (101, 150), (151, 200)]


def test_short_mailbox_stops_after_one_page(runner):
    runner.boxes[("Work", "HR")] = [fields(5), fields(4)]
    mail = ScriptMail(runner)
    assert mail.count(Query(scope=scope(Work={"HR"}), mailbox=("Work", "HR"))) == 2
    assert len(runner.pages("Work", "HR")) == 1


def test_search_stops_when_enough_matches_found(runner):
    mail = ScriptMail(runner)
    assert len(mail.search(Query(scope=scope(Work={"INBOX"}), limit=10))) == 10
    assert len(runner.pages("Work", "INBOX")) == 1


def test_offset_limit_and_order(runner):
    mail = ScriptMail(runner)
    q = Query(scope=scope(Work={"INBOX"}), offset=2, limit=3)
    assert [s.row for s in mail.search(q)] == [998, 997, 996]
    old = Query(scope=scope(Work={"INBOX"}), limit=2, oldest_first=True)
    assert [s.row for s in mail.search(old)] == [801, 802]  # oldest of the newest 200


def test_filters(runner):
    runner.boxes[("Work", "INBOX")] = [
        fields(10, "Invoice June", "Bob Baker <bob@example.net>", minutes=0, read=0, flagged=1, attachments=1),
        fields(9, "Re: Lunch", "Ann Example <ann@example.com>", minutes=60, read=1),
        fields(8, "Plans", "carol@example.org", minutes=120, read=0),
    ]
    mail = ScriptMail(runner)
    base = {"scope": scope(Work={"INBOX"})}

    def rows(**kw):
        return [s.row for s in mail.search(Query(**base, **kw))]

    assert rows(text="INVOICE") == [10]
    assert rows(text="ann@") == [9]
    assert rows(text="baker") == [10]
    assert rows(subject="lunch") == [9]
    assert rows(sender="carol") == [8]
    assert rows(unread=True) == [10, 8]
    assert rows(unread=False) == [9]
    assert rows(flagged=True) == [10]
    assert rows(has_attachments=True) == [10]
    assert rows(has_attachments=False) == [9, 8]
    assert rows(since=datetime.fromtimestamp(EPOCH - 90 * 60, tz=UTC)) == [10, 9]
    assert rows(before=datetime.fromtimestamp(EPOCH - 90 * 60, tz=UTC)) == [8]
    assert rows(conversation=conversation_for("lunch")) == [9]
    assert rows(drafts=True) == []
    assert rows(drafts=False) == [10, 9, 8]
    assert mail.count(Query(**base, unread=True)) == 2


def test_body_is_not_searched(runner):
    mail = ScriptMail(runner)
    assert mail.search(Query(scope=scope(Work={"INBOX"}), text="Body")) == []


def test_recipient_and_unknown_filters_fail_closed(runner):
    mail = ScriptMail(runner)
    assert mail.search(Query(scope=scope(Work={"INBOX"}), recipient="me@example.com")) == []
    assert mail.search(Query(scope=scope(Work={"INBOX"}), extra={"label": "x"})) == []
    assert mail.count(Query(scope=scope(Work={"INBOX"}), recipient="me@example.com")) == 0
    assert runner.pages() == []


def test_drafts_search_reads_only_the_drafts_mailbox(runner):
    runner.boxes[("Work", "Drafts")] = [fields(50, "Draft one")]
    runner.boxes[("Gmail", "[Gmail]/Drafts")] = [fields(60, "Gmail draft")]
    mail = ScriptMail(runner)
    found = mail.search(Query(scope=scope(Work={"INBOX", "Drafts"}, Gmail={"INBOX"}), drafts=True))
    assert [(s.row, s.is_draft, s.mailboxes) for s in found] == [(50, True, ("Drafts",))]
    assert {c[1:3] for c in runner.pages()} == {("Work", "Drafts")}


def test_gmail_drafts_mailbox_is_recognised(runner):
    runner.boxes[("Gmail", "[Gmail]/Drafts")] = [fields(60, "Gmail draft")]
    mail = ScriptMail(runner)
    found = mail.search(Query(scope=scope(Gmail={"[Gmail]/Drafts"}), drafts=True))
    assert [s.row for s in found] == [60] and found[0].is_draft
    assert mail.search(Query(scope=scope(Gmail={"[Gmail]/Drafts"}), mailbox=("Gmail", "[Gmail]/Drafts"),
                             drafts=False)) == []


def test_summary_fields_are_tidied(runner):
    runner.boxes[("Work", "INBOX")] = [fields(3, "  Hi​  there ", "  Ann Example  <ann@example.com>")]
    s = ScriptMail(runner).search(Query(scope=scope(Work={"INBOX"})))[0]
    assert (s.subject, s.sender_name, s.sender_address) == ("Hi there", "Ann Example", "ann@example.com")
    assert s.mailboxes == ("INBOX",) and s.account == "Work" and s.row == 3
    assert s.date_received == datetime.fromtimestamp(EPOCH, tz=UTC)


def test_summary_answers_only_from_the_cache(runner):
    mail = ScriptMail(runner)
    assert mail.summary(1000) is None
    assert runner.calls == []
    mail.search(Query(scope=scope(Work={"INBOX"}), limit=2))
    assert mail.summary(500) is None  # a row of the mailbox that no listing returned
    assert not any(c[0] == "one.js" for c in runner.calls)
    s = mail.summary(1000)
    assert s is not None and s.row == 1000
    assert runner.calls[-1] == ("one.js", "Work", "INBOX", "1000")


def test_summary_refreshes_state_and_drops_on_failure(runner):
    mail = ScriptMail(runner)
    mail.search(Query(scope=scope(Work={"INBOX"}), limit=1))
    runner.one[("Work", "INBOX", 1000)] = fields(1000, "Msg 0", read=0, flagged=1)
    s = mail.summary(1000)
    assert (s.read, s.flagged) == (False, True)
    runner.fail_one = True
    assert mail.summary(1000) is None
    runner.fail_one = False
    assert mail.summary(1000) is None  # dropped from the cache


def test_gmail_messages_are_addressed_through_all_mail(runner):
    runner.boxes[("Gmail", "INBOX")] = [fields(70, "Gm")]
    runner.one[("Gmail", "[Gmail]/All Mail", 70)] = fields(70, "Gm", read=0)
    mail = ScriptMail(runner)
    assert {a.name: a.kind for a in mail.accounts()} == {"Work": "imap", "Gmail": "gmail"}
    s = mail.search(Query(scope=scope(Gmail={"INBOX"})))[0]
    assert s.mailboxes == ("INBOX",)
    assert mail.script_mailbox(70) == "[Gmail]/All Mail"
    assert mail.summary(70).read is False
    assert runner.calls[-1] == ("one.js", "Gmail", "[Gmail]/All Mail", "70")
    mail.mark("Gmail", 70, True, None)
    assert runner.calls[-1] == ("mark.js", "Gmail", "[Gmail]/All Mail", "70", "1", "")
    mail.message(70, 100)
    assert runner.calls[-1] == ("message.js", "Gmail", "[Gmail]/All Mail", "70")
    mail.trash("Gmail", 70)
    assert runner.calls[-1] == ("trash.js", "Gmail", "[Gmail]/All Mail", "70")


def test_other_accounts_are_addressed_through_the_listed_mailbox(runner):
    mail = ScriptMail(runner)
    mail.search(Query(scope=scope(Work={"INBOX"}), limit=1))
    assert mail.script_mailbox(1000) == "INBOX"
    mail.mark("Work", 1000, None, True)
    assert runner.calls[-1] == ("mark.js", "Work", "INBOX", "1000", "", "1")
    mail.move("Work", 1000, mail.script_mailbox(1000), "HR")
    assert runner.calls[-1] == ("move.js", "Work", "INBOX", "1000", "HR")


def test_unknown_row_is_refused(runner):
    mail = ScriptMail(runner)
    for call in (lambda: mail.message(5, 10), lambda: mail.script_mailbox(5), lambda: mail.mark("Work", 5, True, None),
                 lambda: mail.trash("Work", 5), lambda: mail.attachment_bytes(5, "a.txt")):
        with pytest.raises(MailError, match="search again"):
            call()
    assert runner.calls == []


def test_message_text_is_tidied_and_capped(runner):
    mail = ScriptMail(runner)
    mail.search(Query(scope=scope(Work={"INBOX"}), limit=1))
    msg = mail.message(1000, 100)
    assert msg.text == "Body\n\ntext" and msg.to == ("me@example.com",) and msg.summary.row == 1000
    assert mail.message(1000, 4).text.startswith("Body")


def test_gid_is_stable_for_the_same_message_id():
    assert gid_for("<a@example.com>", "Work", 1) == gid_for("a@example.com", "Gmail", 2)
    assert gid_for("<a@example.com>", "Work", 1) != gid_for("<b@example.com>", "Work", 1)
    assert 0 < gid_for("<a@example.com>", "Work", 1) < 2**63
    assert gid_for("", "Work", 1) != gid_for("", "Work", 2)


def test_gid_in_summaries(runner):
    runner.boxes[("Work", "INBOX")] = [fields(2, rfc="<same@example.com>"), fields(1, rfc="<same@example.com>")]
    a, b = ScriptMail(runner).search(Query(scope=scope(Work={"INBOX"})))
    assert a.gid == b.gid == gid_for("<same@example.com>", "Work", 0)


def test_conversation_normalisation():
    assert normalise_subject("  RE: Re:  Fwd:  Inoltro: I: R: Fw: Hello   World ") == "hello world"
    assert normalise_subject("Reply plan") == "reply plan"
    assert conversation_for("Re: Plans") == conversation_for("FW: plans") == conversation_for("plans")
    assert conversation_for("Plans") != conversation_for("Plans B")


def test_thread_lookup_scans_the_mailbox_the_message_was_listed_from(runner):
    runner.boxes[("Work", "HR")] = [fields(30, "Re: Review"), fields(29, "Review"), fields(28, "Other")]
    mail = ScriptMail(runner)
    first = mail.search(Query(scope=scope(Work={"INBOX", "HR"}), mailbox=("Work", "HR"), limit=1))[0]
    runner.calls.clear()
    thread = mail.search(Query(scope=scope(Work={"INBOX", "HR"}), conversation=first.conversation,
                               oldest_first=True))
    assert [s.row for s in thread] == [29, 30]
    assert {c[1:3] for c in runner.pages()} == {("Work", "HR")}


def test_mailboxes_report_unread_and_all_mail(runner):
    mail = ScriptMail(runner)
    boxes = {m.path: m for m in mail.mailboxes("Gmail")}
    assert "[Gmail]/All Mail" not in boxes and not boxes["INBOX"].all_mail
    assert boxes["INBOX"].unread == 2 and boxes["INBOX"].total == 0
    assert mail.mailboxes("Unknown") == []


def test_localised_all_mail_and_inbox_names(runner):
    runner.trees["Gmail"] = ["INBOX", "[Gmail]/Tutti i messaggi", "[Gmail]/Bozze"]
    runner.trees["Work"] = ["Posta in arrivo", "Bozze"]
    mail = ScriptMail(runner)
    assert "[Gmail]/Tutti i messaggi" not in [m.path for m in mail.mailboxes("Gmail")]
    assert mail._all_mail_path("Gmail") == "[Gmail]/Tutti i messaggi"
    runner.boxes[("Work", "Posta in arrivo")] = [fields(4)]
    assert [s.row for s in mail.search(Query(scope=scope(Work={"Posta in arrivo"})))] == [4]


def test_duplicate_account_names_are_skipped(runner):
    runner.accounts.append({"name": "Work", "id": "aaaa-3", "type": "imap", "addresses": []})
    assert [a.name for a in ScriptMail(runner).accounts()] == ["Gmail"]


def test_write_methods_use_the_same_scripts(runner):
    mail = ScriptMail(runner)
    assert mail.create_mailbox("Work", "New") is True
    assert runner.calls[-1] == ("create_mailbox.applescript", "Work", "New")
    mail.save_draft("Work", "me@example.com", "S", "B", ["a@example.com", "b@example.com"], [], [])
    assert runner.calls[-1] == ("draft.applescript", "me@example.com", "S", "B", "a@example.com\nb@example.com", "", "")
    mail.send_message("Work", "me@example.com", "S", "B", ["a@example.com"], [], [])
    assert runner.calls[-1][0] == "send.applescript"
    assert mail.rows_for_gid(1, "Work") == []


def test_newest_row_is_the_largest_listed_row(runner):
    mail = ScriptMail(runner)
    assert mail.newest_row() == 0
    mail.search(Query(scope=scope(Work={"INBOX"}), limit=3, oldest_first=False))
    assert mail.newest_row() == 1000


def test_page_answer_that_breaks_the_bounds_is_refused(runner):
    runner.boxes[("Work", "INBOX")] = [fields(i) for i in range(60)]
    mail = ScriptMail(lambda name, *a, **k: [[1, 2]] if name == "page.applescript" else runner(name, *a, **k))
    with pytest.raises(MailError):
        mail.search(Query(scope=scope(Work={"INBOX"})))


# selection ---------------------------------------------------------------------------------------------------
def test_default_backend_forced_scripts(monkeypatch):
    monkeypatch.setenv("MAILGATE_READ_PATH", "scripts")
    monkeypatch.setattr(applemail, "AppleMail", lambda: pytest.fail("the index must not be opened"))
    assert isinstance(default_backend(), ScriptMail)


def test_default_backend_prefers_the_index(monkeypatch):
    monkeypatch.delenv("MAILGATE_READ_PATH", raising=False)
    sentinel = object()
    monkeypatch.setattr(applemail, "AppleMail", lambda: sentinel)
    assert default_backend() is sentinel


def test_default_backend_falls_back_when_index_unavailable(monkeypatch):
    monkeypatch.delenv("MAILGATE_READ_PATH", raising=False)

    def refuse():
        raise IndexUnavailable("no Full Disk Access")

    monkeypatch.setattr(applemail, "AppleMail", refuse)
    backend = default_backend()
    assert isinstance(backend, ScriptMail) and backend.read_path == "scripts" and backend.knows_labels is False


def test_module_constants():
    assert scriptmail.ScriptMail.SCAN_LIMIT == 200 and scriptmail.ScriptMail.PAGE_SIZE == 50


def test_gids_fit_in_a_handle():
    from mailgate.gate import parse_handle

    for i in range(2000):
        gid = gid_for(f"<msg-{i}@example.com>", "Work", i)
        assert 0 < gid < 10**15
        assert parse_handle(f"m1-{i + 1}-{gid}") == (i + 1, gid)


def test_newest_row_reads_the_account_drafts(runner):
    # A draft this process never listed still counts, so a new draft with the same subject is told apart from it.
    runner.boxes[("Work", "Drafts")] = [fields(4321, "Old draft")]
    mail = ScriptMail(runner)
    assert mail.newest_row("Work") == 4321
    assert runner.pages("Work", "Drafts")


def test_open_compose_runs_the_compose_script(runner):
    mail = ScriptMail(runner)
    mail.open_compose("Work", "me@example.com", "Hi", "Body", ["ann@example.com"], [], [])
    assert runner.calls[-1][0] == "open_compose.applescript"
    with pytest.raises(MailError, match="did not open"):
        ScriptMail(lambda *a, **k: {}).open_compose("Work", "me@example.com", "Hi", "Body", ["ann@example.com"], [], [])


def test_a_moved_message_is_found_again_by_its_message_id(runner):
    # IMAP gives the moved copy a new id; it is found in the target mailbox through the RFC Message-ID.
    runner.boxes[("Work", "HR")] = []
    mail = ScriptMail(runner)
    old = mail.search(Query(scope=scope(Work={"INBOX", "HR"}), mailbox=("Work", "INBOX"), limit=1))[0]
    mail.move("Work", old.row, "INBOX", "HR")
    runner.boxes[("Work", "HR")] = [fields(5000, old.subject, rfc=f"<{old.row}@example.com>")]
    assert 5000 in mail.rows_for_gid(old.gid, "Work")
    assert mail.summary(5000).mailboxes == ("HR",)


def test_rows_for_gid_scans_nothing_before_a_move(runner):
    mail = ScriptMail(runner)
    assert mail.rows_for_gid(12345, "Work") == []
    assert not runner.pages()


def test_message_carries_bcc_and_attachment_names(runner):
    # A send refuses a draft with attachments and keeps Bcc only if the read path reports them.
    runner.bcc, runner.attachments = ["hidden@example.com"], ["report.pdf"]
    mail = ScriptMail(runner)
    row = mail.search(Query(scope=scope(Work={"INBOX"}), limit=1))[0].row
    msg = mail.message(row, 1000)
    assert msg.bcc == ("hidden@example.com",) and [a.name for a in msg.attachments] == ["report.pdf"]


def test_message_with_an_incomplete_answer_raises(runner):
    mail = ScriptMail(runner)
    row = mail.search(Query(scope=scope(Work={"INBOX"}), limit=1))[0].row
    mail._run = lambda name, *a, **k: {"content": "x", "to": [], "cc": []} if name == "message.js" else runner(name, *a)
    with pytest.raises(MailError, match="lacks bcc, attachments"):
        mail.message(row, 1000)


def test_gmail_all_mail_is_not_offered(runner):
    runner.boxes[("Gmail", "[Gmail]/All Mail")] = [fields(70, "Trashed a moment ago")]
    mail = ScriptMail(runner)
    assert "[Gmail]/All Mail" not in [mb.path for mb in mail.mailboxes("Gmail")]


def test_mark_in_a_new_process_uses_the_journaled_mailbox(runner):
    # mailgate undo runs in a new process with nothing listed; the journal names where the message was.
    mail = ScriptMail(runner)
    with pytest.raises(MailError, match="search again"):
        mail.mark("Work", 77, True, None)
    mail.mark("Work", 77, True, None, mailbox="HR")
    assert runner.calls[-1] == ("mark.js", "Work", "HR", "77", "1", "")
    mail.mark("Gmail", 78, None, False, mailbox="INBOX")
    assert runner.calls[-1] == ("mark.js", "Gmail", "[Gmail]/All Mail", "78", "", "0")
