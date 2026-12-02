"""Run the fixed scripts in ``src/mailgate/scripts/`` against Mail.

Every script is a file shipped with mailgate; values reach it only as arguments, never as script text, so a
subject line or an address cannot become code. Mail answers script requests one at a time and keeps working on a
request after the caller gives up, so mailgate runs one script at a time across all its processes (a file lock)
and every script is bounded to one message or a small range.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
from pathlib import Path

from .backend import MailError

SCRIPT_DIR = Path(__file__).parent / "scripts"
STATE_DIR = Path(os.environ.get("MAILGATE_STATE_DIR", Path.home() / ".local" / "state" / "mailgate"))

ERRORS = {
    "-1743": "macOS does not allow this program to control Mail; allow it in System Settings, Privacy & Security, "
    "Automation",
    "-1728": "Mail has no such object (the account, mailbox or message is not there)",
    "-1712": "Mail did not answer in time",
    "-600": "Mail is not running",
}


def run_script(name: str, *args: str, timeout: float = 30.0, writes_account: str | None = None):
    """Run one script with ``args`` and return its decoded JSON output. Raises ``MailError``.

    A script that changes Mail names the account it changes in ``writes_account``. When the environment variable
    ``MAILGATE_ONLY_WRITE_ACCOUNT`` is set (the live write tests set it), a change to any other account is refused
    here, below the policy, as a second guard while the write code is new.
    """
    only = os.environ.get("MAILGATE_ONLY_WRITE_ACCOUNT")
    if writes_account is not None and only and writes_account != only:
        raise MailError(f"changes are limited to the account {only!r} in this run (MAILGATE_ONLY_WRITE_ACCOUNT)")
    path = SCRIPT_DIR / name
    if path.parent != SCRIPT_DIR or not path.is_file():
        raise MailError(f"unknown script {name!r}")
    cmd = ["osascript"]
    if path.suffix == ".js":
        cmd += ["-l", "JavaScript"]
    cmd += [str(path), *[str(a) for a in args]]
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / "scripts.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise MailError(
                f"Mail did not answer within {timeout:.0f} s; it may still be busy with the request"
            ) from None
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    if res.returncode != 0:
        raise MailError(explain(res.stderr))
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError:
        raise MailError("Mail's answer could not be read") from None


def explain(stderr: str) -> str:
    """A short, safe reason for a failed script: the error code meaning, without paths or Mail's wording."""
    codes = re.findall(r"\((-\d+)\)", stderr)
    for code in codes:
        if code in ERRORS:
            return ERRORS[code]
    return f"Mail reported an error{' (' + codes[-1] + ')' if codes else ''}"
