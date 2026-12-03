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


@pytest.fixture(scope="module")
def ctx():
    account = os.environ.get("MAILGATE_TEST_ACCOUNT", "").strip()
    if not account:
        pytest.skip("set MAILGATE_TEST_ACCOUNT")
    os.environ["MAILGATE_ONLY_WRITE_ACCOUNT"] = account
    caps = ["read", "draft", "send", "trash"]
    backend = default_backend()  # the scripting path with MAILGATE_READ_PATH=scripts
    policy = parse_policy({
        "version": 1,
        "accounts": {account: {"uuid": {a.name: a.uuid for a in backend.accounts()}[account], "max": caps}},
        "default_profile": "live",
        "profiles": {"live": {"accounts": {account: {"capabilities": caps}}, "send": {"mode": "confirm"}}},
    })
    gate = Gate(policy, backend)
    state = {}
    yield gate, Actions(gate), account, state
    os.environ.pop("MAILGATE_ONLY_WRITE_ACCOUNT", None)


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
