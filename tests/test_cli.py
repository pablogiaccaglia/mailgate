import json
import stat

import pytest

import mailgate.cli as cli
from mailgate.policy import PolicyError, load_policy

UUID_A = "6F1C2A3B-0000-4000-8000-000000000001"
UUID_B = "6F1C2A3B-0000-4000-8000-000000000002"


def test_build_policy_from_presets():
    data = cli.build_policy({"Work": "assistant", "Home": "read_only", "Old": "none"},
                            {"Work": UUID_A, "Home": UUID_B, "Old": UUID_A}, "confirm", "~/Downloads/mailgate")
    assert set(data["accounts"]) == {"Work", "Home"}
    assert data["accounts"]["Work"]["uuid"] == UUID_A
    assert data["profiles"]["default"]["accounts"]["Home"]["capabilities"] == ["read"]
    assert "send" not in data["profiles"]["default"] and data["save_folder"] == "~/Downloads/mailgate"


def test_full_preset_turns_on_confirmed_sending():
    data = cli.build_policy({"Work": "full"}, {"Work": UUID_A}, "confirm", None)
    assert data["profiles"]["default"]["send"] == {"mode": "confirm"}


def test_build_policy_refuses_an_empty_policy():
    with pytest.raises(PolicyError, match="no account"):
        cli.build_policy({"Work": "none"}, {"Work": UUID_A}, "confirm", None)


def test_write_policy_is_private_and_valid(tmp_path):
    path = tmp_path / "cfg" / "policy.json"
    cli.write_policy(cli.build_policy({"Work": "read_only"}, {"Work": UUID_A}, "confirm", None), path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_policy(path).default_profile == "default"


def test_write_policy_refuses_an_invalid_policy_and_keeps_the_old_file(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text("old")
    with pytest.raises(PolicyError):
        cli.write_policy({"version": 1}, path)
    assert path.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["policy.json"]


def test_policy_show_prints_a_table(tmp_path, capsys):
    path = tmp_path / "policy.json"
    cli.write_policy(cli.build_policy({"Work": "assistant"}, {"Work": UUID_A}, "confirm", "/tmp/x"), path)
    assert cli.main(["--policy", str(path), "policy", "show"]) == 0
    out = capsys.readouterr().out
    assert "Profile default (default): sending is off (drafts only)" in out
    assert "read, save, flag, organize, draft" in out and "all" in out


def test_policy_check_reports_a_broken_file(tmp_path, capsys):
    path = tmp_path / "policy.json"
    path.write_text("{")
    assert cli.main(["--policy", str(path), "policy", "check"]) == 1
    assert "not valid JSON" in capsys.readouterr().out


def test_install_codex_appends_one_block(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/mailgate/bin/mailgate-mcp"])
    config = tmp_path / "config.toml"
    config.write_text('model = "x"\n')
    assert cli.main(["install", "codex", "--config", str(config), "--profile", "reader"]) == 0
    text = config.read_text()
    assert text.startswith('model = "x"\n') and "[mcp_servers.mailgate]" in text
    assert 'args = ["--profile", "reader"]' in text
    cli.main(["install", "codex", "--config", str(config)])
    assert config.read_text().count("[mcp_servers.mailgate]") == 1


def test_install_codex_dry_run_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/mailgate/bin/mailgate-mcp"])
    config = tmp_path / "config.toml"
    cli.main(["install", "codex", "--config", str(config), "--dry-run"])
    assert not config.exists()


def test_install_claude_desktop_keeps_other_servers(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/mailgate/bin/mailgate-mcp"])
    monkeypatch.setattr(cli, "_desktop_extensions", lambda: tmp_path / "no extensions")
    config = tmp_path / "claude_desktop_config.json"
    config.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}))
    assert cli.main(["install", "claude-desktop", "--config", str(config)]) == 0
    data = json.loads(config.read_text())
    assert data["theme"] == "dark" and data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["mailgate"] == {"command": "/opt/mailgate/bin/mailgate-mcp", "args": []}


def test_log_prints_the_audit_lines(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path)
    (tmp_path / "audit.jsonl").write_text(json.dumps(
        {"time_utc": "2026-12-02T18:00:00+01:00", "profile": "p", "tool": "mail_get", "decision": "refused",
         "reason": "no visible message"}) + "\n")
    cli.main(["log"])
    assert "mail_get" in capsys.readouterr().out


def test_policy_pin_fills_missing_identifiers(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_script", lambda name, *a, **k: [{"name": "Work", "id": UUID_A.lower()}])
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"version": 1, "accounts": {"Work": {"max": ["read"]}}, "default_profile": "p",
                                "profiles": {"p": {"accounts": {"Work": {"capabilities": ["read"]}}}}}))
    assert cli.main(["--policy", str(path), "policy", "pin"]) == 0
    assert load_policy(path).accounts["Work"].uuid == UUID_A


def test_build_policy_hides_the_given_mailboxes():
    data = cli.build_policy({"Work": "assistant"}, {"Work": UUID_A}, "confirm", None, {"Work": ["Junk", "Trash"]})
    assert data["profiles"]["default"]["accounts"]["Work"]["mailboxes"] == {"mode": "all_except",
                                                                           "names": ["Junk", "Trash"]}


@pytest.mark.parametrize(("path", "hidden"), [("Junk", True), ("INBOX/Spam", True), ("[Gmail]/Spam", True),
                                              ("Cestino", True), ("Sent", False), ("INBOX", False)])
def test_junk_and_trash_are_recognised(path, hidden):
    from mailgate.actions import is_junk_or_trash
    assert is_junk_or_trash(path) is hidden


def test_doctor_warns_about_policy_mailboxes_mail_does_not_list():
    from mailgate.cli import unknown_mailbox_rows
    from mailgate.policy import parse_policy

    policy = parse_policy({
        "version": 1, "accounts": {"Work": {"uuid": "6F1C2A3B-0000-4000-8000-000000000001", "max": ["read"]}},
        "default_profile": "p",
        "profiles": {"p": {"accounts": {"Work": {"capabilities": ["read"],
                                                 "mailboxes": {"mode": "all_except", "names": ["Spam", "Junk"]}}}}},
    })
    rows = unknown_mailbox_rows(policy, ["Work"], lambda account: ["INBOX", "[Gmail]/Spam"])
    assert [r[2] for r in rows] == ["profile 'p', account 'Work': no mailbox in Mail matches 'Junk'"]


def test_doctor_warns_where_a_profile_sends_without_asking():
    from mailgate.cli import send_rows
    from mailgate.policy import parse_policy

    def policy(send):
        return parse_policy({
            "version": 1,
            "accounts": {"Work": {"uuid": "6F1C2A3B-0000-4000-8000-000000000001", "max": ["read", "send"]}},
            "default_profile": "p", "profiles": {"p": {"accounts": {"Work": {"capabilities": ["read", "send"]}},
                                                       "send": send}},
        })

    assert send_rows(policy({"mode": "confirm"})) == []
    assert "to anyone" in send_rows(policy({"mode": "auto"}))[0][2]
    trusted = send_rows(policy({"mode": "confirm", "trusted": {"recipients": ["*"], "mode": "auto"}}))
    assert "the trusted list is *" in trusted[0][2]


def test_access_names_the_programs_without_opening_settings(monkeypatch, capsys):
    from mailgate import cli

    opened = []
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: opened.append(a))
    monkeypatch.setattr("mailgate.settings.desktop_interpreter", lambda **kw: "/opt/example/bin/python3.12")
    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    assert cli.main(["access", "--no-open"]) == 0
    out = capsys.readouterr().out
    assert "python3.12" in out and "Terminal" in out and not opened
    assert cli.main(["access"]) == 0 and opened


def test_doctor_names_accounts_the_last_scripting_server_left_out(tmp_path):
    from mailgate.cli import last_server_rows

    note = tmp_path / "read_path.json"
    assert last_server_rows(None, note) == []
    note.write_text(json.dumps({"read_path": "index", "executable": "/x/python3.12", "time_utc": "t"}))
    assert last_server_rows(None, note) == []

    class FakeGate:
        def label_rule_accounts(self):
            return ["G"]

    class Pol:
        profiles = {"p": None}

    # a note from before notes were kept per program
    note.write_text(json.dumps({"read_path": "scripts", "executable": "/x/python3.12", "time_utc": "t"}))
    rows = last_server_rows(Pol(), note, gate_for=lambda name: FakeGate())
    assert "python3.12" in rows[0][2] and "mailgate access" in rows[0][2]
    assert rows[1] == ("warn", "agent server", "profile 'p': account 'G' is left out on the scripting path,"
                       " because its mailbox rule depends on Gmail labels")
    # per program: a later server with Full Disk Access does not hide the one without
    note.write_text(json.dumps({"read_path": "index", "executable": "/t/python3.13", "programs": {
        "/x/python3.12": {"read_path": "scripts", "time_utc": "t1"}, "/t/python3.13": {"read_path": "index"}}}))
    rows = last_server_rows(Pol(), note, gate_for=lambda name: FakeGate())
    assert len(rows) == 2 and "python3.12" in rows[0][2] and "python3.13" not in rows[0][2]


def test_undo_reports_a_change_it_cannot_put_back(tmp_path, monkeypatch, capsys):
    import argparse

    from mailgate import cli, journal, scriptmail
    from mailgate.backend import MailError

    class Backend:
        calls = []

        def mark(self, account, row, read, flagged, mailbox=None):
            if row == 1:
                raise MailError("the message is not available; search again")
            self.calls.append(row)

    monkeypatch.setattr(scriptmail, "default_backend", lambda: Backend())
    changes = [{"change": f"c{r}", "action": "mark", "outcome": "done", "account": "A", "row": r, "flagged": True,
                "before": {"flagged": False, "mailboxes": ["INBOX"]}} for r in (1, 2)]
    monkeypatch.setattr(journal, "changes", lambda: changes)
    undone = []
    monkeypatch.setattr(journal, "after", lambda change, *a, **k: undone.append(change))
    code = cli.cmd_undo(argparse.Namespace(last=5, dry_run=False))
    out = capsys.readouterr().out
    assert code == 1 and "not put back" in out and "1 of 2" in out
    assert Backend.calls == [2] and undone == ["c2"]


def _desktop_setup(tmp_path, monkeypatch, extension, registered):
    config = tmp_path / "claude_desktop_config.json"
    if registered is not None:
        config.write_text(json.dumps({"mcpServers": {"mailgate": {"command": "x"}} if registered else {}}))
    base = tmp_path / "Claude Extensions"
    base.mkdir()
    if extension:
        (base / "local.mcpb.someone.mailgate").mkdir()
        (base / "local.mcpb.someone.mailgate/manifest.json").write_text('{"name": "mailgate"}')
    monkeypatch.setattr(cli, "_desktop_config", lambda: config)
    monkeypatch.setattr(cli, "_desktop_extensions", lambda: base)


@pytest.mark.parametrize(("extension", "registered", "state", "text"), [
    (True, False, "ok", "installed as an extension"),
    (False, True, "ok", "mailgate is registered"),
    (True, True, "warn", "runs two servers"),
    (False, False, "warn", "not registered"),
])
def test_doctor_desktop_row(tmp_path, monkeypatch, extension, registered, state, text):
    _desktop_setup(tmp_path, monkeypatch, extension, registered)
    rows = cli.desktop_app_rows()
    assert len(rows) == 1 and rows[0][0] == state and text in rows[0][2]


def test_doctor_has_no_desktop_row_without_config_or_extension(tmp_path, monkeypatch):
    _desktop_setup(tmp_path, monkeypatch, False, None)
    assert cli.desktop_app_rows() == []


def test_install_claude_desktop_leaves_the_config_when_the_extension_exists(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/mailgate/bin/mailgate-mcp"])
    _desktop_setup(tmp_path, monkeypatch, True, None)
    config = tmp_path / "claude_desktop_config.json"
    assert cli.main(["install", "claude-desktop", "--config", str(config)]) == 0
    assert "installed as an extension" in capsys.readouterr().out and not config.exists()
    # --replace overwrites an existing config entry; it does not add a second server beside the extension
    assert cli.main(["install", "claude-desktop", "--config", str(config), "--replace"]) == 0
    assert not config.exists()


@pytest.mark.parametrize("text", ['{"mcpServers": null}', '{"mcpServers": []}', "not json"])
def test_doctor_desktop_row_survives_an_odd_config(tmp_path, monkeypatch, text):
    _desktop_setup(tmp_path, monkeypatch, False, None)
    (tmp_path / "claude_desktop_config.json").write_text(text)
    assert cli.desktop_app_rows() == [("warn", "Claude desktop app", "mailgate is not registered")]


def test_install_claude_desktop_replaces_a_null_server_list(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/mailgate/bin/mailgate-mcp"])
    _desktop_setup(tmp_path, monkeypatch, False, None)
    config = tmp_path / "claude_desktop_config.json"
    config.write_text('{"mcpServers": null, "other": 1}')
    assert cli.main(["install", "claude-desktop", "--config", str(config)]) == 0
    data = json.loads(config.read_text())
    assert data["other"] == 1 and data["mcpServers"]["mailgate"]["command"] == "/opt/mailgate/bin/mailgate-mcp"


@pytest.mark.parametrize("text", ["", "{truncated", "[1, 2]"])
def test_install_claude_desktop_refuses_an_unreadable_config(tmp_path, monkeypatch, capsys, text):
    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/mailgate/bin/mailgate-mcp"])
    _desktop_setup(tmp_path, monkeypatch, False, None)
    config = tmp_path / "claude_desktop_config.json"
    config.write_text(text)
    assert cli.main(["install", "claude-desktop", "--config", str(config)]) == 1
    assert "run this again" in capsys.readouterr().out and config.read_text() == text
