"""Replace the server process with one that macOS holds responsible for itself.

macOS checks Full Disk Access, and the consent to control Mail, against the process it holds responsible for a
request, which is usually the app that started the chain of processes. The Claude desktop app starts a ``.mcpb``
extension of type ``uv`` as ``uv run ... mailgate-mcp`` through a helper that disclaims responsibility, so macOS holds
``uv`` responsible and the grant the owner gave to mailgate's Python does not apply. A grant on ``uv`` would apply to
every ``uv`` extension in the app without any further step, and its path changes whenever ``uv`` is updated.

When the extension's manifest sets ``MAILGATE_DISCLAIM=1``, the server therefore executes itself again in place
(``POSIX_SPAWN_SETEXEC``) with responsibility disclaimed (``responsibility_spawnattrs_setdisclaim``, the call the
Claude app's own helper uses). The process keeps its id, its parent and its standard streams, and from then on macOS
checks mailgate's own Python. If the call fails, the server stays closed: it offers only ``mail_policy``, which states
the problem, and never talks to Mail from a process macOS would hold ``uv`` responsible for, so no consent prompt for
``uv`` appears.
"""

from __future__ import annotations

import ctypes
import os
import sys

REQUEST = "MAILGATE_DISCLAIM"
DONE = "MAILGATE_DISCLAIMED"
POSIX_SPAWN_SETEXEC = 0x0040  # <spawn.h> on macOS


def wanted(environ=None, platform: str | None = None) -> bool:
    """True when the manifest asked for a disclaimed start and this process has not been replaced yet."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    return platform == "darwin" and environ.get(REQUEST) == "1" and environ.get(DONE) != "1"


def exec_disclaimed(argv: list[str], env: dict[str, str]) -> None:
    """Replace this process with ``argv`` (``argv[0]`` an absolute path), responsibility disclaimed. Returns only by
    raising: AttributeError where macOS lacks the call, OSError when the call fails."""
    libc = ctypes.CDLL(None, use_errno=True)
    setdisclaim = libc.responsibility_spawnattrs_setdisclaim
    setdisclaim.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libc.posix_spawnattr_setflags.argtypes = [ctypes.c_void_p, ctypes.c_short]
    libc.posix_spawn.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_char_p)]
    attr = ctypes.c_void_p()  # posix_spawnattr_t is a pointer on macOS
    rc = libc.posix_spawnattr_init(ctypes.byref(attr))
    if rc:
        raise OSError(rc, os.strerror(rc))
    try:
        for rc in (setdisclaim(ctypes.byref(attr), 1),
                   libc.posix_spawnattr_setflags(ctypes.byref(attr), POSIX_SPAWN_SETEXEC)):
            if rc:
                raise OSError(rc, os.strerror(rc))
        args = [os.fsencode(a) for a in argv]
        c_argv = (ctypes.c_char_p * (len(args) + 1))(*args, None)
        pairs = [os.fsencode(f"{k}={v}") for k, v in env.items()]
        c_env = (ctypes.c_char_p * (len(pairs) + 1))(*pairs, None)
        sys.stdout.flush()
        sys.stderr.flush()
        rc = libc.posix_spawn(None, args[0], None, ctypes.byref(attr), c_argv, c_env)
        raise OSError(rc, os.strerror(rc))  # with SETEXEC, posix_spawn returns only when it failed
    finally:
        libc.posix_spawnattr_destroy(ctypes.byref(attr))


def restart_disclaimed() -> str | None:
    """Replace this process with a disclaimed copy of itself when the manifest asks for it. Returns None when no
    restart is wanted, and the reason when the restart failed, in which case the server must not use Mail."""
    if not wanted():
        return None
    reason = "could not restart with its own macOS permissions (the call returned)"
    try:
        exec_disclaimed([sys.executable, *sys.orig_argv[1:]], {**os.environ, DONE: "1"})
    except Exception as exc:  # any failure, including a ctypes mismatch, leaves the server closed
        reason = f"could not restart with its own macOS permissions ({type(exc).__name__}: {exc})"
    print(f"mailgate: {reason}; offering only mail_policy", file=sys.stderr)
    return reason
