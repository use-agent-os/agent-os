"""Bundled agent role templates and the team preset built from them.

A role is a small directory of workspace files shipped as package data under
``role_templates/<role>/``: an ``AGENTS.md`` operating contract (the one file
spawned sessions are sure to load), the ``SOUL.md`` / ``IDENTITY.md`` the
workspace bootstrap reads, and ``role.toml`` metadata. Seeding a role never
overwrites a file that already exists.
"""

from __future__ import annotations

import os
import re
import stat
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from agentos.gateway.config import AgentEntryConfig, AgentSubagentDefaults
from agentos.identity.bootstrap import (
    CORE_BOOTSTRAP_TEMPLATE_FILENAMES,
    ONE_SHOT_BOOTSTRAP_FILENAME,
    WORKSPACE_STATE_DIRNAME,
    ensure_agent_workspace,
)
from agentos.session.keys import normalize_agent_id

COORDINATOR_ROLE = "coordinator"
SPECIALIST_ROLES: tuple[str, ...] = ("researcher", "writer", "reviewer")
ROLE_NAMES: tuple[str, ...] = (COORDINATOR_ROLE, *SPECIALIST_ROLES)

#: Workspace files a role seeds, in write order.
ROLE_FILE_NAMES: tuple[str, ...] = ("AGENTS.md", "SOUL.md", "IDENTITY.md")

TEAM_PRESET = "team"

_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

#: Windows device names: a directory called one of these cannot be created there.
_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


class UnknownRoleError(ValueError):
    """Raised for a role name the package does not bundle."""


class UnsafeWorkspaceError(ValueError):
    """Raised when a role cannot be written into a workspace safely."""


@dataclass(frozen=True)
class RoleTemplate:
    """One bundled role: metadata plus the workspace files it seeds."""

    name: str
    title: str
    emoji: str
    description: str
    files: dict[str, str]


@dataclass(frozen=True)
class RoleApplication:
    """What seeding a role into a workspace did."""

    workspace: Path
    written: tuple[str, ...]
    kept: tuple[str, ...]
    created: tuple[str, ...] = ()
    """Every path (relative to the workspace) this call created, role files included."""
    created_root: Path | None = None
    """The topmost directory this call created, when the workspace did not exist."""


@dataclass(frozen=True)
class TeamMember:
    """One planned member of the team preset."""

    role: str
    agent_id: str
    workspace: Path


def role_names() -> tuple[str, ...]:
    return ROLE_NAMES


def load_role(name: str) -> RoleTemplate:
    """Read the bundled role *name*; unknown names list the valid ones."""
    key = str(name or "").strip().lower()
    if key not in ROLE_NAMES:
        raise UnknownRoleError(f"Unknown role {name!r}. Valid roles: {', '.join(ROLE_NAMES)}")
    root = files("agentos.agents").joinpath("role_templates", key)
    meta = tomllib.loads(root.joinpath("role.toml").read_text(encoding="utf-8"))
    return RoleTemplate(
        name=key,
        title=str(meta.get("title") or key),
        emoji=str(meta.get("emoji") or ""),
        description=str(meta.get("description") or ""),
        files={
            filename: root.joinpath(filename).read_text(encoding="utf-8")
            for filename in ROLE_FILE_NAMES
        },
    )


def _write_new_file(path: Path, text: str) -> bool:
    """Create *path* with *text*; ``False`` when anything already sits there.

    ``O_EXCL`` refuses an existing file and a dangling symlink alike, and
    ``O_NOFOLLOW`` a symlink planted between the check and the open, so the
    write can only ever create a regular file at exactly *path*.
    """
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)  # Windows: no CRLF translation
    )
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        return False
    try:
        data = memoryview(text.encode("utf-8"))
        while data:
            data = data[os.write(fd, data) :]
    finally:
        os.close(fd)
    return True


def check_workspace(workspace: str | Path) -> Path:
    """The workspace path, refusing a symlinked leaf or an unfinished bootstrap."""
    target = Path(workspace).expanduser()
    try:
        info = target.lstat()
    except FileNotFoundError:
        return target
    if stat.S_ISLNK(info.st_mode):
        raise UnsafeWorkspaceError(f"Workspace {target} is a symlink; refusing to write into it")
    if not stat.S_ISDIR(info.st_mode):
        raise UnsafeWorkspaceError(f"Workspace {target} exists and is not a directory")
    # The workspace bootstrap that follows writes missing stock files by path,
    # which would follow a symlink planted at one of those names out of here.
    for name in (*CORE_BOOTSTRAP_TEMPLATE_FILENAMES, "memory", WORKSPACE_STATE_DIRNAME):
        if (target / name).is_symlink():
            raise UnsafeWorkspaceError(f"{target / name} is a symlink; not writing through it")
    if (target / ONE_SHOT_BOOTSTRAP_FILENAME).exists():
        raise UnsafeWorkspaceError(
            f"Workspace {target} has an unfinished {ONE_SHOT_BOOTSTRAP_FILENAME}; finish or "
            "remove it before applying a role"
        )
    return target


def _snapshot(workspace: Path) -> set[str]:
    """Relative names in the workspace root and the two directories bootstrap fills."""
    names: set[str] = set()
    for sub in ("", "memory", WORKSPACE_STATE_DIRNAME):
        directory = workspace / sub
        if directory.is_symlink() or not directory.is_dir():
            continue
        if sub:
            names.add(sub)
        with os.scandir(directory) as entries:
            names.update(f"{sub}/{entry.name}" if sub else entry.name for entry in entries)
    return names


def apply_role(workspace: str | Path, role: str | RoleTemplate) -> RoleApplication:
    """Seed *role* into *workspace*, never overwriting an existing file.

    Role files are written first, so the stock templates the workspace
    bootstrap adds afterwards only fill in what the role does not carry.
    A workspace holding an unfinished ``BOOTSTRAP.md`` is refused.
    """
    template = load_role(role) if isinstance(role, str) else role
    target = check_workspace(workspace)
    created_root: Path | None = None
    if not target.exists():
        created_root = next(p for p in (target, *target.parents) if p.parent.exists())
    target.mkdir(parents=True, exist_ok=True)
    resolved = target.resolve()
    before = _snapshot(resolved)
    written: list[str] = []
    kept: list[str] = []
    try:
        for filename, text in template.files.items():
            if Path(filename).name != filename:
                raise UnsafeWorkspaceError(f"Role file {filename!r} escapes the workspace")
            (written if _write_new_file(resolved / filename, text) else kept).append(filename)
        ensure_agent_workspace(resolved, skip_bootstrap=True)
    except BaseException:
        _remove_created(resolved, _snapshot(resolved) - before, created_root)
        raise
    return RoleApplication(
        workspace=resolved,
        written=tuple(written),
        kept=tuple(kept),
        created=tuple(sorted(_snapshot(resolved) - before)),
        created_root=created_root.resolve() if created_root is not None else None,
    )


def _remove_created(workspace: Path, created: set[str], created_root: Path | None) -> None:
    for rel in sorted(created, key=len, reverse=True):
        path = workspace / rel
        try:
            if path.is_dir() and not path.is_symlink():
                path.rmdir()
            else:
                path.unlink()
        except OSError:
            pass
    if created_root is not None:
        # Only directories this call created, innermost first, and only if empty.
        current = workspace
        while True:
            try:
                current.rmdir()
            except OSError:
                break
            if current == created_root.resolve() or current.parent == current:
                break
            current = current.parent


def rollback_role(application: RoleApplication) -> None:
    """Undo :func:`apply_role`: remove what it created, and nothing else."""
    _remove_created(application.workspace, set(application.created), application.created_root)


def validate_team_id(agent_id: str) -> str:
    """A normalized agent id that is safe to use as a directory name."""
    raw = str(agent_id or "").strip()
    normalized = normalize_agent_id(raw)
    if normalized == "main" or raw.lower() != normalized or not _ID_PATTERN.match(normalized):
        raise ValueError(
            f"Invalid agent id {agent_id!r}: use lowercase letters, digits, '-' and '_' "
            "(and not 'main')"
        )
    if normalized.split(".")[0] in _RESERVED_NAMES:
        raise ValueError(f"Invalid agent id {agent_id!r}: {normalized!r} is a reserved device name")
    return normalized


def team_ids(prefix: str | None = None, coordinator: str | None = None) -> dict[str, str]:
    """Role -> agent id for the team preset.

    Specialists are named after their role, with ``<prefix>-`` in front when a
    prefix is given; the coordinator likewise unless *coordinator* names it.
    """
    stem = validate_team_id(prefix) if prefix else None

    def _id(role: str) -> str:
        return validate_team_id(f"{stem}-{role}" if stem else role)

    ids = {role: _id(role) for role in ROLE_NAMES}
    if coordinator:
        ids[COORDINATOR_ROLE] = validate_team_id(coordinator)
    if len(set(ids.values())) != len(ids):
        raise ValueError(f"Team agent ids must be distinct, got: {', '.join(ids.values())}")
    return ids


def plan_team(
    ids: dict[str, str],
    *,
    workspace_root: str | Path,
) -> list[TeamMember]:
    """Workspace per team member under *workspace_root*, checked to stay inside it."""
    root = Path(workspace_root).expanduser()
    root_resolved = root.resolve()
    members: list[TeamMember] = []
    for role in ROLE_NAMES:
        workspace = root / ids[role]
        try:
            workspace.resolve().relative_to(root_resolved)
        except ValueError as exc:
            raise UnsafeWorkspaceError(
                f"Workspace for {ids[role]!r} resolves outside {root}"
            ) from exc
        members.append(TeamMember(role=role, agent_id=ids[role], workspace=workspace))
    return members


def team_entries(members: list[TeamMember]) -> list[AgentEntryConfig]:
    """Config entries for *members*: the coordinator delegates, specialists do not."""
    specialists = [m.agent_id for m in members if m.role != COORDINATOR_ROLE]
    entries: list[AgentEntryConfig] = []
    for member in members:
        template = load_role(member.role)
        is_coordinator = member.role == COORDINATOR_ROLE
        entries.append(
            AgentEntryConfig(
                id=member.agent_id,
                name=template.title,
                description=template.description,
                workspace=str(member.workspace),
                subagents=AgentSubagentDefaults(
                    allow_agents=list(specialists) if is_coordinator else [],
                    delegation_mode="prefer" if is_coordinator else None,
                ),
                created_via="template",
                created_by=TEAM_PRESET,
            )
        )
    return entries
