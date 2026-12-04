#!/usr/bin/env python3
"""Build the Claude desktop app extension: `uv run python tools/build_mcpb.py [--out DIR] [--rev REV]`.

The bundle is a zip named mailgate-<version>.mcpb. Every file in it is read from a git commit (HEAD unless `--rev`
names another), never from the working tree, so uncommitted edits and untracked or ignored files cannot end up in it:
the files listed in `bundle_entries` plus the files git tracks under src/mailgate. Entry names are sorted and carry a
fixed timestamp, so building the same commit twice with the same Python gives the same bytes.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON_VERSION = "3.12\n"
# `uv sync` in the extension folder installs the default dependency groups; the bundle needs only the runtime ones.
UV_BLOCK = "\n[tool.uv]\ndefault-groups = []\n"
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout


def bundle_entries(root: Path, rev: str = "HEAD") -> dict[str, bytes]:
    """Entry name to content for every file of the bundle, read from commit `rev` of the repository at `root`."""
    rev = _git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}").decode().strip()

    def show(path: str) -> bytes:
        return _git(root, "show", f"{rev}:{path}")

    pyproject = show("pyproject.toml").decode("utf-8")
    parsed = tomllib.loads(pyproject)
    if "uv" in parsed.get("tool", {}):
        raise SystemExit("pyproject.toml already has a [tool.uv] table; merge default-groups into it by hand")
    manifest = json.loads(show("extension/manifest.json"))
    manifest["version"] = parsed["project"]["version"]
    entries = {
        "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode(),
        "pyproject.toml": (pyproject.rstrip("\n") + "\n" + UV_BLOCK).encode(),
        "uv.lock": show("uv.lock"),
        "LICENSE": show("LICENSE"),
        "README.md": show("README.md"),
        ".python-version": PYTHON_VERSION.encode(),
    }
    tracked = _git(root, "ls-tree", "-r", "-z", "--name-only", rev, "--", "src/mailgate").decode("utf-8")
    for name in sorted(n for n in tracked.split("\0") if n):
        entries[name] = show(name)
    return entries


def build(out_dir: Path, root: Path = ROOT, rev: str = "HEAD") -> Path:
    entries = bundle_entries(root, rev)
    version = json.loads(entries["manifest.json"])["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"mailgate-{version}.mcpb"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            bundle.writestr(info, entries[name])
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the mailgate extension for the Claude desktop app")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--rev", default="HEAD", help="git commit to build from (default HEAD)")
    args = parser.parse_args()
    target = build(args.out, rev=args.rev)
    with zipfile.ZipFile(target) as bundle:
        count = len(bundle.namelist())
    print(f"{target} ({count} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
