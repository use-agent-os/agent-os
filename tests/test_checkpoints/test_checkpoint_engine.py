"""The agent loop snapshots before the first file-changing call of each turn."""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from agentos.checkpoints import CheckpointPolicy, CheckpointStore
from agentos.engine import Agent, AgentConfig, DoneEvent, ToolResult
from agentos.provider import ChatConfig, Message
from agentos.provider import DoneEvent as ProviderDone
from agentos.provider import TextDeltaEvent as ProviderText
from agentos.provider import ToolUseEndEvent as ProviderToolUseEnd
from agentos.provider import ToolUseStartEvent as ProviderToolUseStart

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

Step = list[tuple[str, dict[str, Any]]] | None


class _Provider:
    provider_name = "fake"

    def __init__(self, steps: list[Step]) -> None:
        self.steps = steps
        self.calls = 0

    def chat(
        self,
        messages: list[Message],
        tools: list[Any] | None = None,
        config: ChatConfig | None = None,
    ) -> AsyncIterator[Any]:
        self.calls += 1
        return self._stream(self.calls)

    async def _stream(self, number: int) -> AsyncIterator[Any]:
        step = self.steps[number - 1] if number <= len(self.steps) else None
        if step is None:
            yield ProviderText(text="done")
            yield ProviderDone(stop_reason="stop", input_tokens=1, output_tokens=1)
            return
        for index, (name, arguments) in enumerate(step):
            call_id = f"c{number}-{index}"
            yield ProviderToolUseStart(tool_use_id=call_id, tool_name=name)
            yield ProviderToolUseEnd(tool_use_id=call_id, tool_name=name, arguments=arguments)
        yield ProviderDone(stop_reason="tool_calls", input_tokens=1, output_tokens=1)

    async def list_models(self) -> list[Any]:
        return []


class _Writer:
    """A stand-in tool handler: write_file really writes, everything else is a no-op."""

    def __init__(self, root: Path) -> None:
        self.root = root

    async def __call__(self, call: Any) -> ToolResult:
        if call.tool_name == "write_file":
            (self.root / call.arguments["path"]).write_text(call.arguments["content"])
        return ToolResult(tool_use_id=call.tool_use_id, tool_name=call.tool_name, content="ok")


def _agent(provider: _Provider, root: Path, policy: CheckpointPolicy | None) -> Agent:
    config = AgentConfig(max_iterations=10, workspace_dir=str(root), checkpoints=policy)
    return Agent(
        provider=provider, config=config, tool_handler=_Writer(root), session_key="agent:main:t1"
    )


async def _turn(agent: Agent, message: str) -> list[Any]:
    return [event async for event in agent.run_turn(message)]


def _write(path: str, content: str) -> tuple[str, dict[str, Any]]:
    return ("write_file", {"path": path, "content": content})


@pytest.mark.asyncio
async def test_each_turn_gets_one_pre_change_checkpoint(workspace: Path) -> None:
    (workspace / "a.txt").write_text("original")
    provider = _Provider([[_write("a.txt", "v1")], [_write("a.txt", "v2")], None])
    agent = _agent(provider, workspace, CheckpointPolicy())

    events = await _turn(agent, "edit it twice")

    assert any(isinstance(e, DoneEvent) for e in events)
    (only,) = CheckpointStore(workspace).list(session="agent:main:t1")
    assert (only.tool, only.files, only.turn) == ("write_file", ("a.txt",), 1)
    assert (workspace / "a.txt").read_text() == "v2"
    CheckpointStore(workspace).restore(only)
    assert (workspace / "a.txt").read_text() == "original"  # the state before turn 1's first write


@pytest.mark.asyncio
async def test_second_turn_gets_its_own_checkpoint(workspace: Path) -> None:
    (workspace / "a.txt").write_text("original")
    provider = _Provider([[_write("a.txt", "v1")], None, [_write("a.txt", "v2")], None])
    agent = _agent(provider, workspace, CheckpointPolicy())

    await _turn(agent, "first")
    await _turn(agent, "second")

    cps = CheckpointStore(workspace).list(session="agent:main:t1")
    assert len(cps) == 2
    CheckpointStore(workspace).restore(cps[0])  # newest = state before the second turn
    assert (workspace / "a.txt").read_text() == "v1"


@pytest.mark.asyncio
async def test_read_only_turns_and_unconfigured_agents_take_none(workspace: Path) -> None:
    (workspace / "a.txt").write_text("original")
    reading = _agent(
        _Provider([[("read_file", {"path": "a.txt"})], None]), workspace, CheckpointPolicy()
    )
    await _turn(reading, "just read")
    unconfigured = _agent(_Provider([[_write("a.txt", "v1")], None]), workspace, None)
    await _turn(unconfigured, "write without a policy")
    disabled = _agent(
        _Provider([[_write("a.txt", "v2")], None]), workspace, CheckpointPolicy(enabled=False)
    )
    await _turn(disabled, "write while disabled")
    assert CheckpointStore(workspace).list() == []


@pytest.mark.asyncio
async def test_a_broken_checkpoint_store_does_not_fail_the_tool_call(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: CheckpointStore, **_: object) -> None:
        raise RuntimeError("git exploded")

    monkeypatch.setattr(CheckpointStore, "snapshot", boom)
    provider = _Provider([[_write("a.txt", "written anyway")], None])
    agent = _agent(provider, workspace, CheckpointPolicy())

    events = await _turn(agent, "write")

    assert any(isinstance(e, DoneEvent) for e in events)
    assert (workspace / "a.txt").read_text() == "written anyway"
