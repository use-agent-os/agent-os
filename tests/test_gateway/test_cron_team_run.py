"""A scheduled job run as a team coordinator, through the real scheduler path.

The scheduler's handler enqueues the cron turn on a real ``TaskRuntime`` wired
with the gateway's per-parent limit resolver, over a real session store. The
job names its agent (``cmo``); its run session key (``cron:<job>:run:<id>``)
names none. The run has to be that agent: its persona in the prompt, and its
own ``subagents.max_concurrent_children`` for the children it starts.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.engine.runtime import TurnRunner
from agentos.gateway import subagent_announce
from agentos.gateway.boot import _make_children_limit_resolver
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import SourceKind, tool_context_from_envelope
from agentos.gateway.subagent_announce import announce_subagent_completion
from agentos.gateway.task_runtime import TaskRuntime
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import make_agent_run_handler
from agentos.scheduler.payloads import make_agent_turn_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, SessionTarget
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import current_tool_context

SPECIALISTS = 5


@pytest.fixture
async def storage(tmp_path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


class _Registry:
    """The team as the agent registry lists it: ``cmo`` may run five at once."""

    async def list_agents(self, include_builtin: bool = True) -> list[dict[str, Any]]:
        return [
            {"id": "main"},
            {"id": "cmo", "subagents": {"max_concurrent_children": SPECIALISTS}},
        ]


def _job(agent_id: str) -> CronJob:
    return CronJob(
        id="brief",
        name="Morning brief",
        handler_key="agent_run",
        payload=make_agent_turn_payload("brief the team", agent_id=agent_id),
        session_target=SessionTarget.ISOLATED,
        timeout_seconds=30.0,
        tool_policy={"delegation": True},
        delivery=DeliveryConfig(best_effort=True),
    )


async def _run_job(
    storage: SessionStorage,
    monkeypatch: pytest.MonkeyPatch,
    job: CronJob,
    turn_handler: Any,
) -> Any:
    manager = SessionManager(storage, inject_time_prefix=False, agent_registry=_Registry())
    runtime: TaskRuntime

    async def _announce(event: Any) -> None:
        await announce_subagent_completion(event, session_manager=manager, task_runtime=runtime)

    runtime = TaskRuntime(
        storage=storage,
        turn_handler=lambda run: turn_handler(manager, run),
        terminal_listener=_announce,
        max_concurrency=SPECIALISTS + 1,
        # The gateway's ``[subagents] max_concurrent_children`` default.
        max_concurrent_children=2,
        children_limit_resolver=_make_children_limit_resolver(manager),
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
        return await asyncio.wait_for(handler(job), timeout=20)
    finally:
        await runtime.shutdown()


class _Team:
    """A coordinator turn that hands work to five specialists and waits."""

    def __init__(self) -> None:
        self.running = 0
        self.peak = 0
        self.all_running = asyncio.Event()

    async def __call__(self, manager: SessionManager, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            if run.envelope.source_kind is SourceKind.CRON:
                for n in range(SPECIALISTS):
                    spawned = json.loads(await sessions_tool.sessions_spawn(task=f"part {n}"))
                    assert spawned.get("status") != "error", spawned
                await sessions_tool.sessions_yield()
                reply = "Team brief done."
            else:
                self.running += 1
                self.peak = max(self.peak, self.running)
                if self.running == SPECIALISTS:
                    self.all_running.set()
                # Hold the slot until the whole team is up, or long enough to
                # show that it never will be.
                try:
                    await asyncio.wait_for(self.all_running.wait(), timeout=0.5)
                except TimeoutError:
                    pass
                self.running -= 1
                reply = "part done"
            await manager.append_message(run.session_key, role="assistant", content=reply)
        finally:
            current_tool_context.reset(token)


async def test_a_job_run_as_a_coordinator_runs_its_team_at_its_own_limit(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = _Team()

    result = await _run_job(storage, monkeypatch, _job("cmo"), team)

    assert result.session_key.startswith("cron:brief:run:")
    assert result.summary.startswith("Team brief done.")
    # cmo's max_concurrent_children is 5; the session key alone parses as main,
    # whose default of 2 used to apply.
    assert team.peak == SPECIALISTS


async def test_a_job_for_main_keeps_the_default_limit(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = _Team()

    result = await _run_job(storage, monkeypatch, _job("main"), team)

    assert result.summary.startswith("Team brief done.")
    assert team.peak == 2


def _seed_workspace(root: Any, agent: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "AGENTS.md").write_text(f"AGENTS-MARK:{agent}\n", encoding="utf-8")
    (root / "SOUL.md").write_text(f"SOUL-MARK:{agent} Brand-first.\n", encoding="utf-8")
    (root / "IDENTITY.md").write_text(f"name: {agent.upper()} Lead\n", encoding="utf-8")
    (root / "TOOLS.md").write_text("TOOLS-MARK\n", encoding="utf-8")
    (root / "USER.md").write_text("USER-MARK: private profile\n", encoding="utf-8")
    (root / "BOOTSTRAP.md").write_text("BOOTSTRAP-MARK: first-run interview\n", encoding="utf-8")


class _PromptCapture:
    """A turn that assembles the real system prompt for its agent and session."""

    def __init__(self, runner: TurnRunner) -> None:
        self.runner = runner
        self.prompt = ""
        self.metadata: dict[str, Any] = {}

    async def __call__(self, manager: SessionManager, run: Any) -> None:
        assembled = self.runner._assemble_prompt(
            run.envelope.agent_id,
            [],
            session_key=run.session_key,
            prompt_metadata=self.metadata,
        )
        self.prompt = "\n".join(assembled) if isinstance(assembled, tuple) else assembled
        await manager.append_message(run.session_key, role="assistant", content="ok")


def _runner(workspace: Any, **budgets: int) -> TurnRunner:
    return TurnRunner(
        provider_selector=None,
        config=SimpleNamespace(
            workspace_dir=str(workspace),
            memory=SimpleNamespace(source="workspace"),
            tools=SimpleNamespace(profile=None),
            **budgets,
        ),
    )


async def test_a_job_run_as_a_team_role_keeps_its_persona(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    workspace = tmp_path / "workspace"
    _seed_workspace(workspace, "main")
    _seed_workspace(workspace / "agents" / "cmo", "cmo")
    capture = _PromptCapture(_runner(workspace))

    await _run_job(storage, monkeypatch, _job("cmo"), capture)

    files = {report.filename for report in capture.metadata["bootstrap_files"]}
    assert files == {"AGENTS.md", "SOUL.md", "IDENTITY.md", "TOOLS.md"}
    assert "AGENTS-MARK:cmo" in capture.prompt
    assert "SOUL-MARK:cmo Brand-first." in capture.prompt
    assert "CMO Lead" in capture.prompt
    assert "SOUL-MARK:main" not in capture.prompt
    # What the reduced set protects stays out: the per-user profile and the
    # first-run interview.
    assert "USER-MARK" not in capture.prompt
    assert "BOOTSTRAP-MARK" not in capture.prompt


async def test_a_scheduled_runs_persona_is_bounded_like_other_bootstrap_files(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    workspace = tmp_path / "workspace"
    _seed_workspace(workspace / "agents" / "cmo", "cmo")
    (workspace / "agents" / "cmo" / "SOUL.md").write_text("x" * 5_000, encoding="utf-8")
    capture = _PromptCapture(_runner(workspace, bootstrap_max_chars=400))

    await _run_job(storage, monkeypatch, _job("cmo"), capture)

    soul = next(r for r in capture.metadata["bootstrap_files"] if r.filename == "SOUL.md")
    assert soul.raw_chars == 5_000
    assert soul.truncated is True
    assert soul.injected_chars <= 400
    assert "[TRUNCATED: SOUL.md from 5000 chars]" in capture.prompt
