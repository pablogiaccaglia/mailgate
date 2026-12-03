"""The ``mailgate`` command: set up the policy, check the Mac, install the server in agent clients, read the log.

    mailgate setup                 ask, account by account, what agents may do, and write the policy
    mailgate policy show           print the policy as a table
    mailgate policy check          validate the policy file
    mailgate policy pin            fill in Mail's identifier for accounts the policy names without one
    mailgate doctor                check Mail, permissions, the policy and the clients, and say what is protected
    mailgate settings              open the settings page (the same choices as setup, in a browser)
    mailgate install CLIENT        register the server in claude-code, codex or claude-desktop
    mailgate log [-n N]            show the last calls from the audit log
    mailgate undo [--last N]       put back the last marks (and moves outside Gmail)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

from . import journal
from .backend import MailError
from .policy import CAPABILITIES, PRESETS, SEND_LABELS, PolicyError, default_path, load_policy, parse_policy
from .scripts import STATE_DIR, run_script

PRESET_LABELS = {
    "none": "not visible to agents",
    "read_only": "read only",
    "read_and_draft": "read and write drafts",
    "assistant": "read, mark, organise, draft, save attachments",
    "full": "everything, sending and Trash after your confirmation",
}


def server_command() -> list[str]:
    """How a client starts the server: the installed ``mailgate-mcp`` next to this Python, else through uv."""
    local = Path(sys.executable).with_name("mailgate-mcp")
    if local.exists():
        return [str(local)]
    found = shutil.which("mailgate-mcp")
    return [found] if found else ["uvx", "--from", "mailgate", "mailgate-mcp"]


# policy files ---------------------------------------------------------------------------------------------------
def write_policy(data: dict, path: Path) -> None:
    """Validate, then write atomically with mode 600 (a failed write leaves the old file in place)."""
    parse_policy(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".policy.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def build_policy(choices: dict[str, str], uuids: dict[str, str], send_mode: str, save_folder: str | None,
                 hidden: dict[str, list[str]] | None = None) -> dict:
    accounts, grants = {}, {}
    for name, preset in choices.items():
        if preset == "none":
            continue
        caps = list(PRESETS[preset])
        if not uuids.get(name):
            raise PolicyError(f"Mail gave no identifier for {name!r}")
        accounts[name] = {"uuid": uuids[name], "max": caps}
        grants[name] = {"capabilities": caps}
        if hidden and hidden.get(name):
            grants[name]["mailboxes"] = {"mode": "all_except", "names": hidden[name]}
    if not accounts:
        raise PolicyError("no account was given to agents; the policy would be empty")
    profile: dict = {"accounts": grants}
    if any(p == "full" for p in choices.values()):
        profile["send"] = {"mode": send_mode}
    data = {"version": 1, "accounts": accounts, "default_profile": "default", "profiles": {"default": profile}}
    if save_folder and any("save" in PRESETS[p] for p in choices.values() if p != "none"):
        data["save_folder"] = save_folder
    return data


def cmd_setup(args) -> int:
    path = Path(args.policy)
    accounts = run_script("accounts.js")
    if not accounts:
        print("Mail has no accounts.")
        return 1
    uuids = {a["name"]: str(a["id"]).upper() for a in accounts}
    given = dict(item.split("=", 1) for item in args.account or [])
    unknown = [n for n in given if n not in uuids]
    if unknown:
        print(f"Mail has no account named {unknown[0]!r}. Accounts: {', '.join(uuids)}")
        return 1
    choices: dict[str, str] = {}
    keys = list(PRESET_LABELS)
    for name in uuids:
        if name in given:
            choices[name] = given[name]
            continue
        if args.yes:
            choices[name] = "none"
            continue
        print(f"\nAccount {name}: what may AI agents do?")
        for i, key in enumerate(keys, 1):
            print(f"  {i}. {PRESET_LABELS[key]}")
        answer = input("Choose a number [1]: ").strip() or "1"
        if not answer.isdigit() or not 1 <= int(answer) <= len(keys):
            print("Not a choice; the account stays not visible.")
            answer = "1"
        choices[name] = keys[int(answer) - 1]
    bad = [p for p in choices.values() if p not in PRESET_LABELS]
    if bad:
        print(f"Unknown preset {bad[0]!r}. Presets: {', '.join(PRESET_LABELS)}")
        return 1
    from .actions import is_junk_or_trash

    hidden = {name: [str(p) for p in run_script("mailboxes.js", name) if is_junk_or_trash(str(p))]
              for name, preset in choices.items() if preset != "none"}
    data = build_policy(choices, uuids, "confirm", args.save_folder, hidden)
    if any(hidden.values()):
        print("\nJunk, spam and trash mailboxes stay hidden from agents; change that with 'mailgate settings'.")
    if path.exists() and not args.yes:
        if input(f"\n{path} exists. Replace it? [y/N]: ").strip().lower() != "y":
            print("Nothing written.")
            return 1
    write_policy(data, path)
    print(f"\nPolicy written to {path}.")
    print_policy(load_policy(path))
    print("\nNext: 'mailgate access' names the program that needs Full Disk Access and opens that pane, and"
          " 'mailgate install claude-code' (or codex, claude-desktop) registers mailgate in an agent app.")
    return 0


def print_policy(policy) -> None:
    for profile in policy.profiles.values():
        marker = " (default)" if profile.name == policy.default_profile else ""
        print(f"\nProfile {profile.name}{marker}: sending is {SEND_LABELS[profile.send.mode]}")
        if profile.send.trusted_mode is not None:
            print(f"  for {', '.join(profile.send.trusted)}: {SEND_LABELS[profile.send.trusted_mode]}")
        width = max((len(n) for n in profile.accounts), default=7)
        print(f"  {'Account'.ljust(width)}  Capabilities                                  Mailboxes")
        for name, grant in profile.accounts.items():
            caps = ", ".join(c for c in CAPABILITIES if c in grant.capabilities)
            rule = grant.mailboxes
            boxes = "all" if rule.mode == "all_except" and not rule.names else (
                f"all except {', '.join(rule.names)}" if rule.mode == "all_except" else f"only {', '.join(rule.names)}")
            print(f"  {name.ljust(width)}  {caps.ljust(44)}  {boxes}")
            for path, override in grant.overrides.items():
                print(f"  {''.ljust(width)}    {path}: {', '.join(c for c in CAPABILITIES if c in override)}")
    if policy.save_folder:
        print(f"\nAttachments are saved into {policy.save_folder}")


def cmd_pin(path: Path) -> int:
    """Fill a missing 'uuid' for each account of the policy from Mail's account with that name."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"The policy file cannot be read: {exc}")
        return 1
    mail = {a["name"]: str(a["id"]).upper() for a in run_script("accounts.js")}
    changed = []
    for name, body in (data.get("accounts") or {}).items():
        if isinstance(body, dict) and "uuid" not in body:
            if name not in mail:
                print(f"Mail has no account named {name!r}; pin it by hand or remove it from the policy.")
                return 1
            body["uuid"] = mail[name]
            changed.append(name)
    if not changed:
        print("Every account in the policy is already pinned.")
        return 0
    write_policy(data, path)
    print(f"Pinned {', '.join(changed)} to the accounts Mail has under those names now.")
    return 0


def cmd_policy(args) -> int:
    if args.action == "pin":
        return cmd_pin(Path(args.policy))
    try:
        policy = load_policy(Path(args.policy))
    except PolicyError as exc:
        print(f"The policy cannot be used: {exc}")
        return 1
    if args.action == "check":
        print("The policy is valid.")
        return 0
    print_policy(policy)
    return 0


# doctor ---------------------------------------------------------------------------------------------------------
def _tcc_mail_controllers() -> list[str] | None:
    db = Path.home() / "Library/Application Support/com.apple.TCC/TCC.db"
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = con.execute(
            "select client from access where service = 'kTCCServiceAppleEvents' and "
            "indirect_object_identifier = 'com.apple.mail' and auth_value = 2"
        ).fetchall()
    except sqlite3.Error:
        return None
    return sorted({r[0] for r in rows})


def _claude_code_registered() -> str | None:
    try:
        res = subprocess.run(["claude", "mcp", "get", "mailgate"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        if line.strip().startswith("Scope:"):
            return line.split(":", 1)[1].strip()
    return "registered"


def _codex_config() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"


def _desktop_config() -> Path:
    return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"


def _desktop_extensions() -> Path:
    return Path.home() / "Library/Application Support/Claude/Claude Extensions"


def desktop_app_rows() -> list[tuple[str, str, str]]:
    """The doctor row for the Claude desktop app: mailgate can reach it as an extension, through the config file, or
    both (then the app runs two servers with the same tools)."""
    from .settings import desktop_extension_dir

    config = _desktop_config()
    extension = desktop_extension_dir(_desktop_extensions()) is not None
    if not config.exists() and not extension:
        return []
    registered = False
    if config.exists():
        try:
            servers = json.loads(config.read_text()).get("mcpServers")
            registered = isinstance(servers, dict) and "mailgate" in servers
        except (OSError, ValueError, AttributeError):
            pass
    name = "Claude desktop app"
    if extension and registered:
        return [("warn", name, "mailgate is both installed as an extension and registered in"
                 " claude_desktop_config.json, so the app runs two servers with the same tools; remove one")]
    if extension:
        return [("ok", name, "mailgate is installed as an extension")]
    if registered:
        return [("ok", name, "mailgate is registered")]
    return [("warn", name, "mailgate is not registered")]


def send_rows(policy) -> list[tuple[str, str, str]]:
    """Warn where a profile sends without asking: an agent misled by a message could then mail anything it reads."""
    rows = []
    for profile in policy.profiles.values():
        send = profile.send
        if send.mode == "auto":
            rows.append(("warn", "sending", f"profile {profile.name!r} sends without asking, to anyone"))
        elif send.trusted_mode == "auto":
            who = "anyone (the trusted list is *)" if "*" in send.trusted else ", ".join(send.trusted)
            rows.append(("warn", "sending", f"profile {profile.name!r} sends without asking to {who}"))
    return rows


def unknown_mailbox_rows(policy, accounts, list_mailboxes) -> list[tuple[str, str, str]]:
    """Warn about mailbox names in the policy that cover no mailbox Mail lists: a typo, a deleted folder or a name
    from another language hides nothing in an "all except" rule and shows nothing in an "only" rule."""
    from .policy import _covers

    rows = []
    for account in accounts:
        paths = list_mailboxes(account)
        for profile in policy.profiles.values():
            grant = profile.accounts.get(account)
            if grant is None:
                continue
            for name in [*grant.mailboxes.names, *grant.overrides]:
                if not any(_covers(name, path) for path in paths):
                    rows.append(("warn", "policy mailbox",
                                 f"profile {profile.name!r}, account {account!r}: no mailbox in Mail matches {name!r}"))
    return rows


def last_server_rows(policy, note_path: Path | None = None, gate_for=None) -> list[tuple[str, str, str]]:
    """What the agent servers noted about themselves (``read_path.json``, one entry per program that ran one): a
    program that read through Mail's scripting lacks Full Disk Access, and Gmail accounts whose mailbox rule needs
    labels were left out for it. Doctor runs from a terminal, which may hold the grant when an agent app's program
    does not."""
    path = note_path or STATE_DIR / "read_path.json"
    try:
        note = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(note, dict):
        return []
    programs = note.get("programs")
    if not isinstance(programs, dict):  # a note written before notes were kept per program
        programs = {str(note.get("executable") or ""): note}
    slow = sorted((str(exe), entry) for exe, entry in programs.items()
                  if isinstance(entry, dict) and entry.get("read_path") == "scripts")
    rows = [("warn", "agent server", f"{Path(exe).name or 'a program'} ran mailgate without Full Disk Access (last"
             f" start {entry.get('time_utc')}), so it read through Mail's scripting; run 'mailgate access'")
            for exe, entry in slow]
    if slow and policy is not None:
        if gate_for is None:
            from .gate import Gate
            from .scriptmail import ScriptMail

            backend = ScriptMail()
            gate_for = lambda name: Gate(policy, backend, name)  # noqa: E731
        for name in policy.profiles:
            for account in gate_for(name).label_rule_accounts():
                rows.append(("warn", "agent server", f"profile {name!r}: account {account!r} is left out on the"
                             " scripting path, because its mailbox rule depends on Gmail labels"))
    return rows


def doctor_report(policy_path: Path) -> list[tuple[str, str, str]]:
    """(state, check, detail) rows; state is ok, warn or fail."""
    rows: list[tuple[str, str, str]] = []
    try:
        policy = load_policy(policy_path)
        rows.append(("ok", "policy", f"{policy_path} is valid ({len(policy.profiles)} profile(s))"))
        rows += send_rows(policy)
    except PolicyError as exc:
        policy = None
        rows.append(("fail", "policy", str(exc)))
    try:
        accounts = run_script("accounts.js")
        rows.append(("ok", "Mail scripting", f"Mail answered with {len(accounts)} account(s)"))
        names = {a["name"]: str(a["id"]).upper() for a in accounts}
        if policy is not None:
            for name, ceiling in policy.accounts.items():
                if name not in names:
                    rows.append(("warn", "policy account", f"{name!r} is in the policy but not in Mail"))
                elif ceiling.uuid and ceiling.uuid != names[name]:
                    rows.append(("fail", "policy account", f"{name!r} in Mail is not the account the policy pinned"))
            rows += unknown_mailbox_rows(policy, [n for n in policy.accounts if n in names],
                                         lambda account: run_script("mailboxes.js", account))
    except Exception as exc:  # noqa: BLE001 - doctor reports every failure as a row
        rows.append(("fail", "Mail scripting", f"{exc}"))
    codex = _codex_config()
    codex_text = codex.read_text(errors="ignore") if codex.exists() else ""
    scope = _claude_code_registered()
    terminal_clients = bool(scope) or "[mcp_servers.mailgate]" in codex_text
    try:
        from .index import IndexReader

        IndexReader()
        rows.append(("ok", "Full Disk Access", "Mail's index is readable from this terminal, so Claude Code and Codex"
                     " started here read it too"))
    except Exception:  # noqa: BLE001 - the scripting path needs no index
        rows.append(("fail" if terminal_clients else "warn", "Full Disk Access",
                     "this terminal cannot read Mail's index, so Claude Code and Codex started from it fall back to"
                     " Mail's scripting, slow on large mailboxes; run 'mailgate access'"))
    try:
        rows += last_server_rows(policy)
    except Exception as exc:  # noqa: BLE001
        rows.append(("warn", "agent server", f"could not check: {exc}"))
    controllers = _tcc_mail_controllers()
    if controllers is None:
        rows.append(("warn", "Mail automation", "cannot read macOS's privacy records (needs Full Disk Access)"))
    else:
        terminals = [c for c in controllers if any(t in c.lower() for t in ("terminal", "warp", "iterm", "ghostty"))]
        rows.append(("ok", "Mail automation", f"apps allowed to control Mail: {', '.join(controllers) or 'none'}"))
        if terminals:
            rows.append(("warn", "terminal agents",
                         f"{', '.join(terminals)} may control Mail, so a terminal agent (Claude Code, Codex) can"
                         " run its own scripts against Mail outside mailgate: mailgate stops mistakes there, not a"
                         " determined agent"))
    rows.append(("warn", "screen control",
                 "an agent with a computer-use tool that may control Mail can click in Mail, including on mailgate's"
                 " confirmation dialogs; keep Mail out of what such tools may control"))
    settings = Path.home() / ".claude/settings.json"
    if settings.exists() and '"apple-mail@' in settings.read_text(errors="ignore"):
        rows.append(("warn", "other mail tools",
                     "Claude Code still has the apple-mail plugin, which ignores the policy"))
    if codex.exists():
        text = codex_text
        if "apple-mail@" in text:
            rows.append(("warn", "other mail tools", "Codex still has the apple-mail plugin, which ignores the policy"))
        rows.append(("ok" if "[mcp_servers.mailgate]" in text else "warn", "Codex",
                     "mailgate is registered" if "[mcp_servers.mailgate]" in text else "mailgate is not registered"))
    rows.append(("ok" if scope else "warn", "Claude Code",
                 f"mailgate is registered ({scope})" if scope else "mailgate is not registered for this folder"))
    rows += desktop_app_rows()
    return rows


def cmd_doctor(args) -> int:
    rows = doctor_report(Path(args.policy))
    marks = {"ok": "ok  ", "warn": "note", "fail": "FAIL"}
    for state, check, detail in rows:
        print(f"[{marks[state]}] {check}: {detail}")
    return 1 if any(state == "fail" for state, _, _ in rows) else 0


# install --------------------------------------------------------------------------------------------------------
def codex_block(command: list[str], profile: str | None) -> str:
    args = command[1:] + (["--profile", profile] if profile else [])
    lines = ["[mcp_servers.mailgate]", f"command = {json.dumps(command[0])}"]
    if args:
        lines.append(f"args = {json.dumps(args)}")
    lines.append("startup_timeout_sec = 30")
    return "\n".join(lines) + "\n"


def cmd_install(args) -> int:
    command = server_command()
    full = command + (["--profile", args.profile] if args.profile else [])
    if args.client == "claude-code":
        cmd = ["claude", "mcp", "add", "--scope", args.scope, "mailgate", "--", *full]
        print("Runs:", " ".join(cmd))
        if args.dry_run:
            return 0
        return subprocess.run(cmd).returncode
    if args.client == "codex":
        path = Path(args.config) if args.config else _codex_config()
        text = path.read_text() if path.exists() else ""
        if "[mcp_servers.mailgate]" in text:
            print(f"{path} already registers mailgate; edit or remove that block to change it.")
            return 0
        block = codex_block(command, args.profile)
        print(f"Adds to {path}:\n\n{block}")
        if args.dry_run:
            return 0
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(("\n" if text and not text.endswith("\n\n") else "") + block)
        return 0
    if args.client == "claude-desktop":
        from .settings import desktop_extension_dir

        if desktop_extension_dir(_desktop_extensions()) is not None:
            print("mailgate is already installed as an extension in the Claude desktop app, so the config file"
                  " needs no entry. Remove the extension first to use the config file instead (with both, the app"
                  " runs two mailgate servers).")
            return 0
        path = Path(args.config) if args.config else _desktop_config()
        try:
            data = json.loads(path.read_text()) if path.exists() else {}
        except (OSError, ValueError) as exc:
            print(f"{path} cannot be read as JSON ({exc}); fix or move it, then run this again.")
            return 1
        if not isinstance(data, dict):
            print(f"{path} does not hold a JSON object; fix or move it, then run this again.")
            return 1
        if not isinstance(data.get("mcpServers"), dict):
            data["mcpServers"] = {}
        servers = data["mcpServers"]
        if "mailgate" in servers and not args.replace:
            print(f"{path} already registers mailgate; pass --replace to overwrite it.")
            return 0
        servers["mailgate"] = {"command": full[0], "args": full[1:]}
        print(f"Sets mcpServers.mailgate in {path} to {json.dumps(servers['mailgate'])}")
        if args.dry_run:
            return 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n")
        print("Restart the Claude app to load it. Then give Full Disk Access to the program macOS checks for it"
              " ('mailgate access' names it and opens the pane). The first time an agent uses mailgate, macOS asks"
              " whether that program may control Mail: answer Allow.")
        return 0
    return 1


# log and undo ---------------------------------------------------------------------------------------------------
def cmd_log(args) -> int:
    path = STATE_DIR / "audit.jsonl"
    if not path.exists():
        print("No calls logged yet.")
        return 0
    for line in path.read_text(encoding="utf-8").splitlines()[-args.n:]:
        e = json.loads(line)
        extra = e.get("reason") or (f"{e['count']} result(s)" if e.get("count") is not None else "")
        print(f"{e['time_utc']}  {e.get('profile') or 'default':10}  {e['tool']:22} {e['decision']:8} {extra}")
    return 0


def cmd_undo(args) -> int:
    from .scriptmail import default_backend

    backend = default_backend()
    done = failed = 0
    for change in journal.changes():
        if done >= args.last:
            break
        if change.get("outcome") not in ("done", "moved") or change.get("undone"):
            continue
        before = change.get("before") or {}
        account, row = change.get("account"), change.get("row")
        if change["action"] == "mark":
            read = before.get("read") if change.get("read") is not None else None
            flagged = before.get("flagged") if change.get("flagged") is not None else None
            print(f"Putting back read={read} flagged={flagged} on message {row} in {account}")
            put_back = partial(backend.mark, account, row, read, flagged,
                               mailbox=(before.get("mailboxes") or [None])[0])
        elif change["action"] == "move":
            target_row = change.get("new_row") or row
            print(f"Moving message {target_row} in {account} back from {change['target']} to {change['source']}")
            put_back = partial(backend.move, account, target_row, change["target"], change["source"])
        else:
            continue
        done += 1
        if args.dry_run:
            continue
        try:
            put_back()
        except MailError as exc:
            failed += 1
            print(f"  not put back: {exc}")
            continue
        journal.after(change["change"], "undone", None, undone=True)
    if done == 0:
        print("Nothing to undo: only marks and completed moves can be put back.")
    elif failed:
        print(f"{failed} of {done} change(s) could not be put back; the others were.")
    return 1 if failed else 0


def access_programs() -> list[tuple[str, str]]:
    """(who it is for, what to switch on in Full Disk Access) for the agent apps on this Mac."""
    from .settings import desktop_extension_dir, desktop_interpreter

    out = []
    interpreter = desktop_interpreter(extensions=_desktop_extensions())
    if interpreter:
        out.append(("the Claude desktop app", f"{Path(interpreter).name}  ({interpreter})"))
    elif desktop_extension_dir(_desktop_extensions()) is not None:
        out.append(("the Claude desktop app", "the Python interpreter of the mailgate extension, which does not exist"
                    " yet: open the Claude app once so it finishes installing the extension, then run"
                    " 'mailgate access' again"))
    elif _desktop_config().exists():
        out.append(("the Claude desktop app", "the Python interpreter that runs mailgate; run"
                    " 'mailgate install claude-desktop' first, then 'mailgate access' again names it"))
    terminal = {"WarpTerminal": "Warp", "Apple_Terminal": "Terminal", "iTerm.app": "iTerm"}.get(
        os.environ.get("TERM_PROGRAM", ""), "the terminal app you run them in")
    out.append(("Claude Code and Codex", terminal))
    return out


def cmd_access(args) -> int:
    print("mailgate reads Mail's own index of messages, which macOS protects: the program that runs mailgate needs")
    print("Full Disk Access. In System Settings, Privacy & Security, Full Disk Access, switch on:")
    for who, what in access_programs():
        print(f"  for {who}: {what}")
    print("Use the + button if an item is not in the list. Without it, mailgate falls back to Mail's scripting,")
    print("which is slow on large mailboxes and searches only recent mail.")
    if not args.no_open:
        subprocess.run(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"],
                       check=False)
    return 0


def cmd_settings(args) -> int:
    import time

    from .settings import SettingsApp, serve

    app = SettingsApp(Path(args.policy), lambda: run_script("accounts.js"),
                      lambda name: [str(p) for p in run_script("mailboxes.js", name)])
    server, url = serve(app, open_browser=not args.no_browser)
    print("The settings page is open in your browser. If it did not open, visit this address on this Mac:")
    print(f"  {url}")
    print("Close this window or press Control-C when you are done.", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mailgate", description="Policy-limited access to Apple Mail for AI agents")
    parser.add_argument("--policy", default=str(Path(os.environ.get("MAILGATE_POLICY", default_path()))))
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup", help="choose what agents may do in each account and write the policy")
    p.add_argument("--account", action="append", metavar="NAME=PRESET", help=f"presets: {', '.join(PRESET_LABELS)}")
    p.add_argument("--save-folder", default=str(Path.home() / "Downloads" / "mailgate"))
    p.add_argument("--yes", action="store_true", help="do not ask; accounts not given stay hidden")
    p.set_defaults(fn=cmd_setup)

    p = sub.add_parser("policy", help="show or check the policy")
    p.add_argument("action", choices=["show", "check", "pin"])
    p.set_defaults(fn=cmd_policy)

    p = sub.add_parser("doctor", help="check Mail, permissions, the policy and the clients")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("install", help="register the server in an agent client")
    p.add_argument("client", choices=["claude-code", "codex", "claude-desktop"])
    p.add_argument("--profile")
    p.add_argument("--scope", default="user", choices=["user", "local", "project"], help="claude-code only")
    p.add_argument("--config", help="config file to edit (codex, claude-desktop)")
    p.add_argument("--replace", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="print what would change and change nothing")
    p.set_defaults(fn=cmd_install)

    p = sub.add_parser("access", help="say which programs need Full Disk Access and open that settings pane")
    p.add_argument("--no-open", action="store_true", help="only print, do not open System Settings")
    p.set_defaults(fn=cmd_access)

    p = sub.add_parser("settings", help="open the settings page in the browser")
    p.add_argument("--no-browser", action="store_true", help="print the address instead of opening it")
    p.set_defaults(fn=cmd_settings)

    p = sub.add_parser("log", help="show the last calls")
    p.add_argument("-n", type=int, default=30)
    p.set_defaults(fn=cmd_log)

    p = sub.add_parser("undo", help="put back the last marks and moves")
    p.add_argument("--last", type=int, default=1)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_undo)

    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except PolicyError as exc:
        print(f"The policy cannot be used: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
