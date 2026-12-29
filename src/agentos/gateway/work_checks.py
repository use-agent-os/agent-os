"""Runs the owner's check command on an exported change, confined by bubblewrap.

The files are untrusted and the command runs what is in them, so it runs in
:class:`BubblewrapBackend` or not at all. The backend is constructed here and
never chosen: the sandbox the tools use may be switched off, this one cannot.
Where it does not work the answer is :class:`CannotConfineError`.

Inside there are the exported files at ``/workspace``, an empty ``/tmp``, and
read-only the system's program folders, ``/etc`` and the folders the owner
listed. There is no network, no process from outside, and no value of the
gateway's environment.

bubblewrap ends with 1 both when its setup failed and when the command did. So
a probe runs first, set up exactly like the check, and has to end with 37.

Not limited: the memory of all its processes together, what it writes to ``/tmp``
(which is memory until it ends), and how many files it writes.
"""

from __future__ import annotations

import asyncio
import math
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from agentos.sandbox.backend.base import Backend
from agentos.sandbox.backend.bubblewrap import NETWORK_ENV_NAMES, BubblewrapBackend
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

CANNOT_CONFINE: Final = "cannot_confine"

# States of a check that ran.
PASSED: Final = "passed"
FAILED: Final = "failed"
TIMED_OUT: Final = "timed_out"
#: The shell's own two codes for a program that is not there or cannot be run.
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
#: A missing program ends the shell with 127, where bubblewrap would say 1.
#: Both outputs become one, in the order they were written.
_WRAPPER = ("sh", "-c", 'exec "$@" 2>&1', "check")

_GIB = 1024 * 1024 * 1024
#: Option of ``prlimit``, name of the limit, value. For each process, except
#: ``nproc``, which counts them. The processor time is the time limit itself.
_LIMITS = (
    ("data", "RLIMIT_DATA", 4 * _GIB),
    ("nproc", "RLIMIT_NPROC", 512),
    ("fsize", "RLIMIT_FSIZE", _GIB),
)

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

    #: ``passed``, ``failed``, ``timed_out`` or ``not_started``.
    state: str
    #: ``None`` when it was stopped at the time limit.
    exit_code: int | None
    duration_ms: int
    #: What it printed, as untrusted as the files it ran on.
    output: str
    output_cut: bool


def read_path_allowed(path: str, private: Sequence[Path], *, home: Path | None = None) -> bool:
    """Whether a check may read the folder *path* of this machine.

    Not a protected one, not the home folder, nothing that contains one of
    them, and nothing in or around the *private* folders: the gateway's state
    and the ``gh`` login. Links are followed first, so both the name and what it
    leads to have to pass. Blocking.
    """
    from agentos.sandbox.sensitive_paths import (
        recursive_read_ancestor_marker,
        sensitive_path_marker,
    )

    named = Path(path)
    if not named.is_absolute() or ".." in named.parts or not named.is_dir():
        return False
    homes = _both(home or Path.home())
    closed = [form for folder in (*private, *_RESERVED) for form in _both(folder)]
    for form in _both(named):
        if sensitive_path_marker(str(form)) or recursive_read_ancestor_marker(str(form)):
            return False
        if any(folder.is_relative_to(form) for folder in (*homes, *closed, Path("/tmp"))):
            return False
        if any(form.is_relative_to(folder) for folder in closed):
            return False
    return True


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
        self._backend = backend or BubblewrapBackend()
        self._clock = clock
        self._probing = asyncio.Lock()
        self._probed: tuple[float, bool] | None = None

    async def hold_reason(self) -> str | None:
        """Why no check could run now, or ``None``. Asks at most once in ten minutes."""
        async with self._probing:
            if self._probed is None or self._clock() - self._probed[0] >= PROBE_VALID_S:
                folder = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="agentos-probe-"))
                try:
                    await self._probe(folder)
                finally:
                    await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
        return None if self._probed and self._probed[1] else CANNOT_CONFINE

    async def run(self, folder: Path) -> CheckResult:
        """Run the command in *folder*, which it may change.

        Raises :class:`CannotConfineError` unless a probe on this very folder
        has just shown that the command will be confined.
        """
        if not await self._probe(folder):
            raise CannotConfineError
        result = await self._confined(folder, (*_WRAPPER, *self._command), self._timeout_s)
        output, cut = _kept(result.stdout + result.stderr)
        code = result.returncode
        if result.timed_out:
            state = TIMED_OUT
        elif code == 0:
            state = PASSED
        else:
            state = NOT_STARTED if code in _NOT_STARTED_CODES else FAILED
        return CheckResult(
            state=state,
            exit_code=None if result.timed_out else code,
            duration_ms=round(result.wall_time_s * 1000),
            output=output,
            output_cut=cut or result.truncated_stdout or result.truncated_stderr,
        )

    async def _probe(self, folder: Path) -> bool:
        works = False
        try:
            result = await self._confined(folder, _PROBE, PROBE_TIMEOUT_S)
            works = result.returncode == _PROBE_CODE and not result.timed_out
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
        except SandboxBackendError:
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
            if not read_path_allowed(path, self._private):
                raise CannotConfineError
            mounts.append(
                MountSpec(host_path=Path(path).resolve(), sandbox_path=Path(path), mode="ro")
            )
        cpu_s = math.ceil(self._timeout_s)
        return SandboxRequest(
            argv=(*_limited(cpu_s), *argv),
            cwd=folder,
            action_kind="work.check",
            policy=SandboxPolicy(
                level=SecurityLevel.LOCKED,
                network=NetworkMode.NONE,
                mounts=tuple(mounts),
                workspace_rw=True,
                tmp_writable=True,
                limits=ResourceLimits(cpu_seconds=cpu_s, wall_timeout_s=wall_s),
                env_allowlist=("PATH", "HOME", "LANG", "TERM"),
                require_approval=False,
                description="check of a change",
            ),
            env=environment,
        )


def _limited(cpu_s: int) -> tuple[str, ...]:
    """``prlimit`` with the limits, where it is installed.

    None of them is above what the gateway itself may use: raising one is
    refused, and the check would never start.
    """
    program = shutil.which("prlimit", path=_PATH)
    if program is None:
        return ()
    import resource

    options = []
    for option, name, wanted in (*_LIMITS, ("cpu", "RLIMIT_CPU", cpu_s)):
        hard = resource.getrlimit(getattr(resource, name))[1]
        allowed = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
        options.append(f"--{option}={allowed}")
    return (program, *options)


def _kept(output: str) -> tuple[str, bool]:
    """The start and the end of *output*, and whether anything between them is left out."""
    data = output.encode("utf-8", "replace")
    left_out = len(data) - KEEP_START_BYTES - KEEP_END_BYTES
    if left_out <= 0:
        return output, False
    start = data[:KEEP_START_BYTES].decode("utf-8", "ignore")
    end = data[-KEEP_END_BYTES:].decode("utf-8", "ignore")
    return f"{start}\n[… {left_out:,} bytes of output left out …]\n{end}", True
