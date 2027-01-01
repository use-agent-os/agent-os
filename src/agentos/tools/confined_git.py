"""Git for a turn that is confined to its workspace.

Such a turn reads files in its workspace and nowhere else, but git decides for
itself where a repository is and what to run there. It looks for one in the
folders above, and nearly everything a git directory holds can name a place
somewhere else: a link, a ``.git`` file, ``core.worktree``, a list of borrowed
objects, the names in the index. A repository's configuration also names
programs, and git runs them for ``status`` and ``diff`` as much as for
``commit``: a file system monitor, filters, diff drivers, hooks, whatever a
fetch of a missing object needs.

The workspace may hold a repository somebody else wrote, so nothing in it is
taken on its word, and what cannot be understood is refused, never skipped. The
repository is found here and named to git, and everything git would follow from
it is looked at first (:class:`_Look`). Of its settings those that name a
program or a file are replaced by the owner's own value or switched off
(:func:`confine`). Filters the owner configured for every repository, such as
Git LFS, keep working.

Which folders of a working tree are repositories git decides as well, by what
the index holds, what is ignored and what it accepts as one. So its answer is
checked too, before anybody sees it or a commit records it: each path git takes
for a repository has to be one that was looked at, or stand in the index as it
did before (:meth:`ConfinedGit.require_known`).

A workspace can hold places no tool reads for such a turn: credentials, and what
AgentOS keeps for itself. No repository there is used, and what a repository has
of them is left out of what git shows and adds (:meth:`_Look.trees`).

Three rules hold for every check. A name git prints is bytes, and the file
system is asked for those bytes: text made of them may be another name. A path
is resolved as the system does it, one link after the other, and never tidied
up as text first: ``link/..`` is not the folder the link is in. And what a
repository holds is read piece by piece and counted, so that looking at it
takes no longer than its size warrants.
"""

from __future__ import annotations

import asyncio
import bisect
import itertools
import os
import re
import stat
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentos.tools.types import SafeToolError

if TYPE_CHECKING:
    from agentos.sandbox.sensitive_paths import ProtectedPlaces

#: Runs ``git <args>`` in the folder ``cwd``, with the variables ``env`` besides
#: its own, and returns the bytes it printed.
GitReader = Callable[..., Awaitable[bytes]]


async def both(first: Awaitable[Any], second: Awaitable[Any]) -> tuple[Any, Any]:
    """What the two come to, run side by side. When one fails the other is stopped."""
    tasks = [asyncio.ensure_future(first), asyncio.ensure_future(second)]
    try:
        done = await asyncio.gather(*tasks)
        return done[0], done[1]
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@dataclass(frozen=True, slots=True)
class Repository:
    """A repository of which git follows nothing out of the workspace.

    All three are the places themselves, with no link on the way.
    """

    top: Path
    git_dir: Path
    common_dir: Path
    #: Whether git is sure to take it for one, and so to leave its folder alone.
    certain: bool = True
    #: The file git uses for its index here, when it is not its own one.
    index: Path | None = None

    @property
    def env(self) -> dict[str, str]:
        """The variables git needs to use it so. It takes the path from the top folder."""
        if self.index is None:
            return {}
        return {"GIT_INDEX_FILE": os.path.relpath(self.index, self.top)}


@dataclass(frozen=True, slots=True)
class ConfinedGit:
    """How a confined turn runs git in one repository."""

    repository: Repository
    #: The repositories in its folders that were looked at, by name.
    known: Mapping[bytes, Repository]
    #: The submodules in its index at that time, each with the commit it is at.
    recorded: frozenset[tuple[bytes, bytes]]
    #: Global options, put before the subcommand, in the folder the turn works in.
    options: tuple[str, ...]
    #: The same in the top folder, where ``ls-files`` lists the whole index.
    top_options: tuple[str, ...]
    #: Why a commit here is refused: it goes through something a confined turn
    #: does not run. ``None`` when it comes out as the repository means it.
    commit_needs: str | None
    #: What a status or a diff leaves out here, for whoever reads it.
    notes: tuple[str, ...]
    #: What no tool reads for this turn, and the folders to look from: this one
    #: and each other the history can belong to, where its files have the same
    #: names and are the same files.
    places: ProtectedPlaces
    trees: frozenset[Path]

    def require_known(
        self, listing: tuple[str, ...], listed: bytes
    ) -> list[tuple[bytes, Repository, bytes]]:
        """Refuse when git took a path for a repository that was not looked at.

        *listed* is what git printed for *listing* (:func:`listing_for`,
        :data:`INDEX_LISTING`). A submodule that is not checked out passes: it
        was in the index before, at the same commit, and there is nothing at its
        path for git to read. Only both together say so. That there is nothing
        is not enough: git can write down a repository under another name than
        that of its folder.

        Returned are the known ones that the index did not have at that commit
        before. A name does not say whose commit it is, so that is to be asked.
        """
        new: list[tuple[bytes, Repository, bytes]] = []
        for name, commits in _repositories_in(listing, listed):
            before = any((name, commit) in self.recorded for commit in commits)
            if name in self.known:
                if listing == INDEX_LISTING and not before:
                    new.append((name, self.known[name], commits[0]))
                continue
            folder = self.repository.top / _text(name)
            empty = _real(folder.parent) == folder.parent and not os.path.lexists(folder / ".git")
            if not (before and empty):
                raise unknown(name)
        return new


def refused(what: str) -> SafeToolError:
    return SafeToolError(
        f"git blocked: {what}. This turn is confined to its workspace, and so is git. The owner"
        " can lift that: with a mode for a scheduled job (--mode auto), or with"
        " workspace_strict = false for every turn."
    )


def refused_as_protected() -> SafeToolError:
    return SafeToolError(
        "git blocked: this leads to a protected place, which a turn confined to its workspace"
        " does not read through git either."
    )


#: Said when something was left out of an answer or a commit.
HIDDEN = "(protected files were left out)"


def leaving_out(names: Iterable[str], rest: Sequence[str]) -> list[str]:
    """The arguments that keep the paths *names* out of a command with the arguments *rest*."""
    more = [f":(top,literal,exclude){name}" for name in sorted(names)]
    if sum(map(len, more)) > _MAX_OPTION_BYTES:
        raise refused("too many protected files are in this answer to leave them out")
    return [*(["--"] if more and "--" not in rest else []), *more]


def unknown(name: bytes) -> SafeToolError:
    return refused(
        f"git takes {_shown(name)} for a repository that was not looked at (if it was made or"
        " changed just now, try again)"
    )


#: Said without a look at what is out there, whatever it is. git can have looked
#: before: a folder with nothing but ignored files and a ``.git`` that leads
#: outside is ignored as a whole only if no repository is there, so a refusal
#: can still tell that one is.
_KEPT_OUTSIDE = (
    "the repository is kept outside the workspace (a linked worktree works when the repository"
    " it belongs to is in the workspace too: the folder that holds both can be the workspace)"
)
#: One answer for both: git fails on an included file that is no settings file,
#: so two would say what is out there.
UNREADABLE_SETTINGS = (
    "git cannot read the settings of this repository, or they include a file outside the workspace"
)
_NOT_UNDERSTOOD = "a path in the repository cannot be understood"
UNREADABLE_INDEX = "git cannot read the index of this repository"
UNREADABLE_TREE = "git cannot read all folders of a commit in this repository"


# ── Names ───────────────────────────────────────────────────────────────────


def _text(name: bytes) -> str:
    """*name* for the system's own calls, which are handed these very bytes again.

    Refused where that cannot be: a name that is not UTF-8, on Windows. For
    people there is :func:`_shown`.
    """
    try:
        text = os.fsdecode(name)
        same = os.fsencode(text) == name
    except UnicodeError:
        same = False
    if not same:
        raise refused("a name in the repository is none that this system has")
    return text


def _shown(name: bytes) -> str:
    return name[:200].decode("utf-8", "replace")


def _steps(name: bytes) -> list[bytes]:
    return (name.replace(b"\\", b"/") if os.name == "nt" else name).split(b"/")


def _means_another(steps: Iterable[bytes]) -> bool:
    """Whether Windows reads a name of these *steps* as that of another file."""
    return os.name == "nt" and any(b":" in step or step != step.rstrip(b". ") for step in steps)


def _real(path: Path | str) -> Path:
    # Not Path.resolve, which raises for a link to itself before Python 3.13.
    return Path(os.path.realpath(path))


def _is_in(place: Path, folder: Path) -> bool:
    """Whether *place* is *folder* or something in it.

    As ``is_relative_to`` says it, but that makes every folder above *place*
    first, which takes longer than anything else here when the path is long.
    The parts are compared as they are: put together again, one with a colon in
    it would be a drive on Windows, and what is before it gone.
    """
    ours, theirs = place.parts[: len(folder.parts)], folder.parts
    if os.name == "nt":  # as Path compares them there
        return [part.lower() for part in ours] == [part.lower() for part in theirs]
    return ours == theirs


def _is_head(path: Path) -> bool:
    """Whether *path* is a ``HEAD`` every git accepts: a file with a branch or a commit."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        with open(path, "rb") as handle:
            head = handle.read(256).rstrip(b"\r\n")
    except OSError:
        return False
    commit = len(head) in {40, 64} and not head.translate(None, b"0123456789abcdef")
    return commit or (head.startswith(b"ref: refs/heads/") and head.isascii())


def _index_head(data: bytes) -> tuple[int, int]:
    """The version of an index file and how many entries it says it has; version 0 if it is none."""
    if len(data) < _INDEX_HEAD_BYTES or not data.startswith(b"DIRC"):
        return 0, 0
    return int.from_bytes(data[4:8]), int.from_bytes(data[8:12])


def _number(data: bytes, at: int) -> tuple[int, int]:
    """The number at *at*, seven bits in each byte as git writes a length, and where it ends."""
    value: int = data[at] & 0x7F
    while data[at] & 0x80:
        at += 1
        value = (value + 1 << 7) + (data[at] & 0x7F)
        if value >> 32:
            raise ValueError
    return value, at + 1


def _bitmap(data: bytes, at: int, end: int) -> int:
    """Where the bitmap at *at* ends: it says itself how many words it has."""
    at += 12 + 8 * int.from_bytes(data[at + 4 : at + 8])
    if at > end:
        raise ValueError
    return at


# ── Looking a repository over ───────────────────────────────────────────────

#: Said of a commit, or of what an index has from trees.
_TOO_MANY_NAMES = "a commit of the repository has too many files and folders, or too long paths"

#: Files and folders looked at for one tool call, half a second's worth, in git
#: directories and working trees together. More is refused, not looked at in part.
MAX_ENTRIES = 500_000
#: What following one path counts for at least (:meth:`_Look.follow`), and asking
#: git about one more repository.
_PATH_COST, _REPOSITORY_COST = 20, 1000
#: So many folders around a folder make it count for one more.
_DEEP = 20
#: What the folders named in the index may take in git's memory for one tool call,
#: and what one takes besides its path, about. Those of an ordinary repository
#: come to less than half of it when it has as many files as are looked at.
MAX_FOLDER_BYTES, _FOLDER_BYTES = 128 * 1024 * 1024, 64
#: How large the files of the index may be for one tool call, and how long the
#: names in them written out: twice as much as paths of 250 characters come to.
#: As much is read of the names in a commit.
MAX_INDEX_BYTES = 128 * 1024 * 1024
#: How many things git may make of the parts of an index behind its entries, of
#: up to 0.2 KB each: some three for a folder, and one for a file it does not track.
MAX_INDEX_PARTS = 2_000_000
#: Of how many kinds these parts may be. git has eight, and passes over any other.
_MAX_PART_KINDS = 100
#: How many files and folders a commit may have, and those in the index together
#: that stand for a folder with all that is in it.
MAX_TREE_NAMES = 500_000
#: The least an entry takes in an index file, and its head: the signature, the
#: version and how many entries there are.
_INDEX_ENTRY_BYTES, _INDEX_HEAD_BYTES = 62, 12
#: A folder in the part of an index that says which trees it was made of: its name,
#: how many entries it has (-1 if it is not known any more) and how many folders.
_SAVED_TREE = re.compile(rb"([^\0]*)\0(-1|\d{1,9}) (\d{1,9})\n")
#: A folder in what :func:`list_tree` returns, after the end of the name before it.
_FOLDER = re.compile(rb"(?:\A|\0)040000 tree ([0-9a-f]+)\t([^\0]*)")
_MAX_POINTER_BYTES = 64 * 1024
_MAX_SETTINGS_BYTES = 1024 * 1024
#: What can be ``core.worktree`` in a settings file, wherever git would see it.
_NAMED_TREE = re.compile(rb"worktree\s*=\s*\"?([^\r\n\";#]*)", re.IGNORECASE)
#: Longer than any path a system takes.
_MAX_PATH_BYTES = 4096
_MAX_SETTINGS = 50_000
#: What the names of tables in a reftable store are made of. git takes any
#: other name there for a path.
_TABLE_NAME_BYTES = b"0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ._-"


@dataclass(frozen=True, slots=True)
class _Settings:
    """What git reads in one repository: name to value, the last one given."""

    owner: dict[bytes, bytes]
    repository: dict[bytes, bytes]
    #: The hooks named in either (``hook.<name>.event`` may be given many times).
    hook_events: set[bytes]


@dataclass(slots=True)
class _Index:
    """What git takes from trees when it reads an index: of each its id, a tab and its path."""

    entries: int = 0
    #: The entries that stand for a folder outside a sparse checkout.
    folders: list[bytes] = field(default_factory=list)
    #: These, and before them what each file says of the trees it was made of, if that is
    #: still true for all of it. git folds the files outside a sparse checkout into such
    #: trees, so they are kept for no other.
    trees: dict[bytes, None] = field(default_factory=dict)
    is_sparse: bool = False


class _Look:
    """What one tool call looks at, and how much of it, before git runs."""

    def __init__(self, roots: tuple[Path, ...], protected: ProtectedPlaces) -> None:
        self._roots = roots
        self.protected = protected
        self._left = MAX_ENTRIES
        self._folder_bytes = 0
        self._index_bytes = 0
        self._name_bytes = 0
        self._index_parts = 0
        self._given_up = False
        self._seen: set[str] = set()
        #: The git directories whose objects are borrowed.
        self.lenders: set[Path] = set()

    def spend(self, cost: int = 1) -> None:
        self._left -= cost
        if self._left < 0:
            raise refused(
                f"the repository has more than {MAX_ENTRIES:,} files, or paths that take as long"
                " to follow"
            )
        if self._given_up:
            raise refused("the call was given up")

    async def beside[T](self, work: Callable[..., T], *args: Any) -> T:
        """What *work* comes to, in a thread, which ends soon when the call is given up.

        Nobody can stop it from outside, so it stops at the next thing it looks at.
        """
        try:
            return await asyncio.to_thread(work, *args)
        except asyncio.CancelledError:
            self._given_up = True
            raise

    def _in_workspace(self, place: Path) -> bool:
        return any(_is_in(place, root) for root in self._roots)

    def inside(self, place: Path) -> bool:
        """Whether *place* is in the workspace. Refused if it is protected there."""
        if not self._in_workspace(place):
            return False
        if self.protected.hold(place):
            raise refused_as_protected()
        return True

    def follow(self, path: Path | str, *, strict: bool = False) -> Path:
        """The place *path* is, its links followed.

        It counts for the time that takes. The system is asked about each part
        of the path, and begins at the front every time.
        """
        place = Path(os.path.realpath(path, strict=strict))
        parts = max(len(Path(path).parts), len(place.parts))
        self.spend(_PATH_COST + parts + parts * parts // 100)
        return place

    # The files that name a place.

    def read(self, path: Path | str) -> bytes | None:
        """What the pointer file *path* holds; ``None`` only if there is none.

        A pointer is a small regular file. Anything else in its place is
        refused: what it says to git would be a guess.
        """
        name = os.path.basename(path)
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                raise refused(f"{name} in the repository is not an ordinary file")
            with open(path, "rb") as handle:
                data = handle.read(_MAX_POINTER_BYTES + 1)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            raise refused(f"{name} in the repository cannot be read") from None
        if b"\0" in data or len(data) > _MAX_POINTER_BYTES:
            raise refused(f"{name} in the repository cannot be understood")
        self.spend(1 + len(data) // 64)
        return data

    def target(self, folder: Path | str, name: bytes) -> Path:
        """The place *name* means in *folder*, whichever git reads it.

        ``..`` after a name is one folder to the system and may be another to a
        git that tidies the path up as text. git writes it only at the front,
        so it is refused after that.
        """
        steps = [step for step in _steps(name) if step not in {b"", b"."}]
        climbs = b".." in itertools.dropwhile(lambda step: step == b"..", steps)
        if not name or climbs or len(name) > _MAX_PATH_BYTES:
            raise refused(_NOT_UNDERSTOOD)
        return self.follow(os.path.join(folder, _text(name)))

    def pointer(self, path: Path, prefix: bytes = b"") -> Path | None:
        """The place a one-line file such as ``.git`` or ``commondir`` names.

        Read as git reads it: bytes, of which only line ends at the end are not
        part of the path. ``None`` only if there is no such file.
        """
        data = self.read(path)
        if data is None:
            return None
        if not data.startswith(prefix):
            raise refused(f"{path.name} in the repository cannot be understood")
        return self.target(path.parent, data[len(prefix) :].rstrip(b"\r\n"))

    def _borrowed(self, store: str) -> Iterable[Path]:
        """The object stores that the store *store* adds to itself, if it is one."""
        listed = self.read(os.path.join(store, "info", "alternates")) or b""
        for line in listed.split(b"\n"):
            if line.startswith(b'"'):
                # git's own escaping, which is not read here.
                raise refused(_NOT_UNDERSTOOD)
            if line and not line.startswith(b"#"):
                lent = self.target(store, line)
                self.lenders.add(lent.parent)
                yield lent

    def _tables(self, store: str) -> None:
        """Refuse a reftable store *store* that lists more than files in it."""
        listed = self.read(os.path.join(store, "tables.list")) or b""
        for name in listed.split(b"\n"):
            self.spend()
            if name.startswith(b".") or name.translate(None, _TABLE_NAME_BYTES):
                raise refused(_NOT_UNDERSTOOD)

    # Git directories.

    def _over(self, tops: Iterable[Path]) -> None:
        """Refuse when git, starting from the folders *tops*, could leave the workspace.

        Every folder is entered and every link looked at, whatever its name, so
        this holds for files git does not have yet. A link that stays inside is
        followed, since git follows it. Two kinds of file name further places,
        and are asked for in each folder the way git asks: a link may lead
        there, and some systems do not tell ``info`` from ``INFO``.
        """
        pending: list[str] = []

        def enter(place: Path) -> None:
            if not self.inside(place):
                raise refused("the repository leads outside the workspace")
            if self.protected.within(place):
                raise refused_as_protected()
            if os.path.isdir(place):
                pending.append(str(place))

        for top in tops:
            enter(top)
        while pending:
            folder = pending.pop()
            if folder in self._seen:
                continue
            self._seen.add(folder)
            self.spend(folder.count(os.sep) // _DEEP)
            for place in self._borrowed(folder):
                enter(place)
            self._tables(folder)
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        self.spend()
                        if entry.is_symlink() or entry.is_junction():
                            enter(self.follow(entry.path))
                        elif entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
            except FileNotFoundError:
                continue  # gone since it was listed: git tidies up while others read
            except OSError:
                raise refused("a folder of the repository cannot be read") from None

    def open(self, folder: Path) -> Repository | None:
        """The repository whose working tree starts at *folder*, ``None`` if there is none.

        That is where git finds none either: it wants a ``HEAD``, ``objects``
        and ``refs``. Whether something outside is one is never looked at.
        """
        dot_git = folder / ".git"
        if not os.path.lexists(dot_git):
            return None
        linked = os.path.islink(dot_git) or os.path.isjunction(dot_git)
        if linked and not self.inside(_real(dot_git)):
            raise refused(_KEPT_OUTSIDE)
        whole = os.path.isdir(dot_git)
        git_dir = self.follow(dot_git) if whole else self.pointer(dot_git, b"gitdir: ")
        if git_dir is None:
            return None
        if not self.inside(git_dir):
            raise refused(_KEPT_OUTSIDE)
        if not os.path.lexists(git_dir / "HEAD"):
            return None
        common_dir = self.pointer(git_dir / "commondir") or git_dir
        if not self.inside(common_dir):
            raise refused(_KEPT_OUTSIDE)
        self._over((git_dir, common_dir))
        if not all(os.access(common_dir / part, os.X_OK) for part in ("objects", "refs")):
            return None
        return Repository(folder, git_dir, common_dir, _is_head(git_dir / "HEAD"))

    def find(self, cwd: Path) -> Repository | None:
        """The repository *cwd* is in, looked for no higher than the workspace.

        Only a ``.git`` counts, never a folder that is itself laid out like a
        repository: anybody can commit such a folder, its configuration included.
        """
        for folder in (cwd, *cwd.parents):
            # Not whether it is protected: that is asked of the git directory in it.
            if not self._in_workspace(folder):
                return None
            found = self.open(folder)
            if found is not None:
                return found
        return None

    def trees(self, repo: Repository, named: bytes) -> frozenset[Path]:
        """The folders from which a name in the history of *repo* can be that of a protected place.

        Its own one, and of those the history can belong to the ones that have
        such a place in them. That is a few, however many it borrows from. They
        are the folders around where it and what it borrows from are kept, and
        those the settings name: *named* here, and what looks like it in the
        files themselves, which are only read, without the ones they include.
        """
        if not any(map(self.protected.within, self._roots)):
            return frozenset({repo.top})
        trees = {repo.top, *([self.target(repo.common_dir, named)] if named else [])}
        for git_dir in (repo.common_dir, *self.lenders):
            trees |= self._trees_of(git_dir)
            for file in (git_dir / "config", git_dir / "config.worktree"):
                if os.path.isfile(file) and self.inside(_real(file)):
                    with open(file, "rb") as handle:
                        data = handle.read(_MAX_SETTINGS_BYTES)
                    self.spend(len(data) // 64)
                    lines = _NAMED_TREE.findall(data)
                    trees |= {self.target(git_dir, line.strip()) for line in lines if line.strip()}
        if any(map(self.protected.contain, trees)):
            raise refused_as_protected()
        return frozenset({repo.top, *filter(self.protected.within, trees)})

    def _trees_of(self, git_dir: Path) -> set[Path]:
        """The folders that can be the working tree of what is kept in *git_dir*, by its name.

        The one around a ``.git``, and for a submodule the folder with its name.
        For another one, such as a bare one, only its owner knows, so it is any
        folder around it.
        """
        if git_dir.name == ".git":
            return {git_dir.parent}
        outer, modules, name = git_dir.as_posix().partition("/.git/modules/")
        if modules:
            return {Path(outer, *name.split("/modules/"))}
        return self.protected.around(git_dir)

    # Settings.

    async def settings(self, repo: Repository, cwd: Path, git: GitReader) -> _Settings:
        """What git reads in *repo* when it starts in *cwd*."""
        how = ("config", "--null", "--show-scope", "--show-origin", "--list")
        listing = await git(*_location(repo, cwd), *how, cwd=cwd)
        return await self.beside(self._parsed, repo, cwd, listing)

    def _parsed(self, repo: Repository, cwd: Path, listing: bytes) -> _Settings:
        count = listing.count(b"\0") // 3
        if count > _MAX_SETTINGS:
            raise refused("the repository has too many settings")
        self.spend(count)
        found = _Settings({}, {}, set())
        files: dict[bytes, str] = {}
        fields = listing.split(b"\0")
        for scope, origin, entry in zip(fields[::3], fields[1::3], fields[2::3], strict=False):
            key, has_value, value = entry.partition(b"\n")
            value = value if has_value else b"true"
            if key.startswith(b"hook.") and key.endswith(b".event"):
                found.hook_events.add(value)
            if scope in {b"system", b"global", b"command"} or self._came_with_git(scope, origin):
                found.owner[key] = value
                continue
            if scope not in {b"local", b"worktree"}:
                raise refused("the repository's settings cannot be understood")
            if origin not in files:
                files[origin] = self._settings_file(repo, cwd, origin, next(iter(files), origin))
            if key == b"include.path" or key.startswith(b"includeif."):
                # Whether git found one there or not, which would say what is outside.
                named = value.startswith((b"~", b"%"))
                if named or not self.inside(self.target(os.path.dirname(files[origin]), value)):
                    raise refused(UNREADABLE_SETTINGS)
            _require_known_format(key, value)
            found.repository[key] = value
        if not files and os.path.lexists(repo.common_dir / "config"):
            # git leaves them out when it cannot use the repository.
            raise refused(UNREADABLE_SETTINGS)
        return found

    def _came_with_git(self, scope: bytes, origin: bytes) -> bool:
        """Whether these are the settings that Apple's git brings along, as it lists them.

        git gives a repository's own settings, and what they include, another scope.
        """
        path = _text(origin.removeprefix(b"file:"))
        return (
            scope == b"unknown"
            and os.path.isabs(path)
            and path.endswith("/usr/share/git-core/gitconfig")
            and not self.inside(_real(Path(path)))
        )

    def _settings_file(self, repo: Repository, cwd: Path, origin: bytes, first: bytes) -> str:
        """The path of the settings file git calls *origin*, known to lead nowhere outside.

        git names it from *cwd* or in full, and in the sandbox in full means as
        mounted there. The *first* it names is the repository's own one, whose
        place is known, so a name that begins the same is put on that place.
        """
        name, own = origin.removeprefix(b"file:"), first.removeprefix(b"file:")
        if not own.endswith(b"/config"):
            raise refused("the repository's settings cannot be understood")
        own = own.removesuffix(b"config")
        if os.path.isabs(own) and name.startswith(own):
            path = os.path.join(repo.common_dir, _text(name.removeprefix(own)))
        else:
            path = os.path.join(cwd, _text(name))
        try:
            place = self.follow(path, strict=True)
        except OSError:
            raise refused("a settings file of the repository cannot be found") from None
        if not self.inside(place):
            raise refused(UNREADABLE_SETTINGS)
        return path

    # The working tree.

    async def nested(
        self, repo: Repository, options: tuple[str, ...], git: GitReader
    ) -> tuple[list[tuple[bytes, Repository, bool]], frozenset[tuple[bytes, bytes]]]:
        """The repositories in folders of *repo*, by name, and whether each is its submodule.

        And the submodules in its index, each with the commit it is at.

        Found in the file system, not by what the index says is there: to git a
        tracked file that became a folder with a repository is one as well. Left
        out is what git ignores, and what is below a repository. But git goes to
        each path in the index, whatever is around it, and so does this.
        """
        where = (*_location(repo, repo.top), *options)
        listed = (*where, "ls-files", "-z")
        ignoring = ("--others", "--ignored", "--exclude-standard", "--directory")
        files = await self._index_files(repo, git)
        commit = None
        if files.is_sparse:
            commit = await list_tree(where, repo.top, "HEAD", git)
            how = ("rev-parse", "--verify", "--quiet", "HEAD^{tree}")
            whole = (await git(*where, *how, cwd=repo.top, may_fail=True)).strip()
            files.trees.pop(whole + b"\t", None)
            await self.beside(self._leave_out, files.trees, commit, b"")
            commit = b""  # it can be long, and is not needed any more
            await self._require_small_folders(files.trees, where, repo.top, git)
        index = await git(*listed, "--stage", "-t", cwd=repo.top, env=repo.env)
        names, submodules, recorded = await self.beside(self._index, index, files.entries)
        del index  # nor is this
        # Not before the names were looked at: from here on git needs memory for their folders.
        others = git(*listed, *ignoring, cwd=repo.top, env=repo.env)
        if commit is None:
            ignored, _ = await both(others, list_tree(where, repo.top, "HEAD", git, keep=False))
        else:
            ignored = await others
        found, folders = await self.beside(self._tree, repo, names, ignored)
        # One that is not checked out is an empty folder, or gone. That it was not
        # found is no answer yet: git may know it by a name that is read otherwise.
        absent = submodules.keys() - folders
        if absent:
            gone = await git(*listed, "--deleted", cwd=repo.top, env=repo.env)
            left_alone = {name for name in absent if submodules[name]}
            await self.beside(
                self._require_gone, repo.top, absent, {*gone.split(b"\0"), *left_alone}
            )
        children = [(name, child, name in submodules) for name, child in found.items()]
        return children, recorded

    async def _index_files(self, repo: Repository, git: GitReader) -> _Index:
        """Look at the files git reads for the index of *repo*, before git does.

        It has all of an index in memory before it prints a word.
        """
        found, path = _Index(), repo.index or repo.git_dir / "index"
        data = await self.beside(self._index_file, path)
        if data is not None:
            # Asked, not read in the settings: git takes this from one file of them only.
            how = ("rev-parse", "--show-object-format")
            said = await git(*_location(repo, repo.top), *how, cwd=repo.top)
            width = 32 if said.strip() == b"sha256" else 20
            await self.beside(self._read_index, path, data, width, found)
        return found

    async def _require_small_folders(
        self,
        trees: dict[bytes, None],
        where: tuple[str, ...],
        top: Path,
        git: GitReader,
    ) -> None:
        """Refuse when the index of a sparse checkout stands for too much.

        git fills it up with all that is in its folders. *trees* are those that
        are not in the last commit with the same name, and were not counted there.
        """
        names = size = 0
        while trees:
            one = next(iter(trees))
            tree, _, name = one.partition(b"\t")
            self.spend(_REPOSITORY_COST)
            listed = await list_tree(where, top, tree.decode(), git)
            count = listed.count(b"\0")
            names, size = names + count, size + len(listed) + count * len(name)
            if names > MAX_TREE_NAMES or size > MAX_INDEX_BYTES:
                raise refused(_TOO_MANY_NAMES)
            del trees[one]
            await self.beside(self._leave_out, trees, listed, name)

    def _leave_out(self, trees: dict[bytes, None], listed: bytes, path: bytes) -> None:
        """Take from *trees* what is in *listed*, which :func:`list_tree` returned for *path*."""
        before = b"\t" + path + b"/" if path else b"\t"
        for folder in _FOLDER.finditer(listed):
            self.spend(0)
            trees.pop(folder[1] + before + folder[2], None)

    def _read_index(self, path: Path, data: bytes, width: int, found: _Index) -> None:
        """Go through the index *data* in the file *path*, and the one it can be changes to.

        By the rules git reads it with, and only to its end. *width* is that of an
        object id. What it has of trees is noted in *found*.
        """
        try:
            files = [(data, self._kinds(data, self._entries(data, width, found), width))]
            if (link := files[0][1].get(b"link")) is not None:
                base = data[link[0] : link[0] + width].hex()
                other = self._index_file(path.parent / f"sharedindex.{base}")
                if other is not None:
                    parts = self._kinds(other, self._entries(other, width, found), width)
                    files.append((other, parts))
            # After the entries of both, which say whether it is sparse.
            for one, parts in files:
                self._parts(one, parts, width, found)
            # In this order what is in a folder comes right after it. Both would be filled in.
            names = sorted(one.partition(b"\t")[2] + b"/" for one in found.folders)
            if any(after.startswith(one) for one, after in itertools.pairwise(names)):
                raise ValueError
            found.trees |= dict.fromkeys(found.folders)
        except (IndexError, ValueError):
            raise refused(UNREADABLE_INDEX) from None

    def _index_file(self, path: Path) -> bytes | None:
        """What is in the index file *path*; ``None`` if there is none, which is an empty index."""
        try:
            place = self.follow(path, strict=True)
        except FileNotFoundError:
            return None
        except OSError:
            raise refused(UNREADABLE_INDEX) from None
        if not self.inside(place):
            raise refused("the repository leads outside the workspace")
        try:
            about = os.lstat(place)
            if not stat.S_ISREG(about.st_mode):
                raise refused(UNREADABLE_INDEX)
            left = MAX_INDEX_BYTES - self._index_bytes
            with open(place, "rb") as handle:
                data = handle.read(min(about.st_size, left) + 1)
        except OSError:
            raise refused(UNREADABLE_INDEX) from None
        self._index_bytes += len(data)
        if len(data) > left:
            raise refused("the index of the repository is too large")
        version, count = _index_head(data)
        if version not in {2, 3, 4} or count * _INDEX_ENTRY_BYTES > len(data):
            raise refused(UNREADABLE_INDEX)
        self.spend(count)
        return data

    def _entries(self, data: bytes, width: int, found: _Index) -> int:
        """Where the entries of the index *data* end. Refused if their names are too long.

        In version 4 a name is how much of the one before it is not in it, and
        what comes then. So a small file can hold any number of long ones. The
        other versions have each name as it is, and fill the entry up to eight
        bytes. In all of them a name is as long as the entry says, and git keeps
        what comes after a zero byte in it, but never prints that. So a name has
        to end there.
        """
        version, count = _index_head(data)
        found.entries += count
        at, name = _INDEX_HEAD_BYTES, b""
        for _ in range(count):
            start, at = at, at + 40 + width
            flags = data[at] << 8 | data[at + 1]
            at += 2
            if flags & 0x4000:
                found.is_sparse |= data[at] & 0x40 != 0
                at += 2
            kept = 0
            if version == 4:
                gone, at = _number(data, at)
                kept = len(name) - gone
            end = data.index(b"\0", at)
            length = kept + end - at
            # git goes by the length it is told, up to what fits in there.
            if kept < 0 or flags & 0xFFF not in {length, 0xFFF}:
                raise ValueError
            if length > _MAX_PATH_BYTES:
                raise refused(_NOT_UNDERSTOOD)
            self._make(0, length)
            name = name[:kept] + data[at:end]
            at = end + 1
            if version != 4:
                at += (start - at) % 8
            if data[start + 24 : start + 28] == b"\0\0\x40\0":
                found.is_sparse = True
                tree = data[start + 40 : start + 40 + width].hex().encode()
                found.folders.append(tree + b"\t" + name.removesuffix(b"/"))
        return at

    def _kinds(self, data: bytes, at: int, width: int) -> dict[bytes, tuple[int, int]]:
        """Where each part behind the entries of the index *data* begins and ends, from *at* on."""
        parts: dict[bytes, tuple[int, int]] = {}
        last = len(data) - width
        while at + 8 <= last:
            self.spend(0)
            kind, end = data[at : at + 4], at + 8 + int.from_bytes(data[at + 4 : at + 8])
            if end > last or kind in parts or len(parts) == _MAX_PART_KINDS:
                raise ValueError
            parts[kind] = at + 8, end
            at = end
        return parts

    def _parts(
        self, data: bytes, parts: dict[bytes, tuple[int, int]], width: int, found: _Index
    ) -> None:
        """Go through the *parts* behind the entries of the index *data*.

        git reads all of it, also where the setting that uses it is off, and
        takes many times the memory that some of it has in the file.
        """
        for kind, (at, end) in parts.items():
            if kind == b"TREE":
                self._saved_trees(data, at, end, width, found)
            elif kind == b"UNTR":
                self._untracked(data, at, end, width)
            elif kind == b"REUC":  # solved conflicts: a name and three modes each
                self._make(data.count(b"\0", at, end))
            elif kind == b"FSMN":  # a time or a name, and the size of the bitmap
                version = int.from_bytes(data[at : at + 4])
                begin = at + 12 if version == 1 else data.index(b"\0", at + 4, end) + 1
                _bitmap(data, begin + 4, end)
            elif kind == b"link" and at + width != end:  # the file it is changes to
                _bitmap(data, _bitmap(data, at + width, end), end)

    def _make(self, count: int, length: int = 0) -> None:
        """Count *count* things that git makes of the parts behind the entries.

        And *length* bytes of a name that is written out.
        """
        self.spend(0)
        self._index_parts += count
        self._name_bytes += length
        if self._index_parts > MAX_INDEX_PARTS:
            raise refused("the index of the repository is too large")
        if self._name_bytes > MAX_INDEX_BYTES:
            raise refused("the names in the index of the repository are too long")

    def _saved_trees(self, data: bytes, at: int, end: int, width: int, found: _Index) -> None:
        """Note the trees an index was made of, unless it was changed since.

        Each folder comes before those in it. git goes into them by calling
        itself, and takes room for as many as there should be.
        """
        saved: dict[bytes, None] = {}
        whole, around = True, [(b"", 1)]
        while around:
            before, left = around.pop()
            if not left:
                continue
            around.append((before, left - 1))
            one = _SAVED_TREE.match(data, at, end)
            if one is None:
                raise ValueError
            folder, at, folders = before + one[1], one.end(), int(one[3])
            self._make(1 + folders, len(folder))
            if len(folder) > _MAX_PATH_BYTES:
                raise refused(_NOT_UNDERSTOOD)
            if one[2] == b"-1":
                whole = False
            else:
                if found.is_sparse:
                    saved[data[at : at + width].hex().encode() + b"\t" + folder[1:]] = None
                if len(found.trees) + len(saved) > MAX_TREE_NAMES:
                    raise refused(_TOO_MANY_NAMES)
                at += width
                if at > end:
                    raise ValueError
            around.append((folder + b"/", folders))
        if whole:
            found.trees = saved | found.trees if found.trees else saved

    def _untracked(self, data: bytes, at: int, end: int, width: int) -> None:
        """Count what an index says of the files git does not track: folders and names."""
        size, at = _number(data, at)
        # Which system it is of, two files with patterns, and what such a file is called.
        at = data.index(b"\0", at + size + 76 + 2 * width, end) + 1
        count, at = _number(data, at)
        self._make(count)
        left = min(count, 1)
        while left:
            files, at = _number(data, at)
            folders, at = _number(data, at)
            self._make(1 + files + folders)
            for _ in range(files + 1):
                self.spend(0)
                at = data.index(b"\0", at, end) + 1
            left, count = left - 1 + folders, count - 1
        if count:
            raise ValueError
        for _ in range(3 if at < end - 1 else 0):
            at = _bitmap(data, at, end)

    def _index(
        self, listing: bytes, counted: int = 0
    ) -> tuple[list[bytes], dict[bytes, bool], frozenset[tuple[bytes, bytes]]]:
        """The names in the index, sorted; its submodules, and whether git leaves them alone;
        and the commits these are at.

        git takes the names of an index file as they are and opens them, and can
        run out of memory over one that is far too long for a file, or over many
        that have thousands of folders each: where it ignores case it keeps every
        folder with its whole path, and a commit makes a tree of each, by its exact
        spelling. The names returned are in small letters, for :meth:`_tree`.
        *counted* entries were counted when the files were read.
        """
        self.spend(max(0, listing.count(b"\0") - counted))
        names: list[bytes] = []
        submodules: dict[bytes, bool] = {}
        recorded: set[tuple[bytes, bytes]] = set()
        folders = {b""}
        for entry in filter(None, listing.split(b"\0")):
            self.spend(0)
            about, _, name = entry.partition(b"\t")
            if len(name) > _MAX_PATH_BYTES:
                raise refused(_NOT_UNDERSTOOD)
            steps = _steps(name)
            if b".." in steps or not steps[0] or _means_another(steps):
                raise refused("the index of the repository names files outside it")
            names.append(name.lower())
            folder = b"/".join(steps[:-1])
            while folder not in folders:
                folders.add(folder)
                self._folder_bytes += _FOLDER_BYTES + len(folder)
                folder = folder.rpartition(b"/")[0]
            if self._folder_bytes > MAX_FOLDER_BYTES:
                raise refused("the index of the repository names too many folders with long paths")
            tag, mode, commit, _stage = about.split(b" ")
            if mode == _SUBMODULE_MODE:
                submodules[name] = tag == b"S"  # outside a sparse checkout
                recorded.add((name, commit))
        # Not left to the file, which can have them in any order.
        return sorted(names), submodules, frozenset(recorded)

    def _tree(
        self, repo: Repository, names: list[bytes], ignored: bytes
    ) -> tuple[dict[bytes, Repository], set[bytes]]:
        """The repositories in folders of *repo*, and every folder looked at, by name.

        Where git is told to ignore case it goes to ``x`` for the ``X`` of the
        index. Looking there where it does not do that does no harm.
        """

        def first_from(name: bytes) -> bytes:
            at = bisect.bisect_left(names, name)
            return names[at] if at < len(names) else b""

        def tracked(folder: bytes) -> bool:
            return first_from(folder.lower()) == folder.lower()

        def holds(folder: bytes) -> bool:
            """Whether the index has something below *folder*."""
            below = folder.lower() + b"/"
            return first_from(below).startswith(below)

        def ends_here(child: Repository) -> bool:
            """Whether git looks no further. A folder with its own git directory is none to it."""
            own = child.git_dir in {repo.git_dir, repo.common_dir}
            return child.certain and not own and not _is_in(repo.git_dir, child.top)

        self.spend(ignored.count(b"\0"))
        left_out = {name[:-1] for name in ignored.split(b"\0") if name.endswith(b"/")}
        found: dict[bytes, Repository] = {}
        folders: set[bytes] = set()
        root, around = os.fsencode(repo.top), len(repo.top.parts)
        pending = [b""]
        while pending:
            folder = pending.pop()
            self.spend((around + folder.count(b"/")) // _DEEP)
            below: list[bytes] = []
            try:
                with os.scandir(os.path.join(root, folder)) as entries:
                    for entry in entries:
                        self.spend()
                        if entry.name == b".git" or entry.is_junction():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            below.append(folder + entry.name)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                if os.access(os.path.join(root, folder), os.X_OK):
                    raise refused("a folder in the workspace cannot be read") from None
                continue  # git cannot open anything in it either
            for name in below:
                if name in left_out and not tracked(name) and not holds(name):
                    continue
                folders.add(name)
                child = self.open(repo.top / _text(name))
                if child is not None:
                    self.spend(_REPOSITORY_COST)
                    found[name] = child
                if child is None or not ends_here(child) or holds(name):
                    pending.append(name + b"/")
        return found, folders

    def _require_gone(self, top: Path, absent: Iterable[bytes], gone: set[bytes]) -> None:
        """Refuse unless git finds nothing at the names *absent* either."""
        for name in absent:
            around = (top / _text(name)).parent
            if name not in gone or self.follow(around) != around:
                raise refused(f"the submodule {_shown(name)} cannot be found by its name")


# ── Switching off what the repository configures ────────────────────────────

#: Settings whose value is a program: by how the last part of the name ends, so
#: that one of a git newer than this list is caught by how git names them, by
#: that part, or by the whole name.
_PROGRAM_ENDINGS = (
    *(b"command", b"cmd", b"program", b"hook", b"helper", b"driver", b"textconv"),
    *(b"difffilter", b"uploadpack", b"receivepack"),
)
_PROGRAM_PARTS = frozenset({b"clean", b"smudge", b"process", b"vcs"})
_PROGRAMS = frozenset(
    {b"diff.external", b"core.askpass", b"core.editor", b"core.pager", b"core.gitproxy"}
)
#: What git uses where neither the owner nor the repository names a program.
_DEFAULT_PROGRAMS = {
    b"gpg.program": b"gpg",
    b"gpg.openpgp.program": b"gpg",
    b"gpg.ssh.program": b"ssh-keygen",
    b"gpg.x509.program": b"gpgsm",
}
#: Settings whose value is a file or an address git reads, recognised the same
#: way. The lines of such a file show in what git lists, and in which order.
_FILE_ENDINGS = (b"file", b"template", b"skiplist", b"uri")
#: Formats of a repository that name no place. Any other one, of a git newer
#: than this list, may keep the repository's parts elsewhere and is refused.
_KNOWN_EXTENSIONS = frozenset(
    {
        b"compatobjectformat",
        b"noop",
        b"noop-v1",
        b"objectformat",
        b"partialclone",
        b"preciousobjects",
        b"relativeworktrees",
        b"submodulepathconfig",
        b"worktreeconfig",
    }
)
#: Off for every repository, whoever configured it: a relative path in any of
#: these is a file of the repository. ``protocol.allow`` stops the fetch git
#: starts for an object a partial clone does not have. The other three name
#: places in files of their own: the index over several packs the packs, the
#: untracked cache in the index the folders to look in, and the memory for
#: resolved conflicts the files a commit copies into it. An index in two files
#: would leave the second behind when a commit is refused. Several threads read an
#: index by a list of places in it, which need not be those of its entries. And the
#: list of commits that makes some questions faster can have another tree for a
#: commit than the commit itself, which some commands go by and others do not.
_OFF_OPTIONS = (
    *("-c", "core.fsmonitor=false"),
    *("-c", f"core.hooksPath={os.devnull}"),
    *("-c", "core.multiPackIndex=false"),
    *("-c", "core.commitGraph=false"),
    *("-c", "core.untrackedCache=false"),
    *("-c", "core.splitIndex=false"),
    *("-c", "index.threads=1"),
    *("-c", "rerere.enabled=false"),
    *("-c", "protocol.allow=never"),
    *("-c", "maintenance.auto=false"),
    *("-c", "gc.auto=0"),
    *("-c", "diff.ignoreSubmodules=dirty"),
    *("-c", "diff.relative=false"),
)
#: The same for the fetch of a missing object, from git 2.45 on.
CONFINED_ENV = {"GIT_NO_LAZY_FETCH": "1"}
#: Options after the subcommand. A submodule is looked at from outside: whether
#: it is at the recorded commit, not what is changed in it, because that is
#: asked of a git process running with the submodule's own configuration.
SUBCOMMAND_OPTIONS: dict[str, tuple[str, ...]] = {
    "status": ("--ignore-submodules=dirty",),
    "diff": (
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=dirty",
        "--submodule=short",
    ),
    "log": ("--no-show-signature",),
}
#: What is in the index, submodules with the mode of one. For the top folder.
#: A commit takes the trees an index says it was made of without a look at the
#: entries, so an index somebody crafted can record others. That gives nothing
#: away: they are ids that person had.
INDEX_LISTING = ("ls-files", "-z", "--stage")
_SUBMODULE_MODE = b"160000"


def listing_for(command: str, rest: Sequence[str]) -> tuple[str, ...] | None:
    """The command that says which paths ``git <command> <rest>`` takes for a repository.

    In a form made for programs: what is in the files may show in the answer
    itself, and could look like anything. ``None`` if it can show none.
    """
    how: tuple[str, ...]
    if command == "status":
        how = ("--porcelain=v2", "-z", "--no-renames", "--untracked-files=all")
        return ("status", *how, *SUBCOMMAND_OPTIONS["status"])
    if command == "diff":
        how = ("--raw", "-z", "--no-abbrev", "--no-renames", *SUBCOMMAND_OPTIONS["diff"])
        return ("diff", *how, *(arg for arg in rest if arg != "--stat"))
    return None


def _repositories_in(
    listing: tuple[str, ...], listed: bytes
) -> Iterator[tuple[bytes, Sequence[bytes]]]:
    """The paths git takes for a repository now, by what it printed for *listing*.

    Each with the commit the index has for it, or with several in a conflict.
    What one was before, in a commit, is on the other side of each comparison.
    """
    for name, commits, _ in _paths_in(listing, listed):
        if commits is not None:
            yield name, commits


def names_in(listing: tuple[str, ...], listed: bytes, *, on_disk: bool = False) -> Iterator[str]:
    """The paths git printed for *listing*, with *on_disk* only what ``add`` would take."""
    for name, _, changed in _paths_in(listing, listed):
        if changed or not on_disk:
            yield _text(name)


def _paths_in(
    listing: tuple[str, ...], listed: bytes
) -> Iterator[tuple[bytes, Sequence[bytes] | None, bool]]:
    """Every path git printed for *listing*, with the commits if it takes it for a repository.

    And whether it is another one on disk than in the index, as far as *listing* says.
    """
    entries = listed.split(b"\0")
    try:
        if listing[0] == "diff":  # ":<mode before> <mode> <id before> <id> <kind>", then the path
            for about, name in zip(entries[::2], entries[1::2], strict=False):
                if about[:1] != b":" or about[:2] == b"::":
                    raise ValueError
                _before, mode, _id_before, commit, _kind = about.split(b" ")
                yield name, [commit] if mode == _SUBMODULE_MODE else None, True
            return
        for entry in filter(None, entries):
            kind = entry[:2]
            if listing[0] == "ls-files":  # "<mode> <id> <stage>\t<path>"
                about, _, name = entry.partition(b"\t")
                mode, commit, _stage = about.split(b" ")
                yield name, [commit] if mode == _SUBMODULE_MODE else None, True
            elif kind in {b"1 ", b"u "}:
                # The mode on disk is the last of the modes, then come the ids, the last of
                # them from the index (all, in a conflict), and at the end the path.
                last, fields = (5, 8) if kind == b"1 " else (6, 10)
                parts = entry.split(b" ", fields)
                commits = parts[7:fields] if parts[last] == _SUBMODULE_MODE else None
                yield parts[fields], commits, kind == b"u " or parts[1][1:] != b"."
            elif kind == b"? ":
                yield entry[2:].removesuffix(b"/"), [] if entry.endswith(b"/") else None, True
            elif kind != b"# ":
                raise ValueError
    except (ValueError, IndexError):
        raise refused("what git says about this repository cannot be understood") from None


#: The hooks that decide whether a commit is made, or what is in it.
_COMMIT_HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg")
#: What the options that switch settings off may come to: a command line on
#: Windows ends at 32 KB.
_MAX_OPTION_BYTES = 20_000


def _require_known_format(key: bytes, value: bytes) -> None:
    extension = key.removeprefix(b"extensions.")
    if extension == key or extension in _KNOWN_EXTENSIONS:
        return
    # The two that choose a storage take a place as well as a format.
    storage = extension in {b"refstorage", b"objectstorage"}
    if not storage or not value.replace(b"-", b"").isalnum():
        raise refused(f"the repository uses a format not known here ({_shown(extension)})")


def _is_program(key: bytes) -> bool:
    part = key.rpartition(b".")[2]
    return part.endswith(_PROGRAM_ENDINGS) or part in _PROGRAM_PARTS or key in _PROGRAMS


def _overrides(settings: _Settings) -> dict[bytes, bytes]:
    """The settings to pass on the command line, which wins over every file."""
    chosen: dict[bytes, bytes] = {}
    for key in (*settings.owner, *settings.repository):
        section, _, rest = key.partition(b".")
        name, _, part = rest.rpartition(b".")
        if section == b"protocol" and name and part == b"allow":
            chosen[key] = b"never"
        elif section == b"hook" and name:
            chosen[b"hook." + name + b".enabled"] = b"false"
        elif key not in settings.repository:
            continue
        elif _is_program(key):
            chosen[key] = settings.owner.get(key, _DEFAULT_PROGRAMS.get(key, b""))
        elif part.endswith(_FILE_ENDINGS):
            chosen[key] = settings.owner.get(key, os.fsencode(os.devnull))
        elif key == b"lfs.storage":
            chosen[key] = settings.owner.get(key, b"lfs")  # in the git directory
        elif key == b"commit.gpgsign" or (section == b"filter" and part == b"required"):
            chosen[key] = settings.owner.get(key, b"false")
    return chosen


def _flags(chosen: Mapping[bytes, bytes]) -> tuple[str, ...]:
    """*chosen* as options, refused when one would not reach the setting it is for."""
    left = _MAX_OPTION_BYTES
    flags: list[str] = []
    for key, value in chosen.items():
        # ``-c name=value`` ends the name at the first "=".
        if b"=" in key or not _is_utf8(key):
            raise refused("the repository's settings name a program that cannot be switched off")
        left -= len(key) + len(value)
        if left < 0:
            raise refused("the repository's settings name too many programs to switch off")
        flags += ("-c", _text(key + b"=" + value))
    return tuple(flags)


def _is_utf8(name: bytes) -> bool:
    try:
        name.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _own_filters(settings: _Settings) -> list[str]:
    """The filters only this repository names; the owner's own ones still run."""
    names = []
    for key, value in settings.repository.items():
        name = key.removeprefix(b"lfs.extension.").removeprefix(b"filter.")
        if name != key and _is_program(key) and value and settings.owner.get(key) != value:
            names.append(_shown(name.rpartition(b".")[0]))
    return list(dict.fromkeys(names))


def _commit_hook(look: _Look, repo: Repository, settings: _Settings) -> str | None:
    """The hook a commit in *repo* would be put through, if there is one."""
    own = settings.repository.get(b"core.hookspath")
    configured = own or settings.owner.get(b"core.hookspath")
    folder = repo.common_dir / "hooks"
    if configured:
        folder = Path(os.path.join(repo.top, os.path.expanduser(_text(configured))))
    for name in _COMMIT_HOOKS:
        hook = folder / name
        if own and not look.inside(_real(hook)):
            return name  # taken to be there: the answer would say what is outside
        if name.encode() in settings.hook_events or (
            os.path.isfile(hook) and (os.name == "nt" or os.access(hook, os.X_OK))
        ):
            return name
    return None


def _commit_needs(look: _Look, repo: Repository, settings: _Settings) -> str | None:
    """What a commit in *repo* goes through that a confined turn leaves out.

    A filter left out stores a file as it is on disk (in plain text, for one
    that encrypts) and a hook left out drops a check, so a commit that needs
    one is refused, never made without it.
    """
    filters = _own_filters(settings)
    if filters:
        return (
            f"a commit here goes through the filter {filters[0]!r}, which only this repository"
            " names, and a turn confined to its workspace does not run it"
        )
    hook = _commit_hook(look, repo, settings)
    if hook is not None:
        return (
            f"a commit here goes through the {hook} hook, and a turn confined to its workspace"
            " runs no hooks"
        )
    own_sign = settings.owner.get(b"commit.gpgsign")
    signs = settings.repository.get(b"commit.gpgsign", b"") if own_sign is None else own_sign
    # The key may be a file, and nobody but the owner says which one to sign with.
    own_key = {b"user.signingkey", b"gpg.format"} & settings.repository.keys()
    if signs.lower() not in {b"", b"false", b"no", b"off", b"0"} and (own_sign is None or own_key):
        return (
            "this repository has settings of its own for signed commits, and a turn confined to"
            " its workspace signs only as the owner's settings say"
        )
    return None


def _location(repo: Repository, cwd: Path) -> tuple[str, ...]:
    def named(path: Path) -> str:
        # Relative, so that it holds where the workspace is mounted elsewhere.
        # Both are the places themselves, with no link that ".." could miss.
        try:
            return os.path.relpath(path, cwd)
        except ValueError:  # another drive
            return str(path)

    return (f"--git-dir={named(repo.git_dir)}", f"--work-tree={named(repo.top)}", "--no-pager")


def _require_usual(look: _Look, outer: Repository, child: Repository, settings: _Settings) -> None:
    """Refuse a submodule that git might see otherwise than it is seen here.

    For ``add`` git starts a process in it, which finds the repository and its
    settings by itself. So nothing is accepted but what git makes: a git
    directory in the folder, or in the ``modules`` of the repository around it,
    with its settings in one file. They name the working tree, which has to be
    the folder that was looked at.
    """
    usual = child.git_dir == child.top / ".git" or any(
        _is_in(child.git_dir, place / "modules") for place in (outer.git_dir, outer.common_dir)
    )
    name = _shown(os.fsencode(child.top.name))
    if not usual or child.common_dir != child.git_dir:
        raise refused(f"the submodule {name} is not where git puts one")
    if any(key.startswith((b"include.", b"includeif.")) for key in settings.repository):
        raise refused(f"the settings of the submodule {name} are in several files")
    tree = settings.repository.get(b"core.worktree")
    if tree is not None and look.target(child.git_dir, tree) != child.top:
        raise refused(f"the settings of the submodule {name} name another folder for its files")


@dataclass(frozen=True, slots=True)
class Found:
    """The repository of a folder, as far as it was looked at to find it."""

    cwd: Path
    repository: Repository
    look: _Look = field(repr=False)


async def find(cwd: Path, roots: tuple[Path, ...], protected: ProtectedPlaces) -> Found:
    """The repository *cwd* is in, inside *roots*, or a refusal."""
    look = _Look(roots, protected)
    cwd = _real(cwd)
    repo = await look.beside(look.find, cwd)
    if repo is None:
        raise refused(
            "there is no git repository here inside the workspace, and one in a folder above"
            " the workspace is not used"
        )
    return Found(cwd, repo, look)


async def confine(
    found: Found, *, writes: bool, git: GitReader, tree: bool = True, index: Path | None = None
) -> ConfinedGit:
    """The options that keep git in the repository *found* to the owner's own programs.

    *writes* is for ``add`` and ``commit``: ``add`` asks every submodule about
    its files whatever it is told, so their settings are switched off as well.
    *tree* is ``False`` for a command that reads nothing but the history, and
    *index* the file to use for the index.
    """
    cwd, look = found.cwd, found.look
    repo = replace(found.repository, index=index)
    settings = await look.settings(repo, cwd, git)
    named = settings.repository.get(b"core.worktree", b"")
    if writes and named and repo.git_dir == repo.common_dir:
        # git is told of this folder, and would record all the files as deleted.
        if look.target(repo.git_dir, named) != repo.top:
            raise refused("the settings of the repository name another folder for its files")
    trees = await look.beside(look.trees, repo, named)
    chosen = _overrides(settings)
    notes = [
        f"(the filter {name!r} was not run: files it handles may show as changed)"
        for name in _own_filters(settings)
    ]
    has_submodules = False
    known: dict[bytes, Repository] = {}
    recorded: frozenset[tuple[bytes, bytes]] = frozenset()
    around = [repo] if tree else []
    while around:
        outer = around.pop()
        options = (*_OFF_OPTIONS, *_flags(chosen))
        children, commits = await look.nested(outer, options, git)
        if outer is repo:
            recorded = commits
        for name, child, is_submodule in children:
            inner = await look.settings(child, child.top, git)
            chosen = {**_overrides(inner), **chosen}
            has_submodules = has_submodules or is_submodule
            if outer is repo:
                known[name] = child
            if writes and is_submodule:
                _require_usual(look, outer, child, inner)
                around.append(child)
    if has_submodules:
        notes.append("(changes inside submodules are not shown)")
    needs = _commit_needs(look, repo, settings) if writes else None
    off = (*_OFF_OPTIONS, *_flags(chosen))
    options, top_options = (*_location(repo, cwd), *off), (*_location(repo, repo.top), *off)
    return ConfinedGit(
        repo,
        known,
        recorded,
        options,
        top_options,
        needs,
        tuple(notes),
        look.protected,
        trees,
    )


async def list_tree(
    options: tuple[str, ...], top: Path, tree: str, git: GitReader, *, keep: bool = True
) -> bytes:
    """What is in the commit or tree *tree*, folders too. Refused if that is too much.

    Nothing if there is no such thing. Without *keep* it is only counted. Trees
    that hold the same tree again have any number of names in a few bytes. git
    makes something of each of them for a comparison, but only prints them here,
    and is stopped when it has gone too far.
    """
    how = ("ls-tree", "-r", "-t", "-z", tree)
    listed = await git(*options, *how, cwd=top, most=MAX_INDEX_BYTES, may_fail=True, keep=keep)
    if listed.count(b"\0") > MAX_TREE_NAMES:
        raise refused(_TOO_MANY_NAMES)
    return listed


def top_options(repo: Repository) -> tuple[str, ...]:
    """The options for a command in the top folder of *repo* that reads none of its files."""
    return (*_location(repo, repo.top), *_OFF_OPTIONS)


def commit_question(child: Repository) -> tuple[str, ...]:
    """The command, for the top folder of *child*, that says which commit it is at."""
    return (*top_options(child), "rev-parse", "--verify", "--quiet", "HEAD")
