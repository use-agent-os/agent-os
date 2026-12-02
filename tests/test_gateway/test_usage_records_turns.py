"""Scheduled and subagent turns land in the per-call usage history.

A cron run goes through the scheduler's real handler onto a real
``TaskRuntime``; its turn runs a real ``Agent`` billed to a ``UsageTracker``
with a history file, then delegates with the real ``sessions_spawn`` and
``sessions_yield`` tools. The child runs as a real subagent task with an
``Agent`` of its own. Both turns' model calls must be in ``usage.daily``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.engine import Agent, AgentConfig
from agentos.engine.usage import UsageTracker
from agentos.gateway import subagent_announce
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import SourceKind, tool_context_from_envelope
from agentos.gateway.rpc_usage import _handle_usage_daily
from agentos.gateway.subagent_announce import announce_subagent_completion
from agentos.gateway.task_runtime import TaskRuntime
from agentos.provider import DoneEvent as ProviderDone
from agentos.provider.types import TextDeltaEvent
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import make_agent_run_handler
from agentos.scheduler.payloads import make_agent_turn_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, SessionTarget
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import current_tool_context

RUN_SESSION = "cron:brief:usage"


@pytest.fixture
async def storage(tmp_path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


class _Model:
    """One reply per call, reporting fixed usage for a fixed model."""

    provider_name = "stub"

    def __init__(self, model: str, input_tokens: int) -> None:
        self.model = model
        self.input_tokens = input_tokens

    def chat(self, messages: list[Any], tools: Any = None, config: Any = None) -> Any:
        return self._stream()

    async def _stream(self) -> Any:
        yield TextDeltaEvent(text="done")
        yield ProviderDone(
            stop_reason="end_turn",
            input_tokens=self.input_tokens,
            output_tokens=3,
            model=self.model,
            billed_cost=0.01,
        )


class _Turns:
    """The cron turn bills a model call, then delegates; the child bills its own."""

    def __init__(self, manager: SessionManager, tracker: UsageTracker) -> None:
        self.manager = manager
        self.tracker = tracker
        self.spawned: dict[str, Any] = {}

    async def __call__(self, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            cron = run.envelope.source_kind is SourceKind.CRON
            agent = Agent(
                provider=_Model("parent-model" if cron else "child-model", 100 if cron else 40),
                config=AgentConfig(),
                session_key=run.session_key,
                usage_tracker=self.tracker,
            )
            async for _event in agent.run_turn("go"):
                pass
            if cron:
                self.spawned = json.loads(await sessions_tool.sessions_spawn(task="check it"))
                await sessions_tool.sessions_yield()
            await self.manager.append_message(run.session_key, role="assistant", content="ok")
        finally:
            current_tool_context.reset(token)


async def test_a_cron_turn_and_its_subagent_are_both_recorded(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    manager = SessionManager(storage, inject_time_prefix=False)
    turns = _Turns(manager, tracker)
    runtime: TaskRuntime

    async def _announce(event: Any) -> None:
        await announce_subagent_completion(event, session_manager=manager, task_runtime=runtime)

    runtime = TaskRuntime(
        storage=storage,
        turn_handler=turns,
        terminal_listener=_announce,
        max_concurrency=1,
        running_heartbeat_interval_s=None,
    )
    monkeypatch.setattr(sessions_tool, "_session_manager", manager)
    monkeypatch.setattr(sessions_tool, "_task_runtime", runtime)
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    monkeypatch.setattr(subagent_announce, "_INLINE_SETTLE_POLL_S", 0.0)
    handler = make_agent_run_handler(
        DeliveryChain(),
        session_manager_ref=lambda: manager,
        task_runtime_ref=lambda: runtime,
    )
    job = CronJob(
        id="brief",
        name="Daily brief",
        handler_key="agent_run",
        payload=make_agent_turn_payload("write the brief"),
        session_target=SessionTarget.SESSION,
        session_key=RUN_SESSION,
        timeout_seconds=30.0,
        tool_policy={"delegation": True},
        delivery=DeliveryConfig(best_effort=True),
    )
    try:
        await asyncio.wait_for(handler(job), timeout=20)
    finally:
        await runtime.shutdown()

    child = turns.spawned["session_key"]
    rows = await asyncio.to_thread(tracker.query_usage)
    assert sorted((r["sessionKey"], r["model"], r["inputTokens"]) for r in rows) == sorted(
        [(RUN_SESSION, "parent-model", 100), (child, "child-model", 40)]
    )

    ctx = type("Ctx", (), {"usage_tracker": tracker, "access": None})()
    today = datetime.now(UTC).date().isoformat()
    daily = await _handle_usage_daily({"startDate": today, "endDate": today}, ctx)
    assert daily["days"][0]["inputTokens"] == 140
    assert daily["totals"]["sessions"] == 2
    assert {m["model"] for m in daily["models"]} == {"parent-model", "child-model"}


async def test_the_gateway_keeps_the_history_in_its_state_dir(tmp_path) -> None:
    """``build_services`` wires ``usage.db``, and closing it writes what is queued."""
    import sqlite3

    from agentos.gateway.boot import build_services

    state = tmp_path / "state"
    config = GatewayConfig.model_validate({"state_dir": str(state)})
    svc = await build_services(
        config=config, session_db_path=str(state / "sessions.db"), start_scheduler=False
    )
    try:
        svc.usage_tracker.add("agent:main:webchat:a", input_tokens=5, output_tokens=1, model_id="m")
    finally:
        await svc.close()

    conn = sqlite3.connect(state / "usage.db")
    try:
        assert conn.execute("SELECT session_key FROM usage_records").fetchall() == [
            ("agent:main:webchat:a",)
        ]
    finally:
        conn.close()


async def test_an_in_memory_gateway_keeps_no_history_file(tmp_path) -> None:
    from agentos.gateway.boot import build_services

    config = GatewayConfig.model_validate({"state_dir": str(tmp_path / "state")})
    svc = await build_services(config=config, start_scheduler=False)
    try:
        assert svc.usage_tracker._db_path is None
    finally:
        await svc.close()
    assert not (tmp_path / "state" / "usage.db").exists()


async def test_a_chat_turn_through_the_gateways_turn_handler_is_recorded(tmp_path) -> None:
    """The gateway's own TurnRunner and turn handler bill ``svc.usage_tracker``.

    ``build_services`` with a state dir, ``build_turn_runner_from_services``
    and ``dispatch_task_runtime_turn`` on a real ``TaskRuntime``, exactly as
    the gateway wires a web chat turn; only the model is a stub.
    """
    import sqlite3
    from types import SimpleNamespace

    from agentos.gateway.boot import (
        build_services,
        build_turn_runner_from_services,
        dispatch_task_runtime_turn,
    )
    from agentos.gateway.routing import RouteEnvelope
    from agentos.gateway.session_services import get_session_storage
    from agentos.session.models import AgentTaskStatus

    model = _Model("chat-model", 70)

    class _Selector:
        def clone(self) -> Any:
            class _Clone:
                current_config = SimpleNamespace(model="chat-model")

                def override_model(self, name: str) -> None:
                    self.current_config = SimpleNamespace(model=name)

                def resolve(self) -> _Model:
                    return model

            return _Clone()

    state = tmp_path / "state"
    (tmp_path / "ws").mkdir()
    config = GatewayConfig.model_validate(
        {
            "state_dir": str(state),
            "workspace_dir": str(tmp_path / "ws"),
            "agentos_router": {"enabled": False},
            "agent_stream_heartbeat_interval_seconds": 0.0,
        }
    )
    svc = await build_services(
        config=config, session_db_path=str(state / "sessions.db"), start_scheduler=False
    )
    key = "agent:main:webchat:usage"
    try:
        svc.provider_selector = _Selector()
        runner = build_turn_runner_from_services(svc)

        async def _emit(*_args: Any, **_kwargs: Any) -> None:
            return None

        async def _handler(run: Any) -> None:
            await dispatch_task_runtime_turn(
                run,
                config=config,
                session_manager=svc.session_manager,
                turn_runner=runner,
                event_emitter=_emit,
            )

        runtime = TaskRuntime(
            storage=get_session_storage(svc.session_manager) or svc.session_manager,
            turn_handler=_handler,
            running_heartbeat_interval_s=None,
        )
        await svc.session_manager.create(key, agent_id="main")
        envelope = RouteEnvelope(
            source_kind=SourceKind.WEB,
            source_name="test",
            agent_id="main",
            session_key=key,
            input_provenance={"kind": "web_message"},
        )
        try:
            handle = await runtime.enqueue(envelope, "hello")
            record = await runtime.wait(handle.task_id, timeout=20)
        finally:
            await runtime.shutdown(timeout=2.0)
        assert record.status == AgentTaskStatus.SUCCEEDED, record
    finally:
        await svc.close()  # the graceful stop writes what is queued

    conn = sqlite3.connect(state / "usage.db")
    try:
        rows = conn.execute(
            "SELECT session_key, agent_id, model, input_tokens FROM usage_records"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [(key, "main", "chat-model", 70)]
