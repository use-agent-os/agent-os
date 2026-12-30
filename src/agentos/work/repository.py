"""A bare git repository the gateway keeps for the configured GitHub repository.

A change is written in a plain folder without a ``.git`` of its own. This
module fetches the base, writes a commit out as such a folder, turns the folder
back into a commit, shows the difference and pushes that one commit.

What the folder holds is untrusted, so nothing in it may start a program or
change what git does:

* Every git call names ``--git-dir``, ``--work-tree`` and an index outside the
  folder. Submodules, which git would go into, are marked so that it does not.
* ``config`` and ``info/attributes`` are written from constants before every
  call. The attributes win over any ``.gitattributes`` in the folder: no filter
  runs, and what is stored is byte for byte what the file holds.
* git's environment is built from nothing. ``HOME`` is no folder at all, as git
  sends a login from ``~/.netrc`` before it asks the credential helper.
* Links, submodules, nested repositories, binary files and Git LFS pointers are
  refused when they are new, changed or moved: the owner could not review them.
  All but a submodule may be deleted.

Every process has a time limit and an output limit. One that passes a limit, or
whose caller is cancelled, is killed with its whole process group. Files are
touched in worker threads. An error carries fixed words only, never git's own
text or a path.

Standard library only. One :class:`Repository` per repository and process: it
clears away what a killed git left behind before it writes. A folder is refused
when a link leads to the place it is in, so callers resolve the state folder
first. A thread that deletes or looks at files goes on after its caller was
cancelled: use a new folder name then.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import re
import shlex
import shutil
import signal
import stat
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any, Final

# Reason words of a ticket or a publishing step.
FETCH_FAILED: Final = "fetch_failed"
REPOSITORY_TOO_LARGE: Final = "repository_too_large"
NO_CHANGE: Final = "no_change"
CHANGE_TOO_LARGE: Final = "change_too_large"
NOT_REVIEWABLE: Final = "change_not_reviewable"
BRANCH_MOVED: Final = "publish_branch_moved"
PUSH_REFUSED: Final = "publish_refused"
#: The push brings a workflow file, and the login has no leave to write one.
WORKFLOW_REFUSED: Final = "publish_workflow_refused"
# Failures that say nothing about the change; trying again may work.
PUSH_FAILED: Final = "push_failed"
GIT_NOT_FOUND: Final = "git_not_found"
GIT_FAILED: Final = "git_failed"
STORAGE_FAILED: Final = "storage_failed"
#: Asked for the patch of a file that the change does not touch.
FILE_NOT_CHANGED: Final = "file_not_changed"
TIMED_OUT: Final = "timed_out"
OUTPUT_TOO_LARGE: Final = "output_too_large"

# What makes a change not reviewable (``RepositoryError.detail``).
LINK: Final = "link"
SUBMODULE: Final = "submodule"
NESTED_REPOSITORY: Final = "nested_repository"
SPECIAL_FILE: Final = "special_file"
BINARY: Final = "binary"
LFS_POINTER: Final = "lfs_pointer"
#: One that is ``.git`` on another system, or that git refuses for a reason like it.
FORBIDDEN_NAME: Final = "forbidden_name"
PATH_TOO_LONG: Final = "path_too_long"
#: Why a push was refused here: it would publish a commit nobody named.
OTHER_PARENT: Final = "other_parent"

#: Files one change may touch.
MAX_CHANGED_FILES = 100
#: Files and bytes of one version of the repository, written out.
MAX_TREE_FILES = 50_000
MAX_TREE_BYTES = 1024 * 1024 * 1024
#: Bytes of the whole history, packed as git keeps it.
MAX_PACK_BYTES = 2 * 1024 * 1024 * 1024
#: The longest patch :meth:`Repository.diff` answers with.
MAX_PATCH_BYTES = 4 * 1024 * 1024

LOCAL_TIMEOUT_S = 120.0
FETCH_TIMEOUT_S = 600.0
#: A push looks before and after: two minutes at most for all three.
LOOK_TIMEOUT_S = 20.0
PUSH_TIMEOUT_S = 75.0
#: How long a killed git may take to go away.
END_TIMEOUT_S = 5.0
#: How often the size of a running fetch is looked at.
WATCH_INTERVAL_S = 1.0
#: An index older than this belongs to a gateway that is gone.
_STALE_S = 3600.0

_MAX_LISTING_BYTES = 32 * 1024 * 1024
_MAX_STDERR_BYTES = 64 * 1024

#: The object format and the bare repository are said here, not left to the
#: defaults of the git that happens to be installed.
_CONFIG = "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = true\n"
_ATTRIBUTES = "* -text -eol -filter -ident -working-tree-encoding !diff !merge\n"
_HEAD = "ref: refs/heads/none\n"

#: Said on every command line as well, where no file can change it.
_SETTINGS: tuple[str, ...] = (
    f"core.hooksPath={os.devnull}",
    "core.fsmonitor=false",
    f"core.attributesFile={os.devnull}",
    f"core.excludesFile={os.devnull}",
    "core.autocrlf=false",
    "core.fileMode=true",
    "core.symlinks=true",
    "core.ignoreCase=false",
    "core.precomposeUnicode=false",
    "core.protectHFS=true",
    "core.protectNTFS=true",
    "core.quotePath=false",
    # A commit the database calls ready must still be there after a power cut.
    "core.fsync=committed",
    "gc.auto=0",
    "maintenance.auto=false",
    "commit.gpgSign=false",
    "push.gpgSign=false",
    # One pack per fetch: its size can be watched while it comes in.
    "fetch.unpackLimit=1",
    # An approval names one repository. A renamed one answers with a redirect.
    "http.followRedirects=false",
    # Ends a transfer in which nothing moves, also when the gateway is gone by then.
    "http.lowSpeedLimit=1",
    "http.lowSpeedTime=60",
    # Clears the list; the one helper follows it on network calls.
    "credential.helper=",
)

_PROXY_NAMES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
#: What git needs from the gateway's environment to reach the network.
_NETWORK_NAMES: tuple[str, ...] = (
    *_PROXY_NAMES,
    *(name.upper() for name in _PROXY_NAMES),
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH"),
)

_BASE_REF = "refs/agentos/base"
#: The login of a managed enterprise account has an underscore.
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}/(?!\.{1,2}\Z)[A-Za-z0-9._-]{1,100}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_WORK_REF = re.compile(r"refs/work/[A-Za-z0-9_-]{1,64}/[0-9]{1,9}")
#: The only branches that are ever written: never a repository's own.
_WORK_BRANCH = re.compile(r"agentos/[A-Za-z0-9][A-Za-z0-9-]{0,100}")

_NO_BLOB = "0" * 40
_LINK_MODE = "120000"
_SUBMODULE_MODE = "160000"
_STATUS: Mapping[str, str] = {"A": "added", "D": "deleted", "M": "modified", "T": "modified"}
_LFS = b"version https://git-lfs.github.com/spec/"
#: A pointer is smaller than this by its own specification.
_LFS_MAX_BYTES = 1024
_DIFF = ("diff-tree", "-r", "-M", "--full-index", "--no-ext-diff", "--no-textconv", "--no-color")
_BYTE_IN_TEXT = re.compile("⟦(?=[0-9A-F]{2}⟧)")
#: What the other side says when it does not want the commit. Anything else, such
#: as a lock or a full disk, may be gone the next time.
_NOT_WANTED = re.compile(rb"\[remote rejected\] \([^\n]*(?:declined|refusing to allow)")
#: One of those. GitHub looks at every workflow file that no other branch there has yet,
#: so also at those the repository changed since it was forked.
_NO_WORKFLOWS = re.compile(rb"\[remote rejected\] \(refusing to allow [^\n]* workflow")


class RepositoryError(Exception):
    """A step that failed. ``str()`` is fixed words, never git's text or a path."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code} ({detail})" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Author:
    """Who a commit names as its author and committer."""

    name: str
    email: str


@dataclass(frozen=True, slots=True)
class FileDiff:
    """One changed file with its patch, both as they are shown (:func:`shown`)."""

    path: str
    old_path: str | None
    #: ``added``, ``modified``, ``deleted`` or ``renamed``.
    status: str
    #: git's file modes, such as ``100644`` and ``100755``. ``None``: no such side.
    old_mode: str | None
    mode: str | None
    added: int
    removed: int
    #: git shows no text for it. Never in a :class:`Snapshot`.
    binary: bool
    text: str
    #: Bytes of the patch before it was made showable.
    size: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A folder as a commit, and what it changes against its parent."""

    commit: str
    files: tuple[FileDiff, ...]


@dataclass(frozen=True, slots=True)
class _Done:
    code: int
    stdout: bytes
    #: For this module to tell failures apart. It never leaves it.
    stderr: bytes


@dataclass(frozen=True, slots=True)
class _Entry:
    status: str
    old_mode: str
    mode: str
    old_blob: str
    blob: str
    old_path: bytes | None
    path: bytes
    added: int
    removed: int
    binary: bool


def shown(data: bytes) -> str:
    """*data* as text. A byte that is not UTF-8 becomes ``⟦FF⟧``.

    It can be read back without a doubt: where the text itself has such a
    marker, the marker's first character is written as its own three bytes.
    """
    text = data.decode("utf-8", "surrogateescape")
    text = _BYTE_IN_TEXT.sub("⟦E2⟧⟦9F⟧⟦A6⟧", text)
    return re.sub("[\udc80-\udcff]", lambda found: f"⟦{ord(found[0]) - 0xDC00:02X}⟧", text)


def work_ref(ticket_id: str, attempt: int) -> str:
    """The ref that keeps the commit of one attempt."""
    return f"refs/work/{ticket_id}/{attempt}"


def gh_login(gh: str, config_dir: str, base: Mapping[str, str] | None = None) -> str:
    """The credential helper that asks *gh* for the login kept in *config_dir*.

    git itself has no home folder; ``gh`` gets the real one back, with the
    session bus, as the login may be in the system keyring. The login goes to
    git through a pipe. Only ``get`` is passed on: git also says ``erase`` after
    a refused login, and that must not sign the account out.
    """
    source = os.environ if base is None else base
    keep = ("HOME", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
    names = {name: source[name] for name in keep if source.get(name)}
    names |= {"GH_CONFIG_DIR": config_dir, "GH_PROMPT_DISABLED": "1"}
    given = " ".join(f"{name}={shlex.quote(value)}" for name, value in names.items())
    command = f"{given} {shlex.quote(gh)} auth git-credential get"
    return f'!f() {{ test "$1" = get || exit 0; {command}; }}; f'


class Repository:
    """Fetches, exports, commits, shows and pushes for one ``owner/name``."""

    def __init__(
        self,
        root: Path,
        repo: str,
        *,
        address: str = "https://github.com",
        protocol: str = "https",
        login: str = "",
        max_pack_bytes: int = MAX_PACK_BYTES,
        local_timeout_s: float = LOCAL_TIMEOUT_S,
        fetch_timeout_s: float = FETCH_TIMEOUT_S,
        push_timeout_s: float = PUSH_TIMEOUT_S,
    ) -> None:
        """*root* is ``state/work/repos``, a protected folder.

        *address* is what ``owner/name.git`` is added to, and *protocol* the
        only one git may speak. *login* is a credential helper, as
        :func:`gh_login` makes it, asked for that address alone.
        """
        self.repo = _matching(_REPO, repo)
        self._address = address.rstrip("/")
        if not self._address.startswith(f"{protocol}://"):
            raise ValueError("the address must use the allowed protocol")
        # GitHub's names ignore letter case.
        self.git_dir = root.absolute() / f"{repo.lower()}.git"
        self._protocol = protocol
        self._login = login
        self._max_pack_bytes = max_pack_bytes
        self._local_timeout_s = local_timeout_s
        self._fetch_timeout_s = fetch_timeout_s
        self._push_timeout_s = push_timeout_s
        #: Held by whoever writes refs or objects. Reading needs no lock.
        self._write_lock = asyncio.Lock()

    # ── the remote side ──────────────────────────────────────────────────────

    async def default_branch(self) -> str:
        """The branch the repository itself calls its default."""
        with _said_as(FETCH_FAILED):
            answer = await self._look("--symref", self._url(self.repo), "HEAD")
        for line in answer.splitlines():
            target, _, name = line.partition(b"\t")
            if name == b"HEAD" and target.startswith(b"ref: refs/heads/"):
                return target.removeprefix(b"ref: refs/heads/").decode("utf-8", "replace")
        raise RepositoryError(FETCH_FAILED)

    async def fetch(self, branch: str) -> str:
        """Fetch the whole history of *branch* and return the commit it is at."""
        source = f"refs/heads/{branch}"
        async with self._writing():
            with _said_as(FETCH_FAILED):
                await self._git("check-ref-format", source)
                await self._git(
                    *("fetch", "--quiet", "--no-tags", "--no-recurse-submodules"),
                    *(self._url(self.repo), f"+{source}:{_BASE_REF}"),
                    network=True,
                    timeout_s=self._fetch_timeout_s,
                    watch=self._watch_size,
                )
                await self._watch_size()
                return await self._resolve(f"{_BASE_REF}^{{commit}}")

    async def push(self, commit: str, repo: str, branch: str, *, parent: str) -> bool:
        """Put *commit* on *branch* of *repo*; ``False`` when it was there already.

        *parent* is the public commit it may build on. The history goes along, so
        a commit on top of anything else is refused: it would publish that too.
        Never forced, and only to an ``agentos/`` branch. A branch that is not at
        an ancestor of *commit* was moved by somebody else and stays as it is.
        """
        _matching(_COMMIT, commit)
        _matching(_COMMIT, parent)
        target = f"refs/heads/{_matching(_WORK_BRANCH, branch)}"
        url = self._url(_matching(_REPO, repo))
        why, answer = "", b""
        with _said_as(PUSH_FAILED):
            line = _line(await self._git("rev-list", "--parents", "--max-count=1", commit))
            if line.split() != [commit, parent]:
                raise RepositoryError(PUSH_REFUSED, OTHER_PARENT)
            there = await self._remote_commit(url, target)
            if there == commit:
                return False
            if there is not None:
                known = _COMMIT.fullmatch(there) is not None
                behind = ("merge-base", "--is-ancestor", there, commit)
                if not known or (await self._call(*behind)).code:
                    raise RepositoryError(BRANCH_MOVED)
            try:
                done = await self._call(
                    *("push", "--porcelain", "--no-verify", "--no-follow-tags", "--no-signed"),
                    *("--no-recurse-submodules", url, f"{commit}:{target}"),
                    network=True,
                    timeout_s=self._push_timeout_s,
                )
                if done.code == 0:
                    return True
                answer = done.stdout
            except RepositoryError as exc:
                if exc.code != TIMED_OUT:
                    raise
                why = exc.code
            final = PUSH_REFUSED if _NOT_WANTED.search(answer) else None
            if _NO_WORKFLOWS.search(answer):
                final = WORKFLOW_REFUSED
            if b"[rejected]" in answer:
                final = BRANCH_MOVED
            # The other side may have finished what this side gave up on.
            try:
                if await self._remote_commit(url, target) == commit:
                    return True
            except RepositoryError:
                if final is None:
                    raise
        raise RepositoryError(final or PUSH_FAILED, why)

    async def _remote_commit(self, url: str, target: str) -> str | None:
        """Where the branch *target* is at *url*, or ``None`` when there is none."""
        for line in (await self._look(url, target)).splitlines():
            sha, _, name = line.partition(b"\t")
            if name == target.encode():
                return sha.decode("ascii", "replace")
        return None

    async def _look(self, *args: str) -> bytes:
        return await self._git("ls-remote", *args, network=True, timeout_s=LOOK_TIMEOUT_S)

    def _url(self, repo: str) -> str:
        return f"{self._address}/{repo}.git"

    async def _watch_size(self) -> None:
        if await _apart(_pack_bytes, self.git_dir) > self._max_pack_bytes:
            raise RepositoryError(REPOSITORY_TOO_LARGE)

    # ── a commit and a folder ────────────────────────────────────────────────

    async def files(self, commit: str) -> tuple[str, ...]:
        """The paths in *commit*, submodules left out."""
        listed = await self._tree(commit)
        paths = [path for mode, _size, path in listed if mode != _SUBMODULE_MODE]
        return await _apart(lambda: tuple(map(shown, paths)))

    async def export(self, commit: str, folder: Path) -> None:
        """Make *folder* hold the files of *commit* and nothing else.

        Whatever was there before is deleted. A submodule becomes an empty folder.
        """
        _matching(_COMMIT, commit)
        await self._outside(folder)
        # First, as git needs some room itself and this folder may be what took it.
        await remove_folder(folder)
        await self._tree(commit)
        await _apart(_new_folder, folder)
        async with self._index() as index:
            await self._git("read-tree", commit, index=index)
            await self._git("checkout-index", "--all", index=index, tree=folder)

    async def snapshot(
        self,
        folder: Path,
        *,
        parent: str,
        ref: str,
        author: Author,
        at: int,
        message: str,
        max_diff_bytes: int,
    ) -> Snapshot:
        """Commit what *folder* holds on top of *parent* and keep it under *ref*.

        Files a ``.gitignore`` names are part of it: what is in the folder is
        what the owner sees. *at* is the commit's time in seconds, so the same
        folder gives the same commit again. Nothing is kept of a change that is
        refused. Nobody may write in *folder* any more.
        """
        _matching(_COMMIT, parent)
        _matching(_WORK_REF, ref)
        await self._outside(folder)
        submodules = [path for mode, _, path in await self._tree(parent) if mode == _SUBMODULE_MODE]
        async with self._writing():
            async with self._all_or_nothing():
                async with self._index() as index:
                    await self._git("read-tree", parent, index=index)
                    await self._stage(folder, index, submodules)
                    tree = _line(await self._git("write-tree", index=index))
                entries = await self._entries(parent, tree)
                if not entries:
                    raise RepositoryError(NO_CHANGE)
                if len(entries) > MAX_CHANGED_FILES:
                    raise RepositoryError(CHANGE_TOO_LARGE)
                await self._refuse_unreadable(entries)
                patches = await self._patches(parent, tree, entries, max_diff_bytes)
                for entry, patch in zip(entries, patches, strict=True):
                    # git calls a file binary for its first 8,000 bytes only.
                    if entry.status != "D" and b"\0" in patch:
                        raise RepositoryError(NOT_REVIEWABLE, BINARY)
                when = f"@{at} +0000"
                commit = _line(
                    await self._git(
                        *("commit-tree", tree, "-p", parent),
                        stdin=message.encode("utf-8", "replace"),
                        extra={
                            f"GIT_{who}_{what}": value
                            for who in ("AUTHOR", "COMMITTER")
                            for what, value in (
                                ("NAME", author.name),
                                ("EMAIL", author.email),
                                ("DATE", when),
                            )
                        },
                    )
                )
            # Last, as nothing deletes the commit from here on: no ref, or a whole one.
            await self._git("update-ref", ref, commit)
        return Snapshot(commit, await _apart(_file_diffs, entries, patches))

    async def _stage(self, folder: Path, index: Path, submodules: Sequence[bytes]) -> None:
        """Put what *folder* holds into *index*, which has the parent's files."""
        if submodules:
            # git would open each of them, and start what is set up in there.
            marked = b"".join(path + b"\0" for path in submodules)
            mark = ("update-index", "-z", "--skip-worktree", "--stdin")
            await self._git(*mark, index=index, stdin=marked)
        await _apart(_look_over, folder, submodules)
        added = await self._call("add", "--all", "--force", index=index, tree=folder)
        if b"error: invalid path " in added.stderr:
            raise RepositoryError(NOT_REVIEWABLE, FORBIDDEN_NAME)
        if added.code:
            raise RepositoryError(GIT_FAILED)

    async def diff(self, old: str, new: str) -> tuple[FileDiff, ...]:
        """What *new* changes against *old*, file by file, renames recognised."""
        entries = await self._entries(_matching(_COMMIT, old), _matching(_COMMIT, new))
        patches = await self._patches(old, new, entries, MAX_PATCH_BYTES)
        return await _apart(_file_diffs, entries, patches)

    async def file_patch(
        self, parent_sha: str, commit_sha: str, path: str, *, old_path: str | None = None
    ) -> bytes:
        """The whole patch of one file, in the bytes git prints.

        *path* and *old_path* are those of its :class:`FileDiff`. Two names never
        have the same shown form, so they mean one file or none.
        """
        if not (_COMMIT.fullmatch(parent_sha) and _COMMIT.fullmatch(commit_sha)):
            raise RepositoryError(GIT_FAILED)

        def asked_for(entry: _Entry) -> bool:
            before = None if entry.old_path is None else shown(entry.old_path)
            return (shown(entry.path), before) == (path, old_path)

        both = (parent_sha, commit_sha)
        entries = await self._entries(*both)
        wanted = next(filter(asked_for, entries), None)
        if wanted is None:
            raise RepositoryError(FILE_NOT_CHANGED)
        names = [os.fsdecode(name) for name in (wanted.old_path, wanted.path) if name]
        # Where a file became a folder, its name stands for everything in there too.
        near = await self._entries(*both, *names)
        if wanted not in near:
            # Alone with those, git took another file for the one that was moved.
            near, names = entries, []
        patches = await self._patches(*both, near, MAX_PATCH_BYTES, *names)
        return patches[near.index(wanted)]

    # ── what is kept ─────────────────────────────────────────────────────────

    async def holds(self, *commits: str) -> bool:
        """Whether all of *commits* are here. git says so: they may be packed by now."""
        if not all(map(_COMMIT.fullmatch, commits)) or not await self._made():
            return False
        asked = "".join(f"{commit}\n" for commit in commits).encode()
        kinds = await self._git("cat-file", "--batch-check=%(objecttype)", stdin=asked)
        return kinds.split() == [b"commit"] * len(commits)

    async def kept(self) -> list[str]:
        """Every ref :meth:`snapshot` was given and :meth:`drop` was not."""
        if not await self._made():
            return []
        listed = await self._git("for-each-ref", "--format=%(refname)", "refs/work")
        return list(filter(_WORK_REF.fullmatch, listed.decode("ascii", "replace").split()))

    async def drop(self, ref: str) -> None:
        """Forget the commit kept under *ref*. One that is not there is fine."""
        _matching(_WORK_REF, ref)
        async with self._writing():
            await self._git("update-ref", "-d", ref)

    async def prune(self) -> None:
        """Delete every object that no ref leads to: what was only in dropped commits.

        git walks through all that is kept first, so this takes longer the more history
        there is. It deletes one file after another, of what nothing leads to. So one that
        is cut off harms nothing, and the next one deletes the rest.
        """
        if await self._made():
            async with self._writing():
                await self._git("prune", "--expire=now")

    async def _made(self) -> bool:
        """Whether there is a repository. Asking about none does not make one."""
        return await _apart(self.git_dir.is_dir)

    async def _tree(self, commit: str) -> list[tuple[str, int, bytes]]:
        """Mode, size and path of every file in *commit*, within the size limits."""
        _matching(_COMMIT, commit)
        with _said_as(REPOSITORY_TOO_LARGE, OUTPUT_TOO_LARGE):
            data = await self._git("ls-tree", "-r", "-l", "-z", "--full-tree", commit)
        found = await _apart(_parse_tree, data)
        if len(found) > MAX_TREE_FILES or sum(size for _, size, _ in found) > MAX_TREE_BYTES:
            raise RepositoryError(REPOSITORY_TOO_LARGE)
        return found

    async def _resolve(self, name: str) -> str:
        return _line(await self._git("rev-parse", "--verify", "--quiet", name))

    # ── the difference ───────────────────────────────────────────────────────

    async def _entries(self, old: str, new: str, *names: str) -> list[_Entry]:
        listing = ("--raw", "--numstat", "-z", old, new, "--", *names)
        return await _apart(_parse_entries, await self._git(*_DIFF, *listing))

    async def _patches(
        self, old: str, new: str, entries: Sequence[_Entry], limit: int, *names: str
    ) -> list[bytes]:
        """One patch for each of *entries*, which are all there is for *names*."""
        with _said_as(CHANGE_TOO_LARGE, OUTPUT_TOO_LARGE):
            data = await self._git(*_DIFF, "--patch", old, new, "--", *names, limit=limit)
        # Every line of a file starts with a space, ``+``, ``-`` or ``\`` in a
        # patch, and a line break in a name is escaped: no file can fake this.
        parts = [b"diff --git " + part for part in re.split(rb"(?m)^diff --git ", data)[1:]]
        # A file that became a link or the reverse is shown as two patches.
        counts = [2 if entry.status == "T" else 1 for entry in entries]
        if len(parts) != sum(counts):
            raise RepositoryError(GIT_FAILED)
        rest = iter(parts)
        return [b"".join(islice(rest, count)) for count in counts]

    async def _refuse_unreadable(self, entries: Sequence[_Entry]) -> None:
        """Refuse what the owner could not judge from the text of the patch."""
        for entry in entries:
            modes, stays = (entry.old_mode, entry.mode), entry.status != "D"
            if _SUBMODULE_MODE in modes:
                raise RepositoryError(NOT_REVIEWABLE, SUBMODULE)
            if stays and _LINK_MODE in modes:
                raise RepositoryError(NOT_REVIEWABLE, LINK)
            if stays and entry.binary:
                raise RepositoryError(NOT_REVIEWABLE, BINARY)
        kept = [entry for entry in entries if entry.status != "D"]
        blobs = {blob for entry in kept for blob in (entry.old_blob, entry.blob)} - {_NO_BLOB}
        if any(content.startswith(_LFS) for content in await self._small_blobs(blobs)):
            raise RepositoryError(NOT_REVIEWABLE, LFS_POINTER)

    async def _small_blobs(self, blobs: set[str]) -> list[bytes]:
        """The content of those of *blobs* that are small enough for an LFS pointer."""
        asked = "".join(f"{blob}\n" for blob in sorted(blobs)).encode()
        sizes = await self._git(
            "cat-file", "--batch-check=%(objectname) %(objectsize)", stdin=asked
        )
        small = [
            (name, int(size))
            for name, size in (line.split() for line in sizes.decode("ascii").splitlines())
            if int(size) <= _LFS_MAX_BYTES
        ]
        asked = "".join(f"{name}\n" for name, _size in small).encode()
        data = await self._git("cat-file", "--batch=", stdin=asked)
        found, start = [], 0
        for _name, size in small:
            # An empty first line, the content, a line break.
            found.append(data[start + 1 : start + 1 + size])
            start += size + 2
        return found

    # ── running git ──────────────────────────────────────────────────────────

    async def _git(self, *args: str, **how: Any) -> bytes:
        """One git call that has to work."""
        done = await self._call(*args, **how)
        if done.code:
            raise RepositoryError(GIT_FAILED)
        return done.stdout

    async def _call(
        self,
        *args: str,
        index: Path | None = None,
        tree: Path | None = None,
        stdin: bytes = b"",
        extra: Mapping[str, str] | None = None,
        network: bool = False,
        limit: int | None = None,
        timeout_s: float | None = None,
        watch: Callable[[], Awaitable[None]] | None = None,
    ) -> _Done:
        await _apart(self._prepare)
        path = _absolute_folders(os.environ.get("PATH", os.defpath))
        git = await _apart(shutil.which, "git", path=path)
        if git is None:
            raise RepositoryError(GIT_NOT_FOUND)
        settings = list(_SETTINGS)
        if network and self._login:
            settings.append(f"credential.{self._address}.helper={self._login}")
        environment = {
            "PATH": path,
            # Not an empty text: libcurl would look the home folder up instead.
            "HOME": os.devnull,
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_ALLOW_PROTOCOL": self._protocol if network else "",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_INDEX_FILE": str(index or self.git_dir / "tmp" / "no-index"),
            # A file called ``commondir`` could name another config, a ref below
            # ``refs/replace`` show another commit than the one that is pushed.
            "GIT_COMMON_DIR": str(self.git_dir),
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_GRAFT_FILE": os.devnull,
            **(extra or {}),
        }
        if network:
            environment |= {name: os.environ[name] for name in _NETWORK_NAMES if name in os.environ}
        return await _run(
            [
                git,
                f"--git-dir={self.git_dir}",
                f"--work-tree={tree or self.git_dir / 'empty'}",
                "--literal-pathspecs",
                *(part for setting in settings for part in ("-c", setting)),
                *args,
            ],
            cwd=self.git_dir,
            environment=environment,
            stdin=stdin,
            limit=limit or _MAX_LISTING_BYTES,
            timeout_s=timeout_s or self._local_timeout_s,
            watch=watch,
        )

    def _prepare(self) -> None:
        """Make the repository, or put its fixed files back. Blocking.

        Made by hand and not with ``git init``: nothing here depends on
        templates or on what the installed git takes for a default, and there
        is no half-made repository to recover from.
        """
        for name in ("objects/pack", "refs", "info", "tmp", "empty"):
            (self.git_dir / name).mkdir(parents=True, exist_ok=True)
        os.chmod(self.git_dir, 0o700)
        for name, text in (("HEAD", _HEAD), ("config", _CONFIG), ("info/attributes", _ATTRIBUTES)):
            handle, temporary = tempfile.mkstemp(dir=self.git_dir / "tmp")
            with os.fdopen(handle, "w", encoding="ascii") as file:
                file.write(text)
            os.replace(temporary, self.git_dir / name)
        # It would make the repository a shallow one, which cannot push.
        (self.git_dir / "shallow").unlink(missing_ok=True)

    @contextlib.asynccontextmanager
    async def _writing(self) -> AsyncIterator[None]:
        """Alone with the refs and objects, without the leftovers of a killed git."""
        async with self._write_lock:
            await _to_its_end(_clear_leftovers, self.git_dir)
            try:
                yield
            except BaseException:
                # What a stopped fetch had so far can be gigabytes.
                await _to_its_end(_clear_leftovers, self.git_dir)
                raise

    @contextlib.asynccontextmanager
    async def _all_or_nothing(self) -> AsyncIterator[None]:
        """Delete the objects that were added inside when it ends with an error."""
        known = await _apart(_objects, self.git_dir)
        try:
            yield
        except BaseException:
            await _to_its_end(_delete_objects_but, self.git_dir, known)
            raise

    @contextlib.asynccontextmanager
    async def _index(self) -> AsyncIterator[Path]:
        """A new index in a folder of its own, away from the files it lists."""
        await _apart(self._prepare)
        folder = Path(await _apart(tempfile.mkdtemp, "", "", self.git_dir / "tmp"))
        try:
            yield folder / "index"
        finally:
            await _apart(_remove, folder)

    async def _outside(self, folder: Path) -> None:
        """Refuse a folder that is not a place for files only."""
        if not folder.is_absolute() or ".." in folder.parts or folder == Path(folder.anchor):
            raise ValueError("the folder must be named in full")
        if self.git_dir.is_relative_to(folder) or folder.is_relative_to(self.git_dir):
            raise ValueError("the folder and the repository must not contain each other")
        await _apart(_in_its_own_place, folder)


async def remove_folder(folder: Path) -> None:
    """Delete *folder* and everything in it. A link goes, not what it leads to.

    To delete what is in ``trees``, name ``trees`` itself: it may be a link too.
    """
    await _apart(_in_its_own_place, folder)
    await _apart(_remove, folder)


def _in_its_own_place(folder: Path) -> None:
    """Refuse a folder that lies behind a link: what is there may be the owner's."""
    if os.path.realpath(folder.parent) != str(folder.parent):
        raise RepositoryError(STORAGE_FAILED, LINK)


async def _apart[**P, T](work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Do blocking *work* in a thread. Of an ``OSError`` only its name is kept.

    Its text would name a file, and whoever wrote the change chose that name.
    """
    try:
        return await asyncio.to_thread(work, *args, **kwargs)
    except OSError as exc:
        raise RepositoryError(STORAGE_FAILED, errno.errorcode.get(exc.errno or 0, "")) from None


async def _to_its_end(work: Callable[..., object], *args: object) -> None:
    """Do blocking *work* in a thread and wait for it, also when cancelled meanwhile.

    For deleting under the write lock: whoever gets it next may write the same files.
    """
    doing, cancelled = asyncio.ensure_future(_apart(work, *args)), False
    while not doing.done():
        try:
            await asyncio.wait({doing})
        except asyncio.CancelledError:
            cancelled = True
    failed = doing.exception()
    if cancelled:
        raise asyncio.CancelledError
    if failed is not None:
        raise failed


@contextlib.contextmanager
def _said_as(
    code: str, *causes: str, default: tuple[str, ...] = (GIT_FAILED, TIMED_OUT, OUTPUT_TOO_LARGE)
) -> Iterator[None]:
    """Turn a failure that only says how git ended into the reason word *code*."""
    try:
        yield
    except RepositoryError as exc:
        if exc.code not in (causes or default):
            raise
        raise RepositoryError(code, exc.code) from None


def _new_folder(folder: Path) -> None:
    folder.mkdir(0o700, parents=True)


def _remove(folder: Path) -> None:
    """Delete *folder* by descriptor, never by a path into it, which may be too long.

    It goes down into one folder at a time and back up through ``..``, so depth does
    not matter and at most three files are open. Nothing is moved or written, so it
    works on a full disk too. The modes of the folders do not matter either: a check
    may have taken the rights to them away.
    """
    if not os.path.lexists(folder):
        return
    if folder.is_symlink() or not folder.is_dir():
        folder.unlink()
        return
    os.chmod(folder, 0o700)
    how = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.open(folder, how)
    try:
        # For each folder above: which one it is, what is left in it, and the name
        # of the one below that is being emptied.
        above: list[tuple[tuple[int, int], list[str], str]] = []
        left = _delete_files(current)
        while left or above:
            if left:
                name = left.pop()
                inner = os.open(name, how, dir_fd=current)
                above.append((_identity(current), left, name))
                current = _instead_of(current, inner)
                left = _delete_files(current)
            else:
                expected, left, name = above.pop()
                current = _instead_of(current, os.open("..", how, dir_fd=current))
                if _identity(current) != expected:  # somebody moved the folder away
                    raise OSError(errno.ESTALE, os.strerror(errno.ESTALE))
                os.rmdir(name, dir_fd=current)
    finally:
        os.close(current)
    os.rmdir(folder)


def _identity(folder: int) -> tuple[int, int]:
    about = os.fstat(folder)
    return about.st_dev, about.st_ino


def _instead_of(old: int, new: int) -> int:
    os.close(old)
    return new


def _delete_files(folder: int) -> list[str]:
    """Delete all but the folders in the open *folder*. Their names, each opened up."""
    folders = []
    with os.scandir(folder) as listed:
        for item in listed:
            if item.is_dir(follow_symlinks=False):
                os.chmod(item.name, 0o700, dir_fd=folder)
                folders.append(item.name)
            else:
                os.unlink(item.name, dir_fd=folder)
    return folders


def _look_over(folder: Path, submodules: Sequence[bytes]) -> None:
    """Refuse what git would leave out or take for a repository. Blocking."""
    if folder.is_symlink() or not folder.is_dir():
        raise RepositoryError(GIT_FAILED)
    for path in submodules:
        inner = os.path.join(os.fsencode(folder), path)
        # git is told not to look there, so it would not say that anything changed.
        if os.path.islink(inner) or not os.path.isdir(inner) or os.listdir(inner):
            raise RepositoryError(NOT_REVIEWABLE, SUBMODULE)
    waiting, files, size = [str(folder)], 0, 0
    try:
        while waiting:
            with os.scandir(waiting.pop()) as listed:
                for item in listed:
                    # Also as other systems spell it: ``.GIT``, ``.git.`` and ``git~1``.
                    if item.name.casefold().rstrip(" .") in (".git", "git~1"):
                        raise RepositoryError(NOT_REVIEWABLE, NESTED_REPOSITORY)
                    about = item.stat(follow_symlinks=False)
                    if stat.S_ISDIR(about.st_mode):
                        waiting.append(item.path)
                    elif not (stat.S_ISREG(about.st_mode) or stat.S_ISLNK(about.st_mode)):
                        raise RepositoryError(NOT_REVIEWABLE, SPECIAL_FILE)
                    else:
                        files, size = files + 1, size + about.st_size
            if files > MAX_TREE_FILES + MAX_CHANGED_FILES or size > MAX_TREE_BYTES:
                raise RepositoryError(CHANGE_TOO_LARGE)
    except OSError as exc:
        if exc.errno == errno.ENAMETOOLONG:
            raise RepositoryError(NOT_REVIEWABLE, PATH_TOO_LONG) from None
        raise


def _clear_leftovers(git_dir: Path) -> None:
    """Remove the locks and half-written files a killed git left. Blocking."""
    leftovers = [
        *git_dir.glob("*.lock"),
        *(git_dir / "refs").rglob("*.lock"),
        *(git_dir / "objects").glob("*/tmp_*"),
    ]
    for path in leftovers:
        _remove(path)
    with contextlib.suppress(FileNotFoundError):
        for path in (git_dir / "tmp").iterdir():
            with contextlib.suppress(FileNotFoundError):
                if time.time() - path.lstat().st_mtime > _STALE_S:
                    _remove(path)


def _objects(git_dir: Path) -> set[Path]:
    return set((git_dir / "objects").glob("*/*"))


def _delete_objects_but(git_dir: Path, known: set[Path]) -> None:
    for path in _objects(git_dir) - known:
        path.unlink(missing_ok=True)


def _pack_bytes(git_dir: Path) -> int:
    size = 0
    for path in (git_dir / "objects" / "pack").iterdir():
        with contextlib.suppress(FileNotFoundError):
            size += path.lstat().st_size
    return size


def _absolute_folders(path: str) -> str:
    """*path* without entries that depend on the current folder."""
    return os.pathsep.join(part for part in path.split(os.pathsep) if os.path.isabs(part))


def _matching(pattern: re.Pattern[str], value: str) -> str:
    """*value*, if it has the one form that may become an argument of git."""
    if not pattern.fullmatch(value):
        raise ValueError("not a value git may be called with")
    return value


def _line(data: bytes) -> str:
    return data.decode("ascii").strip()


def _parse_tree(data: bytes) -> list[tuple[str, int, bytes]]:
    """Read ``ls-tree -r -l -z``. A submodule has no size; an object that is gone, a word."""
    found = []
    for line in data.split(b"\0")[:-1]:
        about, _, path = line.partition(b"\t")
        mode, _kind, _sha, size = about.decode("ascii").split()
        if not size.isdigit() and size != "-":
            raise RepositoryError(GIT_FAILED)
        found.append((mode, int(size) if size != "-" else 0, path))
    return found


def _parse_entries(data: bytes) -> list[_Entry]:
    """Read ``--raw --numstat -z``: first every file's modes, then every file's counts."""
    fields = iter(data.split(b"\0")[:-1])
    changed: list[tuple[list[str], bytes | None, bytes]] = []
    counts: list[tuple[bytes, bytes]] = []
    for field in fields:
        if field.startswith(b":"):
            about = field[1:].decode("ascii").split()
            path = next(fields)
            old_path = None
            if about[4].startswith("R"):
                old_path, path = path, next(fields)
            changed.append((about, old_path, path))
        else:
            added, removed, name = field.split(b"\t", 2)
            if not name:  # a rename: both names follow
                next(fields)
                next(fields)
            counts.append((added, removed))
    if len(changed) != len(counts):
        raise RepositoryError(GIT_FAILED)
    return [
        _Entry(
            status=about[4][0],
            old_mode=about[0],
            mode=about[1],
            old_blob=about[2],
            blob=about[3],
            old_path=old_path,
            path=path,
            added=0 if added == b"-" else int(added),
            removed=0 if removed == b"-" else int(removed),
            binary=added == b"-",
        )
        for (about, old_path, path), (added, removed) in zip(changed, counts, strict=True)
    ]


def _file_diffs(entries: Sequence[_Entry], patches: Sequence[bytes]) -> tuple[FileDiff, ...]:
    return tuple(map(_file_diff, entries, patches))


def _file_diff(entry: _Entry, patch: bytes) -> FileDiff:
    return FileDiff(
        path=shown(entry.path),
        old_path=None if entry.old_path is None else shown(entry.old_path),
        status="renamed" if entry.status == "R" else _STATUS[entry.status],
        old_mode=None if entry.status == "A" else entry.old_mode,
        mode=None if entry.status == "D" else entry.mode,
        added=entry.added,
        removed=entry.removed,
        binary=entry.binary,
        text=shown(patch),
        size=len(patch),
    )


async def _run(
    argv: Sequence[str],
    *,
    cwd: Path,
    environment: Mapping[str, str],
    stdin: bytes,
    limit: int,
    timeout_s: float,
    watch: Callable[[], Awaitable[None]] | None,
) -> _Done:
    """Run *argv* in a process group of its own, which is killed if this ends early."""
    starting = asyncio.ensure_future(
        asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=dict(environment),
            start_new_session=True,
        )
    )
    # The process can run before asyncio hands it over. Cancelled in between, asyncio
    # kills at most the process and not its group, or waits until it ends by itself.
    # So the start is waited for, and the group is killed below like any other.
    cancelled = False
    while not starting.done():
        try:
            await asyncio.wait({starting})
        except asyncio.CancelledError:
            cancelled = True
    try:
        proc = starting.result()
    except OSError:
        if cancelled:
            raise asyncio.CancelledError from None
        raise RepositoryError(GIT_FAILED) from None

    def kill() -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)

    talk = asyncio.gather(
        _keep(proc.stdout, limit, kill),
        _keep(proc.stderr, _MAX_STDERR_BYTES),
        _send(proc.stdin, stdin),
        proc.wait(),
    )
    clock = asyncio.get_running_loop().time
    end = clock() + timeout_s
    try:
        if cancelled:
            raise asyncio.CancelledError
        while not talk.done() and (left := end - clock()) > 0:
            await asyncio.wait({talk}, timeout=min(left, WATCH_INTERVAL_S) if watch else left)
            if watch is not None and not talk.done():
                await watch()
    finally:
        finished = talk.done()
        if not finished:
            # Out of time, cancelled, or grown too large. The readers go on until
            # the pipes are closed: an unread pipe keeps ``wait()`` from returning.
            kill()
            await asyncio.wait({talk}, timeout=END_TIMEOUT_S)
            talk.cancel()
            await asyncio.wait({talk})
    if not finished:
        raise RepositoryError(TIMED_OUT)
    stdout, stderr, _sent, code = talk.result()
    if len(stdout) > limit:
        raise RepositoryError(OUTPUT_TOO_LARGE)
    return _Done(code, stdout, stderr)


async def _keep(
    stream: asyncio.StreamReader | None, limit: int, over: Callable[[], None] | None = None
) -> bytes:
    """Read *stream* to its end and keep the start. Past *limit*, *over* is called."""
    kept = bytearray()
    while stream is not None and (chunk := await stream.read(65_536)):
        if len(kept) <= limit:
            kept += chunk
            if len(kept) > limit and over is not None:
                over()
    return bytes(kept)


async def _send(stream: asyncio.StreamWriter | None, data: bytes) -> None:
    if stream is None:
        return
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        stream.write(data)
        await stream.drain()
    stream.close()
