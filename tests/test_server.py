import asyncio
import copy
import json

import pytest
from fake_mail import sample_mail
from mcp.server.mcpserver.exceptions import ToolError
from test_gate import POLICY

import mailgate.server as server
from mailgate.gate import make_handle


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "STATE_DIR", tmp_path / "state")
    return tmp_path / "state"


@pytest.fixture
def mail():
    m = sample_mail()
    m.rows = {
        "inbox": m.add_message("Work", ("INBOX",), subject="Invoice 12", text="Pay the invoice", days=1),
        "hr": m.add_message("Work", ("HR",), subject="Salary review", days=2),
    }
    return m


def start(tmp_path, mail, policy=POLICY, profile=None):
    path = tmp_path / "policy.json"
    if policy is not None:
        path.write_text(json.dumps(policy))
    runtime = server.Runtime(path, profile, lambda: mail)
    return server.build_server(runtime), runtime, path


def tool_names(mcp):
    return sorted(t.name for t in asyncio.run(mcp.list_tools()))


def call(mcp, name, args=None):
    """Call a tool and return its decoded answer, whether it came as structured content or as JSON text."""
    result = asyncio.run(mcp.call_tool(name, args or {}))
    if result.structured_content:
        return result.structured_content.get("result", result.structured_content)
    return json.loads(result.content[0].text)


def audit_lines(state):
    path = state / "audit.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


READ_TOOLS = ["mail_accounts", "mail_attachments", "mail_get", "mail_mailboxes", "mail_policy", "mail_search",
              "mail_thread"]


def test_read_profile_registers_only_read_tools(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail, profile="reader")
    assert tool_names(mcp) == READ_TOOLS


def test_annotations_follow_what_a_tool_does(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail)
    for t in asyncio.run(mcp.list_tools()):
        assert t.annotations.read_only_hint is (t.name in READ_TOOLS or t.name == "mail_drafts"), t.name


def test_assistant_profile_registers_change_tools(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail)
    assert tool_names(mcp) == sorted(READ_TOOLS + [
        "mail_create_mailbox", "mail_draft", "mail_draft_forward", "mail_draft_reply", "mail_drafts", "mail_mark",
        "mail_move",
    ])


def test_change_tool_through_the_server(tmp_path, mail, state, monkeypatch):
    import mailgate.scripts as scripts
    monkeypatch.setattr(scripts, "STATE_DIR", state)
    mcp, _, _ = start(tmp_path, mail)
    found = call(mcp, "mail_search", {"account": "Work"})
    out = call(mcp, "mail_mark", {"handles": [found[0]["handle"]], "read": True})
    assert out[0]["outcome"] == "done"
    assert audit_lines(state)[-1]["tool"] == "mail_mark"


@pytest.mark.parametrize(
    "policy",
    [None, {"version": 1}, {**POLICY, "extra": True}],
    ids=["missing file", "incomplete", "unknown key"],
)
def test_unusable_policy_leaves_only_mail_policy(tmp_path, mail, state, policy):
    mcp, _, _ = start(tmp_path, mail, policy=policy)
    assert tool_names(mcp) == ["mail_policy"]
    report = call(mcp, "mail_policy")
    assert report["usable"] is False and report["problem"]


def test_unknown_profile_leaves_only_mail_policy(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail, profile="admin")
    assert tool_names(mcp) == ["mail_policy"]
    report = call(mcp, "mail_policy")
    assert "admin" not in report["problem"] and "mailgate doctor" in report["problem"]


def test_policy_report(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail)
    report = call(mcp, "mail_policy")
    work = next(a for a in report["accounts"] if a["account"] == "Work")
    assert "HR" not in work["visible_mailboxes"]
    assert work["mailboxes_with_fewer_rights"] == {"Clients/ACME": ["read"]}


def test_policy_report_when_mail_is_out_of_reach(tmp_path, state):
    from mailgate.index import IndexUnavailable

    def no_index():
        raise IndexUnavailable("no Mail index found under ~/Library/Mail (is Mail set up, and is Full Disk Access on?)")

    path = tmp_path / "policy.json"
    path.write_text(json.dumps(POLICY))
    mcp = server.build_server(server.Runtime(path, None, no_index))
    report = call(mcp, "mail_policy")
    assert report["usable"] is False
    assert "Full Disk Access" in report["problem"] and "mailgate doctor" in report["problem"]
    assert "read" in report["you_may"]
    with pytest.raises(ToolError, match="Full Disk Access"):
        asyncio.run(mcp.call_tool("mail_accounts", {}))


def test_search_and_get_mark_untrusted_text(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail)
    found = call(mcp, "mail_search", {"account": "Work"})
    assert [m["subject_untrusted"] for m in found] == ["Invoice 12"]
    msg = call(mcp, "mail_get", {"handle": found[0]["handle"]})
    assert msg["body_untrusted"] == "Pay the invoice"


def test_refusal_reaches_the_agent_and_the_audit_log(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail)
    hidden = make_handle(mail.summary(mail.rows["hr"]))
    with pytest.raises(ToolError, match="no visible message"):
        call(mcp, "mail_get", {"handle": hidden})
    last = audit_lines(state)[-1]
    assert last["tool"] == "mail_get" and last["decision"] == "refused" and last["handle"] == hidden


def test_audit_never_holds_message_text(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail)
    found = call(mcp, "mail_search", {"text": "invoice"})
    call(mcp, "mail_get", {"handle": found[0]["handle"]})
    log = (state / "audit.jsonl").read_text()
    assert "Invoice" not in log and "Pay the invoice" not in log and "anna@example.com" not in log
    assert [e["decision"] for e in audit_lines(state)] == ["allowed", "allowed"]


def test_bad_date_is_a_readable_refusal(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail)
    with pytest.raises(ToolError, match="must be a date"):
        call(mcp, "mail_search", {"since": "yesterday"})


def test_narrowing_the_policy_applies_without_restart(tmp_path, mail, state):
    mcp, _, path = start(tmp_path, mail)
    narrowed = copy.deepcopy(POLICY)
    narrowed["profiles"]["assistant"]["accounts"]["Work"]["mailboxes"] = {"mode": "only", "names": ["Junk"]}
    path.write_text(json.dumps(narrowed))
    assert call(mcp, "mail_search", {"account": "Work"}) == []


def test_breaking_the_policy_while_running_refuses_every_tool(tmp_path, mail, state):
    mcp, _, path = start(tmp_path, mail)
    path.write_text("{ broken")
    with pytest.raises(ToolError, match="not usable"):
        call(mcp, "mail_search", {})


def test_send_and_trash_force_a_prompt_in_claude_code(tmp_path, mail, state):
    policy = copy.deepcopy(POLICY)
    policy["accounts"]["Work"]["max"] += ["send", "trash"]
    policy["profiles"]["assistant"]["accounts"]["Work"]["capabilities"] += ["send", "trash"]
    policy["profiles"]["assistant"]["send"] = {"mode": "confirm"}
    mcp, _, _ = start(tmp_path, mail, policy=policy)
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    for name in ("mail_send", "mail_trash"):
        assert tools[name].meta == {"anthropic/requiresUserInteraction": True}
        assert tools[name].annotations.destructive_hint is True
    assert tools["mail_search"].meta is None


@pytest.mark.parametrize(
    ("send", "forced"),
    [
        ({"mode": "confirm"}, True),
        ({"mode": "off", "trusted": {"recipients": ["a@example.com"], "mode": "confirm"}}, True),
        ({"mode": "open_in_mail"}, False),
        ({"mode": "auto"}, False),
        ({"mode": "confirm", "trusted": {"recipients": ["*@example.com"], "mode": "auto"}}, False),
        ({"mode": "allowlist", "recipients": ["*@example.com"]}, False),
    ],
    ids=["confirm", "off with trusted confirm", "open in Mail", "auto", "confirm with trusted auto", "allowlist"],
)
def test_send_forces_a_prompt_only_when_every_option_asks(tmp_path, mail, state, send, forced):
    policy = copy.deepcopy(POLICY)
    policy["accounts"]["Work"]["max"] += ["send", "trash"]
    policy["profiles"]["assistant"]["accounts"]["Work"]["capabilities"] += ["send", "trash"]
    policy["profiles"]["assistant"]["send"] = send
    mcp, _, _ = start(tmp_path, mail, policy=policy)
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert (tools["mail_send"].meta == {"anthropic/requiresUserInteraction": True}) is forced
    assert tools["mail_trash"].meta == {"anthropic/requiresUserInteraction": True}


def test_draft_only_profile_has_no_send_tool(tmp_path, mail, state):
    policy = copy.deepcopy(POLICY)
    policy["accounts"]["Work"]["max"] += ["send"]
    policy["profiles"]["assistant"]["accounts"]["Work"]["capabilities"] += ["send"]
    mcp, _, _ = start(tmp_path, mail, policy=policy)
    assert "mail_send" not in tool_names(mcp)


def test_a_policy_that_turns_unreadable_leaves_nothing_in_force(tmp_path, mail, state):
    mcp, runtime, path = start(tmp_path, mail)
    assert call(mcp, "mail_search", {"account": "Work"})
    path.write_bytes(path.read_bytes().replace(b'"Junk"', b'"Societ\xe0"'))  # Latin-1, not UTF-8
    with pytest.raises(ToolError, match="not usable"):
        call(mcp, "mail_search", {"account": "Work"})
    with pytest.raises(ToolError, match="not usable"):
        call(mcp, "mail_search", {"account": "Work"})
    assert "UTF-8" in runtime.error


def test_policy_report_names_the_read_path_and_records_it(tmp_path, mail, state):
    mcp, _, _ = start(tmp_path, mail)
    report = call(mcp, "mail_policy")
    assert report["read_path"] == "index" and "body text" in report["search_covers"]
    assert json.loads((state / "read_path.json").read_text())["read_path"] == "index"
    mail.read_path = "scripts"
    mcp, _, _ = start(tmp_path, mail)
    assert "newest 200" in call(mcp, "mail_policy")["search_covers"]


def test_plain_problems_tell_label_rules_apart():
    from mailgate.server import _plain_problems

    labels = "account 'X' is left out: its mailbox rule depends on Gmail labels, which mailgate can honour only ..."
    assert _plain_problems([labels], 1) == [
        "an account in the policy is left out because its mailbox rule needs Full Disk Access, which the mailbox"
        " owner can turn on"]
    missing = _plain_problems(["account 'Y' is not in Mail"])
    assert missing == ["an account named in the policy is not available in Mail"]
    assert _plain_problems([]) == []
    assert len(_plain_problems([labels, "account 'Gmail labels' is not in Mail"], 1)) == 2


def test_read_path_note_keeps_one_entry_per_program(tmp_path, monkeypatch):
    import json
    import sys

    from mailgate import server

    monkeypatch.setattr(server, "STATE_DIR", tmp_path)
    monkeypatch.setattr(sys, "executable", "/opt/a/python3.12")
    server._record_read_path("scripts")
    monkeypatch.setattr(sys, "executable", "/opt/b/python3.13")
    server._record_read_path("index")
    note = json.loads((tmp_path / "read_path.json").read_text())
    assert note["read_path"] == "index" and note["executable"].endswith("python3.13")
    assert {k.rsplit("/", 1)[-1]: v["read_path"] for k, v in note["programs"].items()} == {
        "python3.12": "scripts", "python3.13": "index"}
