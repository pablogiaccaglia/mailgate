import os
import subprocess
import sys

import pytest

from mailgate import disclaim, server


def test_wanted_only_on_request_on_macos_and_once():
    assert disclaim.wanted({"MAILGATE_DISCLAIM": "1"}, "darwin")
    assert not disclaim.wanted({}, "darwin")
    assert not disclaim.wanted({"MAILGATE_DISCLAIM": "0"}, "darwin")
    assert not disclaim.wanted({"MAILGATE_DISCLAIM": "1"}, "linux")
    # the replaced process carries the mark, so it never restarts again
    assert not disclaim.wanted({"MAILGATE_DISCLAIM": "1", "MAILGATE_DISCLAIMED": "1"}, "darwin")


CHILD = """
import ctypes, os, sys
libc = ctypes.CDLL(None)
f = libc.responsibility_get_pid_responsible_for_pid
f.argtypes, f.restype = [ctypes.c_int], ctypes.c_int
ok = f(os.getpid()) == os.getpid() and os.environ.get("MAILGATE_DISCLAIMED") == "1"
ok = ok and os.getpid() == int(sys.argv[1])
sys.exit(7 if ok else 1)
"""

PARENT = """
import ctypes, os, sys
from mailgate.disclaim import exec_disclaimed
f = ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid
f.argtypes, f.restype = [ctypes.c_int], ctypes.c_int
if f(os.getpid()) == os.getpid():
    sys.exit(2)  # already responsible for itself: the test would prove nothing
exec_disclaimed([sys.executable, "-c", sys.argv[1], str(os.getpid())], {**os.environ, "MAILGATE_DISCLAIMED": "1"})
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="the disclaimed start exists only on macOS")
def test_exec_disclaimed_replaces_the_process_and_macos_holds_it_responsible():
    # The parent of this test is responsible for the test process; after the exec, the same process (same id) is
    # responsible for itself, which is what makes macOS check mailgate's own Python.
    res = subprocess.run([sys.executable, "-c", PARENT, CHILD], env={**os.environ, "PYTHONPATH": "src"},
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 7, res.stderr


def test_restart_carries_on_here_when_the_exec_fails(monkeypatch, capsys):
    monkeypatch.setattr(disclaim, "wanted", lambda: True)

    def broken(argv, env):
        raise OSError(1, "refused")

    monkeypatch.setattr(disclaim, "exec_disclaimed", broken)
    assert disclaim.restart_disclaimed() is None
    assert "continuing" in capsys.readouterr().err


def test_restart_replays_the_interpreter_command_line(monkeypatch):
    seen = {}
    monkeypatch.setattr(disclaim, "wanted", lambda: True)
    monkeypatch.setattr(sys, "orig_argv", ["python", "/ext/.venv/bin/mailgate-mcp", "--profile", "work"])
    monkeypatch.setattr(disclaim, "exec_disclaimed", lambda argv, env: seen.update(argv=argv, env=env))
    disclaim.restart_disclaimed()
    assert seen["argv"] == [sys.executable, "/ext/.venv/bin/mailgate-mcp", "--profile", "work"]
    assert seen["env"]["MAILGATE_DISCLAIMED"] == "1"


def test_server_main_asks_for_the_restart_before_serving(monkeypatch, tmp_path):
    order = []
    monkeypatch.setattr(disclaim, "restart_disclaimed", lambda: order.append("restart"))

    class Fake:
        def run(self):
            order.append("serve")

    monkeypatch.setattr(server, "build_server", lambda runtime: Fake())
    server.main(["--policy", str(tmp_path / "policy.json")])
    assert order == ["restart", "serve"]
