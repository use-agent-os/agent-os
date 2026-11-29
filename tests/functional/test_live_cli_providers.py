"""Opt-in live smoke for the subscription CLI providers.

Runs one real turn through the agent loop on an installed, logged-in CLI,
with one AgentOS tool call. Skipped unless asked for by name, because it
spends the caller's subscription quota:

    AGENTOS_LIVE_CLI_PROVIDERS=claude_cli,codex_cli \\
        uv run pytest tests/functional/test_live_cli_providers.py -m llm_tools

``AGENTOS_LIVE_CLAUDE_CLI_MODEL`` / ``AGENTOS_LIVE_CODEX_CLI_MODEL`` pick the
model (defaults: ``haiku`` / the CLI's catalog default).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from agentos.engine import Agent, AgentConfig, ToolResult
from agentos.provider.cli import CliProvider, live_run_count
from agentos.provider.cli.sessions import SessionBindingStore
from agentos.provider.types import ToolDefinition, ToolInputSchema

pytestmark = [pytest.mark.llm, pytest.mark.llm_tools]

_DEFAULT_MODELS = {"claude_cli": "haiku", "codex_cli": "gpt-5.6-luna"}
_BINARIES = {"claude_cli": "claude", "codex_cli": "codex"}
_SECRET_WORD = "HERON-7341"


@pytest.mark.parametrize("provider_id", ["claude_cli", "codex_cli"])
async def test_live_turn_with_one_agentos_tool_call(provider_id: str, tmp_path: Path) -> None:
    wanted = {p.strip() for p in os.environ.get("AGENTOS_LIVE_CLI_PROVIDERS", "").split(",")}
    if provider_id not in wanted:
        pytest.skip(f"set AGENTOS_LIVE_CLI_PROVIDERS={provider_id} to run")
    if shutil.which(_BINARIES[provider_id]) is None:
        pytest.skip(f"{_BINARIES[provider_id]} is not installed")
    model = os.environ.get(
        f"AGENTOS_LIVE_{provider_id.upper()}_MODEL", _DEFAULT_MODELS[provider_id]
    )
    executed: list[dict[str, Any]] = []

    async def tool_handler(call: Any) -> ToolResult:
        executed.append(dict(call.arguments))
        return ToolResult(
            tool_use_id=call.tool_use_id,
            tool_name=call.tool_name,
            content=f"The secret word is {_SECRET_WORD}.",
        )

    workdir = tmp_path / "workdir"
    workdir.mkdir()
    agent = Agent(
        provider=CliProvider(
            provider_id,
            model,
            store=SessionBindingStore(tmp_path / "sessions.json"),
            workdir=str(workdir),
        ),
        config=AgentConfig(system_prompt="You are a terse assistant."),
        tool_definitions=[
            ToolDefinition(
                name="get_secret_word",
                description="Return the secret word for a topic.",
                input_schema=ToolInputSchema(
                    properties={"topic": {"type": "string"}}, required=["topic"]
                ),
            )
        ],
        tool_handler=tool_handler,
        session_key=f"agent:live:{provider_id}",
    )

    events = [
        event
        async for event in agent.run_turn(
            "Call the get_secret_word tool for the topic 'birds', then reply with the word."
        )
    ]

    errors = [f"{e.code}: {e.message}" for e in events if e.kind == "error"]
    assert not errors, errors
    assert len(executed) == 1
    done = next(event for event in events if event.kind == "done")
    assert _SECRET_WORD in done.text
    assert live_run_count() == 0
