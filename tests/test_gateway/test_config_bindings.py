"""``[[bindings]]`` parse from TOML, serialise back, and stay out when empty."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.gateway.config import AgentBinding, BindingMatch, GatewayConfig
from agentos.onboarding.config_store import load_config, persist_config

TOML = """
[[agents]]
id = "ops"

[[bindings]]
agent_id = "ops"
comment = "Ops group"
[bindings.match]
channel = "telegram"
account = "personal"
peer_kind = "group"
peer_id = -1001234567890

[[bindings]]
agent_id = "support"
[bindings.match]
channel = "slack"
team_id = "T012345"
"""


def test_bindings_parse_from_toml(tmp_path: Path) -> None:
    target = tmp_path / "c.toml"
    target.write_text(TOML, encoding="utf-8")
    cfg = load_config(target)
    assert [b.agent_id for b in cfg.bindings] == ["ops", "support"]
    first = cfg.bindings[0]
    assert first.comment == "Ops group"
    assert first.match == BindingMatch(
        channel="telegram", account="personal", peer_kind="group", peer_id="-1001234567890"
    )
    assert cfg.bindings[1].match.team_id == "T012345"


def test_bindings_round_trip_through_persist(tmp_path: Path) -> None:
    target = tmp_path / "c.toml"
    target.write_text(TOML, encoding="utf-8")
    cfg = load_config(target)
    persist_config(cfg, path=target)
    again = load_config(target)
    assert again.bindings == cfg.bindings


def test_empty_bindings_are_omitted_from_toml() -> None:
    assert "bindings" not in GatewayConfig().to_toml_dict()
    cfg = GatewayConfig(bindings=[AgentBinding(agent_id="ops", match=BindingMatch(channel="x"))])
    assert cfg.to_toml_dict()["bindings"] == [{"agent_id": "ops", "match": {"channel": "x"}}]


def test_invalid_binding_is_a_config_error(tmp_path: Path) -> None:
    target = tmp_path / "c.toml"
    target.write_text(
        '[[bindings]]\nagent_id = "ops"\n[bindings.match]\nchannel = "telegram"\npeer_id = "1"\n',
        encoding="utf-8",
    )
    with pytest.raises(Exception, match="peer_kind"):
        load_config(target)


def test_unknown_target_agent_still_loads(tmp_path: Path) -> None:
    target = tmp_path / "c.toml"
    target.write_text(
        '[[bindings]]\nagent_id = "ghost"\n[bindings.match]\nchannel = "telegram"\n',
        encoding="utf-8",
    )
    assert load_config(target).bindings[0].agent_id == "ghost"
