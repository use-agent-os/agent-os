"""A cron job can hand work to subagents, when its operator says so.

Off by default: a cron turn still never gets ``sessions_spawn``. An operator
opts a job in with ``tool_policy["delegation"] = True`` (``--delegation``),
and that job's turn may then start subagents, wait for them, and list or stop
them. The grant stays inside what was already safe to hand out:

- a child is clipped to the cron turn's own tools and elevation;
- another agent is reachable only when ``subagents.allow_agents`` names it;
- only an interactive CLI or Web caller may create or edit a delegating job;
- the run owns its children: it collects the ones its turn left running and
  stops the ones still running at its deadline.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
import agentos.tools.builtin.control as control_mod
from agentos.gateway import subagent_announce
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import (
    RouteEnvelope,
    build_cron_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc_cron import (
    _handle_cron_add,
    _handle_cron_update,
    _job_to_wire,
    _normalize_tool_policy,
    _tool_policy_from_params,
    _tool_policy_to_wire,
)
from agentos.permissions import cron_tool_policy_delegation, normalize_cron_delegation
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import make_agent_run_handler
from agentos.scheduler.ops import SchedulerOps
from agentos.scheduler.payloads import (
    make_agent_turn_payload,
    make_reminder_payload,
    make_system_event_payload,
)
from agentos.scheduler.persistence import JobStore
from agentos.scheduler.types import CronJob, DeliveryConfig, ScheduleKind, SessionTarget
from agentos.session.models import AgentTaskStatus
from agentos.tools.authority import AUTHORITY_METADATA_KEY
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.builtin.control import cron as cron_tool
from agentos.tools.policy import apply_tool_policy_from_config
from agentos.tools.policy_runtime import ToolSurfaceCapabilities, resolve_runtime_tool_surface
from agentos.tools.registry import get_default_registry
from agentos.tools.types import (
    CRON_AGENT_DENY,
    CRON_DELEGATION_EXTRA_ALLOW,
    CallerKind,
    InteractionMode,
    ToolContext,
    ToolError,
    current_tool_context,
)

_DELEGATION_TOOLS = ("sessions_spawn", "sessions_yield")
_HOST_TOOLS = ("exec_command", "write_file", "edit_file")


# ---------------------------------------------------------------------------
# The tool surface
# ---------------------------------------------------------------------------


def _job(tool_policy: dict[str, Any] | None = None, **overrides: Any) -> CronJob:
    fields: dict[str, Any] = {
        "id": "brief",
        "name": "Daily brief",
        "handler_key": "agent_run",
        "payload": make_agent_turn_payload("write the brief", "coordinator"),
        "session_target": SessionTarget.ISOLATED,
        "tool_policy": tool_policy or {},
        "delivery": DeliveryConfig(best_effort=True),
    }
    return CronJob(**{**fields, **overrides})


def _resolve(
    envelope: RouteEnvelope,
    config: GatewayConfig | None = None,
    *,
    available: list[str] | None = None,
) -> ToolContext:
    """The layers ``Runtime._build_tools`` applies, in the same order."""
    ctx = tool_context_from_envelope(envelope)
    ctx = apply_tool_policy_from_config(
        ctx,
        available_tools=available or get_default_registry().list_names(),
        config=config or GatewayConfig(),
    )
    return resolve_runtime_tool_surface(
        ctx,
        capabilities=ToolSurfaceCapabilities(
            session_manager=True, task_runtime=True, scheduler=True, gateway_config=True
        ),
    )


def _cron_ctx(tool_policy: dict[str, Any] | None = None, **kwargs: Any) -> ToolContext:
    envelope = build_cron_route_envelope(
        _job(tool_policy), session_key="cron:brief:run:1", agent_id="coordinator"
    )
    return _resolve(envelope, **kwargs)


def _offered(ctx: ToolContext, name: str) -> bool:
    return name not in ctx.denied_tools and (ctx.allowed_tools is None or name in ctx.allowed_tools)


def test_a_cron_turn_does_not_delegate_by_default() -> None:
    assert "sessions_spawn" in CRON_AGENT_DENY
    for policy in (None, {"elevated": "bypass"}, {"delegation": False}):
        ctx = _cron_ctx(policy)
        for name in _DELEGATION_TOOLS:
            assert not _offered(ctx, name), (policy, name)


def test_an_also_allow_list_cannot_stand_in_for_the_opt_in() -> None:
    ctx = _cron_ctx({"elevated": "bypass", "also_allow": list(_DELEGATION_TOOLS)})

    assert not _offered(ctx, "sessions_spawn")


def test_a_delegating_job_may_start_and_wait_for_subagents() -> None:
    assert set(_DELEGATION_TOOLS) == CRON_DELEGATION_EXTRA_ALLOW
    ctx = _cron_ctx({"delegation": True})

    for name in _DELEGATION_TOOLS:
        assert _offered(ctx, name), name
    # Nothing else moved: no messaging another session, no scheduling, no
    # interactive or operator tool, and still no shell without elevation.
    for name in ("sessions_send", "subagents", "acp", "cron", "message", *_HOST_TOOLS):
        assert not _offered(ctx, name), name
    assert ctx.elevated is None


def test_delegation_and_elevation_are_independent_grants() -> None:
    ctx = _cron_ctx({"delegation": True, "elevated": "bypass"})

    assert ctx.elevated == "bypass"
    for name in (*_DELEGATION_TOOLS, *_HOST_TOOLS):
        assert _offered(ctx, name), name
    assert not _offered(ctx, "sessions_send")


def test_a_job_policy_can_still_narrow_a_delegating_job() -> None:
    ctx = _cron_ctx({"delegation": True, "deny": ["sessions_yield", "web_fetch"]})

    assert _offered(ctx, "sessions_spawn")
    assert not _offered(ctx, "sessions_yield")
    assert not _offered(ctx, "web_fetch")


def test_a_stored_row_only_delegates_on_a_literal_true() -> None:
    for value in ("true", 1, "yes", {"on": True}, None):
        assert cron_tool_policy_delegation({"delegation": value}) is False
        ctx = _cron_ctx({"delegation": value})
        assert not _offered(ctx, "sessions_spawn"), value
    assert cron_tool_policy_delegation({"delegation": True}) is True
    assert cron_tool_policy_delegation(None) is False


def test_the_operators_tool_policy_adds_tools_outside_the_cron_baseline() -> None:
    """What a job needs beyond the baseline (an MCP server's tools, the browser)
    comes from the agent's or the global ``tools.also_allow``, with or without
    delegation; delegation itself is never reachable that way."""
    available = [*get_default_registry().list_names(), "mcp_create_draft", "browser"]
    config = GatewayConfig.model_validate(
        {
            "agents": [
                {
                    "id": "coordinator",
                    "tools": {"also_allow": ["mcp_create_draft", "browser", "sessions_spawn"]},
                }
            ]
        }
    )

    ctx = _cron_ctx({"elevated": "bypass"}, config=config, available=available)

    assert _offered(ctx, "mcp_create_draft")
    assert _offered(ctx, "browser")
    assert not _offered(ctx, "sessions_spawn")


# ---------------------------------------------------------------------------
# What a child may do
# ---------------------------------------------------------------------------


class _SpawnManager:
    has_agent_registry = True

    def __init__(self, config: GatewayConfig) -> None:
        self._config = config

    async def get_agent_config(self, agent_id: str) -> dict | None:
        if agent_id == "main":
            return {"id": "main"}
        for entry in self._config.agents:
            if entry.id == agent_id:
                return entry.model_dump()
        return None

    async def get_current_session(self) -> None:
        return None

    async def list_sessions(self, **_kwargs: Any) -> list:
        return []

    async def create(self, **_kwargs: Any) -> None:
        return None

    async def append_message(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _CapturingRuntime:
    def __init__(self) -> None:
        self.envelopes: list[RouteEnvelope] = []

    async def enqueue(self, envelope: RouteEnvelope, _task: str, **_kwargs: Any) -> Any:
        self.envelopes.append(envelope)
        return SimpleNamespace(task_id="t-child")


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch):
    def _wire(config: GatewayConfig) -> _CapturingRuntime:
        runtime = _CapturingRuntime()
        monkeypatch.setattr(sessions_tool, "_session_manager", _SpawnManager(config))
        monkeypatch.setattr(sessions_tool, "_task_runtime", runtime)
        monkeypatch.setattr(sessions_tool, "_gateway_config", config)
        return runtime

    return _wire


async def _spawn(ctx: ToolContext, agent_id: str | None) -> str:
    token = current_tool_context.set(ctx)
    try:
        return await sessions_tool.sessions_spawn(agent_id=agent_id, task="review the draft")
    finally:
        current_tool_context.reset(token)


_TEAM = {
    "agents": [
        {"id": "coordinator", "subagents": {"allow_agents": ["reviewer"]}},
        {"id": "reviewer"},
        {"id": "ops"},
    ]
}


async def test_a_child_never_gets_more_than_the_cron_turn_had(wired) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    runtime = wired(config)
    parent = _cron_ctx({"delegation": True}, config=config)  # not elevated

    result = await _spawn(parent, None)

    child_env = runtime.envelopes[0]
    assert AUTHORITY_METADATA_KEY in child_env.metadata
    child = _resolve(child_env, config)
    for name in _HOST_TOOLS:
        assert not _offered(child, name), name
    assert _offered(child, "read_file")
    # The spawn tells the run how it gets the answer: by waiting, in this turn.
    assert '"completion_delivery": "returned_by_sessions_yield"' in result


async def test_an_elevated_delegating_job_lets_its_children_use_host_tools(wired) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    runtime = wired(config)
    parent = _cron_ctx({"delegation": True, "elevated": "bypass"}, config=config)

    await _spawn(parent, "reviewer")

    child = _resolve(runtime.envelopes[0], config)
    assert child.agent_id == "reviewer"
    for name in _HOST_TOOLS:
        assert _offered(child, name), name
    # The job's elevation is a ceiling for the child, not a grant: a subagent
    # is not elevated by its parent, so a command that needs approval is
    # refused in the child as in any unattended run.
    assert child.elevated is None
    assert child.authority_ceiling is not None
    assert child.authority_ceiling.elevated == "bypass"


async def test_a_child_keeps_the_scheduled_runs_sandbox_and_globs(wired, tmp_path: Path) -> None:
    from agentos.sandbox.config import SandboxSettings
    from agentos.sandbox.integration import configure_runtime, reset_runtime

    configure_runtime(
        SandboxSettings(
            sandbox=True, security_grading=True, backend="noop", allow_legacy_mode=True
        ),
        workspace=tmp_path,
    )
    try:
        config = GatewayConfig.model_validate(_TEAM)
        runtime = wired(config)
        parent = _cron_ctx(
            {"delegation": True, "workspace_write_deny_globs": ["*.env"]}, config=config
        )
        assert parent.workspace_write_deny_globs == ["*.env"]

        await _spawn(parent, "reviewer")  # 'reviewer' has no globs of its own
    finally:
        reset_runtime()

    child = _resolve(runtime.envelopes[0], config)
    assert child.agent_id == "reviewer"
    assert child.authority_ceiling is not None and child.authority_ceiling.sandboxed
    assert child.workspace_write_deny_globs == ["*.env"]


async def test_another_agent_must_be_named_in_allow_agents(wired) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    runtime = wired(config)
    parent = _cron_ctx({"delegation": True, "elevated": "bypass"}, config=config)

    with pytest.raises(ToolError, match="Cross-agent spawn not allowed"):
        await _spawn(parent, "ops")
    assert runtime.envelopes == []


async def test_without_allow_agents_a_cron_turn_stays_on_its_own_agent(wired) -> None:
    config = GatewayConfig.model_validate({"agents": [{"id": "coordinator"}, {"id": "reviewer"}]})
    runtime = wired(config)
    parent = _cron_ctx({"delegation": True}, config=config)

    with pytest.raises(ToolError, match="subagents.allow_agents"):
        await _spawn(parent, "reviewer")
    await _spawn(parent, None)  # a helper of its own kind is fine
    assert [env.agent_id for env in runtime.envelopes] == ["coordinator"]


# ---------------------------------------------------------------------------
# Where the grant is written
# ---------------------------------------------------------------------------


async def _open_ops(tmp_path: Path) -> tuple[JobStore, SchedulerOps]:
    store = JobStore(str(tmp_path / "cron.db"))
    await store.open()
    return store, SchedulerOps(store)


async def _add(ops: SchedulerOps, **kwargs: Any) -> Any:
    defaults: dict[str, Any] = {
        "name": "job",
        "handler_key": "agent_run",
        "payload": make_agent_turn_payload("ping"),
        "session_target": SessionTarget.ISOLATED,
        "schedule_kind": ScheduleKind.CRON,
        "schedule_value": "*/5 * * * *",
    }
    return await ops.add(**{**defaults, **kwargs})


async def test_ops_stores_delegation_only_when_it_is_on(tmp_path: Path) -> None:
    store, ops = await _open_ops(tmp_path)
    try:
        on = await _add(ops, name="on", tool_policy={"delegation": True, "elevated": True})
        off = await _add(ops, name="off", tool_policy={"delegation": False})
        reloaded = await ops.get(on.id)
    finally:
        await store.close()

    assert on.tool_policy == {"delegation": True, "elevated": "bypass"}
    assert off.tool_policy == {}
    assert reloaded is not None and reloaded.tool_policy == on.tool_policy


async def test_ops_rejects_delegation_on_a_job_with_no_agent_turn(tmp_path: Path) -> None:
    store, ops = await _open_ops(tmp_path)
    try:
        with pytest.raises(ValueError, match="agent_turn"):
            await _add(
                ops,
                handler_key="static_message",
                payload=make_reminder_payload("remember"),
                tool_policy={"delegation": True},
            )
        with pytest.raises(ValueError, match="agent_turn"):
            await _add(
                ops,
                handler_key="system_event",
                payload=make_system_event_payload("wake"),
                session_target=SessionTarget.MAIN,
                tool_policy={"delegation": True},
            )
        # Off is not a grant, so it is accepted (and not stored) on any job.
        reminder = await _add(
            ops,
            handler_key="static_message",
            payload=make_reminder_payload("remember"),
            tool_policy={"delegation": False},
        )
    finally:
        await store.close()

    assert reminder.tool_policy == {}


async def test_ops_rejects_a_delegation_value_that_is_not_a_boolean(tmp_path: Path) -> None:
    store, ops = await _open_ops(tmp_path)
    try:
        with pytest.raises(ValueError, match="true or false"):
            await _add(ops, tool_policy={"delegation": "yes"})
    finally:
        await store.close()
    assert normalize_cron_delegation(None) is None


async def test_ops_update_can_clear_delegation(tmp_path: Path) -> None:
    store, ops = await _open_ops(tmp_path)
    try:
        job = await _add(ops, tool_policy={"delegation": True, "deny": ["web_fetch"]})
        updated = await ops.update(job.id, tool_policy={"deny": ["web_fetch"]})
    finally:
        await store.close()

    assert updated is not None and updated.tool_policy == {"deny": ["web_fetch"]}


async def test_converting_away_from_an_agent_turn_drops_stranded_delegation(
    tmp_path: Path,
) -> None:
    store, ops = await _open_ops(tmp_path)
    try:
        job = await _add(ops, tool_policy={"delegation": True, "deny": ["web_fetch"]})
        updated = await ops.update(job.id, payload=make_reminder_payload("just a reminder"))
    finally:
        await store.close()

    assert updated is not None
    assert updated.handler_key == "static_message"
    assert updated.tool_policy == {"deny": ["web_fetch"]}


def test_rpc_takes_delegation_top_level_and_inside_the_policy() -> None:
    assert _tool_policy_from_params({"delegation": True}) == {"delegation": True}
    assert _tool_policy_from_params({"toolPolicy": {"delegation": True, "deny": ["pdf"]}}) == {
        "deny": ["pdf"],
        "delegation": True,
    }
    # The top-level field wins, like ``elevated``.
    assert _tool_policy_from_params({"toolPolicy": {"delegation": True}, "delegation": False}) == {}
    with pytest.raises(ValueError, match="true or false"):
        _tool_policy_from_params({"delegation": "on"})
    with pytest.raises(ValueError, match="true or false"):
        _normalize_tool_policy({"delegation": 1}, strict=True)


def test_rpc_shows_delegation_only_on_a_job_that_has_it() -> None:
    plain = _tool_policy_to_wire({"deny": ["pdf"]})
    assert plain == {"profile": None, "allow": [], "alsoAllow": [], "deny": ["pdf"]}
    assert _tool_policy_to_wire({"delegation": True})["delegation"] is True
    # A row this build cannot read is shown as not delegating, never as an error.
    assert "delegation" not in _tool_policy_to_wire({"delegation": "yes"})

    assert _job_to_wire(_job({"delegation": True}))["delegation"] is True
    assert _job_to_wire(_job())["delegation"] is False


# ---------------------------------------------------------------------------
# Who may write it: the in-agent cron tool
# ---------------------------------------------------------------------------


class _OpsScheduler:
    """The scheduler surface the cron tool uses, backed by real ops."""

    def __init__(self, ops: SchedulerOps) -> None:
        self._ops = ops

    async def list_jobs(self) -> list[Any]:
        return await self._ops.list_all()

    async def add_job(self, name: str, **kwargs: Any) -> Any:
        return await self._ops.add(name=name, **kwargs)

    async def get_job(self, job_id: str) -> Any | None:
        return await self._ops.get(job_id)

    async def update_job(self, job_id: str, **patch: Any) -> Any:
        return await self._ops.update(job_id, **patch)


async def _call(sched: _OpsScheduler, ctx: ToolContext | None, **kwargs: Any) -> Any:
    import json

    control_mod.set_scheduler(sched)
    token = current_tool_context.set(ctx) if ctx is not None else None
    try:
        return json.loads(await cron_tool(**kwargs))
    finally:
        if token is not None:
            current_tool_context.reset(token)
        control_mod.set_scheduler(None)  # type: ignore[arg-type]


def _cli() -> ToolContext:
    return ToolContext(caller_kind=CallerKind.CLI, session_key="agent:main:cli:local")


def _chat_agent() -> ToolContext:
    """A chat turn's agent: a known caller that is not the operator's console."""
    return ToolContext(
        caller_kind=CallerKind.AGENT,
        interaction_mode=InteractionMode.INTERACTIVE,
        session_key="agent:main:webchat:abc",
        agent_id="main",
    )


_EVERY_5M = {"kind": "every", "every_seconds": 300}


async def test_only_an_operator_caller_may_create_a_delegating_job(tmp_path: Path) -> None:
    store, ops = await _open_ops(tmp_path)
    sched = _OpsScheduler(ops)
    try:
        with pytest.raises(ToolError, match="tool_policy.delegation requires"):
            await _call(
                sched,
                _chat_agent(),
                action="add",
                schedule=_EVERY_5M,
                task="x",
                job_kind="agent_turn",
                tool_policy={"delegation": True},
            )
        created = await _call(
            sched,
            _cli(),
            action="add",
            schedule=_EVERY_5M,
            task="x",
            job_kind="agent_turn",
            tool_policy={"delegation": True},
        )
        stored = await sched.get_job(created["job_id"])
        view = await _call(sched, _cli(), action="get", job_id=created["job_id"])
    finally:
        await store.close()

    assert stored is not None and stored.tool_policy == {"delegation": True}
    assert view["job"]["delegation"] is True


async def test_a_delegating_job_is_not_a_chats_to_edit_or_clone(tmp_path: Path) -> None:
    store, ops = await _open_ops(tmp_path)
    sched = _OpsScheduler(ops)
    try:
        # Pinned off, so only the delegation grant stands between a chat and
        # the job's prompt.
        job = await _add(ops, tool_policy={"delegation": True, "elevated": "off"})
        with pytest.raises(ToolError, match="delegating cron job requires"):
            await _call(sched, _chat_agent(), action="update", job_id=job.id, task="spawn 50")
        with pytest.raises(ToolError, match="tool_policy.delegation requires"):
            await _call(sched, _chat_agent(), action="add", clone_from=job.id, task="spawn 50 more")
        await _call(sched, _cli(), action="update", job_id=job.id, task="review the brief")
        stored = await sched.get_job(job.id)
    finally:
        await store.close()

    assert stored is not None
    assert stored.payload["task"] == "review the brief"
    assert stored.tool_policy == {"delegation": True, "elevated": "off"}


def test_a_job_a_chat_writes_keeps_the_chats_write_deny_globs() -> None:
    chat = _chat_agent()
    chat.workspace_write_deny_globs = ["*.env"]
    policy = control_mod._creator_authority_policy({"workspaceWriteDenyGlobs": ["*.pem"]}, chat)

    assert "workspaceWriteDenyGlobs" not in policy
    assert policy["workspace_write_deny_globs"] == ["*.pem", "*.env"]
    ctx = _cron_ctx(policy)
    assert sorted(ctx.workspace_write_deny_globs) == ["*.env", "*.pem"]


def test_a_job_a_chat_wrote_never_carries_delegation() -> None:
    policy = control_mod._creator_authority_policy(
        {"delegation": True, "deny": ["pdf"]}, _chat_agent()
    )

    assert "delegation" not in policy
    assert policy["elevated"] == "off"


# ---------------------------------------------------------------------------
# The run owns its children
# ---------------------------------------------------------------------------

_RUN = "agent:coordinator:cron:brief"
_TURN = "task-turn"
_CHILD = "agent:reviewer:subagent:late"
_GRANDCHILD = "agent:reviewer:subagent:deeper"
_OTHER = "agent:reviewer:subagent:another-turns"


def _row(session_key: str, *, status: str, spawned_by: str = _RUN, turn: str = _TURN) -> Any:
    return SimpleNamespace(
        session_key=session_key,
        spawned_by=spawned_by,
        agent_id="reviewer",
        status=status,
        origin={"kind": "subagent", "parent_task_id": turn},
    )


class _RunManager:
    """Session rows and transcripts as the handler and the wait read them."""

    def __init__(self, *rows: Any) -> None:
        self.rows = list(rows)
        self.transcripts: dict[str, list[dict[str, str]]] = {}

    def row(self, session_key: str) -> Any:
        return next(row for row in self.rows if row.session_key == session_key)

    async def get_or_create(self, **_kwargs: Any) -> None:
        return None

    async def append_message(self, key: str, *, role: str, content: str, **_: Any) -> Any:
        self.transcripts.setdefault(key, []).append({"role": role, "content": content})
        return SimpleNamespace(content=content)

    async def read_transcript(self, session_key: str, limit: int = 50) -> list[dict[str, str]]:
        return list(self.transcripts.get(session_key, []))

    async def list_sessions(
        self, agent_id=None, status=None, limit=100, offset=0, spawned_by=None
    ) -> list[Any]:
        rows = [
            row
            for row in self.rows
            if (spawned_by is None or row.spawned_by == spawned_by)
            and (status is None or row.status == str(status))
        ]
        return rows[offset : offset + limit]


class _RunRuntime:
    """One cron turn that answers at once; its children are whatever the rows say."""

    def __init__(self, manager: _RunManager, *, child_finishes: bool = True) -> None:
        self.manager = manager
        self.child_finishes = child_finishes
        self.cancelled: list[dict[str, Any]] = []

    async def enqueue(self, envelope: RouteEnvelope, _task: str, **_kwargs: Any) -> Any:
        await self.manager.append_message(
            envelope.session_key, role="assistant", content="Asked the reviewer."
        )
        return SimpleNamespace(task_id=_TURN)

    async def wait(self, task_id: str, timeout: float | None = None) -> Any:
        if task_id == _TURN:
            return SimpleNamespace(status=AgentTaskStatus.SUCCEEDED)
        if not self.child_finishes:
            raise TimeoutError
        await self.manager.append_message(_CHILD, role="assistant", content="Two facts are wrong.")
        self.manager.row(_CHILD).status = "done"
        return SimpleNamespace(status=AgentTaskStatus.SUCCEEDED)

    def _running(self, session_key: str) -> bool:
        return any(
            row.session_key == session_key and row.status == "running" for row in self.manager.rows
        )

    def active_task_ids(self, session_key: str) -> list[str]:
        return [f"task:{session_key}"] if self._running(session_key) else []

    def active_child_session_keys(self, parent_session_key: str) -> list[str]:
        return [
            row.session_key
            for row in self.manager.rows
            if row.spawned_by == parent_session_key and row.status == "running"
        ]

    async def cancel(self, **kwargs: Any) -> int:
        self.cancelled.append(kwargs)
        self.manager.row(kwargs["session_key"]).status = "killed"
        return 1


def _run_job(tool_policy: dict[str, Any] | None = None) -> CronJob:
    return _job(tool_policy, session_target=SessionTarget.SESSION, session_key=_RUN)


def _run(job: CronJob, manager: _RunManager, runtime: _RunRuntime) -> Any:
    handler = make_agent_run_handler(
        DeliveryChain(),
        session_manager_ref=lambda: manager,
        task_runtime_ref=lambda: runtime,
    )
    return handler(job)


async def test_the_run_collects_a_subagent_its_turn_left_running() -> None:
    manager = _RunManager(_row(_CHILD, status="running"))
    runtime = _RunRuntime(manager)

    result = await asyncio.wait_for(
        _run(_run_job({"delegation": True}), manager, runtime), timeout=5
    )

    assert "Asked the reviewer." in result.summary
    assert "[subagent reviewer: succeeded]" in result.summary
    assert "Two facts are wrong." in result.summary
    assert runtime.cancelled == []


async def test_a_run_whose_turn_already_collected_its_children_adds_nothing() -> None:
    manager = _RunManager(_row(_CHILD, status="done"))
    runtime = _RunRuntime(manager)

    result = await _run(_run_job({"delegation": True}), manager, runtime)

    assert result.summary == "Asked the reviewer."
    assert runtime.cancelled == []


async def test_a_job_that_does_not_delegate_never_looks_for_children() -> None:
    manager = _RunManager(_row(_CHILD, status="running"))
    runtime = _RunRuntime(manager, child_finishes=False)

    result = await _run(_run_job(), manager, runtime)

    assert result.summary == "Asked the reviewer."
    assert runtime.cancelled == []


async def test_subagents_still_running_at_the_deadline_are_stopped_and_fail_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _RunManager(_row(_CHILD, status="running"))
    runtime = _RunRuntime(manager, child_finishes=False)

    async def _gave_up(parent_session_key: str, parent_task_id: str, **_: Any) -> Any:
        return subagent_announce.SpawnGroupResult(parent_task_id, [], [_CHILD])

    monkeypatch.setattr(subagent_announce, "await_spawn_group", _gave_up)

    with pytest.raises(RuntimeError, match=r"timed out after 600s waiting for 1 subagent\(s\)"):
        await _run(_run_job({"delegation": True}), manager, runtime)

    assert [call["session_key"] for call in runtime.cancelled] == [_CHILD]
    assert runtime.cancelled[0]["source"] == "parent_abort"


async def test_work_still_running_under_a_finished_subagent_ends_with_the_run() -> None:
    """A child that delegated further and answered: its own child must not
    outlive the run that is about to be recorded."""
    manager = _RunManager(
        _row(_CHILD, status="done"),
        _row(_GRANDCHILD, status="running", spawned_by=_CHILD, turn="task-child"),
    )
    runtime = _RunRuntime(manager)

    result = await _run(_run_job({"delegation": True}), manager, runtime)

    assert result.summary == "Asked the reviewer."
    assert [call["session_key"] for call in runtime.cancelled] == [_GRANDCHILD]


async def test_the_run_leaves_another_turns_subagents_on_a_shared_session_alone() -> None:
    """A job bound to a session other turns use: only this run's children are its own."""
    manager = _RunManager(
        _row(_CHILD, status="done"),
        _row(_OTHER, status="running", turn="task-someone-elses-turn"),
    )
    runtime = _RunRuntime(manager)

    result = await _run(_run_job({"delegation": True}), manager, runtime)

    assert result.summary == "Asked the reviewer."
    assert runtime.cancelled == []
    assert manager.row(_OTHER).status == "running"


# ---------------------------------------------------------------------------
# The RPC surface the CLI and the console use
# ---------------------------------------------------------------------------


class _RpcScheduler:
    def __init__(self, job: CronJob | None = None) -> None:
        self.job = job
        self.added: dict[str, Any] = {}
        self.updated: dict[str, Any] = {}

    async def add_job(self, **kwargs: Any) -> CronJob:
        self.added = kwargs
        return CronJob(
            id="brief",
            name=kwargs["name"],
            handler_key=kwargs["handler_key"],
            payload=kwargs["payload"],
            session_target=kwargs["session_target"],
            session_key=kwargs["session_key"],
            tool_policy=kwargs.get("tool_policy") or {},
        )

    async def get_job(self, job_id: str) -> CronJob | None:
        return self.job if self.job is not None and self.job.id == job_id else None

    async def update_job(self, job_id: str, **patch: Any) -> CronJob:
        self.updated = patch
        assert self.job is not None
        for key, value in patch.items():
            setattr(self.job, key, value)
        return self.job


async def test_rpc_create_round_trips_delegation() -> None:
    scheduler = _RpcScheduler()

    result = await _handle_cron_add(
        {
            "name": "Daily brief",
            "expression": "0 7 * * *",
            "payloadKind": "agent_turn",
            "text": "write the brief",
            "agentId": "main",
            "delegation": True,
        },
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    # No mode named: the job also gets the owner's (Auto by default).
    assert scheduler.added["tool_policy"] == {"delegation": True, "elevated": "bypass"}
    assert result["delegation"] is True
    assert result["toolPolicy"]["delegation"] is True


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        (True, {"profile": "minimal", "deny": ["web_fetch"], "delegation": True}),
        (False, {"profile": "minimal", "deny": ["web_fetch"]}),
    ],
)
async def test_rpc_update_toggles_delegation_without_touching_the_lists(
    sent: bool, expected: dict[str, Any]
) -> None:
    stored: dict[str, Any] = {"profile": "minimal", "deny": ["web_fetch"]}
    if not sent:
        stored["delegation"] = True
    scheduler = _RpcScheduler(_job(stored))

    await _handle_cron_update(
        {"id": "brief", "delegation": sent},
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.updated["tool_policy"] == expected
