"""``subagents.delegation_mode`` adds a delegation block to the system prompt, and only then."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.agents.delegation import delegation_targets, render_delegation_block
from agentos.engine.runtime import TurnRunner
from agentos.gateway.config import (
    AgentDefaults,
    AgentEntryConfig,
    AgentSubagentDefaults,
    GatewayConfig,
    SessionAccessConfig,
)

TOOLS = ["sessions_spawn", "read_file"]


def _entry(agent_id: str, **subagents: object) -> AgentEntryConfig:
    block = AgentSubagentDefaults(**subagents) if subagents else None  # type: ignore[arg-type]
    return AgentEntryConfig(id=agent_id, subagents=block)


def _team(**coordinator: object) -> GatewayConfig:
    return GatewayConfig(
        agents=[
            _entry("coordinator", allow_agents=["researcher", "writer", "reviewer"], **coordinator),
            _entry("researcher", allow_agents=[]),
            _entry("writer", allow_agents=[]),
            _entry("reviewer", allow_agents=[]),
        ]
    )


def test_prefer_lists_the_allowed_targets() -> None:
    block = render_delegation_block(_team(delegation_mode="prefer"), "coordinator", TOOLS)
    assert block is not None
    assert block.startswith("## Delegation")
    for name in ("researcher", "writer", "reviewer"):
        assert f"- `{name}`" in block
    assert "instead of doing it yourself" in block
    assert "approval" in block  # delegating does not lift approval requirements


def test_suggest_words_it_as_a_suggestion() -> None:
    block = render_delegation_block(_team(delegation_mode="suggest"), "coordinator", TOOLS)
    assert block is not None
    assert "consider" in block
    assert "instead of doing it yourself" not in block


@pytest.mark.parametrize("mode", [None, "off"])
def test_no_mode_or_off_renders_nothing(mode: str | None) -> None:
    config = _team(delegation_mode=mode) if mode else _team()
    assert render_delegation_block(config, "coordinator", TOOLS) is None


def test_nothing_without_the_spawn_tool_or_without_targets() -> None:
    config = _team(delegation_mode="prefer")
    assert render_delegation_block(config, "coordinator", ["read_file"]) is None
    config.agents[0].subagents.allow_agents = []  # type: ignore[union-attr]
    assert render_delegation_block(config, "coordinator", TOOLS) is None


def test_targets_skip_self_disabled_and_unknown_agents() -> None:
    config = _team()
    config.agents[2].enabled = False
    config.agents[0].subagents.allow_agents = ["coordinator", "researcher", "writer", "ghost"]  # type: ignore[union-attr]
    assert delegation_targets(config, "coordinator") == ["researcher"]


def test_wildcard_expands_to_the_other_enabled_agents() -> None:
    config = _team()
    config.agents[0].subagents.allow_agents = ["*"]  # type: ignore[union-attr]
    assert delegation_targets(config, "coordinator") == ["researcher", "writer", "reviewer"]


def test_targets_leave_out_agents_session_access_keeps_out_of_reach() -> None:
    """``sessions_spawn`` would refuse them for the agent's own turns: do not advertise them."""
    config = _team(delegation_mode="prefer")
    config.session_access = SessionAccessConfig(allow_pairs=[["coordinator", "writer"]])
    assert delegation_targets(config, "coordinator") == ["writer"]
    config.session_access = SessionAccessConfig(allow_pairs=[["*", "researcher"], ["x", "*"]])
    assert delegation_targets(config, "coordinator") == ["researcher"]
    config.session_access = SessionAccessConfig(agent_to_agent=False)
    assert delegation_targets(config, "coordinator") == []
    assert render_delegation_block(config, "coordinator", TOOLS) is None
    # The default policy (no pairs) reaches every allowed agent.
    config.session_access = SessionAccessConfig()
    assert delegation_targets(config, "coordinator") == ["researcher", "writer", "reviewer"]


def test_targets_match_ids_and_pairs_as_sessions_spawn_does() -> None:
    """A raw caller id, and pairs not run through the config's validator, still match."""
    config = _team(delegation_mode="prefer")
    config.session_access = SessionAccessConfig(allow_pairs=[["coordinator", "writer"]])
    assert delegation_targets(config, "Coordinator") == ["writer"]
    # Set after validation, as a hand-built config could hold it.
    config.session_access.allow_pairs = [[" Coordinator ", "Writer"], ["*", " * "]]
    assert delegation_targets(config, "coordinator") == ["researcher", "writer", "reviewer"]
    config.session_access.allow_pairs = [[" Coordinator ", "Writer"]]
    assert delegation_targets(config, "coordinator") == ["writer"]


def test_global_default_applies_and_a_per_agent_value_wins() -> None:
    config = _team()
    config.agents_defaults = AgentDefaults(
        subagents=AgentSubagentDefaults(delegation_mode="suggest")
    )
    assert "consider" in (render_delegation_block(config, "coordinator", TOOLS) or "")
    config.agents[0].subagents.delegation_mode = "off"  # type: ignore[union-attr]
    assert render_delegation_block(config, "coordinator", TOOLS) is None
    config.agents[0].subagents.delegation_mode = "prefer"  # type: ignore[union-attr]
    assert "instead of doing it yourself" in (
        render_delegation_block(config, "coordinator", TOOLS) or ""
    )


def test_global_allow_agents_is_used_when_the_agent_sets_none() -> None:
    config = GatewayConfig(
        agents=[_entry("lead"), _entry("helper")],
        agents_defaults=AgentDefaults(
            subagents=AgentSubagentDefaults(allow_agents=["helper"], delegation_mode="prefer")
        ),
    )
    block = render_delegation_block(config, "lead", TOOLS)
    assert block is not None and "- `helper`" in block


# -- the assembled prompt ------------------------------------------------------


def _runner(tmp_path: Path, config: GatewayConfig) -> TurnRunner:
    config.workspace_dir = str(tmp_path)
    return TurnRunner(provider_selector=None, config=config)


def _prompt(runner: TurnRunner, agent_id: str) -> str:
    tool_defs = [SimpleNamespace(name=name) for name in TOOLS]
    assembled = runner._assemble_prompt(agent_id, tool_defs, session_key=f"agent:{agent_id}:main")
    return "\n\n".join(p for p in assembled if p) if isinstance(assembled, tuple) else assembled


def test_the_coordinator_prompt_carries_the_block_and_others_do_not(tmp_path: Path) -> None:
    runner = _runner(tmp_path, _team(delegation_mode="prefer"))
    coordinator = _prompt(runner, "coordinator")
    assert "## Delegation" in coordinator
    assert "- `researcher`" in coordinator
    assert "## Delegation" not in _prompt(runner, "researcher")
    assert "## Delegation" not in _prompt(runner, "main")


#: sha256 / length of the plain "coordinator" prompt below (working directory, OS and shell
#: lines masked), taken on ``main`` before the delegation seam existed. If an unrelated change
#: to the base prompt moves it, regenerate it from that change's parent; a delegation change
#: must never move it.
_PLAIN_PROMPT_SHA256 = "4a66517ca342166653186dc6c551a3493dd6901c04e18d69562aaab154f40c61"
_PLAIN_PROMPT_LENGTH = 3402


def test_prompts_without_a_delegation_mode_match_the_pre_feature_snapshot(
    tmp_path: Path,
) -> None:
    """Pinned against bytes produced without any of the new code, not against itself."""
    for config in (
        GatewayConfig(agents=[AgentEntryConfig(id="coordinator")]),
        _team(),  # allow_agents set, no mode: still the same prompt
        _team(delegation_mode="off"),
    ):
        prompt = re.sub(
            r"^(- (?:Working directory|OS|Shell): ).*$",
            r"\1<x>",
            _prompt(_runner(tmp_path, config), "coordinator"),
            flags=re.M,
        )
        assert len(prompt) == _PLAIN_PROMPT_LENGTH
        assert hashlib.sha256(prompt.encode()).hexdigest() == _PLAIN_PROMPT_SHA256
        assert "Delegation" not in prompt


def test_the_block_is_the_only_difference_a_mode_makes(tmp_path: Path) -> None:
    plain = _prompt(_runner(tmp_path, _team()), "coordinator")
    with_mode = _prompt(_runner(tmp_path, _team(delegation_mode="prefer")), "coordinator")
    block = render_delegation_block(_team(delegation_mode="prefer"), "coordinator", TOOLS)
    assert block is not None
    assert with_mode == f"{plain}\n\n{block}"


def test_a_stub_config_without_agents_is_unaffected(tmp_path: Path) -> None:
    runner = TurnRunner(
        provider_selector=None,
        config=SimpleNamespace(workspace_dir=str(tmp_path), tools=SimpleNamespace(profile=None)),
    )
    assert "## Delegation" not in _prompt(runner, "main")
