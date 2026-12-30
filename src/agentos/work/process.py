"""Starting a program so that a cancel at any moment ends all of it.

asyncio answers a cancel while a process is being started by killing that process alone.
Then it waits until the pipes are closed, and what the process has started by then keeps
them open: a fetch or a push goes on after a stop, and the stop waits for it.

Standard library only.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from typing import Any


async def start(*argv: str, **how: Any) -> tuple[asyncio.subprocess.Process, bool]:
    """A process in a group of its own, and whether the caller was cancelled meanwhile.

    The start goes to its end then, which takes a moment. The caller ends the group as it
    does at a later cancel, and raises :class:`asyncio.CancelledError`. Another cancel
    during the start changes nothing. Raises ``OSError`` when there is no such program.
    """
    starting = asyncio.ensure_future(
        asyncio.create_subprocess_exec(*argv, start_new_session=True, **how)
    )
    cancelled = False
    while not starting.done():
        try:
            await asyncio.wait({starting})
        except asyncio.CancelledError:
            cancelled = True
    if cancelled and starting.exception() is not None:
        raise asyncio.CancelledError
    return starting.result(), cancelled


def kill_group(proc: asyncio.subprocess.Process) -> None:
    """Kill a process that :func:`start` made, with everything it started.

    On Windows, which has no such groups, the process alone.
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
