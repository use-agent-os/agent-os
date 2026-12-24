"""Getting the answer to a request back to the session that asked.

A ``request`` (:mod:`agentos.session_messaging.envelope`) owes its sender an
answer: what the target's turn said, or how that turn ended when it said
nothing. The answer reaches the sender exactly once, one of two ways:

* **inline**: the sending turn is still waiting (``sessions_send`` with
  ``wait_seconds``, ``sessions_yield(task_id=...)``) and takes the answer as
  its tool result;
* **as a wake**: nobody is waiting any more, so the answer is queued on the
  sender's session as a ``reply`` turn, under the authority the sending turn
  had.

Each request is one row of the durable outbox (kind ``peer_reply``), recorded
*before* the request is queued. Both ways leave ``awaiting`` with a
conditional update, so a waiter and the end of the target's turn racing for
one answer cannot both win, and a restart between the answer and its delivery
loses nothing: the row is still there for the next boot.

The answer is the one of the request's own turn. It is read by the request's
idempotency key (the turn's input row carries it), never as "the latest turn
of the session": the target may have run other senders' turns by the time
anyone reads. It is written on the row as the turn ends, while the target's
next turn cannot have started. An answer that cannot be matched to its
request is not guessed: the sender is told how the turn ended and where to
read.

Recording happens on the path that ends the target's turn; handing the reply
over (the wake's ceiling, queueing, a chat post) does not: it runs off that
path under a time limit, and the outbox worker retries what it leaves.

A sender that is a subagent run takes answers inline only. Its run ends with
its report to its parent; an answer arriving after that has no turn to go to,
and its row is dropped when the run ends.

This module imports nothing from the rest of agentos. The runtime, the session
manager, how an answer is read from a transcript and how a chat channel is
reached are passed in.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import Any, Protocol

import structlog

from . import envelope as envelope_mod
from .envelope import PeerEnvelope
from .outbox import AWAITING, Delivery, DurableOutbox, Report
from .policy import lifecycle_denial, row_field, superseded_denial

log = structlog.get_logger(__name__)

#: The outbox kind of a reply owed to a requesting session.
KIND = "peer_reply"
#: An answer longer than this is cut when it is handed back.
REPLY_MAX_CHARS = 16000
#: Task statuses after which nothing more will come of a request.
TERMINAL_STATUSES = frozenset(
    {"succeeded", "failed", "cancelled", "timeout", "abandoned", "blocked"}
)
#: A request recorded but never queued is given this long before boot drops it.
UNQUEUED_GRACE_MS = 60_000

REASON_NOT_QUEUED = "not_queued"
REASON_REQUESTER_RUN_ENDED = "requester_run_ended"
REASON_REQUESTER_GONE = "requester_gone"
REASON_REQUESTER_CLOSED = "requester_closed"
#: The asking child was replaced by a retry: a turn there would run next to the new attempt.
REASON_REQUESTER_SUPERSEDED = "requester_superseded"
REASON_REQUESTER_RESET = "requester_reset"
REASON_REQUESTER_TURN_UNKNOWN = "requester_turn_unknown"
REASON_WITHDRAWN_BY_SENDER = "withdrawn_by_sender"
#: In the answer to a request whose task is on no record any more.
REASON_TASK_RECORD_GONE = "no record of its turn is left, so its outcome is not known"

#: Reading a turn's answer as it ends may take this long; past it the answer
#: is read when it is handed over.
RECORD_TIMEOUT_S = 10.0
#: One attempt to hand a staged reply over; the worker retries past it.
DELIVER_TIMEOUT_S = 30.0

#: Reads the answer the turn a request started gave: ``(target session, the
#: request's idempotency key)`` to its text, ``""`` when the turn said nothing,
#: ``None`` when the transcript no longer shows which turn that was.
ReadAnswer = Callable[[str, str], Awaitable[str | None]]
#: Queues the wake turn, streaming to the sink it is given; returns the task handle.
SendWake = Callable[[Any], Awaitable[Any]]


class ReplyRuntime(Protocol):
    """What replies need of the task runtime."""

    async def send(
        self,
        session_key: str,
        message: str,
        provenance: dict[str, Any] | None = None,
        stream_event_sink: Any = None,
        *,
        idempotency_key: str | None = None,
        authority: Any = None,
        owner_turn_id: str | None = None,
    ) -> Any: ...

    async def status(self, task_id: str) -> Any: ...

    async def wait_inline(
        self, task_id: str, *, waiter_task_id: str | None, timeout: float | None = None
    ) -> Any: ...

    async def task_ceiling(self, task_id: str) -> Any:
        """The ceiling the turn ran under (``None``: it had none).

        Raises ``LookupError`` when no such turn is on record.
        """
        ...


class ReplySessions(Protocol):
    async def get_session(self, session_key: str) -> Any: ...


class OriginChannel(Protocol):
    """The chat channel a turn was asked from, for the one case a wake's answer goes there."""

    async def capture(self, session_key: str, task_id: str) -> dict[str, Any] | None:
        """Where the turn *task_id* answers, when that is a chat channel."""
        ...

    async def deliver_to_origin_channel(
        self, *, session_key: str, target: dict[str, Any], delivery_id: str, send: SendWake
    ) -> Any:
        """Queue the wake through *send* and post its answer to *target* when it ends."""
        ...


@dataclass(frozen=True, slots=True)
class Reply:
    """The answer to a request, as its sender gets it."""

    #: How the target's turn ended (a task status).
    status: str
    text: str
    truncated: bool = False


def delivery_id_of(request: PeerEnvelope) -> str | None:
    """The outbox row of *request*; ``None`` when the envelope owes no reply."""
    if (
        request.message_kind != envelope_mod.REQUEST
        or request.reply_to is None
        or not request.idempotency_key
    ):
        return None
    return f"{KIND}:{request.idempotency_key}"


def _status_of(record: Any) -> str:
    status = row_field(record, "status")
    return str(getattr(status, "value", status) or "")


def request_key_of(delivery_id: str) -> str:
    """The idempotency key of the request the outbox row *delivery_id* stands for."""
    return delivery_id[len(KIND) + 1 :]


def reply_text(status: str, answer: str | None, *, reason: str | None = None) -> tuple[str, bool]:
    """What the sender reads, and whether the answer was cut."""
    if status == "succeeded":
        if answer is None:
            return (
                "[The session finished the request, but its answer can no longer be told"
                " apart from its other turns. Read it with sessions_history.]",
                False,
            )
        if not answer.strip():
            return "(The session finished the request without a text answer.)", False
        if len(answer) > REPLY_MAX_CHARS:
            cut = answer[:REPLY_MAX_CHARS]
            return (
                f"{cut}\n\n[Answer cut at {REPLY_MAX_CHARS} characters; read the rest with"
                " sessions_history.]",
                True,
            )
        return answer, False
    detail = f" ({reason})" if reason else ""
    return f"[No answer: the request ended as {status or 'unknown'}{detail}.]", False


class ReplyRouter:
    """Records the replies requests owe and hands each one over once."""

    def __init__(
        self,
        outbox: DurableOutbox,
        *,
        runtime: ReplyRuntime,
        sessions: ReplySessions,
        read_answer: ReadAnswer,
        origin_channel: OriginChannel | None = None,
        unknown_ceiling: Any = None,
        record_timeout_s: float = RECORD_TIMEOUT_S,
        deliver_timeout_s: float = DELIVER_TIMEOUT_S,
    ) -> None:
        """*unknown_ceiling* is the authority of a wake whose asking turn is on no
        record (the narrowest there is); without one such a wake is dropped."""
        if outbox.kind != KIND:
            raise ValueError(f"the reply router needs the {KIND!r} outbox")
        self._outbox = outbox
        self._runtime = runtime
        self._sessions = sessions
        self._read_answer = read_answer
        self._origin_channel = origin_channel
        self._unknown_ceiling = unknown_ceiling
        self._record_timeout_s = record_timeout_s
        self._deliver_timeout_s = deliver_timeout_s
        #: Deliveries a turn is waiting on inline right now, with how many waits.
        self._inline: dict[str, int] = {}
        #: Who waits inline on whom: waiting session -> target session -> waits.
        self._waits: dict[str, dict[str, int]] = {}
        #: Requesting tasks of this process whose replies are inline only.
        self._inline_only_requesters: set[str] = set()
        #: Requests their own sender is taking back right now: the end of
        #: such a task is not answered.
        self._withdrawing: set[str] = set()
        self._background: set[asyncio.Task[None]] = set()

    @property
    def outbox(self) -> DurableOutbox:
        return self._outbox

    # ── recording a request ──────────────────────────────────────────────────

    async def capture_origin_channel(self, session_key: str, task_id: str) -> dict[str, Any] | None:
        if self._origin_channel is None:
            return None
        try:
            return await self._origin_channel.capture(session_key, task_id)
        except Exception:  # noqa: BLE001 - the reply still reaches the session
            log.warning("peer_reply.origin_channel_capture_failed", exc_info=True)
            return None

    async def register(
        self,
        request: PeerEnvelope,
        *,
        inline_only: bool = False,
        origin_channel: dict[str, Any] | None = None,
    ) -> str:
        """Record that *request* owes its sender a reply; returns the delivery id.

        Call before the request is queued: its turn may end before the queueing
        call returns, and the end must find the row.
        """
        delivery_id = delivery_id_of(request)
        if delivery_id is None or request.reply_to is None or not request.target_session_key:
            raise ValueError("only a request with a reply_to owes a reply")
        await self._outbox.expect(
            Delivery(
                delivery_id=delivery_id,
                source_session_key=request.target_session_key,
                dest_session_key=request.reply_to.session_key,
                dest_session_id=request.reply_to.session_id,
                dest_task_id=request.reply_to.task_id,
                payload={
                    "request": request.to_provenance(),
                    "inline_only": inline_only,
                    "origin_channel": origin_channel,
                },
            )
        )
        if inline_only and request.reply_to.task_id:
            self._inline_only_requesters.add(request.reply_to.task_id)
        return delivery_id

    async def queued(self, delivery_id: str, request_task_id: str) -> None:
        """Note the task the request became (for a wait by task id, and for boot)."""
        row = await self._outbox.get(delivery_id)
        if row is None or row.get("state") != AWAITING:
            return
        payload = dict(row.get("payload") or {})
        payload["request_task_id"] = request_task_id
        await self._outbox.annotate(delivery_id, payload)

    async def not_queued(self, delivery_id: str) -> None:
        """The request was refused: no reply is owed."""
        await self._outbox.drop(delivery_id, reason=REASON_NOT_QUEUED)

    # ── a sender taking its own request back ─────────────────────────────────

    def sender_withdraws(self, delivery_id: str) -> None:
        """The request's own sender is withdrawing it: hold its answer back.

        Withdrawing ends the request's task, and that end would be answered
        ("the request ended as cancelled") to the very session that withdrew
        it. Follow with :meth:`withdrawn` or :meth:`sender_keeps`.
        """
        self._withdrawing.add(delivery_id)

    def sender_keeps(self, delivery_id: str) -> None:
        """The withdrawal did not happen (the turn already runs): the reply stays owed."""
        self._withdrawing.discard(delivery_id)
        self._in_background(self._settle_if_ended(delivery_id))

    async def withdrawn(self, delivery_id: str) -> None:
        """The sender took the request back: no reply is owed."""
        self._withdrawing.discard(delivery_id)
        await self._outbox.drop(delivery_id, reason=REASON_WITHDRAWN_BY_SENDER)

    # ── waiting inline ───────────────────────────────────────────────────────

    def would_wait_in_a_circle(self, waiter_session_key: str, target_session_key: str) -> bool:
        """Whether *target* (or a session it waits on) is itself waiting on *waiter*.

        A turn that waited then would wait on a turn that waits on it. Two
        kinds of wait count: for a reply (:meth:`wait`), and a turn's wait,
        inside itself, for the children it spawned (the runtime's
        ``sessions_awaited_inline_by``).
        """
        if waiter_session_key == target_session_key:
            return True
        for_children = getattr(self._runtime, "sessions_awaited_inline_by", None)
        seen: set[str] = set()
        frontier = [target_session_key]
        while frontier:
            current = frontier.pop()
            if current == waiter_session_key:
                return True
            if current in seen:
                continue
            seen.add(current)
            frontier.extend(self._waits.get(current, ()))
            if callable(for_children):
                frontier.extend(for_children(current))
        return False

    def enter_wait(self, delivery_id: str, waiter: str | None, target: str | None) -> None:
        """List a wait before its request is queued; :meth:`wait` (``listed``) ends it.

        A turn that ends before the sender starts waiting must still leave its
        answer to that sender, not queue it as a wake.
        """
        self._enter_wait(delivery_id, waiter, target)

    def leave_wait(self, delivery_id: str, waiter: str | None, target: str | None) -> None:
        """End a listed wait that never reached :meth:`wait` (the request was refused)."""
        self._leave_wait(delivery_id, waiter, target)

    def _enter_wait(self, delivery_id: str, waiter: str | None, target: str | None) -> None:
        self._inline[delivery_id] = self._inline.get(delivery_id, 0) + 1
        if waiter and target:
            targets = self._waits.setdefault(waiter, {})
            targets[target] = targets.get(target, 0) + 1

    def _leave_wait(self, delivery_id: str, waiter: str | None, target: str | None) -> None:
        left = self._inline.get(delivery_id, 0) - 1
        if left > 0:
            self._inline[delivery_id] = left
        else:
            self._inline.pop(delivery_id, None)
        if waiter and target:
            targets = self._waits.get(waiter, {})
            remaining = targets.get(target, 0) - 1
            if remaining > 0:
                targets[target] = remaining
            else:
                targets.pop(target, None)
                if not targets:
                    self._waits.pop(waiter, None)

    async def wait(
        self,
        delivery_id: str,
        *,
        request_task_id: str,
        target_session_key: str,
        waiter_session_key: str | None,
        waiter_task_id: str | None,
        timeout: float,
        listed: bool = False,
    ) -> Reply | None:
        """Wait up to *timeout* seconds for the request's turn and take its answer.

        ``None`` when the turn has not ended in time, or when the answer was
        handed over another way meanwhile: it then arrives (or arrived) as a
        wake, unless the sender takes replies inline only.
        """
        if not listed:
            self._enter_wait(delivery_id, waiter_session_key, target_session_key)
        ended: Any = None
        kept: dict[str, Any] = {}
        claimed = False
        try:
            try:
                ended = await self._runtime.wait_inline(
                    request_task_id, waiter_task_id=waiter_task_id, timeout=timeout
                )
            except TimeoutError:
                ended = None
            if ended is not None and _status_of(ended) in TERMINAL_STATUSES:
                # Taken while this wait is still listed: the end of the turn
                # only records the answer for a listed waiter, so nothing
                # stages it between the turn's end and this claim.
                row = await self._outbox.get(delivery_id)
                kept = (row or {}).get("payload") or {}
                claimed = await self._outbox.claim(delivery_id)
        finally:
            self._leave_wait(delivery_id, waiter_session_key, target_session_key)
            if not claimed:
                # The turn may have ended while this wait stood in for its
                # delivery (the wait timed out in the same instant, or was cut
                # short): settle it now, off this call's path.
                self._in_background(self._settle_if_ended(delivery_id))
        if not claimed:
            return None
        status = _status_of(ended)
        if isinstance(kept.get("reply"), str):
            # Written as the turn ended.
            return Reply(
                status=str(kept.get("status") or status),
                text=kept["reply"],
                truncated=bool(kept.get("truncated")),
            )
        # This wait was woken before the turn's end was recorded: read the
        # request's own turn (by its key, whatever the session ran since).
        text, truncated = await self._text_for(
            target_session_key, request_key_of(delivery_id), status, _reason_of(ended)
        )
        return Reply(status=status, text=text, truncated=truncated)

    async def find_awaiting(
        self, request_task_id: str, *, waiter_session_key: str
    ) -> dict[str, Any] | None:
        """The reply *waiter* is still owed for the request task *request_task_id*."""
        for row in await self._outbox.awaiting(dest_session_key=waiter_session_key):
            payload = row.get("payload") or {}
            if payload.get("request_task_id") == request_task_id:
                return row
        return None

    # ── the end of a turn ────────────────────────────────────────────────────

    async def on_task_terminal(
        self,
        *,
        task_id: str,
        session_key: str,
        provenance: Any,
        status: str,
        reason: str | None = None,
    ) -> None:
        """A turn ended: hand over the reply it owes, drop the replies it can no longer take."""
        if task_id in self._inline_only_requesters:
            self._inline_only_requesters.discard(task_id)
            await self._drop_replies_to(session_key, task_id)
        request = envelope_mod.from_provenance(provenance)
        delivery_id = delivery_id_of(request) if request is not None else None
        if delivery_id is not None:
            await self._settle(
                delivery_id,
                task_id=task_id,
                status=status,
                reason=reason,
                read_within=self._record_timeout_s,
            )

    async def _drop_replies_to(self, session_key: str, task_id: str) -> None:
        """The run *task_id* ended: nobody is left to take the answers it could only take inline.

        Each such request that still waits its turn is taken back with its
        reply, so the asked session does not work on a question nobody will
        hear the answer to. One whose turn already runs is left to finish.
        """
        withdraw = getattr(self._runtime, "withdraw", None)
        for row in await self._outbox.awaiting(dest_session_key=session_key):
            payload = row.get("payload") or {}
            if row.get("dest_task_id") == task_id and payload.get("inline_only"):
                await self._outbox.drop(row["delivery_id"], reason=REASON_REQUESTER_RUN_ENDED)
                request_task_id = payload.get("request_task_id")
                if not callable(withdraw) or not isinstance(request_task_id, str):
                    continue
                try:
                    await withdraw(request_task_id, session_key=row.get("source_session_key"))
                except Exception:  # noqa: BLE001 - the reply is dropped either way
                    log.debug(
                        "peer_replies.withdraw_failed",
                        request_task_id=request_task_id,
                        exc_info=True,
                    )

    async def settle_if_ended(self, delivery_id: str) -> None:
        """Answer the request of *delivery_id* if the task standing for it has ended."""
        await self._settle_if_ended(delivery_id)

    async def _settle_if_ended(self, delivery_id: str) -> None:
        row = await self._outbox.get(delivery_id)
        if row is None or row.get("state") != AWAITING:
            return
        task_id = (row.get("payload") or {}).get("request_task_id")
        if not isinstance(task_id, str) or not task_id:
            return
        try:
            record = await self._runtime.status(task_id)
        except KeyError:
            # No record of the task is left (pruned): how it ended will never
            # be known. Say so once, instead of leaving the asker waiting
            # until the row is pruned in silence.
            await self._settle(
                delivery_id, task_id=task_id, status="unknown", reason=REASON_TASK_RECORD_GONE
            )
            return
        status = _status_of(record)
        if status in TERMINAL_STATUSES:
            await self._settle(
                delivery_id, task_id=task_id, status=status, reason=_reason_of(record)
            )

    async def _settle(
        self,
        delivery_id: str,
        *,
        task_id: str,
        status: str,
        reason: str | None,
        read_within: float | None = None,
    ) -> None:
        """The request's turn ended: write its answer on the row, then leave it
        to the sender's wait or stage it as a wake.

        Called on the path that ends the target's turn (*read_within* bounds
        the read there), after a wait ran out, and at boot. Only the record is
        made here; the hand-over runs off this call's path.
        """
        if delivery_id in self._withdrawing:
            return  # its sender decides (``withdrawn`` / ``sender_keeps``)
        row = await self._outbox.get(delivery_id)
        if row is None or row.get("state") != AWAITING:
            return
        payload = dict(row.get("payload") or {})
        if not isinstance(payload.get("reply"), str):
            # Not yet recorded (an earlier call may have: a wait that ran out
            # after the turn's end settles the same row again).
            try:
                text, truncated = await asyncio.wait_for(
                    self._text_for(
                        row["source_session_key"], request_key_of(delivery_id), status, reason
                    ),
                    read_within,
                )
            except TimeoutError:
                # Read off this path instead: by the request's key the answer
                # is the same one later.
                log.warning("peer_reply.record_timed_out", delivery_id=delivery_id)
                self._in_background(self._settle_if_ended(delivery_id))
                return
            payload.update(
                {
                    "request_task_id": task_id,
                    "status": status,
                    "reply": text,
                    "truncated": truncated,
                }
            )
        if self._inline.get(delivery_id) or payload.get("inline_only"):
            # A waiter is on it, or only its sender's own wait may take it
            # (``sessions_yield(task_id=...)``): the answer stays on the row.
            await self._outbox.annotate(delivery_id, payload)
            return
        staged = Delivery(
            delivery_id=delivery_id,
            source_session_key=row["source_session_key"],
            source_task_id=row.get("source_task_id"),
            dest_session_key=row["dest_session_key"],
            dest_session_id=row.get("dest_session_id"),
            dest_task_id=row.get("dest_task_id"),
            payload=payload,
        )
        if not await self._outbox.stage(staged):
            return
        self._in_background(self._hand_over({**row, "payload": payload}))

    async def _hand_over(self, row: dict[str, Any]) -> None:
        """One bounded attempt to deliver a reply just staged; the worker has the rest."""
        report = self._outbox.reporter(row["delivery_id"])
        try:
            await asyncio.wait_for(self.deliver(row, report), self._deliver_timeout_s)
        except TimeoutError:
            await report(TimeoutError(f"not delivered within {self._deliver_timeout_s:g}s"))
        except Exception as exc:  # noqa: BLE001 - recorded; the worker retries
            await report(exc)

    async def _text_for(
        self, target_session_key: str, request_key: str, status: str, reason: str | None
    ) -> tuple[str, bool]:
        answer: str | None = ""
        if status == "succeeded":
            try:
                answer = await self._read_answer(target_session_key, request_key)
            except Exception:  # noqa: BLE001 - an unreadable answer is not guessed
                log.warning("peer_reply.read_answer_failed", exc_info=True)
                answer = None
        return reply_text(status, answer, reason=reason)

    # ── delivering a wake ────────────────────────────────────────────────────

    async def deliver(self, row: dict[str, Any], report: Report) -> None:
        """Queue the staged reply *row* on its sender's session.

        The outbox worker's ``deliver``.
        """
        delivery_id = row["delivery_id"]
        payload = row.get("payload") or {}
        request = envelope_mod.from_provenance(payload.get("request"))
        dest = row["dest_session_key"]
        gone = await self._requester_gone(dest, row.get("dest_session_id"))
        if request is None:
            gone = gone or "unreadable_request"
        if gone is not None or request is None:
            await self._outbox.drop(delivery_id, reason=gone or "unreadable_request")
            return
        reply = PeerEnvelope(
            message_kind=envelope_mod.REPLY,
            source_session_key=request.target_session_key,
            source_task_id=payload.get("request_task_id"),
            target_session_key=dest,
            target_session_id=row.get("dest_session_id"),
            conversation_id=request.conversation_id,
            hop=request.hop + 1,
            in_reply_to=payload.get("request_task_id"),
            idempotency_key=delivery_id,
            source_tool=request.source_tool,
        )
        dest_task_id = row.get("dest_task_id")
        # The wake runs with what the asking turn was allowed, whatever the
        # session's own route would grant. A ledger error propagates: the
        # delivery is retried rather than sent without the ceiling it owes.
        # A turn that is on no record (its ledger row pruned) is not a turn
        # without a ceiling: its wake gets the narrowest one, or is dropped.
        authority = None
        if dest_task_id:
            try:
                authority = await self._runtime.task_ceiling(dest_task_id)
            except LookupError:
                if self._unknown_ceiling is None:
                    await self._outbox.drop(delivery_id, reason=REASON_REQUESTER_TURN_UNKNOWN)
                    return
                authority = self._unknown_ceiling
        text = str(payload.get("reply") or "")

        # The reply follows from the turn that asked: when that was a console
        # turn of yours, the runtime builds this one from its route, as it
        # does the wake of a child that turn spawned. *authority* still bounds it.
        asked_by = {"owner_turn_id": dest_task_id} if dest_task_id else {}

        async def send(sink: Any = None) -> Any:
            return await self._runtime.send(
                dest,
                text,
                provenance=reply.to_provenance(),
                stream_event_sink=sink,
                idempotency_key=delivery_id,
                authority=authority,
                **asked_by,
            )

        target = payload.get("origin_channel")
        if isinstance(target, dict) and self._origin_channel is not None:
            await self._origin_channel.deliver_to_origin_channel(
                session_key=dest, target=target, delivery_id=delivery_id, send=send
            )
        else:
            await send()
        await report(None)

    async def _requester_gone(self, session_key: str, session_id: Any) -> str | None:
        session = await self._sessions.get_session(session_key)
        if session is None:
            return REASON_REQUESTER_GONE
        if lifecycle_denial(session_key, session) is not None:
            return REASON_REQUESTER_CLOSED
        if superseded_denial(session_key, session) is not None:
            return REASON_REQUESTER_SUPERSEDED
        current = row_field(session, "session_id")
        if session_id and current and current != session_id:
            return REASON_REQUESTER_RESET
        return None

    # ── boot ─────────────────────────────────────────────────────────────────

    async def reconcile(self, *, now_ms: int, skip: Collection[str] = ()) -> None:
        """Settle what a previous process left ``awaiting``.

        A reply only a waiting turn could take has no waiter left. A request
        whose turn already ended (abandoned by the restart, or ended just
        before it) is answered with what its own turn said, or with how it
        ended. One never queued is dropped. The deliveries in *skip* are left
        as they are: their request is about to be queued again
        (:meth:`queued`), or given up (:meth:`settle_if_ended`).
        """
        for row in await self._outbox.awaiting(limit=1000):
            delivery_id = row["delivery_id"]
            if delivery_id in skip:
                continue
            payload = row.get("payload") or {}
            try:
                if payload.get("inline_only"):
                    await self._outbox.drop(delivery_id, reason=REASON_REQUESTER_RUN_ENDED)
                elif not payload.get("request_task_id"):
                    if now_ms - int(row.get("created_at") or 0) >= UNQUEUED_GRACE_MS:
                        await self._outbox.drop(delivery_id, reason=REASON_NOT_QUEUED)
                else:
                    await self._settle_if_ended(delivery_id)
            except Exception:  # noqa: BLE001 - one row never blocks the rest
                log.warning("peer_reply.reconcile_failed", delivery_id=delivery_id, exc_info=True)

    # ── housekeeping ─────────────────────────────────────────────────────────

    def _in_background(self, work: Awaitable[None]) -> None:
        async def _run() -> None:
            try:
                await work
            except Exception:  # noqa: BLE001 - boot reconcile and the worker cover it
                log.warning("peer_reply.settle_failed", exc_info=True)

        task = asyncio.get_running_loop().create_task(_run(), name="peer-reply-settle")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def drain(self) -> None:
        """Wait for settles started off a caller's path (tests, shutdown)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)


def _reason_of(record: Any) -> str | None:
    for name in ("error_message", "terminal_reason"):
        value = row_field(record, name)
        if isinstance(value, str) and value and value not in ("completed", "succeeded"):
            return value[:300]
    return None
