"""A manual run ("Run now") runs in a scheduler-owned task, not the caller's (#4204).

``cron.run`` used to await the whole run. Its request is a barrier in the
connection's start queue, so a long job held every later request on that
connection until it timed out with ``REQUEST_START_TIMEOUT``: the app could
not list runs or start another one. ``run_job_now(wait=False)`` now returns
once the run is reserved and started; the scheduler finishes it, records it
and publishes it, and still cancels it on shutdown or when the job is deleted.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect, WebSocketState

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc.registry import RpcRegistry
from agentos.gateway.rpc_cron import _handle_cron_run, _handle_cron_runs
from agentos.gateway.websocket import RequestStartQueue, WsConnection, _message_loop
from agentos.scheduler.engine import SchedulerEngine
from agentos.scheduler.persistence import JobStore
from agentos.scheduler.types import (
    CronJob,
    JobExecution,
    JobStatus,
    ManualRunStatus,
    ScheduleKind,
    SessionTarget,
)

_JOB_ID = "job-bg"


def _job() -> CronJob:
    return CronJob(
        id=_JOB_ID,
        name=_JOB_ID,
        cron_expr="0 3 * * *",
        handler_key="agent_run",
        payload={"kind": "agent_turn", "task": "long", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        schedule_kind=ScheduleKind.CRON,
        next_run_at=datetime.now(UTC) + timedelta(hours=1),
        status=JobStatus.PENDING,
    )


class _BlockingHandler:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False

    async def __call__(self, job: CronJob) -> str:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return "done"


@pytest.fixture
async def engine() -> AsyncIterator[tuple[SchedulerEngine, JobStore, _BlockingHandler]]:
    store = JobStore(":memory:")
    await store.open()
    await store.save(_job())
    eng = SchedulerEngine(store)
    handler = _BlockingHandler()
    eng.register_handler("agent_run", handler)
    try:
        yield eng, store, handler
    finally:
        await eng.stop()
        await store.close()


def _recorder(eng: SchedulerEngine) -> asyncio.Queue[JobExecution]:
    recorded: asyncio.Queue[JobExecution] = asyncio.Queue()

    async def _listener(job: CronJob | None, execution: JobExecution) -> None:
        await recorded.put(execution)

    eng.add_run_listener(_listener)
    return recorded


async def test_run_without_waiting_returns_before_the_handler_finishes(engine) -> None:
    eng, store, handler = engine
    recorded = _recorder(eng)

    result = await asyncio.wait_for(eng.run_job_now(_JOB_ID, wait=False), timeout=2.0)

    assert result.status is ManualRunStatus.ACCEPTED
    assert result.execution is None
    assert result.started_at is not None
    await asyncio.wait_for(handler.started.wait(), timeout=2.0)
    # The run holds the job: a second Run now is refused as busy, at once.
    again = await asyncio.wait_for(eng.run_job_now(_JOB_ID, wait=False), timeout=2.0)
    assert again.status is ManualRunStatus.BUSY

    handler.release.set()
    execution = await asyncio.wait_for(recorded.get(), timeout=2.0)
    assert execution.success is True
    assert execution.summary == "done"
    runs = await store.list_executions(_JOB_ID)
    assert [run.id for run in runs] == [execution.id]
    job = await store.get(_JOB_ID)
    assert job is not None and job.reservation_token == ""


async def test_a_waiting_caller_that_is_cancelled_does_not_stop_the_run(engine) -> None:
    eng, _store, handler = engine
    recorded = _recorder(eng)

    caller = asyncio.create_task(eng.run_job_now(_JOB_ID))
    await asyncio.wait_for(handler.started.wait(), timeout=2.0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller

    assert handler.cancelled is False
    handler.release.set()
    execution = await asyncio.wait_for(recorded.get(), timeout=2.0)
    assert execution.success is True


async def test_waiting_still_returns_the_finished_execution(engine) -> None:
    eng, _store, handler = engine
    handler.release.set()

    result = await asyncio.wait_for(eng.run_job_now(_JOB_ID), timeout=2.0)

    assert result.status is ManualRunStatus.ACCEPTED
    assert result.execution is not None and result.execution.summary == "done"


async def test_scheduler_stop_cancels_a_background_manual_run(engine) -> None:
    eng, _store, handler = engine

    await eng.run_job_now(_JOB_ID, wait=False)
    await asyncio.wait_for(handler.started.wait(), timeout=2.0)
    await asyncio.wait_for(eng.stop(), timeout=2.0)

    assert handler.cancelled is True
    assert not eng._timer._manual


async def test_deleting_the_job_cancels_its_background_manual_run(engine) -> None:
    eng, _store, handler = engine

    await eng.run_job_now(_JOB_ID, wait=False)
    await asyncio.wait_for(handler.started.wait(), timeout=2.0)
    await eng.delete_job(_JOB_ID)
    for _ in range(50):
        if handler.cancelled:
            break
        await asyncio.sleep(0.01)

    assert handler.cancelled is True


# ── the RPC over a real connection ────────────────────────────────────────


class _FakeWs:
    client_state = WebSocketState.CONNECTED

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.got_sent = asyncio.Event()

    async def receive_text(self) -> str:
        raw = await self.inbox.get()
        if raw is None:
            raise WebSocketDisconnect()
        return raw

    async def send_text(self, raw: str) -> None:
        self.sent.append(json.loads(raw))
        self.got_sent.set()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        return None


def _req(req_id: str, method: str, params: dict[str, Any]) -> str:
    return json.dumps({"type": "req", "id": req_id, "method": method, "params": params})


async def _answered(ws: _FakeWs, req_id: str) -> dict[str, Any]:
    while True:
        for frame in ws.sent:
            if frame.get("id") == req_id:
                return frame
        ws.got_sent.clear()
        await ws.got_sent.wait()


async def test_cron_run_does_not_hold_the_connection_for_the_whole_run(engine) -> None:
    eng, _store, handler = engine
    recorded = _recorder(eng)
    registry = RpcRegistry()
    registry.register("cron.run", _handle_cron_run)
    registry.register("cron.runs", _handle_cron_runs)
    ws = _FakeWs()
    conn = WsConnection(
        conn_id="c",
        ws=ws,  # type: ignore[arg-type]
        access=AccessContext(
            surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True
        ),
    )
    loop = asyncio.create_task(
        _message_loop(
            conn,
            GatewayConfig(),
            registry,
            None,
            cron_scheduler=eng,
            start_queue=RequestStartQueue(start_timeout_s=0.5),
        )
    )

    await ws.inbox.put(_req("1", "cron.run", {"id": _JOB_ID}))
    started = await asyncio.wait_for(_answered(ws, "1"), timeout=2.0)
    assert started["ok"] is True
    assert started["payload"]["status"] == "accepted"
    assert started["payload"]["started"] is True
    assert started["payload"]["jobId"] == _JOB_ID
    await asyncio.wait_for(handler.started.wait(), timeout=2.0)

    # The handler is still blocked, yet the next requests on the connection
    # start and answer instead of timing out with REQUEST_START_TIMEOUT.
    await ws.inbox.put(_req("2", "cron.runs", {"id": _JOB_ID}))
    await ws.inbox.put(_req("3", "cron.run", {"id": _JOB_ID}))
    runs = await asyncio.wait_for(_answered(ws, "2"), timeout=2.0)
    busy = await asyncio.wait_for(_answered(ws, "3"), timeout=2.0)
    assert runs["ok"] is True and runs["payload"] == []
    assert busy["ok"] is True
    assert busy["payload"]["success"] is False
    assert busy["payload"]["status"] == "busy"

    # The client goes away; the run carries on and is recorded.
    await ws.inbox.put(None)
    await asyncio.wait_for(loop, timeout=2.0)
    assert handler.cancelled is False
    handler.release.set()
    execution = await asyncio.wait_for(recorded.get(), timeout=2.0)
    assert execution.success is True
