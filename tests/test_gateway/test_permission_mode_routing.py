"""Who gets the owner's permission mode, and what the media tools do with it."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.gateway.routing import build_web_route_envelope, tool_context_from_envelope
from agentos.tools.authority import authority_from_context, operator_caller
from agentos.tools.builtin import media
from agentos.tools.types import ToolContext, current_tool_context


def _web_turn(*, agent_connection: bool, default: str, workspace: Path) -> ToolContext:
    envelope = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    envelope.runtime_state.agent_connection = agent_connection
    return tool_context_from_envelope(
        envelope, workspace_dir=str(workspace), default_elevated=default, workspace_strict=None
    )


@pytest.mark.parametrize("default", ["on", "bypass", "full"])
def test_your_console_turn_runs_at_your_mode(tmp_path: Path, default: str) -> None:
    ctx = _web_turn(agent_connection=False, default=default, workspace=tmp_path)
    assert ctx.elevated == default
    assert ctx.workspace_strict is False


@pytest.mark.parametrize("default", ["on", "bypass", "full"])
def test_a_turn_over_an_agents_connection_gets_no_mode(tmp_path: Path, default: str) -> None:
    """Not the owner at the console: no mode, and reads stay inside the workspace."""
    ctx = _web_turn(agent_connection=True, default=default, workspace=tmp_path)
    assert ctx.elevated is None
    assert ctx.workspace_strict is True


def test_agent_connection_cannot_pass_console_authority_to_another_turn(tmp_path: Path) -> None:
    owner = _web_turn(agent_connection=False, default="on", workspace=tmp_path)
    assert operator_caller(owner)
    agent = _web_turn(agent_connection=True, default="on", workspace=tmp_path)
    assert not operator_caller(agent)
    agent.authority_ceiling = authority_from_context(owner)
    assert not operator_caller(agent)
    owner.authority_ceiling = authority_from_context(agent)
    assert not operator_caller(owner)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".agentos" / "wallets").mkdir(parents=True)
    (home / ".ssh").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("AGENTOS_STATE_DIR", raising=False)
    return home


def _media_block(home: Path, target: Path, elevated: str | None) -> dict | None:
    ctx = _web_turn(agent_connection=False, default="full", workspace=home / "ws")
    ctx.elevated = elevated
    token = current_tool_context.set(ctx)
    try:
        return media._sensitive_media_path_block("image", target, str(target))
    finally:
        current_tool_context.reset(token)


@pytest.mark.parametrize("elevated", [None, "on", "bypass", "full"])
def test_media_tools_never_open_the_vault(home: Path, elevated: str | None) -> None:
    block = _media_block(home, home / ".agentos" / "wallets" / "0xabc.json", elevated)
    assert block is not None and block["status"] == "blocked"


def test_media_tools_open_an_ordinary_secret_only_in_bypass(home: Path) -> None:
    key = home / ".ssh" / "id_rsa.png"
    assert _media_block(home, key, "full") is None
    # They have no prompt of their own, so what Ask and Auto would ask about is refused.
    for elevated in (None, "on", "bypass"):
        assert _media_block(home, key, elevated) is not None
