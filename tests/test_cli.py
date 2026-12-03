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
    monkeypatch.setattr("mailgate.settings.desktop_interpreter", lambda: "/opt/example/bin/python3.12")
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
    note.write_text(json.dumps({"read_path": "scripts", "executable": "/x/python3.12", "time_utc": "t"}))

    class FakeGate:
        def account_problems(self):
            return ["account 'G' is left out: its mailbox rule depends on Gmail labels, which ..."]

    class Pol:
        profiles = {"p": None}

    rows = last_server_rows(Pol(), note, gate_for=lambda name: FakeGate())
    assert "python3.12" in rows[0][2] and "mailgate access" in rows[0][2]
    assert rows[1] == ("warn", "last agent server",
                       "profile 'p': account 'G' is left out: its mailbox rule depends on Gmail labels, which ...")
