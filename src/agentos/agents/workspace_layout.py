"""Move default agent workspaces out of the main agent's workspace.

An agent that configures no ``workspace`` used to get
``<workspace>/agents/<id>``, a folder inside ``main``'s workspace. It now
gets ``<workspace>-<id>`` beside it (:func:`agentos.agents.scope.
default_agent_workspace_dir`). This module carries an existing install
across: at gateway start, each agent workspace still in the old place is
renamed to the new one, in one step, with everything in it.

What moves, and what does not:

* A directory under ``<workspace>/agents`` moves when it is a known agent's
  (an ``[[agents]]`` entry, a channel's agent) or holds an agent bootstrap
  file, which is how a workspace of an agent no longer in the config is
  told from a folder ``main`` happens to keep there.
* An agent with its own ``workspace`` in the config is the operator's
  choice and is never touched, even when that path is under
  ``<workspace>/agents`` (teams created before this change name it
  explicitly).
* A main workspace that is its own volume keeps the old layout.

A move is a rename, so it either happened or it did not. One that fails (a
different filesystem, a file held open) leaves the agent where it was, where
the resolver still finds it. When something is already at the destination
nothing is moved either, and the destination is the workspace in use; the
old directory is left for the operator to merge. The old
path becomes a link to the new one where the platform allows, so paths
written into transcripts, memory, scheduled jobs and harness sessions keep
working. The gateway carries the agent's file checkpoints along.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import structlog

from agentos.agents.scope import (
    _config_value,
    _field_value,
    default_workspace_dir,
    legacy_agent_workspace_dir,
    sibling_agent_workspace_dir,
    workspace_is_own_volume,
)
from agentos.session.keys import normalize_agent_id

log = structlog.get_logger(__name__)

MoveStatus = Literal["moved", "skipped"]


@dataclass(frozen=True)
class WorkspaceMove:
    """What happened to one agent workspace found in the old layout."""

    agent_id: str
    source: Path
    target: Path
    status: MoveStatus
    reason: str | None = None
    """Why it was skipped: ``target_exists``, ``cross_device`` or ``error``."""
    linked: bool = False
    """Whether the old path now links to the new one."""


def _agent_entries(config: object | None) -> list[object]:
    agents = getattr(config, "agents", None)
    if isinstance(agents, Mapping):
        return list(agents.values())
    if isinstance(agents, list | tuple):
        return list(agents)
    return []


def _resolved(path: Path) -> Path:
    try:
        return path.expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return path.expanduser()


def _explicit_workspaces(config: object | None) -> list[Path]:
    """Every ``workspace`` an agent entry names, enabled or not."""
    found: list[Path] = []
    for entry in _agent_entries(config):
        workspace = _field_value(entry, "workspace")
        if isinstance(workspace, str) and workspace.strip():
            found.append(_resolved(Path(workspace.strip())))
    return found


def _agents_with_own_workspace(config: object | None) -> set[str]:
    ids: set[str] = set()
    for entry in _agent_entries(config):
        workspace = _field_value(entry, "workspace")
        if isinstance(workspace, str) and workspace.strip():
            ids.add(normalize_agent_id(str(_field_value(entry, "id", ""))))
    return ids


def _known_agent_ids(config: object | None, extra: Iterable[str]) -> set[str]:
    ids = {
        normalize_agent_id(str(_field_value(entry, "id", ""))) for entry in _agent_entries(config)
    }
    ids.update(normalize_agent_id(agent_id) for agent_id in extra)
    ids.discard("main")
    return ids


def _holds_configured_workspace(path: Path, configured: Iterable[Path]) -> bool:
    """Whether *path* is, or contains, a workspace some agent names in the config."""
    return any(other == path or other.is_relative_to(path) for other in configured)


def _looks_like_agent_workspace(path: Path) -> bool:
    from agentos.identity.workspace import BOOTSTRAP_FILENAMES

    try:
        return any((path / name).is_file() for name in BOOTSTRAP_FILENAMES)
    except OSError:
        return False


def _is_empty_dir(path: Path) -> bool:
    try:
        return path.is_dir() and not path.is_symlink() and not any(path.iterdir())
    except OSError:
        return False


def _link_old_path(source: Path, target: Path) -> bool:
    try:
        os.symlink(target, source, target_is_directory=True)
    except (OSError, NotImplementedError):
        return False
    return True


MovedHook = Callable[[Path, Path], None]
"""Called with the resolved old and new workspace paths once a move is done."""


def _run_moved_hook(on_moved: MovedHook | None, source: Path, target: Path) -> None:
    if on_moved is None:
        return
    try:
        on_moved(source, target)
    except Exception as exc:  # noqa: BLE001 - what follows the move never undoes it
        log.warning(
            "agent_workspace_layout.moved_hook_failed",
            source=str(source),
            target=str(target),
            error=str(exc),
        )


def _move_one(
    agent_id: str, source: Path, target: Path, on_moved: MovedHook | None = None
) -> WorkspaceMove:
    if os.path.lexists(target):
        if not _is_empty_dir(target):
            return WorkspaceMove(agent_id, source, target, "skipped", "target_exists")
        try:
            target.rmdir()
        except OSError:
            return WorkspaceMove(agent_id, source, target, "skipped", "target_exists")
    # State keyed by the workspace path (file checkpoints) needs the path as
    # it resolved before the rename, and before the old path becomes a link.
    resolved_source = _resolved(source)
    try:
        os.rename(source, target)
    except OSError as exc:
        reason = "cross_device" if exc.errno == errno.EXDEV else "error"
        log.warning(
            "agent_workspace_layout.not_moved",
            agent_id=agent_id,
            source=str(source),
            target=str(target),
            reason=reason,
            error=str(exc),
        )
        return WorkspaceMove(agent_id, source, target, "skipped", reason)
    _run_moved_hook(on_moved, resolved_source, _resolved(target))
    linked = _link_old_path(source, target)
    return WorkspaceMove(agent_id, source, target, "moved", linked=linked)


def plan_agent_workspace_moves(
    config: object | None,
    *,
    agent_ids: Iterable[str] = (),
) -> list[tuple[str, Path, Path]]:
    """``(agent_id, old, new)`` for each agent workspace still in the old layout.

    Reads the filesystem and changes nothing.
    """
    workspace = _config_value(config, "workspace_dir")
    root = (Path(workspace) if workspace else default_workspace_dir()).expanduser()
    if workspace_is_own_volume(root):
        return []
    legacy_parent = legacy_agent_workspace_dir(root, "x").parent
    try:
        if legacy_parent.is_symlink() or not legacy_parent.is_dir():
            return []
        children = sorted(legacy_parent.iterdir(), key=lambda p: p.name)
    except OSError:
        return []

    explicit = _explicit_workspaces(config)
    elsewhere = _agents_with_own_workspace(config)
    known = _known_agent_ids(config, agent_ids)
    moves: list[tuple[str, Path, Path]] = []
    for child in children:
        name = child.name
        try:
            if child.is_symlink() or not child.is_dir():
                continue
        except OSError:
            continue
        if name == "main" or normalize_agent_id(name) != name:
            continue
        if name in elsewhere:
            # That agent's workspace is the one its entry names, not this folder.
            continue
        if name not in known and not _looks_like_agent_workspace(child):
            continue
        if _holds_configured_workspace(_resolved(child), explicit):
            continue
        target = sibling_agent_workspace_dir(root, name)
        if target is None:
            continue
        moves.append((name, child, target))
    return moves


def migrate_agent_workspaces(
    config: object | None,
    *,
    agent_ids: Iterable[str] = (),
    on_moved: MovedHook | None = None,
) -> list[WorkspaceMove]:
    """Move every default agent workspace out of the main workspace.

    Safe to call on every start: an install already in the new layout has
    nothing to move. Never raises; a workspace that cannot be moved is
    reported as skipped and stays in use where it is. *on_moved* lets the
    caller carry state it keys by workspace path (the gateway re-keys the
    agent's file checkpoints); it runs before the old path is linked.
    """
    results: list[WorkspaceMove] = []
    try:
        planned = plan_agent_workspace_moves(config, agent_ids=agent_ids)
    except Exception as exc:  # noqa: BLE001 - a layout probe must not stop the gateway
        log.warning("agent_workspace_layout.plan_failed", error=str(exc))
        return results
    for agent_id, source, target in planned:
        try:
            move = _move_one(agent_id, source, target, on_moved)
        except Exception as exc:  # noqa: BLE001 - same: report and carry on
            log.warning(
                "agent_workspace_layout.not_moved",
                agent_id=agent_id,
                source=str(source),
                target=str(target),
                reason="error",
                error=str(exc),
            )
            move = WorkspaceMove(agent_id, source, target, "skipped", "error")
        results.append(move)
        if move.status == "moved":
            log.info(
                "agent_workspace_layout.moved",
                agent_id=agent_id,
                source=str(source),
                target=str(target),
                linked=move.linked,
            )
        elif move.reason == "target_exists":
            log.warning(
                "agent_workspace_layout.not_moved",
                agent_id=agent_id,
                source=str(source),
                target=str(target),
                reason=move.reason,
            )
    return results


__all__ = [
    "WorkspaceMove",
    "migrate_agent_workspaces",
    "plan_agent_workspace_moves",
]
