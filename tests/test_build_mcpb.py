import importlib.util
import json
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
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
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
