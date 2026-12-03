"""Sending and Trash against the real Apple Mail, with a person clicking the dialogs (opt-in:
``uv run pytest -m live_send -s``).

Order of dialogs: Cancel on the first send, Send on the second, Move to Trash on the third. Everything happens on the
account named by ``MAILGATE_TEST_ACCOUNT``; the only email sent goes from that account to its own address.
"""

import os
import time

import pytest

from mailgate.actions import Actions
from mailgate.gate import Gate, Refused
from mailgate.policy import parse_policy
from mailgate.scriptmail import default_backend

pytestmark = pytest.mark.live_send

# One run sends two emails, opens one window and declines two dialogs; a session runs it on both test accounts and
# both read paths, so the hourly cap is raised and the pause after three declines is off (both have unit tests).
LIMITS = {"sends_per_hour": 30}


@pytest.fixture(scope="module")
def ctx():
    account = os.environ.get("MAILGATE_TEST_ACCOUNT", "").strip()
    if not account:
        pytest.skip("set MAILGATE_TEST_ACCOUNT")
    os.environ["MAILGATE_ONLY_WRITE_ACCOUNT"] = account
    allowed, Actions.DECLINES_ALLOWED = Actions.DECLINES_ALLOWED, 1000
    caps = ["read", "draft", "send", "trash"]
    backend = default_backend()  # the scripting path with MAILGATE_READ_PATH=scripts
    policy = parse_policy({
        "version": 1,
        "accounts": {account: {"uuid": {a.name: a.uuid for a in backend.accounts()}[account], "max": caps}},
        "default_profile": "live",
        "profiles": {"live": {"accounts": {account: {"capabilities": caps}}, "send": {"mode": "confirm"}}},
        "limits": LIMITS,
    })
    gate = Gate(policy, backend)
    state = {"backend": backend, "uuid": {a.name: a.uuid for a in backend.accounts()}[account], "caps": caps}
    yield gate, Actions(gate), account, state
    os.environ.pop("MAILGATE_ONLY_WRITE_ACCOUNT", None)
    Actions.DECLINES_ALLOWED = allowed


def test_1_cancel_means_nothing_is_sent(ctx):
    gate, actions, account, state = ctx
    subject = f"mailgate-test live send (cancel) {time.strftime('%H%M%S')}"
    draft = actions.draft(account, [account], subject, "This one must NOT be sent: the person clicks Cancel.")
    assert draft["handle"]
    state["cancelled_draft"] = draft["handle"]
    print("\n>>> dialog 1: click Cancel")
    with pytest.raises(Refused, match="did not confirm") as refused:
        actions.send(draft["handle"])
    print("answer:", refused.value)
    gate.forget()
    still = gate.resolve(draft["handle"])
    assert still.summary.is_draft


def test_2_send_after_confirmation(ctx):
    gate, actions, account, state = ctx
    subject = f"mailgate-test live send {time.strftime('%H%M%S')}"
    draft = actions.draft(account, [account], subject, "Sent by the mailgate live send check after a click on Send.")
    assert draft["handle"]
    print("\n>>> dialog 2: click Send")
    start = time.monotonic()
    out = actions.send(draft["handle"])
    print(f"answer after {time.monotonic() - start:.1f} s:", out)
    assert out["outcome"] == "sent"
    assert out["from"].lower() == account.lower(), out["warning"]


def test_3_trash_after_confirmation(ctx):
    gate, actions, account, state = ctx
    print("\n>>> dialog 3: click Move to Trash")
    out = actions.trash([state["cancelled_draft"]])
    print("answer:", out)
    assert out[0]["outcome"] == "moved to Trash"


def with_send(account, state, send):
    """Actions under the same account and backend with other send rules."""
    policy = parse_policy({
        "version": 1,
        "accounts": {account: {"uuid": state["uuid"], "max": state["caps"]}},
        "default_profile": "live",
        "profiles": {"live": {"accounts": {account: {"capabilities": state["caps"]}}, "send": send}},
        "limits": LIMITS,
    })
    return Actions(Gate(policy, state["backend"]))


def test_4_off_refuses_without_asking(ctx):
    _, _, account, state = ctx
    acts = with_send(account, state, {"mode": "off"})
    draft = acts.draft(account, [account], f"mailgate-test live send (off) {time.strftime('%H%M%S')}",
                       "Never sent: sending is off.")
    assert draft["handle"]
    with pytest.raises(Refused, match="off"):
        acts.send(draft["handle"])
    state["off_draft"] = draft["handle"]


def test_5_open_in_mail(ctx):
    _, _, account, state = ctx
    acts = with_send(account, state, {"mode": "open_in_mail"})
    draft = acts.draft(account, [account], f"mailgate-test live send (open in Mail) {time.strftime('%H%M%S')}",
                       "Opened in Mail by the live send check; the person presses Send in Mail.")
    assert draft["handle"]
    print("\n>>> a Mail window opens: press Send in it")
    out = acts.send(draft["handle"])
    print("answer:", out)
    assert out["outcome"] == "opened in Mail"


def test_6_auto_sends_without_asking(ctx):
    _, _, account, state = ctx
    acts = with_send(account, state, {"mode": "auto"})
    draft = acts.draft(account, [account], f"mailgate-test live send (auto) {time.strftime('%H%M%S')}",
                       "Sent without a dialog by the live send check, to the account's own address.")
    assert draft["handle"]
    print("\n>>> no dialog expected")
    out = acts.send(draft["handle"])
    print("answer:", out)
    assert out["outcome"] == "sent"


def test_7_stricter_trusted_option_asks(ctx):
    _, _, account, state = ctx
    acts = with_send(account, state, {"mode": "auto", "trusted": {"recipients": [account], "mode": "confirm"}})
    draft = acts.draft(account, [account], f"mailgate-test live send (trusted asks) {time.strftime('%H%M%S')}",
                       "Must NOT be sent: the person clicks Cancel.")
    assert draft["handle"]
    print("\n>>> dialog: click Cancel")
    with pytest.raises(Refused, match="did not confirm"):
        acts.send(draft["handle"])
    print("\n>>> dialog: click Move to Trash (two drafts)")
    out = acts.trash([draft["handle"], state["off_draft"]])
    assert all(o["outcome"] == "moved to Trash" for o in out)
