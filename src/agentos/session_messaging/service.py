"""Sending a message from one session to another.

The single entry point for a turn that asks another session to do something:
the ``sessions_send`` tool and the coding-harness follow-up both come through
here, so what a message carries, where it is queued and what the sender is
told are decided once.

The task runtime and the session manager are passed in by the caller (the
tools hold the ones the gateway installed). The caller has already checked
that it may reach the target (:mod:`agentos.session_messaging.policy`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from agentos.tools.types import SafeToolError, ToolAuthority

#: The provenance kind of a message another session sent.
INTER_SESSION_KIND = "inter_session"

#: Session statuses a send is refused for.
TERMINAL_SESSION_STATUSES = ("done", "failed", "killed", "timeout")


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
        authority: ToolAuthority | None = None,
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
    authority: ToolAuthority | None,
) -> TaskHandleLike:
    """Queue *message* as a turn on *session_key*, on the sender's authority.

    The turn runs on the target session but is clipped to *authority*: never
    more tools or elevation than the turn that asked for it.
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
    authority: ToolAuthority | None,
    source_tool: str = "sessions_send",
) -> SendResult:
    """Send *message* to the session *session_key*.

    With a task runtime the message becomes a queued turn; without one it is
    only written to the target's transcript. Raises :class:`SafeToolError`
    when the session does not exist, has ended, or cannot take more work.
    """
    session = await sessions.get_session(session_key)
    if session is None:
        raise SafeToolError(f"Session not found: {session_key}")
    status = getattr(session, "status", "unknown")
    if status in TERMINAL_SESSION_STATUSES:
        raise SafeToolError(f"Session '{session_key}' is terminated (status={status})")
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
    except Exception as exc:
        if type(exc).__name__ == "TaskQueueFullError":
            raise SafeToolError(
                f"Session '{session_key}' task queue is full. "
                "Try again after queued work completes."
            ) from exc
        raise
    return SendResult(status="queued", session_key=session_key, task_id=handle.task_id)
