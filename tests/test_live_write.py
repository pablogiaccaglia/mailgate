"""Change checks against the real Apple Mail (opt-in: ``uv run pytest -m live_write``).

They act only on the account named by ``MAILGATE_TEST_ACCOUNT``, only on messages in its mailbox ``mailgate-test``
(and the ``mailgate-test/sub`` and ``mailgate-test/moved`` mailboxes they create), and they set
``MAILGATE_ONLY_WRITE_ACCOUNT`` so the script runner refuses any change to another account, whatever the policy
says. Drafts are addressed to the test account's own address and never sent. Every mark and move is put back.
Output is outcomes and timings only.
"""

import os
import time

import pytest

from mailgate.actions import Actions
from mailgate.gate import Gate
from mailgate.policy import parse_policy
from mailgate.scriptmail import default_backend

pytestmark = pytest.mark.live_write

TEST_BOX = "mailgate-test"
SUB_BOX = "mailgate-test/sub"


@pytest.fixture(scope="module")
def ctx():
    account = os.environ.get("MAILGATE_TEST_ACCOUNT", "").strip()
    if not account:
        pytest.skip("set MAILGATE_TEST_ACCOUNT to the Mail account the write checks may change")
    os.environ["MAILGATE_ONLY_WRITE_ACCOUNT"] = account
    caps = ["read", "flag", "organize", "draft"]
    grant: dict = {"capabilities": caps}
    drafts = os.environ.get("MAILGATE_TEST_DRAFTS", "").strip()
    if drafts:
        # For an account with real mail (the IMAP checks): only the test mailbox and Drafts are visible.
        grant["mailboxes"] = {"mode": "only", "names": [TEST_BOX, drafts]}
    backend = default_backend()  # the scripting path with MAILGATE_READ_PATH=scripts
    policy = parse_policy({
        "version": 1,
        "accounts": {account: {"uuid": {a.name: a.uuid for a in backend.accounts()}[account], "max": caps}},
        "default_profile": "live",
        "profiles": {"live": {"accounts": {account: grant}}},
    })
    gate = Gate(policy, backend)
    actions = Actions(gate)
    if drafts and not gate.search(account=account, mailbox=TEST_BOX, page_size=1):
        # Seed the test mailbox with a message of our own: a draft to the account itself, moved out of Drafts.
        seed = actions.draft(account, [account], f"mailgate-test seed {time.strftime('%H%M%S')}",
                             "Seed message for the mailgate live write checks.")
        if not seed["handle"]:
            pytest.exit("the seed draft did not appear; stopping instead of retrying for every test")
        moved = actions.move([seed["handle"]], TEST_BOX)
        print("seeded:", moved[0]["outcome"])
    yield gate, actions, account
    os.environ.pop("MAILGATE_ONLY_WRITE_ACCOUNT", None)


def timed(label, fn):
    start = time.monotonic()
    out = fn()
    print(f"{label}: {time.monotonic() - start:.2f} s")
    return out


def own_message(ctx):
    gate, _, account = ctx
    found = gate.search(account=account, mailbox=TEST_BOX, page_size=5)
    assert found, f"put one message of your own into {TEST_BOX} first"
    return found[0]


def test_an_own_message_is_in_the_test_mailbox(ctx):
    assert own_message(ctx).summary.account == ctx[2]


def test_create_sub_mailbox(ctx):
    _, actions, account = ctx
    out = timed("create mailbox", lambda: actions.create_mailbox(account, "sub", parent=TEST_BOX))
    print(out["outcome"])
    assert out["mailbox"] == SUB_BOX


def test_mark_and_put_back(ctx):
    gate, actions, account = ctx
    seen = own_message(ctx)
    before = seen.summary.flagged
    out = timed("flag", lambda: actions.mark([seen.handle], flagged=not before))
    print(out[0]["outcome"])
    assert out[0]["flagged"] is (not before)
    back = timed("unflag", lambda: actions.mark([seen.handle], flagged=before))
    assert back[0]["flagged"] is before


def test_move_reports_what_the_index_shows(ctx):
    gate, actions, account = ctx
    seen = own_message(ctx)
    # One target for every run, so IMAP runs leave no new mailbox behind. A Gmail message keeps every label it was
    # given and scripts cannot remove one, so when the message already carries the target the check would prove
    # nothing: it then uses a new target, and that label stays until the person removes it in Mail.
    target = f"{TEST_BOX}/moved"
    if target in seen.summary.mailboxes:
        target = f"{TEST_BOX}/moved-{time.strftime('%H%M%S')}"
    actions.create_mailbox(account, target.split("/", 1)[1], parent=TEST_BOX)
    assert target not in seen.summary.mailboxes
    out = timed("move", lambda: actions.move([seen.handle], target, from_mailbox=TEST_BOX))
    print(out[0]["outcome"], out[0]["mailboxes"])
    if "cannot see labels" in out[0]["outcome"]:
        # Gmail on the scripting path: the label cannot be confirmed, and the handle stays the same.
        assert out[0]["new_handle"] == seen.handle
        return
    if target not in (out[0]["mailboxes"] or []):
        # Gmail can take longer than the tool's 30 s wait to show a new label; the answer must then say so.
        assert "has not shown" in out[0]["outcome"]
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            gate.forget()
            now = gate.backend.summary(seen.summary.row)
            if now is not None and target in now.mailboxes:
                break
            time.sleep(5)
        print(f"label shown after the wait: {now is not None and target in now.mailboxes}")
        assert now is not None and target in now.mailboxes
    elif TEST_BOX in out[0]["mailboxes"]:
        assert "still in" in out[0]["outcome"]
    else:
        assert out[0]["outcome"] == "moved"
        back = timed("move back", lambda: actions.move([out[0]["new_handle"]], TEST_BOX))
        print(back[0]["outcome"], back[0]["mailboxes"])
        assert back[0]["outcome"] == "moved" and back[0]["mailboxes"] == [TEST_BOX]


def test_draft_and_reply_draft(ctx):
    gate, actions, account = ctx
    stamp = time.strftime("%H%M%S")
    out = timed("draft", lambda: actions.draft(account, [account], f"mailgate-test live draft {stamp}",
                                               "Draft written by the mailgate live write check. Not sent."))
    print(out["outcome"], "handle" if out["handle"] else out["note"])
    assert out["handle"]
    seen = own_message(ctx)
    reply = timed("reply draft", lambda: actions.reply(seen.handle, "Reply draft from the live write check."))
    assert reply["handle"]
    _, msg = gate.message(reply["handle"], 2000)
    assert "Reply draft from the live write check." in msg.text


def test_other_accounts_cannot_be_changed(ctx):
    _, _, account = ctx
    from mailgate.backend import MailError
    from mailgate.scripts import run_script

    with pytest.raises(MailError, match="limited to the account"):
        run_script("mark.js", "someone-else@example.com", "INBOX", "1", "1", "", writes_account="someone-else")
