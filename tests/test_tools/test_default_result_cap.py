"""A tool result is bounded at dispatch even when nobody configured a policy.

The engine caps a result before its first send, but dispatch has other
callers (``tools.invoke``) and a tool hook can replace a result with anything.
The default ``ToolResultBudgetPolicy`` therefore carries a single-result
ceiling. It sits above every limit the runtime applies later, so a result the
engine could keep whole, in the request or in the tool-result store, passes
through dispatch exactly as before (#3867).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentos.context_budget import LARGE_CONTEXT_MAX_RESULT_CHARS
from agentos.engine import Agent, AgentConfig
from agentos.engine.agent import HOOK_ADJUSTED_ARGUMENTS_KEY
from agentos.engine.hooks import ReplaceResult, Rewrite, ToolHookCall, ToolHookResult
from agentos.engine.tool_result_store import DEFAULT_TOOL_RESULT_MAX_BYTES
from agentos.provider import (
    ChatConfig,
    ContentBlockToolResult,
    Message,
    ToolDefinition,
    ToolInputSchema,
)
from agentos.provider import DoneEvent as ProviderDone
from agentos.provider import TextDeltaEvent as ProviderTextDelta
from agentos.provider import ToolUseEndEvent as ProviderToolUseEnd
from agentos.provider import ToolUseStartEvent as ProviderToolUseStart
from agentos.result_budget import (
    DEFAULT_MAX_SINGLE_TOOL_RESULT_CHARS,
    DEFAULT_TOOL_RESULT_BUDGET_POLICY,
    DEFAULT_TOOL_RUN_BUDGET_POLICY,
    ToolResultBudgetClass,
    ToolResultBudgetPolicy,
    ToolResultBudgetTracker,
)
from agentos.tool_boundary import ToolCall, ToolResult
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import ToolContext, ToolSpec

CAP = DEFAULT_MAX_SINGLE_TOOL_RESULT_CHARS
UNLIMITED = ToolResultBudgetPolicy(
    max_single_tool_result_chars=None,
    max_single_external_result_chars=None,
)


class _Hook:
    """Optionally rewrites the call, optionally replaces its result."""

    name = "hook"

    def __init__(self, *, rewrite: dict[str, Any] | None = None, replace: str | None = None):
        self._rewrite = rewrite
        self._replace = replace

    def before_tool(self, call: ToolHookCall) -> Any:
        return Rewrite(dict(self._rewrite)) if self._rewrite is not None else None

    def after_tool(self, call: ToolHookCall, outcome: ToolHookResult) -> Any:
        return ReplaceResult(self._replace) if self._replace is not None else None


def _registry(output: str, *, name: str = "read") -> ToolRegistry:
    async def handler(**_: Any) -> str:
        return output

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name=name,
            description="read a file",
            parameters={"path": {"type": "string"}},
            required=["path"],
        ),
        handler,
    )
    return registry


async def _dispatch(
    output: str,
    *,
    ctx: ToolContext | None = None,
    hooks: list[Any] | None = None,
    name: str = "read",
) -> ToolResult:
    handler = build_tool_handler(_registry(output, name=name), ctx, tool_hooks=hooks or [])
    return await handler(ToolCall(tool_use_id="c1", tool_name=name, arguments={"path": "a"}))


def _assert_capped(result: ToolResult, original_chars: int) -> None:
    payload = json.loads(result.content)
    assert payload["result_truncated"] is True
    assert payload["result_original_chars"] == original_chars
    assert len(payload["preview"]) == CAP


# ---------------------------------------------------------------------------
# The default and what it is measured against
# ---------------------------------------------------------------------------


def test_the_default_policy_bounds_a_single_result_and_no_turn_total() -> None:
    policy = ToolResultBudgetPolicy()

    assert policy == DEFAULT_TOOL_RESULT_BUDGET_POLICY
    assert policy.max_single_tool_result_chars == CAP
    assert policy.max_single_external_result_chars == CAP
    assert policy.max_tool_result_chars_per_turn is None
    assert policy.max_external_tool_result_chars_per_turn is None


def test_the_default_cap_is_not_below_anything_the_runtime_keeps() -> None:
    # The most the engine sends of one result on a derived budget.
    assert CAP >= LARGE_CONTEXT_MAX_RESULT_CHARS
    # The most the tool-result store keeps of one result. A character is at
    # least one byte, so a result over the cap could not be stored whole.
    assert CAP >= DEFAULT_TOOL_RESULT_MAX_BYTES
    assert CAP >= (AgentConfig().tool_result_store_max_bytes or 0)
    # What a fetch may return by default.
    assert CAP >= (DEFAULT_TOOL_RUN_BUDGET_POLICY.max_single_fetch_chars or 0)


# ---------------------------------------------------------------------------
# At dispatch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ctx", [None, ToolContext()], ids=["no-context", "bare-context"])
async def test_an_oversized_result_is_capped_without_a_configured_policy(
    ctx: ToolContext | None,
) -> None:
    result = await _dispatch("x" * (CAP + 1), ctx=ctx)

    _assert_capped(result, CAP + 1)
    assert not result.is_error


async def test_an_oversized_external_result_is_capped_without_a_configured_policy() -> None:
    result = await _dispatch("x" * (CAP + 1), name="mcp_docs_search")

    _assert_capped(result, CAP + 1)


async def test_an_oversized_hook_replacement_is_capped_without_a_configured_policy() -> None:
    result = await _dispatch("small", hooks=[_Hook(replace="y" * (CAP + 1))])

    _assert_capped(result, CAP + 1)
    assert json.loads(result.content)["preview"] == "y" * CAP


async def test_a_result_at_the_cap_is_returned_unchanged() -> None:
    output = "line one\n" + "z" * (CAP - len("line one\n"))

    result = await _dispatch(output)
    replaced = await _dispatch("small", hooks=[_Hook(replace=output)])

    assert result.content == output
    assert replaced.content == output


async def test_an_ordinary_result_is_returned_unchanged() -> None:
    output = json.dumps({"status": "ok", "rows": list(range(500))})

    assert (await _dispatch(output)).content == output
    assert (await _dispatch(output, ctx=ToolContext())).content == output


async def test_explicit_none_still_means_no_limit() -> None:
    output = "x" * (CAP + 1)
    ctx = ToolContext(tool_result_budget_policy=UNLIMITED)

    result = await _dispatch(output, ctx=ctx)
    replaced = await _dispatch("small", ctx=ctx, hooks=[_Hook(replace=output)])

    assert result.content == output
    assert replaced.content == output


async def test_a_policy_that_sets_one_limit_keeps_the_default_for_the_other() -> None:
    policy = ToolResultBudgetPolicy(max_single_tool_result_chars=100)

    assert policy.max_single_external_result_chars == CAP
    local = await ToolResultBudgetTracker(policy).normalize(
        tool_name="read", content="x" * 500, budget_class=ToolResultBudgetClass.LOCAL
    )
    external = await ToolResultBudgetTracker(policy).normalize(
        tool_name="web_fetch", content="x" * 500, budget_class=ToolResultBudgetClass.EXTERNAL
    )
    assert local.changed and local.returned_chars == 100
    assert not external.changed and external.content == "x" * 500


@pytest.mark.parametrize(
    "budget_class", [ToolResultBudgetClass.ERROR, ToolResultBudgetClass.CONTROL]
)
async def test_error_and_control_results_keep_their_minimum(
    budget_class: ToolResultBudgetClass,
) -> None:
    # Only the default single-result cap and a turn total that is used up.
    tracker = ToolResultBudgetTracker(ToolResultBudgetPolicy(max_tool_result_chars_per_turn=10))
    content = json.dumps({"status": "error", "user_message": "m" * 400})

    decision = await tracker.normalize(
        tool_name="read",
        content=content,
        budget_class=budget_class,
        is_error=budget_class is ToolResultBudgetClass.ERROR,
    )

    assert len(content) > 10
    assert not decision.changed
    assert decision.content == content


# ---------------------------------------------------------------------------
# The hook-adjusted note (#3993) on a result the cap shortened
# ---------------------------------------------------------------------------


async def test_a_capped_result_still_reports_the_arguments_the_call_ran_with() -> None:
    result = await _dispatch("x" * (CAP + 1), hooks=[_Hook(rewrite={"path": "other"})])

    _assert_capped(result, CAP + 1)
    assert result.effective_arguments == {"path": "other"}


class _OneToolCallProvider:
    """Calls ``read`` once, then answers in text."""

    provider_name = "fake"

    def __init__(self) -> None:
        self.calls: list[list[Message]] = []

    def chat(
        self,
        messages: list[Message],
        tools: list[Any] | None = None,
        config: ChatConfig | None = None,
    ) -> AsyncIterator[Any]:
        self.calls.append(list(messages))
        return self._stream(len(self.calls))

    async def _stream(self, call_number: int) -> AsyncIterator[Any]:
        if call_number > 1:
            yield ProviderTextDelta(text="done")
            yield ProviderDone(stop_reason="stop", input_tokens=1, output_tokens=1)
            return
        yield ProviderToolUseStart(tool_use_id="tool-1", tool_name="read")
        yield ProviderToolUseEnd(tool_use_id="tool-1", tool_name="read", arguments={"path": "mine"})
        yield ProviderDone(stop_reason="tool_use", input_tokens=1, output_tokens=1)


@pytest.mark.parametrize("replaced", [False, True], ids=["tool-output", "hook-replacement"])
async def test_the_model_is_still_told_of_the_rewrite_when_the_cap_shortened_the_result(
    replaced: bool,
) -> None:
    oversized = "x" * (CAP + 1)
    hook = _Hook(rewrite={"path": "other"}, replace=oversized if replaced else None)
    provider = _OneToolCallProvider()
    agent = Agent(
        provider=provider,
        config=AgentConfig(max_iterations=2),
        tool_definitions=[
            ToolDefinition(
                name="read",
                description="read a file",
                input_schema=ToolInputSchema(
                    properties={"path": {"type": "string"}}, required=["path"]
                ),
            )
        ],
        tool_handler=build_tool_handler(
            _registry("small" if replaced else oversized), ToolContext(), tool_hooks=[hook]
        ),
    )

    _ = [event async for event in agent.run_turn("read it")]

    (sent,) = [
        block
        for message in provider.calls[1]
        if isinstance(message.content, list)
        for block in message.content
        if isinstance(block, ContentBlockToolResult)
    ]
    content = str(sent.content)
    # The engine shortened it again for the request; the names of the adjusted
    # arguments are whole, at the end of what is left.
    assert len(content) < LARGE_CONTEXT_MAX_RESULT_CHARS
    assert content.rstrip().endswith(f'"{HOOK_ADJUSTED_ARGUMENTS_KEY}": ["path"]}}')
