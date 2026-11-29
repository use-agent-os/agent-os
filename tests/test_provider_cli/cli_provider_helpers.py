"""Shared helpers for the subscription CLI provider tests.

Nothing here touches a real CLI: providers are pointed at ``fake_cli.py``,
run by the test interpreter.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agentos.provider.cli import CliProvider
from agentos.provider.types import (
    ChatConfig,
    ContentBlockText,
    ContentBlockToolResult,
    ContentBlockToolUse,
    Message,
    ToolDefinition,
    ToolInputSchema,
)

FAKE_CLI = Path(__file__).with_name("fake_cli.py")
FAKE_ARGV = [sys.executable, "-I", str(FAKE_CLI)]
DIALECTS = ("claude_cli", "codex_cli")

ECHO_TOOLS = [
    ToolDefinition(
        name="echo",
        description="Echo the text back.",
        input_schema=ToolInputSchema(properties={"text": {"type": "string"}}, required=["text"]),
    ),
    ToolDefinition(
        name="add",
        description="Add two numbers.",
        input_schema=ToolInputSchema(
            properties={"a": {"type": "number"}, "b": {"type": "number"}}, required=["a", "b"]
        ),
    ),
]


def plan(*steps: dict[str, Any]) -> str:
    """A user message the fake CLI reads its script from."""
    return json.dumps({"plan": list(steps)})


class FakeHome:
    def __init__(self, root: Path) -> None:
        self.root = root

    def invocations(self) -> list[dict[str, Any]]:
        path = self.root / "invocations.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class Step:
    """What one ``chat()`` call produced."""

    def __init__(self, events: list[Any]) -> None:
        self.events = events
        self.text = "".join(e.text for e in events if e.kind == "text_delta")
        self.thinking = "".join(e.text for e in events if e.kind == "thinking_delta")
        self.tool_calls = [e for e in events if e.kind == "tool_use_end"]
        self.done = next((e for e in events if e.kind == "done"), None)
        self.error = next((e for e in events if e.kind == "error"), None)


async def chat_step(
    provider: CliProvider,
    messages: list[Message],
    *,
    tools: list[ToolDefinition] | None = None,
    config: ChatConfig | None = None,
) -> Step:
    events = [event async for event in provider.chat(messages, tools, config)]
    return Step(events)


def append_assistant(messages: list[Message], step: Step) -> None:
    """Record a step the way the engine would."""
    blocks: list[Any] = []
    if step.text:
        blocks.append(ContentBlockText(text=step.text))
    blocks.extend(
        ContentBlockToolUse(id=c.tool_use_id, name=c.tool_name, input=c.arguments)
        for c in step.tool_calls
    )
    messages.append(Message(role="assistant", content=blocks))


def append_results(messages: list[Message], step: Step, results: list[str]) -> None:
    messages.append(
        Message(
            role="user",
            content=[
                ContentBlockToolResult(tool_use_id=call.tool_use_id, content=result)
                for call, result in zip(step.tool_calls, results, strict=True)
            ],
        )
    )


async def run_turn(
    provider: CliProvider,
    messages: list[Message],
    user_text: str,
    *,
    tools: list[ToolDefinition] | None = None,
    config: ChatConfig | None = None,
    tool_result: Callable[[Any], str] = lambda call: f"ran {call.tool_name}",
) -> list[Step]:
    """One user turn: call ``chat()`` until the model stops asking for tools."""
    messages.append(Message(role="user", content=user_text))
    steps: list[Step] = []
    while True:
        step = await chat_step(provider, messages, tools=tools, config=config)
        steps.append(step)
        if step.error is not None or step.done is None:
            return steps
        append_assistant(messages, step)
        if not step.tool_calls:
            return steps
        append_results(messages, step, [tool_result(call) for call in step.tool_calls])
