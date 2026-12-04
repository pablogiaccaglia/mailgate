import importlib.util
import json
import subprocess
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("build_mcpb", ROOT / "tools/build_mcpb.py")
build_mcpb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_mcpb)

TOP = {"manifest.json", "pyproject.toml", "uv.lock", "LICENSE", "README.md", ".python-version"}


def test_bundle_holds_only_the_allow_list(tmp_path):
    path = build_mcpb.build(tmp_path)
    with zipfile.ZipFile(path) as bundle:
        names = bundle.namelist()
    assert names == sorted(names)
    assert TOP <= set(names)
    assert all(n in TOP or n.startswith("src/mailgate/") for n in names)
    assert any(n == "src/mailgate/server.py" for n in names)
    for bad in ("program/", "tests/", ".venv", "__pycache__", ".pyc"):
        assert not any(bad in n for n in names)


def test_manifest_and_pyproject_in_the_bundle(tmp_path):
    path = build_mcpb.build(tmp_path)
    # the bundle comes from the last commit, so the version does too
    committed = subprocess.run(["git", "-C", str(ROOT), "show", "HEAD:pyproject.toml"], check=True,
                               capture_output=True, text=True).stdout
    version = tomllib.loads(committed)["project"]["version"]
    assert path.name == f"mailgate-{version}.mcpb"
    with zipfile.ZipFile(path) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
        pyproject = tomllib.loads(bundle.read("pyproject.toml").decode())
        assert bundle.read(".python-version") == b"3.12\n"
    assert manifest["version"] == version
    assert manifest["server"]["type"] == "uv"
    assert manifest["server"]["mcp_config"]["env"]["MAILGATE_DISCLAIM"] == "1"
    assert pyproject["tool"]["uv"]["default-groups"] == []


def test_building_twice_gives_identical_bytes(tmp_path):
    first = build_mcpb.build(tmp_path / "a").read_bytes()
    second = build_mcpb.build(tmp_path / "b").read_bytes()
    assert first == second


def _repo(tmp_path):
    """A small git repository holding the files the bundle reads, committed once."""
    import shutil
    import subprocess

    repo = tmp_path / "repo"
    for name in ("pyproject.toml", "uv.lock", "LICENSE", "README.md", "extension/manifest.json",
                 "src/mailgate/__init__.py", "src/mailgate/server.py"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, repo / name)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "c"], check=True)
    return repo


def test_bundle_reads_the_commit_not_the_working_tree(tmp_path):
    repo = _repo(tmp_path)
    committed = (repo / "src/mailgate/server.py").read_bytes()
    (repo / "src/mailgate/server.py").write_text("uncommitted edit\n")
    (repo / "src/mailgate/.DS_Store").write_bytes(b"x")
    (repo / "src/mailgate/scratch.py").write_text("print('local')\n")
    entries = build_mcpb.bundle_entries(repo)
    assert entries["src/mailgate/server.py"] == committed
    assert "src/mailgate/.DS_Store" not in entries and "src/mailgate/scratch.py" not in entries
    assert sorted(n for n in entries if n.startswith("src/")) == ["src/mailgate/__init__.py", "src/mailgate/server.py"]


def test_bundle_refuses_a_revision_that_is_not_a_commit(tmp_path):
    import pytest

    repo = _repo(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        build_mcpb.bundle_entries(repo, "no-such-rev")
    tree = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"], check=True, capture_output=True,
                          text=True).stdout.strip()
    with pytest.raises(subprocess.CalledProcessError):
        build_mcpb.bundle_entries(repo, tree)
