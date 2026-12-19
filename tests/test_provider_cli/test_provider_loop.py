"""The full loop through ``CliProvider.chat()`` against the fake CLI.

Each test runs a real subprocess (the fake) that connects to the real tool
bridge over MCP, so the suspend/resume path is exercised end to end: a tool
call ends one ``chat()`` call while the process stays alive, and the next
``chat()`` call answers it and keeps streaming.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cli_provider_helpers import (
    DIALECTS,
    ECHO_TOOLS,
    FakeHome,
    append_assistant,
    append_results,
    chat_step,
    plan,
    run_turn,
)

from agentos.provider import StopReason
from agentos.provider.cli import CliProvider, live_run_count
from agentos.provider.cli import runs as runs_module
from agentos.provider.cli.provider import tools_fixed_for_turn
from agentos.provider.cli.sessions import SessionBindingStore
from agentos.provider.failures import ProviderFailureKind, classify_provider_error
from agentos.provider.types import (
    ChatConfig,
    ContentBlockImage,
    ContentBlockText,
    ContentBlockToolResult,
    Message,
    ToolDefinition,
    ToolInputSchema,
)

pytestmark = pytest.mark.parametrize("provider_id", DIALECTS)


def _session(name: str = "s1") -> ChatConfig:
    return ChatConfig(system="You are the AgentOS agent.", session_key=f"agent:test:{name}")


async def test_text_turn_streams_text_thinking_and_usage(
    provider_id: str, make_provider: Callable[..., CliProvider], fake_home: FakeHome
) -> None:
    provider = make_provider(provider_id)
    steps = await run_turn(
        provider, [], plan({"think": "let me see"}, {"say": "hello there"}), config=_session()
    )

    (step,) = steps
    assert step.error is None
    assert step.text == "hello there"
    assert "let me see" in step.thinking
    assert step.done.stop_reason is StopReason.END_TURN
    assert step.done.output_tokens > 0
    assert step.done.input_tokens >= 100
    assert step.done.cached_tokens >= 90
    # A subscription turn is not billed per token: no cost is claimed.
    assert step.done.billed_cost == 0.0
    assert live_run_count() == 0

    (call,) = fake_home.invocations()
    assert call["system"].startswith("You are the AgentOS agent.")
    assert call["tools"] == []


async def test_tool_call_suspends_the_run_and_the_next_chat_resumes_it(
    provider_id: str, make_provider: Callable[..., CliProvider], fake_home: FakeHome
) -> None:
    provider = make_provider(provider_id)
    messages = [
        Message(
            role="user",
            content=plan(
                {"say": "checking"},
                {"call": [{"name": "echo", "args": {"text": "hi"}}]},
                {"say_results": True},
            ),
        )
    ]

    first = await chat_step(provider, messages, tools=ECHO_TOOLS, config=_session())

    assert first.error is None
    assert first.text == "checking"
    assert first.done.stop_reason is StopReason.TOOL_USE
    (call,) = first.tool_calls
    assert call.tool_name == "echo"  # the AgentOS name, no MCP prefix
    assert call.arguments == {"text": "hi"}
    kinds = [e.kind for e in first.events if e.kind.startswith("tool_use")]
    assert kinds == ["tool_use_start", "tool_use_delta", "tool_use_end"]
    # The process is still alive, parked on the bridge.
    assert live_run_count() == 1

    append_assistant(messages, first)
    append_results(messages, first, ["HI BACK"])
    second = await chat_step(provider, messages, tools=ECHO_TOOLS, config=_session())

    assert second.error is None
    assert second.text == "results: HI BACK"
    assert second.done.stop_reason is StopReason.END_TURN
    assert live_run_count() == 0
    # One process served both chat() calls.
    assert len(fake_home.invocations()) == 1
    assert fake_home.invocations()[0]["tools"] == ["echo", "add"]


async def test_several_tool_calls_each_get_their_own_result(
    provider_id: str, make_provider: Callable[..., CliProvider]
) -> None:
    provider = make_provider(provider_id)
    steps = await run_turn(
        provider,
        [],
        plan(
            {
                "call": [
                    {"name": "echo", "args": {"text": "one"}},
                    {"name": "add", "args": {"a": 1, "b": 2}},
                ]
            },
            {"call": [{"name": "echo", "args": {"text": "three"}}]},
            {"say_results": True},
        ),
        tools=ECHO_TOOLS,
        config=_session(),
        tool_result=lambda call: f"{call.tool_name}:{sorted(call.arguments.items())}",
    )

    assert all(step.error is None for step in steps)
    calls = [call for step in steps for call in step.tool_calls]
    assert [c.tool_name for c in calls] == ["echo", "add", "echo"]
    assert len({c.tool_use_id for c in calls}) == 3
    assert steps[-1].text == (
        "results: echo:[('text', 'one')] ; add:[('a', 1), ('b', 2)] ; echo:[('text', 'three')]"
    )


async def test_error_results_and_notes_reach_the_cli(
    provider_id: str, make_provider: Callable[..., CliProvider]
) -> None:
    provider = make_provider(provider_id)
    messages = [
        Message(
            role="user",
            content=plan({"call": [{"name": "echo", "args": {"text": "x"}}]}, {"say_results": 1}),
        )
    ]
    first = await chat_step(provider, messages, tools=ECHO_TOOLS, config=_session())
    append_assistant(messages, first)
    messages.append(
        Message(
            role="user",
            content=[
                ContentBlockToolResult(
                    tool_use_id=first.tool_calls[0].tool_use_id,
                    content=[{"type": "text", "text": "denied by policy"}],
                    is_error=True,
                ),
                ContentBlockText(text="also: be brief"),
            ],
        )
    )

    second = await chat_step(provider, messages, tools=ECHO_TOOLS, config=_session())

    assert second.error is None
    assert "ERROR(denied by policy" in second.text
    assert "also: be brief" in second.text


async def test_call_the_output_never_shows_is_still_handed_to_the_engine(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runs_module, "TOOL_SETTLE_S", 0.05)
    provider = make_provider(provider_id)
    steps = await run_turn(
        provider,
        [],
        plan(
            {"unannounced": True},
            {"call": [{"name": "echo", "args": {"text": "quiet"}}]},
            {"say_results": True},
        ),
        tools=ECHO_TOOLS,
        config=_session(),
    )

    assert [c.tool_name for c in steps[0].tool_calls] == ["echo"]
    assert steps[0].tool_calls[0].tool_use_id.startswith("cli_")
    assert steps[-1].text == "results: ran echo"


async def test_tool_the_engine_did_not_offer_is_refused_by_the_bridge(
    provider_id: str, make_provider: Callable[..., CliProvider]
) -> None:
    provider = make_provider(provider_id)
    steps = await run_turn(
        provider,
        [],
        plan({"call": [{"name": "rm_rf", "args": {}}]}, {"say_results": True}),
        tools=ECHO_TOOLS,
        config=_session(),
    )

    # Never surfaced to the engine: the CLI got an error and carried on.
    (step,) = steps
    assert step.tool_calls == []
    assert step.text == "results: ERROR(Unknown tool: rm_rf)"


async def test_second_turn_resumes_the_native_session_with_only_the_new_message(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    fake_home: FakeHome,
    store: SessionBindingStore,
) -> None:
    provider = make_provider(provider_id)
    messages: list[Message] = []
    cfg = _session()
    await run_turn(
        provider,
        messages,
        plan({"call": [{"name": "echo", "args": {"text": "a"}}]}, {"say": "first answer"}),
        tools=ECHO_TOOLS,
        config=cfg,
    )
    binding = store.get(provider_id, "agent:test:s1")
    assert binding is not None and binding.native_id

    # A new provider object, as the selector builds one per turn.
    steps = await run_turn(make_provider(provider_id), messages, "second question", config=cfg)

    assert steps[-1].text == "echo: second question"
    first, second = fake_home.invocations()
    assert first["resume"] is None
    assert second["resume"] == binding.native_id
    # Only the new message went in: no history, no earlier plan.
    assert second["prompt"] == "second question"


async def test_lost_native_session_falls_back_to_a_seeded_new_one(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    fake_home: FakeHome,
    store: SessionBindingStore,
) -> None:
    provider = make_provider(provider_id)
    messages: list[Message] = []
    cfg = _session()
    await run_turn(provider, messages, plan({"say": "first answer"}), config=cfg)
    for saved in (fake_home.root / "sessions").iterdir():
        saved.unlink()  # the CLI forgot the session

    steps = await run_turn(provider, messages, "second question", config=cfg)

    assert steps[-1].error is None
    assert steps[-1].text == "echo: second question"
    _, failed_resume, fresh = fake_home.invocations()
    assert failed_resume["resume"]
    assert fresh["resume"] is None
    assert "<conversation_history>" in fresh["prompt"]
    assert "first answer" in fresh["prompt"]
    assert fresh["prompt"].rstrip().endswith("second question")
    # The new session is the one remembered now.
    rebound = store.get(provider_id, "agent:test:s1")
    assert rebound is not None and rebound.native_id != failed_resume["resume"]


async def test_edited_history_starts_a_new_session(
    provider_id: str, make_provider: Callable[..., CliProvider], fake_home: FakeHome
) -> None:
    provider = make_provider(provider_id)
    messages: list[Message] = []
    cfg = _session()
    await run_turn(provider, messages, plan({"say": "first answer"}), config=cfg)
    messages[-1] = Message(role="assistant", content="an edited answer")

    await run_turn(provider, messages, "second question", config=cfg)

    second = fake_home.invocations()[-1]
    assert second["resume"] is None
    assert "an edited answer" in second["prompt"]


async def test_call_without_a_session_key_is_a_one_shot(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    fake_home: FakeHome,
    store: SessionBindingStore,
) -> None:
    provider = make_provider(provider_id)
    step = await chat_step(provider, [Message(role="user", content="summarize this")])

    assert step.text == "echo: summarize this"
    (call,) = fake_home.invocations()
    flag = "--no-session-persistence" if provider_id == "claude_cli" else "--ephemeral"
    assert flag in call["argv"]
    assert not (fake_home.root / "sessions").exists()


async def test_closing_the_stream_mid_turn_kills_the_cli(
    provider_id: str, make_provider: Callable[..., CliProvider]
) -> None:
    provider = make_provider(provider_id)
    stream = provider.chat(
        [Message(role="user", content=plan({"say": "started"}, {"hang": True}))],
        None,
        _session(),
    )
    first = await stream.__anext__()
    assert first.kind == "text_delta"
    assert live_run_count() == 1

    await stream.aclose()

    assert live_run_count() == 0


async def test_parked_run_is_reaped_when_the_engine_never_returns(
    provider_id: str, make_provider: Callable[..., CliProvider]
) -> None:
    provider = make_provider(provider_id, tool_wait_timeout_s=1234.0)
    messages = [
        Message(role="user", content=plan({"call": [{"name": "echo", "args": {"text": "x"}}]}))
    ]
    first = await chat_step(provider, messages, tools=ECHO_TOOLS, config=_session())
    assert first.done.stop_reason is StopReason.TOOL_USE
    run = runs_module.run_for_session("agent:test:s1")
    assert run is not None and run.parked

    # The reaper is armed for the configured wait; fire it instead of waiting.
    timer = run._idle_timer
    assert timer is not None
    # Windows' monotonic clock ticks every ~15.6 ms, so no time may have passed
    # since the timer was armed and the float difference can land a hair above
    # 1234 (1234.0000000000002). Allow that rounding, not a longer wait.
    assert 1200 < timer.when() - asyncio.get_running_loop().time() <= 1234 + 1e-6
    run._on_idle_timeout()
    await asyncio.gather(*runs_module._background_tasks)

    assert run.closed
    assert live_run_count() == 0


async def test_new_turn_in_the_same_session_replaces_a_parked_run(
    provider_id: str, make_provider: Callable[..., CliProvider]
) -> None:
    provider = make_provider(provider_id)
    cfg = _session()
    parked = await chat_step(
        provider,
        [Message(role="user", content=plan({"call": [{"name": "echo", "args": {"text": "x"}}]}))],
        tools=ECHO_TOOLS,
        config=cfg,
    )
    assert parked.done.stop_reason is StopReason.TOOL_USE

    step = await chat_step(provider, [Message(role="user", content="never mind")], config=cfg)

    assert step.text == "echo: never mind"
    assert live_run_count() == 0


async def test_silent_cli_trips_the_no_output_watchdog(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"skew": 0.0}
    real_now = runs_module._now
    monkeypatch.setattr(runs_module, "_now", lambda: real_now() + clock["skew"])
    monkeypatch.setattr(runs_module, "HEARTBEAT_INTERVAL_S", 0.02)
    provider = make_provider(provider_id, fresh_timeout_s=600.0)
    stream = provider.chat([Message(role="user", content=plan({"hang": True}))], None, _session())

    # Silent but within the limit: a heartbeat keeps the engine's stream alive.
    heartbeat = await stream.__anext__()
    assert heartbeat.kind == "provider_heartbeat"
    clock["skew"] = 601.0
    error = await stream.__anext__()
    await stream.aclose()

    assert error.kind == "error"
    assert error.code == "cli_timeout"
    assert "no output" in error.message
    kind = classify_provider_error(provider_id, None, error.code, error.message)
    assert kind is ProviderFailureKind.TRANSPORT_TRANSIENT
    assert live_run_count() == 0


@pytest.mark.parametrize(
    ("step", "code", "kind"),
    [
        (
            {"fail": "You've hit your usage limit. Try again at 5pm."},
            "cli_usage_limit",
            ProviderFailureKind.RATE_LIMITED,
        ),
        (
            {"fail": "Invalid API key · Please run /login"},
            "cli_not_logged_in",
            ProviderFailureKind.AUTH_INVALID,
        ),
        (
            {"exit": 3, "stderr": "fatal: model not found: fake-model"},
            "cli_model_not_found",
            ProviderFailureKind.MODEL_NOT_FOUND,
        ),
        ({"exit": 2, "stderr": "segfault"}, "cli_error", ProviderFailureKind.UNKNOWN),
    ],
)
async def test_cli_failures_are_classified_for_failover(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    store: SessionBindingStore,
    step: dict[str, Any],
    code: str,
    kind: ProviderFailureKind,
) -> None:
    provider = make_provider(provider_id)
    result = await chat_step(
        provider, [Message(role="user", content=plan(step))], config=_session()
    )

    assert result.done is None
    assert result.error.code == code
    assert classify_provider_error(provider_id, None, code, result.error.message) is kind
    assert live_run_count() == 0
    # A failed run leaves no session to resume.
    assert store.get(provider_id, "agent:test:s1") is None


async def test_stderr_tail_in_the_error_is_redacted(
    provider_id: str, make_provider: Callable[..., CliProvider]
) -> None:
    provider = make_provider(provider_id)
    secret = "sk-ant-api03-" + "A1b2C3d4" * 8
    result = await chat_step(
        provider,
        [
            Message(
                role="user",
                content=plan({"exit": 2, "stderr": f"boom ANTHROPIC_API_KEY={secret}"}),
            )
        ],
        config=_session(),
    )

    assert "boom" in result.error.message
    assert secret not in result.error.message


async def test_missing_binary_is_reported_not_raised(provider_id: str) -> None:
    from agentos.provider.cli import CliProviderSettings

    provider = CliProvider(
        provider_id,
        "m",
        settings=CliProviderSettings(command="agentos-test-no-such-cli-binary"),
    )
    step = await chat_step(provider, [Message(role="user", content="hi")])

    assert step.error.code == "cli_binary_missing"
    assert "agentos-test-no-such-cli-binary" in step.error.message
    kind = classify_provider_error(provider_id, None, step.error.code, step.error.message)
    assert kind is ProviderFailureKind.UNSUPPORTED_FEATURE


async def test_child_environment_is_scrubbed(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    fake_home: FakeHome,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secrets = {"OPENROUTER_API_KEY", "AGENTOS_AUTH_TOKEN", "TELEGRAM_BOT_TOKEN", "DB_PASSWORD"}
    # Both vendors' API keys go: either would move the turn off the subscription.
    secrets |= {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY"}
    own = (
        {"ANTHROPIC_BASE_URL", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"}
        if provider_id == "claude_cli"
        else {"OPENAI_BASE_URL", "CODEX_SANDBOX"}
    )
    for name in secrets | own:
        monkeypatch.setenv(name, "must-not-leak")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/somewhere/claude")
    monkeypatch.setenv("CODEX_HOME", "/somewhere/codex")

    await run_turn(make_provider(provider_id), [], "hi", config=_session())

    env = set(fake_home.invocations()[0]["env"])
    assert not env & (secrets | own)
    # The CLI's own home, where its login lives, is left alone.
    assert ("CLAUDE_CONFIG_DIR" if provider_id == "claude_cli" else "CODEX_HOME") in env
    assert "PATH" in env


async def test_api_key_env_passes_only_when_opted_in(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    fake_home: FakeHome,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "ANTHROPIC_API_KEY" if provider_id == "claude_cli" else "OPENAI_API_KEY"
    monkeypatch.setenv(key, "opted-in")
    monkeypatch.setenv("OPENROUTER_API_KEY", "still-dropped")

    await run_turn(make_provider(provider_id, allow_api_key_env=True), [], "hi", config=_session())

    env = set(fake_home.invocations()[0]["env"])
    assert key in env
    assert "OPENROUTER_API_KEY" not in env


async def test_images_of_the_new_message_are_attached(
    provider_id: str, make_provider: Callable[..., CliProvider], fake_home: FakeHome
) -> None:
    png = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA"
        "60e6kgAAAABJRU5ErkJggg=="
    )
    messages = [
        Message(
            role="user",
            content=[
                ContentBlockImage(media_type="image/png", data=png),
                ContentBlockText(text="what is this"),
            ],
        )
    ]

    step = await chat_step(make_provider(provider_id), messages, config=_session())

    assert step.text == "echo: what is this"
    (call,) = fake_home.invocations()
    assert call["attachments"] == (["image"] if provider_id == "claude_cli" else ["image-0.png"])


async def test_cli_runs_in_the_neutral_workdir_with_native_tools_off(
    provider_id: str, make_provider: Callable[..., CliProvider], fake_home: FakeHome, tmp_path: Any
) -> None:
    await run_turn(make_provider(provider_id), [], "hi", tools=ECHO_TOOLS, config=_session())

    (call,) = fake_home.invocations()
    assert Path(call["cwd"]).resolve() == (tmp_path / "workdir").resolve()
    argv = call["argv"]
    if provider_id == "claude_cli":
        assert argv[argv.index("--tools") + 1] == ""
        assert argv[argv.index("--setting-sources") + 1] == ""
        assert "--strict-mcp-config" in argv
        assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
        assert argv[argv.index("--allowedTools") + 1] == "mcp__agentos__*"
        # The bridge token is in a private file, not on the command line.
        assert not any("Bearer" in arg for arg in argv)
    else:
        assert 'sandbox_mode="read-only"' in argv
        assert 'approval_policy="never"' in argv
        assert "features.shell_tool=false" in argv
        assert "features.apps=false" in argv
        assert "--ignore-user-config" in argv
        assert 'mcp_servers.agentos.default_tools_approval_mode="approve"' in argv
        assert 'mcp_servers.agentos.bearer_token_env_var="AGENTOS_CLI_BRIDGE_TOKEN"' in argv


async def test_failed_resumed_turn_leaves_nothing_to_resume(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    fake_home: FakeHome,
    store: SessionBindingStore,
) -> None:
    provider = make_provider(provider_id)
    messages: list[Message] = []
    cfg = _session()
    await run_turn(provider, messages, plan({"say": "first answer"}), config=cfg)
    assert store.get(provider_id, "agent:test:s1") is not None

    steps = await run_turn(provider, messages, plan({"exit": 2, "stderr": "boom"}), config=cfg)

    assert steps[-1].error is not None
    assert fake_home.invocations()[-1]["resume"]
    # The native session may now end mid-turn: the retry starts a new one.
    assert store.get(provider_id, "agent:test:s1") is None
    retry = await chat_step(provider, messages, config=cfg)
    assert retry.error is not None
    assert fake_home.invocations()[-1]["resume"] is None


async def test_results_for_another_providers_run_start_a_new_run(
    provider_id: str, make_provider: Callable[..., CliProvider], fake_home: FakeHome
) -> None:
    cfg = _session()
    messages = [
        Message(role="user", content=plan({"call": [{"name": "echo", "args": {"text": "x"}}]}))
    ]
    first = await chat_step(make_provider(provider_id), messages, tools=ECHO_TOOLS, config=cfg)
    append_assistant(messages, first)
    append_results(messages, first, ["done"])

    # The turn failed over: the other CLI provider now gets the same results.
    other_id = "codex_cli" if provider_id == "claude_cli" else "claude_cli"
    step = await chat_step(make_provider(other_id), messages, tools=ECHO_TOOLS, config=cfg)

    assert step.error is None
    # It did not answer the first provider's parked call; it started its own
    # run, seeded with the transcript, and the parked one was stopped.
    takeover = fake_home.invocations()[-1]
    assert takeover["dialect"] == other_id.removesuffix("_cli")
    assert "<conversation_history>" in takeover["prompt"]
    assert "[result of `echo`]" in takeover["prompt"]
    assert live_run_count() == 0


LATE_TOOL = ToolDefinition(
    name="late", description="Loaded mid-turn.", input_schema=ToolInputSchema()
)


async def test_a_tool_added_during_the_turn(
    provider_id: str, make_provider: Callable[..., CliProvider]
) -> None:
    """``tool_search`` adds a tool while the CLI is alive. Claude Code is told
    and reads the list again; Codex keeps the list it started with, which is
    why the engine defers nothing for it (``tools_fixed_for_turn``)."""
    provider = make_provider(provider_id)
    messages = [
        Message(
            role="user",
            content=plan(
                {"strict_tools": True},
                {"call": [{"name": "echo", "args": {"text": "load it"}}]},
                {"call": [{"name": "late", "args": {}}]},
                {"say_results": True},
            ),
        )
    ]
    tools = list(ECHO_TOOLS)

    first = await chat_step(provider, messages, tools=tools, config=_session("late"))
    assert [c.tool_name for c in first.tool_calls] == ["echo"]
    append_assistant(messages, first)
    append_results(messages, first, ["loaded late"])
    tools.append(LATE_TOOL)
    second = await chat_step(provider, messages, tools=tools, config=_session("late"))

    assert tools_fixed_for_turn(provider_id) is (provider_id == "codex_cli")
    if provider_id == "codex_cli":
        assert second.tool_calls == []
        assert "No such tool available: late" in second.text
        return
    assert [c.tool_name for c in second.tool_calls] == ["late"]
    append_assistant(messages, second)
    append_results(messages, second, ["LATE RAN"])
    third = await chat_step(provider, messages, tools=tools, config=_session("late"))
    assert third.text == "results: loaded late ; LATE RAN"
