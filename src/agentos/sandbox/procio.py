"""Collect a child's output without waiting on pipes a grandchild holds open.

``proc.communicate()`` returns only once every copy of the stdout and stderr
pipes is closed. A grandchild that inherited them keeps them open after the
child is killed, so a timed-out ``communicate()`` followed by a second
``communicate()`` waited for the grandchild, not the timeout. :func:`collect`
reads both pipes in tasks of their own, stops the process through the
caller's ``terminate`` on timeout, gives the readers a short bounded drain and
then cancels them, whatever still holds the pipes.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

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
        return bytes(self.data).decode("utf-8", errors="replace")


@dataclass
class Collected:
    stdout: CapturedStream
    stderr: CapturedStream
    timed_out: bool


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
    waiter = asyncio.ensure_future(proc.wait())
    try:
        _done, pending = await asyncio.wait({*readers, waiter}, timeout=timeout)
    except asyncio.CancelledError:
        await _cancel({*readers, waiter})
        cleanup = asyncio.ensure_future(terminate(proc))
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(cleanup)
        raise
    if not pending:
        return Collected(out, err, timed_out=False)
    await terminate(proc)
    still_reading = {task for task in readers if not task.done()}
    if still_reading:
        _done, left = await asyncio.wait(still_reading, timeout=DRAIN_GRACE_S)
        await _cancel(left)
    if not waiter.done():
        await _cancel({waiter})
    return Collected(out, err, timed_out=True)


__all__ = ["DRAIN_GRACE_S", "CapturedStream", "Collected", "collect"]
