"""Workspace bootstrap template seeding and one-way setup state."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

WORKSPACE_STATE_DIRNAME = ".agentos"
WORKSPACE_STATE_FILENAME = "workspace-state.json"
WORKSPACE_STATE_SCHEMA_VERSION = 1

CORE_BOOTSTRAP_TEMPLATE_FILENAMES = (
    "AGENTS.md",
    "SOUL.md",
    "TOOLS.md",
    "IDENTITY.md",
    "USER.md",
    "MEMORY.md",
    "HEARTBEAT.md",
)
ONE_SHOT_BOOTSTRAP_FILENAME = "BOOTSTRAP.md"

# The curated memory stores. They are not instructions: every entry in them is
# injected into the system prompt as something the agent remembers and counts
# against the store's char budget. They are created empty; what belongs in each
# is in the system prompt's memory guidance. (Older workspaces were seeded with
# instructional text here; ``agentos.memory.curated_template`` removes it.)
CURATED_MEMORY_FILENAMES = frozenset({"USER.md", "MEMORY.md"})


@dataclass(frozen=True)
class AgentWorkspaceBootstrapResult:
    """Result from ensuring an agent workspace exists and is initialized."""

    workspace_dir: Path
    state_path: Path
    bootstrap_path: Path
    created_files: tuple[str, ...]
    bootstrap_seeded: bool
    bootstrap_completed: bool


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _state_path(workspace_dir: Path) -> Path:
    return workspace_dir / WORKSPACE_STATE_DIRNAME / WORKSPACE_STATE_FILENAME


def _read_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": WORKSPACE_STATE_SCHEMA_VERSION}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema_version": WORKSPACE_STATE_SCHEMA_VERSION}
    if not isinstance(raw, dict):
        return {"schema_version": WORKSPACE_STATE_SCHEMA_VERSION}
    state = dict(raw)
    state["schema_version"] = WORKSPACE_STATE_SCHEMA_VERSION
    return state


def _write_state(path: Path, state: dict[str, Any]) -> None:
    payload = dict(state)
    payload["schema_version"] = WORKSPACE_STATE_SCHEMA_VERSION
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{datetime.now(UTC).timestamp()}")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _template_text(filename: str) -> str:
    if filename in CURATED_MEMORY_FILENAMES:
        return ""
    template = files("agentos.identity").joinpath("templates", "bootstrap", filename)
    return template.read_text(encoding="utf-8")


def _write_template_if_missing(workspace_dir: Path, filename: str) -> bool:
    target = workspace_dir / filename
    if target.exists():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_template_text(filename), encoding="utf-8")
    return True


def _has_workspace_user_indicators(workspace_dir: Path) -> bool:
    indicators = [
        *(workspace_dir / name for name in CORE_BOOTSTRAP_TEMPLATE_FILENAMES),
        workspace_dir / ONE_SHOT_BOOTSTRAP_FILENAME,
        workspace_dir / "MEMORY.md",
        workspace_dir / "memory",
        workspace_dir / ".git",
    ]
    return any(path.exists() for path in indicators)


#: Root-level names the agent keeps in its workspace, as ``.git/info/exclude`` patterns.
GIT_EXCLUDE_PATTERNS = (
    *(f"/{name}" for name in CORE_BOOTSTRAP_TEMPLATE_FILENAMES),
    f"/{ONE_SHOT_BOOTSTRAP_FILENAME}",
    "/memory/",
    f"/{WORKSPACE_STATE_DIRNAME}/",
)
_GIT_EXCLUDE_HEADER = (
    "# AgentOS agent files: kept out of `git status`, `git add -A` and `git clean`.\n"
    "# A file your repository already tracks is not affected by its line.\n"
)


def _same_path(first: Path, second: Path) -> bool:
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def _inside(path: Path, root: Path) -> bool:
    real, base = os.path.realpath(path), os.path.realpath(root)
    try:
        return os.path.normcase(os.path.commonpath([real, base])) == os.path.normcase(base)
    except ValueError:
        return False


def _git_common_dir(workspace: Path) -> Path | None:
    """The git dir holding ``info/exclude`` when *workspace* is the top of a checkout.

    Everything inside the workspace may have been written by a confined turn,
    so nothing there is followed on its word. ``.git`` is a real directory, or
    the ``gitdir:`` file of a linked worktree whose admin dir names this
    workspace back (``<git dir>/gitdir``, which only ``git worktree add`` in the
    repository itself writes); its ``info/exclude`` lives in the common dir. A
    symlinked ``.git``, a pointer with no back-reference (a submodule's
    included) and a git dir inside the workspace that points out of it give
    ``None``.
    """
    dot_git = workspace / ".git"
    try:
        if dot_git.is_symlink():
            return None
        if dot_git.is_dir():
            return dot_git
        if not dot_git.is_file():
            return None
        first = dot_git.read_text(encoding="utf-8").splitlines()[0]
        if not first.startswith("gitdir:"):
            return None
        git_dir = Path(first[len("gitdir:") :].strip())
        if not git_dir.is_absolute():
            git_dir = workspace / git_dir
        back = git_dir / "gitdir"
        if back.is_symlink() or not back.is_file():
            return None
        named = Path(back.read_text(encoding="utf-8").strip())
        if not named.is_absolute() or not _same_path(named, dot_git):
            return None
        common = git_dir / "commondir"
        if common.is_file():
            target = Path(common.read_text(encoding="utf-8").strip())
            common_dir = target if target.is_absolute() else git_dir / target
        else:
            common_dir = git_dir
        if _inside(git_dir, workspace) and not _inside(common_dir, workspace):
            # A git dir inside the workspace proves nothing about a path outside it.
            return None
        return common_dir if common_dir.is_dir() else None
    except (OSError, IndexError, UnicodeDecodeError):
        return None


def _write_exclude(exclude: Path, content: bytes, *, existed: bool) -> None:
    """Replace *exclude* with *content* in one step (a link there is replaced, not followed)."""
    fd, temp = tempfile.mkstemp(dir=exclude.parent, prefix="exclude.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        if existed:
            shutil.copymode(exclude, temp)
        else:
            os.chmod(temp, 0o644)
        os.replace(temp, exclude)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def exclude_agent_files_from_git(workspace_dir: str | Path) -> tuple[str, ...]:
    """List the agent's own files in ``.git/info/exclude``; the patterns added.

    Only when the workspace is the top of a git checkout (your project is the
    agent's workspace). The agent's files are untracked there, so ``git add -A``
    would commit them and a later ``git reset --hard`` or ``git clean`` delete
    them. ``info/exclude`` is local to the checkout: nothing in the repository
    changes, and a file the repository tracks under one of these names is
    unaffected. Lines already present are left alone, so removing nothing here
    is how you opt a file back in: delete its line after tracking the file.

    The file written is ``info/exclude`` of the checkout's own git dir and no
    other: a symlinked ``info`` or ``exclude``, or a path that resolves outside
    that git dir, is left untouched (:func:`_git_common_dir`). The write is a
    temp file moved into place, with your lines kept byte for byte.
    """
    git_dir = _git_common_dir(Path(workspace_dir).expanduser())
    if git_dir is None:
        return ()
    info = git_dir / "info"
    exclude = info / "exclude"
    try:
        if info.is_symlink() or exclude.is_symlink():
            return ()
        if not _same_path(exclude, Path(os.path.realpath(git_dir)) / "info" / "exclude"):
            return ()
        existed = exclude.is_file()
        if exclude.exists() and not existed:
            return ()
        raw = exclude.read_bytes() if existed else b""
        existing = raw.decode("utf-8")
        if _GIT_EXCLUDE_HEADER.splitlines()[0] in existing:
            # Written before: what is missing now was removed on purpose.
            return ()
        present = {line.strip() for line in existing.splitlines()}
        missing = tuple(p for p in GIT_EXCLUDE_PATTERNS if p not in present)
        if not missing:
            return ()
        info.mkdir(exist_ok=True)
        if info.is_symlink():
            return ()
        prefix = raw if not raw or raw.endswith(b"\n") else raw + b"\n"
        added = (_GIT_EXCLUDE_HEADER + "\n".join(missing) + "\n").encode("utf-8")
        _write_exclude(exclude, prefix + added, existed=existed)
    except (OSError, UnicodeDecodeError):
        return ()
    return missing


def ensure_agent_workspace(
    workspace_dir: str | Path,
    *,
    seed_templates: bool = True,
    skip_bootstrap: bool = False,
) -> AgentWorkspaceBootstrapResult:
    """Create an agent workspace and seed bootstrap templates conservatively.

    Core templates are created only when missing. ``BOOTSTRAP.md`` is one-shot:
    it is created for fresh empty workspaces, and once removed after seeding the
    workspace is marked complete and the file is not recreated.
    """

    workspace = Path(workspace_dir).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)
    state_path = _state_path(workspace)
    bootstrap_path = workspace / ONE_SHOT_BOOTSTRAP_FILENAME

    if not seed_templates:
        return AgentWorkspaceBootstrapResult(
            workspace_dir=workspace,
            state_path=state_path,
            bootstrap_path=bootstrap_path,
            created_files=(),
            bootstrap_seeded=False,
            bootstrap_completed=False,
        )

    had_user_indicators = _has_workspace_user_indicators(workspace)
    created: list[str] = []
    for filename in CORE_BOOTSTRAP_TEMPLATE_FILENAMES:
        if _write_template_if_missing(workspace, filename):
            created.append(filename)

    memory_dir = workspace / "memory"
    if not memory_dir.exists():
        memory_dir.mkdir(parents=True)
        created.append("memory/")
    exclude_agent_files_from_git(workspace)

    state = _read_state(state_path)
    state["workspace_dir"] = str(workspace)
    dirty = not state_path.is_file()

    seeded_at = state.get("bootstrap_seeded_at")
    completed_at = state.get("bootstrap_completed_at")
    bootstrap_exists = bootstrap_path.exists()

    if isinstance(seeded_at, str) and not bootstrap_exists and not isinstance(completed_at, str):
        state["bootstrap_completed_at"] = _now_iso()
        dirty = True
    elif bootstrap_exists and not isinstance(seeded_at, str):
        state["bootstrap_seeded_at"] = _now_iso()
        dirty = True
    elif (
        not skip_bootstrap
        and not isinstance(seeded_at, str)
        and not isinstance(completed_at, str)
        and not bootstrap_exists
    ):
        if had_user_indicators:
            state["bootstrap_completed_at"] = _now_iso()
            dirty = True
        elif _write_template_if_missing(workspace, ONE_SHOT_BOOTSTRAP_FILENAME):
            created.append(ONE_SHOT_BOOTSTRAP_FILENAME)
            state["bootstrap_seeded_at"] = _now_iso()
            dirty = True
    elif skip_bootstrap and not isinstance(completed_at, str):
        state["bootstrap_completed_at"] = _now_iso()
        dirty = True

    if dirty:
        _write_state(state_path, state)

    return AgentWorkspaceBootstrapResult(
        workspace_dir=workspace,
        state_path=state_path,
        bootstrap_path=bootstrap_path,
        created_files=tuple(created),
        bootstrap_seeded=isinstance(state.get("bootstrap_seeded_at"), str),
        bootstrap_completed=isinstance(state.get("bootstrap_completed_at"), str),
    )
