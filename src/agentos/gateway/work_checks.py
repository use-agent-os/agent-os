"""Runs the owner's check command on an exported change, confined by bubblewrap.

The files are untrusted and the command runs what is in them, so it runs in
:class:`BoundedBubblewrap` or not at all. The backend is constructed here and
never chosen: the sandbox the tools use may be switched off, this one cannot.
Where it does not work the answer is :class:`CannotConfineError`.

Inside there are the exported files at ``/workspace``, an empty ``/tmp``, and
read-only the system's program folders, ``/etc`` and the folders the owner
listed. There is no network, no process from outside, and no value of the
gateway's environment.

Memory and processes have one bound for all of the check together, in a scope of
the user's own systemd. ``/``, ``/tmp`` and ``/dev`` inside are memory and count.
A scope needs no root, but it needs a user session or a user service. A gateway
in a container, or in a system service of its own, has none and cannot confine.

bubblewrap ends with 1 both when its setup failed and when the command did. So
a probe runs first, set up exactly like the check, and has to end with 37. It
does so only in a scope that has the bounds. Should the setup work then and fail
for the check itself, the command never said that it starts, and the record says so.

The disk is looked at once a second. A check that leaves too little of it free is
stopped; until the next look it can take what there is.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import re
import secrets
import shlex
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import structlog

from agentos.sandbox.backend.base import Backend
from agentos.sandbox.backend.bubblewrap import (
    NETWORK_ENV_NAMES,
    BubblewrapBackend,
    build_bwrap_argv,
)
from agentos.sandbox.procio import collect, terminate_process_group
from agentos.sandbox.types import (
    MountSpec,
    NetworkMode,
    ResourceLimits,
    SandboxBackendError,
    SandboxPolicy,
    SandboxRequest,
    SandboxResult,
    SecurityLevel,
)
from agentos.work.process import start

log = structlog.get_logger(__name__)

CANNOT_CONFINE: Final = "cannot_confine"

# States of a check that ran.
PASSED: Final = "passed"
FAILED: Final = "failed"
TIMED_OUT: Final = "timed_out"
#: The shell's own two codes for a program that is not there or cannot be run. A
#: command that itself ends with one of them cannot be told from that.
NOT_STARTED: Final = "not_started"
_NOT_STARTED_CODES = (126, 127)

#: How much of the output is kept, from its start and from its end.
KEEP_START_BYTES = 16 * 1024
KEEP_END_BYTES = 48 * 1024

#: How long an answer of the probe holds when no check is about to run.
PROBE_VALID_S = 600.0
PROBE_TIMEOUT_S = 15.0
_PROBE_CODE = 37
#: In a child process, so that a limit that allows none is found out as well.
_PROBE = ("sh", "-c", f"(exit {_PROBE_CODE}); exit $?")

#: Where the exported files are inside.
_WORKSPACE = Path("/workspace")
_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
#: On the error output before anything of the change runs. After it both outputs become one,
#: in the order they were written. This shell is process 1 inside, so by then nobody there
#: holds the error output any more, and nothing in the change can hide or fake that the setup
#: worked. The last ``exit`` keeps it process 1: a shell may run its last command in its own
#: place, and process 1 is not ended by a signal it has no handler for.
#:
#: ``exec`` starts a program and nothing else. Without it the shell takes words of its own
#: first, and a command that begins with ``cd`` or ``set`` would pass and run nothing. A
#: missing program ends it with 127, where bubblewrap would say 1. The trap is for a check
#: that interrupts all of its group: some shells end with that then, whatever the command
#: ends with. In the parentheses it is gone, so the command itself is interrupted as ever.
_STARTED = "started"
_WRAPPER = (
    *("sh", "-c"),
    f'echo {_STARTED} >&2; exec 2>&1; trap : INT; (exec "$@"); exit $?',
    "check",
)

_MIB = 1024 * 1024
#: For all of a check together, its files in memory included: enough for the test
#: suite of a large project. Never more than half of what is available when it
#: starts, so that the gateway and the rest of a small machine keep the other half.
MEMORY_MIB = 4096
#: Processes and threads of a check together. Half of what is left at most as well,
#: where the user's session has a bound (:func:`_bounds`).
TASKS = 512
#: A single file, where ``prlimit`` is installed.
FILE_BYTES = 1024 * _MIB
#: Free bytes and files a check has to leave on the disk its folder is on: about
#: what a fast disk takes until the next look. Never more than half of what is free
#: when it starts, or a disk that is almost full would end every check.
KEEP_FREE = (4096 * _MIB, 100_000)
WATCH_INTERVAL_S = 1.0
#: How much longer than its time limit a scope lives at most.
_OVERTIME_S = 30
_DISK_NOTE = "[the check was stopped: it left too little of the disk free]"
#: Over the memory bound the kernel kills one process. systemd may then end the rest
#: of the scope; if not, the check goes on without it and ends with a code of its own.
_ENDED_NOTE = "[the check was ended from outside, as one is that needs too much memory]"
#: Why is on the error output, with paths of this machine: that goes to the log.
_SETUP_NOTE = (
    "[the command did not run: the check could not be set up. "
    "The gateway log says why, under work.check_not_set_up]"
)
_TOO_LONG_NOTE = "[the command did not run: it is too long]"
#: Why a probe failed that never began.
_NOTHING_TO_ASK = "bwrap or systemd-run is not there, or could not be started"
#: Names of its own, another one each time.
_OWN_NAMES = re.compile(r"(agentos-(?:check|probe)-)\w+")

_CGROUPS = Path("/sys/fs/cgroup")
#: Where the scopes are made, so that the bounds above them are known.
_SLICE = "app.slice"
#: Runs inside the scope, before bubblewrap: no bound, no check. The kernel is
#: asked and not systemd, which ignores what it cannot do. A cgroup above may have a
#: bound too. The gateway can be in there, and over that bound the kernel ends the
#: largest process in it, so it has to have room for twice the check. The topmost one has
#: a bound only in a container that sees its own cgroup as that.
_PROVE = """\
own=/sys/fs/cgroup$(sed -n 's/^0:://p' /proc/self/cgroup)
[ "$(cat "$own/memory.max")" -le "$1" ] && [ "$(cat "$own/memory.swap.max")" -eq 0 ] &&
[ "$(cat "$own/pids.max")" -le "$2" ] || exit 1
twice() { [ "$1" = max ] || [ "$1" -ge $(($2 * 2)) ]; }
room() {
[ "$own" = /sys/fs/cgroup ] && [ ! -e "$own/$1.max" ] || twice "$(cat "$own/$1.max")" "$2"
}
while own=${own%/*}; do
room memory "$1" && room pids "$2" || exit 1
[ "$own" != /sys/fs/cgroup ] || break
done
"""
_OUTPUT_BYTES = _MIB

#: Never mounted from the host: they hold sockets that reach out of the
#: sandbox, or are the sandbox's own.
_RESERVED = (_WORKSPACE, Path("/run"), Path("/proc"), Path("/sys"), Path("/dev"))


class CannotConfineError(Exception):
    """The check was not run, as nothing here can confine it."""

    code = CANNOT_CONFINE

    def __init__(self) -> None:
        super().__init__(CANNOT_CONFINE)


@dataclass(frozen=True, slots=True)
class CheckResult:
    """The gateway's own record of one check."""

    #: ``passed``, ``failed``, ``timed_out`` or ``not_started``. ``passed`` means that
    #: the command itself ended with 0, and no more: one that ignores what became of the
    #: programs it started, killed for their memory for instance, passes as well.
    state: str
    #: ``None`` when it was stopped as a whole: at the time limit, or (``failed``) for
    #: the disk or the memory it took. The last line of ``output`` says so then. Also when
    #: it never ran, as its setup failed (``not_started``): the code is not its own.
    exit_code: int | None
    duration_ms: int
    #: What it printed, as untrusted as the files it ran on.
    output: str
    output_cut: bool


class BoundedBubblewrap(BubblewrapBackend):
    """bubblewrap in a systemd user scope, with the memory and task limits of the policy."""

    def available(self) -> bool:
        return super().available() and shutil.which("systemd-run") is not None

    async def run(self, request: SandboxRequest) -> SandboxResult:
        limits, folder = request.policy.limits, request.cwd
        free = list(await asyncio.to_thread(_free, folder))
        keep = _reserve(free)
        memory, tasks = str(limits.memory_mb * _MIB), str(limits.pids)
        bounds = [
            *(f"MemoryMax={memory}", "MemorySwapMax=0", f"TasksMax={tasks}"),
            # The time limit once more, for a check whose gateway is killed.
            f"RuntimeMaxSec={math.ceil(limits.wall_timeout_s) + _OVERTIME_S}",
            "KillSignal=SIGKILL",
        ]
        unit = f"agentos-check-{secrets.token_hex(8)}.scope"
        scope = [
            shutil.which("systemd-run") or "systemd-run",
            *("--user", "--scope", "--quiet", "--collect", f"--slice={_SLICE}"),
            *(f"--unit={unit}", "--description=AgentOS check"),
            *(f"--property={bound}" for bound in bounds),
            # What systemd-run has to know about the session goes no further.
            *("--", "env", "-i", f"PATH={_PATH}", "sh", "-s", memory, tasks),
        ]
        # On standard input, as systemd-run replaces ``${NAME}`` and ``$$`` in arguments.
        binary = shutil.which(self._binary) or self._binary
        program, *rest = build_bwrap_argv(request, binary=binary)
        # Else bubblewrap has a process 1 of its own, which keeps the error output open for
        # whatever runs beside it to read and write.
        command = shlex.join([program, "--as-pid-1", *rest])
        script = os.fsencode(f"{_PROVE}exec {command} </dev/null\n")
        if b"\0" in script:
            raise ValueError("no argument can hold a NUL")
        session = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
        environment = {name: os.environ[name] for name in session if name in os.environ}
        environment["PATH"] = _PATH
        started = time.monotonic()
        proc, cancelled = await start(
            *scope,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
            cwd="/",
        )
        full: list[bool] = []

        async def watch() -> None:
            with contextlib.suppress(OSError):  # a disk nobody can look at ends it as well
                while all(left >= least for left, least in zip(free, keep, strict=True)):
                    await asyncio.sleep(WATCH_INTERVAL_S)
                    free[:] = await asyncio.to_thread(_free, folder)
            full.append(True)
            await terminate_process_group(proc)

        watching = asyncio.ensure_future(watch())
        try:
            collected = await collect(
                proc,
                timeout=0 if cancelled else limits.wall_timeout_s,
                terminate=terminate_process_group,
                cap=_OUTPUT_BYTES,
                stdin=script,
            )
        finally:
            watching.cancel()
            await asyncio.wait({watching})
            # Whatever the signal did not reach is in this scope.
            await asyncio.shield(_end_scope(unit, environment))
        if cancelled:
            raise asyncio.CancelledError
        code = proc.returncode if proc.returncode is not None else -1
        ended = code < 0 and not collected.timed_out
        note = _DISK_NOTE if full else _ENDED_NOTE if ended else None
        return SandboxResult(
            returncode=code,
            stdout=collected.stdout.text_with_marker(),
            stderr=collected.stderr.text(),
            wall_time_s=time.monotonic() - started,
            backend_used=self.name,
            truncated_stdout=collected.stdout.truncated or collected.incomplete,
            timed_out=collected.timed_out,
            backend_notes=(note,) if note else (),
        )


async def _end_scope(unit: str, environment: dict[str, str]) -> None:
    """Kill what is left in the scope *unit*. Most often it is empty and gone already."""
    nowhere = asyncio.subprocess.DEVNULL
    with contextlib.suppress(OSError, TimeoutError):
        proc = await asyncio.create_subprocess_exec(
            *(shutil.which("systemctl") or "systemctl", "--user", "stop", unit),
            stdin=nowhere,
            stdout=nowhere,
            stderr=nowhere,
            env=environment,
        )
        await asyncio.wait_for(proc.wait(), _OVERTIME_S)


def _free(folder: Path) -> tuple[int, int]:
    """Free bytes and files on the disk of *folder*. Some file systems count no files."""
    about = os.statvfs(folder)
    return about.f_bavail * about.f_frsize, about.f_favail if about.f_files else sys.maxsize


def _reserve(free: Sequence[int]) -> list[int]:
    """What has to stay free of *free* bytes and files."""
    return [min(most, left // 2) for most, left in zip(KEEP_FREE, free, strict=True)]


def _bounds() -> tuple[int, int]:
    """MiB of memory and number of tasks for a check that starts now.

    At most half of what is left, on the machine and in every cgroup above its scope.
    """
    with open("/proc/meminfo", encoding="ascii") as file:
        lines = dict(line.split(":", 1) for line in file)
    memory, tasks = [int(lines["MemAvailable"].split()[0]) * 1024], [sys.maxsize]
    user = os.getuid()
    # Where systemd has them. A bound that is somewhere else is found by _PROVE.
    session = _CGROUPS / "user.slice" / f"user-{user}.slice" / f"user@{user}.service"
    # The last is _CGROUPS itself: a container's own, if that is where this runs.
    for group in (session / _SLICE, *(session / _SLICE).parents[:4]):
        memory.append(_left(group, "memory"))
        tasks.append(_left(group, "pids"))
    return min(MEMORY_MIB, max(0, min(memory)) // 2 // _MIB), min(TASKS, max(0, min(tasks)) // 2)


def _left(group: Path, what: str) -> int:
    """How much of *what* the cgroup *group* and all in it may still take."""
    try:
        most = (group / f"{what}.max").read_text(encoding="ascii").strip()
        if most == "max":
            return sys.maxsize
        used = int((group / f"{what}.current").read_text(encoding="ascii"))
        if what == "memory":  # the kernel gives up cached files before it ends anything
            about = (group / "memory.stat").read_text(encoding="ascii").splitlines()
            kinds = dict(line.split() for line in about)
            used -= sum(int(kinds.get(name, 0)) for name in ("active_file", "inactive_file"))
        return int(most) - used
    except OSError:  # no such cgroup, or no bounds in it
        return sys.maxsize


def read_path_allowed(path: str, private: Sequence[Path], *, home: Path | None = None) -> bool:
    """Whether a check may read the folder *path* of this machine.

    Not a protected one, not the home folder, nothing that contains one of
    them, and nothing in or around the *private* folders: all of ``~/.agentos``
    and the ``gh`` login. Links are followed first, so both the name and what it
    leads to have to pass. Blocking.

    Everything in an allowed folder can be read, a ``.env`` file too, and a socket
    in it still reaches the program that listens outside: read-only does not stop that.
    """
    return _allowed_target(path, private, home) is not None


def _allowed_target(path: str, private: Sequence[Path], home: Path | None = None) -> Path | None:
    """Where *path* leads, if a check may read that. What was looked at is what is returned."""
    from agentos.sandbox.sensitive_paths import (
        recursive_read_ancestor_marker,
        sensitive_path_marker,
    )

    named = Path(path)
    if not named.is_absolute() or ".." in named.parts:
        return None
    target = named.resolve(strict=False)
    if not target.is_dir():
        return None
    homes = _both(home or Path.home())
    closed = [form for folder in (*private, *_RESERVED) for form in _both(folder)]
    for form in (Path(os.path.abspath(named)), target):
        if sensitive_path_marker(str(form)) or recursive_read_ancestor_marker(str(form)):
            return None
        if any(folder.is_relative_to(form) for folder in (*homes, *closed, Path("/tmp"))):
            return None
        if any(form.is_relative_to(folder) for folder in closed):
            return None
    return target


def _both(folder: Path) -> tuple[Path, Path]:
    """*folder* as it is named, and as it is without links."""
    named = Path(os.path.abspath(folder.expanduser()))
    return named, named.resolve(strict=False)


class CheckRunner:
    """Runs one configured command, each time on the folder it is given."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        timeout_s: float,
        read_paths: Sequence[str] = (),
        private: Sequence[Path] = (),
        backend: Backend | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """*read_paths* are mounted if :func:`read_path_allowed` says so with *private*.

        *backend* is for tests.
        """
        if not command:
            raise ValueError("a check needs a command")
        self._command = tuple(command)
        self._timeout_s = timeout_s
        self._read_paths = tuple(read_paths)
        self._private = tuple(private)
        self._backend = backend or BoundedBubblewrap()
        self._clock = clock
        self._probing = asyncio.Lock()
        self._probed: tuple[float, bool] | None = None
        #: What stood in the way when the last probe failed, for the log. A probe runs
        #: nothing of a change, so nothing of one is in it.
        self.said = ""

    async def hold_reason(self) -> str | None:
        """Why no check could run now, or ``None``. Asks at most once in ten minutes."""
        async with self._probing:
            if self._probed is None or self._clock() - self._probed[0] >= PROBE_VALID_S:
                self._probed, self.said = (self._clock(), False), "no room for a folder"
                with contextlib.suppress(OSError):  # then there is none for a check either
                    made = await asyncio.to_thread(tempfile.mkdtemp, prefix="agentos-probe-")
                    try:
                        await self._probe(Path(made))
                    finally:
                        await asyncio.to_thread(shutil.rmtree, made, ignore_errors=True)
        return None if self._probed and self._probed[1] else CANNOT_CONFINE

    async def run(self, folder: Path) -> CheckResult:
        """Run the command in *folder*, which it may change.

        Raises :class:`CannotConfineError` unless a probe on this very folder
        has just shown that the command will be confined.
        """
        if not await self._probe(folder):
            raise CannotConfineError
        result = await self._confined(folder, (*_WRAPPER, *self._command), self._timeout_s)
        said, code = result.stdout, result.returncode
        stopped = result.timed_out or bool(result.backend_notes)
        # The command's own error output is in ``stdout``; the rest is about the setup.
        started = _STARTED in result.stderr.splitlines()
        if not started and not stopped:
            log.warning("work.check_not_set_up", code=code, said=result.stderr.strip()[:500])
            long = "Argument list too long" in result.stderr
            said = _TOO_LONG_NOTE if long else _SETUP_NOTE
        output, cut = _kept("\n".join((said, *result.backend_notes)))
        if result.backend_notes:
            state = FAILED
        elif result.timed_out:
            state = TIMED_OUT
        elif not started:
            state = NOT_STARTED
        elif code == 0:
            state = PASSED
        else:
            state = NOT_STARTED if code in _NOT_STARTED_CODES else FAILED
        return CheckResult(
            state=state,
            exit_code=code if started and not stopped else None,
            duration_ms=round(result.wall_time_s * 1000),
            output=output,
            output_cut=cut or result.truncated_stdout,
        )

    async def _probe(self, folder: Path) -> bool:
        works = False
        self.said = _NOTHING_TO_ASK if sys.platform.startswith("linux") else "this is not Linux"
        try:
            result = await self._confined(folder, _PROBE, PROBE_TIMEOUT_S)
            works = result.returncode == _PROBE_CODE and not result.timed_out
            ended = "no answer in time" if result.timed_out else f"exit {result.returncode}"
            said = _OWN_NAMES.sub(r"\1*", result.stderr.strip())[:300]
            self.said = "" if works else said or ended
        except CannotConfineError:
            pass
        self._probed = (self._clock(), works)
        return works

    async def _confined(self, folder: Path, argv: Sequence[str], wall_s: float) -> SandboxResult:
        if not sys.platform.startswith("linux") or not self._backend.available():
            raise CannotConfineError
        try:
            request = await asyncio.to_thread(self._request, folder, tuple(argv), wall_s)
            return await self._backend.run(request)
        except (SandboxBackendError, OSError, ValueError):
            raise CannotConfineError from None

    def _request(self, folder: Path, argv: tuple[str, ...], wall_s: float) -> SandboxRequest:
        """The one way anything is run here: the probe and the check differ in *argv* only."""
        from agentos.tools.env_passthrough import is_env_passthrough

        # The backend hands on proxy settings, which may hold a password, and
        # what a skill asked for. A blank value is all that is left of them.
        blank = NETWORK_ENV_NAMES | {name for name in os.environ if is_env_passthrough(name)}
        environment = dict.fromkeys(blank, "")
        environment |= {"PATH": _PATH, "HOME": "/tmp", "LANG": "C.UTF-8", "TERM": "dumb"}
        mounts = [MountSpec(host_path=folder, sandbox_path=_WORKSPACE, mode="rw")]
        for path in self._read_paths:
            # Asked again each time: a link may lead somewhere else by now.
            target = _allowed_target(path, self._private)
            if target is None:
                raise CannotConfineError
            mounts.append(MountSpec(host_path=target, sandbox_path=Path(path), mode="ro"))
        memory, tasks = _bounds()
        return SandboxRequest(
            argv=(*_dies_with_bubblewrap(), *_file_limit(), *argv),
            cwd=folder,
            action_kind="work.check",
            policy=SandboxPolicy(
                level=SecurityLevel.LOCKED,
                network=NetworkMode.NONE,
                mounts=tuple(mounts),
                workspace_rw=True,
                tmp_writable=True,
                limits=ResourceLimits(memory_mb=memory, pids=tasks, wall_timeout_s=wall_s),
                env_allowlist=("PATH", "HOME", "LANG", "TERM"),
                require_approval=False,
                description="check of a change",
            ),
            env=environment,
        )


def _dies_with_bubblewrap() -> tuple[str, ...]:
    """``setpriv``, where it is installed: the kernel ends the check with its bubblewrap.

    ``--die-with-parent`` asks for that too, but only a process 1 of bubblewrap's own keeps
    it everywhere. Where AppArmor has a profile for bubblewrap, as on Ubuntu, it is forgotten
    when a program starts, and the check of a killed gateway would go on until its scope ends.
    """
    program = shutil.which("setpriv", path=_PATH)
    return (program, "--pdeathsig", "KILL") if program else ()


def _file_limit() -> tuple[str, ...]:
    """``prlimit`` with the size of one file, where it is installed.

    Not above what the gateway itself may write: raising a limit is refused, and
    the check would never start.
    """
    program = shutil.which("prlimit", path=_PATH)
    if program is None:
        return ()
    import resource

    hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
    allowed = FILE_BYTES if hard == resource.RLIM_INFINITY else min(FILE_BYTES, hard)
    return (program, f"--fsize={allowed}")


def _kept(output: str) -> tuple[str, bool]:
    """The start and the end of *output*, and whether anything between them is left out."""
    data = output.encode("utf-8", "replace")
    left_out = len(data) - KEEP_START_BYTES - KEEP_END_BYTES
    if left_out <= 0:
        return output, False
    start = data[:KEEP_START_BYTES].decode("utf-8", "ignore")
    end = data[-KEEP_END_BYTES:].decode("utf-8", "ignore")
    return f"{start}\n[… {left_out:,} bytes of output left out …]\n{end}", True
