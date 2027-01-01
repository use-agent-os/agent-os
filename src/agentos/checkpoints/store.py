"""Shadow-git checkpoint store.

Every workspace gets its own git directory under ``<state>/checkpoints/<key>/git``
whose work tree is the workspace itself, so a snapshot never touches the user's
own ``.git`` (or any file in the workspace). A checkpoint is one commit pointed
at by ``refs/checkpoints/<id>``; its subject line carries the metadata as JSON,
so the store has no second index to keep in step with git.

Everything here is blocking (subprocess + file system) -- callers on the event
loop go through :func:`asyncio.to_thread`. Errors surface as
:class:`CheckpointError`; the engine hook logs them and lets the tool call run.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from agentos.paths import state_dir

log = structlog.get_logger(__name__)

REF_PREFIX = "refs/checkpoints/"
_GITLINK_MODE = "160000"
_SCHEMA = 1
_MAX_FILES_IN_METADATA = 20
_MAX_PATH_CHARS = 200
_MAX_DETAIL_CHARS = 160
_COOLDOWN_SECONDS = 60.0
_TOO_BIG_COOLDOWN_SECONDS = 300.0
_PRUNE_INTERVAL_SECONDS = 3600.0
#: How far past its cap a capped diff is still counted for ``total_bytes``.
_PATCH_COUNT_CEILING = 16 * 1024 * 1024

#: Directory names git is told to ignore on top of the workspace's own
#: ``.gitignore``: dependency and build trees nobody wants to roll back.
DEFAULT_EXCLUDE_DIRS: tuple[str, ...] = (
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".tox",
    ".gradle",
    ".next",
    ".cache",
    "target",
    "dist",
    "build",
)


class CheckpointError(Exception):
    """A checkpoint operation failed; the message is safe to show to the user."""


class WorkspaceTooLargeError(CheckpointError):
    """The workspace exceeds the configured file-count or byte caps."""


@dataclass(frozen=True)
class CheckpointPolicy:
    """Operator knobs for checkpointing (``[checkpoints]`` in config)."""

    enabled: bool = True
    max_files: int = 20_000
    max_total_bytes: int = 512 * 1024 * 1024
    max_file_bytes: int = 10 * 1024 * 1024
    retention_days: float = 14.0
    max_per_workspace: int = 100
    timeout_seconds: float = 20.0


@dataclass(frozen=True)
class Checkpoint:
    """One snapshot of a workspace."""

    id: str
    commit: str
    tree: str
    root: str
    session: str
    turn: int
    tool: str
    created: float
    reason: str = "pre-tool"
    detail: str = ""
    files: tuple[str, ...] = ()
    files_total: int = 0
    store_key: str = ""
    #: Digest of the paths this snapshot left out (see ``CheckpointStore._left_out``).
    left_out: str = ""

    @property
    def short(self) -> str:
        return self.commit[:8]

    def to_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "commit": self.short,
            "root": self.root,
            "session": self.session,
            "turn": self.turn,
            "tool": self.tool,
            "reason": self.reason,
            "detail": self.detail,
            "files": list(self.files),
            "filesTotal": self.files_total,
            "created": self.created,
        }


@dataclass(frozen=True)
class RestoreResult:
    """What a restore did, and the checkpoint that undoes it."""

    checkpoint: Checkpoint
    undo: Checkpoint | None
    restored: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()


@dataclass(frozen=True)
class FileChange:
    """One file that differs between two snapshot trees (paths use ``/``)."""

    path: str
    status: str  # "added" | "modified" | "deleted" | "renamed"
    old_path: str | None = None
    added: int | None = None  # None for a binary file
    removed: int | None = None
    binary: bool = False


_STATUS_NAMES = {"A": "added", "D": "deleted", "M": "modified", "T": "modified", "R": "renamed"}


@dataclass
class _Candidates:
    files: list[str] = field(default_factory=list)
    oversize: list[str] = field(default_factory=list)
    #: Folders that are git repositories of their own.
    nested: list[str] = field(default_factory=list)
    total_bytes: int = 0


def checkpoints_base() -> Path:
    """Directory holding every workspace's shadow store."""
    return state_dir("checkpoints")


def store_key(root: Path) -> str:
    """Stable, filesystem-safe key for a workspace path (case-folded on Windows)."""
    normal = os.path.normcase(str(root.resolve()))
    return hashlib.sha256(normal.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def move_store(old_root: Path, new_root: Path) -> bool:
    """Re-key a workspace's shadow store after the workspace itself was moved.

    The key is derived from the workspace path, so a renamed workspace would
    start an empty history. *old_root* no longer exists; it is the path as it
    resolved before the move. Nothing happens when there is no store for it,
    or one already exists for *new_root*.
    """
    base = checkpoints_base()
    old = base / store_key(old_root)
    new = base / store_key(new_root)
    if not old.is_dir() or os.path.lexists(new):
        return False
    os.rename(old, new)
    return True


_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()
_cooldowns: dict[str, tuple[float, str]] = {}
_last_prune: dict[str, float] = {}


def _lock_for(key: str) -> threading.RLock:
    with _locks_guard:
        return _locks.setdefault(key, threading.RLock())


def git_available() -> bool:
    return shutil.which("git") is not None


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "LC_ALL": "C",
        }
    )
    return env


def _subprocess_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))}
    return {}


def _rmtree(path: Path) -> None:
    """Remove *path*; git marks its object files read-only, which blocks deletion on Windows."""

    def _force(func: Any, target: str, _exc: Any) -> None:
        with contextlib.suppress(OSError):
            os.chmod(target, stat.S_IWRITE)
            func(target)

    shutil.rmtree(path, onexc=_force)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class CheckpointStore:
    """The shadow repository of one workspace."""

    def __init__(
        self,
        root: Path | str,
        policy: CheckpointPolicy | None = None,
        *,
        base: Path | None = None,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.policy = policy or CheckpointPolicy()
        self.key = store_key(self.root)
        self.dir = (base if base is not None else checkpoints_base()) / self.key
        self.git_dir = self.dir / "git"

    # -- git plumbing -------------------------------------------------------

    def _argv(self, *args: str) -> list[str]:
        return [
            "git",
            f"--git-dir={self.git_dir}",
            f"--work-tree={self.root}",
            "-c",
            "core.quotepath=off",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.safecrlf=false",
            "-c",
            "core.longpaths=true",
            "-c",
            "core.symlinks=true",
            "-c",
            "core.fsmonitor=false",
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "gc.auto=0",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=agentos",
            "-c",
            "user.email=checkpoints@agentos.invalid",
            *args,
        ]

    def _git(
        self,
        *args: str,
        stdin: bytes | None = None,
        deadline: float | None = None,
        cwd: Path | None = None,
        ok: tuple[int, ...] = (0,),
    ) -> bytes:
        timeout = self.policy.timeout_seconds
        if deadline is not None:
            timeout = max(0.5, deadline - time.monotonic())
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                self._argv(*args),
                input=stdin,
                capture_output=True,
                cwd=cwd or self.root,
                env=_git_env(),
                timeout=timeout,
                check=False,
                **_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise CheckpointError(f"git {args[0]} timed out after {timeout:.0f}s") from exc
        except OSError as exc:
            raise CheckpointError(f"git is not usable: {exc}") from exc
        if proc.returncode not in ok:
            message = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            raise CheckpointError(f"git {args[0]} failed: {message[-1] if message else '?'}")
        out: bytes = proc.stdout
        return out

    def _ensure_repo(self) -> None:
        if (self.git_dir / "HEAD").exists():
            return
        if not git_available():
            raise CheckpointError("git is not installed")
        self.dir.mkdir(parents=True, exist_ok=True)
        self._git("init", "--quiet")
        info = self.git_dir / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "exclude").write_text(
            "\n".join(f"{name}/" for name in DEFAULT_EXCLUDE_DIRS) + "\n", encoding="utf-8"
        )
        (self.dir / "root.txt").write_text(str(self.root) + "\n", encoding="utf-8")

    # -- candidates & caps ---------------------------------------------------

    def _scan(self, deadline: float) -> _Candidates:
        """List what a snapshot would hold, enforcing the caps.

        Git does the walk (so ``.gitignore`` and the default excludes apply) and
        the output is cut off as soon as a cap is crossed: a home directory
        used as a workspace costs one capped read, not a full traversal.
        """
        policy = self.policy
        found = _Candidates()
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            self._argv("ls-files", "-z", "--cached", "--others", "--exclude-standard"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=self.root,
            env=_git_env(),
            **_subprocess_kwargs(),
        )
        stream = proc.stdout
        assert isinstance(stream, io.BufferedReader)
        pending = b""
        seen: set[str] = set()
        try:
            while True:
                if time.monotonic() > deadline:
                    raise CheckpointError("scanning the workspace timed out")
                chunk = stream.read1(65536)
                if not chunk:
                    break
                pending += chunk
                *entries, pending = pending.split(b"\0")
                for entry in entries:
                    rel = os.fsdecode(entry)
                    if not rel or rel in seen:
                        continue
                    seen.add(rel)
                    if len(seen) > policy.max_files:
                        raise WorkspaceTooLargeError(
                            f"workspace has more than {policy.max_files} files"
                        )
                    try:
                        st = os.lstat(self.root / rel)
                    except OSError:
                        continue  # tracked but deleted: the snapshot records the deletion
                    if stat.S_ISDIR(st.st_mode):
                        found.nested.append(rel.rstrip("/"))
                        continue
                    if st.st_size > policy.max_file_bytes:
                        found.oversize.append(rel)
                        continue
                    found.total_bytes += st.st_size
                    if found.total_bytes > policy.max_total_bytes:
                        raise WorkspaceTooLargeError(
                            f"workspace holds more than {policy.max_total_bytes // (1 << 20)} MiB"
                        )
                    found.files.append(rel)
        finally:
            if proc.poll() is None:
                proc.kill()
            with contextlib.suppress(Exception):
                stream.close()
            proc.wait()
        return found

    def _stage(self, deadline: float) -> tuple[str, list[str]]:
        """Bring the shadow index in line with the workspace.

        Returns the tree and the paths it lacks though they are there: files
        over the size cap and repositories of their own.

        A repository inside the workspace is left out. Git would record it as
        a submodule, which a restore never touches, and refuses the whole
        ``add`` while that repository has no commit yet.
        """
        found = self._scan(deadline)
        left_out = found.oversize + found.nested
        if left_out:
            spec = b"\0".join([b"."] + [b":(exclude,literal)" + os.fsencode(p) for p in left_out])
            drop = b"\0".join(os.fsencode(p) for p in left_out) + b"\0"
            self._git(
                "update-index",
                "--force-remove",
                "-z",
                "--stdin",
                stdin=drop,
                deadline=deadline,
            )
            self._git(
                "add",
                "-A",
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
                stdin=spec,
                deadline=deadline,
            )
        else:
            self._git("add", "-A", deadline=deadline)
        return self._git("write-tree", deadline=deadline).decode().strip(), sorted(left_out)

    def _left_out(self, checkpoint: Checkpoint, deadline: float) -> set[str]:
        """The paths that were there when *checkpoint* was taken but not in it."""
        if not checkpoint.left_out:
            return set()
        raw = self._git("cat-file", "commit", checkpoint.commit, deadline=deadline)
        body = raw.partition(b"\n\n")[2].partition(b"\n\n")[2]
        return {str(path) for path in json.loads(body)}

    def _ignored_then(self, tree: str, paths: Sequence[str], deadline: float) -> set[str]:
        """Which of *paths* the ``.gitignore`` files in *tree* ignore.

        The files are written to a temporary folder and git judges by them, so
        the answer does not depend on what the workspace ignores by now.
        """
        listed = self._git("ls-tree", "-r", "-z", "--name-only", tree, deadline=deadline)
        rules = [p for p in listed.split(b"\0") if p.rpartition(b"/")[2] == b".gitignore"]
        if not rules or not paths:
            return set()
        with tempfile.TemporaryDirectory(prefix="agentos-checkpoint-") as folder:
            self._git("read-tree", tree, deadline=deadline)
            self._git(
                "checkout-index",
                f"--prefix={Path(folder).as_posix()}/",
                "-z",
                "--stdin",
                stdin=b"\0".join(rules) + b"\0",
                deadline=deadline,
            )
            found = self._git(
                f"--work-tree={folder}",
                "check-ignore",
                "--no-index",
                "-z",
                "--stdin",
                stdin=b"\0".join(os.fsencode(p) for p in paths) + b"\0",
                deadline=deadline,
                cwd=Path(folder),
                ok=(0, 1),  # 1: none of them is ignored
            )
        return {os.fsdecode(p) for p in found.split(b"\0") if p}

    def _not_ours_to_delete(
        self, checkpoint: Checkpoint, paths: Sequence[str], deadline: float
    ) -> set[str]:
        """Which of *paths*, all missing from *checkpoint*, may have been there already.

        A file the checkpoint left out (ignored, or over the size cap) looks
        like a new one once it is no longer ignored or has shrunk.
        """
        keep = self._ignored_then(checkpoint.tree, paths, deadline)
        left_out = self._left_out(checkpoint, deadline)
        if left_out:
            for path in paths:
                parts = path.split("/")
                if any("/".join(parts[:n]) in left_out for n in range(1, len(parts) + 1)):
                    keep.add(path)
        return keep

    # -- public operations ----------------------------------------------------

    def snapshot(
        self,
        *,
        session: str,
        turn: int,
        tool: str,
        files: Sequence[str] = (),
        detail: str = "",
        reason: str = "pre-tool",
    ) -> Checkpoint | None:
        """Snapshot the workspace; ``None`` when nothing changed since the last one."""
        created, _ = self._take(
            session=session,
            turn=turn,
            tool=tool,
            files=files,
            detail=detail,
            reason=reason,
            dedupe=True,
        )
        return created

    def _take(
        self,
        *,
        session: str,
        turn: int,
        tool: str,
        files: Sequence[str],
        detail: str,
        reason: str,
        dedupe: bool,
    ) -> tuple[Checkpoint | None, Checkpoint | None]:
        """Return ``(new, equal)``: the new checkpoint, or the one that already matches."""
        deadline = time.monotonic() + self.policy.timeout_seconds
        with _lock_for(self.key):
            self._ensure_repo()
            tree, left_out = self._stage(deadline)
            body = json.dumps(left_out) if left_out else ""
            digest = hashlib.sha256(body.encode()).hexdigest()[:16] if body else ""
            if dedupe:
                for existing in self.list(session=session)[:1]:
                    if existing.tree == tree and existing.left_out == digest:
                        return None, existing
            created = time.time()
            clean_files = tuple(_clip(f, _MAX_PATH_CHARS) for f in files[:_MAX_FILES_IN_METADATA])
            meta = {
                "v": _SCHEMA,
                "session": session,
                "turn": turn,
                "tool": tool,
                "reason": reason,
                "detail": _clip(" ".join(detail.split()), _MAX_DETAIL_CHARS),
                "files": list(clean_files),
                "filesTotal": len(files),
                "tree": tree,
                "root": str(self.root),
                "ts": created,
            }
            if digest:
                meta["leftOut"] = digest
            subject = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
            message = f"{subject}\n\n{body}" if body else subject
            commit = (
                self._git("commit-tree", tree, "-F", "-", stdin=message.encode(), deadline=deadline)
                .decode()
                .strip()
            )
            ref_id = f"{int(created * 1000):013d}-{secrets.token_hex(2)}"
            self._git("update-ref", REF_PREFIX + ref_id, commit, deadline=deadline)
            checkpoint = _from_meta(meta, ref_id, commit, self.key)
            assert checkpoint is not None
        self._maybe_prune()
        return checkpoint, None

    def list(self, session: str | None = None) -> list[Checkpoint]:
        """Checkpoints of this workspace, newest first."""
        if not (self.git_dir / "HEAD").exists():
            return []
        out = self._git(
            "for-each-ref",
            "--format=%(objectname)%00%(refname)%00%(contents:subject)",
            REF_PREFIX,
        )
        found: list[Checkpoint] = []
        for line in out.decode("utf-8", "replace").splitlines():
            parts = line.split("\0", 2)
            if len(parts) != 3:
                continue
            commit, refname, subject = parts
            try:
                meta = json.loads(subject)
            except ValueError:
                continue
            checkpoint = _from_meta(meta, refname[len(REF_PREFIX) :], commit, self.key)
            if checkpoint is not None and (session is None or checkpoint.session == session):
                found.append(checkpoint)
        found.sort(key=lambda c: (c.created, c.id), reverse=True)
        return found

    def diff(
        self,
        checkpoint: Checkpoint,
        path: str | None = None,
        *,
        max_chars: int = 20_000,
        stat_only: bool = False,
    ) -> str:
        """What changed in the workspace since *checkpoint* (stat plus patch)."""
        deadline = time.monotonic() + self.policy.timeout_seconds
        with _lock_for(self.key):
            self._ensure_repo()
            now, _ = self._stage(deadline)
            args = [
                "diff",
                "--no-color",
                "--no-ext-diff",
                "--stat",
                *(() if stat_only else ("--patch",)),
                checkpoint.tree,
                now,
            ]
            if path:
                args += ["--", ":(literal)" + path.replace("\\", "/")]
            text = self._git(*args, deadline=deadline).decode("utf-8", "replace")
        if len(text) > max_chars:
            text = text[:max_chars].rstrip() + "\n… (diff truncated)"
        return text

    def current_tree(self) -> str:
        """Snapshot the workspace into the shadow index (no commit); return its tree."""
        deadline = time.monotonic() + self.policy.timeout_seconds
        with _lock_for(self.key):
            self._ensure_repo()
            return self._stage(deadline)[0]

    def changes(self, base_tree: str, now_tree: str) -> tuple[FileChange, ...]:
        """Files that differ from *base_tree* to *now_tree*, with line counts.

        Renames are detected (``-M``); a binary file has no line counts.
        Submodule entries are left out, as a restore leaves them alone.
        """
        deadline = time.monotonic() + self.policy.timeout_seconds
        with _lock_for(self.key):
            raw = self._git(
                "diff-tree", "-r", "-z", "-M", "--raw", base_tree, now_tree, deadline=deadline
            )
            numstat = self._git(
                "diff-tree", "-r", "-z", "-M", "--numstat", base_tree, now_tree, deadline=deadline
            )
        counts = _parse_numstat(numstat)
        return tuple(
            _file_change(path, old_path, status, counts.get(path))
            for path, old_path, status in _parse_raw(raw)
        )

    def patch(
        self,
        base_tree: str,
        now_tree: str,
        paths: Sequence[str] = (),
        *,
        max_bytes: int,
    ) -> tuple[str, bool, int | None]:
        """Unified diff *base_tree* -> *now_tree* (optionally for *paths*), capped.

        Returns ``(text, truncated, total_bytes)``. Git's output is kept only
        up to the cap; past it the rest is counted, not stored, so
        ``total_bytes`` is the size of the whole diff, or ``None`` when it is
        over :data:`_PATCH_COUNT_CEILING` or the count ran out of time.
        """
        args: tuple[str, ...] = ("diff", "--no-color", "--no-ext-diff", "-M", base_tree, now_tree)
        if paths:
            args += ("--", *(":(literal)" + p.replace("\\", "/") for p in paths))
        deadline = time.monotonic() + self.policy.timeout_seconds
        with _lock_for(self.key):
            data, truncated, total = self._git_capped(args, max_bytes, deadline)
        if truncated:
            cut = data.rfind(b"\n")
            data = data[: cut + 1] if cut > 0 else data
        return data.decode("utf-8", "replace"), truncated, total

    def _git_capped(
        self, args: tuple[str, ...], limit: int, deadline: float
    ) -> tuple[bytes, bool, int | None]:
        """Run git, keep at most *limit* bytes of its output and count the rest.

        A timer kills git at *deadline* even while it prints nothing (a read
        alone would block past it, holding the store lock). stderr goes to a
        temporary file, so a chatty git cannot fill a pipe nobody reads.
        """
        with tempfile.TemporaryFile() as errors:
            try:
                proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                    self._argv(*args),
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    cwd=self.root,
                    env=_git_env(),
                    **_subprocess_kwargs(),
                )
            except OSError as exc:
                raise CheckpointError(f"git is not usable: {exc}") from exc
            expired = threading.Event()

            def _expire() -> None:
                expired.set()
                with contextlib.suppress(OSError):
                    proc.kill()

            timer = threading.Timer(max(0.0, deadline - time.monotonic()), _expire)
            timer.daemon = True
            timer.start()
            stream = proc.stdout
            assert isinstance(stream, io.BufferedReader)
            data = bytearray()
            truncated = False
            total: int | None = 0
            try:
                while chunk := stream.read1(65536):
                    if not truncated:
                        data += chunk
                        if len(data) > limit:
                            truncated = True
                            total = len(data)
                            del data[limit:]
                    elif total is not None:
                        total += len(chunk)
                        if total > _PATCH_COUNT_CEILING:
                            total = None
                            break
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
                with contextlib.suppress(Exception):
                    stream.close()
                proc.wait()
            if expired.is_set():
                if not truncated:
                    raise CheckpointError(f"git {args[0]} timed out")
                total = None  # the text is complete up to the cap; the count is not
            elif not truncated and proc.returncode != 0:
                errors.seek(0)
                message = errors.read().decode("utf-8", "replace").strip().splitlines()
                raise CheckpointError(f"git {args[0]} failed: {message[-1] if message else '?'}")
        if not truncated:
            total = len(data)
        return bytes(data), truncated, total

    def restore(self, checkpoint: Checkpoint, path: str | None = None) -> RestoreResult:
        """Put the workspace (or one path of it) back to *checkpoint*.

        The current state is snapshotted first, so a restore can itself be undone.
        A file that may have been there when the checkpoint was taken, but that
        it does not hold, is left alone rather than deleted.
        """
        deadline = time.monotonic() + self.policy.timeout_seconds * 3
        with _lock_for(self.key):
            self._ensure_repo()
            new, equal = self._take(
                session=checkpoint.session,
                turn=checkpoint.turn,
                tool="rollback",
                files=(path,) if path else (),
                detail=f"before restoring {checkpoint.short}",
                reason="pre-restore",
                dedupe=True,
            )
            undo = new or equal
            now_tree = undo.tree if undo is not None else self._stage(deadline)[0]
            raw = self._git(
                "diff-tree",
                "-r",
                "--raw",
                "-z",
                "--no-renames",
                checkpoint.tree,
                now_tree,
                deadline=deadline,
            )
            restore_paths, delete_paths = _split_changes(raw, path)
            keep = self._not_ours_to_delete(checkpoint, delete_paths, deadline)
            delete_paths = [p for p in delete_paths if p not in keep]
            if restore_paths:
                self._git("read-tree", checkpoint.tree, deadline=deadline)
                self._git(
                    "checkout-index",
                    "-f",
                    "-z",
                    "--stdin",
                    stdin=b"\0".join(os.fsencode(p) for p in restore_paths) + b"\0",
                    deadline=deadline,
                )
            deleted = [p for p in delete_paths if self._remove(p)]
        return RestoreResult(
            checkpoint=checkpoint,
            undo=undo,
            restored=tuple(restore_paths),
            deleted=tuple(deleted),
        )

    def _remove(self, rel: str) -> bool:
        target = self.root.joinpath(*rel.split("/"))
        try:
            parent = target.parent.resolve()
            if os.path.commonpath([os.path.normcase(parent), os.path.normcase(self.root)]) != (
                os.path.normcase(self.root)
            ):
                return False
            target.unlink()
        except (OSError, ValueError):
            return False
        directory = target.parent
        while directory != self.root:
            try:
                directory.rmdir()
            except OSError:
                break
            directory = directory.parent
        return True

    # -- pruning ----------------------------------------------------------------

    def prune(self, *, now: float | None = None) -> int:
        """Drop checkpoints past the retention age or the per-workspace cap."""
        if not (self.git_dir / "HEAD").exists():
            return 0
        clock = time.time() if now is None else now
        cutoff = clock - self.policy.retention_days * 86400
        with _lock_for(self.key):
            checkpoints = self.list()
            doomed = [c for c in checkpoints if c.created < cutoff]
            keep = [c for c in checkpoints if c.created >= cutoff]
            if len(keep) > self.policy.max_per_workspace:
                doomed += keep[self.policy.max_per_workspace :]
            if not doomed:
                return 0
            if len(doomed) == len(checkpoints):
                _rmtree(self.dir)
                return len(doomed)
            for checkpoint in doomed:
                self._git("update-ref", "-d", REF_PREFIX + checkpoint.id)
            with contextlib.suppress(CheckpointError):
                self._git("gc", "--quiet", "--prune=now")
            return len(doomed)

    def _maybe_prune(self) -> None:
        last = _last_prune.get(self.key, 0.0)
        if time.monotonic() - last < _PRUNE_INTERVAL_SECONDS and last:
            return
        _last_prune[self.key] = time.monotonic()
        try:
            self.prune()
        except Exception as exc:  # noqa: BLE001 - pruning is housekeeping
            log.warning("checkpoints.prune_failed", error=str(exc))


def _split_changes(raw: bytes, path: str | None) -> tuple[list[str], list[str]]:
    """Parse ``diff-tree --raw -z`` into (paths to write back, paths to delete)."""
    wanted = path.replace("\\", "/").strip("/") if path else None
    restore: list[str] = []
    delete: list[str] = []
    fields = raw.split(b"\0")
    index = 0
    while index + 1 < len(fields):
        header = fields[index].decode("ascii", "replace")
        if not header.startswith(":"):
            index += 1
            continue
        rel = os.fsdecode(fields[index + 1])
        index += 2
        meta = header[1:].split()
        if len(meta) < 5:
            continue
        old_mode, new_mode, status = meta[0], meta[1], meta[4][:1]
        if _GITLINK_MODE in (old_mode, new_mode):
            continue
        if wanted is not None and rel != wanted and not rel.startswith(wanted + "/"):
            continue
        # diff-tree runs target -> now: "A" means the file only exists now.
        (delete if status == "A" else restore).append(rel)
    return restore, delete


def _file_change(
    path: str, old_path: str | None, status: str, counts: tuple[int | None, int | None] | None
) -> FileChange:
    added, removed = counts if counts is not None else (None, None)
    return FileChange(
        path=path,
        status=status,
        old_path=old_path,
        added=added,
        removed=removed,
        binary=added is None or removed is None,
    )


def _parse_raw(raw: bytes) -> list[tuple[str, str | None, str]]:
    """Parse ``diff-tree --raw -z -M`` into ``(path, old_path, status)`` rows."""
    rows: list[tuple[str, str | None, str]] = []
    fields = raw.split(b"\0")
    index = 0
    while index + 1 < len(fields):
        header = fields[index].decode("ascii", "replace")
        if not header.startswith(":"):
            index += 1
            continue
        meta = header[1:].split()
        letter = meta[4][:1] if len(meta) >= 5 else ""
        if letter in {"R", "C"}:
            if index + 2 >= len(fields):
                break
            old: str | None = os.fsdecode(fields[index + 1])
            rel = os.fsdecode(fields[index + 2])
            index += 3
        else:
            old, rel = None, os.fsdecode(fields[index + 1])
            index += 2
        if len(meta) < 5 or _GITLINK_MODE in (meta[0], meta[1]):
            continue
        if letter == "C":  # only with -C, which is not asked for; report the copy as new
            rows.append((rel, None, "added"))
            continue
        rows.append((rel, old, _STATUS_NAMES.get(letter, "modified")))
    return rows


def _parse_numstat(raw: bytes) -> dict[str, tuple[int | None, int | None]]:
    """Parse ``diff-tree --numstat -z -M`` into ``{path: (added, removed)}``.

    A binary file reads ``-\\t-``: both counts are ``None``. A rename is
    ``added\\tremoved\\t\\0old\\0new``; it is keyed by the new path.
    """
    counts: dict[str, tuple[int | None, int | None]] = {}
    fields = raw.split(b"\0")
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if not entry:
            continue
        parts = entry.split(b"\t", 2)
        if len(parts) != 3:
            continue
        added_raw, removed_raw, rel_raw = parts
        if not rel_raw:  # a rename: the old and new paths follow as their own fields
            if index + 1 >= len(fields):
                break
            rel_raw = fields[index + 1]
            index += 2
        added = int(added_raw) if added_raw.isdigit() else None
        removed = int(removed_raw) if removed_raw.isdigit() else None
        counts[os.fsdecode(rel_raw)] = (added, removed)
    return counts


def _from_meta(meta: Any, ref_id: str, commit: str, key: str) -> Checkpoint | None:
    if not isinstance(meta, dict) or not isinstance(meta.get("tree"), str):
        return None
    files = meta.get("files")
    return Checkpoint(
        id=ref_id,
        commit=commit,
        tree=meta["tree"],
        root=str(meta.get("root") or ""),
        session=str(meta.get("session") or ""),
        turn=int(meta.get("turn") or 0),
        tool=str(meta.get("tool") or ""),
        created=float(meta.get("ts") or 0.0),
        reason=str(meta.get("reason") or "pre-tool"),
        detail=str(meta.get("detail") or ""),
        files=tuple(str(f) for f in files) if isinstance(files, list) else (),
        files_total=int(meta.get("filesTotal") or 0),
        store_key=key,
        left_out=str(meta.get("leftOut") or ""),
    )


# -- cross-workspace helpers ------------------------------------------------------


def iter_stores(
    policy: CheckpointPolicy | None = None, *, base: Path | None = None
) -> Iterable[CheckpointStore]:
    """Every workspace store on disk (those whose recorded root is readable)."""
    root_dir = base if base is not None else checkpoints_base()
    if not root_dir.is_dir():
        return
    for entry in sorted(root_dir.iterdir()):
        marker = entry / "root.txt"
        if not (entry / "git" / "HEAD").exists() or not marker.is_file():
            continue
        recorded = marker.read_text(encoding="utf-8").strip()
        if not recorded:
            continue
        store = CheckpointStore(recorded, policy, base=root_dir)
        if store.dir == entry:
            yield store


def list_checkpoints(
    *,
    session: str | None = None,
    root: Path | str | None = None,
    policy: CheckpointPolicy | None = None,
    base: Path | None = None,
) -> list[tuple[CheckpointStore, Checkpoint]]:
    """Checkpoints across workspaces, newest first (optionally for one session/root)."""
    wanted = store_key(Path(root).expanduser()) if root is not None else None
    rows: list[tuple[CheckpointStore, Checkpoint]] = []
    for store in iter_stores(policy, base=base):
        if wanted is not None and store.key != wanted:
            continue
        try:
            rows.extend((store, cp) for cp in store.list(session=session))
        except CheckpointError as exc:
            log.warning("checkpoints.list_failed", root=str(store.root), error=str(exc))
    rows.sort(key=lambda row: (row[1].created, row[1].id), reverse=True)
    return rows


def prune_all(policy: CheckpointPolicy | None = None, *, base: Path | None = None) -> int:
    return sum(store.prune() for store in list(iter_stores(policy, base=base)))


def cooldown_reason(key: str) -> str | None:
    """Why checkpointing is paused for *key*, if it is (a recent failure)."""
    entry = _cooldowns.get(key)
    if entry is None:
        return None
    until, reason = entry
    if time.monotonic() >= until:
        _cooldowns.pop(key, None)
        return None
    return reason


def start_cooldown(key: str, error: Exception) -> None:
    seconds = (
        _TOO_BIG_COOLDOWN_SECONDS
        if isinstance(error, WorkspaceTooLargeError)
        else _COOLDOWN_SECONDS
    )
    _cooldowns[key] = (time.monotonic() + seconds, str(error))


def reset_runtime_state() -> None:
    """Forget cooldowns and prune timers (tests)."""
    _cooldowns.clear()
    _last_prune.clear()


__all__ = [
    "Checkpoint",
    "CheckpointError",
    "CheckpointPolicy",
    "CheckpointStore",
    "DEFAULT_EXCLUDE_DIRS",
    "FileChange",
    "RestoreResult",
    "WorkspaceTooLargeError",
    "checkpoints_base",
    "git_available",
    "iter_stores",
    "list_checkpoints",
    "move_store",
    "prune_all",
    "store_key",
]
