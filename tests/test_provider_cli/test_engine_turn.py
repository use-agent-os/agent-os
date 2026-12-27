"""A turn through the real agent loop, with a CLI provider as the model.

The provider is the real ``CliProvider`` and the "model" is the fake CLI, so
this checks what the feature promises: the tool call a CLI makes is executed
by the engine's own tool dispatch, and the transcript it leaves is an
ordinary one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from cli_provider_helpers import DIALECTS, ECHO_TOOLS, FakeHome, plan

from agentos.engine import Agent, AgentConfig, ToolResult
from agentos.provider.cli import CliProvider, live_run_count
from agentos.provider.types import ContentBlockToolResult, ContentBlockToolUse


@pytest.mark.parametrize("provider_id", DIALECTS)
async def test_engine_executes_the_cli_tool_call_and_keeps_a_normal_transcript(
    provider_id: str, make_provider: Callable[..., CliProvider], fake_home: FakeHome
) -> None:
    executed: list[tuple[str, dict[str, Any]]] = []

    async def tool_handler(call: Any) -> ToolResult:
        executed.append((call.tool_name, dict(call.arguments)))
        return ToolResult(
            tool_use_id=call.tool_use_id, tool_name=call.tool_name, content="engine ran it"
        )

    agent = Agent(
        provider=make_provider(provider_id),
        config=AgentConfig(retry_base_backoff_ms=0, retry_max_backoff_ms=0),
        tool_definitions=ECHO_TOOLS,
        tool_handler=tool_handler,
        session_key="agent:main:cli-engine-test",
    )

    events = [
        event
        async for event in agent.run_turn(
            plan(
                {"say": "checking"},
                {"call": [{"name": "echo", "args": {"text": "hi"}}]},
                {"say_results": True},
            )
        )
    ]

    assert not [event for event in events if event.kind == "error"]
    # The engine's dispatch ran the tool; the CLI ran nothing itself.
    assert executed == [("echo", {"text": "hi"})]
    assert [e.kind for e in events if e.kind in {"tool_use_start", "tool_result"}] == [
        "tool_use_start",
        "tool_result",
    ]
    done = next(event for event in events if event.kind == "done")
    assert done.text.endswith("results: engine ran it")
    assert done.stop_reason == "end_turn"
    assert live_run_count() == 0
    # One CLI process served the whole turn.
    assert len(fake_home.invocations()) == 1

    # The transcript is the usual shape: user, assistant(tool_use),
    # user(tool_result), assistant(text).
    roles = [message.role for message in agent._history]
    assert roles == ["user", "assistant", "user", "assistant"]
    tool_use = next(b for b in agent._history[1].content if isinstance(b, ContentBlockToolUse))
    tool_result = next(
        b for b in agent._history[2].content if isinstance(b, ContentBlockToolResult)
    )
    assert tool_use.name == "echo"
    assert tool_result.tool_use_id == tool_use.id

    # The next turn of the same session resumes the CLI's own session and
    # sends it only the new message.
    events = [event async for event in agent.run_turn("and a follow-up")]
    done = next(event for event in events if event.kind == "done")
    assert done.text == "echo: and a follow-up"
    second = fake_home.invocations()[1]
    assert second["resume"]
    # (The engine appends its per-turn runtime context to the user message.)
    assert second["prompt"].startswith("and a follow-up")
    assert "<conversation_history>" not in second["prompt"]


@pytest.mark.parametrize("provider_id", DIALECTS)
@pytest.mark.parametrize("invalid", [False, True])
async def test_client_tool_call_releases_cli_before_the_turn_ends(
    provider_id: str, invalid: bool, make_provider: Callable[..., CliProvider], fake_home: FakeHome
) -> None:
    from agentos.tools.types import ClientTools, ToolContext

    client = ClientTools(ECHO_TOOLS, "required")
    agent = Agent(
        provider=make_provider(provider_id),
        config=AgentConfig(retry_base_backoff_ms=0, retry_max_backoff_ms=0),
        tool_definitions=client.definitions,
        tool_context=ToolContext(client_tools=client),
        session_key="agent:main:client-cli",
    )
    args = {"_raw": "broken"} if invalid else {"text": "hi"}
    events = [
        event
        async for event in agent.run_turn(
            plan({"call": [{"name": "echo", "args": args}]}, {"say_results": True})
        )
    ]
    assert len(fake_home.invocations()) == 1
    assert live_run_count() == 0
    assert not any(event.kind == "tool_result" for event in events)
    if invalid:
        assert [event.code for event in events if event.kind == "error"] == [
            "invalid_client_tool_call"
        ]
        assert client.calls == []
    else:
        assert not any(event.kind == "error" for event in events)
        assert [(call.tool_name, call.arguments) for call in client.calls] == [("echo", args)]
