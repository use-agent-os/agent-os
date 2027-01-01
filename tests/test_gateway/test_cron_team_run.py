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
from agentos.gateway.boot import _make_children_limit_resolver, dispatch_task_runtime_turn
from agentos.gateway.config import AgentOSRouterConfig, AttachmentsConfig, GatewayConfig
from agentos.gateway.routing import SourceKind, tool_context_from_envelope
from agentos.gateway.subagent_announce import announce_subagent_completion
from agentos.gateway.task_runtime import TaskRuntime
from agentos.provider import DoneEvent as ProviderDone
from agentos.provider import TextDeltaEvent as ProviderText
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import make_agent_run_handler
from agentos.scheduler.payloads import make_agent_turn_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, SessionTarget
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import current_tool_context

SPECIALISTS = 5

# Only ends a run that hangs. On a busy Windows runner every step that is written to
# the session store can take a second or two, and a run has many of them.
RUN_TIMEOUT_S = 120.0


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
        timeout_seconds=RUN_TIMEOUT_S,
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
        return await asyncio.wait_for(handler(job), timeout=RUN_TIMEOUT_S)
    finally:
        await runtime.shutdown()


class _Team:
    """A coordinator turn that hands work to five specialists and waits."""

    def __init__(self, *, hold_s: float) -> None:
        self.running = 0
        self.peak = 0
        self.handed_out = asyncio.Event()
        self.all_running = asyncio.Event()
        self.gave_up = False
        # How long a specialist holds its slot for the whole team to be up,
        # once all the work is handed out.
        self._hold_s = hold_s

    async def __call__(self, manager: SessionManager, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            if run.envelope.source_kind is SourceKind.CRON:
                try:
                    for n in range(SPECIALISTS):
                        spawned = json.loads(await sessions_tool.sessions_spawn(task=f"part {n}"))
                        assert spawned.get("status") != "error", spawned
                finally:
                    self.handed_out.set()
                await sessions_tool.sessions_yield()
                reply = "Team brief done."
            else:
                self.running += 1
                self.peak = max(self.peak, self.running)
                if self.running == SPECIALISTS:
                    self.all_running.set()
                # Hold the slot until the whole team is up, or long enough to
                # show that it never will be. The clock starts once all the
                # work is handed out: how long the spawns take is not measured.
                await self.handed_out.wait()
                if not self.gave_up:
                    try:
                        await asyncio.wait_for(self.all_running.wait(), timeout=self._hold_s)
                    except TimeoutError:
                        self.gave_up = True
                self.running -= 1
                reply = "part done"
            await manager.append_message(run.session_key, role="assistant", content=reply)
        finally:
            current_tool_context.reset(token)


async def test_a_job_run_as_a_coordinator_runs_its_team_at_its_own_limit(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Released as soon as all five run together; the bound only ends a run
    # where they never do.
    team = _Team(hold_s=10.0)

    result = await _run_job(storage, monkeypatch, _job("cmo"), team)

    assert result.session_key.startswith("cron:brief:run:")
    assert result.summary.startswith("Team brief done.")
    # cmo's max_concurrent_children is 5; the session key alone parses as main,
    # whose default of 2 used to apply.
    assert team.peak == SPECIALISTS


async def test_a_job_for_main_keeps_the_default_limit(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = _Team(hold_s=0.5)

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


class _Provider:
    """A model that records the request it is sent and replies in one line."""

    provider_name = "test"
    model = "test/model"

    def __init__(self) -> None:
        self.systems: list[str] = []

    def chat(self, messages: list[Any], tools: Any = None, config: Any = None) -> Any:
        self.systems.append(str(getattr(config, "system", "") or ""))
        return self._stream()

    async def _stream(self) -> AsyncIterator[Any]:
        yield ProviderText(text="ok")
        yield ProviderDone(stop_reason="end_turn", input_tokens=1, output_tokens=1)

    async def list_models(self) -> list[Any]:
        return []


class _Selector:
    def __init__(self, provider: _Provider) -> None:
        self.provider = provider

    def clone(self) -> Any:
        provider = self.provider

        class _Clone:
            current_config = SimpleNamespace(model="test/model")

            def override_model(self, model: str) -> None:
                self.current_config = SimpleNamespace(model=model)

            def resolve(self) -> _Provider:
                return provider

        return _Clone()


class _RealTurn:
    """The gateway's own turn handler and a real ``TurnRunner``; only the model is a stub.

    ``prompt`` is the system prompt that turn sent to the model.
    """

    def __init__(self, workspace: Any, **budgets: int) -> None:
        self.config = GatewayConfig(
            workspace_dir=str(workspace),
            state_dir=str(workspace.parent / "state"),
            attachments=AttachmentsConfig(media_root=str(workspace.parent / "media")),
            agentos_router=AgentOSRouterConfig(enabled=False),
            agent_stream_heartbeat_interval_seconds=0.0,
            **budgets,
        )
        self.provider = _Provider()
        self.runner: TurnRunner | None = None

    @property
    def prompt(self) -> str:
        assert len(self.provider.systems) == 1, self.provider.systems
        return self.provider.systems[0]

    async def __call__(self, manager: SessionManager, run: Any) -> None:
        if self.runner is None:
            self.runner = TurnRunner(
                provider_selector=_Selector(self.provider),
                tool_registry=ToolRegistry(),
                session_manager=manager,
                config=self.config,
            )

        async def _emit(*_args: Any, **_kwargs: Any) -> None:
            return None

        await dispatch_task_runtime_turn(
            run,
            config=self.config,
            session_manager=manager,
            turn_runner=self.runner,
            event_emitter=_emit,
        )


async def test_a_job_run_as_a_team_role_keeps_its_persona(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    workspace = tmp_path / "workspace"
    _seed_workspace(workspace, "main")
    _seed_workspace(workspace / "agents" / "cmo", "cmo")
    turn = _RealTurn(workspace)

    await _run_job(storage, monkeypatch, _job("cmo"), turn)

    assert "AGENTS-MARK:cmo" in turn.prompt
    assert "SOUL-MARK:cmo Brand-first." in turn.prompt
    assert "CMO Lead" in turn.prompt
    assert "TOOLS-MARK" in turn.prompt
    assert "SOUL-MARK:main" not in turn.prompt
    # What the reduced set protects stays out: the per-user profile and the
    # first-run interview.
    assert "USER-MARK" not in turn.prompt
    assert "BOOTSTRAP-MARK" not in turn.prompt


async def test_a_scheduled_runs_persona_is_bounded_like_other_bootstrap_files(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    workspace = tmp_path / "workspace"
    _seed_workspace(workspace / "agents" / "cmo", "cmo")
    (workspace / "agents" / "cmo" / "SOUL.md").write_text("x" * 5_000, encoding="utf-8")
    turn = _RealTurn(workspace, bootstrap_max_chars=400)

    await _run_job(storage, monkeypatch, _job("cmo"), turn)

    assert "[TRUNCATED: SOUL.md from 5000 chars]" in turn.prompt
    assert "x" * 401 not in turn.prompt


async def test_a_large_persona_does_not_push_out_the_runs_instructions(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    workspace = tmp_path / "workspace"
    cmo = workspace / "agents" / "cmo"
    _seed_workspace(cmo, "cmo")
    (cmo / "HEARTBEAT.md").write_text("HEARTBEAT-MARK\n", encoding="utf-8")
    (cmo / "SOUL.md").write_text("SOUL-MARK:cmo " + "s" * 5_000, encoding="utf-8")
    (cmo / "IDENTITY.md").write_text("name: CMO Lead\n" + "i" * 5_000, encoding="utf-8")
    # SOUL.md and IDENTITY.md alone would fill the shared budget.
    turn = _RealTurn(workspace, bootstrap_max_chars=600, bootstrap_total_max_chars=1_000)

    await _run_job(storage, monkeypatch, _job("cmo"), turn)

    assert "AGENTS-MARK:cmo" in turn.prompt
    assert "TOOLS-MARK" in turn.prompt
    assert "HEARTBEAT-MARK" in turn.prompt
    # The persona takes what is left, cut to fit.
    assert "SOUL-MARK:cmo" in turn.prompt
    assert "[TRUNCATED: SOUL.md from" in turn.prompt
    assert "s" * 601 not in turn.prompt


class _TwoLimits:
    async def list_agents(self, include_builtin: bool = True) -> list[dict[str, Any]]:
        return [
            {"id": "main", "subagents": {"max_concurrent_children": 8}},
            {"id": "cmo", "subagents": {"max_concurrent_children": SPECIALISTS}},
        ]


@pytest.mark.parametrize(
    ("session_key", "stored_agent_id"),
    [
        # A scheduled run: the key names no agent, the row does.
        ("cron:brief:run:abc123", "cmo"),
        # An older row that stored ``main`` under a key naming another agent:
        # the session runs as the key's agent, so the limit is that agent's.
        ("agent:cmo:webchat:legacy1", "main"),
    ],
)
async def test_the_limit_is_the_one_of_the_agent_the_session_runs_as(
    storage: SessionStorage, session_key: str, stored_agent_id: str
) -> None:
    manager = SessionManager(storage, inject_time_prefix=False, agent_registry=_TwoLimits())
    await manager.create(session_key, agent_id=stored_agent_id)
    row = await manager.get_session(session_key)
    assert row is not None and row.agent_id == stored_agent_id

    resolve = _make_children_limit_resolver(manager)

    assert await resolve(session_key) == SPECIALISTS
