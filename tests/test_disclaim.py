import sys

import pytest

from mailgate import disclaim, server


def test_wanted_only_on_request_on_macos_and_once():
    assert disclaim.wanted({"MAILGATE_DISCLAIM": "1"}, "darwin")
    assert not disclaim.wanted({}, "darwin")
    assert not disclaim.wanted({"MAILGATE_DISCLAIM": "0"}, "darwin")
    assert not disclaim.wanted({"MAILGATE_DISCLAIM": "1"}, "linux")
    # the restarted copy carries the mark, so it never restarts again
    assert not disclaim.wanted({"MAILGATE_DISCLAIM": "1", "MAILGATE_DISCLAIMED": "1"}, "darwin")


@pytest.mark.skipif(sys.platform != "darwin", reason="the disclaimed start exists only on macOS")
def test_run_disclaimed_returns_the_child_exit_code_and_marks_it(monkeypatch):
    monkeypatch.delenv("MAILGATE_DISCLAIMED", raising=False)
    child = "import os, sys; sys.exit(7 if os.environ.get('MAILGATE_DISCLAIMED') == '1' else 1)"
    code = disclaim.run_disclaimed([sys.executable, "-c", child])
    assert code == 7


def test_restart_falls_back_to_this_process_when_the_spawn_fails(monkeypatch, capsys):
    monkeypatch.setattr(disclaim, "wanted", lambda: True)

    def broken(argv):
        raise OSError(1, "refused")

    monkeypatch.setattr(disclaim, "run_disclaimed", broken)
    assert disclaim.restart_disclaimed([]) is None
    assert "continuing" in capsys.readouterr().err


def test_server_main_serves_from_the_restarted_copy(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(disclaim, "wanted", lambda: True)
    monkeypatch.setattr(disclaim, "run_disclaimed", lambda argv: seen.setdefault("argv", argv) and 3)
    monkeypatch.setattr(server, "build_server", lambda runtime: pytest.fail("served in the first process"))
    with pytest.raises(SystemExit) as exit_:
        server.main(["--policy", str(tmp_path / "policy.json")])
    assert exit_.value.code == 3
    assert seen["argv"][1:4] == ["-m", "mailgate.server", "--policy"]


def test_server_main_serves_here_without_the_request(monkeypatch, tmp_path):
    monkeypatch.delenv("MAILGATE_DISCLAIM", raising=False)
    started = []

    class Fake:
        def run(self):
            started.append(True)

    monkeypatch.setattr(server, "build_server", lambda runtime: Fake())
    server.main(["--policy", str(tmp_path / "policy.json")])
    assert started == [True]
