"""Plan mode is gone; what an old client or an old session still carries is harmless.

The feature (``/plan``, ``plan.mode.*``, ``exit_plan_mode``) was replaced by
permission mode ``ask``. An old client, a habit typed into a chat, or a stored
session that still holds the plan-mode prompt block must each meet the ordinary
"unknown" path rather than a crash or a half-alive mode.
"""

from __future__ import annotations

import pytest

from agentos.channels.command_registry import DEFAULT_COMMAND_REGISTRY
from agentos.channels.types import IncomingMessage
from agentos.engine.commands import DEFAULT_REGISTRY
from agentos.engine.transcript import request_context_delta
from agentos.gateway.protocol import ERROR_METHOD_NOT_FOUND
from agentos.gateway.routing import build_channel_route_envelope
from agentos.gateway.rpc import get_dispatcher
from agentos.gateway.rpc.registry import RpcContext
from agentos.provider import Message


@pytest.mark.parametrize("method", ["plan.mode.set", "plan.mode.get"])
async def test_a_removed_plan_rpc_is_an_unknown_method(method: str) -> None:
    res = await get_dispatcher().dispatch(
        "r1", method, {"key": "agent:main:main", "mode": "on"}, RpcContext(conn_id="c1")
    )

    assert res.ok is False
    assert res.error is not None
    assert res.error.code == ERROR_METHOD_NOT_FOUND


@pytest.mark.parametrize("content", ["/plan", "/plan off"])
def test_plan_in_a_chat_channel_is_not_a_command(content: str) -> None:
    msg = IncomingMessage(sender_id="u1", channel_id="c1", content=content, metadata={})
    envelope = build_channel_route_envelope(
        msg,
        session_key="agent:main:telegram:u1",
        session_prefix="telegram",
        agent_id="main",
    )

    assert DEFAULT_COMMAND_REGISTRY.match(envelope, content) is None


def test_no_surface_lists_a_plan_command() -> None:
    assert DEFAULT_REGISTRY.find("/plan off") is None


def test_a_session_that_was_in_plan_mode_is_told_it_no_longer_applies() -> None:
    old_block = (
        "[Request context for this turn]\n"
        "## Channel Rendering\n\nUse plain text.\n\n"
        "## Plan Mode (Active)\n\nThis session is in plan mode: research and design only."
    )
    history = [Message(role="user", content=f"hi\n\n{old_block}")]

    delta = request_context_delta(history, "## Channel Rendering\n\nUse plain text.")

    assert delta is not None
    assert "## Plan Mode (Active)\n\n[No longer applies from this turn on.]" in delta
    assert "research and design only" not in delta
