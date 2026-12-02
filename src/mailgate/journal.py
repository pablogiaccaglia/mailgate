"""A record of every change, written before the change runs, so it can be checked and undone.

Each change adds a ``before`` line (the message's state: mailboxes, read and flagged) that is flushed and synced to
disk before the script runs, and an ``after`` line with what the index shows once the change is done. A crash
therefore leaves a ``before`` without an ``after``, never a change without a record. ``mailgate undo`` reads the
journal from the end and reverses marks and moves; drafts and sends are only logged.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from pathlib import Path

from . import scripts


def journal_path() -> Path:
    return scripts.STATE_DIR / "journal.jsonl"


def _append(entry: dict) -> None:
    path = journal_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"time_utc": datetime.now().astimezone().isoformat(timespec="seconds"), **entry},
                      ensure_ascii=False)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def before(action: str, profile: str | None, state: dict, **details) -> str:
    """Record the state before a change and return the change's id."""
    change = uuid.uuid4().hex[:12]
    _append({"change": change, "phase": "before", "action": action, "profile": profile, "state": state, **details})
    return change


def after(change: str, outcome: str, state: dict | None = None, **details) -> None:
    _append({"change": change, "phase": "after", "outcome": outcome, "state": state, **details})


def entries() -> list[dict]:
    path = journal_path()
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def changes() -> list[dict]:
    """One record per change, newest first: the ``before`` line merged with its ``after`` line, if any."""
    merged: dict[str, dict] = {}
    order: list[str] = []
    for e in entries():
        key = e.get("change")
        if key is None:
            continue
        if key not in merged:
            merged[key] = {}
            order.append(key)
        if e.get("phase") == "before":
            merged[key].update({k: v for k, v in e.items() if k != "phase"})
            merged[key]["before"] = e.get("state")
        else:
            merged[key]["after"] = e.get("state")
            merged[key]["outcome"] = e.get("outcome")
            merged[key].update({k: v for k, v in e.items() if k not in ("phase", "state", "outcome", "time_utc")})
    return [merged[k] for k in reversed(order)]
