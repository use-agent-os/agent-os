"""A new team's coordinator runs every specialist at once, as far as the gateway allows."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.agents import roles as agent_roles
from agentos.agents.registry import AgentRegistry
from agentos.channels import _setup_cards as cards
from agentos.cli.main import app
from agentos.gateway import setup_proposals as sp
from agentos.gateway.config import GatewayConfig
from agentos.onboarding.config_store import load_config
from agentos.session.storage import SessionStorage

OPERATOR = sp.Decider(conn_id="console-1", surface="control")

PRESET = {"op": "team.create", "prefix": "research"}
#: A coordinator and five specialists.
ROLES = [{"id": key} for key in ("cmo", "researcher", "content", "designer", "seo", "reviewer")]
CUSTOM = {"op": "team.create", "prefix": "acme", "roles": ROLES}
#: ``max_concurrency = 2``: 2 nested slots + 2 shared - 1 reserved (2, clamped) = 3.
TIGHT = {"task_runtime": {"max_concurrency": 2}}

runner = CliRunner()


def _children(cfg: GatewayConfig, agent_id: str) -> int | None:
    entry = next(entry for entry in cfg.agents if entry.id == agent_id)
    return entry.subagents.max_concurrent_children if entry.subagents else None


# ── The rule ─────────────────────────────────────────────────────────────────


def test_child_run_slots_follow_the_task_runtime_knobs() -> None:
    assert agent_roles.child_run_slots(GatewayConfig()) == 6  # 4 nested + 4 shared - 2 reserved
    assert agent_roles.child_run_slots(GatewayConfig(**TIGHT)) == 3
    wide = GatewayConfig(
        task_runtime={"max_concurrency": 8, "max_nested_concurrency": 10},
        subagents={"subagent_reserved_slots": 0},
    )
    assert agent_roles.child_run_slots(wide) == 18


def test_the_team_size_is_bounded_by_the_gateway_and_said_so() -> None:
    fits = agent_roles.team_parallelism(5, GatewayConfig())
    assert (fits.limit, fits.setting, fits.note("cmo")) == (5, 5, None)

    capped = agent_roles.team_parallelism(5, GatewayConfig(**TIGHT))
    assert (capped.limit, capped.setting) == (3, 3)
    assert capped.note("cmo") == (
        "cmo runs 3 of its 5 specialists at once: the gateway runs at most 3 subagent runs at a "
        "time (task_runtime.max_concurrency, task_runtime.max_nested_concurrency, "
        "subagents.subagent_reserved_slots)"
    )


@pytest.mark.parametrize(
    "config",
    [
        {"subagents": {"max_concurrent_children": 0}},  # no per-parent limit
        {"subagents": {"max_concurrent_children": 8}},
        {"agents_defaults": {"subagents": {"max_concurrent_children": 4}}},
    ],
)
def test_a_lane_the_owner_already_widened_is_not_narrowed(config: dict[str, Any]) -> None:
    parallelism = agent_roles.team_parallelism(3, GatewayConfig(**config))

    assert parallelism.limit == 3
    assert parallelism.setting is None


def test_an_agents_defaults_lane_below_the_team_size_is_raised() -> None:
    cfg = GatewayConfig(
        subagents={"max_concurrent_children": 8},
        agents_defaults={"subagents": {"max_concurrent_children": 1}},
    )
    assert agent_roles.team_parallelism(3, cfg).setting == 3


# ── From chat: a setup proposal ──────────────────────────────────────────────


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "agentos.gateway.config_persist.persist_config", lambda config, explicit_paths=None: None
    )
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))

    def make(**config: Any) -> SimpleNamespace:
        cfg = GatewayConfig(agents=[{"id": "ops", "workspace": str(tmp_path / "ops-ws")}], **config)
        service = sp.SetupProposalService(
            storage=storage, registry=AgentRegistry(cfg), workspace_root=tmp_path / "workspaces"
        )
        return SimpleNamespace(service=service, cfg=cfg)

    yield make
    await storage.close()


async def _file(env: Any, changes: list[dict[str, Any]]) -> dict[str, Any]:
    return await env.service.propose(
        summary="Set up a team",
        changes=changes,
        agent_id="main",
        session_key="agent:main:main",
        caller_kind="web",
    )


async def _approve(env: Any, view: dict[str, Any]) -> dict[str, Any]:
    applied = await env.service.approve(
        view["id"], content_hash=view["contentHash"], decider=OPERATOR
    )
    assert applied["status"] == "applied"
    return applied


async def test_a_preset_team_coordinator_runs_its_three_specialists_at_once(env) -> None:
    gw = env()

    view = await _file(gw, [PRESET])

    # The card's change list carries the setting on the coordinator's entry.
    added = next(c for c in view["changes"] if c["path"] == "agents.research-coordinator")
    assert added["after"]["subagents"]["max_concurrent_children"] == 3
    assert not any("at once" in risk for risk in view["risks"])
    await _approve(gw, view)
    assert _children(gw.cfg, "research-coordinator") == 3
    for specialist in ("research-researcher", "research-writer", "research-reviewer"):
        assert _children(gw.cfg, specialist) is None


async def test_a_custom_team_coordinator_runs_its_five_specialists_at_once(env) -> None:
    gw = env()

    await _approve(gw, await _file(gw, [CUSTOM]))

    assert _children(gw.cfg, "acme-cmo") == 5
    assert _children(gw.cfg, "acme-seo") is None


async def test_the_chat_card_shows_the_coordinators_limit(env) -> None:
    gw = env()

    view = await _file(gw, [CUSTOM])
    text = cards.telegram_card(view, "4242")["text"]

    assert "acme-cmo: subagents.max_concurrent_children=5 (runs 5 at once)" in text
    # Only the coordinator gets the setting; the specialists keep the default.
    assert text.count("max_concurrent_children") == 1


async def test_the_gateway_cap_bounds_the_team_and_the_card_says_so(env) -> None:
    gw = env(**TIGHT)

    view = await _file(gw, [CUSTOM])

    assert view["risks"][-1].startswith("acme-cmo runs 3 of its 5 specialists at once")
    await _approve(gw, view)
    assert _children(gw.cfg, "acme-cmo") == 3


async def test_existing_agents_are_left_as_they_were(env) -> None:
    gw = env()
    before = gw.cfg.agents[0].model_dump()

    await _approve(gw, await _file(gw, [PRESET]))

    assert gw.cfg.agents[0].id == "ops"
    assert gw.cfg.agents[0].model_dump() == before
    assert gw.cfg.subagents.max_concurrent_children == 2


async def test_undo_takes_the_setting_away_with_the_team(env) -> None:
    gw = env()
    applied = await _approve(gw, await _file(gw, [CUSTOM]))

    undone = await gw.service.revert(applied["id"], decider=OPERATOR)

    assert undone["status"] == "applied"
    assert [entry.id for entry in gw.cfg.agents] == ["ops"]
    assert _children(gw.cfg, "ops") is None


# ── From the CLI: the same values ────────────────────────────────────────────


def _cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> dict[str, Any]:
    result = runner.invoke(
        app,
        [
            "agents",
            "team",
            "create",
            "--workspace-root",
            str(tmp_path / "ws"),
            "--json",
            *args,
        ],
    )
    assert result.exit_code == 0, result.stdout + (result.stderr or "")
    return json.loads(result.stdout)


def _roles_file(tmp_path: Path) -> Path:
    path = tmp_path / "roles.toml"
    path.write_text("".join(f'[[roles]]\nid = "{r["id"]}"\n' for r in ROLES), encoding="utf-8")
    return path


def test_cli_team_create_matches_the_chat_proposal(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))

    preset = _cli(tmp_path, monkeypatch, "--prefix", "research")
    custom = _cli(tmp_path, monkeypatch, "--roles", str(_roles_file(tmp_path)), "--prefix", "acme")

    assert (preset["specialistsAtOnce"], preset["concurrencyNote"]) == (3, None)
    assert (custom["specialistsAtOnce"], custom["concurrencyNote"]) == (5, None)
    cfg = load_config(target)
    assert _children(cfg, "research-coordinator") == 3
    assert _children(cfg, "acme-cmo") == 5
    assert _children(cfg, "acme-reviewer") is None


def test_cli_team_create_says_when_the_gateway_cap_bounds_it(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "c.toml"
    target.write_text("[task_runtime]\nmax_concurrency = 2\n", encoding="utf-8")
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))

    result = runner.invoke(
        app,
        [
            "agents",
            "team",
            "create",
            "--roles",
            str(_roles_file(tmp_path)),
            "--workspace-root",
            str(tmp_path / "ws"),
            "--non-interactive",
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert "cmo runs up to 3 specialists at once (subagents.max_concurrent_children)." in (
        result.stdout
    )
    assert "Note: cmo runs 3 of its 5 specialists at once" in result.stdout
    assert _children(load_config(target), "cmo") == 3


@pytest.mark.parametrize(
    ("toml", "key"),
    [
        ("[subagents]\nmax_concurrent_children = 8\n", "subagents.max_concurrent_children"),
        (
            "[subagents]\nmax_concurrent_children = 2\n"
            "[agents_defaults.subagents]\nmax_concurrent_children = 6\n",
            "agents_defaults.subagents.max_concurrent_children",
        ),
    ],
)
def test_cli_team_create_leaves_a_wide_enough_default_lane_alone(
    tmp_path: Path, monkeypatch, toml: str, key: str
) -> None:
    target = tmp_path / "c.toml"
    target.write_text(toml, encoding="utf-8")
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))

    created = _cli(tmp_path, monkeypatch, "--roles", str(_roles_file(tmp_path)))

    assert (created["specialistsAtOnce"], created["concurrencyNote"]) == (5, None)
    assert _children(load_config(target), "cmo") is None
    result = runner.invoke(
        app,
        [
            "agents",
            "team",
            "create",
            "--roles",
            str(_roles_file(tmp_path)),
            "--prefix",
            "acme",
            "--workspace-root",
            str(tmp_path / "ws"),
            "--non-interactive",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert f"acme-cmo runs up to 5 specialists at once (the default lane, {key})." in (
        result.stdout
    )
    assert "Note:" not in result.stdout
    assert _children(load_config(target), "acme-cmo") is None
