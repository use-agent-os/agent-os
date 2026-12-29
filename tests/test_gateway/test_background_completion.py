from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine.types import DoneEvent, TextDeltaEvent
from agentos.gateway.background_completion import (
    WAKE_FAILED_NOTICE,
    BackgroundCompletionManager,
    _DeliveryTarget,
    _SynthesisStreamCollector,
)
from agentos.gateway.boot import GatewayServer
from agentos.gateway.routing import ReplyTarget, RouteEnvelope, SourceKind
from agentos.session.models import AgentTaskStatus

PARENT = "agent:main:channel:parent"
PARENT_TASK = "task-parent"


class _SessionManager:
    def __init__(self, *, parent: Any | None = None, transcript: list[Any] | None = None) -> None:
        self.parent = parent
        self.transcript = list(transcript or [])

    async def read_transcript(self, session_key: str):
        return list(self.transcript)

    async def get_session(self, session_key: str):
        return self.parent


class _Adapter:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[Any] = []

    async def send(self, message: Any) -> None:
        if self.fail:
            raise RuntimeError("channel down")
        self.sent.append(message)


class _ChannelManager:
    def __init__(self, adapter: _Adapter | None) -> None:
        self.adapter = adapter
        self.requested_names: list[str] = []

    def get(self, channel_name: str):
        self.requested_names.append(channel_name)
        return self.adapter


class _TaskRuntime:
    def __init__(self) -> None:
        self.parent_released = asyncio.Event()
        self.synthesis_released = asyncio.Event()
        self.synthesis_status = AgentTaskStatus.SUCCEEDED
        self.sent: list[tuple[str, str, dict[str, Any] | None]] = []
        self.origin_task_ids: list[str | None] = []
        self.stream_event_sink = None
        self._tasks: dict[str, Any] = {}

    async def send(
        self,
        session_key: str,
        message: str,
        provenance: dict[str, Any] | None = None,
        stream_event_sink=None,
        origin_task_id: str | None = None,
    ):
        self.origin_task_ids.append(origin_task_id)
        self.sent.append((session_key, message, provenance))
        self.stream_event_sink = stream_event_sink
        return SimpleNamespace(task_id="task-synthesis")

    async def wait(self, task_id: str):
        if task_id == PARENT_TASK:
            await self.parent_released.wait()
            return SimpleNamespace(task_id=task_id, status=AgentTaskStatus.SUCCEEDED)
        if task_id == "task-synthesis":
            await self.synthesis_released.wait()
            return SimpleNamespace(task_id=task_id, status=self.synthesis_status)
        raise KeyError(task_id)

    async def emit_text_delta(self, text: str) -> None:
        assert self.stream_event_sink is not None
        await self.stream_event_sink(TextDeltaEvent(text=text))

    async def emit_done_text(self, text: str) -> None:
        assert self.stream_event_sink is not None
        await self.stream_event_sink(DoneEvent(text=text))


async def _wait_until(predicate, *, timeout: float = 1.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition was not reached")
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_parent_wake_waits_out_of_band_and_delivers_final_channel_text() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    adapter = _Adapter()
    session_manager = _SessionManager(
        parent=SimpleNamespace(last_channel="slack", last_to="C123", last_thread_id="T456"),
        transcript=[SimpleNamespace(role="assistant", content="yield placeholder")],
    )
    manager = BackgroundCompletionManager(
        session_manager=session_manager,
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(adapter),
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )

    assert runtime.sent == []
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    # The wake runs under the ceiling of the parent turn that started it.
    assert runtime.origin_task_ids == [PARENT_TASK]
    await runtime.emit_text_delta("final answer")
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    assert adapter.sent[0].content == "final answer"
    assert adapter.sent[0].reply_to == "T456"
    assert adapter.sent[0].metadata == {"channel": "C123"}
    assert [event for event, _ in events] == [
        "session.event.task_group.synthesizing",
        "session.event.task_group.done",
    ]
    done = events[-1][1]
    assert done["group_id"] == f"subagent:{PARENT}:{PARENT_TASK}"
    assert done["parent_session_key"] == PARENT
    assert done["parent_task_id"] == PARENT_TASK
    assert done["synthesis_task_id"] == "task-synthesis"
    assert done["delivery_status"] == "sent"


@pytest.mark.asyncio
async def test_synthesis_done_text_delivers_when_no_text_delta_emitted() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    adapter = _Adapter()
    session_manager = _SessionManager(
        parent=SimpleNamespace(last_channel="slack", last_to="C123", last_thread_id="T456"),
        transcript=[
            SimpleNamespace(role="assistant", content="yield placeholder"),
            SimpleNamespace(role="assistant", content="unrelated transcript text"),
        ],
    )
    manager = BackgroundCompletionManager(
        session_manager=session_manager,
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(adapter),
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    await runtime.emit_done_text("done-only final answer")
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    assert adapter.sent[0].content == "done-only final answer"
    assert events[-1][1]["delivery_status"] == "sent"


@pytest.mark.asyncio
async def test_parent_wake_uses_parent_task_route_when_session_route_changes() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    runtime._tasks[PARENT_TASK] = SimpleNamespace(
        envelope=RouteEnvelope(
            source_kind=SourceKind.CHANNEL,
            source_name="slack",
            agent_id="main",
            session_key=PARENT,
            channel_name="slack",
            channel_id="C-old",
            thread_id="T-old",
            reply_target=ReplyTarget(
                kind="channel",
                channel_name="slack",
                to="C-old",
                thread_id="T-old",
            ),
        )
    )
    adapter = _Adapter()
    channel_manager = _ChannelManager(adapter)
    session_manager = _SessionManager(
        parent=SimpleNamespace(last_channel="slack", last_to="C-new", last_thread_id="T-new"),
    )
    manager = BackgroundCompletionManager(
        session_manager=session_manager,
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: channel_manager,
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    await runtime.emit_text_delta("final answer")
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    assert channel_manager.requested_names == ["slack"]
    assert adapter.sent[0].content == "final answer"
    assert adapter.sent[0].reply_to == "T-old"
    assert adapter.sent[0].metadata == {"channel": "C-old"}


@pytest.mark.asyncio
async def test_parent_wake_freezes_session_route_before_synthesis_finishes() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    adapter = _Adapter()
    session_manager = _SessionManager(
        parent=SimpleNamespace(last_channel="slack", last_to="C-old", last_thread_id="T-old"),
    )
    manager = BackgroundCompletionManager(
        session_manager=session_manager,
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(adapter),
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    session_manager.parent.last_to = "C-new"
    session_manager.parent.last_thread_id = "T-new"
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    await runtime.emit_text_delta("final answer")
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    assert adapter.sent[0].reply_to == "T-old"
    assert adapter.sent[0].metadata == {"channel": "C-old"}


@pytest.mark.asyncio
async def test_parent_wake_uses_target_captured_before_parent_task_eviction() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    runtime._tasks[PARENT_TASK] = SimpleNamespace(
        envelope=RouteEnvelope(
            source_kind=SourceKind.CHANNEL,
            source_name="slack",
            agent_id="main",
            session_key=PARENT,
            channel_name="slack",
            channel_id="C-old",
            thread_id="T-old",
            reply_target=ReplyTarget(
                kind="channel",
                channel_name="slack",
                to="C-old",
                thread_id="T-old",
            ),
        )
    )
    adapter = _Adapter()
    session_manager = _SessionManager(
        parent=SimpleNamespace(
            last_channel="slack",
            last_to="C-original",
            last_thread_id="T-original",
        ),
    )
    manager = BackgroundCompletionManager(
        session_manager=session_manager,
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(adapter),
    )

    await manager.capture_delivery_target(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        task_runtime=runtime,
    )
    runtime._tasks.clear()
    session_manager.parent.last_to = "C-new"
    session_manager.parent.last_thread_id = "T-new"

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    await runtime.emit_text_delta("final answer")
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    assert adapter.sent[0].reply_to == "T-old"
    assert adapter.sent[0].metadata == {"channel": "C-old"}


@pytest.mark.asyncio
async def test_unrelated_post_watermark_assistant_text_is_not_delivered() -> None:
    """The wake turn streamed nothing: the chat gets the fixed notice, never other text."""
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    adapter = _Adapter()
    session_manager = _SessionManager(
        parent=SimpleNamespace(last_channel="slack", last_to="C123", last_thread_id="T456"),
        transcript=[SimpleNamespace(role="assistant", content="yield placeholder")],
    )
    manager = BackgroundCompletionManager(
        session_manager=session_manager,
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(adapter),
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    session_manager.transcript.append(SimpleNamespace(role="assistant", content="unrelated answer"))
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    assert [message.content for message in adapter.sent] == [WAKE_FAILED_NOTICE]
    assert events[-1][1]["delivery_status"] == "sent"


@pytest.mark.asyncio
async def test_channel_delivery_failure_is_reported_without_failing_group() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    session_manager = _SessionManager(
        parent=SimpleNamespace(last_channel="slack", last_to="C123", last_thread_id="T456"),
        transcript=[SimpleNamespace(role="assistant", content="yield placeholder")],
    )
    manager = BackgroundCompletionManager(
        session_manager=session_manager,
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(_Adapter(fail=True)),
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    await runtime.emit_text_delta("final answer")
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    assert events[-1][0] == "session.event.task_group.done"
    assert events[-1][1]["delivery_status"] == "failed"
    assert events[-1][1]["delivery_error_class"] == "RuntimeError"


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["web", "cli"])
@pytest.mark.parametrize("channels", ["none", "up"])
async def test_a_console_wake_is_not_recorded_as_a_failed_delivery(
    surface: str, channels: str
) -> None:
    """A Web/CLI turn's route names no channel: its wake's answer is shown by the console."""
    from agentos.gateway.routing import build_cli_route_envelope, build_web_route_envelope

    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    envelope = (
        build_web_route_envelope(session_key=PARENT, conn_id="c1")
        if surface == "web"
        else build_cli_route_envelope(session_key=PARENT)
    )
    runtime._tasks[PARENT_TASK] = SimpleNamespace(envelope=envelope)
    channel_manager = _ChannelManager(None)
    manager = BackgroundCompletionManager(
        session_manager=_SessionManager(parent=SimpleNamespace(last_channel=None, last_to=None)),
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: channel_manager if channels == "up" else None,
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    assert runtime.stream_event_sink is not None
    await runtime.stream_event_sink(TextDeltaEvent(text="all done"))
    await runtime.stream_event_sink(DoneEvent())
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    done = events[-1][1]
    assert done["delivery_status"] == "not_applicable"
    assert "delivery_error_class" not in done
    assert channel_manager.requested_names == []


@pytest.mark.asyncio
async def test_synthesis_failure_emits_group_failed() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    runtime.synthesis_status = AgentTaskStatus.FAILED
    session_manager = _SessionManager(parent=SimpleNamespace(last_channel=None, last_to=None))
    manager = BackgroundCompletionManager(
        session_manager=session_manager,
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(None),
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    runtime.synthesis_released.set()
    await _wait_until(
        lambda: any(event == "session.event.task_group.failed" for event, _ in events)
    )

    failed = events[-1][1]
    assert failed["status"] == "failed"
    assert failed["synthesis_status"] == "failed"
    assert failed["delivery_status"] == "not_applicable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("adapter", "status", "error_class"),
    [(_Adapter(), "sent", None), (None, "failed", "ChannelUnavailable")],
    ids=["sent", "channel not up"],
)
async def test_a_given_up_wake_records_how_its_notice_was_delivered(
    adapter: _Adapter | None, status: str, error_class: str | None
) -> None:
    """The fixed notice for a wake given up on: its delivery is in the failed event."""
    events: list[tuple[str, dict[str, Any]]] = []
    manager = BackgroundCompletionManager(
        session_manager=_SessionManager(
            parent=SimpleNamespace(last_channel="slack", last_to="C123", spawned_by=None)
        ),
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(adapter),
    )

    await manager.emit_wake_dropped(PARENT, PARENT_TASK, "delivery_timeout")

    ((event, failed),) = events
    assert event == "session.event.task_group.failed"
    assert failed["delivery_status"] == status
    assert failed.get("delivery_error_class") == error_class
    if adapter is not None:
        assert [message.content for message in adapter.sent] == [WAKE_FAILED_NOTICE]


@pytest.mark.asyncio
async def test_waiting_event_is_not_reemitted_after_wake_starts() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    manager = BackgroundCompletionManager(
        session_manager=_SessionManager(parent=SimpleNamespace(last_channel=None, last_to=None)),
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(None),
    )

    await manager.emit_waiting(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        pending_count=0,
    )
    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    await manager.emit_waiting(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        pending_count=0,
    )

    assert [event for event, _ in events] == ["session.event.task_group.waiting"]


@pytest.mark.asyncio
async def test_background_completion_drain_waits_for_detached_watcher() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    adapter = _Adapter()
    manager = BackgroundCompletionManager(
        session_manager=_SessionManager(
            parent=SimpleNamespace(last_channel="slack", last_to="C123", last_thread_id="T456")
        ),
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(adapter),
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    drain_task = asyncio.create_task(manager.drain(timeout=1.0))
    await asyncio.sleep(0)
    assert not drain_task.done()

    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    await runtime.emit_text_delta("final answer")
    runtime.synthesis_released.set()
    await drain_task

    assert adapter.sent[0].content == "final answer"
    assert events[-1][0] == "session.event.task_group.done"


@pytest.mark.asyncio
async def test_background_completion_drain_timeout_does_not_cancel_watcher() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    adapter = _Adapter()
    manager = BackgroundCompletionManager(
        session_manager=_SessionManager(
            parent=SimpleNamespace(last_channel="slack", last_to="C123", last_thread_id="T456")
        ),
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(adapter),
    )

    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    await manager.drain(timeout=0.01)

    runtime.parent_released.set()
    await _wait_until(lambda: len(runtime.sent) == 1)
    await runtime.emit_text_delta("final answer")
    runtime.synthesis_released.set()
    await _wait_until(lambda: any(event == "session.event.task_group.done" for event, _ in events))

    assert adapter.sent[0].content == "final answer"


@pytest.mark.asyncio
async def test_background_completion_close_rejects_new_wake_registration() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    runtime = _TaskRuntime()
    manager = BackgroundCompletionManager(
        session_manager=_SessionManager(
            parent=SimpleNamespace(last_channel="slack", last_to="C123", last_thread_id="T456")
        ),
        event_emitter=lambda _session, event, payload: _record(events, event, payload),
        channel_manager_ref=lambda: _ChannelManager(_Adapter()),
    )

    await manager.close(timeout=0.1)
    await manager.send_parent_wake(
        parent_session_key=PARENT,
        parent_task_id=PARENT_TASK,
        payloads=[{"child_session_key": "child"}],
        task_runtime=runtime,
        message="wake",
        provenance={"kind": "internal_system"},
    )
    await asyncio.sleep(0)

    assert runtime.sent == []
    assert events == []


@pytest.mark.asyncio
async def test_gateway_close_drains_background_completion_before_stopping_channels() -> None:
    order: list[str] = []

    class _Runtime:
        async def shutdown(self, **_kwargs) -> None:
            order.append("runtime")

    class _Services:
        task_runtime = _Runtime()

        async def close(self) -> None:
            order.append("services")

    class _Background:
        async def close(self, **_kwargs) -> None:
            order.append("background")

    class _Channels:
        async def stop_all(self) -> None:
            order.append("channels")

    server = GatewayServer(app=SimpleNamespace(), config=SimpleNamespace())
    server._services = _Services()
    server._background_completion_manager = _Background()
    server._channel_manager = _Channels()

    await server.close()

    assert order.index("runtime") < order.index("background") < order.index("channels")
    assert order[-1] == "services"


async def _record(
    events: list[tuple[str, dict[str, Any]]],
    event: str,
    payload: dict[str, Any],
) -> None:
    events.append((event, payload))


async def _collector_after_message(arguments: dict[str, Any]) -> _SynthesisStreamCollector:
    collector = _SynthesisStreamCollector()
    await collector({"kind": "tool_result", "tool_name": "message", "arguments": arguments})
    return collector


@pytest.mark.parametrize(
    ("arguments", "delivery", "expected"),
    [
        # The chat that asked, under the channel's other name: the channel
        # name is advisory, the target decides.
        (
            {"channel": "telegram", "target": "4242"},
            _DeliveryTarget(channel_name="tg", channel_id="4242"),
            True,
        ),
        # Another chat on the same channel is not this chat's answer.
        (
            {"channel": "tg", "target": "9999"},
            _DeliveryTarget(channel_name="tg", channel_id="4242"),
            False,
        ),
        # A numeric target still names the same chat.
        (
            {"channel": "tg", "target": 4242},
            _DeliveryTarget(channel_name="tg", channel_id="4242"),
            True,
        ),
        # Same chat, a different thread than the one that asked.
        (
            {"channel": "tg", "target": "4242", "thread_id": "7"},
            _DeliveryTarget(channel_name="tg", channel_id="4242", thread_id="3"),
            False,
        ),
        # Same chat and thread.
        (
            {"channel": "tg", "target": "4242", "thread_id": "3"},
            _DeliveryTarget(channel_name="tg", channel_id="4242", thread_id="3"),
            True,
        ),
        # No thread named by the send: not proof it went elsewhere.
        (
            {"channel": "tg", "target": "4242"},
            _DeliveryTarget(channel_name="tg", channel_id="4242", thread_id="3"),
            True,
        ),
        # The send addresses the thread itself as its target.
        (
            {"channel": "tg", "target": "3"},
            _DeliveryTarget(channel_name="tg", channel_id="4242", thread_id="3"),
            True,
        ),
        # No target to compare: keep counting the send, as before.
        (
            {"channel": "tg"},
            _DeliveryTarget(channel_name="tg", channel_id="4242"),
            True,
        ),
        # Email: the route is keyed by the thread's Message-ID and carries
        # no thread_id, while the message tool addresses the mailbox.
        # Different text, same chat: the answer reached it, so no notice.
        (
            {"channel": "mail", "target": "person@example.com"},
            _DeliveryTarget(channel_name="mail", channel_id="abc123@mail.example.com"),
            True,
        ),
        # Email with the thread named: thread_id is the Message-ID itself.
        (
            {
                "channel": "mail",
                "target": "person@example.com",
                "thread_id": "abc123@mail.example.com",
            },
            _DeliveryTarget(channel_name="mail", channel_id="abc123@mail.example.com"),
            True,
        ),
        # Slack DM addressed by user id: the route names the DM
        # conversation (D...), the send names the user (U.../W...).
        (
            {"channel": "slack", "target": "U0123ABC456"},
            _DeliveryTarget(channel_name="slack", channel_id="D0123ABC456"),
            True,
        ),
        (
            {"channel": "slack", "target": "W0123ABC456"},
            _DeliveryTarget(channel_name="slack", channel_id="D0123ABC456"),
            True,
        ),
        # Slack addressed by channel name against a conversation id.
        (
            {"channel": "slack", "target": "#general"},
            _DeliveryTarget(channel_name="slack", channel_id="C0123ABC456"),
            True,
        ),
        # Another Slack conversation is another chat, even in a thread
        # with the same thread_ts: the target selects the conversation.
        (
            {"channel": "slack", "target": "C9999XYZ888", "thread_id": "1700000000.000100"},
            _DeliveryTarget(
                channel_name="slack",
                channel_id="C0123ABC456",
                thread_id="1700000000.000100",
            ),
            False,
        ),
        # Slack DM by user id, but in a different thread than the one
        # that asked: the thread_ts ids are comparable and differ.
        (
            {"channel": "slack", "target": "U0123ABC456", "thread_id": "1700000000.000200"},
            _DeliveryTarget(
                channel_name="slack",
                channel_id="D0123ABC456",
                thread_id="1700000000.000100",
            ),
            False,
        ),
        # Telegram addressed by @username against a numeric chat id.
        (
            {"channel": "tg", "target": "@some_group"},
            _DeliveryTarget(channel_name="tg", channel_id="-100111222333"),
            True,
        ),
        # Another Telegram group with the same topic is another chat:
        # the thread match does not override the different target.
        (
            {"channel": "tg", "target": "-100222333444", "thread_id": "3"},
            _DeliveryTarget(channel_name="tg", channel_id="-100111222333", thread_id="3"),
            False,
        ),
        # Discord: thread_id is the destination (reply_to), so a send to
        # the asking thread channel reaches it whatever target names.
        (
            {"channel": "discord", "target": "444444444444444444", "thread_id": "555"},
            _DeliveryTarget(channel_name="discord", channel_id="555"),
            True,
        ),
        # Another Discord channel is another chat.
        (
            {"channel": "discord", "target": "444444444444444444"},
            _DeliveryTarget(channel_name="discord", channel_id="555555555555555555"),
            False,
        ),
        # MS Teams: thread_id is the destination conversation.
        (
            {
                "channel": "teams",
                "target": "444",
                "thread_id": "19:abc123@thread.tacv2",
            },
            _DeliveryTarget(channel_name="teams", channel_id="19:abc123@thread.tacv2"),
            True,
        ),
        # Another Teams conversation is another chat; the ;messageid=
        # suffix names a message inside it, not another conversation.
        (
            {"channel": "teams", "target": "19:other456@thread.tacv2"},
            _DeliveryTarget(
                channel_name="teams",
                channel_id="19:abc123@thread.tacv2;messageid=1700000000000",
            ),
            False,
        ),
        (
            {"channel": "teams", "target": "19:abc123@thread.tacv2"},
            _DeliveryTarget(
                channel_name="teams",
                channel_id="19:abc123@thread.tacv2;messageid=1700000000000",
            ),
            True,
        ),
        # No delivery target (the console): any send counts, as before.
        ({"channel": "tg", "target": "9999"}, None, True),
    ],
)
async def test_a_message_send_counts_only_when_it_reaches_the_asking_chat(
    arguments: dict[str, Any], delivery: _DeliveryTarget | None, expected: bool
) -> None:
    collector = await _collector_after_message(arguments)

    assert collector.handed_on(delivery) is expected


async def test_a_second_message_send_to_the_asking_chat_counts() -> None:
    collector = await _collector_after_message({"channel": "tg", "target": "9999"})
    await collector(
        {
            "kind": "tool_result",
            "tool_name": "message",
            "arguments": {"channel": "tg", "target": "4242"},
        }
    )

    assert collector.handed_on(_DeliveryTarget(channel_name="tg", channel_id="4242")) is True


async def test_spawning_still_counts_as_handing_on_whatever_the_chat() -> None:
    collector = _SynthesisStreamCollector()
    await collector(
        {"kind": "tool_result", "tool_name": "sessions_spawn", "arguments": {"task": "dig"}}
    )

    assert collector.handed_on(_DeliveryTarget(channel_name="tg", channel_id="4242")) is True
