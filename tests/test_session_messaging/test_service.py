"""Sending a message to another session: one entry point for every sender.

The queued turn carries who sent it (provenance) and never more authority
than the sender's. A session takes a message while it is open, however its
last run ended; one that does not exist, is archived or closed, or is full is
refused with an error the model may read.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentos.session_messaging import service
from agentos.session_messaging.errors import (
    QueueFullError,
    SessionNotFoundError,
    SessionNotOpenError,
)
from agentos.tools.types import ToolAuthority

KEY = "agent:main:webchat:aaaa"


class TaskQueueFullError(Exception):
    """Named like the runtime's own error, and unrelated to it."""


class _Sessions:
    def __init__(self, status: str | None = "running", lifecycle: str = "open") -> None:
        self.status = status
        self.lifecycle = lifecycle
        self.injected: list[tuple[str, str, Any]] = []

    async def get_session(self, session_key: str) -> Any:
        if self.status is None:
            return None
        return SimpleNamespace(status=self.status, lifecycle=self.lifecycle)

    async def inject_message(self, session_key: str, message: str, provenance: Any = None) -> bool:
        self.injected.append((session_key, message, provenance))
        return True


class _Runtime:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def send(
        self,
        session_key: str,
        message: str,
        provenance: dict[str, Any] | None = None,
        *,
        authority: ToolAuthority | None = None,
    ) -> Any:
        if self.error is not None:
            raise self.error
        self.calls.append(
            {
                "session_key": session_key,
                "message": message,
                "provenance": provenance,
                "authority": authority,
            }
        )
        return SimpleNamespace(task_id="task-1")


async def test_send_queues_a_turn_on_the_senders_authority() -> None:
    runtime = _Runtime()
    authority = ToolAuthority()

    result = await service.send(
        sessions=_Sessions(), runtime=runtime, session_key=KEY, message="hi", authority=authority
    )

    assert result == service.SendResult(status="queued", session_key=KEY, task_id="task-1")
    assert len(runtime.calls) == 1
    call = runtime.calls[0]
    assert call["session_key"] == KEY
    assert call["message"] == "hi"
    assert call["provenance"] == {"kind": "inter_session", "source_tool": "sessions_send"}
    assert call["authority"] is authority


async def test_the_source_tool_is_recorded_in_the_provenance() -> None:
    runtime = _Runtime()

    await service.queue_turn(runtime, KEY, "hi", source_tool="acp", authority=None)

    assert runtime.calls[0]["provenance"] == {"kind": "inter_session", "source_tool": "acp"}
    assert runtime.calls[0]["authority"] is None


async def test_without_a_task_runtime_the_message_is_only_written() -> None:
    sessions = _Sessions()

    result = await service.send(
        sessions=sessions, runtime=None, session_key=KEY, message="hi", authority=None
    )

    assert result == service.SendResult(status="delivered", session_key=KEY, queued=True)
    assert sessions.injected == [(KEY, "hi", "inter_session")]


async def test_an_unknown_session_is_refused() -> None:
    runtime = _Runtime()

    with pytest.raises(SessionNotFoundError, match=f"Session not found: {KEY}"):
        await service.send(
            sessions=_Sessions(status=None),
            runtime=runtime,
            session_key=KEY,
            message="hi",
            authority=None,
        )
    assert runtime.calls == []


@pytest.mark.parametrize("status", ["done", "failed", "killed", "timeout"])
async def test_an_open_session_takes_a_message_however_its_last_run_ended(status: str) -> None:
    runtime = _Runtime()

    result = await service.send(
        sessions=_Sessions(status=status),
        runtime=runtime,
        session_key=KEY,
        message="hi",
        authority=None,
    )

    assert result.status == "queued"
    assert len(runtime.calls) == 1


@pytest.mark.parametrize("lifecycle", ["archived", "closed"])
async def test_a_session_that_is_not_open_is_refused(lifecycle: str) -> None:
    runtime = _Runtime()

    with pytest.raises(SessionNotOpenError, match=f"is {lifecycle} and takes no new messages"):
        await service.send(
            sessions=_Sessions(lifecycle=lifecycle),
            runtime=runtime,
            session_key=KEY,
            message="hi",
            authority=None,
        )
    assert runtime.calls == []


async def test_a_row_from_before_lifecycle_is_open() -> None:
    class _Old(_Sessions):
        async def get_session(self, session_key: str) -> Any:
            return SimpleNamespace(status="done")

    result = await service.send(
        sessions=_Old(), runtime=_Runtime(), session_key=KEY, message="hi", authority=None
    )
    assert result.status == "queued"


async def test_a_full_queue_is_refused_in_words_the_model_can_act_on() -> None:
    with pytest.raises(QueueFullError, match="task queue is full"):
        await service.send(
            sessions=_Sessions(),
            runtime=_Runtime(error=QueueFullError("full")),
            session_key=KEY,
            message="hi",
            authority=None,
        )


async def test_the_runtimes_own_full_queue_error_is_the_one_refused() -> None:
    from agentos.gateway.task_runtime import TaskQueueFullError as RuntimeQueueFull

    assert issubclass(RuntimeQueueFull, QueueFullError)
    with pytest.raises(QueueFullError, match="Try again after queued work completes"):
        await service.send(
            sessions=_Sessions(),
            runtime=_Runtime(error=RuntimeQueueFull(session_key=KEY, max_pending=1)),
            session_key=KEY,
            message="hi",
            authority=None,
        )


async def test_an_error_that_only_shares_the_name_is_not_a_full_queue() -> None:
    with pytest.raises(TaskQueueFullError):
        await service.send(
            sessions=_Sessions(),
            runtime=_Runtime(error=TaskQueueFullError("full")),
            session_key=KEY,
            message="hi",
            authority=None,
        )


async def test_any_other_runtime_error_is_not_swallowed() -> None:
    with pytest.raises(RuntimeError, match="boom"):
        await service.send(
            sessions=_Sessions(),
            runtime=_Runtime(error=RuntimeError("boom")),
            session_key=KEY,
            message="hi",
            authority=None,
        )
