"""The settings panel inside the Claude desktop app, shown in the conversation through MCP Apps.

The panel is the settings page (``settings.html``) rendered by the app in a sandboxed frame. Instead of HTTP calls
to ``mailgate settings``, the page calls four tools through the app, and the save goes through the same
``SettingsApp.save``: a change that only narrows is written at once, and a change that gives agents more access is
written only after the mailbox owner clicks Save in a native macOS dialog.

These tools belong to the mailbox owner, not to the agent, so they do not pass through the gate. Four things keep
the agent out of them:

- The app is asked to hide them from the model (``_meta.ui.visibility`` is ``["app"]``), and the specification
  requires the app to refuse a model's call to them.
- Each call must carry a key that only the panel holds. mailgate writes a fresh key into the panel's page each
  time the app reads it, because the app does not pass a tool result's ``_meta`` on to the panel; the page is
  read by the app for the frame and never shown to the model. ``mail_settings`` also puts a key in its result's
  ``_meta`` for apps that do pass it on. The app reads the page once per server process and reuses it, so the
  page's key lasts as long as the process; a key from ``_meta`` lasts an hour. Every key dies with the process.
- The server offers the panel only when the desktop extension asks for it (``MAILGATE_PANEL=1``), never to Claude
  Code or Codex, and each call checks again that the client said it can show panels.
- A save that widens access always waits for the native dialog, which the agent cannot click.

The tools that read and save return at once. A save that waits for the dialog runs in a thread, and the panel
asks for its result every few seconds, because the app may stop waiting for a tool call before the person answers.
The panel is not offered when the extension's restart failed or the policy cannot be used.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server.apps import APP_MIME_TYPE, Apps, client_supports_apps
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resources import FunctionResource
from mcp.types import ToolAnnotations
from mcp_types import CallToolResult, TextContent

PANEL_URI = "ui://mailgate/settings.html"
KEY_META = "mailgate/panel-key"
KEY_SECONDS = 3600
ENV = "MAILGATE_PANEL"
NO_PANEL_TEXT = ("This app cannot show mailgate's settings panel. The mailbox owner can open the settings with the"
                 " command 'mailgate settings' in Terminal.")
SHOWN_TEXT = ("mailgate's settings panel is now shown to the mailbox owner in this conversation. Only the owner can"
              " use it: you cannot read or change the settings, and you should not describe the panel or repeat"
              " what it shows.")
EXPIRED = "this settings panel has expired; ask Claude to show mailgate's settings again"
PANEL_ONLY = "this tool is only for mailgate's settings panel"
APP_ONLY = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


def wanted() -> bool:
    return os.environ.get(ENV) == "1"


class Panel:
    """The keys handed to open panels and the saves waiting for the owner's answer."""

    def __init__(self, make_app: Callable[[], Any], clock: Callable[[], float] = time.monotonic,
                 open_pane: Callable[[], None] | None = None):
        self._make_app = make_app
        self._clock = clock
        self._open_pane = open_pane or _open_fda_pane
        self._keys: dict[str, float] = {}
        self._saves: dict[str, dict] = {}
        self._lock = threading.Lock()

    def open(self, seconds: float | None = KEY_SECONDS) -> str:
        """A new key, valid for ``seconds`` or, with None, for as long as this server process runs."""
        key = secrets.token_urlsafe(24)
        now = self._clock()
        with self._lock:
            self._keys = {k: t for k, t in self._keys.items() if t > now}
            self._keys[key] = now + seconds if seconds is not None else float("inf")
        return key

    def check(self, key: object) -> None:
        with self._lock:
            ok = isinstance(key, str) and self._keys.get(key, 0.0) > self._clock()
        if not ok:
            raise ToolError(EXPIRED)

    def state(self, key: object) -> dict:
        self.check(key)
        return self._make_app().state()

    def start_save(self, key: object, form: object, record: Callable[[dict], None]) -> dict:
        self.check(key)
        if not isinstance(form, dict):
            raise ToolError("the settings form is not readable")
        with self._lock:
            if any(s.get("pending") for s in self._saves.values()):
                raise ToolError("an earlier save is still waiting for your answer in the dialog")
            save_id = secrets.token_urlsafe(9)
            self._saves = {save_id: {"pending": True}}

        def run() -> None:
            try:
                result = self._make_app().save(form)
            except Exception as exc:  # noqa: BLE001 - any failure is a save that did not happen, said plainly
                result = {"saved": False, "message": f"Not saved: {type(exc).__name__}: {exc}"}
            record({"decision": "allowed" if result.get("saved") else "refused",
                    "reason": None if result.get("saved") else result.get("message"),
                    "count": len(result.get("widened") or [])})
            with self._lock:
                self._saves[save_id] = result

        threading.Thread(target=run, daemon=True).start()
        return {"pending": save_id}

    def save_result(self, key: object, save_id: object) -> dict:
        self.check(key)
        with self._lock:
            result = self._saves.get(save_id) if isinstance(save_id, str) else None
        if result is None:
            raise ToolError("no save with that id; it may have ended with an earlier server")
        return {"pending": save_id} if result.get("pending") else result

    def open_fda(self, key: object) -> dict:
        self.check(key)
        self._open_pane()
        return {"opened": True}


def _open_fda_pane() -> None:
    from .settings import FDA_PANE

    subprocess.run(["open", FDA_PANE], check=False)


KEY_SLOT = '<meta name="mailgate-panel-key" content="">'


def page_html(key: str = "") -> str:
    """The settings page; for the panel it carries a fresh key, which the app reads for the frame and never
    shows the model."""
    page = (Path(__file__).parent / "settings.html").read_text(encoding="utf-8")
    if KEY_SLOT not in page:
        raise RuntimeError("settings.html has no slot for the panel key")
    return page.replace(KEY_SLOT, f'<meta name="mailgate-panel-key" content="{key}">', 1) if key else page


def build_apps(panel: Panel, audit: Callable[[dict], None]) -> Apps:
    """The MCP Apps extension with the panel's resource, the agent's ``mail_settings`` and the panel's own tools."""
    apps = Apps()

    def record(tool: str, event: dict) -> None:
        # Never the key or the form: the audit log holds no account choices or recipients.
        audit({"profile": None, "tool": tool, **{k: v for k, v in event.items() if v is not None}})

    def panel_page() -> str:
        # The Claude app does not pass a tool result's _meta on to the frame, so the key travels in the page.
        record("mail_settings_page", {"decision": "allowed"})
        # The app reads the page once per server process and reuses it for every panel, so its key lasts as long
        # as the process does.
        return page_html(panel.open(seconds=None))

    apps.add_resource(FunctionResource(uri=PANEL_URI, name="mailgate settings", mime_type=APP_MIME_TYPE,
                                       description="mailgate's settings, shown to the mailbox owner",
                                       meta={"ui": {"prefersBorder": True}}, fn=panel_page))

    @apps.tool(resource_uri=PANEL_URI, name="mail_settings",
               description=("Show the mailbox owner mailgate's settings panel in this conversation, where they choose"
                            " what agents may do with their mail. Use it when the owner asks to see or change"
                            " mailgate's settings or permissions. You cannot read or change the settings yourself."),
               annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def mail_settings(ctx: Context) -> CallToolResult:
        if not client_supports_apps(ctx):
            record("mail_settings", {"decision": "refused", "reason": "client cannot show panels"})
            return CallToolResult(content=[TextContent(type="text", text=NO_PANEL_TEXT)])
        key = panel.open()
        record("mail_settings", {"decision": "allowed"})
        return CallToolResult(content=[TextContent(type="text", text=SHOWN_TEXT)], meta={KEY_META: key})

    def panel_tool(name: str, description: str):
        def register(fn):
            @apps.tool(resource_uri=PANEL_URI, visibility=["app"], name=name, description=description,
                       annotations=APP_ONLY)
            def wrapped(ctx: Context, key: str, arguments: dict | None = None) -> CallToolResult:
                if not client_supports_apps(ctx):
                    record(name, {"decision": "refused", "reason": "client cannot show panels"})
                    raise ToolError(PANEL_ONLY)
                try:
                    data = fn(key, arguments or {})
                except ToolError as exc:
                    record(name, {"decision": "refused", "reason": str(exc)})
                    raise
                except Exception as exc:
                    record(name, {"decision": "error", "reason": type(exc).__name__})
                    raise ToolError(f"{type(exc).__name__}: {exc}") from None
                # The save is recorded when it ends, with its outcome; the panel's polls for it are not recorded.
                if name not in ("mail_settings_save", "mail_settings_result"):
                    record(name, {"decision": "allowed"})
                return CallToolResult(content=[TextContent(type="text", text="mailgate settings panel data")],
                                      structured_content=data)

            return wrapped

        return register

    @panel_tool("mail_settings_state", "For the settings panel only: the current settings.")
    def _state(key: str, arguments: dict) -> dict:
        return panel.state(key)

    @panel_tool("mail_settings_save", "For the settings panel only: save the settings the owner chose.")
    def _save(key: str, arguments: dict) -> dict:
        return panel.start_save(key, arguments.get("form"), lambda event: record("mail_settings_save", event))

    @panel_tool("mail_settings_result", "For the settings panel only: the outcome of a save.")
    def _result(key: str, arguments: dict) -> dict:
        return panel.save_result(key, arguments.get("save_id"))

    @panel_tool("mail_settings_open_fda", "For the settings panel only: open the Full Disk Access settings.")
    def _open_fda(key: str, arguments: dict) -> dict:
        return panel.open_fda(key)

    return apps
