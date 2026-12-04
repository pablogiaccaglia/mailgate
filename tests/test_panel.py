"""The settings panel of the desktop extension: offered only when asked for, kept from the agent, saves as the page."""

import asyncio
import json
import re
import time

import pytest
from fake_mail import sample_mail
from mcp import Client
from mcp.client.extension import ClientExtension
from mcp.server.mcpserver.exceptions import ToolError
from test_gate import POLICY
from test_settings import ACCOUNTS, BOXES, Asker, form

import mailgate.server as server
import mailgate.settings as settings
from mailgate.panel import EXPIRED, KEY_META, NO_PANEL_TEXT, PANEL_ONLY, PANEL_URI, SHOWN_TEXT, Panel
from mailgate.panel import page_html as settings_page
from mailgate.policy import load_policy
from mailgate.settings import SettingsApp

APP_TOOLS = {"mail_settings_state", "mail_settings_save", "mail_settings_result", "mail_settings_open_fda"}


class Ui(ClientExtension):
    identifier = "io.modelcontextprotocol/ui"

    def settings(self):
        return {"mimeTypes": ["text/html;profile=mcp-app"]}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(settings, "STATE_DIR", tmp_path / "state")
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps(POLICY))
    asker = Asker("confirm")
    opened = []
    clock = Clock()
    panel = Panel(lambda: SettingsApp(policy_path, lambda: ACCOUNTS, lambda name: BOXES[name], ask=asker),
                  clock=clock, open_pane=lambda: opened.append(True))
    return {"policy": policy_path, "asker": asker, "panel": panel, "opened": opened, "clock": clock,
            "state": tmp_path / "state"}


def build(setup, blocked=None, with_panel=True):
    runtime = server.Runtime(setup["policy"], None, sample_mail, blocked=blocked)
    return server.build_server(runtime, setup["panel"] if with_panel else None)


def run(mcp, steps, ui=True):
    """Run ``steps(client)`` against the server, with or without the client saying it can show panels."""
    async def go():
        async with Client(mcp, extensions=[Ui()] if ui else None) as client:
            return await steps(client)
    return asyncio.run(go())


def text(result):
    return " ".join(c.text for c in result.content if getattr(c, "type", "") == "text")


async def open_panel(client):
    result = await client.call_tool("mail_settings", {})
    return result.meta[KEY_META]


async def panel_call(client, name, key, **arguments):
    return await client.call_tool(name, {"key": key, "arguments": arguments})


def test_no_panel_tools_without_the_extension_asking(setup):
    mcp = build(setup, with_panel=False)
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert "mail_settings" not in names and not (names & APP_TOOLS)


def test_panel_tools_are_bound_to_the_panel_and_hidden_from_the_model(setup):
    tools = {t.name: t for t in asyncio.run(build(setup).list_tools())}
    assert tools["mail_settings"].meta["ui"] == {"resourceUri": PANEL_URI}
    for name in APP_TOOLS:
        assert tools[name].meta["ui"] == {"resourceUri": PANEL_URI, "visibility": ["app"]}

    async def read(client):
        return await client.read_resource(PANEL_URI)
    contents = run(build(setup), read).contents[0]
    assert contents.mime_type == "text/html;profile=mcp-app" and "mail_settings_state" in contents.text


def page_key(html):
    return re.search(r'<meta name="mailgate-panel-key" content="([^"]+)">', html).group(1)


def test_each_page_read_carries_a_fresh_key_that_works(setup):
    async def steps(client):
        first = (await client.read_resource(PANEL_URI)).contents[0].text
        second = (await client.read_resource(PANEL_URI)).contents[0].text
        state = await panel_call(client, "mail_settings_state", page_key(second))
        return first, second, state
    first, second, state = run(build(setup), steps)
    assert page_key(first) != page_key(second)
    assert not state.is_error and state.structured_content["accounts"]
    assert '<meta name="mailgate-panel-key" content="">' in settings_page()  # the browser page carries no key


def test_no_panel_when_the_server_is_closed_or_the_policy_is_unusable(setup):
    names = {t.name for t in asyncio.run(build(setup, blocked="restart failed (test)").list_tools())}
    assert names == {"mail_policy"}
    setup["policy"].write_text('{"version": 1, "surprise": true}')
    names = {t.name for t in asyncio.run(build(setup).list_tools())}
    assert names == {"mail_policy"}


def test_the_agent_gets_plain_text_and_the_key_stays_in_meta(setup):
    async def steps(client):
        return await client.call_tool("mail_settings", {})
    result = run(build(setup), steps)
    key = result.meta[KEY_META]
    assert text(result) == SHOWN_TEXT and key not in text(result) and not result.structured_content


def test_a_client_without_panels_gets_directions_and_no_key(setup):
    async def steps(client):
        shown = await client.call_tool("mail_settings", {})
        refused = await panel_call(client, "mail_settings_state", "any")
        return shown, refused
    shown, refused = run(build(setup), steps, ui=False)
    assert text(shown) == NO_PANEL_TEXT and not (shown.meta or {}).get(KEY_META)
    assert refused.is_error and PANEL_ONLY in text(refused)


def test_state_needs_the_key_from_mail_settings(setup):
    async def steps(client):
        key = await open_panel(client)
        good = await panel_call(client, "mail_settings_state", key)
        bad = await panel_call(client, "mail_settings_state", "made-up")
        return good, bad
    good, bad = run(build(setup), steps)
    assert [a["name"] for a in good.structured_content["accounts"]] == ["Work", "Home"]
    assert "Work" not in text(good)  # the account list travels only in structuredContent
    assert bad.is_error and EXPIRED in text(bad)


def test_the_page_key_lasts_as_long_as_the_server(setup):
    panel = setup["panel"]
    key = panel.open(seconds=None)
    setup["clock"].now += 30 * 24 * 3600
    panel.check(key)


def test_a_key_expires_after_an_hour(setup):
    panel = setup["panel"]
    key = panel.open()
    setup["clock"].now += 3599
    panel.check(key)
    setup["clock"].now += 2
    with pytest.raises(ToolError, match="expired"):
        panel.check(key)


async def save_and_wait(client, key, chosen):
    result = await panel_call(client, "mail_settings_save", key, form=chosen)
    data = result.structured_content
    for _ in range(200):
        if not data.get("pending"):
            return data
        await asyncio.sleep(0.01)
        data = (await panel_call(client, "mail_settings_result", key, save_id=data["pending"])).structured_content
    raise AssertionError("the save never ended")


def test_a_widening_save_waits_for_the_dialog(setup):
    before = setup["policy"].read_text()
    setup["asker"].answer = "cancel"

    async def steps(client):
        key = await open_panel(client)
        return await save_and_wait(client, key, form(preset="full", boxes=("INBOX", "Clients", "HR")))
    out = run(build(setup), steps)
    assert not out["saved"] and "more access" in out["message"] and setup["asker"].asked
    assert setup["policy"].read_text() == before

    setup["asker"].answer = "confirm"
    out = run(build(setup), steps)
    assert out["saved"] and load_policy(setup["policy"]).profile().accounts["Work"].capabilities_in("HR")


def test_a_narrowing_save_needs_no_dialog(setup):
    async def steps(client):
        key = await open_panel(client)
        return await save_and_wait(client, key, form(preset="read_only", boxes=("INBOX",)))
    out = run(build(setup), steps)
    assert out["saved"] and setup["asker"].asked == []
    assert load_policy(setup["policy"]).profile().accounts["Work"].capabilities == frozenset({"read"})


def test_one_save_at_a_time(setup):
    panel = setup["panel"]
    key = panel.open()
    release = []

    def slow_ask(title, body, label):
        while not release:
            time.sleep(0.01)
        return "confirm"
    setup["asker"].__class__ = type("Slow", (Asker,), {"__call__": lambda self, *a: slow_ask(*a)})
    first = panel.start_save(key, form(preset="full", boxes=("INBOX", "HR")), lambda event: None)
    with pytest.raises(ToolError, match="still waiting"):
        panel.start_save(key, form(), lambda event: None)
    assert panel.save_result(key, first["pending"]) == first
    release.append(True)


def test_open_fda_and_audit_lines_hold_no_key_or_choices(setup):
    async def steps(client):
        key = await open_panel(client)
        await panel_call(client, "mail_settings_open_fda", key)
        await save_and_wait(client, key, form(preset="read_only", boxes=("INBOX",), trusted=("boss@example.com",)))
        return key
    key = run(build(setup), steps)
    assert setup["opened"] == [True]
    log = (setup["state"] / "audit.jsonl").read_text()
    lines = [json.loads(line) for line in log.splitlines()]
    assert [e["tool"] for e in lines] == ["mail_settings", "mail_settings_open_fda", "mail_settings_save"]
    assert key not in log and "boss@example.com" not in log and "INBOX" not in log
