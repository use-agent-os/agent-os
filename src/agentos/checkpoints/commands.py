"""``/rollback`` and ``agentos checkpoints``: shared lookup and plain-text rendering."""

from __future__ import annotations

import shlex
import time
from dataclasses import dataclass
from datetime import datetime

from agentos.checkpoints.store import (
    Checkpoint,
    CheckpointError,
    CheckpointPolicy,
    CheckpointStore,
    RestoreResult,
    list_checkpoints,
)

USAGE = (
    "Usage: /rollback [list] | /rollback diff <n> [path] | "
    "/rollback <n> [path] --yes   (n = number or id from the list)"
)


@dataclass(frozen=True)
class RollbackReply:
    text: str
    ok: bool = True


def describe_age(created: float, *, now: float | None = None) -> str:
    seconds = max(0, int((time.time() if now is None else now) - created))
    if seconds < 90:
        return f"{seconds}s ago"
    if seconds < 90 * 60:
        return f"{seconds // 60}m ago"
    if seconds < 36 * 3600:
        return f"{seconds // 3600}h ago"
    return datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M")


def describe(checkpoint: Checkpoint, *, now: float | None = None) -> str:
    """One line: ``abc12345  turn 3  write_file  src/a.py  (2m ago)``."""
    what = ", ".join(checkpoint.files[:3])
    if checkpoint.files_total > 3:
        what += f" +{checkpoint.files_total - 3} more"
    what = what or checkpoint.detail
    parts = [checkpoint.short, f"turn {checkpoint.turn}", checkpoint.tool]
    if what:
        parts.append(what)
    return "  ".join(parts) + f"  ({describe_age(checkpoint.created, now=now)})"


def resolve_checkpoint(
    token: str,
    rows: list[tuple[CheckpointStore, Checkpoint]],
) -> tuple[CheckpointStore, Checkpoint]:
    """Find a checkpoint by 1-based list number or by commit/id prefix."""
    token = token.strip()
    if token.isdigit() and 1 <= int(token) <= len(rows):
        return rows[int(token) - 1]
    # A short id is hex, so it can be all digits (about 1 in 40): an
    # out-of-range number still gets its chance as a commit/id prefix.
    if len(token) >= 4:
        hits = [r for r in rows if r[1].commit.startswith(token) or r[1].id.startswith(token)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise CheckpointError(f"{token!r} matches {len(hits)} checkpoints; use more characters")
    if token.isdigit():
        raise CheckpointError(f"no checkpoint #{int(token)}; there are {len(rows)}")
    raise CheckpointError(f"no checkpoint {token!r}")


def render_list(rows: list[tuple[CheckpointStore, Checkpoint]], *, with_root: bool = False) -> str:
    if not rows:
        return (
            "No checkpoints yet. One is taken before the first file-changing tool call of a turn."
        )
    now = time.time()
    lines = ["Checkpoints (newest first):"]
    for number, (store, checkpoint) in enumerate(rows, start=1):
        suffix = f"  [{store.root}]" if with_root else ""
        lines.append(f"{number:>3}. {describe(checkpoint, now=now)}{suffix}")
    return "\n".join(lines)


def render_restore(result: RestoreResult) -> str:
    total = len(result.restored) + len(result.deleted)
    if total == 0:
        return (
            f"Workspace already matches checkpoint {result.checkpoint.short}; nothing to restore."
        )
    lines = [
        f"Restored checkpoint {result.checkpoint.short}: {len(result.restored)} file(s) "
        f"written back, {len(result.deleted)} removed."
    ]
    if result.undo is not None:
        lines.append(
            f"Undo with: /rollback {result.undo.short} --yes (it holds the previous state)."
        )
    return "\n".join(lines)


def run_rollback(
    args: str,
    *,
    session_key: str,
    policy: CheckpointPolicy | None = None,
) -> RollbackReply:
    """Execute the text form of ``/rollback`` for one session."""
    try:
        words = shlex.split(args)
    except ValueError:
        words = args.split()
    assume_yes = any(w in {"--yes", "-y"} for w in words)
    words = [w for w in words if w not in {"--yes", "-y"}]
    try:
        rows = list_checkpoints(session=session_key, policy=policy)
        if not words or words[0] == "list":
            return RollbackReply(render_list(rows))
        if words[0] == "diff":
            if len(words) < 2:
                return RollbackReply(USAGE, ok=False)
            store, checkpoint = resolve_checkpoint(words[1], rows)
            text = store.diff(checkpoint, words[2] if len(words) > 2 else None)
            return RollbackReply(text.strip() or "No changes since this checkpoint.")
        store, checkpoint = resolve_checkpoint(words[0], rows)
        path = words[1] if len(words) > 1 else None
        if not assume_yes:
            changes = store.diff(checkpoint, path, max_chars=2_000, stat_only=True).strip()
            head = f"Rolling back to {describe(checkpoint)} would change:\n"
            again = " ".join(["/rollback", *words[:2], "--yes"])
            tail = f"\nRe-run with --yes to apply: {again}"
            return RollbackReply(head + (changes or "(nothing: workspace already matches)") + tail)
        return RollbackReply(render_restore(store.restore(checkpoint, path)))
    except CheckpointError as exc:
        return RollbackReply(f"Checkpoint error: {exc}", ok=False)
