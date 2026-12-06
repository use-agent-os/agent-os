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
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from .envelope import FOLLOWUP, INTER_SESSION_KIND, NOTIFY, PeerEnvelope, new_conversation_id
from .errors import QueueFullError, SessionNotFoundError, SessionNotOpenError
from .policy import lifecycle_denial, row_field

__all__ = [
    "INTER_SESSION_KIND",
    "SendResult",
    "Sender",
    "new_envelope",
    "queue_turn",
    "send",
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
    ) -> TaskHandleLike: ...


class SendSessions(Protocol):
    """What sending needs of the session manager."""

    async def get_session(self, session_key: str) -> Any: ...

    async def inject_message(
        self, session_key: str, message: str, provenance: Any = ...
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class Sender:
    """The turn a message is sent from."""

    session_key: str | None = None
    agent_id: str | None = None
    task_id: str | None = None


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


def new_envelope(
    sender: Sender | None,
    *,
    target_session_key: str,
    target_session_id: str | None,
    source_tool: str,
    message_kind: str = NOTIFY,
    delivery_mode: str = FOLLOWUP,
) -> PeerEnvelope:
    """The envelope of a message that starts an exchange.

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
        conversation_id=new_conversation_id(),
        hop=1,
        idempotency_key=f"peer:{sender.task_id or sender.session_key or 'none'}:{uuid.uuid4().hex}",
        delivery_mode=delivery_mode,
        source_tool=source_tool,
    )


async def queue_turn(
    runtime: SendRuntime,
    session_key: str,
    message: str,
    *,
    envelope: PeerEnvelope,
    authority: Any,
    once: bool = False,
) -> TaskHandleLike:
    """Queue *message* as a turn on *session_key*, on the sender's authority.

    The turn carries *envelope* as its provenance. It runs on the target
    session but is clipped to *authority* (the sender's ``ToolAuthority``):
    never more tools or elevation than the turn that asked for it.

    With *once*, the runtime is given the envelope's idempotency key: queued
    again with the same envelope (a delivery retried after a crash), it is the
    same turn. A send made once, with a key made for it, has nothing to be
    deduplicated against and skips that lookup.
    """
    if once and envelope.idempotency_key:
        return await runtime.send(
            session_key,
            message,
            provenance=envelope.to_provenance(),
            idempotency_key=envelope.idempotency_key,
            authority=authority,
        )
    return await runtime.send(
        session_key,
        message,
        provenance=envelope.to_provenance(),
        authority=authority,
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
) -> SendResult:
    """Send *message* to the session *session_key*.

    With a task runtime the message becomes a queued turn; without one it is
    only written to the target's transcript. Raises
    :class:`~agentos.session_messaging.errors.SessionNotFoundError`,
    :class:`~agentos.session_messaging.errors.SessionNotOpenError` or
    :class:`~agentos.session_messaging.errors.QueueFullError`.
    """
    session = await sessions.get_session(session_key)
    if session is None:
        raise SessionNotFoundError(f"Session not found: {session_key}")
    closed = lifecycle_denial(session_key, session)
    if closed is not None:
        raise SessionNotOpenError(closed)
    session_id = row_field(session, "session_id")
    envelope = new_envelope(
        sender,
        target_session_key=session_key,
        target_session_id=session_id if isinstance(session_id, str) else None,
        source_tool=source_tool,
    )
    if runtime is None:
        queued = await sessions.inject_message(
            session_key, message, provenance=envelope.to_provenance()
        )
        return SendResult(status="delivered", session_key=session_key, queued=queued)
    try:
        handle = await queue_turn(
            runtime,
            session_key,
            message,
            envelope=envelope,
            authority=authority,
        )
    except QueueFullError as exc:
        # The runtime's own error for this derives from QueueFullError.
        raise QueueFullError(
            f"Session '{session_key}' task queue is full. Try again after queued work completes."
        ) from exc
    return SendResult(status="queued", session_key=session_key, task_id=handle.task_id)
