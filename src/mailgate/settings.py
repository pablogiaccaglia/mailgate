"""The settings screen: a page on this Mac where the mailbox owner chooses what agents may do.

``mailgate settings`` serves the page on 127.0.0.1 at a random port while the command runs, and opens it in the
browser with a key made for this launch. Every request must carry that key and come from the page itself (the
Host and Origin headers are checked), so another web page or another program cannot read or change the policy.

The page edits the default profile: a preset per account, the visible mailboxes (always written as an "only" list,
so a mailbox created later stays hidden until the owner ticks it), the send mode and its recipients, and the folder
for saved attachments. Other profiles in the file are kept unchanged. A change that gives agents more than before is
saved only after the owner confirms it in a dialog that lists what widens; a change that only narrows is saved at
once.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import subprocess
import threading
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import confirm
from .actions import is_junk_or_trash
from .cli import write_policy
from .policy import CAPABILITIES, PRESETS, PolicyError, load_policy, parse_policy, widenings
from .scripts import STATE_DIR

PRESET_NAMES = {
    "none": "Not visible to agents",
    "read_only": "Read only",
    "read_and_draft": "Read and write drafts",
    "assistant": "Assistant: read, mark, organise, draft, save attachments",
    "full": "Full: also send and move to Trash, each after your confirmation",
}
MAX_BODY = 1_000_000
FDA_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"


def preset_of(capabilities: frozenset[str]) -> str:
    for name, caps in PRESETS.items():
        if frozenset(caps) == capabilities:
            return name
    return "custom"


class SettingsApp:
    def __init__(self, policy_path: Path, list_accounts: Callable[[], list[dict]],
                 list_mailboxes: Callable[[str], list[str]], ask: Callable[[str, str, str], str] = confirm.ask):
        self.policy_path = policy_path
        self.list_accounts = list_accounts
        self.list_mailboxes = list_mailboxes
        self.ask = ask

    def _raw(self) -> dict | None:
        try:
            return json.loads(self.policy_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def state(self) -> dict:
        try:
            policy = load_policy(self.policy_path)
            problem = None
        except PolicyError as exc:
            policy, problem = None, str(exc)
        profile = policy.profile() if policy else None
        accounts = []
        for item in self.list_accounts():
            name = item["name"]
            grant = profile.accounts.get(name) if profile else None
            boxes = self.list_mailboxes(name)
            visible = [b for b in boxes if grant is not None and grant.capabilities_in(b)]
            accounts.append({
                "name": name,
                "kind": str(item["type"]) if item.get("type") else None,
                "preset": preset_of(grant.capabilities) if grant else "none",
                "capabilities": sorted(grant.capabilities, key=CAPABILITIES.index) if grant else [],
                "mailboxes": [{"path": b, "visible": b in visible, "suggested": not is_junk_or_trash(b)}
                              for b in boxes],
            })
        return {
            "problem": problem,
            "profile": profile.name if profile else "default",
            "other_profiles": sorted(n for n in (policy.profiles if policy else {})
                                     if n != (profile.name if profile else None)),
            "accounts": accounts,
            "send": {"mode": profile.send.mode if profile else "off",
                     "trusted": list(profile.send.trusted) if profile else [],
                     "trusted_mode": (profile.send.trusted_mode if profile else None) or "auto"},
            "save_folder": (policy.save_folder if policy else None) or str(Path.home() / "Downloads" / "mailgate"),
            "presets": PRESET_NAMES,
            "activity": self.activity(),
            "fast_reads": self.fast_reads(),
        }

    def fast_reads(self) -> dict:
        """The programs that need Full Disk Access for the fast read path, and what the last server used."""
        interpreter = desktop_interpreter()
        desktop = ({"for": "Claude desktop app", "name": os.path.basename(interpreter), "path": interpreter}
                   if interpreter else
                   {"for": "Claude desktop app", "path": None,
                    "name": "the Python interpreter that runs mailgate (install mailgate for the app first)"})
        out: dict = {"programs": [
            desktop,
            {"for": "Claude Code and Codex in a terminal", "name": "your terminal app (Terminal, Warp, iTerm)",
             "path": None},
        ]}
        try:
            seen = json.loads((STATE_DIR / "read_path.json").read_text(encoding="utf-8"))
            if isinstance(seen, dict) and seen.get("read_path") in ("index", "scripts"):
                out["last_server"] = {"read_path": seen["read_path"], "time_utc": seen.get("time_utc"),
                                      "executable": seen.get("executable")}
        except (OSError, ValueError):
            pass
        return out

    def activity(self, n: int = 20) -> list[dict]:
        path = STATE_DIR / "audit.jsonl"
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines()[-n:]:
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            out.append({k: e.get(k) for k in ("time_utc", "tool", "decision", "reason", "count")})
        return list(reversed(out))

    def build(self, form: dict) -> dict:
        """The new policy document from the form, keeping other profiles, limits and pinned identifiers."""
        old = self._raw() or {}
        uuids = {a["name"]: str(a["id"]).upper() for a in self.list_accounts()}
        profile_name = old.get("default_profile") or "default"
        others = {k: v for k, v in (old.get("profiles") or {}).items() if k != profile_name}
        old_grants = ((old.get("profiles") or {}).get(profile_name) or {}).get("accounts", {})
        grants, ceilings = {}, {}
        for name, choice in (form.get("accounts") or {}).items():
            if name not in uuids:
                raise PolicyError(f"Mail has no account named {name!r}")
            preset = choice.get("preset")
            if preset == "none":
                continue
            if preset == "custom":
                caps = list(old_grants.get(name, {}).get("capabilities", []))
            elif preset in PRESETS:
                caps = list(PRESETS[preset])
            else:
                raise PolicyError(f"unknown preset {preset!r}")
            if not caps:
                continue
            grant: dict = {"capabilities": caps,
                           "mailboxes": {"mode": "only", "names": [str(p) for p in choice.get("mailboxes", [])]}}
            if old_grants.get(name, {}).get("overrides"):
                grant["overrides"] = old_grants[name]["overrides"]
            grants[name] = grant
        old_pins = {n: b.get("uuid") for n, b in (old.get("accounts") or {}).items() if isinstance(b, dict)}
        for name in set(grants) | {a for p in others.values() for a in p.get("accounts", {})}:
            used = set(grants.get(name, {}).get("capabilities", []))
            for p in others.values():
                used |= set(p.get("accounts", {}).get(name, {}).get("capabilities", []))
            # An existing pin is kept: re-pinning to whatever account holds the name now would expose a different
            # account without asking. A new account is pinned to Mail's identifier for it.
            pin = old_pins.get(name) or uuids.get(name)
            if not pin:
                raise PolicyError(f"Mail has no account named {name!r} to pin")
            ceilings[name] = {"uuid": pin, "max": [c for c in CAPABILITIES if c in used]}
        send = form.get("send") or {}
        profile: dict = {"accounts": grants, "send": {"mode": send.get("mode", "off")}}
        trusted = [r.strip() for r in send.get("trusted", []) if r.strip()]
        if trusted:
            profile["send"]["trusted"] = {"recipients": trusted, "mode": send.get("trusted_mode", "auto")}
        data = {"version": 1, "accounts": ceilings, "default_profile": profile_name,
                "profiles": {profile_name: profile, **others}}
        if form.get("save_folder"):
            data["save_folder"] = str(form["save_folder"])
        if old.get("limits"):
            data["limits"] = old["limits"]
        return data

    def save(self, form: dict) -> dict:
        try:
            data = self.build(form)
            new = parse_policy(data)
        except PolicyError as exc:
            return {"saved": False, "message": f"Not saved: {exc}"}
        try:
            old = load_policy(self.policy_path)
        except PolicyError:
            old = None
        wider = widenings(old, new)
        if wider:
            text = "Agents will be able to do more than now:\n\n" + "\n".join(f"- {w}" for w in wider)
            choice = self.ask("Give AI agents more access to your mail?", text, "Save")
            if choice != "confirm":
                return {"saved": False,
                        "message": "Not saved: the change gives agents more access and was not confirmed."}
        write_policy(data, self.policy_path)
        message = "Saved."
        if _tool_lists(old) != _tool_lists(new):
            message += " Restart your agent app so its list of tools matches the new choices."
        return {"saved": True, "message": message, "widened": wider}


def scripted_app(policy_path: Path) -> SettingsApp:
    """The settings app that asks Mail for its accounts and mailboxes through scripts."""
    from .scripts import run_script

    return SettingsApp(policy_path, lambda: run_script("accounts.js"),
                       lambda name: [str(p) for p in run_script("mailboxes.js", name)])


def desktop_extension_dir(base: Path | None = None) -> Path | None:
    """The folder the Claude desktop app made for the mailgate extension, or None when it is not installed. The app
    names the folder after the extension id ('local.mcpb.<author>.mailgate'; 'local.dxt.' and 'local.unpacked.' are
    older prefixes). Among folders whose name ends in '.mailgate' and whose manifest names the extension 'mailgate',
    the most recently changed one counts, so a stale older install does not hide the current one."""
    base = base or Path.home() / "Library/Application Support/Claude/Claude Extensions"
    found = []
    try:
        for folder in base.iterdir():
            if not (folder.is_dir() and folder.name.endswith(".mailgate")):
                continue
            try:  # the app may replace the folder while it updates the extension
                manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
                changed = folder.stat().st_mtime
            except (OSError, ValueError):
                continue
            if isinstance(manifest, dict) and manifest.get("name") == "mailgate":
                found.append((changed, folder.name, folder))
    except OSError:
        return None
    return max(found)[2] if found else None


def desktop_interpreter(config: Path | None = None, extensions: Path | None = None) -> str | None:
    """The Python interpreter macOS holds responsible for mailgate under the Claude desktop app. When the app's
    config registers a mailgate command, that is the interpreter in the command's shebang, with links resolved. When
    the config has no usable entry, it is the interpreter of the installed extension (the .venv the app created in
    the extension's folder, found under `extensions`, by default the app's extensions folder), with links resolved.
    None when neither exists or the interpreter cannot be told."""
    path = config or Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    found = _config_interpreter(path)
    if found:
        return found
    folder = desktop_extension_dir(extensions)
    if folder is None:
        return None
    python = os.path.realpath(folder / ".venv/bin/python")
    return python if os.path.isfile(python) and os.access(python, os.X_OK) else None


def _config_interpreter(path: Path) -> str | None:
    try:
        command = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["mailgate"]["command"]
        if not isinstance(command, str) or not os.path.isabs(command) or not os.path.isfile(command):
            return None  # a bare name or anything but a regular file: the program cannot be told for certain
        with open(command, "rb") as fh:
            first = fh.readline(4096).decode("utf-8", "replace").strip()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not first.startswith("#!"):
        return None
    words = first[2:].split()
    target = words[0] if words else ""
    if os.path.basename(target) == "env" and len(words) > 1:
        # '#!/usr/bin/env python3': the app's own PATH picks the interpreter, which this process cannot see
        return None
    return os.path.realpath(target) if target and "python" in os.path.basename(target) else None


def _tool_lists(policy) -> dict | None:
    """What an agent app learns when it starts the server, per profile: the capabilities that register tools, and
    whether mail_send carries Claude Code's forced prompt (every sending option asks). A change here needs a
    restart, because the app keeps the tool list it received at start."""
    if policy is None:
        return None
    return {name: (p.granted(), {m for m in p.send.modes() if m != "off"} == {"confirm"})
            for name, p in policy.profiles.items()}


def make_handler(app: SettingsApp, token: str, port_box: list[int]):
    page = (Path(__file__).parent / "settings.html").read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the terminal quiet
            pass

        def _origin_ok(self) -> bool:
            expected = f"127.0.0.1:{port_box[0]}"
            if self.headers.get("Host") != expected:
                return False
            origin = self.headers.get("Origin")
            return origin is None or origin == f"http://{expected}"

        def _authorised(self) -> bool:
            given = self.headers.get("X-Mailgate-Key", "")
            return self._origin_ok() and hmac.compare_digest(given, token)

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; "
                                                         "style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict) -> None:
            self._send(status, json.dumps(data).encode(), "application/json")

        def do_GET(self):  # noqa: N802 - name required by BaseHTTPRequestHandler
            if not self._origin_ok():
                return self._json(403, {"error": "wrong host"})
            if self.path in ("/", "/index.html"):
                return self._send(200, page.encode(), "text/html; charset=utf-8")
            if self.path == "/api/state":
                if not self._authorised():
                    return self._json(403, {"error": "missing or wrong key"})
                return self._json(200, app.state())
            return self._json(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                return self._json(400, {"error": "bad request size"})
            body = self.rfile.read(length)  # read before any answer, so a refusal does not reset the connection
            if self.path not in ("/api/save", "/api/open-fda"):
                return self._json(404, {"error": "not found"})
            if not self._authorised():
                return self._json(403, {"error": "missing or wrong key"})
            if self.path == "/api/open-fda":
                subprocess.run(["open", FDA_PANE], check=False)
                return self._json(200, {"opened": True})
            try:
                form = json.loads(body)
            except json.JSONDecodeError:
                return self._json(400, {"error": "not JSON"})
            return self._json(200, app.save(form))

    return Handler


def serve(app: SettingsApp, open_browser: bool = True) -> tuple[ThreadingHTTPServer, str]:
    token = secrets.token_urlsafe(24)
    port_box = [0]
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, token, port_box))
    port_box[0] = server.server_address[1]
    url = f"http://127.0.0.1:{port_box[0]}/#key={token}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    return server, url
