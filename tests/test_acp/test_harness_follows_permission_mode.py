"""A harness in a managed worktree follows the turn's permission mode.

``[acp].owner_worktree_mode`` is unset by default. For a chain the owner
started, the mode of a harness in a managed worktree or an ``[acp].allowed_cwds``
directory is then derived from the turn's own ``permissions.mode`` when it is
read (``policy.derived_worktree_mode``): Ask keeps ``[acp].permission_mode`` (the
prompts come to the owner), Auto is ``auto`` (only a command that cannot be taken
back is asked about), Bypass is ``approve-all``. Nothing derived is written to
the config file, and an explicit ``[acp]`` value always wins.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.acp.policy import (
    configured_permission_mode,
    cwd_in_allowed_cwds,
    derived_worktree_mode,
    effective_permission_mode,
    follows_turn_mode,
    turn_permission_mode,
)
from agentos.acp.types import AcpError
from agentos.gateway.config import AcpConfig, GatewayConfig
from agentos.gateway.config_persist import prepare_persist_payload
from agentos.tools.builtin.acp_spawn import harness_turn_mode
from agentos.tools.types import CallerKind, InteractionMode, ToolAuthority, ToolContext

# ── The mapping ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("turn_mode", "expected"),
    [("ask", "ask"), ("auto", "auto"), ("bypass", "approve-all"), (None, "approve-all")],
)
@pytest.mark.parametrize("place", ["owner_worktree", "owner_allowed_cwd"])
def test_an_unset_worktree_mode_follows_the_turn(
    turn_mode: str | None, expected: str, place: str
) -> None:
    config = AcpConfig()
    assert config.owner_worktree_mode is None and follows_turn_mode(config)
    where: dict[str, Any] = {place: True}

    mode = configured_permission_mode(config, "main", turn_mode=turn_mode, **where)

    assert mode == expected
    assert effective_permission_mode(config, turn_mode=turn_mode, **where) == expected
    assert (
        turn_permission_mode(
            config, saved="approve-all", owner_agent="main", turn_mode=turn_mode, **where
        )
        == expected
    )


@pytest.mark.parametrize(
    ("gateway", "turn_mode", "expected"),
    [
        ("approve-all", "auto", "approve-all"),
        ("auto", "auto", "auto"),
        ("auto", "ask", "auto"),
        ("auto", "bypass", "approve-all"),
        ("approve-reads", "auto", "auto"),
    ],
)
def test_following_the_turn_never_makes_a_harness_stricter_than_the_gateway_mode(
    gateway: str, turn_mode: str, expected: str
) -> None:
    config = AcpConfig(permission_mode=gateway)  # type: ignore[arg-type]
    for where in ({"owner_worktree": True}, {"owner_allowed_cwd": True}):
        assert configured_permission_mode(config, "main", turn_mode=turn_mode, **where) == expected


def test_an_owner_worktree_mode_of_your_own_leaves_allowed_cwds_on_the_gateway_mode() -> None:
    """The key is about managed worktrees: set, it is what it always was."""
    for value in ("approve-all", "ask", "approve-reads"):
        config = AcpConfig(owner_worktree_mode=value)  # type: ignore[arg-type]
        for turn_mode in ("ask", "auto", "bypass", None):
            assert (
                configured_permission_mode(
                    config, "main", owner_allowed_cwd=True, turn_mode=turn_mode
                )
                == "ask"
            )


def test_an_agents_entry_wins_in_an_allowed_cwd_too() -> None:
    config = AcpConfig(agent_permission_modes={"main": "approve-reads", "dev": "auto"})
    for turn_mode in ("ask", "auto", "bypass", None):
        assert (
            configured_permission_mode(config, "main", owner_allowed_cwd=True, turn_mode=turn_mode)
            == "approve-reads"
        )
        assert configured_permission_mode(config, "dev", turn_mode=turn_mode) == "auto"


def test_a_directory_counts_only_while_it_is_on_the_list(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (tmp_path / "project-two").mkdir()
    (tmp_path / "link").symlink_to(project, target_is_directory=True)
    config = AcpConfig(allowed_cwds=[str(project)])

    assert cwd_in_allowed_cwds(config, str(project))
    assert cwd_in_allowed_cwds(config, project / "src")
    assert cwd_in_allowed_cwds(config, tmp_path / "link" / "src")
    assert not cwd_in_allowed_cwds(config, tmp_path)
    assert not cwd_in_allowed_cwds(config, tmp_path / "project-two")  # a prefix, not inside
    assert not cwd_in_allowed_cwds(config, project / ".." / "project-two")
    assert not cwd_in_allowed_cwds(config, None) and not cwd_in_allowed_cwds(config, " ")
    assert not cwd_in_allowed_cwds(AcpConfig(), str(project))


def test_under_ask_the_worktree_follows_the_gateway_wide_mode() -> None:
    """Ask gives the worktree no exemption: it is ``[acp].permission_mode``, whatever that is."""
    for gateway in ("ask", "approve-reads", "approve-all"):
        config = AcpConfig(permission_mode=gateway)  # type: ignore[arg-type]
        assert (
            configured_permission_mode(config, "main", owner_worktree=True, turn_mode="ask")
            == gateway
        )
    assert derived_worktree_mode("ask", "something-else") == "ask"  # unknown: no exemption


@pytest.mark.parametrize("turn_mode", ["ask", "auto", "bypass", None])
def test_the_turn_mode_never_changes_a_harness_in_the_live_workspace(
    turn_mode: str | None,
) -> None:
    """Not a worktree, not ``allowed_cwds``: ``[acp].permission_mode``, Bypass included."""
    config = AcpConfig()
    assert configured_permission_mode(config, "main", turn_mode=turn_mode) == "ask"
    assert effective_permission_mode(config, turn_mode=turn_mode) == "ask"
    assert (
        turn_permission_mode(config, saved="ask", owner_agent="main", turn_mode=turn_mode) == "ask"
    )


# ── Explicit [acp] settings win ──────────────────────────────────────────────


@pytest.mark.parametrize("turn_mode", ["ask", "auto", "bypass", None])
@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"owner_worktree_mode": "approve-all"}, "approve-all"),
        ({"owner_worktree_mode": "ask"}, "ask"),
        ({"owner_worktree_mode": "approve-reads"}, "approve-reads"),
        ({"agent_permission_modes": {"main": "approve-reads"}}, "approve-reads"),
        ({"agent_permission_modes": {"main": "approve-all"}}, "approve-all"),
        ({"permission_mode": "deny-all"}, "deny-all"),
        ({"permission_mode": "deny-all", "owner_worktree_mode": "approve-all"}, "deny-all"),
    ],
)
def test_an_explicit_acp_setting_wins_over_the_turn_mode(
    settings: dict[str, Any], expected: str, turn_mode: str | None
) -> None:
    config = AcpConfig(**settings)

    mode = configured_permission_mode(config, "main", owner_worktree=True, turn_mode=turn_mode)

    assert mode == expected


def test_a_config_without_the_field_keeps_the_gateway_wide_mode() -> None:
    """Not "unset": an object that has no such key never gets the worktree exemption."""
    bare = SimpleNamespace(permission_mode="ask", agent_permission_modes={})
    assert not follows_turn_mode(bare)  # type: ignore[arg-type]
    for turn_mode in ("ask", "auto", "bypass", None):
        assert (
            configured_permission_mode(bare, "main", owner_worktree=True, turn_mode=turn_mode)  # type: ignore[arg-type]
            == "ask"
        )


# ── Never looser than the row, the sender or a job's grant ───────────────────


def test_a_stricter_row_or_sender_still_bounds_the_turn() -> None:
    config = AcpConfig(agent_permission_modes={"reviewer": "approve-reads"})

    def turn(**kwargs: Any) -> str:
        return turn_permission_mode(
            config, owner_agent="main", owner_worktree=True, turn_mode="bypass", **kwargs
        )

    assert turn(saved="approve-all") == "approve-all"
    assert turn(saved="ask") == "ask"
    assert turn(saved="approve-all", sender_agent="reviewer") == "approve-reads"


def test_a_scheduled_jobs_grant_does_not_read_the_turn_mode() -> None:
    config = AcpConfig()
    for turn_mode in ("ask", "auto", "bypass", None):
        assert (
            turn_permission_mode(
                config,
                saved="approve-reads",
                owner_agent="main",
                job_mode="approve-reads",
                owner_worktree=True,
                turn_mode=turn_mode,
            )
            == "approve-reads"
        )


def test_a_spawn_cannot_ask_for_more_than_the_derived_mode() -> None:
    config = AcpConfig()
    with pytest.raises(AcpError) as refused:
        effective_permission_mode(config, "approve-all", owner_worktree=True, turn_mode="ask")
    assert refused.value.code == "ACP_PERMISSION_MODE_NOT_ALLOWED"
    assert "owner_worktree_mode" in str(refused.value)
    # A stricter one is always fine.
    assert (
        effective_permission_mode(config, "deny-all", owner_worktree=True, turn_mode="bypass")
        == "deny-all"
    )


# ── Derived, never persisted ─────────────────────────────────────────────────


def test_saving_the_config_does_not_write_a_worktree_mode(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[acp]\ndefault_agent = "codex"\n', encoding="utf-8")
    loaded = GatewayConfig.load_from_toml(path)
    assert loaded.acp.owner_worktree_mode is None

    # Read it under every mode, as turns would, then save.
    for turn_mode in ("ask", "auto", "bypass", None):
        configured_permission_mode(loaded.acp, "main", owner_worktree=True, turn_mode=turn_mode)
        effective_permission_mode(loaded.acp, owner_worktree=True, turn_mode=turn_mode)
    payload = prepare_persist_payload(loaded)

    assert payload["acp"]["default_agent"] == "codex"
    assert "owner_worktree_mode" not in payload["acp"]
    assert loaded.acp.owner_worktree_mode is None and loaded.acp.permission_mode == "ask"

    # And a second load of what was saved still follows the turn's mode.
    import tomli_w

    path.write_text(tomli_w.dumps(payload), encoding="utf-8")
    assert "owner_worktree_mode" not in tomllib.loads(path.read_text(encoding="utf-8"))["acp"]
    again = GatewayConfig.load_from_toml(path)
    assert follows_turn_mode(again.acp)
    assert (
        configured_permission_mode(again.acp, "main", owner_worktree=True, turn_mode="ask") == "ask"
    )


def test_an_explicit_worktree_mode_survives_a_save(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[acp]\nowner_worktree_mode = "approve-all"\n', encoding="utf-8")
    loaded = GatewayConfig.load_from_toml(path)

    payload = prepare_persist_payload(loaded)

    assert payload["acp"]["owner_worktree_mode"] == "approve-all"
    assert not follows_turn_mode(loaded.acp)


# ── The turn's mode is the calling turn's own, after its caps ────────────────


def _console(**overrides: Any) -> ToolContext:
    fields: dict[str, Any] = {
        "caller_kind": CallerKind.WEB,
        "interaction_mode": InteractionMode.INTERACTIVE,
        "agent_id": "main",
        "session_key": "",
    }
    fields.update(overrides)
    return ToolContext(**fields)


@pytest.mark.parametrize(
    ("elevated", "expected"),
    [("on", "ask"), ("bypass", "auto"), ("full", "bypass"), (None, None)],
)
def test_your_console_turn_gives_its_own_mode(elevated: str | None, expected: str | None) -> None:
    assert harness_turn_mode(_console(elevated=elevated)) == expected


def test_a_turn_you_did_not_start_gives_no_mode() -> None:
    cron = ToolContext(
        caller_kind=CallerKind.CRON,
        interaction_mode=InteractionMode.UNATTENDED,
        agent_id="main",
        session_key="",
        elevated="full",
    )
    channel = ToolContext(
        caller_kind=CallerKind.CHANNEL,
        interaction_mode=InteractionMode.UNATTENDED,
        agent_id="main",
        session_key="",
        elevated="bypass",
    )
    agent_connection = _console(elevated="full", agent_connection=True)
    unattended = _console(elevated="full", interaction_mode=InteractionMode.UNATTENDED)
    for ctx in (cron, channel, agent_connection, unattended, None, {"elevated": "full"}):
        assert harness_turn_mode(ctx) is None


def test_a_ceiling_lowers_the_mode_a_harness_follows() -> None:
    """A turn queued by lower-authority work carries its ceiling: never above it."""
    from agentos.tools.authority import authority_from_context

    root = _console(elevated="on")
    ceiling = authority_from_context(root)
    assert isinstance(ceiling, ToolAuthority) and ceiling.elevated == "on"
    child = _console(
        caller_kind=CallerKind.SUBAGENT,
        interaction_mode=InteractionMode.UNATTENDED,
        elevated="full",  # whatever it claims, the ceiling caps it
        authority_ceiling=ceiling,
    )

    assert harness_turn_mode(child) == "ask"
