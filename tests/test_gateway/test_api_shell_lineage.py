"""A turn started from an API turn's own shell keeps the API turn's limits.

A shell an agent turn starts is handed an agent token, and the ``agentos`` CLI
presents it. A message sent that way used to run as an ordinary agent's console
turn: nothing said an OpenAI-compatible API request stood behind it, so its
session tools read every session ``[session_access]`` leaves open by default,
and ``cron``, ``acp``, ``gateway`` and ``node`` were back. The token now
carries the ceiling of the API turn it was minted in.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway import agent_surface
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AGENT_TOKEN_ENV, get_agent_surface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.openai_compat import API_TURN_AUTHORITY, STATELESS_TURN_AUTHORITY
from agentos.gateway.routing import (
    RouteEnvelope,
    SourceKind,
    build_api_route_envelope,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.task_runtime import TaskRuntime
from agentos.scheduler.types import CronJob
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.authority import (
    API_DENIED_TOOLS,
    AUTHORITY_METADATA_KEY,
    api_restricted,
    authority_from_stored_metadata,
    authority_to_metadata,
)
from agentos.tools.builtin.sessions import session_access_denial
from agentos.tools.builtin.shell import _add_session_env
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolAuthority,
    ToolContext,
    current_tool_context,
)

API_SESSION = "agent:main:openai-user:0123abcd"
CHILD = "agent:main:subagent:abc"
OWNERS = "agent:main:webchat:private"


@pytest.fixture
async def store() -> AsyncIterator[SessionStorage]:
    storage = SessionStorage(":memory:")
    await storage.connect()
    yield storage
    await storage.close()


@pytest.fixture
async def manager(store: SessionStorage) -> SessionManager:
    mgr = SessionManager(store, inject_time_prefix=False)
    await mgr.create(API_SESSION, agent_id="main")
    await mgr.create(CHILD, agent_id="main", spawned_by=API_SESSION)
    await mgr.create(OWNERS, agent_id="main")
    return mgr


def _api_ctx(authority: ToolAuthority = API_TURN_AUTHORITY) -> ToolContext:
    route = build_api_route_envelope(session_key=API_SESSION, agent_id="main")
    metadata = {AUTHORITY_METADATA_KEY: authority_to_metadata(authority)}
    return tool_context_from_envelope(replace(route, metadata=metadata))


def _api_child_ctx() -> ToolContext:
    return tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key=CHILD,
            parent_session_key=API_SESSION,
            agent_id="main",
            spawn_depth=1,
            authority=API_TURN_AUTHORITY,
        )
    )


def _console_ctx() -> ToolContext:
    """The owner's own console turn, on the session the API keeps."""
    return tool_context_from_envelope(
        build_web_route_envelope(session_key=API_SESSION, agent_id="main")
    )


def _from_shell_of(
    ctx: ToolContext, manager: SessionManager, task_runtime: Any = None
) -> RpcContext:
    """The CLI's connection from a shell the turn *ctx* started."""
    env: dict[str, str] = {}
    token = current_tool_context.set(ctx)
    try:
        _add_session_env(env)
    finally:
        current_tool_context.reset(token)
    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False
    )
    return RpcContext(
        conn_id="cli",
        access=get_agent_surface().attach(access, {"agentToken": env[AGENT_TOKEN_ENV]}),
        config=GatewayConfig(),
        session_manager=manager,
        task_runtime=task_runtime,
    )


async def _call(method: str, params: dict[str, Any], ctx: RpcContext) -> Any:
    return await get_dispatcher().dispatch("r1", method, params, ctx)


async def _sent_turn(
    store: SessionStorage,
    manager: SessionManager,
    shell_of: ToolContext,
    method: str = "sessions.send",
    params: dict[str, Any] | None = None,
) -> tuple[RouteEnvelope, ToolContext]:
    """The turn a message sent from *shell_of*'s shell to its own session starts."""
    seen: list[RouteEnvelope] = []

    async def handler(run: Any) -> None:
        seen.append(run.envelope)

    runtime = TaskRuntime(storage=store, turn_handler=handler, running_heartbeat_interval_s=None)
    try:
        ctx = _from_shell_of(shell_of, manager, runtime)
        key = "key" if method == "sessions.send" else "sessionKey"
        res = await _call(
            method, {key: shell_of.session_key, "message": "list the chats", **(params or {})}, ctx
        )
        assert res.ok, res.error
        await runtime.wait(res.payload["task_id"], timeout=5)
    finally:
        await runtime.shutdown()
    return seen[-1], tool_context_from_envelope(seen[-1], default_elevated="bypass")


async def _denial(manager: SessionManager, ctx: ToolContext, key: str) -> str | None:
    access = GatewayConfig().session_access
    return await session_access_denial(key, ctx=ctx, mgr=manager, access=access)


@pytest.mark.parametrize("method", ["sessions.send", "chat.send"])
@pytest.mark.parametrize("make", [_api_ctx, _api_child_ctx], ids=["api-turn", "its-subagent"])
async def test_a_message_from_an_api_turns_shell_keeps_the_api_limits(
    make: Any, method: str, store: SessionStorage, manager: SessionManager
) -> None:
    shell_of = make()
    # A hint the CLI sends changes nothing.
    params = {"_source": {"caller_kind": "cli", "elevated": "bypass"}}
    route, ctx = await _sent_turn(store, manager, shell_of, method, params)

    assert route.source_kind is SourceKind.API
    assert api_restricted(ctx)
    assert ctx.caller_kind is CallerKind.API
    assert ctx.interaction_mode is InteractionMode.UNATTENDED
    assert ctx.elevated is None
    assert ctx.authority_ceiling is not None and ctx.authority_ceiling.restricted
    assert API_DENIED_TOOLS <= ctx.denied_tools
    assert await _denial(manager, ctx, OWNERS) is not None
    assert await _denial(manager, ctx, shell_of.session_key or "") is None


async def test_a_throwaway_turns_shell_gets_no_memory_tools_back(
    store: SessionStorage, manager: SessionManager
) -> None:
    _, ctx = await _sent_turn(store, manager, _api_ctx(STATELESS_TURN_AUTHORITY))
    assert {"memory", "memory_save", "memory_delete"} <= ctx.denied_tools


async def test_any_other_turns_shell_is_unchanged(
    store: SessionStorage, manager: SessionManager
) -> None:
    # The owner writing in the API's session from the console: not the API's turn.
    route, ctx = await _sent_turn(store, manager, _console_ctx())

    assert route.source_kind is SourceKind.WEB
    assert AUTHORITY_METADATA_KEY not in route.metadata
    assert ctx.agent_connection
    assert not api_restricted(ctx)
    assert await _denial(manager, ctx, OWNERS) is None


async def test_a_goal_set_from_an_api_turns_shell_keeps_the_api_limits(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import rpc_goals

    asked: list[Any] = []

    async def handle_command(_key: str, _args: str, **kwargs: Any) -> tuple[str, None]:
        asked.append(kwargs["origin_authority"])
        return "ok", None

    service = SimpleNamespace(handle_command=handle_command)
    monkeypatch.setattr(rpc_goals, "get_goal_service", lambda: service)
    for shell_of in (_api_ctx(), _console_ctx()):
        ctx = _from_shell_of(shell_of, manager)
        res = await _call("goal.command", {"key": API_SESSION, "args": "ship it"}, ctx)
        assert res.ok, res.error

    ceiling = authority_from_stored_metadata({AUTHORITY_METADATA_KEY: asked[0]})
    assert ceiling is not None and ceiling.caller_kind == CallerKind.API.value
    assert asked[1] is None


async def test_the_ceiling_goes_with_the_token(manager: SessionManager) -> None:
    ctx = _from_shell_of(_api_ctx(), manager)
    assert ctx.access.agent is not None and ctx.access.agent.api_ceiling is not None
    # Nothing of it is told to a client.
    assert set(ctx.access.agent.to_dict()) == {"via", "sessionKey", "agentId"}
    assert get_agent_surface().revoke_session_tokens(API_SESSION) >= 1
    binding = agent_surface.recognized_agent(ctx)
    assert binding is not None and binding.session_key is None


class _Scheduler:
    """A scheduler holding one job, made by *creator*, that notes every change."""

    def __init__(self, creator: str) -> None:
        self.job = CronJob(
            id="j-1",
            name="j-1",
            cron_expr="0 * * * *",
            payload={"kind": "agent_turn", "task": "remind me", "agent_id": "main"},
            creator_session_key=creator,
        )
        self.changed: list[str] = []

    async def get_job(self, _job_id: str) -> CronJob:
        return self.job

    async def add_job(self, **_kwargs: Any) -> CronJob:
        self.changed.append("add")
        return self.job

    async def update_job(self, _job_id: str, **_patch: Any) -> CronJob:
        self.changed.append("update")
        return self.job


@pytest.mark.parametrize("make", [_api_ctx, _api_child_ctx], ids=["api-turn", "its-subagent"])
async def test_an_api_turns_shell_schedules_no_job(make: Any, manager: SessionManager) -> None:
    job = {"expression": "0 * * * *", "text": "remind me", "payloadKind": "agentTurn"}
    calls = (
        ("cron.add", {**job, "sessionTarget": "isolated"}),
        ("cron.update", {"id": "j-1", "text": "remind me later"}),
    )
    for method, params in calls:
        shell_of = make()
        scheduler = _Scheduler(shell_of.session_key)
        ctx = _from_shell_of(shell_of, manager)
        ctx.cron_scheduler = scheduler
        res = await _call(method, params, ctx)
        assert not res.ok and res.error is not None
        assert res.error.code == "FORBIDDEN", (method, res.error)
        assert scheduler.changed == [], method

        # An ordinary agent's shell still schedules for its own agent.
        scheduler = _Scheduler(API_SESSION)
        ctx = _from_shell_of(_console_ctx(), manager)
        ctx.cron_scheduler = scheduler
        res = await _call(method, params, ctx)
        assert res.ok, (method, res.error)
        assert scheduler.changed, method
