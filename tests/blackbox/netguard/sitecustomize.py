"""Refuse and record every non-loopback connection the gateway process tries.

The black-box fixture puts this directory first on ``PYTHONPATH`` of the
gateway it starts, so Python imports this module at interpreter start-up,
before ``agentos`` is imported. Every Python process the gateway starts
inherits the variables and imports it too.

What it does, when ``AGENTOS_BB_NETGUARD_LOG`` names a file:

- writes ``armed pid=<n>`` to the log, so the fixture can check the process
  that answers its socket really runs under the guard;
- name lookups (``socket.getaddrinfo``) of a non-loopback host, and
  ``connect``/``connect_ex``/``sendto`` to a non-loopback address, fail with
  ``OSError`` and append ``blocked pid=<n> <call> <target> at <frames>``.

What it cannot see: processes that are not Python (node, git, a browser),
native code that resolves or dials on its own (a C library with its own
DNS client), and on Windows an asyncio connect to a literal IP address (the
proactor loop calls ``ConnectEx`` directly; a host *name* is still caught at
the lookup). Every loopback address and port is allowed, so traffic through
a local relay passes too: a pure-Python DNS client that queries a stub
resolver on ``127.0.0.53:53`` (which then asks the network), or a proxy
listening on loopback.

When ``AGENTOS_BB_PARENT_PID`` is set, the process ends (on POSIX, with its
whole process group when it leads one) once that process is gone, so a
gateway cannot outlive a pytest run that was killed. A parent that is
already gone at start-up ends it right here, before anything else runs. On
POSIX a daemon thread polls the pid and, in a direct child, also notices
being reparented, which covers a reused pid and macOS, where there is no
``/proc`` to tell a dead parent nobody reaped from a live one. On Windows a
thread waits on a handle to the parent, which a reused pid cannot fool.
"""

from __future__ import annotations

import ipaddress
import os
import signal
import socket
import sys
import threading
import time
import traceback
from typing import Any

_LOG = os.environ.get("AGENTOS_BB_NETGUARD_LOG", "")
_LOOPBACK_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost"})
_lock = threading.Lock()


def _is_loopback(host: object) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    name = host.strip("[]").split("%", 1)[0].lower()
    if name in _LOOPBACK_NAMES or name == "":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _write(line: str) -> None:
    with _lock, open(_LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def _record(kind: str, target: object) -> None:
    # The innermost frames say which code dialled out.
    frames = traceback.extract_stack()[:-2][-6:]
    where = " <- ".join(
        f"{f.filename.rsplit('agentos', 1)[-1]}:{f.lineno}" for f in reversed(frames)
    )
    _write(f"blocked pid={os.getpid()} {kind} {target!r} at {where}")


_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_sendto = socket.socket.sendto


def _guarded_getaddrinfo(host, *args, **kwargs):  # type: ignore[no-untyped-def]
    if not _is_loopback(host):
        _record("getaddrinfo", host)
        raise socket.gaierror(socket.EAI_NONAME, f"blocked by the black-box net guard: {host}")
    return _real_getaddrinfo(host, *args, **kwargs)


def _target_ok(sock: socket.socket, address: object) -> bool:
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return True  # AF_UNIX and friends never leave the host
    host = address[0] if isinstance(address, tuple) and address else address
    return _is_loopback(host)


def _guarded_connect(self, address):  # type: ignore[no-untyped-def]
    if not _target_ok(self, address):
        _record("connect", address)
        raise ConnectionRefusedError(f"blocked by the black-box net guard: {address!r}")
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):  # type: ignore[no-untyped-def]
    if not _target_ok(self, address):
        _record("connect", address)
        raise ConnectionRefusedError(f"blocked by the black-box net guard: {address!r}")
    return _real_connect_ex(self, address)


def _guarded_sendto(self, data, *args):  # type: ignore[no-untyped-def]
    address = args[-1] if args else None
    if not _target_ok(self, address):
        _record("sendto", address)
        raise ConnectionRefusedError(f"blocked by the black-box net guard: {address!r}")
    return _real_sendto(self, data, *args)


def _parent_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # A killed parent nobody has reaped yet still answers kill(pid, 0).
        with open(f"/proc/{pid}/stat", encoding="ascii") as stat:
            return stat.read().rsplit(")", 1)[-1].split()[0] != "Z"
    except OSError:
        return True


def _end_process() -> None:
    if sys.platform != "win32" and os.getpgid(0) == os.getpid():
        os.killpg(os.getpid(), signal.SIGKILL)
        # On macOS the watchdog thread can return from killpg before the
        # kernel delivers the unmaskable signal. Avoid racing it with _exit.
        if sys.platform == "darwin":
            signal.pause()
    os._exit(70)


def _watch_parent(pid: int, direct_child: bool) -> None:
    # A real wait: this runs inside the gateway, not in a test.
    while _parent_alive(pid) and (not direct_child or os.getppid() == pid):
        time.sleep(0.5)
    _end_process()


def _watch_parent_windows(kernel32: Any, handle: int) -> None:
    if kernel32.WaitForSingleObject(handle, 0xFFFFFFFF) == 0:  # INFINITE → WAIT_OBJECT_0
        _end_process()


_ERROR_INVALID_PARAMETER = 87  # OpenProcess: no process has this pid


def _start_watchdog(pid: int) -> None:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            if ctypes.get_last_error() == _ERROR_INVALID_PARAMETER:
                _end_process()
            return  # Any other refusal: the parent exists, so leave the process be.
        target, args = _watch_parent_windows, (kernel32, handle)
    else:
        if not _parent_alive(pid):
            _end_process()
        target, args = _watch_parent, (pid, os.getppid() == pid)
    threading.Thread(target=target, args=args, name="bb-parent-watchdog", daemon=True).start()


_PARENT = os.environ.get("AGENTOS_BB_PARENT_PID", "")
if _PARENT.isdigit():
    _start_watchdog(int(_PARENT))

if _LOG:
    socket.getaddrinfo = _guarded_getaddrinfo  # type: ignore[assignment]
    socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
    socket.socket.sendto = _guarded_sendto  # type: ignore[method-assign]
    _write(f"armed pid={os.getpid()}")
