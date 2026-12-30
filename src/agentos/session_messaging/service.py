"""Sending a message from one session to another.

The entry point for a turn that asks another session to do something: the
``sessions_send`` tool comes through :func:`send`, and a follow-up to a coding
harness session that has no parent through :func:`queue_turn`, so what a
message carries (:mod:`agentos.session_messaging.envelope`), where it is queued
and what the sender is told are decided once. (A follow-up to a harness
session a parent spawned is queued by the ``acp`` tool itself: it runs in the
child's own route, not as a message from another session.)

The task runtime and the session manager are passed in by the caller (the
tools hold the ones the gateway installed). The caller has already checked
that it may reach the target (:mod:`agentos.session_messaging.policy`).
Refusals are raised as :mod:`agentos.session_messaging.errors`.

A session takes a message while it is open, whatever its ``status``: an idle
chat (``done`` after every reply) and a subagent that already reported get a
new turn. Only an archived or closed session refuses.

A message that expects a reply is a ``request``: the target's final answer of
the turn it starts comes back to the sender, as the result of the same call
when the sender waits long enough, otherwise as a later turn on the sender's
session (:mod:`agentos.session_messaging.replies`). An exchange is bounded in
depth and in size (:class:`Exchange`).

A message can also drive the turn running on the target: ``steer`` joins it,
``preempt`` stops it and runs next (:mod:`agentos.session_messaging.queue_modes`
decides whether the sender may; a send that may not becomes a ``followup`` and
says why). :func:`stop_running_turn` stops a turn without sending anything and
:func:`withdraw` takes back a message of the sender's own that is still
queued; both refuse rather than fall back.
"""

from __future__ import annotations

import operator
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Protocol

import structlog

from .envelope import (
    FOLLOWUP,
    INTER_SESSION_KIND,
    NOTIFY,
    PREEMPT,
    RELATION_PARENT,
    REQUEST,
    STEER,
    PeerEnvelope,
    ReplyTo,
    from_provenance,
    new_conversation_id,
)
from .errors import (
    ControlRefusedError,
    ExchangeLimitError,
    QueueFullError,
    ReplyToRequesterError,
    SessionNotFoundError,
    SessionNotOpenError,
)
from .policy import message_denial, row_field
from .queue_modes import Control, RunningTurn, decide_cancel, decide_mode, explain
from .replies import ReplyRouter, delivery_id_of

#: ``cancel_source`` of a turn another session stopped (the runtime's own
#: name for it: what the turn started is stopped with it).
STOP_SOURCE = "preempt"

log = structlog.get_logger(__name__)

#: ``[session_access]`` defaults; the gateway passes the configured values.
MAX_EXCHANGE_HOPS = 8
MAX_EXCHANGE_MESSAGES = 32

__all__ = [
    "INTER_SESSION_KIND",
    "Exchange",
    "MessageCounter",
    "SendResult",
    "Sender",
    "new_envelope",
    "queue_turn",
    "send",
    "stop_running_turn",
    "withdraw",
]


class TaskHandleLike(Protocol):
    task_id: str


class SendRuntime(Protocol):
    """What sending needs of the task runtime."""

    async def send(
        self,
        session_key: str,
        message: str,
        provenance: dict[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
        authority: Any = None,
    ) -> TaskHandleLike:
        """Queue a turn. A runtime that drives turns also takes ``mode``
        (``steer`` with ``deferred_input``, ``preempt``) and has
        ``running_turn_for``; one that does not only ever queues follow-ups."""
        ...


class SendSessions(Protocol):
    """What sending needs of the session manager."""

    async def get_session(self, session_key: str) -> Any: ...

    async def inject_message(
        self, session_key: str, message: str, provenance: Any = ...
    ) -> bool: ...

    async def append_message(
        self, session_key: str, role: str, content: Any, *, provenance: Any = ...
    ) -> Any: ...


class MessageCounter(Protocol):
    """Counts the messages of an exchange, durably (session storage)."""

    async def count_peer_message(
        self, conversation_id: str, *, limit: int, now_ms: int
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class Exchange:
    """What bounds an exchange and gets its replies back; the gateway provides it."""

    replies: ReplyRouter | None = None
    counter: MessageCounter | None = None
    max_hops: int = MAX_EXCHANGE_HOPS
    max_messages: int = MAX_EXCHANGE_MESSAGES


@dataclass(frozen=True, slots=True)
class Sender:
    """The turn a message is sent from."""

    session_key: str | None = None
    agent_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    #: The exchange the sending turn belongs to, when another session's
    #: message started it; ``hop`` is that message's depth (0: nobody's).
    conversation_id: str | None = None
    hop: int = 0
    #: The session whose request the sending turn is answering.
    answers: str | None = None
    #: The sender takes replies only while this run lasts (a subagent run:
    #: it ends with its report, and no later turn of its own follows).
    inline_only: bool = False
    #: A person started the sending turn themself (a chat message of theirs,
    #: the operator at the console). A turn the runtime started (a wake, a
    #: scheduled run, a heartbeat) is nobody's, at whatever depth.
    for_person: bool = False


@dataclass(frozen=True, slots=True)
class SendResult:
    """What became of a send."""

    #: ``queued`` when a turn was queued on the target; ``delivered`` when the
    #: message was only written to its transcript (no task runtime).
    status: str
    session_key: str
    #: The queued turn, when one was queued.
    task_id: str | None = None
    #: Whether the transcript write took, for a ``delivered`` send.
    queued: bool | None = None
    #: The target's answer, for a ``replied`` send, and how its turn ended.
    reply: str | None = None
    reply_status: str | None = None
    reply_truncated: bool = False
    #: A ``pending`` reply that only a wait in this same run can still take.
    inline_only: bool = False
    #: How the message joined the target: ``followup``, ``steer`` or ``preempt``.
    applied_mode: str = FOLLOWUP
    #: Why that is not the mode asked for (a ``queue_modes.REASON_*``), in
    #: code and in words; ``None`` when it is.
    mode_reason: str | None = None
    mode_note: str | None = None


def new_envelope(
    sender: Sender | None,
    *,
    target_session_key: str,
    target_session_id: str | None,
    source_tool: str,
    message_kind: str = NOTIFY,
    delivery_mode: str = FOLLOWUP,
    relation: str | None = None,
) -> PeerEnvelope:
    """The envelope of a message *sender* sends.

    *relation* is how the sender stands to the target, as the caller read it
    from the session rows (:func:`relation_to`); never a value a model passed.

    It continues the exchange the sending turn belongs to, one hop deeper, or
    starts one. A ``request`` names the sending turn as where the reply goes.

    The idempotency key names this one send: the sending task and a value made
    here. (A tool is not told the id of the call that runs it, so the key
    cannot be derived from it.) It is recorded with the turn; a caller that
    may queue the same envelope twice asks :func:`queue_turn` to hold the
    runtime to it.
    """
    sender = sender or Sender()
    return PeerEnvelope(
        message_kind=message_kind,
        source_session_key=sender.session_key,
        source_agent_id=sender.agent_id,
        source_task_id=sender.task_id,
        target_session_key=target_session_key,
        target_session_id=target_session_id,
        conversation_id=sender.conversation_id or new_conversation_id(),
        hop=sender.hop + 1,
        reply_to=(
            ReplyTo(
                session_key=sender.session_key,
                session_id=sender.session_id,
                task_id=sender.task_id,
            )
            if message_kind == REQUEST and sender.session_key
            else None
        ),
        idempotency_key=f"peer:{sender.task_id or sender.session_key or 'none'}:{uuid.uuid4().hex}",
        delivery_mode=delivery_mode,
        source_tool=source_tool,
        relation=relation,
    )


def relation_to(sender: Sender | None, session: Any) -> str | None:
    """How *sender* stands to the target whose row is *session*.

    ``parent`` when the target's row names the sender's session as the one
    that spawned it; ``None`` otherwise.
    """
    mine = sender.session_key if sender is not None else None
    spawned_by = row_field(session, "spawned_by")
    # Both are the key the spawn wrote: the row's from the spawning turn's own.
    if not mine or spawned_by != mine:
        return None
    return RELATION_PARENT


async def queue_turn(
    runtime: SendRuntime,
    session_key: str,
    message: str,
    *,
    envelope: PeerEnvelope,
    authority: Any,
    once: bool = False,
    deferred_input: Any = None,
    running_task_id: str | None = None,
    route: Any = None,
    run_kind: str | None = None,
    stopped_for: str | None = None,
    harness_binding: dict[str, Any] | None = None,
) -> TaskHandleLike:
    """Queue *message* as a turn on *session_key*, on the sender's authority.

    The envelope's ``delivery_mode`` is how it is queued: a ``steer`` needs
    *deferred_input* (what writes its user row once a turn takes it), a
    ``preempt`` stops the running turn first. *running_task_id* names the
    turn a ``preempt`` was decided against: the runtime stops that turn and
    no other, and queues the message as a follow-up when another one runs by
    then (the handle's ``mode_reason``).

    The turn carries *envelope* as its provenance. It runs on the target
    session but is clipped to *authority* (the sender's ``ToolAuthority``):
    never more tools or elevation than the turn that asked for it.

    With *once*, the runtime is given the envelope's idempotency key: queued
    again with the same envelope (a delivery retried after a crash), it is the
    same turn. A send made once, with a key made for it, has nothing to be
    deduplicated against and skips that lookup.

    With *route*, the turn is queued on that route instead of the one the
    target session last ran on: a parent's message to the session it spawned
    runs as that session's next task (its end is reported to the parent like
    the first one's), and still carries *envelope* as its provenance. The
    route holds the sender's authority already. *run_kind* is the kind of run
    it is queued as; *stopped_for* names the session a ``preempt`` stops the
    running turn for, when that turn's end should not be reported back to it.

    *harness_binding* is, for a coding-harness session, who sends it: the turn
    runs under that sender's mode and asks that sender's operator
    (``acp_spawn.harness_binding``).
    """
    bound = {"harness_binding": harness_binding} if harness_binding is not None else {}
    if route is not None:
        queued_as: dict[str, Any] = {**bound}
        if once and envelope.idempotency_key:
            queued_as["idempotency_key"] = envelope.idempotency_key
        if run_kind:
            queued_as["run_kind"] = run_kind
        if envelope.delivery_mode == PREEMPT and running_task_id:
            queued_as["expected_running_task_id"] = running_task_id
            if stopped_for:
                queued_as["preempt_by"] = stopped_for
        return await runtime.enqueue(  # type: ignore[attr-defined,no-any-return]
            replace(route, input_provenance=envelope.to_provenance()),
            message,
            mode=envelope.delivery_mode,
            update_envelope_cache=False,
            **queued_as,
        )
    extra: dict[str, Any] = {**bound}
    if once and envelope.idempotency_key:
        extra["idempotency_key"] = envelope.idempotency_key
    if envelope.delivery_mode != FOLLOWUP:
        # Only then: a runtime that queues follow-ups alone knows no ``mode``.
        extra["mode"] = envelope.delivery_mode
        if envelope.delivery_mode == STEER:
            extra["deferred_input"] = deferred_input
        elif running_task_id:
            extra["expected_running_task_id"] = running_task_id
    return await runtime.send(  # type: ignore[call-arg]
        session_key,
        message,
        provenance=envelope.to_provenance(),
        authority=authority,
        **extra,
    )


async def send(
    *,
    sessions: SendSessions,
    runtime: SendRuntime | None,
    session_key: str,
    message: str,
    authority: Any,
    sender: Sender | None = None,
    source_tool: str = "sessions_send",
    expect_reply: bool = False,
    wait_seconds: float = 0.0,
    exchange: Exchange | None = None,
    mode: str = FOLLOWUP,
    control: Control | None = None,
) -> SendResult:
    """Send *message* to the session *session_key*.

    With a task runtime the message becomes a queued turn; without one it is
    only written to the target's transcript.

    *mode* asks how it joins a session that is busy: ``followup`` (behind
    what runs and what is queued), ``steer`` (into the running turn) or
    ``preempt`` (the running turn is stopped, this runs next). The last two
    need *control* (``AccessRules.control`` for this sender and target) and
    standing over the turn that runs; lacking either the message is sent as a
    ``followup`` and the result says so (``applied_mode``, ``mode_reason``).
    A steering message has no turn of its own, so it is never a request: no
    reply is routed back for it.

    With *expect_reply* (and an *exchange* that routes replies) the message is
    a request. The call waits up to *wait_seconds* for the target's turn and
    returns ``replied`` with its answer; otherwise ``pending``, and the answer
    arrives later as a turn on the sender's session, unless the sender takes
    replies inline only. The wait is skipped when the target is, directly or
    through others, waiting on the sender.

    Raises :class:`~agentos.session_messaging.errors.SessionNotFoundError`,
    :class:`~agentos.session_messaging.errors.SessionNotOpenError`,
    :class:`~agentos.session_messaging.errors.QueueFullError`,
    :class:`~agentos.session_messaging.errors.ExchangeLimitError` or
    :class:`~agentos.session_messaging.errors.ReplyToRequesterError`.
    """
    sender = sender or Sender()
    exchange = exchange or Exchange()
    session = await sessions.get_session(session_key)
    if session is None:
        raise SessionNotFoundError(f"Session not found: {session_key}")
    # Closed, or a retry replaced it (its row may still be open).
    closed = message_denial(session_key, session)
    if closed is not None:
        raise SessionNotOpenError(closed)
    if sender.answers and sender.answers == session_key:
        raise ReplyToRequesterError(
            f"This turn is answering a request from '{session_key}'. Its final answer is"
            " delivered there as the reply; do not send it separately."
        )
    if sender.hop + 1 > exchange.max_hops:
        raise ExchangeLimitError(
            f"This exchange between sessions is {sender.hop} messages deep, the limit"
            f" ({exchange.max_hops}). Finish with your answer instead of sending another message."
        )
    running = _running_turn(runtime, session_key, authority) if mode != FOLLOWUP else None
    applied, mode_reason = (
        decide_mode(mode, running, control or Control(allowed=False))
        if mode != FOLLOWUP
        else (FOLLOWUP, None)
    )
    # The turn the decision was made against: a preempt stops that one only.
    decided_against = running.task_id if running is not None and applied == PREEMPT else None
    result_mode: dict[str, Any] = {
        "applied_mode": applied,
        "mode_reason": mode_reason,
        "mode_note": explain(mode_reason) or None,
    }
    replies = exchange.replies
    wants_reply = (
        expect_reply
        and applied != STEER
        and replies is not None
        and runtime is not None
        and bool(sender.session_key)
        and sender.session_key != session_key
    )
    session_id = row_field(session, "session_id")
    envelope = new_envelope(
        sender,
        target_session_key=session_key,
        target_session_id=session_id if isinstance(session_id, str) else None,
        source_tool=source_tool,
        message_kind=REQUEST if wants_reply else NOTIFY,
        delivery_mode=applied,
        relation=relation_to(sender, session),
    )
    if exchange.counter is not None and envelope.conversation_id:
        counted = await exchange.counter.count_peer_message(
            envelope.conversation_id, limit=exchange.max_messages, now_ms=int(time.time() * 1000)
        )
        if not counted:
            raise ExchangeLimitError(
                f"This exchange between sessions already holds {exchange.max_messages}"
                " messages, the limit. Finish with your answer instead of sending another."
            )
    if runtime is None:
        queued = await sessions.inject_message(
            session_key, message, provenance=envelope.to_provenance()
        )
        return SendResult(status="delivered", session_key=session_key, queued=queued)
    if not wants_reply or replies is None:
        handle = await _queue(
            runtime,
            session_key,
            message,
            envelope,
            authority,
            deferred_input=(
                _steer_writer(sessions, session_key, message, envelope)
                if applied == STEER
                else None
            ),
            running_task_id=decided_against,
        )
        return SendResult(
            status="queued",
            session_key=session_key,
            task_id=handle.task_id,
            **_as_queued(result_mode, handle),
        )

    origin_channel = None
    if sender.for_person and not sender.inline_only and sender.session_key and sender.task_id:
        # Asked from a person's own turn: when the answer comes back as a
        # later turn, a chat that turn was asked from hears it. A turn the
        # runtime started on the same session has nobody waiting in the chat.
        origin_channel = await replies.capture_origin_channel(sender.session_key, sender.task_id)
    delivery_id = await replies.register(
        envelope, inline_only=sender.inline_only, origin_channel=origin_channel
    )
    wait = max(0.0, float(wait_seconds))
    if wait and replies.would_wait_in_a_circle(str(sender.session_key), session_key):
        wait = 0.0
    listed = False
    if wait:
        replies.enter_wait(delivery_id, sender.session_key, session_key)
        listed = True
    try:
        handle = await _queue(
            runtime, session_key, message, envelope, authority, running_task_id=decided_against
        )
        result_mode = _as_queued(result_mode, handle)
    except BaseException:
        if listed:
            replies.leave_wait(delivery_id, sender.session_key, session_key)
        await replies.not_queued(delivery_id)
        raise
    try:
        await replies.queued(delivery_id, handle.task_id)
    except Exception:  # noqa: BLE001 - the request is queued: its reply stays owed
        # The end of the request's turn notes the task itself; only a wait by
        # task id before then cannot find the row.
        log.warning("session_messaging.reply_task_not_noted", exc_info=True)
    if listed:
        reply = await replies.wait(
            delivery_id,
            request_task_id=handle.task_id,
            target_session_key=session_key,
            waiter_session_key=sender.session_key,
            waiter_task_id=sender.task_id,
            timeout=wait,
            listed=True,
        )
        if reply is not None:
            return SendResult(
                status="replied",
                session_key=session_key,
                task_id=handle.task_id,
                reply=reply.text,
                reply_status=reply.status,
                reply_truncated=reply.truncated,
                **result_mode,
            )
    return SendResult(
        status="pending",
        session_key=session_key,
        task_id=handle.task_id,
        inline_only=sender.inline_only,
        **result_mode,
    )


def _running_turn(runtime: Any, session_key: str, authority: Any) -> RunningTurn | None:
    look = getattr(runtime, "running_turn_for", None)
    return look(session_key, authority) if callable(look) else None


def _as_queued(result_mode: dict[str, Any], handle: Any) -> dict[str, Any]:
    """*result_mode*, corrected by what the runtime did when it queued the message.

    The decision was made before the message was recorded and queued; the
    turn it was made against may have ended since, and another begun. The
    runtime then stopped nothing and queued a follow-up.
    """
    reason = getattr(handle, "mode_reason", None)
    if not isinstance(reason, str) or not reason:
        return result_mode
    return {"applied_mode": FOLLOWUP, "mode_reason": reason, "mode_note": explain(reason) or None}


def _steer_writer(
    sessions: SendSessions, session_key: str, message: str, envelope: PeerEnvelope
) -> Any:
    """Writes the steering message's user row, with its envelope, when it is taken.

    By the running turn at a checkpoint, or by its own turn when no running
    turn took it. The row keeps the text as sent; whoever reads it for a
    model frames it from the envelope.
    """

    async def _write() -> tuple[str, str | None]:
        entry = await sessions.append_message(
            session_key, "user", message, provenance=envelope.to_provenance()
        )
        message_id = getattr(entry, "message_id", None)
        return message, message_id if isinstance(message_id, str) else None

    return _write


async def stop_running_turn(
    *,
    runtime: Any,
    session_key: str,
    authority: Any,
    control: Control | None,
    sender: Sender | None = None,
) -> str:
    """Stop the turn running on *session_key*; returns its task id.

    Only that turn, with what it started; what is queued behind it stays.
    Raises :class:`~agentos.session_messaging.errors.ControlRefusedError` when
    the sender may not, or nothing runs there.
    """
    running = _running_turn(runtime, session_key, authority)
    refusal = decide_cancel(running, control or Control(allowed=False))
    if refusal is not None or running is None:
        denial = control.denial if control is not None and not control.allowed else None
        raise ControlRefusedError(
            f"Cannot stop the turn on '{session_key}': {denial or explain(refusal)}."
        )
    by = (sender.session_key if sender is not None else None) or "unknown"
    # That turn and no other: the one this sender was found allowed to stop.
    stopped = await runtime.preempt(
        session_key,
        source=STOP_SOURCE,
        reason=f"stopped_by:{by}",
        expected_task_id=running.task_id,
        by_session_key=sender.session_key if sender is not None else None,
    )
    if not stopped:
        raise ControlRefusedError(
            f"Cannot stop the turn on '{session_key}': {explain('no_running_turn')}."
        )
    return str(stopped)


async def withdraw(
    *,
    runtime: Any,
    session_key: str,
    task_id: str,
    sender: Sender | None,
    exchange: Exchange | None = None,
    same_session: Callable[[str | None, str | None], bool] = operator.eq,
) -> str:
    """Take back the queued message *task_id* the sender itself sent to *session_key*.

    *same_session* compares two session keys (the caller knows their
    canonical form).

    Returns the runtime's word for what became of it: ``withdrawn``,
    ``running`` (its turn already started: stop that instead), ``delivered``
    (a running turn already took it) or ``not_found``. A withdrawn request
    owes no reply. Raises
    :class:`~agentos.session_messaging.errors.ControlRefusedError` for a task
    that is not a message this sender sent there.
    """
    own = sender.session_key if sender is not None else None
    read = getattr(runtime, "task_input_provenance", None)
    sent = from_provenance(await read(task_id) if callable(read) else None)
    if (
        not own
        or sent is None
        or not same_session(sent.source_session_key, own)
        or not same_session(sent.target_session_key, session_key)
    ):
        raise ControlRefusedError(
            f"Task '{task_id}' is not a message this session sent to '{session_key}'; only its"
            " sender can withdraw it."
        )
    replies = exchange.replies if exchange is not None else None
    delivery_id = delivery_id_of(sent)
    if replies is not None and delivery_id is not None:
        replies.sender_withdraws(delivery_id)
    try:
        outcome = await runtime.withdraw(task_id, session_key=session_key)
        status = str(getattr(outcome, "status", outcome))
    except BaseException:
        if replies is not None and delivery_id is not None:
            replies.sender_keeps(delivery_id)
        raise
    if replies is not None and delivery_id is not None:
        if status == "withdrawn":
            await replies.withdrawn(delivery_id)
        else:
            replies.sender_keeps(delivery_id)
    return status


async def _queue(
    runtime: SendRuntime,
    session_key: str,
    message: str,
    envelope: PeerEnvelope,
    authority: Any,
    *,
    deferred_input: Any = None,
    running_task_id: str | None = None,
) -> TaskHandleLike:
    try:
        return await queue_turn(
            runtime,
            session_key,
            message,
            envelope=envelope,
            authority=authority,
            deferred_input=deferred_input,
            running_task_id=running_task_id,
        )
    except QueueFullError as exc:
        # The runtime's own error for this derives from QueueFullError.
        raise QueueFullError(
            f"Session '{session_key}' task queue is full. Try again after queued work completes."
        ) from exc
