"""The gateway's side of replies between sessions.

:mod:`agentos.session_messaging.replies` decides what happens to the answer a
request owes; this module gives it what it needs from the gateway: the durable
outbox over session storage, the task runtime, how a turn's answer is read
from a transcript, and the chat channel a person's turn was asked from.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from agentos.gateway.peer_requeue import (
    STOPPED_UNDER_REASONS,
    requeue_unstarted,
    unstarted_peer_message,
)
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


class HeldForResumeError(RuntimeError):
    """A wake is not queued yet: its session is resuming an interrupted turn."""

    def __init__(self, session_key: str) -> None:
        super().__init__(f"held: '{session_key}' is resuming a turn a restart interrupted")


@dataclass(slots=True)
class PeerReplies:
    """The reply router of this gateway and the worker that retries its deliveries."""

    router: ReplyRouter
    worker: OutboxWorker
    storage: Any
    #: For queueing again what a restart found unstarted (``peer_requeue``).
    runtime: Any = None
    sessions: Any = None
    #: The gateway's ``TurnRecovery``, once there is one.
    turn_recovery_ref: Callable[[], Any] | None = None
    _waits: set[asyncio.Task[None]] = field(default_factory=set)
    _stopped: bool = False

    async def start(self) -> None:
        """At boot: :meth:`recover`, then start retrying what is pending.

        In that order. The worker's wakes are turns on the asking sessions: one
        queued before the boot's recovery scan has looked at such a session
        would stand as newer work than the turn a restart interrupted there,
        and that turn would not be resumed.
        """
        try:
            await self.recover()
        finally:
            if not self._stopped:
                self.worker.start()

    def _recovery(self) -> Any:
        return self.turn_recovery_ref() if self.turn_recovery_ref else None

    async def deliver(self, row: dict[str, Any], report: Any) -> None:
        """The outbox worker's ``deliver``: a wake waits for its session's resume.

        A reply to a session whose interrupted turn is being resumed is
        queued behind that resume, like a message another session had queued
        there: the row stays pending and is retried.
        """
        recovery = self._recovery()
        recovering = getattr(recovery, "is_recovering", None)
        if callable(recovering) and recovering(str(row.get("dest_session_key") or "")):
            raise HeldForResumeError(str(row.get("dest_session_key")))
        await self.router.deliver(row, report)

    async def on_turn_end(
        self,
        task_id: str,
        session_key: str,
        provenance: dict[str, Any],
        status: str,
        reason: str | None,
    ) -> None:
        """``TaskRuntime``'s turn-end listener."""
        if status == "abandoned" and reason in STOPPED_UNDER_REASONS:
            if await self._never_started(task_id):
                # The gateway is stopping and this message's turn never began:
                # the next boot queues it again (``recover``). Answering its
                # sender "abandoned" now would answer a request that still runs.
                return
        await self.router.on_task_terminal(
            task_id=task_id,
            session_key=session_key,
            provenance=provenance,
            status=status,
            reason=reason,
        )

    async def _never_started(self, task_id: str) -> bool:
        status = getattr(self.runtime, "status", None)
        if not callable(status):
            return False
        try:
            record = await status(task_id)
        except Exception:  # noqa: BLE001 - unknown: treat it as a turn that ran
            return False
        return unstarted_peer_message(record) is not None

    async def recover(self) -> None:
        """At boot, once the runtime is up: settle what the previous process left.

        First the messages it left queued are queued again; then the requests
        whose turn did end (or was cut short) are answered. In that order: a
        request queued again is not answered as abandoned.
        """
        now_ms = int(time.time() * 1000)
        held: set[str] = set()
        if self.runtime is not None and self.sessions is not None:
            outcome = await requeue_unstarted(
                storage=self.storage,
                runtime=self.runtime,
                sessions=self.sessions,
                now_ms=now_ms,
                queued=self.router.queued,
                gave_up=self.router.settle_if_ended,
                turn_recovery=self._recovery(),
                spawn=self._in_background,
                owed=self.router.outbox.get,
            )
            # Held behind a resume, or left for the next boot: not answered now.
            held = outcome.held | outcome.left
        try:
            await self.router.reconcile(now_ms=now_ms, skip=held)
        except Exception:  # noqa: BLE001 - the worker still retries pending rows
            log.warning("peer_replies.reconcile_failed", exc_info=True)
        prune = getattr(self.storage, "prune_peer_conversations", None)
        if callable(prune):
            try:
                await prune(now_ms - int(RETENTION_S * 1000))
            except Exception:  # noqa: BLE001 - housekeeping
                log.debug("peer_replies.prune_conversations_failed", exc_info=True)

    def _in_background(self, work: Any) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.get_running_loop().create_task(
            work, name="peer-requeue-wait"
        )
        self._waits.add(task)
        task.add_done_callback(self._waits.discard)
        return task

    async def stop_waits(self) -> None:
        """Stop the requeues still waiting for a resume; the next boot finds their rows."""
        self._stopped = True
        waits = list(self._waits)
        for task in waits:
            task.cancel()
        for task in waits:
            with contextlib.suppress(BaseException):
                await task


def build_peer_replies(
    *,
    storage: Any,
    session_manager: Any,
    task_runtime: Any,
    completion_manager: Any | None,
    turn_recovery_ref: Callable[[], Any] | None = None,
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
    peers = PeerReplies(
        router=router,
        worker=OutboxWorker(outbox, router.deliver),
        storage=storage,
        runtime=task_runtime,
        sessions=session_manager,
        turn_recovery_ref=turn_recovery_ref,
    )
    peers.worker = OutboxWorker(outbox, peers.deliver)
    return peers
