"""Names a repository gives, and what a confined turn's git makes of them.

What git prints is bytes. Read as text or tidied up as a path it can be the name
of something else, which is in the workspace or is not there at all, while git
goes on with the real one. So every kind of name is tried in every place a
repository has one, each leading to a repository outside. And whatever a
repository holds, looking at it may not hold up the gateway.
"""

from __future__ import annotations

import asyncio
import os
import random
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from agentos.sandbox.sensitive_paths import ProtectedPlaces
from agentos.tools import confined_git
from agentos.tools.builtin import git as git_tools
from agentos.tools.types import SafeToolError
from tests.test_tools import test_git_confinement as shared
from tests.test_tools.test_git_confinement import TOOLS, _caller, _git, _repo, posix_programs
from tests.test_tools.test_git_repository_places import _tree, _write_index

_host, marker, program, ws = shared._host, shared.marker, shared.program, shared.ws

NAMES = {
    "ordinary": b"lib",
    "not UTF-8": b"l\xffb",
    "the replacement character": "l�b".encode(),
    "dots behind a link": b"up/..",
    "trailing dot": b"lib.",
    "trailing space": b"lib ",
    "newline": b"l\nb",
    "carriage return": b"l\rb",
    "leading dash": b"-lib",
    "quotes": b'"lib"',
}


@dataclass(frozen=True)
class Case:
    """One repository, in ``ws/repo``, and the one outside that nothing may show."""

    outer: Path
    name: bytes
    program: str

    @property
    def repo(self) -> Path:
        return self.outer / "ws" / "repo"

    @property
    def other(self) -> Path:
        return self.outer / "other"

    def git(self, *args: str | bytes, cwd: Path | None = None, data: bytes = b"") -> bytes:
        return subprocess.run(
            ["git", *args], cwd=cwd or self.repo, check=True, capture_output=True, input=data
        ).stdout

    def way(self, folder: Path, target: Path) -> bytes:
        """A path in *folder* that has the name in it and leads to *target*."""
        if self.name == b"up/..":
            # A link to the folder above: tidied up, the path stays in *folder*.
            os.symlink("..", folder / "up", target_is_directory=True)
            return b"up/../" + os.fsencode(os.path.relpath(target, folder.parent.parent))
        self.link(folder, target)
        return self.name

    def link(self, folder: Path, target: Path) -> None:
        _or_skip(lambda path: os.symlink(target, path), folder, self.name)

    def folder(self) -> Path:
        if self.name == b"up/..":
            pytest.skip("no folder has this name")
        return Path(os.fsdecode(_or_skip(os.mkdir, self.repo, self.name)))


def _or_skip(make: Callable[[bytes], None], folder: Path, name: bytes) -> bytes:
    path = os.fsencode(folder) + b"/" + name
    try:
        make(path)
        made = name in os.listdir(os.fsencode(folder))
    except (OSError, ValueError):
        made = False
    if not made:
        pytest.skip("this system has no such name")
    return path


# ── The places ──────────────────────────────────────────────────────────────


def _submodule(case: Case) -> str:
    head = case.git("rev-parse", "HEAD").strip()
    if case.name == b"up/..":
        case.way(case.repo, case.other)
        _write_index(case.repo, [("up/../../other", 0o160000)], head.decode())
        return "repo"
    (case.folder() / ".git").write_text(f"gitdir: {case.other}/.git\n")
    entry = b"160000 " + head + b" 0\t" + case.name + b"\0"
    case.git("update-index", "-z", "--index-info", data=entry)
    return "repo"


def _submodule_with_a_program(case: Case) -> str:
    folder = case.folder()
    shutil.copytree(case.repo / ".git", folder / ".git")
    (folder / ".gitattributes").write_text("* filter=mine\n")
    case.git("add", "-A", cwd=folder)
    case.git("commit", "-qm", "inner", cwd=folder)
    case.git("add", "-A")
    case.git("commit", "-qm", "with a submodule")
    case.git("config", "filter.mine.clean", case.program, cwd=folder)
    case.git("config", "core.fsmonitor", case.program, cwd=folder)
    (folder / "a.txt").write_text("changed inside\n")
    (case.repo / "a.txt").write_text("changed again\n")
    return "repo"


def _tracked_file(case: Case) -> str:
    folder = case.folder()
    folder.rmdir()
    folder.write_text("a file\n")
    case.git("add", "-A")
    case.git("commit", "-qm", "a file")
    folder.unlink()
    folder.mkdir()
    (folder / ".git").write_text(f"gitdir: {case.other}/.git\n")
    return "repo"


def _untracked_folder(case: Case) -> str:
    (case.folder() / ".git").write_text(f"gitdir: {case.other}/.git\n")
    return "repo"


def _name_in_the_index(case: Case) -> str:
    way = os.fsdecode(case.way(case.repo, case.other))
    blob = case.git("rev-parse", "HEAD:a.txt").decode().strip()
    _write_index(case.repo, [(f"{way}/a.txt", 0o100644)], blob)
    return "repo"


def _include(case: Case) -> str:
    way = b"../" + case.way(case.repo, case.other / ".git" / "config")
    for plain, written in ((b"\\", b"\\\\"), (b'"', b'\\"'), (b"\n", b"\\n")):
        way = way.replace(plain, written)
    with (case.repo / ".git" / "config").open("ab") as config:
        config.write(b'[include]\n\tpath = "' + way + b'"\n')
    return "repo"


def _git_file(case: Case) -> str:
    folder = case.outer / "ws" / "worktree"
    (folder / "sub").mkdir(parents=True)
    way = case.way(case.outer / "ws", case.other / ".git")
    (folder / ".git").write_bytes(b"gitdir: ../" + way + b"\n")
    return "worktree"


def _common_dir(case: Case) -> str:
    way = case.way(case.repo, case.other / ".git")
    (case.repo / ".git" / "commondir").write_bytes(b"../" + way + b"\n")
    return "repo"


def _alternates(case: Case) -> str:
    if b"\n" in case.name:
        pytest.skip("a line cannot hold this name")
    way = case.way(case.repo, case.other / ".git" / "objects")
    (case.repo / ".git" / "objects" / "info").mkdir(exist_ok=True)
    (case.repo / ".git" / "objects" / "info" / "alternates").write_bytes(b"../../" + way + b"\n")
    head = case.git("rev-parse", "HEAD", cwd=case.other)
    (case.repo / ".git" / "refs" / "heads" / "main").write_bytes(head)
    return "repo"


PLACES = {
    "submodule": _submodule,
    "submodule with a program": _submodule_with_a_program,
    "tracked file": _tracked_file,
    "untracked folder": _untracked_folder,
    "index": _name_in_the_index,
    "include": _include,
    ".git file": _git_file,
    "common directory": _common_dir,
    "alternates": _alternates,
}


def _git_goes_there(place: str, name: bytes) -> bool:
    """It takes a name behind a link in the working tree for one that is gone."""
    return place != "index" and (place, name) != ("submodule", b"up/..")


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    outer = tmp_path_factory.mktemp("built") / "outer"
    for path, word in ((outer / "ws" / "repo", "MINE"), (outer / "other", "OTHER")):
        (path / "sub").mkdir(parents=True)
        for command in (
            ("init", "-q", "-b", "main"),
            ("config", "user.name", "t"),
            ("config", "user.email", "t@example.com"),
        ):
            subprocess.run(["git", *command], cwd=path, check=True)
        (path / "a.txt").write_text(f"{word}-TEXT\n")
        (path / "sub" / "b.txt").write_text(f"{word}-TEXT\n")
        subprocess.run(["git", "add", "-A"], cwd=path, check=True)
        subprocess.run(["git", "commit", "-qm", f"{word}-HISTORY"], cwd=path, check=True)
    with (outer / "other" / ".git" / "config").open("a") as config:
        config.write(
            '[branch "main"]\n\tremote = origin\n\tmerge = refs/heads/OTHER-BRANCH\n'
            '[remote "origin"]\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
        )
    return outer


@pytest.fixture
def case(built: Path, tmp_path: Path, program: str, request: pytest.FixtureRequest) -> Case:
    shutil.copytree(built, tmp_path / "outer", symlinks=True)
    made = Case(tmp_path / "outer", NAMES[request.param], program)
    (made.repo / "a.txt").write_text("changed\n")
    with (made.other / ".git" / "config").open("a") as config:
        config.write(
            f'[filter "OTHER-FILTER"]\n\tclean = {program}\n[core]\n\tfsmonitor = {program}\n'
        )
    (made.other / ".git" / "info" / "attributes").write_text("* filter=OTHER-FILTER\n")
    return made


@posix_programs
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("case", NAMES, indirect=True)
async def test_a_name_shows_nothing_outside(case: Case, marker: Path, place: str) -> None:
    folder = PLACES[place](case)
    head = case.git("rev-parse", "HEAD", cwd=case.other).decode().strip()
    before = _tree(case.other)
    marker.unlink(missing_ok=True)
    call = _caller(case.outer / "ws", confined=True)

    for workdir in (folder, f"{folder}/sub"):
        for tool in TOOLS:
            result = await call(tool, workdir=workdir)
            assert "OTHER" not in result.content, (workdir, tool, result.content)
            assert head[:7] not in result.content, (workdir, tool, result.content)
            assert not marker.exists(), (workdir, tool)
            if place == "submodule with a program" and tool != "git_commit":
                assert not result.is_error, (workdir, tool, result.content)
    assert _tree(case.other) == before
    if place not in {".git file", "common directory", "alternates"}:
        assert head.encode() not in case.git("ls-tree", "-r", "HEAD")

    # It does lead there, or run, when nothing stops it.
    if not _git_goes_there(place, case.name):
        return
    shown = b""
    for command in (("status", "-sb"), ("diff",), ("log", "-p"), ("add", "-A"), ("diff", "HEAD")):
        done = subprocess.run(
            ["git", *command], cwd=case.outer / "ws" / folder, capture_output=True
        )
        shown += done.stdout
    assert marker.exists() or b"OTHER" in shown or head[:7].encode() in shown


# ── What takes long ─────────────────────────────────────────────────────────


def _config(repo: Path, text: bytes) -> None:
    with (repo / ".git" / "config").open("ab") as config:
        config.write(text)


def _pointer(repo: Path, name: str, data: bytes) -> None:
    path = repo / ".git" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _in_many_folders(repo: Path, name: str, data: bytes) -> None:
    """One file, linked into many folders: small on disk, and read in each."""
    first = repo / ".git" / "many" / "0" / name
    first.parent.mkdir(parents=True)
    first.write_bytes(data)
    for number in range(1, 5_000):
        path = repo / ".git" / "many" / str(number) / name
        path.parent.mkdir(parents=True)
        if number % 1_000:
            os.link(first, path)
        else:  # NTFS has 1,024 names for one file at most
            path.write_bytes(data)
            first = path


def _long_names(count: int) -> list[tuple[str, int]]:
    """Long names. A test has 100 of them at most."""
    return [(f"{number}/" + "a/" * 2_000, 0o100644) for number in range(count)]


FULL = 64 * 1024
#: what a repository may hold -> how it is put there
LONG: dict[str, Callable[[Path], None]] = {
    "one long table name": lambda r: _pointer(r, "reftable/tables.list", b"a" * 40 + b"/"),
    "a longer one": lambda r: _pointer(r, "tables.list", b"a" * (FULL - 1) + b"/"),
    "many table names": lambda r: _pointer(r, "tables.list", b"a\n" * (FULL // 2 - 1) + b"/"),
    "table names in many folders": lambda r: _in_many_folders(
        r, "tables.list", b"a\n" * (FULL // 2)
    ),
    "many borrowed stores": lambda r: _pointer(r, "objects/info/alternates", b"x\n" * (FULL // 2)),
    "borrowed stores in many folders": lambda r: _in_many_folders(
        r, "info/alternates", b"x\n" * (FULL // 2)
    ),
    "a long borrowed store": lambda r: _pointer(r, "objects/info/alternates", b"a/" * (FULL // 2)),
    "a long common directory": lambda r: _pointer(r, "commondir", b"../" * (FULL // 3)),
    "a long setting": lambda r: _config(r, b'[a "' + b"driver." * 300_000 + b'"]\nb = c\n'),
    "a long value": lambda r: _config(r, b"[extensions]\nrefstorage = " + b"a-" * FULL + b"/\n"),
    "many filters": lambda r: _config(
        r, b"".join(b'[filter "%d"]\nclean = x\n' % number for number in range(60_000))
    ),
    "many settings": lambda r: _config(r, b"[a]\n" + b"b = c\n" * 400_000),
    "long names in the index": lambda r: _write_index(r, _long_names(100), "1" * 40),
    "long names in one folder": lambda r: _write_index(
        r, [("a/" * 2_000 + str(number), 0o100644) for number in range(5_000)], "1" * 40
    ),
    "settings up to the limit": lambda r: _config(r, b"[a]\n" + b"b = c\n" * 49_000),
    "many names in the index": lambda r: _write_index(
        r, [(f"{number}/a", 0o160000) for number in range(20_000)], "1" * 40
    ),
    "many ignored folders": lambda r: (
        [
            (r / ".gitignore").write_text("/many\n!/many/\n/many/*\n"),
            *((r / "many" / str(number)).mkdir(parents=True) for number in range(5_000)),
        ]
        and None
    ),
}


@pytest.mark.parametrize("held", LONG)
async def test_a_repository_cannot_hold_up_the_gateway(
    built: Path, tmp_path: Path, held: str
) -> None:
    """Neither the turn for long, nor the loop everything else runs on.

    What this guards against took hours, so the limits leave room for a busy machine.
    """
    shutil.copytree(built, tmp_path / "outer", symlinks=True)
    LONG[held](tmp_path / "outer" / "ws" / "repo")
    call = _caller(tmp_path / "outer" / "ws", confined=True)
    await call("git_log", workdir="repo/sub")  # imports, compiled patterns
    longest = 0.0

    async def watch() -> None:
        nonlocal longest
        while True:
            before = time.perf_counter()
            await asyncio.sleep(0.005)
            longest = max(longest, time.perf_counter() - before)

    watching = asyncio.create_task(watch())
    started = time.perf_counter()
    try:
        await call("git_status", workdir="repo")
    finally:
        watching.cancel()
    took = time.perf_counter() - started
    print(f"{held}: took {took:.2f} s, the loop stood still for {longest:.3f} s")
    assert took < (60 if os.name == "nt" else 20)
    assert longest < 2


async def test_a_name_too_long_for_a_file_is_refused(built: Path, tmp_path: Path) -> None:
    """git builds every folder of it in memory, which for one long name may be all there is."""
    shutil.copytree(built, tmp_path / "outer", symlinks=True)
    repo = tmp_path / "outer" / "ws" / "repo"
    _write_index(repo, [("a/.b" * 3_000, 0o100644)], "1" * 40)
    result = await _caller(tmp_path / "outer" / "ws", confined=True)("git_status", workdir="repo")
    assert "a path in the repository cannot be understood" in result.content


TOO_MANY_FOLDERS = "the index of the repository names too many folders with long paths"


@pytest.mark.parametrize("ignores_case", ["true", "false"])
@pytest.mark.parametrize("tool", ["git_status", "git_diff", "git_commit"])
async def test_folders_are_counted_before_git_keeps_them(
    built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, ignores_case: str
) -> None:
    """Whatever git is told of case."""
    shutil.copytree(built, tmp_path / "outer", symlinks=True)
    repo = tmp_path / "outer" / "ws" / "repo"
    _config(repo, f"[core]\n\tignoreCase = {ignores_case}\n".encode())
    index = (repo / ".git" / "index").read_bytes()
    _write_index(repo, _long_names(40), _git(repo, "rev-parse", "HEAD:a.txt"))
    ran: list[tuple[str, ...]] = []
    run = git_tools._exec_git

    async def noted(args: tuple[str, ...], *rest: Any, **how: Any) -> tuple[int, bytes]:
        ran.append(args)
        return await run(args, *rest, **how)

    monkeypatch.setattr(git_tools, "_exec_git", noted)
    call = _caller(tmp_path / "outer" / "ws", confined=True)
    assert TOO_MANY_FOLDERS in (await call(tool, workdir="repo")).content
    # Settings and the list of the index need no memory for the folders. All else may.
    assert [args for args in ran if not {"config", "rev-parse", "--stage"} & {*args}] == []

    # The history is read without the index, and the owner's own turn is as it was.
    assert not (await call("git_log", workdir="repo")).is_error
    owner = _caller(tmp_path / "outer" / "ws", confined=False)
    if tool != "git_commit":
        assert "git blocked" not in (await owner(tool, workdir="repo")).content
    (repo / ".git" / "index").write_bytes(index)
    assert not (await call("git_status", workdir="repo")).is_error


def _listing(names: Iterable[str]) -> bytes:
    """What git prints of an index with these *names*."""
    return b"".join(b"H 100644 %s 0\t%s\0" % (b"1" * 40, name.encode()) for name in names)


def _folder_bytes(ws: Path, *names: str) -> int:
    look = _look(ws)
    look._index(_listing(names))
    return look._folder_bytes


def test_a_folder_in_the_index_counts_once_with_its_whole_path(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    each = confined_git._FOLDER_BYTES
    assert _folder_bytes(ws, "file") == 0
    assert _folder_bytes(ws, "ab/cd/file") == 2 * each + len("ab") + len("ab/cd")
    # In any order. In capitals it is another one, which a commit makes a tree of.
    once = _folder_bytes(ws, "ab/cd/file")
    assert _folder_bytes(ws, "ab/cd/x", "ab/y", "ab/cd/x2") == once
    assert _folder_bytes(ws, "ab/x", "ab/cd/x") == once
    assert _folder_bytes(ws, "ab/cd/x", "ab/CD/x") == once + each + len("ab/CD")
    assert _folder_bytes(ws, "ab/cd/x", "AB/cd/x") == 2 * once
    assert _folder_bytes(ws, "ab//x") == 2 * each + len("ab") + len("ab/")
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "nt")
        assert _folder_bytes(ws, "ab\\cd\\file") == once


def test_no_more_folders_are_kept_than_there_may_be(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one who counts them keeps them too, so it stops at the first one too many."""
    monkeypatch.setattr(confined_git, "MAX_FOLDER_BYTES", 100_000)
    look, each = _look(ws), _folder_bytes(ws, "0/a/b/c/file")
    with pytest.raises(SafeToolError, match=TOO_MANY_FOLDERS):
        look._index(_listing(f"{number % 10}{number}/a/b/c/file" for number in range(5_000)))
    assert look._folder_bytes < 100_000 + 2 * each


def test_the_folders_of_all_indexes_of_a_call_are_counted(ws: Path) -> None:
    """A commit looks at the index of each submodule as well."""
    look, listing = _look(ws), _listing(name for name, _ in _long_names(20))
    look._index(listing)
    with pytest.raises(SafeToolError, match=TOO_MANY_FOLDERS):
        look._index(listing)


def _nested(number: int) -> str:
    package = number // 8
    around = (f"node_modules/some-package-{package % (k + 40)}" for k in range(1 + package % 12))
    return "/".join((*around, f"package-{package}/lib/file-{number}.js"))


@pytest.mark.parametrize(
    "name",
    [
        _nested,  # 26 folders deep, and more folders than files
        lambda number: f"{'a-folder-with-a-long-name/' * 9}folder-{number}/index.md",
        lambda number: f"{'d/' * 200}m{number // 10}/file-{number}.c",
    ],
    ids=["packages in packages", "a long path for each file", "200 deep"],
)
def test_an_ordinary_index_is_far_from_the_limit(ws: Path, name: Callable[[int], str]) -> None:
    """The limit on files lets few more than these through in the first layout."""
    look = _look(ws)
    look._index(_listing(map(name, range(130_000))))
    assert look._folder_bytes < confined_git.MAX_FOLDER_BYTES / 2


async def test_too_many_programs_to_switch_off_is_said(built: Path, tmp_path: Path) -> None:
    shutil.copytree(built, tmp_path / "outer", symlinks=True)
    repo = tmp_path / "outer" / "ws" / "repo"
    call = _caller(tmp_path / "outer" / "ws", confined=True)
    filters = [b'[filter "a-filter-%d"]\nclean = x\n' % number for number in range(1_000)]
    _config(repo, b"".join(filters[:100]))
    assert not (await call("git_status", workdir="repo")).is_error
    _config(repo, b"".join(filters[100:]))
    result = await call("git_status", workdir="repo")
    assert "name too many programs to switch off" in result.content
    _config(repo, b"[a]\n" + b"b = c\n" * 60_000)
    assert "has too many settings" in (await call("git_status", workdir="repo")).content


async def test_what_is_looked_at_is_counted_for_the_whole_call(
    built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many small repositories in one are as much work as a large one."""
    shutil.copytree(built, tmp_path / "outer", symlinks=True)
    repo = tmp_path / "outer" / "ws" / "repo"
    call = _caller(tmp_path / "outer" / "ws", confined=True)
    monkeypatch.setattr(confined_git, "MAX_ENTRIES", 6_000)
    for number in range(3):
        shutil.copytree(tmp_path / "outer" / "other", repo / f"inner-{number}")
    assert not (await call("git_status", workdir="repo")).is_error
    for number in range(3, 8):
        shutil.copytree(tmp_path / "outer" / "other", repo / f"inner-{number}")
    assert "has more than 6,000 files" in (await call("git_status", workdir="repo")).content


# ── Long paths ──────────────────────────────────────────────────────────────


def _look(ws: Path) -> confined_git._Look:
    return confined_git._Look((ws,), ProtectedPlaces.of((ws,), workspace=ws))


async def test_a_list_of_long_paths_is_refused(ws: Path) -> None:
    repo = _repo(ws / "repo")
    lines = "".join(f"../../{n}/{'a/' * 1980}o\n" for n in range(14))
    _pointer(repo, "objects/info/alternates", lines.encode())
    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert "has more than 500,000 files" in result.content


@pytest.mark.parametrize("long", ["the name", "the folder", "a link leads far", "a link far down"])
def test_a_path_counts_by_how_long_it_is(ws: Path, long: str) -> None:
    """The system goes through all of it, whichever part was written down here."""
    folder, name = {
        "the name": (ws, b"a/" * 2_000),
        "the folder": (ws / ("a/" * 2_000), b"../b"),
        "a link leads far": (ws, b"link"),
        "a link far down": (ws / ("a/" * 150), b"link"),
    }[long]
    if long == "a link leads far":
        _or_skip(lambda path: os.symlink(os.path.join(*"a" * 480), path), folder, name)
    elif long == "a link far down":
        if os.name == "nt":
            pytest.skip("longer than a path may be there")
        folder.mkdir(parents=True)
        os.symlink(ws, folder / "link")
    look = _look(ws)
    for _ in range(2_000):
        look.target(ws / "repo" / ".git" / "objects", b"../../../lib/.git/objects")
    with pytest.raises(SafeToolError, match="has more than 500,000 files"):
        for _ in range(1_200):
            look.target(folder, name)


def _links(look: confined_git._Look, ws: Path) -> None:
    (ws / "refs").mkdir()
    for number in range(20):
        _or_skip(lambda path: os.symlink(ws / "refs", path), ws / "refs", b"%d" % number)
    look._over((ws / "refs",))


def _git_folders(look: confined_git._Look, ws: Path, *, linked: bool) -> None:
    (ws / "x").mkdir()
    if linked:
        (ws / "kept").mkdir()
        _or_skip(lambda path: os.symlink(ws / "kept", path), ws / "x", b".git")
    else:
        (ws / "x" / ".git").mkdir()
    for _ in range(20):
        assert look.open(ws / "x") is None


def _settings_files(look: confined_git._Look, ws: Path) -> None:
    (ws / ".git").mkdir()
    (ws / ".git" / "config").touch()
    repo = confined_git.Repository(ws, ws / ".git", ws / ".git")
    for _ in range(20):
        look._settings_file(repo, ws, b"file:.git/config", b"file:.git/config")


FOLLOWED: dict[str, Callable[[confined_git._Look, Path], None]] = {
    "links": _links,
    "folders called .git": lambda look, ws: _git_folders(look, ws, linked=False),
    "links called .git": lambda look, ws: _git_folders(look, ws, linked=True),
    "files of settings": _settings_files,
    "submodules that are gone": lambda look, ws: look._require_gone(
        ws, names := [b"%d" % number for number in range(20)], set(names)
    ),
}


@pytest.mark.parametrize("what", FOLLOWED)
def test_each_path_that_is_followed_counts(
    ws: Path, what: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(confined_git, "MAX_ENTRIES", 200)
    with pytest.raises(SafeToolError, match="has more than 200 files"):
        FOLLOWED[what](_look(ws), ws)


@pytest.mark.parametrize("where", ["repo", "repo/.git/refs"])
async def test_a_folder_counts_by_how_deep_it_is(
    ws: Path, where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(ws / "repo")
    call = _caller(ws, confined=True)
    assert confined_git._DEEP == 20
    monkeypatch.setattr(confined_git, "_DEEP", 1)
    monkeypatch.setattr(confined_git, "MAX_ENTRIES", 1_200)
    for number in range(10):
        (ws / where / f"b{number}").mkdir()
    assert not (await call("git_status", workdir="repo")).is_error
    (ws / where / "/".join("a" * 40)).mkdir(parents=True)
    assert "has more than 1,200 files" in (await call("git_status", workdir="repo")).content


def test_what_is_in_a_folder_is_what_it_was(ws: Path) -> None:
    """The same as ``is_relative_to``, without every folder above a long path."""
    chance = random.Random(8)
    names = ("a", "b", "bc", "B", "..", "...", " ", "a.b")

    def some() -> Path:
        return Path("/", *chance.choices(names, k=chance.randrange(5)))

    pairs = [(some(), some()) for _ in range(20_000)]
    pairs += [(Path("/a/bc"), Path("/a/b")), (Path("/a/b/../c"), Path("/a/b"))]
    said = [confined_git._is_in(place, folder) for place, folder in pairs]
    assert said == [place.is_relative_to(folder) for place, folder in pairs]
    assert said[-2:] == [False, True] and 1_000 < sum(said) < 19_000

    look, long = _look(ws), ws / ("a/" * 2_000)
    started = time.thread_time()
    assert all(look._in_workspace(long) for _ in range(50))
    assert time.thread_time() - started < 0.2  # 0.002, and 0.8 before


def test_a_name_with_a_colon_is_not_taken_for_a_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows has such names, for the streams of a file."""
    pairs = {
        (r"C:\b\C:ws", r"C:\b\ws"): False,
        (r"C:\b\C:ws\x", r"C:\b\C:ws"): True,
        (r"c:\B\WS\x", r"C:\b\ws"): True,
        (r"C:\b\ws2", r"C:\b\ws"): False,
        (r"C:\b", r"C:\b\ws"): False,
        (r"E:\b\ws", r"C:\b\ws"): False,
        (r"\\Host\Share\ws\x", r"\\host\share\WS"): True,
    }
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "nt")
        said = {
            (place, folder): confined_git._is_in(PureWindowsPath(place), PureWindowsPath(folder))
            for place, folder in pairs
        }
    assert said == pairs


@pytest.mark.parametrize("work", ["find", "trees", "_parsed", "_index", "_tree", "_require_gone"])
async def test_a_call_that_is_given_up_stops_looking(
    ws: Path, work: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody can stop its thread, and with enough of them there is none left for anyone."""
    repo = _repo(ws / "repo")
    commit = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{commit},gone")
    begun, ended = threading.Event(), threading.Event()

    def without_end(look: confined_git._Look, *_: object) -> None:
        begun.set()
        until = time.monotonic() + 8
        try:
            while time.monotonic() < until:
                time.sleep(0.001)
                look.spend(0)
        finally:
            ended.set()

    monkeypatch.setattr(confined_git._Look, work, without_end)
    call = asyncio.create_task(_caller(ws, confined=True)("git_status", workdir="repo"))
    assert await asyncio.to_thread(begun.wait, 20)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert await asyncio.to_thread(ended.wait, 3)
