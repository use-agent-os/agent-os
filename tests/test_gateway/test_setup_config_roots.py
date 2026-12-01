"""``[setup]`` (``auto_apply``, ``console_remember_days``) is the operator's alone.

An agent, or a connection that proved nothing (``unbound``), must not switch automatic apply
on or lengthen how long a browser stays unlocked; the proved operator console can.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.config_roots import OPERATOR_ONLY_CONFIG_ROOTS, UNBOUND_REFUSED_CONFIG_ROOTS
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_commit import commit_config
from agentos.gateway.config_persist import persist_config, set_runtime_overrides

CHANGES = [
    pytest.param("auto_apply", "all", id="auto_apply"),
    pytest.param("auto_apply", "never", id="auto_apply-never"),
    pytest.param("console_remember_days", 365, id="console_remember_days"),
]


@pytest.fixture(autouse=True)
def _clean() -> Any:
    set_runtime_overrides({})
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()
    set_runtime_overrides({})


@pytest.fixture
def config(tmp_path: Path) -> GatewayConfig:
    cfg = GatewayConfig(state_dir=str(tmp_path / "state"))
    cfg.config_path = str(tmp_path / "cfg.toml")
    persist_config(cfg)
    return cfg


def _ctx(config: GatewayConfig, via: str | None) -> Any:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=via is None,
        agent=AgentBinding(via=via) if via else None,
    )
    return SimpleNamespace(config=config, access=access, provider_selector=None)


def _with(config: GatewayConfig, field: str, value: Any) -> GatewayConfig:
    candidate = config.model_copy(deep=True)
    setattr(candidate.setup, field, value)
    return candidate


def test_the_root_is_declared_for_both_gates() -> None:
    assert "setup" in OPERATOR_ONLY_CONFIG_ROOTS
    assert "setup" in UNBOUND_REFUSED_CONFIG_ROOTS


@pytest.mark.parametrize(("field", "value"), CHANGES)
@pytest.mark.parametrize("via", ["token", "process", "window"])
def test_an_agent_cannot_change_it(config: GatewayConfig, via: str, field: str, value: Any) -> None:
    before = getattr(config.setup, field)

    with pytest.raises(ValueError, match=rf"setup\.{field}"):
        commit_config(_ctx(config, via), _with(config, field, value))

    assert getattr(config.setup, field) == before


@pytest.mark.parametrize(("field", "value"), CHANGES)
def test_a_connection_that_proved_nothing_cannot_change_it(
    config: GatewayConfig, field: str, value: Any
) -> None:
    before = getattr(config.setup, field)

    with pytest.raises(ValueError, match=rf"setup\.{field}"):
        commit_config(_ctx(config, "unbound"), _with(config, field, value))

    assert getattr(config.setup, field) == before


@pytest.mark.parametrize(("field", "value"), CHANGES)
def test_the_proved_operator_can_change_it(config: GatewayConfig, field: str, value: Any) -> None:
    commit_config(_ctx(config, None), _with(config, field, value))

    assert getattr(config.setup, field) == value
