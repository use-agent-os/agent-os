"""Per-turn glue between the tool loop and the checkpoint store."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import structlog

from agentos.checkpoints.store import (
    CheckpointPolicy,
    CheckpointStore,
    cooldown_reason,
    git_available,
    start_cooldown,
    store_key,
)
from agentos.checkpoints.triggers import mutation_target

log = structlog.get_logger(__name__)


class TurnCheckpointer:
    """Takes at most one snapshot per workspace root per turn, before a mutating call.

    Owned by an ``Agent``; :meth:`begin_turn` resets it. :meth:`before_tool` never
    raises: a checkpoint is a safety net and must not fail the call it guards.
    """

    def __init__(self, policy: CheckpointPolicy, session_key: str | None) -> None:
        self._policy = policy
        self._session = session_key or ""
        self._turn = 0
        self._pending: dict[str, asyncio.Future[None]] = {}

    @property
    def enabled(self) -> bool:
        return self._policy.enabled

    def begin_turn(self, turn: int) -> None:
        self._turn = turn
        self._pending = {}

    async def before_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        workspace: str | Path | None,
    ) -> None:
        if not self._policy.enabled:
            return
        try:
            target = mutation_target(tool_name, arguments, workspace)
            if target is None:
                return
            key = store_key(target.root)
            inflight = self._pending.get(key)
            if inflight is not None:
                await asyncio.shield(inflight)
                return
            future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._pending[key] = future
            try:
                await self._snapshot(key, target.root, tool_name, target.files, target.detail)
            finally:
                future.set_result(None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never fail the tool call
            log.warning("checkpoints.snapshot_failed", tool=tool_name, error=str(exc))

    async def _snapshot(
        self,
        key: str,
        root: Path,
        tool_name: str,
        files: tuple[str, ...],
        detail: str,
    ) -> None:
        reason = cooldown_reason(key)
        if reason is not None:
            log.debug("checkpoints.paused", root=str(root), reason=reason)
            return
        if not git_available():
            start_cooldown(key, RuntimeError("git is not installed"))
            log.info("checkpoints.git_missing")
            return
        store = CheckpointStore(root, self._policy)
        try:
            created = await asyncio.to_thread(
                store.snapshot,
                session=self._session,
                turn=self._turn,
                tool=tool_name,
                files=files,
                detail=detail,
            )
        except Exception as exc:
            start_cooldown(key, exc)
            raise
        if created is not None:
            log.info(
                "checkpoints.created",
                id=created.id,
                tool=tool_name,
                turn=self._turn,
                files=created.files_total,
            )
