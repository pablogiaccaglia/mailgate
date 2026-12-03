"""Read checks against the real Apple Mail on this Mac (opt-in: ``uv run pytest -m live``).

Set ``MAILGATE_LIVE_ACCOUNTS`` to two account names, comma-separated. The policy exposes the inbox of the first
and every mailbox of the second; every other account must stay invisible through every call. The tests print
counts and timings only, never subjects or addresses.
"""

import os
import time

import pytest

from mailgate.applemail import AppleMail
from mailgate.gate import Gate, Refused, make_handle
from mailgate.policy import parse_policy
from mailgate.scriptmail import default_backend

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def setup():
    names = [n.strip() for n in os.environ.get("MAILGATE_LIVE_ACCOUNTS", "").split(",") if n.strip()]
    if len(names) != 2:
        pytest.skip("set MAILGATE_LIVE_ACCOUNTS to two Mail account names")
    first, second = names
    backend = default_backend()  # the scripting path with MAILGATE_READ_PATH=scripts
    ids = {a.name: a.uuid for a in backend.accounts()}
    policy = parse_policy({
        "version": 1,
        "accounts": {first: {"uuid": ids[first], "max": ["read"]}, second: {"uuid": ids[second], "max": ["read"]}},
        "default_profile": "live",
        "profiles": {"live": {"accounts": {
            first: {"capabilities": ["read"], "mailboxes": {"mode": "only", "names": ["INBOX"]}},
            second: {"capabilities": ["read"]},
        }}},
    })
    return Gate(policy, backend), backend, first, second


def timed(label, fn):
    start = time.monotonic()
    out = fn()
    print(f"{label}: {time.monotonic() - start:.3f} s")
    return out


def test_only_the_two_accounts_are_visible(setup):
    gate, backend, first, second = setup
    assert sorted(a.name for a in gate.accounts()) == sorted([first, second])
    assert len(backend.accounts()) > 2, "the check needs at least one other account in Mail"


def test_first_account_shows_only_its_inbox(setup):
    gate, _, first, _ = setup
    assert [mb.path.upper() for mb, _ in gate.mailboxes(first)] == ["INBOX"]


def test_search_without_account_stays_in_scope(setup):
    gate, _, first, second = setup
    found = timed("search, no account, 50 newest", lambda: gate.search(page_size=50))
    assert found
    for v in found:
        assert v.summary.account in (first, second)
        if v.summary.account == first:
            assert [m.upper() for m in v.summary.mailboxes] == ["INBOX"]


def test_text_search_stays_in_scope(setup):
    gate, _, first, second = setup
    found = timed("text search 'the', 100", lambda: gate.search(text="the", page_size=100))
    assert all(v.summary.account in (first, second) for v in found)


def test_messages_of_other_accounts_are_refused(setup):
    gate, backend, first, second = setup
    others = [a.name for a in backend.accounts() if a.name not in (first, second)]
    query_scope = {name: frozenset(mb.path for mb in backend.mailboxes(name)) for name in others}
    from mailgate.backend import Query

    hidden = backend.search(Query(scope=query_scope, limit=20))
    assert hidden, "no message found in the other accounts to try"
    for s in hidden:
        with pytest.raises(Refused):
            gate.resolve(make_handle(s))


def test_reading_a_message(setup):
    gate, _, first, _ = setup
    newest = gate.search(account=first, page_size=1)[0]
    seen, msg = timed("read newest message of first account", lambda: gate.message(newest.handle, 2000))
    assert seen.summary.row == newest.summary.row
    assert isinstance(msg.text, str)
    print(f"body chars: {len(msg.text)}, to: {len(msg.to)}, attachments: {len(msg.attachments)}")


def test_thread(setup):
    gate, _, _, second = setup
    newest = gate.search(account=second, page_size=1)[0]
    thread = timed("thread of newest message of second account", lambda: gate.thread(newest.handle))
    assert any(v.summary.row == newest.summary.row for v in thread)


def test_index_names_match_the_names_scripts_use(setup):
    # The policy and the settings page take mailbox names from mailboxes.js, while reads go through Mail's index. A
    # mailbox whose index name is missing from the script's list could never be made visible (Gmail's "[Gmail]/..."
    # mailboxes were listed by their short names once).
    from mailgate.scripts import run_script

    backend = AppleMail()
    for account in [n.strip() for n in os.environ["MAILGATE_LIVE_ACCOUNTS"].split(",")]:
        listed = set(run_script("mailboxes.js", account))
        from_index = {mb.path for mb in backend.mailboxes(account)}
        assert from_index <= listed, sorted(from_index - listed)
        assert len(listed) == len(run_script("mailboxes.js", account))  # no path listed twice


def test_setup_default_hides_junk_and_trash(setup):
    # Setup hides junk, spam and trash with an "all except" rule built from the script's names; the rule must hide
    # those mailboxes as the index knows them (Gmail's "[Gmail]/Spam" once stayed visible).
    from mailgate.actions import is_junk_or_trash
    from mailgate.scripts import run_script

    backend = AppleMail()
    ids = {a.name: a.uuid for a in backend.accounts()}
    for account in [n.strip() for n in os.environ["MAILGATE_LIVE_ACCOUNTS"].split(",")]:
        hidden = [p for p in run_script("mailboxes.js", account) if is_junk_or_trash(p)]
        assert hidden, f"no junk or trash mailbox found in {account}"
        policy = parse_policy({
            "version": 1, "accounts": {account: {"uuid": ids[account], "max": ["read"]}}, "default_profile": "p",
            "profiles": {"p": {"accounts": {account: {
                "capabilities": ["read"], "mailboxes": {"mode": "all_except", "names": hidden}}}}},
        })
        visible = [mb.path for mb, _ in Gate(policy, backend).mailboxes(account)]
        assert not [p for p in visible if is_junk_or_trash(p)], visible
