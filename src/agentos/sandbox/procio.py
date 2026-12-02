"""Collect a child's output without waiting on pipes a grandchild holds open.

``proc.communicate()`` returns only once every copy of the stdout and stderr
pipes is closed. A grandchild that inherited them keeps them open after the
child is killed, so a timed-out ``communicate()`` followed by a second
``communicate()`` waited for the grandchild, not the timeout. :func:`collect`
reads both pipes in tasks of their own, stops the process through the
caller's ``terminate`` on timeout, gives the readers a short bounded drain and
then cancels them, whatever still holds the pipes.

With a ``cap`` the readers keep at most that many bytes per pipe and count
the rest without holding it, so a command that prints gigabytes costs the
gateway no more memory than the cap. :func:`read_file_capped` does the same
for output a command wrote to a file, and :func:`truncation_marker` is the
line every capped surface appends so the model knows output is missing.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

#: How long the readers may keep draining after a timed-out process is gone.
DRAIN_GRACE_S = 0.25
_CHUNK = 65_536


@dataclass
class CapturedStream:
    """Bytes read from one pipe; at most ``cap`` are kept (``None``: all)."""

    cap: int | None = None
    data: bytearray = field(default_factory=bytearray)
    dropped: int = 0

    @property
    def truncated(self) -> bool:
        return self.dropped > 0

    def feed(self, chunk: bytes) -> None:
        room = len(chunk) if self.cap is None else max(0, self.cap - len(self.data))
        self.data += chunk[:room]
        self.dropped += len(chunk) - min(room, len(chunk))

    async def drain(self, stream: asyncio.StreamReader | None) -> None:
        if stream is None:
            return
        while chunk := await stream.read(_CHUNK):
            self.feed(chunk)

    def text(self) -> str:
        return self.data.decode("utf-8", errors="replace")

    def text_with_marker(self) -> str:
        """The kept text, followed by :func:`truncation_marker` if any was dropped."""
        text = self.text()
        if self.truncated:
            text += truncation_marker(len(self.data), self.dropped)
        return text


def truncation_marker(kept: int, dropped: int) -> str:
    return f"\n[output truncated: kept the first {kept:,} bytes, {dropped:,} more not shown]"


class OutputFile(Protocol):
    def flush(self) -> None: ...
    def seek(self, offset: int, whence: int = ..., /) -> int: ...
    def readinto(self, buffer: bytearray, /) -> int | None: ...


def read_file_capped(file: OutputFile, cap: int) -> CapturedStream:
    """Read at most ``cap`` bytes from the start of ``file``; count the rest."""
    file.flush()
    size = file.seek(0, os.SEEK_END)
    file.seek(0)
    captured = CapturedStream(cap)
    # Straight into the buffer: no second copy of up to ``cap`` bytes.
    captured.data = bytearray(min(cap, size))
    read = file.readinto(captured.data)
    del captured.data[read or 0 :]
    captured.dropped = max(0, size - len(captured.data))
    return captured


@dataclass
class Collected:
    stdout: CapturedStream
    stderr: CapturedStream
    timed_out: bool
    #: The process exited on its own, but something it started still held its
    #: output open after :data:`DRAIN_GRACE_S`; reading stopped there.
    incomplete: bool = False

    def stderr_with_notes(self) -> str:
        """stderr with its truncation marker, then :data:`INCOMPLETE_NOTE` if set."""
        text = self.stderr.text_with_marker()
        if self.incomplete:
            text += f"\n{INCOMPLETE_NOTE}" if text else INCOMPLETE_NOTE
        return text


#: The line a caller appends when :attr:`Collected.incomplete` is set.
INCOMPLETE_NOTE = (
    "[output may be incomplete: the command exited, but a process it started "
    "still held its output open]"
)


async def terminate_process_group(proc: asyncio.subprocess.Process, *, grace: float = 2.0) -> None:
    """POSIX: ``SIGTERM`` the group ``proc`` leads, ``SIGKILL`` it after ``grace``."""
    os_mod = cast(Any, os)
    signal_mod = cast(Any, signal)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os_mod.killpg(proc.pid, signal_mod.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os_mod.killpg(proc.pid, signal_mod.SIGKILL)
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()


async def _feed_stdin(proc: asyncio.subprocess.Process, data: bytes) -> None:
    if proc.stdin is None:
        return
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        proc.stdin.write(data)
        await proc.stdin.drain()
    proc.stdin.close()


async def _cancel(tasks: set[asyncio.Future[Any]]) -> None:
    for task in tasks:
        task.cancel()
    for task in tasks:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


async def collect(
    proc: asyncio.subprocess.Process,
    *,
    timeout: float,
    terminate: Callable[[asyncio.subprocess.Process], Awaitable[None]],
    cap: int | None = None,
    stdin: bytes | None = None,
) -> Collected:
    """Read ``proc``'s stdout and stderr until EOF and exit, or ``timeout``.

    When the process exits first, the readers get :data:`DRAIN_GRACE_S` to
    reach EOF; if something it left running still holds a pipe, reading stops
    there and the result is marked ``incomplete``, not timed out.

    On timeout, ``terminate(proc)`` stops the process (and whatever group it
    leads), the readers get :data:`DRAIN_GRACE_S` to pick up what is left,
    and are then cancelled. On cancellation the process is terminated too,
    shielded so a second cancellation cannot interrupt the kill.
    """
    out = CapturedStream(cap)
    err = CapturedStream(cap)
    readers: set[asyncio.Future[Any]] = {
        asyncio.ensure_future(out.drain(proc.stdout)),
        asyncio.ensure_future(err.drain(proc.stderr)),
    }
    if stdin is not None:
        readers.add(asyncio.ensure_future(_feed_stdin(proc, stdin)))
    waiter = asyncio.ensure_future(_exited(proc))
    try:
        await asyncio.wait({waiter}, timeout=timeout)
        if waiter.done():
            # Exited on its own. What it printed is in the pipes; anything
            # still holding them open is a leftover, which must not turn a
            # finished command into a timed-out one.
            _done, left = await asyncio.wait(readers, timeout=DRAIN_GRACE_S)
            if left:
                await _cancel(left)
            return Collected(out, err, timed_out=False, incomplete=bool(left))
    except asyncio.CancelledError:
        await _cancel({*readers, waiter})
        cleanup = asyncio.ensure_future(terminate(proc))
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(cleanup)
        raise
    await terminate(proc)
    still_reading = {task for task in readers if not task.done()}
    if still_reading:
        _done, left = await asyncio.wait(still_reading, timeout=DRAIN_GRACE_S)
        await _cancel(left)
    if not waiter.done():
        await _cancel({waiter})
    return Collected(out, err, timed_out=True)


async def _exited(proc: asyncio.subprocess.Process) -> int:
    """Wait until *proc* exited, whoever still holds its pipes.

    ``proc.wait()`` may not return before the pipes close on every Python
    version; ``returncode`` is set as soon as the child is reaped.
    """
    delay = 0.005
    while proc.returncode is None:
        await asyncio.sleep(delay)
        delay = min(delay * 2, 0.02)
    return proc.returncode


__all__ = [
    "DRAIN_GRACE_S",
    "INCOMPLETE_NOTE",
    "CapturedStream",
    "Collected",
    "OutputFile",
    "collect",
    "read_file_capped",
    "terminate_process_group",
    "truncation_marker",
]
