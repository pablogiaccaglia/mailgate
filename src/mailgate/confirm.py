"""Ask the person, outside the agent, before an action that cannot be taken back.

The dialog is shown by Mail, in front of other windows, with the details of the action. Only a click on the
confirming button counts as yes; Cancel, closing the dialog, an error or no answer within the time limit count
as no. The dialog runs outside the script lock, so other mailgate calls are not held up while it waits.
"""

from __future__ import annotations

import json
import subprocess

from .scripts import SCRIPT_DIR

DIALOG_SECONDS = 120


def ask(title: str, text: str, confirm_label: str, seconds: int = DIALOG_SECONDS) -> str:
    """Show the dialog and return "confirm", "cancel" or "timeout" (any failure counts as "cancel")."""
    if len(text) > 1800:
        # Never cut silently: the header lines (sender, recipients) come first, so only the body end is lost.
        text = text[:1700] + "\n[…shortened for this dialog]"
    cmd = ["osascript", str(SCRIPT_DIR / "confirm.applescript"), title, text, confirm_label, str(seconds)]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds + 15)
        choice = json.loads(res.stdout).get("choice") if res.returncode == 0 else "cancel"
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, AttributeError):
        choice = "cancel"
    return choice if choice in ("confirm", "cancel", "timeout") else "cancel"
