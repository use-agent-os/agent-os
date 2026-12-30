"""A background command sees as much of the gateway's environment as a foreground one.

With the sandbox on that is what the policy names, and no key of the gateway.
``exec_command`` had it so already; ``background_process`` started its sandbox
with everything the gateway holds.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.sandbox.backend.bubblewrap import BubblewrapBackend
from agentos.sandbox.backend.noop import NoopBackend
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, get_runtime, reset_runtime
from agentos.tool_boundary import ToolCall
from agentos.tools.builtin import shell
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import get_default_registry
from agentos.tools.types import CallerKind, ToolContext
from tests.fakes.bwrap import plain_bwrap

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the commands are for a POSIX shell")

#: What the owner may have set where the gateway starts.
_HELD = {
    "OPENROUTER_API_KEY": "sk-not-a-real-one",
    "GITHUB_TOKEN": "ghp-not-a-real-one",
    "SSH_AUTH_SOCK": "/run/agent.sock",
}


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name, value in _HELD.items():
        monkeypatch.setenv(name, value)
    try:
        yield
    finally:
        reset_runtime()


async def _seen(tool: str, workspace: Path) -> set[str]:
    """The names of the variables a command started with *tool* has."""
    ctx = ToolContext(
        caller_kind=CallerKind.CLI,
        workspace_dir=str(workspace),
        elevated="bypass" if get_runtime().effective.sandbox_enabled is False else None,
        allowed_tools={"exec_command", "background_process"},
    )
    handler = build_tool_handler(get_default_registry(), ctx)
    command = "env | cut -d= -f1"
    result = await handler(
        ToolCall(tool_use_id="1", tool_name=tool, arguments={"command": command})
    )
    assert not result.is_error, result.content
    output = result.content.partition("\n")[2]
    if tool == "background_process":
        output = result.content
        session = shell._bg_sessions[output.split("session_id=")[1].split()[0]]
        assert session.collector_task is not None
        await asyncio.wait_for(session.collector_task, 20)
        output = "".join(session.output_lines)
    return set(output.split()) - {"AGENTOS_INLINE_ARTIFACT_NONCE"}


@pytest.mark.parametrize("backend", ["bubblewrap", "noop"])
async def test_the_sandbox_lets_no_key_into_a_background_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    configure_runtime(
        SandboxSettings(
            sandbox=True, security_grading=True, backend="noop", allow_legacy_mode=True
        ),
        workspace=tmp_path,
    )
    if backend == "bubblewrap":
        if not sys.platform.startswith("linux"):
            pytest.skip("bubblewrap is Linux-only")
        binary = plain_bwrap(tmp_path)
        monkeypatch.setattr(get_runtime(), "backend", BubblewrapBackend(binary))
    else:
        assert isinstance(get_runtime().backend, NoopBackend)

    foreground = await _seen("exec_command", tmp_path)
    background = await _seen("background_process", tmp_path)
    assert "PATH" in background and not background & _HELD.keys()
    assert background == foreground


async def test_an_owner_without_a_sandbox_keeps_the_environment(tmp_path: Path) -> None:
    configure_runtime(SandboxSettings(sandbox=False), workspace=tmp_path)
    background = await _seen("background_process", tmp_path)
    assert background >= _HELD.keys()
    assert background == await _seen("exec_command", tmp_path)
