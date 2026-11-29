"""Subprocess lifecycle for a subscription CLI: env, spawn, stdio, kill.

The CLI runs in its own process group so a cancelled turn or a gateway
shutdown takes down the CLI and anything it started. Its environment is the
gateway's with credentials removed: AgentOS secrets, other providers' keys,
and the vendor API-key variables that would make the CLI bill an API account
instead of the subscription it is logged in with.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import structlog

from agentos.env_policy import GATEWAY_CREDENTIAL_ENV, SKILL_SIGNING_KEY_ENV, is_secret_name

_log = structlog.get_logger("agentos.provider.cli.process")

_IS_POSIX = sys.platform != "win32"
MAX_LINE_BYTES = 32 * 1024 * 1024
MAX_TURN_BYTES = 512 * 1024 * 1024
_STDERR_TAIL_LINES = 40
_STDERR_LINE_CHARS = 500
_AGENTOS_PREFIXES = ("AGENTOS_", "GATEWAY_")


class OutputLimitError(Exception):
    """The CLI wrote a line, or a whole turn, larger than the stdout limits."""


def build_child_env(
    base: Mapping[str, str] | None = None,
    *,
    keep: Iterable[str] = (),
    drop: Iterable[str] = (),
    drop_prefixes: Iterable[str] = (),
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return ``base`` (default ``os.environ``) without credentials.

    Dropped: ``AGENTOS_*`` / ``GATEWAY_*``, every name that looks like a
    secret (``*_KEY``, ``*_TOKEN``, ``*_SECRET``, ...), the names in ``drop``
    and those starting with a ``drop_prefixes`` entry. ``keep`` wins over all
    of these except the gateway's own credentials and the skill signing keys,
    which never reach a child. ``extra`` is added last, unfiltered.
    """
    kept = {name.upper() for name in keep}
    dropped = {name.upper() for name in drop}
    prefixes = tuple(prefix.upper() for prefix in drop_prefixes)
    env: dict[str, str] = {}
    for key, value in dict(os.environ if base is None else base).items():
        upper = key.upper()
        if upper in GATEWAY_CREDENTIAL_ENV or upper in SKILL_SIGNING_KEY_ENV:
            continue
        if upper in kept:
            env[key] = value
            continue
        if upper in dropped or upper.startswith(prefixes) or upper.startswith(_AGENTOS_PREFIXES):
            continue
        if is_secret_name(key):
            continue
        env[key] = value
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


@dataclass
class StderrTail:
    """The last few redacted stderr lines, kept for failure messages only."""

    _lines: deque[str] = field(default_factory=lambda: deque(maxlen=_STDERR_TAIL_LINES))

    def add(self, raw: bytes) -> None:
        from agentos.redact import redact_sensitive_text

        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return
        text = redact_sensitive_text(text[:_STDERR_LINE_CHARS], force=True) or ""
        self._lines.append(text)

    def text(self, lines: int = 12) -> str:
        return "\n".join(list(self._lines)[-lines:])


class CliProcess:
    """One running CLI with piped stdio."""

    def __init__(self, proc: asyncio.subprocess.Process, argv: list[str]) -> None:
        self._proc = proc
        self.argv = argv
        self.stderr = StderrTail()
        self._bytes_read = 0
        self._stderr_task: asyncio.Task[None] | None = None
        if proc.stderr is not None:
            self._stderr_task = asyncio.ensure_future(self._pump_stderr(proc.stderr))

    @classmethod
    async def spawn(cls, argv: list[str], *, env: Mapping[str, str], cwd: str) -> CliProcess:
        """Start ``argv``. Raises ``OSError`` when the binary cannot be run."""
        kwargs: dict[str, object] = {}
        if _IS_POSIX:
            kwargs["start_new_session"] = True
        else:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=dict(env),
            limit=MAX_LINE_BYTES,
            **kwargs,  # type: ignore[arg-type]
        )
        _live_pids.add(proc.pid)
        return cls(proc, list(argv))

    @property
    def pid(self) -> int:
        return int(self._proc.pid)

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode

    async def write_stdin(self, data: bytes, *, close: bool = False) -> None:
        stdin = self._proc.stdin
        if stdin is None:
            return
        with contextlib.suppress(ConnectionError, RuntimeError):
            if data:
                stdin.write(data)
                await stdin.drain()
            if close:
                stdin.close()

    async def read_line(self) -> bytes | None:
        """Next stdout line, or ``None`` at end of output."""
        stdout = self._proc.stdout
        if stdout is None:
            return None
        try:
            line = await stdout.readline()
        except ValueError as exc:  # line longer than the stream limit
            raise OutputLimitError(
                f"CLI wrote a line longer than {MAX_LINE_BYTES // (1024 * 1024)} MiB"
            ) from exc
        if not line:
            return None
        self._bytes_read += len(line)
        if self._bytes_read > MAX_TURN_BYTES:
            raise OutputLimitError(
                f"CLI wrote more than {MAX_TURN_BYTES // (1024 * 1024)} MiB in one turn"
            )
        return line

    async def wait(self, timeout: float | None = None) -> int | None:
        try:
            return await asyncio.wait_for(self._proc.wait(), timeout)
        except TimeoutError:
            return None

    async def _pump_stderr(self, reader: asyncio.StreamReader) -> None:
        while True:
            try:
                line = await reader.readline()
            except ValueError:
                with contextlib.suppress(Exception):
                    await reader.read(64 * 1024)
                continue
            except Exception:  # noqa: BLE001 - diagnostics only
                return
            if not line:
                return
            self.stderr.add(line)

    async def finish_stderr(self, timeout: float = 0.5) -> None:
        """Let the stderr reader catch up with a process that just exited."""
        task = self._stderr_task
        if task is None or task.done():
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(task), timeout)

    async def terminate(self, grace_s: float = 2.0) -> None:
        """Stop the whole process group: terminate, wait ``grace_s``, kill."""
        pid = self.pid
        try:
            if self._proc.returncode is None:
                signal_tree(pid, signal.SIGTERM)
                if await self.wait(grace_s) is None:
                    signal_tree(pid, _SIGKILL)
                    await self.wait(2.0)
            elif _IS_POSIX:
                # The CLI exited; whatever it left in its group goes too.
                signal_tree(pid, _SIGKILL)
        finally:
            _live_pids.discard(pid)
            task = self._stderr_task
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            # Close our pipe ends so no transport outlives the event loop.
            stdin = self._proc.stdin
            if stdin is not None:
                with contextlib.suppress(Exception):
                    stdin.close()


_SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)
# Pids of CLIs still running, for the synchronous last-resort sweep.
_live_pids: set[int] = set()


def signal_tree(pid: int, sig: int) -> None:
    """Signal the process group led by ``pid`` (on Windows, its process tree)."""
    if _IS_POSIX:
        try:
            os.killpg(pid, sig)
            return
        except ProcessLookupError:
            return
        except PermissionError:
            pass
        with contextlib.suppress(OSError):
            os.kill(pid, sig)
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(  # noqa: S603 - fixed argv
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )


def kill_all_now() -> None:
    """Kill every CLI still running. Synchronous: safe at interpreter exit."""
    for pid in list(_live_pids):
        signal_tree(pid, _SIGKILL)
        _live_pids.discard(pid)
