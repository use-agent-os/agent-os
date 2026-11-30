"""The gateway's daily, idle-only curator pass."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import structlog

log = structlog.get_logger(__name__)

#: Seconds to wait before looking again when a turn is in flight.
BUSY_RETRY_SECONDS = 600.0


class CuratorLoop:
    """Runs :meth:`SkillCurator.run_pass` every ``interval_hours`` while idle.

    ``idle_fn`` says whether no turn is in flight; a busy gateway postpones the
    pass rather than competing with the user. ``sleep`` is injectable so tests
    drive the loop without waiting.
    """

    def __init__(
        self,
        *,
        config_fn: Callable[[], Any],
        curator_fn: Callable[[], Any | None],
        idle_fn: Callable[[], bool],
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self._config_fn = config_fn
        self._curator_fn = curator_fn
        self._idle_fn = idle_fn
        self._sleep = sleep
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def tick(self) -> float:
        """One iteration; returns the seconds to wait before the next."""
        cfg = self._config_fn()
        interval = float(cfg.curator.interval_hours) * 3600.0
        if not cfg.curator.enabled:
            return interval
        if not self._idle_fn():
            return BUSY_RETRY_SECONDS
        curator = self._curator_fn()
        if curator is not None:
            try:
                archived = await asyncio.to_thread(curator.run_pass)
                log.info("learning.curator_pass", archived=[a.name for a in archived])
            except Exception as exc:  # noqa: BLE001 - the loop must survive a bad pass
                log.warning("learning.curator_pass_failed", error=str(exc))
        return interval

    async def _run(self) -> None:
        # The first pass waits a full interval: a gateway that restarts often
        # must not curate on every boot.
        delay = float(self._config_fn().curator.interval_hours) * 3600.0
        while True:
            await self._sleep(delay)
            delay = await self.tick()
