"""Agent workspaces live beside the main workspace, and old installs are moved there."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from agentos.agents import scope
from agentos.agents import workspace_layout as layout
from agentos.agents.scope import (
    default_agent_workspace_dir,
    resolve_agent_workspace_dir,
    workspace_is_own_volume,
)
from agentos.agents.workspace_layout import migrate_agent_workspaces, plan_agent_workspace_moves
from agentos.gateway.config import AgentEntryConfig, GatewayConfig
from agentos.identity.bootstrap import ensure_agent_workspace

MANAGED = "<!-- Managed by the AgentOS desktop app (trading agent v31). Edits are overwritten. -->"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A main workspace with room beside it, as ``<home>/.agentos/workspace`` has."""
    workspace = tmp_path / "home" / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "AGENTS.md").write_text("main", encoding="utf-8")
    return workspace


def _config(root: Path, *agents: AgentEntryConfig) -> GatewayConfig:
    return GatewayConfig(workspace_dir=str(root), agents=list(agents))


def _old_workspace(root: Path, agent_id: str, **files: str) -> Path:
    """An agent workspace where an earlier release put it."""
    old = root / "agents" / agent_id
    old.mkdir(parents=True)
    for name, text in {"AGENTS.md": f"{agent_id} rules", **files}.items():
        target = old / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return old


# ---------------------------------------------------------------------------
# Where an agent's workspace is
# ---------------------------------------------------------------------------


def test_an_agent_workspace_is_beside_the_main_one(root: Path) -> None:
    config = _config(root, AgentEntryConfig(id="coder"))

    assert resolve_agent_workspace_dir("main", config) == root
    assert resolve_agent_workspace_dir("coder", config) == root.parent / "workspace-coder"
    # Not inside it: the main agent's checkpoints, searches and read roots
    # would otherwise cover every other agent's files.
    assert not resolve_agent_workspace_dir("coder", config).is_relative_to(root)


def test_a_configured_workspace_wins(root: Path, tmp_path: Path) -> None:
    own = tmp_path / "elsewhere"
    config = _config(root, AgentEntryConfig(id="coder", workspace=str(own)))

    assert resolve_agent_workspace_dir("coder", config) == own


def test_an_unmoved_workspace_is_still_found_where_it_was(root: Path) -> None:
    old = _old_workspace(root, "coder")

    assert default_agent_workspace_dir(root, "coder") == old
    # Once something is at the new path, that is the workspace.
    (root.parent / "workspace-coder").mkdir()
    assert default_agent_workspace_dir(root, "coder") == root.parent / "workspace-coder"


def test_a_workspace_that_is_its_own_volume_keeps_agents_inside(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A sibling of a mounted volume is on the parent's filesystem, off the volume.
    monkeypatch.setattr(scope, "workspace_is_own_volume", lambda _root: True)

    assert default_agent_workspace_dir(root, "coder") == root / "agents" / "coder"


def test_a_workspace_with_no_name_keeps_agents_inside() -> None:
    anchor = Path(Path.cwd().anchor)

    assert default_agent_workspace_dir(anchor, "coder") == anchor / "agents" / "coder"


def test_own_volume_compares_the_workspace_with_its_parent(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert workspace_is_own_volume(root) is False
    assert workspace_is_own_volume(root / "missing") is False

    real_stat = Path.stat

    def other_device(self: Path, **kwargs: object) -> os.stat_result:
        result = real_stat(self, **kwargs)  # type: ignore[arg-type]
        if self == root:
            return os.stat_result((*result[:2], result.st_dev + 1, *result[3:]))
        return result

    monkeypatch.setattr(Path, "stat", other_device)
    assert workspace_is_own_volume(root) is True


# ---------------------------------------------------------------------------
# Moving an earlier install
# ---------------------------------------------------------------------------


def test_migration_moves_an_agent_with_everything_in_it(root: Path) -> None:
    old = _old_workspace(
        root,
        "coder",
        **{"MEMORY.md": "likes tabs", "memory/2026-01-01.md": "note", "projects/app/main.py": "x"},
    )
    config = _config(root, AgentEntryConfig(id="coder"))
    new = root.parent / "workspace-coder"

    moves = migrate_agent_workspaces(config)

    assert [(m.agent_id, m.status) for m in moves] == [("coder", "moved")]
    assert (new / "MEMORY.md").read_text(encoding="utf-8") == "likes tabs"
    assert (new / "memory" / "2026-01-01.md").is_file()
    assert (new / "projects" / "app" / "main.py").is_file()
    assert resolve_agent_workspace_dir("coder", config) == new
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == "main"
    if moves[0].linked:
        # Paths written down before the move still open the same files.
        assert old.is_symlink()
        assert (old / "projects" / "app" / "main.py").read_text(encoding="utf-8") == "x"
    else:
        assert not old.exists()


def test_migration_is_done_once(root: Path) -> None:
    _old_workspace(root, "coder")
    config = _config(root, AgentEntryConfig(id="coder"))

    assert len(migrate_agent_workspaces(config)) == 1
    assert migrate_agent_workspaces(config) == []
    assert plan_agent_workspace_moves(config) == []


def test_migration_moves_the_desktop_managed_trading_agent(root: Path) -> None:
    # The desktop app creates ``trading`` with no workspace of its own and
    # rewrites its prompt files; USER.md, MEMORY.md and memory/ are the agent's.
    _old_workspace(
        root,
        "trading",
        **{
            "SOUL.md": f"{MANAGED}\nsoul",
            "AGENTS.md": f"{MANAGED}\nrules",
            "USER.md": "Trades majors only",
            "MEMORY.md": "Max 2% per position",
            "memory/desk.md": "notes",
        },
    )
    trading = AgentEntryConfig(
        id="trading",
        name="Trading desk",
        tools={"profile": "minimal", "allow": ["read_file", "web_search"]},
    )
    config = _config(root, trading)

    moves = migrate_agent_workspaces(config)

    new = root.parent / "workspace-trading"
    assert [(m.agent_id, m.status) for m in moves] == [("trading", "moved")]
    # Where the gateway now writes the files the app manages (agents.files.set)...
    assert resolve_agent_workspace_dir("trading", config) == new
    # ...is where what the agent learned already is.
    assert (new / "USER.md").read_text(encoding="utf-8") == "Trades majors only"
    assert (new / "MEMORY.md").read_text(encoding="utf-8") == "Max 2% per position"
    assert (new / "memory" / "desk.md").is_file()
    assert (new / "SOUL.md").read_text(encoding="utf-8").startswith(MANAGED)
    # Seeding the workspace afterwards keeps all of it.
    result = ensure_agent_workspace(new)
    assert "USER.md" not in result.created_files
    assert (new / "USER.md").read_text(encoding="utf-8") == "Trades majors only"


def test_migration_moves_a_disabled_agent_and_one_named_by_a_channel(root: Path) -> None:
    _old_workspace(root, "paused")
    (root / "agents" / "support").mkdir()  # no bootstrap file yet
    config = _config(root, AgentEntryConfig(id="paused", enabled=False))

    moves = migrate_agent_workspaces(config, agent_ids=["main", "support"])

    assert sorted(m.agent_id for m in moves if m.status == "moved") == ["paused", "support"]
    assert (root.parent / "workspace-support").is_dir()


def test_migration_moves_a_workspace_of_an_agent_no_longer_configured(root: Path) -> None:
    _old_workspace(root, "retired", **{"SOUL.md": "old soul"})

    moves = migrate_agent_workspaces(_config(root))

    assert [(m.agent_id, m.status) for m in moves] == [("retired", "moved")]
    assert (root.parent / "workspace-retired" / "SOUL.md").is_file()


def test_migration_leaves_what_is_not_an_agent_workspace(root: Path) -> None:
    plain = root / "agents" / "notes"
    plain.mkdir(parents=True)
    (plain / "ideas.md").write_text("mine", encoding="utf-8")
    main_named = _old_workspace(root, "main")
    odd = root / "agents" / "Not An Id"
    odd.mkdir()
    (odd / "AGENTS.md").write_text("x", encoding="utf-8")
    (root / "agents" / "README.md").write_text("a file", encoding="utf-8")

    assert migrate_agent_workspaces(_config(root)) == []
    assert (plain / "ideas.md").is_file()
    assert main_named.is_dir() and odd.is_dir()
    assert not any(p.name.startswith("workspace-") for p in root.parent.iterdir())


def test_migration_never_touches_a_workspace_the_config_names(root: Path) -> None:
    # A team created before this change names ``<workspace>/agents/<id>`` in
    # the config. That is the operator's setting; it stays where it says.
    old = _old_workspace(root, "writer")
    nested_owner = _old_workspace(root, "lead")
    inner = nested_owner / "desk"
    inner.mkdir()
    config = _config(
        root,
        AgentEntryConfig(id="writer", workspace=str(old)),
        AgentEntryConfig(id="lead"),
        AgentEntryConfig(id="desk", workspace=str(inner)),
    )

    assert migrate_agent_workspaces(config) == []
    assert resolve_agent_workspace_dir("writer", config) == old
    # ``lead`` holds another agent's configured workspace: moving it would move that too.
    assert nested_owner.is_dir() and not nested_owner.is_symlink()
    assert resolve_agent_workspace_dir("lead", config) == nested_owner


def test_a_leftover_folder_of_an_agent_configured_elsewhere_stays(
    root: Path, tmp_path: Path
) -> None:
    leftover = _old_workspace(root, "coder")
    config = _config(root, AgentEntryConfig(id="coder", workspace=str(tmp_path / "own")))

    assert migrate_agent_workspaces(config) == []
    assert leftover.is_dir() and not leftover.is_symlink()


def test_an_agent_sharing_the_main_workspace_does_not_stop_the_others(root: Path) -> None:
    _old_workspace(root, "coder")
    config = _config(
        root,
        AgentEntryConfig(id="twin", workspace=str(root)),
        AgentEntryConfig(id="coder"),
    )

    assert [(m.agent_id, m.status) for m in migrate_agent_workspaces(config)] == [
        ("coder", "moved")
    ]


def test_migration_keeps_both_when_the_destination_is_taken(root: Path) -> None:
    old = _old_workspace(root, "coder", **{"MEMORY.md": "old"})
    new = root.parent / "workspace-coder"
    new.mkdir()
    (new / "MEMORY.md").write_text("new", encoding="utf-8")
    config = _config(root, AgentEntryConfig(id="coder"))

    moves = migrate_agent_workspaces(config)

    assert [(m.status, m.reason) for m in moves] == [("skipped", "target_exists")]
    assert (old / "MEMORY.md").read_text(encoding="utf-8") == "old"
    assert (new / "MEMORY.md").read_text(encoding="utf-8") == "new"


def test_migration_replaces_an_empty_destination(root: Path) -> None:
    _old_workspace(root, "coder", **{"MEMORY.md": "old"})
    new = root.parent / "workspace-coder"
    new.mkdir()
    config = _config(root, AgentEntryConfig(id="coder"))

    assert [m.status for m in migrate_agent_workspaces(config)] == ["moved"]
    assert (new / "MEMORY.md").read_text(encoding="utf-8") == "old"


def test_a_move_that_fails_leaves_the_agent_in_use_where_it_was(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _old_workspace(root, "coder", **{"MEMORY.md": "old"})
    config = _config(root, AgentEntryConfig(id="coder"))

    def cross_device(_src: object, _dst: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(layout.os, "rename", cross_device)
    moves = migrate_agent_workspaces(config)

    assert [(m.status, m.reason) for m in moves] == [("skipped", "cross_device")]
    assert (old / "MEMORY.md").read_text(encoding="utf-8") == "old"
    assert not (root.parent / "workspace-coder").exists()
    assert resolve_agent_workspace_dir("coder", config) == old


def test_migration_does_nothing_for_a_workspace_that_is_its_own_volume(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _old_workspace(root, "coder")
    monkeypatch.setattr(layout, "workspace_is_own_volume", lambda _root: True)
    monkeypatch.setattr(scope, "workspace_is_own_volume", lambda _root: True)
    config = _config(root, AgentEntryConfig(id="coder"))

    assert migrate_agent_workspaces(config) == []
    assert resolve_agent_workspace_dir("coder", config) == old


def test_gateway_start_carries_the_agents_file_checkpoints(root: Path) -> None:
    from agentos.checkpoints.store import checkpoints_base, store_key
    from agentos.gateway.boot import _migrate_agent_workspace_layout

    old = _old_workspace(root, "coder")
    old_store = checkpoints_base() / store_key(old)
    (old_store / "git").mkdir(parents=True)
    (old_store / "git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    config = _config(root, AgentEntryConfig(id="coder"))

    _migrate_agent_workspace_layout(config)

    new_store = checkpoints_base() / store_key(root.parent / "workspace-coder")
    assert (new_store / "git" / "HEAD").is_file()
    assert not old_store.exists()


def test_a_failing_follow_up_does_not_undo_the_move(root: Path) -> None:
    _old_workspace(root, "coder", **{"MEMORY.md": "old"})
    config = _config(root, AgentEntryConfig(id="coder"))
    seen: list[tuple[Path, Path]] = []

    def broken(old_root: Path, new_root: Path) -> None:
        seen.append((old_root, new_root))
        raise RuntimeError("no store")

    moves = migrate_agent_workspaces(config, on_moved=broken)

    assert [m.status for m in moves] == ["moved"]
    new = root.parent / "workspace-coder"
    # The old path as it resolved before it became a link to the new one.
    assert seen == [(root.resolve() / "agents" / "coder", new.resolve())]
    assert (new / "MEMORY.md").read_text(encoding="utf-8") == "old"


def test_gateway_start_moves_before_it_seeds(root: Path) -> None:
    from agentos.gateway.boot import (
        _ensure_configured_agent_workspaces,
        _migrate_agent_workspace_layout,
    )

    _old_workspace(root, "coder", **{"USER.md": "kept"})
    config = _config(root, AgentEntryConfig(id="coder"))

    _migrate_agent_workspace_layout(config)
    _ensure_configured_agent_workspaces(config)

    new = root.parent / "workspace-coder"
    assert (new / "USER.md").read_text(encoding="utf-8") == "kept"
    assert (new / "AGENTS.md").read_text(encoding="utf-8") == "coder rules"
    assert (new / "SOUL.md").is_file()
