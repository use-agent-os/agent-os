"""Managed git worktrees for ACP coding sessions.

``sessions_spawn(runtime="acp", worktree=true)`` gives the harness its own
checkout so it never edits the operator's working tree. Layout (modelled on
OpenClaw's ``docs/concepts/managed-worktrees.md``, MIT):

    <acp state>/worktrees/<repo-fingerprint>/<name>/          the checkout
    <acp state>/worktrees/<repo-fingerprint>/<name>.json      our metadata

``repo-fingerprint`` is the first 12 hex chars of sha256(realpath(repo root)),
so two clones of the same project never collide. A worktree with uncommitted
changes is never removed unless ``force`` is passed (no stash juggling). The
total is capped (4096 by default); when full, the oldest worktree whose
branch is already merged goes first, then the oldest clean one.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import sys
import tempfile
import time
import tomllib
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import MISSING, asdict, dataclass, field, fields
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import structlog

log = structlog.get_logger("agentos.acp.worktree")

DEFAULT_WORKTREE_CAP = 4096
#: Session-origin key of :func:`worktree_report`, written when a harness turn ends.
WORKTREE_REPORT_ORIGIN_KEY = "worktree_report"
_GIT_TIMEOUT_S = 60.0
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


class WorktreeError(RuntimeError):
    code = "ACP_WORKTREE_FAILED"


class WorktreeDirtyError(WorktreeError):
    code = "ACP_WORKTREE_DIRTY"


class WorktreeRepoOutsideError(WorktreeError):
    code = "ACP_WORKTREE_REPO_OUTSIDE"


class WorktreeConfigError(WorktreeError):
    """``.agentos/worktree.toml`` or ``.worktreeinclude`` cannot be used as written."""

    code = "ACP_WORKTREE_CONFIG_INVALID"


class WorktreePrepError(WorktreeError):
    """A file or directory the repository asks for cannot be brought into the worktree."""

    code = "ACP_WORKTREE_PREP_FAILED"


@dataclass(slots=True)
class WorktreeInfo:
    name: str
    branch: str
    path: str
    repo_root: str
    fingerprint: str
    base_ref: str
    created_at: float
    #: What :func:`prepare_worktree` brought in and the setup command's
    #: outcome (``None``: the repository asks for nothing).
    prep: dict[str, Any] | None = field(default=None)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def worktrees_root(acp_state_dir: str | os.PathLike[str]) -> Path:
    return Path(acp_state_dir) / "worktrees"


def repo_fingerprint(repo_root: str | os.PathLike[str]) -> str:
    real = os.path.realpath(os.fspath(repo_root))
    return hashlib.sha256(real.encode("utf-8")).hexdigest()[:12]


def validate_worktree_name(name: str) -> str:
    """Return ``name`` if it is a safe branch + directory name, else raise."""
    value = (name or "").strip()
    if (
        not _NAME_RE.match(value)
        or ".." in value
        or value.endswith((".lock", "/", "."))
        or "//" in value
        or "@{" in value
    ):
        raise WorktreeError(
            f"Invalid worktree name {name!r}: use letters, digits, '.', '_', '-', '/' "
            "(max 100 chars, no '..')"
        )
    return value


def _dir_name(name: str) -> str:
    return name.replace("/", "-")


class WorktreeGitConfigError(WorktreeError):
    """The repository's git config cannot be read, or names a filter or hook the
    gateway cannot switch off, so the gateway runs no git command there."""

    code = "ACP_WORKTREE_GIT_CONFIG_REFUSED"


#: The gateway's own git calls run no repository code: no hooks
#: (``post-checkout`` on ``worktree add``), no fsmonitor command, no external
#: diff and no submodule recursion. Filter drivers and the hooks the config
#: names are switched off by name (:func:`_filter_overrides`).
_GIT_SAFE_CONFIG = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "diff.external=",
    "-c",
    "submodule.recurse=false",
)
#: A filter or hook name the overrides can carry (``-c`` splits at the first ``=``).
#: U+FFFD is what :func:`_run_git` puts where the name's bytes are not UTF-8: an
#: override built from it would name another filter or hook and leave the real
#: one on. A name that really holds U+FFFD is refused with it.
_FILTER_NAME_RE = re.compile(r"^[^=\n\x00\ufffd]{1,200}$")
_MAX_FILTERS = 64
#: What switches off one ``filter.<name>`` and one ``hook.<name>`` (git 2.54 runs
#: ``hook.<name>.command`` on its events, wherever ``core.hooksPath`` points).
_NAMED_OFF = {
    "filter": (("smudge", ""), ("clean", ""), ("process", ""), ("required", "false")),
    "hook": (("enabled", "false"),),
}
#: Set on every gateway git call. A ref can name an object the repository
#: lacks, and git then fetches it from a promisor remote, through whatever
#: program ``remote.<name>.uploadpack``, an ``ext::`` URL or ``core.sshCommand``
#: names. The gateway's calls never fetch: lazy fetching is off (git 2.45 and
#: later) and no transport is allowed (older git).
_GIT_NO_FETCH_ENV = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}


async def _filter_overrides(cwd: str | os.PathLike[str]) -> tuple[str, ...]:
    """``-c`` overrides that switch off every filter driver and config-named
    hook git sees at *cwd*.

    Any worktree can define ``filter.<name>.smudge``/``clean``/``process`` in
    the repository's shared config, and git runs them on checkout, ``status``
    and ``diff``; and ``hook.<name>.command``, which git runs on that hook's
    events (``reference-transaction`` on every ref update). The names are read
    from every scope git reads there (includes and ``includeIf`` too); each
    filter's commands are set empty and not required, each hook is disabled.
    Raises :class:`WorktreeGitConfigError` when they cannot be read, or when a
    name cannot be carried by an override (an ``=``, bytes that are not UTF-8).

    The names are read before the command that uses the overrides, so one added
    in between is missed. No gateway call that converts files or updates refs
    depends on that (see :func:`_git`).
    """
    # Every key, sorted out below. Not ``--get-regexp``: git matches its regex
    # in the process locale, and in a UTF-8 one a key whose name starts with a
    # byte that is not UTF-8 matches nothing, so the hook was never listed.
    rc, out, err = await _run_git("config", "--name-only", "-z", "--list", cwd=cwd)
    if rc != 0:
        raise WorktreeGitConfigError(
            f"cannot read the git config at {cwd} ({err or f'exit {rc}'}); "
            "the gateway runs no git command there"
        )
    names: list[tuple[str, str]] = []
    for key in out.split("\x00"):
        section, _, rest = key.partition(".")
        name, dot, _var = rest.rpartition(".")
        kind = section.lower()
        if kind not in _NAMED_OFF or not dot or (kind, name) in names:
            continue
        if not _FILTER_NAME_RE.match(name):
            raise WorktreeGitConfigError(
                f"the git config at {cwd} defines a {kind} whose name cannot be switched off; "
                "the gateway runs no git command there"
            )
        names.append((kind, name))
    if len(names) > _MAX_FILTERS:
        raise WorktreeGitConfigError(
            f"the git config at {cwd} defines more than {_MAX_FILTERS} filters and hooks; "
            "the gateway runs no git command there"
        )
    overrides: list[str] = []
    for kind, name in names:
        for var, value in _NAMED_OFF[kind]:
            overrides += ["-c", f"{kind}.{name}.{var}={value}"]
    return tuple(overrides)


async def _git(*args: str, cwd: str | os.PathLike[str]) -> tuple[int, str, str]:
    """Run a gateway git command at *cwd* with no repository code switched on.

    Every gateway git call on a repository or worktree goes through here. The
    filter drivers and config-named hooks are read at *cwd*.

    What each call can still run when the shared config changes under it:

    - ``reset``, ``status``, ``diff`` (and ``ls-files`` and ``diff-index
      --cached`` on a worktree's index, :func:`_worktree_state` and
      :func:`_staged_gitlink`) convert or compare files. They run in a
      private git directory (:func:`_worktree_git`) and never open the
      repository's config: nothing.
    - ``rev-parse``, ``config``, ``merge-base``, ``rev-list``, ``branch
      --merged``, ``ls-files``, ``check-ignore`` and ``worktree prune`` read
      the config but convert no file and update no ref: no filter, no hook.
      Fetching a missing object was their one way to a program, and it is off
      (``_GIT_NO_FETCH_ENV``).
    - ``worktree remove`` always runs with ``--force``, which skips git's own
      ``status`` in the worktree (the gateway checks first, privately:
      :func:`remove_worktree`). It deletes the files and the entry: nothing.
    - ``worktree add --no-checkout -b`` and ``branch -d``/``-D`` update refs,
      which runs the ``reference-transaction`` hook. They run on a copy of the
      config without hooks (:func:`_ref_git`): nothing. Where the system makes
      no symlinks (Windows, mostly) they read the repository's config, and a
      ``hook.<name>`` is off only if it was there when the names were read.
    """
    overrides = await _filter_overrides(cwd)
    if args[0] in {"reset", "diff", "status"}:
        return await _worktree_git(*args, cwd=cwd, read_skipped=args[0] != "reset")
    if args[:2] == ("worktree", "add") or args[:2] in {("branch", "-d"), ("branch", "-D")}:
        return await _ref_git(overrides, args, cwd=cwd)
    return await _run_git(*overrides, *args, cwd=cwd)


#: For the private ``status`` and ``diff``. The private git directory has no
#: ``core.sparseCheckout``, so git would trust every skip-worktree bit in the
#: worktree's index and not look at a file outside the sparse patterns that
#: was written back with new content. With it on, git clears the bit of each
#: such file that is on disk (as its own ``status`` in the worktree does) and
#: compares it. ``GIT_OPTIONAL_LOCKS=0`` keeps that in memory: the worktree's
#: index is not rewritten, so a bit set by hand (``update-index
#: --skip-worktree``) is still there for the worktree's own git. Not for
#: ``reset``: the private directory has no patterns, and a checkout there is
#: the full one.
_READ_SKIPPED_ENV = {
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "core.sparseCheckout",
    "GIT_CONFIG_VALUE_0": "true",
}


async def _worktree_git(
    *args: str, cwd: str | os.PathLike[str], read_skipped: bool = False
) -> tuple[int, str, str]:
    """Use the linked index and objects without reopening repository config.

    These calls need a checkout and its HEAD, never a writable branch. A
    detached HEAD in a private git directory also keeps config.worktree and
    conditional includes out of the command that actually converts files.
    *read_skipped*: see :data:`_READ_SKIPPED_ENV`.
    """
    rc, out, _ = await _run_git(
        "rev-parse",
        "--path-format=absolute",
        "--git-path",
        "objects",
        "--git-path",
        "index",
        "--verify",
        "HEAD^{commit}",
        cwd=cwd,
    )
    parts = out.splitlines()
    if rc or len(parts) != 3 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", parts[-1]):
        raise WorktreeGitConfigError("cannot resolve the worktree index, objects and HEAD")
    objects, index, head = parts
    if not Path(objects).is_absolute() or not Path(index).is_absolute():
        raise WorktreeGitConfigError("expected absolute git paths")
    with tempfile.TemporaryDirectory(prefix="agentos-git-") as directory:
        private = Path(directory)
        (private / "refs").mkdir()
        (private / "HEAD").write_text(head + "\n", encoding="ascii")
        if len(head) == 64:
            (private / "config").write_text(
                "[core]\nrepositoryformatversion = 1\n[extensions]\nobjectformat = sha256\n",
                encoding="ascii",
            )
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(
            GIT_DIR=directory,
            GIT_WORK_TREE=os.path.abspath(cwd),
            GIT_INDEX_FILE=index,
            GIT_OBJECT_DIRECTORY=objects,
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        if read_skipped:
            env.update(_READ_SKIPPED_ENV)
        return await _run_git(*args, cwd=cwd, env=env)


#: Config sections :func:`_ref_git` leaves out of its copy: hooks and filters,
#: the includes (what they bring in is copied itself), and secrets no ref needs.
_NOT_COPIED = frozenset({"hook", "filter", "include", "includeif", "http", "credential"})


def _config_text(listing: str) -> str:
    """``git config --list -z`` output as a config file, without :data:`_NOT_COPIED`."""

    def quoted(text: str) -> str:
        return text.replace("\\", "\\\\").replace('"', '\\"')

    lines: list[str] = []
    for item in listing.split("\x00"):
        key, has_value, value = item.partition("\n")
        section, _, rest = key.partition(".")
        name, dot, var = rest.rpartition(".")
        if not var or section.lower() in _NOT_COPIED:
            continue
        lines.append(f'[{section} "{quoted(name)}"]' if dot else f"[{section}]")
        # A key with no value at all means true, and stays that way.
        text = quoted(value).replace("\n", "\\n")
        lines.append(f'\t{var} = "{text}"' if has_value else f"\t{var}")
    return "\n".join(lines) + "\n"


def _link_git_dir(common: Path, private: Path) -> bool:
    """Link everything in the git directory *common* but its config into *private*.

    ``False`` when the system makes no symlinks.
    """
    # Made on demand by git, which must not make them in *private*.
    for name in ("logs", "worktrees"):
        (common / name).mkdir(exist_ok=True)
    names = {entry.name for entry in common.iterdir()} | {"packed-refs"}
    try:
        for name in names:
            if not name.startswith("config"):
                (private / name).symlink_to(common / name)
    except (OSError, NotImplementedError):
        return False
    return True


async def _ref_git(
    overrides: Sequence[str], args: Sequence[str], *, cwd: str | os.PathLike[str]
) -> tuple[int, str, str]:
    """Run a command that updates refs, on a copy of the config read once.

    Git takes the config from the common git directory. This one is private:
    its config is the copy, without the hooks, and everything else links to the
    real one, so refs, their locks and the worktree entries are the
    repository's own. What the command changes in the config (a branch's
    upstream) is then written to the real one.
    """
    rc, out, err = await _run_git(
        "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", cwd=cwd
    )
    dirs = out.splitlines()
    if rc or len(dirs) != 2:
        raise WorktreeGitConfigError(f"cannot find the git directory of {cwd}: {err}")
    git_dir, common = (Path(line) for line in dirs)
    rc, listing, err = await _run_git("config", "--list", "-z", cwd=cwd)
    if rc:
        raise WorktreeGitConfigError(f"cannot read the git config at {cwd} ({err})")
    with tempfile.TemporaryDirectory(prefix="agentos-git-") as directory:
        private = Path(directory)
        config = private / "config"
        # ``config.worktree`` is read from the real git directory: off, since the
        # copy already has its values.
        config.write_text(
            _config_text(listing) + "[extensions]\n\tworktreeConfig = false\n", encoding="utf-8"
        )
        before = await _config_values(config)
        try:
            if not _link_git_dir(common, private):
                return await _run_git(*overrides, *args, cwd=cwd)
            env = dict(os.environ)
            env.update(
                GIT_DIR=str(git_dir),
                GIT_COMMON_DIR=directory,
                GIT_CONFIG_GLOBAL=os.devnull,
                GIT_CONFIG_NOSYSTEM="1",
            )
            result = await _run_git(*overrides, *args, cwd=cwd, env=env)
        finally:
            # By hand, so that no cleanup ever has a way into the real one.
            for entry in private.iterdir():
                if entry.is_symlink():
                    entry.unlink()
        after = await _config_values(config)
    for key in {**before, **after}:
        if before.get(key) == after.get(key):
            continue
        await _run_git("config", "--local", "--unset-all", key, cwd=cwd)
        for value in after.get(key, []):
            await _run_git("config", "--local", "--add", key, value, cwd=cwd)
    if args[0] == "worktree" and result[0] == 0:
        *_options, path, _ref = args
        await _copy_worktree_config(git_dir / "config.worktree", Path(path))
    return result


async def _config_values(path: Path) -> dict[str, list[str]]:
    rc, out, err = await _run_git("config", "--file", str(path), "--list", "-z", cwd=path.parent)
    if rc:
        raise WorktreeGitConfigError(f"cannot copy the git config: {err}")
    values: dict[str, list[str]] = {}
    for item in out.split("\x00"):
        key, _, value = item.partition("\n")
        if key:
            values.setdefault(key, []).append(value)
    return values


async def _copy_worktree_config(source: Path, worktree: Path) -> None:
    """Give a new worktree the per-worktree config of the one it was cut from.

    ``git worktree add`` does it itself (all but ``core.bare`` and
    ``core.worktree``) when it sees ``extensions.worktreeConfig``.
    """
    if not source.is_file():
        return
    rc, out, _err = await _run_git("rev-parse", "--absolute-git-dir", cwd=worktree)
    if rc:
        return
    target = Path(out) / "config.worktree"
    shutil.copyfile(source, target)
    for key in ("core.bare", "core.worktree"):
        await _run_git("config", "--file", str(target), "--unset-all", key, cwd=worktree)


async def _run_git(
    *args: str, cwd: str | os.PathLike[str], env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    if env is None:
        env = dict(os.environ)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.update(_GIT_NO_FETCH_ENV)
    proc = await asyncio.create_subprocess_exec(
        "git",
        *_GIT_SAFE_CONFIG,
        *args,
        cwd=os.fspath(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise WorktreeError(f"git {' '.join(args[:2])} timed out") from None
    return (
        proc.returncode if proc.returncode is not None else -1,
        out.decode("utf-8", "replace").strip(),
        err.decode("utf-8", "replace").strip(),
    )


#: File systems that ignore letter case by default: paths are compared folded.
_CASE_FOLD = sys.platform in ("darwin", "win32")


def _path_key(path: Path | str) -> str:
    key = os.path.normcase(os.fspath(path))
    return key.casefold() if _CASE_FOLD else key


def _is_within(path: Path, root: Path) -> bool:
    try:
        Path(_path_key(path)).relative_to(_path_key(root))
        return True
    except ValueError:
        return False


def _real_dir(path: Path) -> bool:
    """A directory itself, not a symlink to one (``lstat``)."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _inside_git_dir(path: Path) -> bool:
    """Whether *path* is, or is under, a git directory: one named ``.git``, or one
    laid out as one (``HEAD``, ``objects/``, ``refs/``: a bare repository or a
    submodule's ``modules/<name>``)."""
    for part in (path, *path.parents):
        if _path_key(part.name) == _path_key(".git"):
            return True
        if (part / "HEAD").is_file() and _real_dir(part / "objects") and _real_dir(part / "refs"):
            return True
    return False


async def repo_root(path: str | os.PathLike[str]) -> Path:
    """The top of the working tree *path* is in.

    Refused when *path* is not inside the top git reports: ``core.worktree``,
    which any worktree of the repository can set in the shared config, moves
    the top elsewhere (into the git directory, say), and then *path* is in no
    working tree at all. Refused inside a git directory too.
    """
    p = Path(path)
    if not p.is_dir():
        raise WorktreeError(f"Not a directory: {p}")
    rc, out, err = await _git("rev-parse", "--show-toplevel", cwd=p)
    if rc != 0 or not out:
        raise WorktreeError(f"Not inside a git repository: {p} ({err or 'rev-parse failed'})")
    top = Path(out).resolve()
    real = Path(os.path.realpath(p))
    if not _is_within(real, top) or _inside_git_dir(top):
        raise WorktreeError(
            f"{p} is not inside the working tree git names for it ({top}): the repository's "
            "core.worktree points elsewhere. Unset it (`git config --unset core.worktree`)."
        )
    return top


@dataclass(frozen=True, slots=True)
class MainCheckout:
    """Where a repository's main working tree is, as :func:`main_checkout` found it.

    ``path`` is ``None`` when there is none (``bare``) or it cannot be found
    without trusting what a worktree can write: a linked worktree outside its
    main checkout, a submodule, a repository whose git directory lives apart
    from its checkout (``git init --separate-git-dir``).
    """

    path: Path | None
    bare: bool = False


def _linked_worktrees(common: Path) -> list[Path]:
    """The checkouts the repository has registered as linked worktrees
    (``<common>/worktrees/*/gitdir`` names each one's ``.git`` file). Any
    worktree can rewrite these, so they only ever refuse a candidate."""
    found: list[Path] = []
    try:
        entries = list((common / "worktrees").iterdir())
    except OSError:
        return found
    for entry in entries:
        try:
            line = (entry / "gitdir").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if line:
            found.append(Path(os.path.realpath(Path(line).parent)))
    return found


async def main_checkout(
    path: str | os.PathLike[str], *, managed_root: str | os.PathLike[str] | None = None
) -> MainCheckout:
    """The main working tree of the repository *path* is a checkout of.

    Found on the file system alone, never from git config or a ``.git`` file
    (any worktree can write both): the nearest directory at or above *path*
    holding a real ``.git`` directory (not a symlink, not a file), and that
    directory must be the repository's common git directory. A managed
    worktree under *managed_root* (whose files its harness writes) starts the
    search from the main checkout recorded when it was cut. The result is
    never inside a git directory, under *managed_root*, or registered as a
    linked worktree. A linked worktree outside its main checkout, a submodule
    and a ``--separate-git-dir`` checkout have none: preparation is skipped.
    """
    top = Path(os.path.realpath(path))
    rc, out, _err = await _git("rev-parse", "--git-common-dir", cwd=top)
    if rc != 0 or not out:
        return MainCheckout(None)
    common = Path(os.path.realpath(top / out))
    managed = Path(os.path.realpath(managed_root)) if managed_root is not None else None
    start = top
    if managed is not None and _is_within(top, managed):
        recorded = registered_worktree(managed, top)
        if recorded is None:
            return MainCheckout(None)
        start = Path(os.path.realpath(recorded.repo_root))
    candidate = next((d for d in (start, *start.parents) if _real_dir(d / ".git")), None)
    if candidate is None or _path_key(candidate / ".git") != _path_key(common):
        rc, out, _err = await _git(
            "config", "--file", str(common / "config"), "--bool", "--get", "core.bare", cwd=top
        )
        return MainCheckout(None, bare=rc == 0 and out == "true")
    if (
        _inside_git_dir(candidate)
        or (managed is not None and _is_within(candidate, managed))
        or any(_is_within(candidate, linked) for linked in _linked_worktrees(common))
    ):
        return MainCheckout(None)
    return MainCheckout(candidate)


async def head_commit(path: str | os.PathLike[str]) -> str:
    """The commit checked out at *path* (a new worktree: its base ref, resolved)."""
    rc, out, err = await _git("rev-parse", "--verify", "HEAD^{commit}", cwd=path)
    if rc != 0 or not out:
        raise WorktreeError(f"Cannot resolve HEAD in {path} ({err or 'rev-parse failed'})")
    return out


def _meta_path(info_path: Path) -> Path:
    return info_path.parent / f"{info_path.name}.json"


def _write_meta(info: WorktreeInfo) -> None:
    meta = _meta_path(Path(info.path))
    tmp = meta.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(info.to_dict(), indent=2), encoding="utf-8")
    os.replace(tmp, meta)


def _read_meta(meta: Path) -> WorktreeInfo | None:
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        values: dict[str, Any] = {}
        for f in fields(WorktreeInfo):
            if f.name in data:
                values[f.name] = data[f.name]
            elif f.default is MISSING:
                return None
        return WorktreeInfo(**values)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def record_prep(path: str | os.PathLike[str], prep: Mapping[str, Any] | None) -> None:
    """Write *prep* into the metadata of the managed worktree at *path*."""
    meta = _meta_path(Path(path))
    info = _read_meta(meta)
    if info is None:
        return
    info.prep = dict(prep) if prep is not None else None
    _write_meta(info)


def list_worktrees(root: str | os.PathLike[str]) -> list[WorktreeInfo]:
    base = Path(root)
    if not base.is_dir():
        return []
    found: list[WorktreeInfo] = []
    for fp_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for meta in sorted(fp_dir.glob("*.json")):
            info = _read_meta(meta)
            if info is not None:
                found.append(info)
    return found


def registered_worktree(
    root: str | os.PathLike[str], path: str | os.PathLike[str]
) -> WorktreeInfo | None:
    """The managed worktree *path* is, or is inside: one :func:`create_worktree`
    made under *root* and recorded (its ``<name>.json``).

    ``None`` for every other path under the root: the root itself, a
    fingerprint directory, a directory nobody recorded.
    """
    base = Path(os.path.realpath(root))
    try:
        parts = Path(os.path.realpath(path)).relative_to(base).parts
    except ValueError:
        return None
    if len(parts) < 2:
        return None
    top = base / parts[0] / parts[1]
    info = _read_meta(_meta_path(top))
    if info is None or not top.is_dir():
        return None
    if os.path.normcase(os.path.realpath(info.path)) != os.path.normcase(str(top)):
        return None
    return info


def find_worktree(root: str | os.PathLike[str], name_or_path: str) -> WorktreeInfo | None:
    target = name_or_path.strip()
    for info in list_worktrees(root):
        if target in (info.name, info.path, info.branch):
            return info
    return None


#: ``status`` stays out of submodules: their own config is not read for filters.
_STATUS = ("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=all")


async def is_dirty(path: str | os.PathLike[str]) -> bool:
    return await _worktree_state(Path(path)) == "dirty"


async def _worktree_state(path: Path) -> Literal["clean", "dirty", "submodule"]:
    """Check local changes and distinguish a submodule checkout from a replacement."""
    rc, out, _err = await _git(*_STATUS, cwd=path)
    if rc != 0 or out.strip() or await _staged_gitlink(path):
        return "dirty"

    # --ignore-submodules=all also hides an unstaged type change at a gitlink.
    # Inspect the entry itself without following a symlink into another tree.
    rc, out, _err = await _worktree_git("ls-files", "--stage", "-z", cwd=path)
    if rc != 0:
        return "dirty"
    checked_out = False
    for entry in out.split("\x00"):
        meta, tab, name = entry.partition("\t")
        if not tab or not meta.startswith("160000 "):
            continue
        if "\ufffd" in name:
            # An undecodable path cannot be ruled out as a checkout.
            checked_out = True
            continue
        sub = path / name
        try:
            mode = sub.lstat().st_mode
        except FileNotFoundError:
            continue  # An uninitialised submodule can be absent.
        except OSError:
            return "dirty"  # Unknown state: keep the worktree.
        if not stat.S_ISDIR(mode):
            return "dirty"
        if os.path.lexists(sub / ".git"):
            checked_out = True
    return "submodule" if checked_out else "clean"


async def _staged_gitlink(path: str | os.PathLike[str]) -> bool:
    """Whether the index at *path* adds, moves or drops a gitlink against HEAD.

    ``_STATUS`` hides every submodule change, this one too. It is read from
    the index and HEAD's tree alone: no file in the worktree and no
    submodule's repository is opened.
    """
    rc, out, _err = await _worktree_git(
        "diff-index",
        "--cached",
        "--raw",
        "--no-renames",
        "--ignore-submodules=none",
        "-z",
        "HEAD",
        cwd=path,
    )
    if rc != 0:
        return True
    # ``:<old mode> <new mode> <old id> <new id> <status>`` NUL ``<path>`` NUL
    return any(
        "160000" in entry[1:].split(" ", 2)[:2] for entry in out.split("\x00") if entry[:1] == ":"
    )


#: The report's ``notice`` when the repository's git config was not safe to run git under.
WORKTREE_REPORT_SKIPPED = (
    "changes not read: the repository's git config could not be read or defines a filter "
    "or hook the gateway cannot switch off, so the gateway ran no git command there"
)


async def worktree_report(info: dict[str, Any]) -> dict[str, Any] | None:
    """What a harness left in its managed worktree, for its completion.

    ``path``, ``branch``, ``base_ref`` and ``repo_root`` from *info* (a
    :class:`WorktreeInfo` dict), ``commits`` on the branch since it left the
    repository's history, ``diff_stat`` (``git diff --shortstat`` from that point
    to the worktree's files, so committed and uncommitted edits both count),
    ``uncommitted`` (changed or new files not committed yet), ``merge_command``,
    and a ``notice`` when the changes could not be read safely.
    ``None`` when *info* is not a worktree that still exists.
    Nothing is merged or removed here.
    """
    path, branch, repo = info.get("path"), info.get("branch"), info.get("repo_root")
    if not (isinstance(path, str) and isinstance(branch, str) and isinstance(repo, str)):
        return None
    if not Path(path).is_dir() or not Path(repo).is_dir():
        return None
    report: dict[str, Any] = {
        "path": path,
        "branch": branch,
        "base_ref": str(info.get("base_ref") or ""),
        "repo_root": repo,
        "commits": 0,
        "diff_stat": "",
        "uncommitted": 0,
        "merge_command": f"git -C {_shell_quote(repo)} merge {_shell_quote(branch)}",
    }
    try:
        rc, fork, _err = await _git("merge-base", "HEAD", branch, cwd=repo)
        if rc == 0 and fork:
            rc, count, _err = await _git("rev-list", "--count", f"{fork}..{branch}", cwd=repo)
            if rc == 0 and count.isdigit():
                report["commits"] = int(count)
            rc, stat, _err = await _git(
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=all",
                "--shortstat",
                fork,
                cwd=path,
            )
            if rc == 0:
                report["diff_stat"] = stat.strip()
        rc, status, _err = await _git(*_STATUS, cwd=path)
        if rc == 0:
            report["uncommitted"] = len([line for line in status.splitlines() if line.strip()])
    except WorktreeGitConfigError:
        report["notice"] = WORKTREE_REPORT_SKIPPED
        return report
    except (WorktreeError, OSError):
        return report
    finally:
        prepared = prep_summary(info.get("prep"))
        if prepared is not None:
            report["prepared"] = prepared
    return report


def prep_summary(prep: Any) -> dict[str, Any] | None:
    """What :func:`worktree_report` says about a worktree's preparation."""
    if not isinstance(prep, Mapping):
        return None
    summary: dict[str, Any] = {
        "copied": [str(item.get("path")) for item in prep.get("copied") or [] if item],
        "shared_dirs": [str(path) for path in prep.get("shared_dirs") or []],
    }
    setup = prep.get("setup")
    if isinstance(setup, Mapping):
        summary["setup"] = {
            key: setup.get(key)
            for key in ("command", "status", "exit_code", "duration_s")
            if setup.get(key) is not None
        }
    return summary


def _shell_quote(value: str) -> str:
    """*value* as one argument of a command line the reader may paste into a shell."""
    if os.name == "nt":
        import subprocess

        return subprocess.list2cmdline([value])
    import shlex

    return shlex.quote(value)


async def _has_module_repositories(path: Path) -> bool:
    """Removal would also delete repositories in the worktree's git directory."""
    rc, modules, err = await _git(
        "rev-parse", "--path-format=absolute", "--git-path", "modules", cwd=path
    )
    if rc != 0 or not modules:
        raise WorktreeError(f"cannot find the git directory of {path}: {err}")
    return Path(modules).is_dir()


async def _merged_branches(repo: str) -> set[str]:
    rc, out, _err = await _git("branch", "--merged", "--format=%(refname:short)", cwd=repo)
    if rc != 0:
        return set()
    return {line.strip() for line in out.splitlines() if line.strip()}


async def remove_worktree(
    info: WorktreeInfo, *, force: bool = False, delete_branch: bool = False
) -> None:
    path = Path(info.path)
    if path.exists() and not force:
        state = await _worktree_state(path)
        if state == "dirty":
            raise WorktreeDirtyError(
                f"Worktree {info.name} has uncommitted changes; commit them or pass force"
            )
        if state == "submodule" or await _has_module_repositories(path):
            raise WorktreeError(
                "git worktree remove failed: working trees containing submodules cannot be "
                "removed; pass force"
            )
    # Always ``--force``: without it git runs its own ``status`` in the
    # worktree, under the repository's config as it is at that moment, and so
    # any clean filter added since the gateway read the names. The checks
    # above stand in for that ``status``, without the repository's config:
    # changed and untracked files, a file outside the sparse patterns written
    # back (``_READ_SKIPPED_ENV``), a gitlink staged in the index
    # (:func:`_staged_gitlink`), a replacement at a gitlink path and a
    # checked-out submodule. One ``--force`` still refuses a locked worktree.
    rc, _out, err = await _git("worktree", "remove", "--force", str(path), cwd=info.repo_root)
    if rc != 0:
        if not force and path.exists():
            raise WorktreeError(f"git worktree remove failed: {err}")
        shutil.rmtree(path, ignore_errors=True)
        await _git("worktree", "prune", cwd=info.repo_root)
    if delete_branch:
        await _git("branch", "-D" if force else "-d", info.branch, cwd=info.repo_root)
    with_meta = _meta_path(path)
    with_meta.unlink(missing_ok=True)
    log.info("acp.worktree.removed", name=info.name, path=str(path), forced=force)


async def _evict(root: Path, *, cap: int) -> None:
    infos = list_worktrees(root)
    excess = len(infos) - cap + 1
    if excess <= 0:
        return
    # One repository's git config the gateway cannot run git under skips only
    # that repository's worktrees (kept, as if dirty), not every spawn at the cap.
    merged_by_repo: dict[str, set[str] | None] = {}
    ranked: list[tuple[int, float, WorktreeInfo]] = []
    for info in infos:
        if info.repo_root not in merged_by_repo:
            try:
                merged_by_repo[info.repo_root] = await _merged_branches(info.repo_root)
            except WorktreeGitConfigError as exc:
                log.warning("acp.worktree.evict_skipped", repo=info.repo_root, error=str(exc))
                merged_by_repo[info.repo_root] = None
        merged_set = merged_by_repo[info.repo_root]
        if merged_set is None:
            continue
        ranked.append((0 if info.branch in merged_set else 1, info.created_at, info))
    ranked.sort(key=lambda item: (item[0], item[1]))
    for _rank, _created, info in ranked:
        if excess <= 0:
            break
        try:
            if Path(info.path).exists() and await is_dirty(info.path):
                continue
        except WorktreeGitConfigError as exc:
            log.warning("acp.worktree.evict_skipped", path=info.path, error=str(exc))
            continue
        try:
            await remove_worktree(info, force=False)
        except WorktreeError:
            continue
        excess -= 1
    if excess > 0:
        raise WorktreeError(
            f"Managed worktree cap ({cap}) reached and every worktree has uncommitted changes"
        )


async def create_worktree(
    repo: str | os.PathLike[str],
    *,
    name: str,
    root: str | os.PathLike[str],
    base_ref: str | None = None,
    cap: int = DEFAULT_WORKTREE_CAP,
    allowed_roots: Iterable[str | os.PathLike[str]] | None = None,
) -> WorktreeInfo:
    """``git worktree add -b <name> <path> <base_ref>`` under the managed root.

    *allowed_roots*: the directories the caller may work in. The repository the
    worktree is cut from is the one whose top is at or under one of them; a
    *repo* that only sits inside a larger checkout (a workspace in a monorepo,
    or under a dotfiles repository in the home directory) is refused instead of
    checking that parent repository out.
    """
    branch = validate_worktree_name(name)
    if base_ref is not None and (not base_ref.strip() or base_ref.strip().startswith("-")):
        raise WorktreeError(f"Invalid base ref {base_ref!r}")
    ref = (base_ref or "HEAD").strip()
    top = await repo_root(repo)
    if allowed_roots is not None and not any(
        _is_within(top, Path(os.path.realpath(allowed))) for allowed in allowed_roots
    ):
        raise WorktreeRepoOutsideError(
            f"{Path(repo)} is not a git repository of its own: it sits inside a larger one "
            f"({top}), which reaches outside the directories a harness may use here. A managed "
            "worktree is only cut from a repository whose top is the workspace, the project "
            "this work was started from or a directory in [acp] allowed_cwds; the parent "
            "repository is never checked out. Make the directory its own repository "
            f"(`git init` there), or have the gateway owner add {top} to [acp] allowed_cwds."
        )
    # Recorded against the main checkout even when *repo* is another worktree
    # (a managed one, say): that is where preparation is read from, and it
    # outlives the worktree the new one was cut from.
    home = (await main_checkout(top, managed_root=root)).path or top
    fingerprint = repo_fingerprint(home)
    base = Path(root)
    path = base / fingerprint / _dir_name(branch)
    if path.exists() or _meta_path(path).exists():
        raise WorktreeError(f"Worktree {branch!r} already exists at {path}")
    await _evict(base, cap=cap)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Checked out in a second step, from inside the new worktree: the checkout
    # reads the config as that worktree sees it (``includeIf`` on its git
    # directory or branch), so its filters are read there.
    rc, _out, err = await _git(
        "worktree", "add", "--no-checkout", "-b", branch, str(path), ref, cwd=top
    )
    if rc != 0:
        raise WorktreeError(f"git worktree add failed: {err}")
    try:
        rc, _out, err = await _git(
            "reset", "--hard", "--quiet", "--no-recurse-submodules", cwd=path
        )
    except WorktreeError:
        await _discard_new_worktree(top, path, branch)
        raise
    if rc != 0:
        await _discard_new_worktree(top, path, branch)
        raise WorktreeError(f"git worktree add failed: checkout: {err}")
    info = WorktreeInfo(
        name=branch,
        branch=branch,
        path=str(path.resolve()),
        repo_root=str(home),
        fingerprint=fingerprint,
        base_ref=ref,
        created_at=time.time(),
    )
    _write_meta(info)
    log.info("acp.worktree.created", name=branch, path=info.path, base_ref=ref)
    return info


async def _discard_new_worktree(top: Path, path: Path, branch: str) -> None:
    """Undo a ``worktree add`` whose checkout failed: the directory, its entry
    and the branch it made."""
    shutil.rmtree(path, ignore_errors=True)
    with contextlib.suppress(WorktreeError, OSError):
        await _git("worktree", "prune", cwd=top)
        await _git("branch", "-D", branch, cwd=top)


# --------------------------------------------------------------------------
# Preparation: files a fresh checkout lacks, and a setup command
# --------------------------------------------------------------------------

#: Repository opt-in, read from the checkout a worktree is cut from (never from
#: the new worktree, whose files the harness is about to change).
WORKTREE_CONFIG_FILE = ".agentos/worktree.toml"
#: Plain list of paths to copy, one per line; ``#`` starts a comment line.
WORKTREE_INCLUDE_FILE = ".worktreeinclude"
WORKTREE_CONFIG_KEYS = ("include", "shared_dirs", "setup", "setup_timeout_s")
DEFAULT_SETUP_TIMEOUT_S = 600
MAX_SETUP_TIMEOUT_S = 3600
#: Most bytes ``include`` may copy into one worktree, all entries together.
DEFAULT_INCLUDE_BUDGET_BYTES = 50 * 1024 * 1024
#: Lines of setup output kept for the error and the worktree metadata.
SETUP_TAIL_LINES = 40
_CONFIG_MAX_BYTES = 64 * 1024
_MAX_ENTRIES = 200
_MAX_SETUP_CHARS = 4096
_MAX_INCLUDE_FILES = 20_000
_TAIL_LINE_CHARS = 400
_TAIL_MAX_CHARS = 6000
_GLOB_CHARS = frozenset("*?[]{}")
#: File names a copy keeps private to the owner (mode 0600).
_SECRET_NAME_RE = re.compile(
    r"(^\.env($|\.)|\.pem$|\.key$|\.p12$|\.pfx$|^id_[a-z0-9]+$|secret|credential|token"
    r"|^\.npmrc$|^\.netrc$|^\.pypirc$)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class WorktreePrepConfig:
    """What a repository asks for in each of its managed worktrees."""

    include: tuple[str, ...] = ()
    shared_dirs: tuple[str, ...] = ()
    setup: str | None = None
    setup_timeout_s: int = DEFAULT_SETUP_TIMEOUT_S
    #: The files these came from, relative to the repository root.
    sources: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.include or self.shared_dirs or self.setup)


def _literal_path(raw: Any, *, where: str) -> str:
    """*raw* as a relative POSIX path inside the repository, or raise."""
    if not isinstance(raw, str):
        raise WorktreeConfigError(f"{where}: expected a path string, got {type(raw).__name__}")
    value = raw.strip()
    if not value:
        raise WorktreeConfigError(f"{where}: empty path")
    if "\x00" in value or "\\" in value:
        raise WorktreeConfigError(f"{where}: {value!r} must use '/' separators")
    if _GLOB_CHARS & set(value):
        raise WorktreeConfigError(
            f"{where}: {value!r} looks like a pattern; only literal paths are accepted"
        )
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise WorktreeConfigError(f"{where}: {value!r} must be relative to the repository root")
    parts = [part for part in PurePosixPath(value).parts if part not in ("", ".")]
    if not parts or ".." in parts:
        raise WorktreeConfigError(f"{where}: {value!r} must stay inside the repository")
    if parts[0] == ".git":
        raise WorktreeConfigError(f"{where}: {value!r} is inside .git")
    return "/".join(parts)


def _read_capped(root: Path, rel: str) -> str | None:
    """The text of the repository file ``root/rel``, ``None`` when absent.

    Opened through :func:`_open_beneath`: a symlink anywhere along the path
    (``.agentos`` linked into ``.git``, whose files any worktree writes) is
    refused, never followed.
    """
    path = root / rel
    try:
        fd = _open_beneath(root, rel, os.O_RDONLY | _O_NONBLOCK | _O_BINARY, create=False)
    except FileNotFoundError:
        return None
    except (OSError, WorktreePrepError) as exc:
        raise WorktreeConfigError(
            f"{path}: cannot open it ({exc}); a symlink on the way is never followed"
        ) from exc
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise WorktreeConfigError(f"{path}: not a regular file")
        data = handle.read(_CONFIG_MAX_BYTES + 1)
    if len(data) > _CONFIG_MAX_BYTES:
        raise WorktreeConfigError(f"{path}: larger than {_CONFIG_MAX_BYTES} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WorktreeConfigError(f"{path}: cannot read ({exc})") from exc


def _path_list(value: Any, *, where: str) -> list[str]:
    if not isinstance(value, list):
        raise WorktreeConfigError(f"{where}: expected a list of paths")
    if len(value) > _MAX_ENTRIES:
        raise WorktreeConfigError(f"{where}: more than {_MAX_ENTRIES} entries")
    return [_literal_path(item, where=where) for item in value]


def parse_worktree_config(text: str, *, source: str = WORKTREE_CONFIG_FILE) -> WorktreePrepConfig:
    """Strictly parse ``.agentos/worktree.toml``: unknown keys and wrong types raise."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise WorktreeConfigError(f"{source}: {exc}") from exc
    unknown = sorted(set(data) - set(WORKTREE_CONFIG_KEYS))
    if unknown:
        raise WorktreeConfigError(
            f"{source}: unknown key(s) {', '.join(unknown)}; "
            f"allowed: {', '.join(WORKTREE_CONFIG_KEYS)}"
        )
    include = _path_list(data.get("include", []), where=f"{source} include")
    shared = _path_list(data.get("shared_dirs", []), where=f"{source} shared_dirs")
    setup = data.get("setup")
    if setup is not None:
        if not isinstance(setup, str) or not setup.strip():
            raise WorktreeConfigError(f"{source} setup: expected a non-empty command string")
        if len(setup) > _MAX_SETUP_CHARS or "\x00" in setup:
            raise WorktreeConfigError(f"{source} setup: longer than {_MAX_SETUP_CHARS} characters")
        setup = setup.strip()
    timeout = data.get("setup_timeout_s", DEFAULT_SETUP_TIMEOUT_S)
    if isinstance(timeout, bool) or not isinstance(timeout, int):
        raise WorktreeConfigError(f"{source} setup_timeout_s: expected whole seconds")
    if not 1 <= timeout <= MAX_SETUP_TIMEOUT_S:
        raise WorktreeConfigError(
            f"{source} setup_timeout_s: must be between 1 and {MAX_SETUP_TIMEOUT_S}"
        )
    return WorktreePrepConfig(
        include=tuple(include),
        shared_dirs=tuple(shared),
        setup=setup,
        setup_timeout_s=timeout,
        sources=(source,),
    )


def parse_worktree_include(text: str, *, source: str = WORKTREE_INCLUDE_FILE) -> list[str]:
    """``.worktreeinclude``: one literal path per line; blank and ``#`` lines skipped."""
    paths: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        paths.append(_literal_path(stripped, where=f"{source}:{number}"))
    if len(paths) > _MAX_ENTRIES:
        raise WorktreeConfigError(f"{source}: more than {_MAX_ENTRIES} entries")
    return paths


def load_worktree_config(repo: str | os.PathLike[str]) -> WorktreePrepConfig | None:
    """The preparation the checkout at *repo* asks for, ``None`` when it asks for none.

    Reads :data:`WORKTREE_CONFIG_FILE` and :data:`WORKTREE_INCLUDE_FILE` from
    *repo* (the main checkout); their ``include`` lists are merged.
    """
    root = Path(os.path.realpath(repo))
    config_text = _read_capped(root, WORKTREE_CONFIG_FILE)
    include_text = _read_capped(root, WORKTREE_INCLUDE_FILE)
    if config_text is None and include_text is None:
        return None
    config = parse_worktree_config(config_text) if config_text is not None else WorktreePrepConfig()
    include = list(config.include)
    sources = list(config.sources)
    if include_text is not None:
        sources.append(WORKTREE_INCLUDE_FILE)
        for path in parse_worktree_include(include_text):
            if path not in include:
                include.append(path)
    if len(include) > _MAX_ENTRIES:
        raise WorktreeConfigError(f"include: more than {_MAX_ENTRIES} entries in all")
    return WorktreePrepConfig(
        include=tuple(include),
        shared_dirs=config.shared_dirs,
        setup=config.setup,
        setup_timeout_s=config.setup_timeout_s,
        sources=tuple(sources),
    )


# A configured path is a file name, never pathspec magic (``:(exclude)x``,
# ``:/x``): ``ls-files`` takes ``--literal-pathspecs``; ``check-ignore`` refuses
# that, so its path is anchored with ``./`` (magic is only read at a leading ``:``).


async def _tracked(repo: Path, rel: str) -> bool:
    rc, out, _err = await _git(
        "--work-tree", str(repo), "--literal-pathspecs", "ls-files", "--", rel, cwd=repo
    )
    return rc != 0 or bool(out.strip())


async def _ignored(repo: Path, rel: str) -> bool:
    rc, _out, _err = await _git(
        "--work-tree", str(repo), "check-ignore", "-q", "--", f"./{rel}", cwd=repo
    )
    return rc == 0


def _plain_source(root: Path, rel: str, *, where: str) -> Path:
    """``root/rel`` when it exists and no part of it is a symlink, else raise."""
    source = root / rel
    if not os.path.lexists(source):
        raise WorktreePrepError(f"{where} {rel!r}: does not exist in {root}")
    if os.path.realpath(source) != str(source):
        raise WorktreePrepError(
            f"{where} {rel!r}: is or goes through a symlink; only real paths inside the "
            "repository are used"
        )
    return source


def _target_in(worktree: Path, rel: str, *, where: str) -> Path:
    """``worktree/rel`` when it does not exist yet and its parent stays inside."""
    target = worktree / rel
    if os.path.lexists(target):
        raise WorktreePrepError(
            f"{where} {rel!r}: already exists in the worktree (is it tracked at the base ref?)"
        )
    ancestor = target.parent
    while not ancestor.exists():
        ancestor = ancestor.parent
    if not _is_within(Path(os.path.realpath(ancestor)), worktree):
        raise WorktreePrepError(f"{where} {rel!r}: its directory leads outside the worktree")
    return target


async def _check_source(root: Path, rel: str, *, where: str) -> Path:
    source = _plain_source(root, rel, where=where)
    if await _tracked(root, rel):
        raise WorktreePrepError(
            f"{where} {rel!r}: is tracked by git; only ignored files are copied or shared "
            "(tracked files are already in the worktree)"
        )
    if not await _ignored(root, rel):
        raise WorktreePrepError(f"{where} {rel!r}: is not ignored by git in {root}")
    return source


def _include_plan(source: Path) -> tuple[list[tuple[Path, int]], int]:
    """Regular files under *source* with sizes, and symlinks / specials skipped."""
    if source.is_file():
        return [(source, source.stat().st_size)], 0
    files: list[tuple[Path, int]] = []
    skipped = 0
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            if (base / name).is_symlink():
                dirnames.remove(name)
                skipped += 1
        for name in filenames:
            path = base / name
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode):
                skipped += 1
                continue
            files.append((path, st.st_size))
            if len(files) > _MAX_INCLUDE_FILES:
                raise WorktreePrepError(
                    f"include {source}: more than {_MAX_INCLUDE_FILES} files; share it with "
                    "shared_dirs instead"
                )
    return files, skipped


_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_COPY_CHUNK = 1024 * 1024


def _open_dir_beneath(root: Path, parts: Sequence[str], *, create: bool) -> int:
    """A descriptor of ``root/parts...``, never following a symlink below *root*;
    with *create* missing directories are made, as ``mkdir -p`` would."""
    fd = os.open(root, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
    try:
        for part in parts:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o777, dir_fd=fd)
            nxt = os.open(part, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_beneath(root: Path, rel: str, flags: int, mode: int = 0o600, *, create: bool) -> int:
    """``os.open`` of ``root/rel`` that refuses a symlink anywhere below *root*,
    in the last component too. Without ``dir_fd`` support (Windows) the path
    is checked and then opened, best effort: a swap between the two is not
    caught."""
    parts = rel.split("/")
    if os.open in os.supports_dir_fd and _O_NOFOLLOW:
        dir_fd = _open_dir_beneath(root, parts[:-1], create=create)
        try:
            return os.open(parts[-1], flags | _O_NOFOLLOW | _O_CLOEXEC, mode, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    path = root.joinpath(*parts)
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.realpath(path.parent) != str(path.parent) or os.path.islink(path):
        raise WorktreePrepError(f"{path}: is or goes through a symlink")
    return os.open(path, flags | _O_BINARY, mode)


def _budget_error(limit: int) -> WorktreePrepError:
    return WorktreePrepError(
        f"include: more than {limit // (1024 * 1024)} MiB to copy; share large "
        "directories with shared_dirs instead"
    )


def _copy_file(
    main: Path, worktree: Path, rel: str, *, budget: int, limit: int, digest: Any = None
) -> int:
    """Copy the regular file ``main/rel`` to the new file ``worktree/rel``; the
    bytes copied, which may not exceed *budget*.

    Through descriptors, so what was checked is what is copied: a source (or
    a directory on its way) swapped for a symlink after planning is refused,
    not copied as a link or followed, and a special file is refused. The copy
    is created 0600 and only then given its mode (the source's, or 0600 for
    a name that looks like a secret; permission bits only, never setuid,
    setgid or sticky); the size limit counts the bytes read, and *digest*
    (a ``hashlib`` object) is fed the path and a hash of the bytes copied.
    """
    try:
        src = _open_beneath(main, rel, os.O_RDONLY | _O_NONBLOCK, create=False)
    except OSError as exc:
        raise WorktreePrepError(
            f"include {rel!r}: cannot open it without following a symlink ({exc})"
        ) from exc
    try:
        st = os.fstat(src)
        if not stat.S_ISREG(st.st_mode):
            raise WorktreePrepError(f"include {rel!r}: is no longer a regular file")
        mode = 0o600 if _SECRET_NAME_RE.search(PurePosixPath(rel).name) else st.st_mode & 0o777
        try:
            dst = _open_beneath(
                worktree, rel, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, create=True
            )
        except OSError as exc:
            raise WorktreePrepError(f"include {rel!r}: cannot create the copy ({exc})") from exc
        try:
            copied = 0
            content = hashlib.sha256()
            while chunk := os.read(src, _COPY_CHUNK):
                copied += len(chunk)
                if copied > budget:
                    raise _budget_error(limit)
                content.update(chunk)
                view = memoryview(chunk)
                while view:
                    view = view[os.write(dst, view) :]
            if digest is not None:
                name = rel.encode("utf-8", "surrogateescape")
                digest.update(len(name).to_bytes(4, "big") + name + content.digest())
            if hasattr(os, "fchmod"):
                os.fchmod(dst, mode)
            else:  # Windows before Python 3.13
                os.chmod(worktree.joinpath(*rel.split("/")), mode)
        finally:
            os.close(dst)
    finally:
        os.close(src)
    return copied


async def prepare_worktree(
    info: WorktreeInfo,
    config: WorktreePrepConfig,
    *,
    budget_bytes: int = DEFAULT_INCLUDE_BUDGET_BYTES,
    main: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Copy ``include`` and link ``shared_dirs`` from the main checkout into *info*.

    *main* is the main checkout (:func:`main_checkout`), ``info.repo_root``
    when not given; whether a path is ignored is asked there too.

    Every path must exist in the main checkout without a symlink on the way,
    be ignored by git there and not tracked (a tracked file is in the worktree
    already), and must not exist in the new worktree yet. ``include`` copies
    regular files (symlinks inside a copied directory are skipped), at most
    *budget_bytes* in all, files whose name looks like a secret with mode 0600;
    ``shared_dirs`` become symlinks to the main checkout's directories, so what
    the harness writes there lands in the main checkout. A copy or link that
    would show up as an untracked file in the worktree is refused. Nothing is
    run here; the caller runs ``setup`` (after its approval) before the
    harness starts. Raises :class:`WorktreePrepError`; the caller removes the
    worktree, which removes whatever was copied.
    """
    main = Path(os.path.realpath(main if main is not None else info.repo_root))
    worktree = Path(os.path.realpath(info.path))
    planned: list[tuple[str, Path, list[tuple[Path, int]]]] = []
    total = 0
    skipped = 0
    for rel in config.include:
        source = await _check_source(main, rel, where="include")
        files, skipped_here = _include_plan(source)
        skipped += skipped_here
        total += sum(size for _path, size in files)
        if total > budget_bytes:
            raise _budget_error(budget_bytes)
        planned.append((rel, source, files))
    shared: list[tuple[str, Path]] = []
    for rel in config.shared_dirs:
        source = await _check_source(main, rel, where="shared_dirs")
        if not source.is_dir():
            raise WorktreePrepError(f"shared_dirs {rel!r}: is not a directory")
        shared.append((rel, source))

    copied: list[dict[str, Any]] = []
    total = 0
    digest = hashlib.sha256()
    for rel, _source, files in planned:
        _target_in(worktree, rel, where="include")
        copied_here = 0
        for path, _size in sorted(files):
            size = _copy_file(
                main,
                worktree,
                path.relative_to(main).as_posix(),
                budget=budget_bytes - total,
                limit=budget_bytes,
                digest=digest,
            )
            copied_here += size
            total += size
        if not await _ignored(worktree, rel):
            raise WorktreePrepError(
                f"include {rel!r}: the copy is not ignored by git in the worktree (the base "
                "ref's .gitignore differs), so it would show up as a change"
            )
        copied.append({"path": rel, "files": len(files), "bytes": copied_here})
    for rel, source in shared:
        target = _target_in(worktree, rel, where="shared_dirs")
        if not await _ignored(worktree, rel):
            raise WorktreePrepError(
                f"shared_dirs {rel!r}: a link at this path is not ignored by git in the "
                f"worktree, so it would show up as a change. Ignore it without a trailing "
                f"slash (for example '/{rel}' rather than '{rel}/') in .gitignore."
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(source, target, target_is_directory=True)
        except OSError as exc:
            raise WorktreePrepError(f"shared_dirs {rel!r}: cannot create the link ({exc})") from exc
    prep: dict[str, Any] = {
        "sources": list(config.sources),
        "copied": copied,
        "copied_bytes": total,
        # What was copied, path and content: a setup approval holds for these bytes.
        "copied_sha256": digest.hexdigest(),
        "shared_dirs": [rel for rel, _source in shared],
        "skipped_links": skipped,
        "setup": None,
    }
    log.info(
        "acp.worktree.prepared",
        path=info.path,
        copied=len(copied),
        copied_bytes=total,
        shared=len(shared),
    )
    return prep


def setup_record(config: WorktreePrepConfig) -> dict[str, Any] | None:
    """The ``setup`` entry of a prep record before the command has run."""
    if not config.setup:
        return None
    return {
        "command": config.setup,
        "timeout_s": config.setup_timeout_s,
        "status": "pending",
    }


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill the setup shell and its process group (what it started in the background
    too, which may still hold the output pipe after the shell exited)."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        elif proc.returncode is None:
            proc.kill()


async def run_setup(
    command: str,
    cwd: str | os.PathLike[str],
    *,
    timeout_s: float,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run a worktree's setup *command* in a shell in *cwd*; never raises for its failure.

    ``status`` is ``ok``, ``failed`` (non-zero exit or it could not start) or
    ``timeout``; ``tail`` holds the last :data:`SETUP_TAIL_LINES` lines of its
    combined output. When it ends, times out or is cancelled its process group
    is killed, so what it left running in that group does not outlive it
    (cancellation re-raises). A process that leaves the group (``setsid``, a
    daemon that double-forks) is not reached, as with ``exec_command``.
    """
    started = time.monotonic()
    lines: deque[str] = deque(maxlen=SETUP_TAIL_LINES)
    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=os.fspath(cwd),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=dict(env) if env is not None else None,
            start_new_session=os.name == "posix",
        )
    except OSError as exc:
        return {
            "status": "failed",
            "exit_code": None,
            "duration_s": 0.0,
            "tail": f"could not start the setup command: {exc}",
        }

    async def _drain() -> None:
        assert proc.stdout is not None
        pending = b""
        while chunk := await proc.stdout.read(65536):
            pending += chunk
            *complete, pending = pending.split(b"\n")
            for raw in complete:
                lines.append(raw.decode("utf-8", "replace").rstrip("\r")[:_TAIL_LINE_CHARS])
            pending = pending[-_TAIL_LINE_CHARS * 4 :]
        if pending:
            lines.append(pending.decode("utf-8", "replace").rstrip("\r")[:_TAIL_LINE_CHARS])
        await proc.wait()

    status = "ok"
    try:
        async with asyncio.timeout(timeout_s):
            await _drain()
    except TimeoutError:
        status = "timeout"
        _kill_tree(proc)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5.0)
    except BaseException:
        _kill_tree(proc)
        raise
    # Success included: whatever it left running in the background (a watcher,
    # a daemon) does not outlive it. The group id stays taken while any member
    # lives, so this reaches only what the command started.
    _kill_tree(proc)
    exit_code = proc.returncode
    if status == "ok" and exit_code != 0:
        status = "failed"
    return {
        "status": status,
        "exit_code": exit_code,
        "duration_s": round(time.monotonic() - started, 1),
        "tail": "\n".join(lines)[-_TAIL_MAX_CHARS:],
    }
