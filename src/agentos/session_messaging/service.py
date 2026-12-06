"""Sending a message from one session to another.

The entry point for a turn that asks another session to do something: the
``sessions_send`` tool comes through :func:`send`, and a follow-up to a coding
harness session that has no parent through :func:`queue_turn`, so what a
message carries, where it is queued and what the sender is told are decided
once. (A follow-up to a harness session a parent spawned is queued by the
``acp`` tool itself: it runs in the child's own route, not as a message from
another session.)

The task runtime and the session manager are passed in by the caller (the
tools hold the ones the gateway installed). The caller has already checked
that it may reach the target (:mod:`agentos.session_messaging.policy`).
Refusals are raised as :mod:`agentos.session_messaging.errors`.

A session takes a message while it is open, whatever its ``status``: an idle
chat (``done`` after every reply) and a subagent that already reported get a
new turn. Only an archived or closed session refuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .errors import QueueFullError, SessionNotFoundError, SessionNotOpenError
from .policy import lifecycle_denial

#: The provenance kind of a message another session sent.
INTER_SESSION_KIND = "inter_session"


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
        authority: Any = None,
    ) -> TaskHandleLike: ...


class SendSessions(Protocol):
    """What sending needs of the session manager."""

    async def get_session(self, session_key: str) -> Any: ...

    async def inject_message(
        self, session_key: str, message: str, provenance: Any = ...
    ) -> bool: ...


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


def inter_session_provenance(source_tool: str) -> dict[str, Any]:
    """The provenance of a message one session sends another through *source_tool*."""
    return {"kind": INTER_SESSION_KIND, "source_tool": source_tool}


async def queue_turn(
    runtime: SendRuntime,
    session_key: str,
    message: str,
    *,
    source_tool: str,
    authority: Any,
) -> TaskHandleLike:
    """Queue *message* as a turn on *session_key*, on the sender's authority.

    The turn runs on the target session but is clipped to *authority* (the
    sender's ``ToolAuthority``): never more tools or elevation than the turn
    that asked for it.
    """
    return await runtime.send(
        session_key,
        message,
        provenance=inter_session_provenance(source_tool),
        authority=authority,
    )


async def send(
    *,
    sessions: SendSessions,
    runtime: SendRuntime | None,
    session_key: str,
    message: str,
    authority: Any,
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
    if runtime is None:
        queued = await sessions.inject_message(session_key, message, provenance=INTER_SESSION_KIND)
        return SendResult(status="delivered", session_key=session_key, queued=queued)
    try:
        handle = await queue_turn(
            runtime,
            session_key,
            message,
            source_tool=source_tool,
            authority=authority,
        )
    except QueueFullError as exc:
        # The runtime's own error for this derives from QueueFullError.
        raise QueueFullError(
            f"Session '{session_key}' task queue is full. Try again after queued work completes."
        ) from exc
    return SendResult(status="queued", session_key=session_key, task_id=handle.task_id)
