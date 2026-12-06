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

from agentos.session_messaging import envelope, service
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
        return SimpleNamespace(
            status=self.status, lifecycle=self.lifecycle, session_id="sid-target"
        )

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
        idempotency_key: str | None = None,
        authority: ToolAuthority | None = None,
    ) -> Any:
        if self.error is not None:
            raise self.error
        self.calls.append(
            {
                "session_key": session_key,
                "message": message,
                "provenance": provenance,
                "idempotency_key": idempotency_key,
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
    assert call["authority"] is authority
    sent = envelope.from_provenance(call["provenance"])
    assert sent is not None
    assert sent.source_tool == "sessions_send"
    assert sent.message_kind == envelope.NOTIFY
    assert sent.delivery_mode == envelope.FOLLOWUP
    assert (sent.target_session_key, sent.target_session_id) == (KEY, "sid-target")
    assert sent.hop == 1 and sent.conversation_id and sent.idempotency_key
    # What older readers of provenance filter on is still where they look.
    assert call["provenance"]["kind"] == "inter_session"
    assert call["provenance"]["source_tool"] == "sessions_send"


async def test_the_envelope_says_who_sent_the_message() -> None:
    runtime = _Runtime()
    sender = service.Sender(session_key="agent:main:main", agent_id="main", task_id="task-9")

    await service.send(
        sessions=_Sessions(),
        runtime=runtime,
        session_key=KEY,
        message="hi",
        authority=None,
        sender=sender,
    )

    sent = envelope.from_provenance(runtime.calls[0]["provenance"])
    assert sent is not None
    assert sent.source_session_key == "agent:main:main"
    assert sent.source_agent_id == "main"
    assert sent.source_task_id == "task-9"
    assert sent.idempotency_key is not None and sent.idempotency_key.startswith("peer:task-9:")


async def test_two_sends_are_two_exchanges_with_their_own_keys() -> None:
    runtime = _Runtime()

    for _ in range(2):
        await service.send(
            sessions=_Sessions(), runtime=runtime, session_key=KEY, message="hi", authority=None
        )

    first, second = (envelope.from_provenance(call["provenance"]) for call in runtime.calls)
    assert first is not None and second is not None
    assert first.conversation_id != second.conversation_id
    assert first.idempotency_key != second.idempotency_key


async def test_queue_turn_carries_the_envelope_it_is_given() -> None:
    runtime = _Runtime()
    sent = service.new_envelope(
        None, target_session_key=KEY, target_session_id=None, source_tool="acp"
    )

    await service.queue_turn(runtime, KEY, "hi", envelope=sent, authority=None)

    assert runtime.calls[0]["provenance"] == sent.to_provenance()
    assert runtime.calls[0]["provenance"]["source_tool"] == "acp"
    assert runtime.calls[0]["authority"] is None
    # A send made once has nothing to be deduplicated against.
    assert runtime.calls[0]["idempotency_key"] is None


async def test_a_delivery_that_may_be_retried_holds_the_runtime_to_its_key() -> None:
    runtime = _Runtime()
    sent = service.new_envelope(
        None, target_session_key=KEY, target_session_id=None, source_tool="acp"
    )

    await service.queue_turn(runtime, KEY, "hi", envelope=sent, authority=None, once=True)

    assert runtime.calls[0]["idempotency_key"] == sent.idempotency_key


async def test_without_a_task_runtime_the_message_is_only_written() -> None:
    sessions = _Sessions()

    result = await service.send(
        sessions=sessions, runtime=None, session_key=KEY, message="hi", authority=None
    )

    assert result == service.SendResult(status="delivered", session_key=KEY, queued=True)
    [(key, text, provenance)] = sessions.injected
    assert (key, text) == (KEY, "hi")
    written = envelope.from_provenance(provenance)
    assert written is not None and written.target_session_key == KEY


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
