"""``tasks.changed``: the queued and running work changed, read ``tasks.active`` again.

The task runtime tells its change listeners when a task is queued, starts,
ends, or a running turn enters or leaves a tool. One ``tasks.changed`` goes
to the Control connections per burst of such changes (debounced like
``activity.changed``).

The frame goes out through ``broadcast_control``, which still reaches an
agent's process- or window-bound shell. So its payload is the reason words
only (``{"reasons": ["running", "tool"]}``): never a session key, a task id,
an agent or a tool name. A client that wants the rows asks ``tasks.active``,
which refuses an agent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

log = structlog.get_logger(__name__)

TASKS_CHANGED = "tasks.changed"
DEBOUNCE_S = 0.25
#: The only words a ``tasks.changed`` payload carries.
REASONS = frozenset({"queued", "running", "finished", "tool"})

Broadcast = Callable[[str, dict[str, Any]], Awaitable[None]]


class TasksBroadcaster:
    """Sends one ``tasks.changed`` per burst of task runtime changes."""

    def __init__(self, loop: asyncio.AbstractEventLoop, broadcast: Broadcast) -> None:
        self._loop = loop
        self._broadcast = broadcast
        self._reasons: set[str] = set()
        self._pending: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._removers: list[Callable[[], None]] = []

    def install(self, task_runtime: Any) -> TasksBroadcaster:
        add = getattr(task_runtime, "add_change_listener", None)
        if callable(add):
            self._removers.append(add(self))
        return self

    def uninstall(self) -> None:
        for remove in self._removers:
            remove()
        self._removers.clear()
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None

    def __call__(self, reason: str) -> None:
        if reason not in REASONS or self._loop.is_closed():
            return
        try:
            self._loop.call_soon_threadsafe(self._on_loop, reason)
        except RuntimeError:
            return

    def _on_loop(self, reason: str) -> None:
        self._reasons.add(reason)
        if self._pending is None:
            self._pending = self._loop.call_later(DEBOUNCE_S, self._flush)

    def _flush(self) -> None:
        self._pending = None
        reasons = sorted(self._reasons)
        self._reasons.clear()
        task = self._loop.create_task(self._deliver({"reasons": reasons}))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _deliver(self, payload: dict[str, Any]) -> None:
        try:
            await self._broadcast(TASKS_CHANGED, payload)
        except Exception:
            log.debug("tasks_broadcast.send_failed", exc_info=True)

    async def drain(self) -> None:
        """Wait for a pending burst to go out (tests, shutdown)."""
        await asyncio.sleep(0)  # let changes handed over by ``call_soon_threadsafe`` land
        if self._pending is not None:
            self._pending.cancel()
            self._flush()
        for _ in range(3):
            await asyncio.sleep(0)
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


def install_tasks_broadcaster(
    task_runtime: Any,
    loop: asyncio.AbstractEventLoop | None = None,
) -> TasksBroadcaster:
    """Push ``tasks.changed`` to the Control connections when *task_runtime*'s work changes."""
    from agentos.gateway.websocket import get_registry

    async def _broadcast(event_name: str, payload: dict[str, Any]) -> None:
        await get_registry().broadcast_control(event_name, payload)

    return TasksBroadcaster(loop or asyncio.get_running_loop(), _broadcast).install(task_runtime)
