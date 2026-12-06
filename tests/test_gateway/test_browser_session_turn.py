"""A browser's passkey session chats; its unsigned turn is not the operator's own.

From that session every write, spend and reconfiguration is a signed request
(``rpc.device_classes``). A chat message is not a way around it: the turn an
unsigned ``sessions.send`` starts carries no operator origin (no setup
auto-apply, no owner text for the Auto judge) and runs under a ceiling that
records a non-operator requester (no ``operator_caller``, no owner-rooted
chain), for itself and the work it starts. It keeps its permission mode. A
signed send, and every other proved connection, is the operator's as before.
"""

from __future__ import annotations

from typing import Any

import pytest

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_tasks import get_agent_task_registry
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig, PermissionsConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc_sessions import _handle_sessions_send
from agentos.gateway.setup_auto_apply import decide_auto_apply
from agentos.permission_judge import owner_turn
from agentos.permissions import configured_default_elevated
from agentos.tools.authority import (
    CONSOLE_ROOT,
    authority_from_context,
    operator_caller,
    operator_root,
)
from agentos.tools.types import CallerKind, InteractionMode, ToolContext
from tests.test_gateway.test_rpc_sessions import (
    FakeSession,
    FakeSessionManager,
    _RecordingTurnRunner,
)

_SESSION_KEY = "agent:main:abc123"


def _ctx(via: str, runner: _RecordingTurnRunner, *, signed: Any = None) -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via=via,
        device_id="d1" if via in ("device", "device_session") else None,
    )
    ctx = RpcContext(
        conn_id="c1",
        access=access,
        config=GatewayConfig(permissions=PermissionsConfig(mode="bypass")),
        turn_runner=runner,
        signed=signed,
    )
    ctx.session_manager = FakeSessionManager([FakeSession(session_key=_SESSION_KEY)])
    return ctx


async def _turn_context(ctx: RpcContext, runner: _RecordingTurnRunner) -> ToolContext:
    task = get_agent_task_registry().get(_SESSION_KEY)
    if task is not None:
        await task
    assert runner.run_calls, "the send started no turn"
    tool_ctx = runner.run_calls[0]["tool_context"]
    assert isinstance(tool_ctx, ToolContext)
    return tool_ctx


def _auto_applies(tool_ctx: ToolContext) -> bool:
    return decide_auto_apply(
        tool_ctx, mode="operator", requires_console=False, sandbox_on=False
    ).apply


@pytest.mark.asyncio
async def test_an_unsigned_browser_session_send_is_not_an_owner_turn() -> None:
    runner = _RecordingTurnRunner()
    ctx = _ctx("device_session", runner)

    res = await get_dispatcher().dispatch(
        "r1", "sessions.send", {"key": _SESSION_KEY, "message": "hello"}, ctx
    )
    assert res.ok is True
    tool_ctx = await _turn_context(ctx, runner)

    assert tool_ctx.operator_origin is None
    assert not owner_turn(tool_ctx)
    assert not _auto_applies(tool_ctx)
    assert not operator_caller(tool_ctx)
    assert operator_root(tool_ctx) is None
    # It still chats at the owner's mode, and is asked about what that mode asks.
    assert tool_ctx.interaction_mode is InteractionMode.INTERACTIVE
    assert tool_ctx.elevated == configured_default_elevated(ctx.config) == "full"
    assert tool_ctx.allowed_tools is None
    assert not tool_ctx.denied_tools


@pytest.mark.asyncio
async def test_work_an_unsigned_browser_turn_starts_is_not_the_operators() -> None:
    """The requester is carried, so a hop through a console session does not launder it."""
    runner = _RecordingTurnRunner()
    ctx = _ctx("device_session", runner)

    await _handle_sessions_send({"key": _SESSION_KEY, "message": "hello"}, ctx)
    tool_ctx = await _turn_context(ctx, runner)

    captured = authority_from_context(tool_ctx)
    assert captured is not None
    assert captured.caller_kind == "device_session"
    assert captured.root_token is None
    queued_on_console = ToolContext(
        caller_kind=CallerKind.WEB,
        interaction_mode=InteractionMode.INTERACTIVE,
        authority_ceiling=captured,
        elevated="bypass",
    )
    assert not operator_caller(queued_on_console)
    assert operator_root(queued_on_console) is None
    assert authority_from_context(queued_on_console).caller_kind == "device_session"


@pytest.mark.asyncio
async def test_a_signed_browser_session_send_is_the_operators() -> None:
    runner = _RecordingTurnRunner()
    # The dispatcher sets ``signed`` once the passkey's signature is checked.
    ctx = _ctx("device_session", runner, signed=object())

    await _handle_sessions_send({"key": _SESSION_KEY, "message": "hello"}, ctx)
    tool_ctx = await _turn_context(ctx, runner)

    assert tool_ctx.operator_origin is not None
    assert tool_ctx.operator_origin.via == "device_session"
    assert tool_ctx.authority_ceiling is None
    assert owner_turn(tool_ctx)
    assert _auto_applies(tool_ctx)
    assert operator_caller(tool_ctx)
    assert operator_root(tool_ctx) == CONSOLE_ROOT


@pytest.mark.parametrize("via", ["device", "desktop", "file", "proof", "remote"])
@pytest.mark.asyncio
async def test_other_proved_connections_are_still_the_operator(via: str) -> None:
    runner = _RecordingTurnRunner()
    ctx = _ctx(via, runner)

    res = await get_dispatcher().dispatch(
        "r1", "sessions.send", {"key": _SESSION_KEY, "message": "hello"}, ctx
    )
    assert res.ok is True
    tool_ctx = await _turn_context(ctx, runner)

    assert tool_ctx.operator_origin is not None
    assert tool_ctx.operator_origin.via == via
    assert tool_ctx.authority_ceiling is None
    assert owner_turn(tool_ctx)
    assert _auto_applies(tool_ctx)
    assert operator_caller(tool_ctx)
    assert operator_root(tool_ctx) == CONSOLE_ROOT
    assert tool_ctx.elevated == configured_default_elevated(ctx.config)
