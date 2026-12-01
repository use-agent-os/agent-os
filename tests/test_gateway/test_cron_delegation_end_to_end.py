"""A delegating cron run, through the real runtime, session store and announce.

The scheduler's handler enqueues the cron turn on a real ``TaskRuntime`` with
one slot. The turn calls the real ``sessions_spawn`` and ``sessions_yield``
tools; the child runs as a real subagent task and its completion goes through
``announce_subagent_completion``, exactly as the gateway wires it. The run has
to get the child's answer inside its own turn, on one slot, with no wake turn
left behind on the run's session.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.gateway import subagent_announce
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import SourceKind, tool_context_from_envelope
from agentos.gateway.subagent_announce import announce_subagent_completion
from agentos.gateway.task_runtime import TaskRuntime
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import make_agent_run_handler
from agentos.scheduler.payloads import make_agent_turn_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, SessionTarget
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskStatus
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import current_tool_context

RUN_SESSION = "cron:brief:e2e"


@pytest.fixture
async def storage(tmp_path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


def _job(tool_policy: dict[str, Any]) -> CronJob:
    return CronJob(
        id="brief",
        name="Daily brief",
        handler_key="agent_run",
        payload=make_agent_turn_payload("write the brief"),
        session_target=SessionTarget.SESSION,
        session_key=RUN_SESSION,
        timeout_seconds=30.0,
        tool_policy=tool_policy,
        delivery=DeliveryConfig(best_effort=True),
    )


class _Company:
    """A cron turn that delegates a review, and the reviewer it delegates to."""

    def __init__(self, manager: SessionManager, *, waits: bool) -> None:
        self.manager = manager
        self.waits = waits
        self.spawned: dict[str, Any] = {}
        self.yielded = ""
        self.turns: list[str] = []
        self.child_may_finish = asyncio.Event()

    async def __call__(self, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            self.turns.append(run.session_key)
            if run.envelope.source_kind is SourceKind.CRON:
                self.spawned = json.loads(
                    await sessions_tool.sessions_spawn(task="check the facts in the brief")
                )
                if self.waits:
                    self.yielded = await sessions_tool.sessions_yield()
                await self.manager.append_message(
                    run.session_key, role="assistant", content="Brief written and reviewed."
                )
            else:
                await self.child_may_finish.wait()
                await self.manager.append_message(
                    run.session_key, role="assistant", content="Two facts are wrong."
                )
        finally:
            current_tool_context.reset(token)


async def _run(storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, *, waits: bool) -> Any:
    manager = SessionManager(storage, inject_time_prefix=False)
    company = _Company(manager, waits=waits)
    runtime: TaskRuntime

    async def _announce(event: Any) -> None:
        await announce_subagent_completion(event, session_manager=manager, task_runtime=runtime)

    runtime = TaskRuntime(
        storage=storage,
        turn_handler=company,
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
    try:
        running = asyncio.create_task(handler(_job({"delegation": True})))
        company.child_may_finish.set()
        result = await asyncio.wait_for(running, timeout=20)
        run_tasks = await runtime.list(session_key=RUN_SESSION)
    finally:
        await runtime.shutdown()
    return company, result, run_tasks


async def test_the_run_gets_its_subagents_answer_inside_its_own_turn(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    company, result, run_tasks = await _run(storage, monkeypatch, waits=True)

    assert company.spawned["completion_delivery"] == "returned_by_sessions_yield"
    assert "Two facts are wrong." in company.yielded
    assert "Subagents: 1/1 succeeded" in company.yielded
    assert result.summary == "Brief written and reviewed."
    # One turn on the run's session: the child's completion was returned to
    # it, not pushed back as a wake turn after the run was recorded.
    assert [task.status for task in run_tasks] == [AgentTaskStatus.SUCCEEDED]
    assert company.turns == [RUN_SESSION, company.spawned["session_key"]]


async def test_a_subagent_the_turn_did_not_wait_for_still_ends_up_in_the_run(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    company, result, run_tasks = await _run(storage, monkeypatch, waits=False)

    assert company.yielded == ""
    assert result.summary.startswith("Brief written and reviewed.")
    assert "[subagent main: succeeded]" in result.summary
    assert "Two facts are wrong." in result.summary
    assert [task.status for task in run_tasks] == [AgentTaskStatus.SUCCEEDED]
