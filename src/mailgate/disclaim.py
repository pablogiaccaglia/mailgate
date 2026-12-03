"""Start the server again as a process that macOS holds responsible for itself.

macOS checks Full Disk Access, and the consent to control Mail, against the process it holds responsible for a
request, which is usually the app that started the chain of processes. The Claude desktop app starts a ``.mcpb``
extension of type ``uv`` as ``uv run ... mailgate-mcp`` through a helper that disclaims responsibility, so macOS holds
``uv`` responsible and the grant the owner gave to mailgate's Python does not apply. A grant on ``uv`` would cover every
``uv`` extension in the app, and its path changes whenever ``uv`` is updated.

When the extension's manifest sets ``MAILGATE_DISCLAIM=1``, the server therefore starts itself again with
responsibility disclaimed (``responsibility_spawnattrs_setdisclaim``, the call the Claude app's own helper and Chrome
use), so that macOS checks mailgate's own Python. The first process only waits for the second and passes signals on;
the second inherits the standard streams and serves the client.
"""

from __future__ import annotations

import ctypes
import os
import signal
import sys

REQUEST = "MAILGATE_DISCLAIM"
DONE = "MAILGATE_DISCLAIMED"


def wanted(environ=None, platform: str | None = None) -> bool:
    """True when the manifest asked for a disclaimed start and this process is not already the restarted one."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    return platform == "darwin" and environ.get(REQUEST) == "1" and environ.get(DONE) != "1"


def spawn_disclaimed(argv: list[str], env: dict[str, str]) -> int:
    """Start ``argv`` (``argv[0]`` an absolute path) with responsibility disclaimed and return its process id."""
    libc = ctypes.CDLL(None, use_errno=True)
    setdisclaim = libc.responsibility_spawnattrs_setdisclaim  # AttributeError where macOS lacks the call
    setdisclaim.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libc.posix_spawn.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_char_p)]
    attr = ctypes.c_void_p()  # posix_spawnattr_t is a pointer on macOS
    rc = libc.posix_spawnattr_init(ctypes.byref(attr))
    if rc:
        raise OSError(rc, os.strerror(rc))
    try:
        rc = setdisclaim(ctypes.byref(attr), 1)
        if rc:
            raise OSError(rc, os.strerror(rc))
        args = [os.fsencode(a) for a in argv]
        c_argv = (ctypes.c_char_p * (len(args) + 1))(*args, None)
        pairs = [os.fsencode(f"{k}={v}") for k, v in env.items()]
        c_env = (ctypes.c_char_p * (len(pairs) + 1))(*pairs, None)
        pid = ctypes.c_int()
        rc = libc.posix_spawn(ctypes.byref(pid), args[0], None, ctypes.byref(attr), c_argv, c_env)
        if rc:
            raise OSError(rc, os.strerror(rc))
        return pid.value
    finally:
        libc.posix_spawnattr_destroy(ctypes.byref(attr))


def run_disclaimed(argv: list[str]) -> int:
    """Run ``argv`` disclaimed, pass SIGTERM, SIGINT and SIGHUP on to it, and return its exit code."""
    pid = spawn_disclaimed(argv, {**os.environ, DONE: "1"})

    def forward(signum, _frame):
        try:
            os.kill(pid, signum)
        except ProcessLookupError:
            pass

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, forward)
    _, status = os.waitpid(pid, 0)
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return os.waitstatus_to_exitcode(status)


def restart_disclaimed(server_args: list[str]) -> int | None:
    """Serve from a disclaimed copy of this server when the manifest asks for it. Returns the copy's exit code, or
    None when no restart is wanted or the restart failed; the caller then serves in this process, where macOS checks
    the program that started it."""
    if not wanted():
        return None
    try:
        return run_disclaimed([sys.executable, "-m", "mailgate.server", *server_args])
    except (AttributeError, OSError) as exc:
        print(f"mailgate: could not restart with its own macOS permissions ({exc}); continuing", file=sys.stderr)
        return None
