"""Run a command as a child subreaper and stop what it leaves behind (Linux).

Usage: ``python -I -S subreaper.py [--report-fd N] ARGV...``

Opt-in (``[sandbox] reap_detached``): ``exec_command`` runs its host shell
bare unless the operator turned this on, since build servers and services
that dev tools daemonise on purpose (a Bazel server, ``pg_ctl start``) are
exactly what it stops.

``exec_command`` starts its host shell in a session of its own and kills that
session's process group when the command ends, but a process that called
``setsid`` (``setsid cmd &``, a daemonising server) has left the group and
used to outlive the command. This wrapper sets ``PR_SET_CHILD_SUBREAPER``
before it starts ``ARGV``, so every orphaned descendant of the command is
re-parented to it instead of to init, wherever it moved its session. When
the command exits, or the wrapper gets ``SIGTERM``, each descendant still
alive gets ``SIGTERM``, then ``SIGKILL``, and is reaped. The wrapper's exit
status mirrors the command's. With ``--report-fd N`` it writes how many
leftover processes it stopped at command end to file descriptor ``N``, which
the command does not inherit.

The command starts with the signal dispositions a bare ``/bin/sh -c`` from
``asyncio`` gets: CPython ignores ``SIGPIPE`` and ``SIGXFSZ`` at startup and
an ignored disposition survives ``exec``, so both are reset to the default
(``restore_signals=True`` does the same for ``subprocess``). Without that,
``producer | head`` gets ``EPIPE`` instead of dying, and a shell loop writing
into a closed pipe never ends.

What it cannot reach: a process the command asked another, unrelated process
to start (``systemd-run``, ``at``, a request to a running daemon), which was
never its descendant; and anything left if the wrapper itself is killed with
``SIGKILL`` before it finishes. Only a PID namespace (the bubblewrap sandbox)
or a cgroup covers those.

The file runs with ``-I -S`` and imports only the standard library: it must
not depend on the AgentOS environment it is launched from.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import sys
import time
from collections.abc import Callable

PR_SET_CHILD_SUBREAPER = 36
#: Time descendants get between SIGTERM and SIGKILL when the command ended on
#: its own, and when the wrapper itself was told to stop (the caller kills the
#: group 0.25 s after its SIGTERM, so this must finish well inside that).
SWEEP_GRACE_S = 0.5
TERMINATED_GRACE_S = 0.1
_KILL_ROUNDS = 50


class _StopRequestedError(Exception):
    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def _children(pid: int) -> list[int]:
    """Direct children of *pid*, from ``/proc/<pid>/task/*/children``."""
    found: list[int] = []
    try:
        tasks = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return found
    for tid in tasks:
        try:
            with open(f"/proc/{pid}/task/{tid}/children", encoding="ascii") as f:
                found.extend(int(child) for child in f.read().split())
        except (OSError, ValueError):
            continue
    return found


def _children_by_parent() -> dict[int, list[int]]:
    """Every process's children, from a scan of ``/proc/*/stat``.

    The fallback for kernels built without ``/proc/<pid>/task/*/children``.
    """
    tree: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "rb") as f:
                stat = f.read()
            ppid = int(stat.rsplit(b")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        tree.setdefault(ppid, []).append(int(entry))
    return tree


def _lister(pid: int) -> Callable[[int], list[int]]:
    """What lists the children of a process here, asked of *pid*."""
    if os.path.exists(f"/proc/{pid}/task/{pid}/children"):
        return _children
    tree = _children_by_parent()
    return lambda parent: tree.get(parent, [])


def children(pid: int) -> list[int]:
    """What *pid* has started and not waited for yet."""
    return _lister(pid)(pid)


def descendants(pid: int) -> list[int]:
    """Every live descendant of *pid*, parents before their children."""
    children = _lister(pid)
    result: list[int] = []
    queue = children(pid)
    seen: set[int] = set()
    while queue:
        child = queue.pop(0)
        if child in seen:
            continue
        seen.add(child)
        result.append(child)
        queue.extend(children(child))
    return result


def _reap() -> None:
    """Collect every child that has exited, without blocking."""
    while True:
        try:
            pid, _status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def _signal_all(pids: list[int], sig: int) -> None:
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)


def sweep(grace: float) -> int:
    """``SIGTERM`` every descendant, ``SIGKILL`` what is left after *grace*.

    A killed process's own children are re-parented here, so the kill rounds
    repeat until nothing is left (or a bounded number of rounds passed: a
    process stuck in uninterruptible sleep cannot be helped). Returns how many
    descendants were alive when the sweep started.
    """
    me = os.getpid()
    _reap()  # orphans that already exited are not leftovers
    found = descendants(me)
    _signal_all(found, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        _reap()
        if not descendants(me):
            return len(found)
        time.sleep(0.01)
    for _ in range(_KILL_ROUNDS):
        left = descendants(me)
        if not left:
            break
        _signal_all(left, signal.SIGKILL)
        time.sleep(0.005)
        _reap()
    _reap()
    return len(found)


def _exit_like(status: int) -> None:
    """Exit with the command's status, or die of the signal that ended it."""
    code = os.waitstatus_to_exitcode(status)
    if code < 0:
        _die_of(-code)
    os._exit(code)


def _die_of(signum: int) -> None:
    with contextlib.suppress(Exception):
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with contextlib.suppress(OSError, ValueError):
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)
    os._exit(128 + signum)


def _original_environ() -> dict[bytes, bytes]:
    """The environment this process was started with, byte for byte.

    ``os.environ`` can differ from it: under the C locale Python sets
    ``LC_CTYPE`` itself (PEP 538), which the command must not inherit.
    """
    try:
        with open("/proc/self/environ", "rb") as f:
            raw = f.read()
    except OSError:
        return dict(os.environb)
    env: dict[bytes, bytes] = {}
    for entry in raw.split(b"\0"):
        key, sep, value = entry.partition(b"=")
        if sep and key:
            env[key] = value
    return env


def _report(fd: int | None, count: int) -> None:
    if fd is None:
        return
    with contextlib.suppress(OSError):
        os.write(fd, str(count).encode("ascii"))


def _parse_args(argv: list[str]) -> tuple[int | None, list[str]]:
    if len(argv) >= 2 and argv[0] == "--report-fd":
        try:
            fd = int(argv[1])
        except ValueError:
            return None, []
        # The command must not inherit it (``posix_spawn`` passes on every
        # inheritable descriptor).
        with contextlib.suppress(OSError):
            os.set_inheritable(fd, False)
        return fd, argv[2:]
    return None, argv


def main(argv: list[str]) -> None:
    report_fd, argv = _parse_args(argv)
    if not argv:
        sys.stderr.write("usage: subreaper.py [--report-fd N] ARGV...\n")
        os._exit(2)
    # Reset to the default in the command: what CPython ignores on its own
    # (``SIGPIPE``, ``SIGXFSZ``), as ``restore_signals=True`` does, and the
    # stop signals this wrapper handles. A stop signal ignored by whoever
    # started the wrapper stays ignored here and in the command, as it would
    # for a bare shell.
    restore = [
        sig for name in ("SIGPIPE", "SIGXFSZ") if (sig := getattr(signal, name, None)) is not None
    ]
    stop_signals = tuple(
        sig
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
        if signal.getsignal(sig) is not signal.SIG_IGN
    )
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        # Nothing to sweep with; behave exactly like the bare command.
        for sig in restore:
            signal.signal(sig, signal.SIG_DFL)
        if report_fd is not None:
            with contextlib.suppress(OSError):
                os.close(report_fd)
        os.execvp(argv[0], argv)

    def on_signal(signum: int, _frame: object) -> None:
        raise _StopRequestedError(signum)

    for signum in stop_signals:
        signal.signal(signum, on_signal)
    try:
        try:
            pid = os.posix_spawnp(
                argv[0], argv, _original_environ(), setsigdef=(*stop_signals, *restore)
            )
        except OSError as exc:
            sys.stderr.write(f"{argv[0]}: {exc.strerror}\n")
            os._exit(127)
        while True:
            reaped, status = os.waitpid(-1, 0)
            if reaped == pid:
                break
        _report(report_fd, sweep(SWEEP_GRACE_S))
    except _StopRequestedError as stop:
        for signum in stop_signals:
            signal.signal(signum, signal.SIG_IGN)
        sweep(TERMINATED_GRACE_S)
        _die_of(stop.signum)
    _exit_like(status)


if __name__ == "__main__":
    main(sys.argv[1:])
