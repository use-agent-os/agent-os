"""The gateway's side of replies between sessions.

:mod:`agentos.session_messaging.replies` decides what happens to the answer a
request owes; this module gives it what it needs from the gateway: the durable
outbox over session storage, the task runtime, how a turn's answer is read
from a transcript, and the chat channel a person's turn was asked from.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog

from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging import replies as replies_mod
from agentos.session_messaging.outbox import RETENTION_S, DurableOutbox, OutboxWorker
from agentos.session_messaging.replies import ReplyRouter, SendWake

log = structlog.get_logger(__name__)

#: How far back a request's input row is looked for when its answer is read.
_ANSWER_SCAN_ROWS = 500


def _is_request(row: Any, request_key: str) -> bool:
    """Whether transcript *row* is the input the request *request_key* became."""
    provenance = row.get("provenance_envelope") if isinstance(row, dict) else None
    sent = peer_envelope.from_provenance(provenance)
    return sent is not None and sent.idempotency_key == request_key


class _OriginChannelGate:
    """Where a person's turn was asked from, through ``BackgroundCompletionManager``."""

    def __init__(self, completion: Any, runtime_ref: Callable[[], Any]) -> None:
        self._completion = completion
        self._runtime_ref = runtime_ref

    async def capture(self, session_key: str, task_id: str) -> dict[str, Any] | None:
        target = await self._completion.origin_channel_of(
            session_key=session_key, task_id=task_id, task_runtime=self._runtime_ref()
        )
        return target if isinstance(target, dict) else None

    async def deliver_to_origin_channel(
        self, *, session_key: str, target: dict[str, Any], delivery_id: str, send: SendWake
    ) -> Any:
        return await self._completion.deliver_to_origin_channel(
            session_key=session_key,
            target=target,
            delivery_id=delivery_id,
            send=send,
            task_runtime=self._runtime_ref(),
        )


@dataclass(slots=True)
class PeerReplies:
    """The reply router of this gateway and the worker that retries its deliveries."""

    router: ReplyRouter
    worker: OutboxWorker
    storage: Any

    async def on_turn_end(
        self,
        task_id: str,
        session_key: str,
        provenance: dict[str, Any],
        status: str,
        reason: str | None,
    ) -> None:
        """``TaskRuntime``'s turn-end listener."""
        await self.router.on_task_terminal(
            task_id=task_id,
            session_key=session_key,
            provenance=provenance,
            status=status,
            reason=reason,
        )

    async def recover(self) -> None:
        """At boot, once the runtime is up: settle what the previous process left."""
        now_ms = int(time.time() * 1000)
        try:
            await self.router.reconcile(now_ms=now_ms)
        except Exception:  # noqa: BLE001 - the worker still retries pending rows
            log.warning("peer_replies.reconcile_failed", exc_info=True)
        prune = getattr(self.storage, "prune_peer_conversations", None)
        if callable(prune):
            try:
                await prune(now_ms - int(RETENTION_S * 1000))
            except Exception:  # noqa: BLE001 - housekeeping
                log.debug("peer_replies.prune_conversations_failed", exc_info=True)


def build_peer_replies(
    *,
    storage: Any,
    session_manager: Any,
    task_runtime: Any,
    completion_manager: Any | None,
) -> PeerReplies:
    """Wire the reply router for *task_runtime* over *storage*."""
    from agentos.gateway.subagent_announce import answer_to_input
    from agentos.tools.types import ToolAuthority

    async def read_answer(session_key: str, request_key: str) -> str | None:
        # The answer of the turn the request itself started: the rows after
        # the input row carrying the request's key, up to the session's next
        # input. Never "the latest turn": that may be another sender's.
        rows = await session_manager.read_recent_transcript(session_key, _ANSWER_SCAN_ROWS)
        return answer_to_input(rows, lambda row: _is_request(row, request_key))

    outbox = DurableOutbox(storage, replies_mod.KIND)
    router = ReplyRouter(
        outbox,
        runtime=task_runtime,
        sessions=session_manager,
        read_answer=read_answer,
        # A wake whose asking turn is on no record may still be read and
        # answered in text; it runs no tool.
        unknown_ceiling=ToolAuthority(allowed_tools=frozenset(), restricted=True),
        origin_channel=(
            _OriginChannelGate(completion_manager, lambda: task_runtime)
            if completion_manager is not None
            else None
        ),
    )
    return PeerReplies(router=router, worker=OutboxWorker(outbox, router.deliver), storage=storage)
