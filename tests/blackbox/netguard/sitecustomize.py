"""Refuse and record every non-loopback connection the gateway process tries.

The black-box fixture puts this directory first on ``PYTHONPATH`` of the
gateway it starts, so Python imports this module at interpreter start-up,
before ``agentos`` is imported. Name lookups and socket connects to anything
other than a loopback address fail with ``OSError``, and each attempt is
appended to the file named by ``AGENTOS_BB_NETGUARD_LOG``. A test that still
passes therefore never needed the network, and the log proves no request
left the host.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import threading
import traceback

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


def _record(kind: str, target: object) -> None:
    if not _LOG:
        return
    # The innermost frames say which code dialled out.
    frames = traceback.extract_stack()[:-2][-6:]
    where = " <- ".join(
        f"{f.filename.rsplit('agentos', 1)[-1]}:{f.lineno}" for f in reversed(frames)
    )
    with _lock, open(_LOG, "a", encoding="utf-8") as handle:
        handle.write(f"{kind} {target!r} at {where}\n")


_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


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


if _LOG:
    socket.getaddrinfo = _guarded_getaddrinfo  # type: ignore[assignment]
    socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
