"""Where the agent's ``node`` tool exists: a running gateway, and your own console turn."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine.runtime import TurnRunner
from agentos.engine.types import ErrorEvent
from agentos.gateway.boot import TaskRuntimeStreamError, dispatch_task_runtime_turn
from agentos.gateway.config import GatewayConfig
from agentos.gateway.node_tool import AgentNodes
from agentos.gateway.routing import (
    build_api_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.tools.builtin import node_tool as nodes
from agentos.tools.builtin.node_tool import NODE_TOOL, set_node_service
from agentos.tools.types import OperatorOrigin, ToolContext
from tests.test_gateway.test_boot_lifecycle import _boot_in_safe_mode

SESSION = "agent:main:nodes"
ON = {"tools": {"node": {"enabled": True}}}


@pytest.fixture(autouse=True)
def _no_service_left_behind() -> Iterator[None]:
    yield
    set_node_service(None)


async def test_only_a_running_gateway_has_the_node_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Importing the gateway, or building its services for a one-off run, wires nothing.
    assert nodes._service is None and not nodes.node_tool_available()
    server, *_ = await _boot_in_safe_mode(tmp_path, monkeypatch)
    try:
        assert isinstance(nodes._service, AgentNodes)
        assert nodes._config is server.config
        # Wired, and still off until the owner turns it on.
        assert not nodes.node_tool_available()
        server.config.tools.node.enabled = True
        assert nodes.node_tool_available()
    finally:
        await server.close()
    assert nodes._service is None and nodes._config is None
    assert not nodes.node_tool_available()


class _Runner:
    """Stops at the first step: the turn's tool context is all these tests read."""

    def __init__(self) -> None:
        self.contexts: list[ToolContext] = []

    async def run(self, message: str, session_key: str, **kwargs: Any) -> Any:  # noqa: ARG002
        self.contexts.append(kwargs["tool_context"])
        yield ErrorEvent(message="stop", code="stopped")


class _Sessions:
    async def get_session(self, session_key: str) -> Any:  # noqa: ARG002
        return None

    async def remove_message(self, session_key: str, message_id: str) -> bool:  # noqa: ARG002
        return True


async def _turn_context(envelope: Any, config: GatewayConfig) -> ToolContext:
    """The tool context ``dispatch_task_runtime_turn`` hands the turn runner."""
    run = SimpleNamespace(
        agent_id="main",
        task_id="task-1",
        session_key=envelope.session_key,
        message="hi",
        envelope=envelope,
        attachments=[],
        input_provenance={},
        run_kind="interactive",
        no_memory_capture=False,
        ingress_pipeline_steps=[],
        semantic_message=None,
        persisted_user_message_id="msg-1",
        stream_event_sink=None,
    )
    runner = _Runner()

    async def emit(*_args: Any) -> None:
        return None

    with pytest.raises(TaskRuntimeStreamError):
        await dispatch_task_runtime_turn(
            run,
            config=config,
            session_manager=_Sessions(),
            turn_runner=runner,
            event_emitter=emit,
        )
    (ctx,) = runner.contexts
    return ctx


def _console(*, proved: bool = True) -> Any:
    envelope = build_web_route_envelope(session_key=SESSION, conn_id="c1")
    if proved:
        envelope.runtime_state.operator_origin = OperatorOrigin(surface="desktop", via="desktop")
    return envelope


def _offered(ctx: ToolContext) -> bool:
    """Whether the turn's tool list has the tool, after the engine's own capability pass."""
    resolved = TurnRunner._apply_runtime_capability_denies(SimpleNamespace(), ctx)
    surfaced = NODE_TOOL in (resolved.surfaced_tools or set())
    assert surfaced or NODE_TOOL in resolved.denied_tools
    return surfaced and NODE_TOOL not in resolved.denied_tools


async def test_a_turn_gets_the_tool_from_your_console_once_you_turned_it_on() -> None:
    config = GatewayConfig(**ON)
    set_node_service(AgentNodes(), config)
    assert _offered(await _turn_context(_console(), config))
    # A console that proved nobody, an agent's connection and an API turn do not.
    assert not _offered(await _turn_context(_console(proved=False), config))
    agent = _console()
    agent.runtime_state.agent_connection = True
    assert not _offered(await _turn_context(agent, config))
    assert not _offered(await _turn_context(build_api_route_envelope(session_key=SESSION), config))


async def test_the_default_config_offers_it_to_nobody() -> None:
    config = GatewayConfig()
    set_node_service(AgentNodes(), config)
    assert not _offered(await _turn_context(_console(), config))
    # And with no gateway behind the run the switch alone offers nothing.
    config = GatewayConfig(**ON)
    set_node_service(None)
    assert not _offered(await _turn_context(_console(), config))


def test_a_wildcard_allowlist_does_not_offer_it_to_another_turn() -> None:
    """``tools.allow = ["*"]`` names every registered tool, hidden ones included."""
    import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
    from agentos.tools.policy import apply_tool_policy_from_config
    from agentos.tools.registry import get_default_registry

    config = GatewayConfig(tools={"profile": "minimal", "allow": ["*"], "node": {"enabled": True}})
    set_node_service(AgentNodes(), config)
    registry = get_default_registry()
    for proved, expected in ((True, True), (False, False)):
        ctx = tool_context_from_envelope(_console(proved=proved), default_elevated="bypass")
        ctx = apply_tool_policy_from_config(
            ctx, available_tools=registry.list_names(), config=config
        )
        assert ctx.allowed_tools is not None and NODE_TOOL in ctx.allowed_tools
        resolved = TurnRunner._apply_runtime_capability_denies(SimpleNamespace(), ctx)
        names = {d.name for d in registry.to_tool_definitions(resolved)}
        assert (NODE_TOOL in names) is expected
