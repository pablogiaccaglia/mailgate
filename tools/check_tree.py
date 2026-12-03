#!/usr/bin/env python3
"""Refuse a push when the tracked or staged files hold anything that must stay private.

The check looks at every file git would publish (tracked plus staged) and fails on:
  - tokens and private keys,
  - mail files (.eml, .emlx, .mbox) and files larger than 2 MB,
  - email addresses outside the reserved example domains,
  - the names and addresses of the Mail accounts configured on this Mac, read from Mail at run time,
  - the absolute path of the user's home folder.

Run it from the repository root: `uv run python tools/check_tree.py`. Exit code 0 means clean.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIL_FILES = {".eml", ".emlx", ".mbox"}
PATTERNS = {
    "JSON Web Token": re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "bearer token": re.compile(r"Bearer\s+[A-Za-z0-9._-]{40,}"),
    "GitHub token": re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    "API key": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# RFC 2606 reserved domains, plus addresses that git tooling writes on purpose.
EMAIL_DOMAINS_ALLOWED = ("example.com", "example.org", "example.net", "example.invalid", "anthropic.com")
# Files allowed to mention the patterns as examples.
ALLOW = {"tools/check_tree.py"}
# The copyright line and the plugin manifests' author fields name the author on purpose.
NAME_ALLOWED_IN = {"LICENSE", ".claude-plugin/plugin.json", ".claude-plugin/marketplace.json",
                   "extension/manifest.json"}



def png_text(data: bytes) -> str:
    """The text a PNG file carries (its tEXt, zTXt and iTXt chunks). Pixel data read as text matches the address
    pattern by chance, and what the pixels show cannot be checked here, so a screenshot must be made from example
    data."""
    import struct
    import zlib

    out, pos = [], 8
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"tEXt":
            out.append(body.decode("latin-1"))
        elif kind == b"zTXt" and b"\0" in body:
            try:
                out.append(zlib.decompress(body.split(b"\0", 1)[1][1:]).decode("latin-1"))
            except zlib.error:
                out.append(body.decode("latin-1"))
        elif kind == b"iTXt":
            out.append(body.decode("utf-8", "ignore"))
        pos += 12 + length
    return "\n".join(out)

def published_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [ROOT / line for line in out.splitlines() if line]


def mail_identities() -> set[str] | None:
    """Names and addresses of every Mail account on this Mac, or None when Mail cannot be asked."""
    # Mail returns references for list items; reading them by index turns them into plain text.
    script = (
        'tell application "Mail"\n'
        "set out to {}\n"
        "repeat with i from 1 to (count of accounts)\n"
        "set end of out to (name of account i)\n"
        "set addrs to (email addresses of account i)\n"
        "repeat with j from 1 to (count of addrs)\n"
        "set end of out to (item j of addrs)\n"
        "end repeat\n"
        "end repeat\n"
        "end tell\n"
        "set AppleScript's text item delimiters to linefeed\n"
        "return out as text"
    )
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    return {line.strip() for line in res.stdout.splitlines() if len(line.strip()) >= 4}


def user_full_name() -> str:
    try:
        res = subprocess.run(["id", "-F"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout.strip()


def main() -> int:
    problems: list[str] = []
    identities = mail_identities()
    private = set(identities or set())
    home = str(Path.home())
    full_name = user_full_name()
    files = published_files()
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if not path.is_file():
            continue
        if path.suffix.lower() in MAIL_FILES:
            problems.append(f"{rel}: mail file")
            continue
        if path.stat().st_size > 2_000_000:
            problems.append(f"{rel}: larger than 2 MB")
            continue
        if rel in ALLOW:
            continue
        try:
            if path.suffix.lower() == ".png":
                if not rel.startswith("docs/images/"):
                    problems.append(f"{rel}: images belong in docs/images/")
                    continue
                text = png_text(path.read_bytes())
            else:
                text = path.read_text(errors="ignore")
        except OSError:
            continue
        for name, pattern in PATTERNS.items():
            if pattern.search(text):
                problems.append(f"{rel}: contains a {name}")
        for match in EMAIL.findall(text):
            domain = match.rsplit("@", 1)[1].lower()
            if not any(domain == d or domain.endswith("." + d) for d in EMAIL_DOMAINS_ALLOWED):
                problems.append(f"{rel}: contains an email address outside the example domains")
                break
        for value in private:
            if value in text:
                problems.append(f"{rel}: contains the name or address of a Mail account on this Mac")
                break
        if home in text:
            problems.append(f"{rel}: contains the absolute path of the home folder")
        if full_name and " " in full_name and full_name in text and rel not in NAME_ALLOWED_IN:
            problems.append(f"{rel}: contains the user's full name")
    if identities is None:
        print("warning: Mail could not be asked for its accounts, so account names were not checked")
    if problems:
        print("tree check FAILED:")
        for p in problems:
            print("  " + p)
        return 1
    print(f"tree check passed ({len(files)} files, {len(private)} Mail account identities checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
