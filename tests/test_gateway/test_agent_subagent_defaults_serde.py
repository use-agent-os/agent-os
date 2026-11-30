"""AgentSubagentDefaults round-trips and exposes documented semantics."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.gateway.config import (
    AgentDefaults,
    AgentEntryConfig,
    AgentSubagentDefaults,
    GatewayConfig,
    SubagentsGatewayConfig,
)


def test_subagent_defaults_optional_fields_default_to_none() -> None:
    d = AgentSubagentDefaults()
    assert d.model is None
    assert d.max_children_per_session is None
    assert d.allow_agents is None
    assert d.cascade_on_parent_kill is True


def test_allow_agents_distinguishes_unset_self_only_and_wildcard() -> None:
    unset = AgentSubagentDefaults()
    self_only = AgentSubagentDefaults(allow_agents=[])
    wildcard = AgentSubagentDefaults(allow_agents=["*"])

    # Round-trip via model_dump preserves the three distinct shapes
    assert unset.model_dump()["allow_agents"] is None
    assert self_only.model_dump()["allow_agents"] == []
    assert wildcard.model_dump()["allow_agents"] == ["*"]


def test_agent_entry_carries_optional_subagents_block() -> None:
    bare = AgentEntryConfig(id="research")
    assert bare.subagents is None

    configured = AgentEntryConfig(
        id="research",
        subagents=AgentSubagentDefaults(model="haiku", max_children_per_session=5),
    )
    assert configured.subagents is not None
    assert configured.subagents.model == "haiku"
    assert configured.subagents.max_children_per_session == 5


def test_gateway_config_exposes_agents_defaults_and_subagents_subtree() -> None:
    cfg = GatewayConfig()
    # Defaults exist and are additive — current behavior preserved.
    assert isinstance(cfg.agents_defaults, AgentDefaults)
    assert cfg.agents_defaults.subagents is None  # unset → no global override
    assert isinstance(cfg.subagents, SubagentsGatewayConfig)
    assert cfg.subagents.enforce_disabled_agents is False
    assert cfg.subagents.subagent_reserved_slots == 2


def test_gateway_config_accepts_explicit_subagent_defaults() -> None:
    cfg = GatewayConfig(
        agents_defaults=AgentDefaults(subagents=AgentSubagentDefaults(model="haiku")),
        subagents=SubagentsGatewayConfig(
            enforce_disabled_agents=True,
            subagent_reserved_slots=4,
        ),
    )
    assert cfg.agents_defaults.subagents is not None
    assert cfg.agents_defaults.subagents.model == "haiku"
    assert cfg.subagents.enforce_disabled_agents is True
    assert cfg.subagents.subagent_reserved_slots == 4


def test_legacy_subagents_config_with_archive_after_minutes_still_loads(
    tmp_path: Path,
) -> None:
    """SubagentsGatewayConfig does not set extra='forbid', but the migration
    should still strip the dead key and rewrite the file with a backup."""
    config_path = tmp_path / "agentos.toml"
    config_path.write_text(
        "[subagents]\narchive_after_minutes = 60\nenforce_disabled_agents = true\n",
        encoding="utf-8",
    )

    cfg = GatewayConfig.load(config_path)

    assert cfg.subagents.enforce_disabled_agents is True
    assert not hasattr(cfg.subagents, "archive_after_minutes")
    backups = sorted(tmp_path.glob("agentos.toml.backup.*"))
    assert backups
    backup_text = backups[-1].read_text(encoding="utf-8")
    assert "archive_after_minutes" in backup_text
    text = config_path.read_text(encoding="utf-8")
    assert "archive_after_minutes" not in text
    assert "enforce_disabled_agents" in text


def test_the_dropped_archive_key_is_reported_not_silently_eaten():
    from agentos.gateway.config_migration import DEPRECATED_SUBAGENTS_FIELDS

    assert "subagents.archive_after_minutes" in DEPRECATED_SUBAGENTS_FIELDS


def test_delegation_mode_and_provenance_are_optional_and_unset_by_default() -> None:
    assert AgentSubagentDefaults().delegation_mode is None
    entry = AgentEntryConfig(id="plain")
    assert entry.created_via is None and entry.created_by is None


def test_delegation_mode_only_accepts_the_three_modes() -> None:
    import pytest
    from pydantic import ValidationError

    for mode in ("prefer", "suggest", "off"):
        assert AgentSubagentDefaults(delegation_mode=mode).delegation_mode == mode
    with pytest.raises(ValidationError):
        AgentSubagentDefaults(delegation_mode="always")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AgentEntryConfig(id="x", created_via="agent")  # type: ignore[arg-type]


def test_new_fields_round_trip_through_toml_and_old_configs_are_unchanged(tmp_path: Path) -> None:
    from agentos.onboarding.config_store import load_config, persist_config

    old = GatewayConfig(
        agents=[AgentEntryConfig(id="ops", subagents=AgentSubagentDefaults(allow_agents=[]))]
    )
    dumped = old.to_toml_dict()["agents"][0]
    assert "created_via" not in dumped and "created_by" not in dumped
    assert "delegation_mode" not in dumped["subagents"]

    cfg = GatewayConfig(
        agents=[
            AgentEntryConfig(
                id="lead",
                created_via="template",
                created_by="team",
                subagents=AgentSubagentDefaults(allow_agents=["ops"], delegation_mode="prefer"),
            )
        ]
    )
    target = tmp_path / "c.toml"
    persist_config(cfg, path=target)
    again = load_config(target)
    assert again.agents == cfg.agents
    assert again.agents[0].subagents.delegation_mode == "prefer"


def test_toml_without_the_new_fields_loads_and_writes_back_identically(tmp_path: Path) -> None:
    from agentos.onboarding.config_store import load_config, persist_config

    target = tmp_path / "c.toml"
    target.write_text('[[agents]]\nid = "ops"\n[agents.subagents]\nallow_agents = []\n')
    persist_config(load_config(target), path=target)
    written = target.read_text(encoding="utf-8")
    assert "delegation_mode" not in written
    assert "created_via" not in written and "created_by" not in written


def test_a_template_entry_must_name_its_template() -> None:
    with pytest.raises(ValueError, match="created_by is required"):
        AgentEntryConfig(id="x", created_via="template")
    with pytest.raises(ValueError, match="created_by is required"):
        AgentEntryConfig(id="x", created_via="template", created_by="  ")
    assert AgentEntryConfig(id="x", created_via="template", created_by="team").created_by == "team"
    assert AgentEntryConfig(id="x", created_via="operator").created_by is None
