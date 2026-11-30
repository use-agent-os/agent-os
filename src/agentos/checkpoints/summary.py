"""What a session changed in its workspaces: line counts, file list and diffs.

The baseline of a workspace is the session's *oldest* checkpoint there; the
other end is the workspace as it is now (staged into the shadow index, never
into the user's own git). The result is net, not cumulative, and includes any
edit made to that workspace after the baseline, by whoever made it.

Staging a big workspace is the expensive part, so a computed summary is kept
for :data:`CACHE_TTL_SECONDS` and dropped early when the session takes a new
checkpoint there (``refresh`` skips the cache). Per-file diffs are taken
between the same two trees as the summary they belong to, so the list and the
diff a client shows next to it always agree.

Blocking (git subprocesses): callers on the event loop use ``asyncio.to_thread``.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from agentos.checkpoints.store import (
    Checkpoint,
    CheckpointError,
    CheckpointPolicy,
    CheckpointStore,
    FileChange,
    git_available,
    list_checkpoints,
    store_key,
)

CACHE_TTL_SECONDS = 10.0
_CACHE_MAX_ENTRIES = 64

DEFAULT_FILE_LIMIT = 200
MAX_FILE_LIMIT = 1000
DEFAULT_DIFF_BYTES = 256 * 1024
MAX_DIFF_BYTES = 1024 * 1024


@dataclass(frozen=True)
class RootChanges:
    """One workspace's changes from the session's first checkpoint to now."""

    store: CheckpointStore
    baseline: Checkpoint
    newest: Checkpoint
    now_tree: str
    files: tuple[FileChange, ...]
    computed_at: float  # wall clock, seconds

    @property
    def added(self) -> int:
        return sum(f.added or 0 for f in self.files)

    @property
    def removed(self) -> int:
        return sum(f.removed or 0 for f in self.files)


@dataclass
class SessionChanges:
    """Every workspace a session checkpointed, or why there is nothing to show."""

    session: str
    reason: str | None = None  # "disabled" | "git_missing" | "no_checkpoints" | "error"
    message: str | None = None
    roots: list[RootChanges] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)  # (root, message)

    @property
    def available(self) -> bool:
        return self.reason is None


@dataclass
class _Entry:
    value: RootChanges
    expires: float  # monotonic


_cache: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
_cache_guard = threading.Lock()
_compute_locks: dict[tuple[str, str], threading.Lock] = {}


def clear_cache() -> None:
    """Forget every cached summary (tests)."""
    with _cache_guard:
        _cache.clear()
        _compute_locks.clear()


def _cached(key: tuple[str, str], baseline: Checkpoint, newest: Checkpoint) -> RootChanges | None:
    with _cache_guard:
        entry = _cache.get(key)
        if entry is None:
            return None
        hit = entry.value
        if (
            time.monotonic() >= entry.expires
            or hit.baseline.id != baseline.id
            or hit.newest.id != newest.id
        ):
            _cache.pop(key, None)
            return None
        _cache.move_to_end(key)
        return hit


def _remember(key: tuple[str, str], value: RootChanges) -> None:
    with _cache_guard:
        _cache[key] = _Entry(value, time.monotonic() + CACHE_TTL_SECONDS)
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_MAX_ENTRIES:
            evicted, _ = _cache.popitem(last=False)
            _compute_locks.pop(evicted, None)


def _compute_lock(key: tuple[str, str]) -> threading.Lock:
    with _cache_guard:
        return _compute_locks.setdefault(key, threading.Lock())


def _root_changes(
    store: CheckpointStore,
    session: str,
    baseline: Checkpoint,
    newest: Checkpoint,
    *,
    refresh: bool,
) -> RootChanges:
    key = (store.key, session)
    if not refresh and (hit := _cached(key, baseline, newest)) is not None:
        return hit
    # Concurrent callers for the same workspace wait for one computation and
    # then read its result instead of each staging the workspace again.
    with _compute_lock(key):
        if not refresh and (hit := _cached(key, baseline, newest)) is not None:
            return hit
        now_tree = store.current_tree()
        files = store.changes(baseline.tree, now_tree)
        value = RootChanges(
            store=store,
            baseline=baseline,
            newest=newest,
            now_tree=now_tree,
            files=files,
            computed_at=time.time(),
        )
        _remember(key, value)
        return value


def session_changes(
    session: str,
    policy: CheckpointPolicy | None = None,
    *,
    refresh: bool = False,
    base: Path | None = None,
) -> SessionChanges:
    """Changes of *session* across its workspaces, baseline = its oldest checkpoint."""
    policy = policy or CheckpointPolicy()
    result = SessionChanges(session=session)
    if not policy.enabled:
        result.reason = "disabled"
        return result
    rows = list_checkpoints(session=session, policy=policy, base=base)
    if not rows:
        result.reason = "no_checkpoints" if git_available() else "git_missing"
        return result
    # Newest first: the first row of a store is its newest, the last its oldest.
    by_store: dict[str, list[tuple[CheckpointStore, Checkpoint]]] = {}
    for row in rows:
        by_store.setdefault(row[0].key, []).append(row)
    for group in by_store.values():
        store, newest = group[0]
        baseline = group[-1][1]
        try:
            result.roots.append(_root_changes(store, session, baseline, newest, refresh=refresh))
        except CheckpointError as exc:
            result.errors.append((str(store.root), str(exc)))
    if not result.roots:
        result.reason = "error"
        result.message = "; ".join(message for _, message in result.errors)
    result.roots.sort(key=lambda r: r.baseline.created)
    return result


# -- payloads -----------------------------------------------------------------------


def _ms(seconds: float) -> int:
    return int(seconds * 1000)


def _checkpoint_ref(checkpoint: Checkpoint) -> dict[str, Any]:
    return {"id": checkpoint.id, "commit": checkpoint.short, "created_at": _ms(checkpoint.created)}


def _file_payload(change: FileChange, root: str) -> dict[str, Any]:
    return {
        "path": change.path,
        "old_path": change.old_path,
        "status": change.status,
        "added": change.added,
        "removed": change.removed,
        "binary": change.binary,
        "root": root,
    }


def summary_payload(changes: SessionChanges, *, file_limit: int = DEFAULT_FILE_LIMIT) -> dict:
    """The ``checkpoints.summary`` answer. Unavailable answers keep every key."""
    files: list[dict[str, Any]] = []
    roots: list[dict[str, Any]] = []
    total_files = 0
    for root in changes.roots:
        root_path = str(root.store.root)
        total_files += len(root.files)
        roots.append(
            {
                "root": root_path,
                "baseline": _checkpoint_ref(root.baseline),
                "latest": _checkpoint_ref(root.newest),
                "added": root.added,
                "removed": root.removed,
                "files_changed": len(root.files),
                "computed_at": _ms(root.computed_at),
            }
        )
        for change in root.files:
            if len(files) < file_limit:
                files.append(_file_payload(change, root_path))
    first = changes.roots[0] if changes.roots else None
    payload: dict[str, Any] = {
        "key": changes.session,
        "available": changes.available,
        "reason": changes.reason,
        "added": sum(r.added for r in changes.roots),
        "removed": sum(r.removed for r in changes.roots),
        "files_changed": total_files,
        "binary_files": sum(1 for r in changes.roots for f in r.files if f.binary),
        "files": files,
        "files_truncated": total_files > len(files),
        "baseline": _checkpoint_ref(first.baseline) if first is not None else None,
        "roots": roots,
        "computed_at": min((_ms(r.computed_at) for r in changes.roots), default=None),
    }
    if changes.message:
        payload["message"] = changes.message
    if changes.errors:
        payload["errors"] = [{"root": root, "message": msg} for root, msg in changes.errors]
    return payload


# -- diffs --------------------------------------------------------------------------


class UnknownPathError(CheckpointError):
    """The path is not in the session's change list (or is ambiguous)."""


def normalize_rel_path(path: str) -> str:
    """A workspace-relative path in git's ``/`` form; refuses absolute and ``..`` paths."""
    text = path.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    pure = PurePosixPath(text)
    if (
        not text
        or text.startswith("/")
        or (len(text) > 1 and text[1] == ":")  # a Windows drive: C:/...
        or any(part == ".." for part in pure.parts)
    ):
        raise ValueError("params.path must be a path relative to the workspace")
    return str(pure)


def _pick_root(changes: SessionChanges, root: str | None) -> list[RootChanges]:
    if root is None:
        return changes.roots
    wanted = store_key(Path(root).expanduser())
    return [r for r in changes.roots if r.store.key == wanted]


def session_diff(
    changes: SessionChanges,
    path: str | None,
    *,
    root: str | None = None,
    max_bytes: int = DEFAULT_DIFF_BYTES,
) -> dict[str, Any]:
    """The ``checkpoints.diff`` answer for one file, or for the whole summary."""
    payload: dict[str, Any] = {
        "key": changes.session,
        "available": changes.available,
        "reason": changes.reason,
        "path": None,
        "old_path": None,
        "root": None,
        "status": None,
        "binary": False,
        "text": "",
        "truncated": False,
    }
    if not changes.available:
        return payload
    candidates = _pick_root(changes, root)
    if root is not None and not candidates:
        raise UnknownPathError(f"the session has no checkpoints in {root}")
    if path is None:
        parts: list[str] = []
        budget = max_bytes
        truncated = False
        for item in candidates:
            if budget <= 0:
                truncated = True
                break
            text, cut = item.store.patch(item.baseline.tree, item.now_tree, max_bytes=budget)
            parts.append(text)
            budget -= len(text.encode("utf-8"))
            truncated = truncated or cut
        payload.update(
            root=str(candidates[0].store.root) if len(candidates) == 1 else None,
            text="".join(parts),
            truncated=truncated,
        )
        return payload
    rel = normalize_rel_path(path)
    hits = [
        (item, change)
        for item in candidates
        for change in item.files
        if rel in (change.path, change.old_path)
    ]
    if not hits:
        raise UnknownPathError(f"{rel} is not among the session's changed files")
    if len(hits) > 1:
        raise UnknownPathError(f"{rel} changed in several workspaces; pass root")
    item, change = hits[0]
    paths = [change.path] + ([change.old_path] if change.old_path else [])
    text, truncated = item.store.patch(
        item.baseline.tree, item.now_tree, paths, max_bytes=max_bytes
    )
    payload.update(
        path=change.path,
        old_path=change.old_path,
        root=str(item.store.root),
        status=change.status,
        binary=change.binary,
        text=text,
        truncated=truncated,
    )
    return payload


__all__ = [
    "CACHE_TTL_SECONDS",
    "DEFAULT_DIFF_BYTES",
    "DEFAULT_FILE_LIMIT",
    "MAX_DIFF_BYTES",
    "MAX_FILE_LIMIT",
    "RootChanges",
    "SessionChanges",
    "UnknownPathError",
    "clear_cache",
    "normalize_rel_path",
    "session_changes",
    "session_diff",
    "summary_payload",
]
