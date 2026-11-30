"""What a session changed in its workspaces: line counts, file list and diffs.

The baseline of a workspace is the session's *oldest* checkpoint there; the
other end is the workspace as it is now (staged into the shadow index, never
into the user's own git). The result is net, not cumulative, and includes any
edit made to that workspace after the baseline, by whoever made it.

Staging a big workspace is the expensive part. The staged tree is shared by
every session that checkpointed the workspace and kept for
:data:`CACHE_TTL_SECONDS`, unless one of them checkpointed after it was
staged; a session's computed summary is kept as long, and dropped early when
the session takes a new checkpoint there. ``refresh`` skips both caches, but
re-stages a workspace at most once per :data:`REFRESH_MIN_SECONDS`. Per-file
diffs are taken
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
#: A ``refresh`` re-stages a workspace staged longer ago than this, no sooner.
REFRESH_MIN_SECONDS = 2.0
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

    @property
    def partial(self) -> bool:
        """Some workspaces answered and some failed (see ``errors``)."""
        return bool(self.roots) and bool(self.errors)

    def root_labels(self) -> dict[str, str]:
        """A short, unique name per workspace (store key -> label), no host path.

        The workspace directory's name; when two share it, their parent's
        name is prefixed, then a number is appended.
        """
        labels: dict[str, str] = {}
        taken: set[str] = set()
        names = [Path(r.store.root).name or str(r.store.root) for r in self.roots]
        for root, name in zip(self.roots, names, strict=True):
            label = name
            if names.count(name) > 1:
                label = f"{Path(root.store.root).parent.name}/{name}".lstrip("/")
            base, n = label, 2
            while label in taken:
                label, n = f"{base} ({n})", n + 1
            taken.add(label)
            labels[root.store.key] = label
        return labels


@dataclass
class _Entry:
    value: RootChanges
    expires: float  # monotonic


@dataclass
class _Tree:
    tree: str
    staged: float  # monotonic
    staged_wall: float  # wall clock, comparable with a checkpoint's ``created``


_cache: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
_trees: OrderedDict[str, _Tree] = OrderedDict()  # store key -> staged workspace tree
_cache_guard = threading.Lock()
_compute_locks: dict[tuple[str, str], threading.Lock] = {}
_stage_locks: dict[str, threading.Lock] = {}


def clear_cache() -> None:
    """Forget every cached summary and staged tree (tests)."""
    with _cache_guard:
        _cache.clear()
        _trees.clear()
        _compute_locks.clear()
        _stage_locks.clear()


def _cached(key: tuple[str, str], baseline: Checkpoint, newest: Checkpoint) -> RootChanges | None:
    with _cache_guard:
        entry = _cache.get(key)
        if entry is None:
            return None
        hit = entry.value
        shared = _trees.get(key[0])
        if (
            time.monotonic() >= entry.expires
            or hit.baseline.id != baseline.id
            or hit.newest.id != newest.id
            # Another session staged the workspace since: follow the newer tree.
            or (shared is not None and shared.tree != hit.now_tree)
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


def _fresh_tree(store_key: str, newest: Checkpoint, *, max_age: float) -> str | None:
    with _cache_guard:
        held = _trees.get(store_key)
        if held is None:
            return None
        # A checkpoint taken after the tree was staged means the workspace
        # changed since: stage it again.
        if time.monotonic() - held.staged >= max_age or held.staged_wall < newest.created:
            return None
        _trees.move_to_end(store_key)
        return held.tree


def _workspace_tree(
    store: CheckpointStore, newest: Checkpoint, *, refresh: bool, restage: bool
) -> str:
    """The workspace's current tree, staged at most once for every session reading it."""
    max_age = 0.0 if restage else REFRESH_MIN_SECONDS if refresh else CACHE_TTL_SECONDS
    if (tree := _fresh_tree(store.key, newest, max_age=max_age)) is not None:
        return tree
    with _cache_guard:
        lock = _stage_locks.setdefault(store.key, threading.Lock())
    with lock:
        if not restage and (tree := _fresh_tree(store.key, newest, max_age=max_age)) is not None:
            return tree
        staged_wall = time.time()
        tree = store.current_tree()
        with _cache_guard:
            _trees[store.key] = _Tree(tree, time.monotonic(), staged_wall)
            _trees.move_to_end(store.key)
            while len(_trees) > _CACHE_MAX_ENTRIES:
                evicted, _ = _trees.popitem(last=False)
                _stage_locks.pop(evicted, None)
        return tree


def _root_changes(
    store: CheckpointStore,
    session: str,
    baseline: Checkpoint,
    newest: Checkpoint,
    *,
    refresh: bool,
    restage: bool = False,
) -> RootChanges:
    key = (store.key, session)
    if not (refresh or restage) and (hit := _cached(key, baseline, newest)) is not None:
        return hit
    # Concurrent callers for the same workspace wait for one computation and
    # then read its result instead of each staging the workspace again.
    with _compute_lock(key):
        if not (refresh or restage) and (hit := _cached(key, baseline, newest)) is not None:
            return hit
        now_tree = _workspace_tree(store, newest, refresh=refresh, restage=restage)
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
    restage: bool = False,
    base: Path | None = None,
) -> SessionChanges:
    """Changes of *session* across its workspaces, baseline = its oldest checkpoint.

    ``refresh`` skips the caches (a workspace is still staged at most once per
    :data:`REFRESH_MIN_SECONDS`); ``restage`` always stages again, for a
    cached tree that has been pruned away.
    """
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
            result.roots.append(
                _root_changes(store, session, baseline, newest, refresh=refresh, restage=restage)
            )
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


def safe_path(path: str) -> tuple[str, bool]:
    """``(text, lossy)``: *path* as valid UTF-8 text for a client.

    A file name that is not UTF-8 decodes to lone surrogates, which a strict
    JSON reader rejects: those bytes become U+FFFD and ``lossy`` is true.
    """
    try:
        path.encode("utf-8")
        return path, False
    except UnicodeEncodeError:
        try:
            raw = path.encode("utf-8", "surrogateescape")
        except UnicodeEncodeError:
            raw = path.encode("utf-8", "replace")
        return raw.decode("utf-8", "replace"), True


def _file_payload(change: FileChange, root: str, label: str, multi_root: bool) -> dict[str, Any]:
    path, lossy = safe_path(change.path)
    old_path, old_lossy = safe_path(change.old_path) if change.old_path else (None, False)
    return {
        "path": path,
        "old_path": old_path,
        "status": change.status,
        "added": change.added,
        "removed": change.removed,
        "binary": change.binary,
        "root": root,
        "root_label": label,
        "display_path": f"{label}/{path}" if multi_root else path,
        "lossy_path": lossy or old_lossy,
    }


def summary_payload(changes: SessionChanges, *, file_limit: int = DEFAULT_FILE_LIMIT) -> dict:
    """The ``checkpoints.summary`` answer. Unavailable answers keep every key."""
    files: list[dict[str, Any]] = []
    roots: list[dict[str, Any]] = []
    total_files = 0
    labels = changes.root_labels()
    multi_root = len(changes.roots) > 1
    for root in changes.roots:
        root_path = str(root.store.root)
        label = labels[root.store.key]
        total_files += len(root.files)
        roots.append(
            {
                "root": root_path,
                "label": label,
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
                files.append(_file_payload(change, root_path, label, multi_root))
    first = changes.roots[0] if changes.roots else None
    payload: dict[str, Any] = {
        "key": changes.session,
        "available": changes.available,
        "reason": changes.reason,
        "partial": changes.partial,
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
    text = path.replace("\\", "/")  # not stripped: " a.txt" is a valid name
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


def _matches(rel: str, change: FileChange) -> bool:
    names = {change.path, safe_path(change.path)[0]}
    if change.old_path:
        names |= {change.old_path, safe_path(change.old_path)[0]}
    return rel in names


def root_separator(label: str) -> str:
    """The line that opens one workspace's part of a whole multi-workspace diff."""
    return f"# workspace: {label}\n"


def session_diff(
    changes: SessionChanges,
    path: str | None,
    *,
    root: str | None = None,
    max_bytes: int = DEFAULT_DIFF_BYTES,
) -> dict[str, Any]:
    """The ``checkpoints.diff`` answer for one file, or for the whole summary.

    A whole diff over several workspaces opens each one's part with
    :func:`root_separator`, and stops at the first part the cap cuts.
    ``total_bytes`` is the size the uncut text would have, or ``None`` when
    that is not known (counting stopped, or later workspaces were not read).
    """
    payload: dict[str, Any] = {
        "key": changes.session,
        "available": changes.available,
        "reason": changes.reason,
        "path": None,
        "old_path": None,
        "root": None,
        "root_label": None,
        "status": None,
        "binary": False,
        "text": "",
        "truncated": False,
        "total_bytes": 0,
    }
    if not changes.available:
        return payload
    labels = changes.root_labels()
    candidates = _pick_root(changes, root)
    if root is not None and not candidates:
        raise UnknownPathError(f"the session has no checkpoints in {root}")
    if path is None:
        parts: list[str] = []
        budget = max_bytes
        truncated = False
        total: int | None = 0
        separate = len(candidates) > 1
        for index, item in enumerate(candidates):
            head = root_separator(labels[item.store.key]) if separate else ""
            head_size = len(head.encode("utf-8"))
            if budget < head_size:
                truncated, total = True, None
                break
            text, cut, size = item.store.patch(
                item.baseline.tree, item.now_tree, max_bytes=budget - head_size
            )
            parts.append(head + text)
            budget -= head_size + len(text.encode("utf-8"))
            total = None if total is None or size is None else total + head_size + size
            if cut:
                truncated = True
                if index < len(candidates) - 1:
                    total = None  # the workspaces after this one were not read
                break
        single = candidates[0] if len(candidates) == 1 else None
        payload.update(
            root=str(single.store.root) if single is not None else None,
            root_label=labels[single.store.key] if single is not None else None,
            text="".join(parts),
            truncated=truncated,
            total_bytes=total,
        )
        return payload
    rel = normalize_rel_path(path)
    hits = [(item, change) for item in candidates for change in item.files if _matches(rel, change)]
    if not hits:
        raise UnknownPathError(f"{rel} is not among the session's changed files")
    if len(hits) > 1:
        raise UnknownPathError(f"{rel} changed in several workspaces; pass root")
    item, change = hits[0]
    paths = [change.path] + ([change.old_path] if change.old_path else [])
    text, truncated, total = item.store.patch(
        item.baseline.tree, item.now_tree, paths, max_bytes=max_bytes
    )
    payload.update(
        path=safe_path(change.path)[0],
        old_path=safe_path(change.old_path)[0] if change.old_path else None,
        root=str(item.store.root),
        root_label=labels[item.store.key],
        status=change.status,
        binary=change.binary,
        text=text,
        truncated=truncated,
        total_bytes=total,
    )
    return payload


__all__ = [
    "CACHE_TTL_SECONDS",
    "DEFAULT_DIFF_BYTES",
    "DEFAULT_FILE_LIMIT",
    "MAX_DIFF_BYTES",
    "MAX_FILE_LIMIT",
    "REFRESH_MIN_SECONDS",
    "RootChanges",
    "SessionChanges",
    "UnknownPathError",
    "clear_cache",
    "normalize_rel_path",
    "root_separator",
    "safe_path",
    "session_changes",
    "session_diff",
    "summary_payload",
]
