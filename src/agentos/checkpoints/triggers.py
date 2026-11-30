"""Which tool calls change the workspace, and where.

A call is *mutating* when it is a file-writing tool, or a shell command that
matches one of the destructive patterns below. The classifier is deliberately
generous: a false positive costs one cheap snapshot (skipped when nothing
changed), a false negative costs a lost rollback point.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FILE_TOOLS = frozenset({"write_file", "edit_file"})
PATCH_TOOLS = frozenset({"apply_patch"})
SHELL_TOOLS = frozenset({"exec_command", "background_process"})
MUTATING_TOOLS = FILE_TOOLS | PATCH_TOOLS | SHELL_TOOLS

_PATCH_PATH_RE = re.compile(
    r"^\*\*\* (?:Add File|Update File|Delete File|Move to):\s*(.+?)\s*$", re.M
)

_GIT_MUTATING = (
    "checkout",
    "switch",
    "reset",
    "clean",
    "restore",
    "stash",
    "rebase",
    "merge",
    "apply",
    "am",
    "revert",
    "cherry-pick",
    "pull",
    "rm",
    "mv",
)
_DESTRUCTIVE_COMMANDS = re.compile(
    r"""(?ix)
    (?:^|[\s;&|(`{])                      # start of a command word
    (?:
        sudo\s+ |                         # a prefix, the next word is what counts
        env\s+ |
        command\s+ |
        xargs\s+(?:-\S+\s+)*
    )?
    (?:
        rm | rmdir | unlink | mv | shred | truncate | tee | rsync | patch |
        dd\s[^;&|]*\bof=\S* |
        cp\s+(?:[^;&|]*\s)?(?:-[a-zA-Z]*f[a-zA-Z]*|--force)\S* |
        sed\s+(?:[^;&|]*\s)?(?:-[a-zA-Z]*i[a-zA-Z]*|--in-place)\S* |
        perl\s+(?:[^;&|]*\s)?-[a-zA-Z]*i\S* |
        find\s[^;&|]*-delete\b |
        git\s+(?:-[Cc]\s+\S+\s+|-\S+\s+)*(?:__GIT__)\b |
        remove-item | move-item | set-content | out-file | clear-content | rename-item |
        del | erase | rd | ren | move
    )
    (?=$|[\s;&|)`}])
    """.replace("__GIT__", "|".join(_GIT_MUTATING))
)
_QUOTED = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*\"""")
# ``>`` / ``>>`` / ``2>`` onto a real target; ``>&2``, ``2>&1`` and ``>/dev/null`` do not count.
_REDIRECT = re.compile(r"(?<![<>&\\])[0-9]*>>?(?![&>])\s*(?!/dev/null\b|NUL\b|\$null\b)\S", re.I)


def is_destructive_command(command: str) -> bool:
    """Whether a shell command line looks like it modifies files."""
    text = command or ""
    if _DESTRUCTIVE_COMMANDS.search(text):
        return True
    return _REDIRECT.search(_QUOTED.sub('""', text)) is not None


@dataclass(frozen=True)
class MutationTarget:
    """Where a mutating call will land."""

    root: Path
    files: tuple[str, ...] = ()
    detail: str = ""


def _inside(root: Path, candidate: Path) -> str | None:
    """Return *candidate* relative to *root* (posix style), ``None`` when outside."""
    try:
        resolved = candidate.expanduser().resolve(strict=False)
        rel = os.path.relpath(resolved, root)
    except (OSError, ValueError):
        return None
    if rel == os.curdir or rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return None
    if os.path.isabs(rel):
        return None
    return rel.replace(os.sep, "/")


def mutation_target(
    tool_name: str, arguments: dict[str, Any], workspace: str | Path | None
) -> MutationTarget | None:
    """Classify one tool call; ``None`` when it does not touch the workspace."""
    if tool_name not in MUTATING_TOOLS or not workspace:
        return None
    root = Path(workspace).expanduser().resolve(strict=False)
    if tool_name in FILE_TOOLS:
        raw = arguments.get("path")
        if not isinstance(raw, str) or not raw.strip():
            return None
        path = Path(raw).expanduser()
        rel = _inside(root, path if path.is_absolute() else root / path)
        return None if rel is None else MutationTarget(root, (rel,))
    if tool_name in PATCH_TOOLS:
        patch = arguments.get("patch")
        if not isinstance(patch, str):
            return None
        rels: list[str] = []
        for raw in _PATCH_PATH_RE.findall(patch):
            path = Path(raw).expanduser()
            rel = _inside(root, path if path.is_absolute() else root / path)
            if rel is not None and rel not in rels:
                rels.append(rel)
        return MutationTarget(root, tuple(rels)) if rels else None
    command = arguments.get("command")
    if not isinstance(command, str) or not is_destructive_command(command):
        return None
    workdir = arguments.get("workdir")
    if isinstance(workdir, str) and workdir.strip():
        path = Path(workdir).expanduser()
        base = path if path.is_absolute() else root / path
        if base.resolve(strict=False) != root and _inside(root, base) is None:
            return None
    return MutationTarget(root, (), command)
