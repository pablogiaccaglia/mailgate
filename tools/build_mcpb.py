#!/usr/bin/env python3
"""Build the Claude desktop app extension: `uv run python tools/build_mcpb.py [--out DIR]`.

The bundle is a zip named mailgate-<version>.mcpb. It holds only the files listed in `bundle_entries`, never what a
walk of the checkout would find, so no local file can end up in it. Entry names are sorted and carry a fixed
timestamp, so building twice gives the same bytes.
"""

from __future__ import annotations

import argparse
import json
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON_VERSION = "3.12\n"
# `uv sync` in the extension folder installs the default dependency groups; the bundle needs only the runtime ones.
UV_BLOCK = "\n[tool.uv]\ndefault-groups = []\n"
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def bundle_entries(root: Path) -> dict[str, bytes]:
    """Entry name to content for every file of the bundle, built from `root`."""
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(pyproject)
    if "uv" in parsed.get("tool", {}):
        raise SystemExit("pyproject.toml already has a [tool.uv] table; merge default-groups into it by hand")
    manifest = json.loads((root / "extension/manifest.json").read_text(encoding="utf-8"))
    manifest["version"] = parsed["project"]["version"]
    entries = {
        "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode(),
        "pyproject.toml": (pyproject.rstrip("\n") + "\n" + UV_BLOCK).encode(),
        "uv.lock": (root / "uv.lock").read_bytes(),
        "LICENSE": (root / "LICENSE").read_bytes(),
        "README.md": (root / "README.md").read_bytes(),
        ".python-version": PYTHON_VERSION.encode(),
    }
    package = root / "src/mailgate"
    for path in sorted(package.rglob("*")):
        if path.is_file() and path.suffix != ".pyc" and "__pycache__" not in path.parts:
            entries[path.relative_to(root).as_posix()] = path.read_bytes()
    return entries


def build(out_dir: Path, root: Path = ROOT) -> Path:
    entries = bundle_entries(root)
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
    args = parser.parse_args()
    target = build(args.out)
    with zipfile.ZipFile(target) as bundle:
        count = len(bundle.namelist())
    print(f"{target} ({count} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
