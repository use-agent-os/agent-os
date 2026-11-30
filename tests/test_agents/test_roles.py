"""Bundled role templates: content contracts, seeding and write safety."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agentos.agents import roles
from agentos.identity.parser import parse_identity


@pytest.mark.parametrize("role", roles.ROLE_NAMES)
def test_every_role_loads_with_its_files_and_metadata(role: str) -> None:
    template = roles.load_role(role)
    assert template.name == role
    assert set(template.files) == {"AGENTS.md", "SOUL.md", "IDENTITY.md"}
    assert template.title and template.emoji and template.description
    identity = parse_identity(template.files["IDENTITY.md"])
    assert identity.name == template.title
    assert identity.emoji == template.emoji


@pytest.mark.parametrize("role", roles.ROLE_NAMES)
def test_every_contract_requires_human_approval_for_external_effects(role: str) -> None:
    contract = roles.load_role(role).files["AGENTS.md"].lower()
    assert "human approval" in contract or "human approval" in contract.replace("\n", " ")
    for effect in ("send", "publi", "purchase", "delet", "production"):
        assert effect in contract, f"{role} contract never mentions {effect!r}"


@pytest.mark.parametrize("role", roles.SPECIALIST_ROLES)
def test_specialists_do_not_delegate_and_report_to_the_coordinator(role: str) -> None:
    contract = roles.load_role(role).files["AGENTS.md"].lower()
    assert "do not delegate" in contract
    assert "coordinator" in contract
    assert "do not contact the human directly" in contract


def test_coordinator_contract_keeps_the_human_contact_and_checks_artifacts() -> None:
    contract = " ".join(roles.load_role("coordinator").files["AGENTS.md"].lower().split())
    assert "point of contact" in contract
    assert "bounded" in contract
    assert "check what comes back" in contract
    assert "one coherent result" in contract


def test_unknown_role_lists_the_valid_ones() -> None:
    with pytest.raises(roles.UnknownRoleError) as info:
        roles.load_role("wizard")
    for name in roles.ROLE_NAMES:
        assert name in str(info.value)


def test_apply_role_seeds_files_and_fills_the_rest_of_the_workspace(tmp_path: Path) -> None:
    result = roles.apply_role(tmp_path / "ws", "researcher")
    ws = tmp_path / "ws"
    assert set(result.written) == {"AGENTS.md", "SOUL.md", "IDENTITY.md"}
    assert result.kept == ()
    assert "researcher" in (ws / "AGENTS.md").read_text(encoding="utf-8").lower()
    for stock in ("TOOLS.md", "USER.md", "MEMORY.md", "HEARTBEAT.md"):
        assert (ws / stock).is_file()
    assert not (ws / "BOOTSTRAP.md").exists()


def test_apply_role_never_overwrites_existing_files(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "AGENTS.md").write_text("my own rules", encoding="utf-8")
    result = roles.apply_role(ws, "writer")
    assert (ws / "AGENTS.md").read_text(encoding="utf-8") == "my own rules"
    assert result.kept == ("AGENTS.md",)
    assert set(result.written) == {"SOUL.md", "IDENTITY.md"}


def test_apply_role_twice_changes_nothing_the_second_time(tmp_path: Path) -> None:
    roles.apply_role(tmp_path / "ws", "reviewer")
    (tmp_path / "ws" / "SOUL.md").write_text("edited", encoding="utf-8")
    again = roles.apply_role(tmp_path / "ws", "reviewer")
    assert again.written == ()
    assert (tmp_path / "ws" / "SOUL.md").read_text(encoding="utf-8") == "edited"


def test_apply_role_refuses_an_unfinished_bootstrap(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "BOOTSTRAP.md").write_text("first run", encoding="utf-8")
    with pytest.raises(roles.UnsafeWorkspaceError, match="BOOTSTRAP.md"):
        roles.apply_role(ws, "writer")
    assert not (ws / "AGENTS.md").exists()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_apply_role_does_not_write_through_a_symlink_out_of_the_workspace(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("precious", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "AGENTS.md").symlink_to(outside)
    with pytest.raises(roles.UnsafeWorkspaceError, match="symlink"):
        roles.apply_role(ws, "writer")
    assert outside.read_text(encoding="utf-8") == "precious"
    assert not (ws / "SOUL.md").exists()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_dangling_symlink_at_a_role_file_is_not_followed(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    victim = tmp_path / "victim.txt"
    (ws / "SOUL.md").symlink_to(victim)
    with pytest.raises(roles.UnsafeWorkspaceError):
        roles.apply_role(ws, "writer")
    assert not victim.exists()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_workspace_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(roles.UnsafeWorkspaceError, match="symlink"):
        roles.apply_role(link, "writer")
    assert list(real.iterdir()) == []


def test_rollback_removes_only_what_the_application_created(tmp_path: Path) -> None:
    ws = tmp_path / "deep" / "ws"
    application = roles.apply_role(ws, "writer")
    roles.rollback_role(application)
    assert not (tmp_path / "deep").exists()

    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "notes.txt").write_text("mine", encoding="utf-8")
    application = roles.apply_role(keep, "writer")
    roles.rollback_role(application)
    assert [p.name for p in keep.iterdir()] == ["notes.txt"]


@pytest.mark.parametrize("bad", ["../evil", "a/b", "a\\b", "..", ".hidden", "Has Space", "main"])
def test_prefixes_that_could_escape_or_collide_are_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        roles.team_ids(prefix=bad)
    with pytest.raises(ValueError):
        roles.validate_team_id(bad)


def test_team_ids_with_prefix_and_coordinator_override() -> None:
    assert roles.team_ids("editorial") == {
        "coordinator": "editorial-coordinator",
        "researcher": "editorial-researcher",
        "writer": "editorial-writer",
        "reviewer": "editorial-reviewer",
    }
    assert roles.team_ids(coordinator="chief")["coordinator"] == "chief"
    with pytest.raises(ValueError, match="distinct"):
        roles.team_ids(coordinator="writer")


def test_team_entries_wire_the_delegation_edges(tmp_path: Path) -> None:
    members = roles.plan_team(roles.team_ids("t"), workspace_root=tmp_path)
    by_id = {e.id: e for e in roles.team_entries(members)}
    coordinator = by_id["t-coordinator"]
    assert coordinator.subagents is not None
    assert coordinator.subagents.allow_agents == ["t-researcher", "t-writer", "t-reviewer"]
    assert coordinator.subagents.delegation_mode == "prefer"
    for sid in ("t-researcher", "t-writer", "t-reviewer"):
        entry = by_id[sid]
        assert entry.subagents is not None
        assert entry.subagents.allow_agents == []
        assert entry.subagents.delegation_mode is None
    assert {e.created_via for e in by_id.values()} == {"template"}
    assert {e.created_by for e in by_id.values()} == {"team"}
    assert all(Path(e.workspace or "").parent == tmp_path for e in by_id.values())
