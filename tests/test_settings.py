import http.client
import json
import os

import pytest

import mailgate.settings as settings
from mailgate.policy import load_policy, parse_policy
from mailgate.settings import SettingsApp, serve

UUID = "6F1C2A3B-0000-4000-8000-000000000001"
ACCOUNTS = [{"name": "Work", "id": UUID, "type": "imap"}, {"name": "Home", "id": UUID.replace("1", "2", 1)}]
BOXES = {"Work": ["INBOX", "Clients", "HR"], "Home": ["INBOX"]}


class Asker:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def __call__(self, title, text, label):
        self.asked.append(text)
        return self.answer


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STATE_DIR", tmp_path / "state")
    policy = tmp_path / "policy.json"
    a = SettingsApp(policy, lambda: ACCOUNTS, lambda name: BOXES[name], ask=Asker("confirm"))
    return a


def form(preset="read_only", boxes=("INBOX",), mode="off", trusted=(), trusted_mode="auto"):
    return {"accounts": {"Work": {"preset": preset, "mailboxes": list(boxes)}, "Home": {"preset": "none"}},
            "send": {"mode": mode, "trusted": list(trusted), "trusted_mode": trusted_mode}, "save_folder": ""}


def test_first_save_asks_and_writes(app):
    out = app.save(form())
    assert out["saved"] and "agents may now use Work (read)" in app.ask.asked[0]
    policy = load_policy(app.policy_path)
    grant = policy.profile().accounts["Work"]
    assert grant.mailboxes.mode == "only" and grant.mailboxes.names == ("INBOX",)
    assert policy.accounts["Work"].uuid == UUID and "Home" not in policy.accounts


def test_widening_without_confirmation_is_not_saved(app):
    app.save(form())
    before = app.policy_path.read_text()
    app.ask = Asker("cancel")
    out = app.save(form(boxes=("INBOX", "HR")))
    assert not out["saved"] and "more access" in out["message"]
    assert app.policy_path.read_text() == before


def test_narrowing_saves_without_asking(app):
    app.save(form(preset="assistant", boxes=("INBOX", "Clients")))
    app.ask = Asker("cancel")
    out = app.save(form(preset="read_only", boxes=("INBOX",)))
    assert out["saved"] and app.ask.asked == []


def test_state_reports_presets_and_visible_boxes(app):
    app.save(form(preset="assistant", boxes=("INBOX", "Clients")))
    state = app.state()
    work = next(a for a in state["accounts"] if a["name"] == "Work")
    assert work["preset"] == "assistant"
    assert [m["path"] for m in work["mailboxes"] if m["visible"]] == ["INBOX", "Clients"]


def test_other_profiles_are_kept(app):
    app.save(form())
    data = json.loads(app.policy_path.read_text())
    data["profiles"]["reader"] = {"accounts": {"Work": {"capabilities": ["read"]}}}
    app.policy_path.write_text(json.dumps(data))
    app.save(form(preset="read_and_draft"))
    assert set(load_policy(app.policy_path).profiles) == {"default", "reader"}


def test_unknown_account_is_refused(app):
    out = app.save({"accounts": {"Ghost": {"preset": "read_only", "mailboxes": []}}, "send": {"mode": "off"}})
    assert not out["saved"] and "no account named 'Ghost'" in out["message"]


# HTTP ---------------------------------------------------------------------------------------------------------
@pytest.fixture
def running(app):
    server, url = serve(app, open_browser=False)
    port = server.server_address[1]
    key = url.split("#key=")[1]
    yield port, key
    server.shutdown()


def request(port, method, path, key=None, body=None, host=None, origin=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{port}", "Content-Type": "application/json"}
    if key is not None:
        headers["X-Mailgate-Key"] = key
    if origin is not None:
        headers["Origin"] = origin
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    res = conn.getresponse()
    return res.status, res.read()


def test_page_and_state_with_the_key(running):
    port, key = running
    status, body = request(port, "GET", "/")
    assert status == 200 and b"mailgate" in body
    status, body = request(port, "GET", "/api/state", key=key)
    assert status == 200 and json.loads(body)["accounts"][0]["name"] == "Work"


@pytest.mark.parametrize(
    ("kwargs", "status"),
    [
        ({"key": None}, 403),
        ({"key": "wrong"}, 403),
        ({"host": "evil.example.com"}, 403),
        ({"origin": "http://evil.example.com"}, 403),
    ],
)
def test_state_needs_key_host_and_origin(running, kwargs, status):
    port, key = running
    args = {"key": key, **kwargs}
    assert request(port, "GET", "/api/state", **args)[0] == status


def test_save_from_a_foreign_origin_is_refused(running, app):
    port, key = running
    status, _ = request(port, "POST", "/api/save", key=key, body=form(), origin="http://evil.example.com")
    assert status == 403 and not app.policy_path.exists()


def test_save_through_http(running, app):
    port, key = running
    status, body = request(port, "POST", "/api/save", key=key, body=form(), origin=f"http://127.0.0.1:{port}")
    assert status == 200 and json.loads(body)["saved"] and app.policy_path.exists()


def test_saving_keeps_an_existing_pin(app, monkeypatch):
    app.save(form())
    other = "6F1C2A3B-0000-4000-8000-0000000000BB"
    app.list_accounts = lambda: [{"name": "Work", "id": other}, ACCOUNTS[1]]
    out = app.save(form())
    assert out["saved"] and load_policy(app.policy_path).accounts["Work"].uuid == UUID


def test_send_options_round_trip(app):
    app.ask = lambda title, text, label: "confirm"
    out = app.save(form(preset="full", mode="confirm", trusted=("*@example.com",), trusted_mode="auto"))
    assert out["saved"], out
    send = app.state()["send"]
    assert send == {"mode": "confirm", "trusted": ["*@example.com"], "trusted_mode": "auto"}


def test_state_lists_programs_for_fast_reads(app, monkeypatch):
    monkeypatch.setattr(settings, "desktop_interpreter", lambda **kw: "/opt/example/bin/python3.12")
    fast = app.state()["fast_reads"]
    desktop, terminal = fast["programs"]
    assert desktop == {"for": "Claude desktop app", "name": "python3.12", "path": "/opt/example/bin/python3.12"}
    assert terminal["path"] is None and "terminal" in terminal["name"]
    assert "last_server" not in fast


def test_state_says_to_install_for_the_desktop_app_first(app, monkeypatch):
    monkeypatch.setattr(settings, "desktop_interpreter", lambda **kw: None)
    desktop = app.state()["fast_reads"]["programs"][0]
    assert desktop["path"] is None and "install mailgate for the app first" in desktop["name"]


def test_last_server_read_path_is_reported(app):
    settings.STATE_DIR.mkdir(parents=True)
    (settings.STATE_DIR / "read_path.json").write_text(
        json.dumps({"time_utc": "2026-12-03T10:00:00Z", "read_path": "index", "executable": "/opt/py"}))
    assert app.state()["fast_reads"]["last_server"] == {
        "read_path": "index", "time_utc": "2026-12-03T10:00:00Z", "executable": "/opt/py"}


@pytest.mark.parametrize("text", ["not json", json.dumps({"read_path": "other"}), json.dumps([1])])
def test_malformed_read_path_file_is_ignored(app, text):
    settings.STATE_DIR.mkdir(parents=True)
    (settings.STATE_DIR / "read_path.json").write_text(text)
    assert "last_server" not in app.state()["fast_reads"]


def test_open_fda_runs_the_fixed_command(running, monkeypatch):
    port, key = running
    calls = []
    monkeypatch.setattr(settings.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    status, body = request(port, "POST", "/api/open-fda", key=key, body={}, origin=f"http://127.0.0.1:{port}")
    assert status == 200 and json.loads(body) == {"opened": True}
    assert calls == [((["open", settings.FDA_PANE],), {"check": False})]


@pytest.mark.parametrize("kwargs", [{"key": None}, {"key": "wrong"}, {"origin": "http://evil.example.com"},
                                    {"host": "evil.example.com"}])
def test_open_fda_is_refused_without_key_or_from_a_foreign_origin(running, monkeypatch, kwargs):
    port, key = running
    calls = []
    monkeypatch.setattr(settings.subprocess, "run", lambda *a, **k: calls.append(a))
    args = {"key": key, **kwargs}
    assert request(port, "POST", "/api/open-fda", body={}, **args)[0] == 403 and calls == []


def test_tool_lists_change_when_trusted_recipients_add_sending():
    from mailgate.settings import _tool_lists

    def pol(send):
        return parse_policy({"version": 1, "accounts": {"Work": {"uuid": "6F1C2A3B-0000-4000-8000-000000000001",
                                                                 "max": ["read", "send"]}},
                             "default_profile": "p", "profiles": {"p": {"accounts": {"Work": {
                                 "capabilities": ["read", "send"]}}, "send": send}}})

    off = pol({"mode": "off"})
    trusted = pol({"mode": "off", "trusted": {"recipients": ["a@example.com"], "mode": "auto"}})
    assert _tool_lists(off) != _tool_lists(trusted)
    assert _tool_lists(pol({"mode": "confirm"})) != _tool_lists(pol({"mode": "auto"}))  # the forced prompt goes
    assert _tool_lists(pol({"mode": "auto"})) == _tool_lists(pol({"mode": "open_in_mail"}))


def test_desktop_interpreter_comes_from_the_registered_command(tmp_path):
    from mailgate.settings import desktop_interpreter

    python = tmp_path / "python3.12"
    python.write_text("")
    link = tmp_path / "python3"
    link.symlink_to(python)
    command = tmp_path / "mailgate-mcp"
    command.write_text(f"#!{link}\nimport sys\n")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"mcpServers": {"mailgate": {"command": str(command), "args": []}}}))
    assert desktop_interpreter(config, tmp_path / "none") == os.path.realpath(python)
    config.write_text(json.dumps({"mcpServers": {}}))
    assert desktop_interpreter(config, tmp_path / "none") is None


def test_desktop_interpreter_refuses_what_it_cannot_tell(tmp_path):
    import json as _json

    from mailgate.settings import desktop_interpreter

    none = tmp_path / "none"
    script = tmp_path / "mailgate-mcp"
    config = tmp_path / "config.json"

    def register(command):
        config.write_text(_json.dumps({"mcpServers": {"mailgate": {"command": command}}}))

    script.write_text("#!/usr/bin/env python3\nimport x\n")
    register(str(script))
    assert desktop_interpreter(config, none) is None  # the app's PATH decides
    register("mailgate-mcp")
    assert desktop_interpreter(config, none) is None  # a bare name
    register(str(tmp_path))
    assert desktop_interpreter(config, none) is None  # not a regular file
    script.write_text("#!/usr/bin/python3 -I\n")
    register(str(script))
    assert desktop_interpreter(config, none).endswith("python3") or "Python" in desktop_interpreter(config, none)


def test_desktop_interpreter_finds_the_extension_python(tmp_path):
    from mailgate.settings import desktop_extension_dir, desktop_interpreter

    base = tmp_path / "Claude Extensions"
    (base / "local.mcpb.someone.other").mkdir(parents=True)
    ext = base / "local.mcpb.someone.mailgate"
    (ext / ".venv/bin").mkdir(parents=True)
    (ext / "manifest.json").write_text('{"name": "mailgate"}')
    config = tmp_path / "config.json"
    assert desktop_extension_dir(base) == ext
    assert desktop_extension_dir(tmp_path / "missing") is None
    # the folder exists but the app has not run uv sync yet
    assert desktop_interpreter(config, base) is None
    target = tmp_path / "python3.12"
    target.write_text("")
    (ext / ".venv/bin/python").symlink_to(target)
    assert desktop_interpreter(config, base) is None  # not executable: not a usable interpreter
    target.chmod(0o755)
    assert desktop_interpreter(config, base) == os.path.realpath(target)


def test_desktop_interpreter_prefers_the_config_entry(tmp_path):
    from mailgate.settings import desktop_interpreter

    base = tmp_path / "Claude Extensions"
    (base / "local.mcpb.someone.mailgate/.venv/bin").mkdir(parents=True)
    (base / "local.mcpb.someone.mailgate/manifest.json").write_text('{"name": "mailgate"}')
    other = tmp_path / "other-python"
    other.write_text("")
    other.chmod(0o755)
    (base / "local.mcpb.someone.mailgate/.venv/bin/python").symlink_to(other)
    python = tmp_path / "python3.12"
    python.write_text("")
    command = tmp_path / "mailgate-mcp"
    command.write_text(f"#!{python}\n")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"mcpServers": {"mailgate": {"command": str(command)}}}))
    assert desktop_interpreter(config, base) == os.path.realpath(python)


def test_desktop_extension_dir_takes_the_newest_mailgate_folder(tmp_path):
    from mailgate.settings import desktop_extension_dir

    base = tmp_path / "Claude Extensions"
    old, new, foreign = base / "local.dxt.old.mailgate", base / "local.mcpb.someone.mailgate", base / "x.mailgate"
    for folder, name in ((old, "mailgate"), (new, "mailgate"), (foreign, "something-else")):
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps({"name": name}))
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(foreign, (2_000_000_000, 2_000_000_000))  # newest, but its manifest names another extension
    assert desktop_extension_dir(base) == new
    (base / "no-manifest.mailgate").mkdir()
    assert desktop_extension_dir(base) == new
