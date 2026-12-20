"""How the gateway wires the Task Manager's live data, through its real boot code.

``dispatch_task_runtime_turn`` hands each stream event of a turn to the task
runtime (``TaskRun.stream_observer``) on the agent-loop path and on the
coding-agent (ACP) path; ``start_gateway_server`` installs one
``tasks.changed`` broadcaster on the runtime, and ``ServiceContainer.close``
removes it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos import run_kinds
from agentos.engine.types import DoneEvent, ToolUseStartEvent
from agentos.gateway import boot
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.task_runtime import TaskRuntime
from agentos.gateway.tasks_broadcast import TasksBroadcaster, install_tasks_broadcaster
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage

CHAT = "agent:main:webchat:owner"
HARNESS = "agent:main:acp:aaaa0001"


@pytest.fixture
async def mgr():
    store = SessionStorage(":memory:")
    await store.connect()
    manager = SessionManager(store, inject_time_prefix=False)
    yield manager
    await store.close()


class _Stream:
    """One turn's stream: a tool starts, then the turn ends when released."""

    def __init__(self, tool_name: str) -> None:
        self.tool_name = tool_name
        self.sent = asyncio.Event()
        self.release = asyncio.Event()

    async def events(self) -> AsyncIterator[Any]:
        yield ToolUseStartEvent(tool_use_id="t1", tool_name=self.tool_name)
        self.sent.set()
        await self.release.wait()
        yield DoneEvent(text="done")


class _TurnRunner:
    def __init__(self, stream: _Stream) -> None:
        self.stream = stream

    def run(self, *_args: Any, **_kwargs: Any) -> AsyncIterator[Any]:
        return self.stream.events()


def _runtime(mgr: SessionManager, tmp_path: Path, turn_runner: Any) -> TaskRuntime:
    config = GatewayConfig(
        workspace_dir=str(tmp_path / "workspace"), state_dir=str(tmp_path / "state")
    )

    async def _emit(*_args: Any) -> None:
        return None

    async def _handler(run: Any) -> None:
        await boot.dispatch_task_runtime_turn(
            run,
            config=config,
            session_manager=mgr,
            turn_runner=turn_runner,
            event_emitter=_emit,
        )

    return TaskRuntime(
        storage=mgr.storage, turn_handler=_handler, running_heartbeat_interval_s=None
    )


def _envelope(session_key: str) -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.WEB, source_name="test", agent_id="main", session_key=session_key
    )


async def _rows(mgr: SessionManager, runtime: TaskRuntime) -> list[dict[str, Any]]:
    ctx = RpcContext(conn_id="c", config=GatewayConfig(), session_manager=mgr, task_runtime=runtime)
    res = await get_dispatcher().dispatch("1", "tasks.active", {}, ctx)
    assert res.ok, res.error
    return res.payload["tasks"]


async def test_an_agent_loop_turn_reports_its_tool_through_the_gateway_dispatch(
    mgr: SessionManager, tmp_path: Path
) -> None:
    await mgr.create(CHAT, agent_id="main")
    stream = _Stream("read_file")
    runtime = _runtime(mgr, tmp_path, _TurnRunner(stream))
    handle = await runtime.enqueue(_envelope(CHAT), "go", run_kind=run_kinds.SESSION_TURN)
    await asyncio.wait_for(stream.sent.wait(), timeout=5)
    await asyncio.sleep(0)

    (row,) = await _rows(mgr, runtime)
    assert row["currentTool"] == "read_file"
    assert row["toolStartedAt"] is not None

    stream.release.set()
    await runtime.wait(handle.task_id, timeout=5)


async def test_a_coding_agent_turn_reports_a_tool_through_the_gateway_dispatch_but_never_its_label(
    mgr: SessionManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import acp_dispatch

    await mgr.create(
        HARNESS, agent_id="main", origin={"kind": "acp", "agent_id": "claude", "cwd": "/w"}
    )
    # A harness labels a read step with the bare file name: identifier-shaped.
    stream = _Stream("package.json")
    monkeypatch.setattr(acp_dispatch, "acp_turn_stream", lambda *_a, **_k: stream.events())
    runtime = _runtime(mgr, tmp_path, SimpleNamespace())
    handle = await runtime.enqueue(_envelope(HARNESS), "go", run_kind=run_kinds.ACP)
    await asyncio.wait_for(stream.sent.wait(), timeout=5)
    await asyncio.sleep(0)

    (live,) = runtime.live_tasks()
    assert live.tool_started_ms is not None  # the observer saw the step
    (row,) = await _rows(mgr, runtime)
    assert row["kind"] == "acp"
    assert row["currentTool"] is None
    assert row["toolStartedAt"] == live.tool_started_ms
    assert "package.json" not in json.dumps(row)

    stream.release.set()
    await runtime.wait(handle.task_id, timeout=5)


async def test_shutdown_removes_the_broadcaster(tmp_path: Path) -> None:
    async def _handler(_run: Any) -> None:
        return None

    runtime = TaskRuntime(storage=SimpleNamespace(), turn_handler=_handler)
    svc = boot.ServiceContainer(
        config=GatewayConfig(
            workspace_dir=str(tmp_path / "workspace"), state_dir=str(tmp_path / "state")
        )
    )
    svc.task_runtime = runtime
    svc._tasks_broadcaster = install_tasks_broadcaster(runtime)
    assert runtime._change_listeners == [svc._tasks_broadcaster]

    await svc.close()

    assert runtime._change_listeners == []
    assert svc._tasks_broadcaster is None


# ── start_gateway_server, with its services faked (as test_boot_lifecycle does) ──


class _FakeScheduler:
    def register_handler(self, *_args: Any) -> None:
        return None

    async def list_jobs(self) -> list[Any]:
        return []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class _FakeChannelManager:
    async def start_all(self) -> dict[str, bool]:
        return {}

    def start_errors(self) -> dict[str, dict[str, str]]:
        return {}

    def items(self) -> Any:
        return {}.items()

    def get(self, _name: str) -> Any:
        return None

    async def stop_all(self) -> None:
        return None


async def test_boot_installs_one_tasks_broadcaster_on_the_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway.boot_lifecycle import BootLedger, BootTracker

    holder: dict[str, Any] = {}

    async def fake_build_services(**kwargs: Any) -> Any:
        async def close() -> None:
            return None

        svc = SimpleNamespace(
            provider_selector=object(),
            tool_registry=object(),
            session_manager=object(),
            skill_loader=object(),
            usage_tracker=object(),
            config=kwargs["config"],
            memory_sync_managers={},
            model_catalog=None,
            memory_retrievers={},
            turn_capture_services={},
            cron_scheduler=_FakeScheduler(),
            task_runtime=None,
            agent_registry=None,
            memory_managers={},
            memory_stores={},
            _turn_runner_ref=[],
            close=close,
        )
        holder["svc"] = svc
        return svc

    class FakeTurnRunner:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def set_session_lock_provider(self, _provider: Any) -> None:
            pass

    monkeypatch.setattr("agentos.engine.runtime.TurnRunner", FakeTurnRunner)
    monkeypatch.setattr(boot, "build_services", fake_build_services)
    monkeypatch.setattr(boot, "_setup_file_logging", lambda config: None)
    monkeypatch.setattr(boot, "emit_skill_filter_banner", lambda config: None)
    monkeypatch.setattr(boot, "_start_trading_engine", lambda *_a: None)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.acquire", lambda self: None)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.release", lambda self: None)
    config = GatewayConfig(
        state_dir=str(tmp_path / "state"),
        workspace_dir=str(tmp_path / "workspace"),
        control_ui={"enabled": False},
        channels={"channels": []},
    )
    tracker = BootTracker(BootLedger(tmp_path / "state" / "sessions.db"), clock=lambda: 1.0, pid=1)
    server = await boot.start_gateway_server(
        config=config, channel_manager=_FakeChannelManager(), run=False, boot_tracker=tracker
    )
    try:
        svc = holder["svc"]
        listeners = svc.task_runtime._change_listeners
        assert len(listeners) == 1
        assert isinstance(listeners[0], TasksBroadcaster)
        assert listeners[0] is svc._tasks_broadcaster
    finally:
        await server.close()
