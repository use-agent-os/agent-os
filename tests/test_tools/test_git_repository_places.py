"""Where a confined turn's git may find the parts of a repository.

Nearly everything in a git directory can name a place somewhere else, and a
turn confined to its workspace may be working in a repository somebody else
wrote. The generated tests put a way out at every path a real git directory
has, so they hold for what a later git keeps there too.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import os
import re
import shutil
import struct
import subprocess
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest

from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime
from agentos.sandbox.sensitive_paths import ProtectedPlaces
from agentos.sandbox.types import SandboxRequest, SandboxResult
from agentos.tools import confined_git
from agentos.tools.builtin import git as git_tools
from agentos.tools.types import SafeToolError
from tests.test_tools import test_git_confinement as shared
from tests.test_tools.test_git_confinement import (
    READS,
    TOOLS,
    _caller,
    _git,
    _repo,
    _with_attribute,
    _write_over,
    posix_programs,
)

# The fixtures of that module: the owner's configuration, a workspace, a program.
_host, ws, marker, program = shared._host, shared.ws, shared.marker, shared.program


def _git_version() -> tuple[int, ...]:
    said = subprocess.run(["git", "version"], capture_output=True, text=True).stdout
    return tuple(int(number) for number in re.findall(r"\d+", said)[:2])


since_2_45 = pytest.mark.skipif(_git_version() < (2, 45), reason="needs git 2.45")


def _tree(folder: Path) -> dict[str, tuple[int, int]]:
    """Every entry below *folder*, to see that a call left it alone."""
    return {
        str(path.relative_to(folder)): (path.lstat().st_mtime_ns, path.lstat().st_size)
        for path in folder.rglob("*")
    }


# ── A way out at every path ─────────────────────────────────────────────────


def _full_repository(path: Path, word: str, kind: str) -> Path:
    """A repository with a bit of everything, a submodule and a linked worktree."""
    source = _repo(path.parent / f"{path.name}-source", f"{word}-SUB", f"{word}-SUB-TEXT")
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main", *(["--ref-format=reftable"] * (kind == "reftable")))
    _git(path, "config", "protocol.file.allow", "always")
    _git(path, "config", "core.logAllRefUpdates", "always")
    (path / "a.txt").write_text(f"{word}-TEXT\n", encoding="utf-8")
    (path / "dir").mkdir()
    (path / "dir" / "b.txt").write_text(f"{word}-TEXT in a folder\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", f"{word}-FIRST")
    _git(path, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _git(path, "commit", "-qm", f"{word}-SECOND")
    _git(path, "tag", "-am", f"{word}-TAG", f"{word}-tag")
    _git(path, "branch", f"{word}-branch")
    _git(path, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(path, "notes", "add", "-m", f"{word}-NOTE")
    (path / "a.txt").write_text(f"{word}-STASHED\n", encoding="utf-8")
    _git(path, "stash", "-q")
    if kind == "packed":
        _git(path, "pack-refs", "--all")
        _git(path, "-c", "gc.writeCommitGraph=true", "gc", "-q")
        _git(path, "commit-graph", "write", "--reachable", "--split")
        _git(path, "multi-pack-index", "write")
        _git(path / "sub", "gc", "-q")
    _git(path, "worktree", "add", "-q", str(path / "wt"), "-b", f"{word}-worktree")
    (path / "a.txt").write_text(f"{word}-CHANGED\n", encoding="utf-8")
    (path / "wt" / "a.txt").write_text(f"{word}-CHANGED\n", encoding="utf-8")
    return path


#: Names no git writes today.
_NEW_NAMES = ("future", "objects/future/store", "future/refs", "worktrees/wt/future")


def _paths(*repositories: Path) -> list[str]:
    """Every path in the git directories of *repositories*, files and folders."""
    found = {
        path.relative_to(repo / ".git").as_posix()
        for repo in repositories
        for path in (repo / ".git").rglob("*")
    }
    return sorted({*found, *_NEW_NAMES, "commondir", "objects/info/alternates"})


def _work_folder(path: str) -> str:
    """The folder of the repository whose git uses *path* of the git directory."""
    part = path.split("/")[0]
    return {"worktrees": "wt", "modules": "sub"}.get(part, ".")


@contextlib.contextmanager
def _in_place_of(path: Path, put_aside: Path) -> Iterator[None]:
    """*path* free for something else, and as it was afterwards."""
    made = [parent for parent in path.parents if not os.path.lexists(parent)]
    path.parent.mkdir(parents=True, exist_ok=True)
    there = os.path.lexists(path)
    if there:
        path.rename(put_aside)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
        if there:
            put_aside.rename(path)
        for parent in made:
            parent.rmdir()


KINDS = ["loose", "packed", pytest.param("reftable", marks=since_2_45)]


@pytest.mark.parametrize("way", ["direct", "through a folder inside"])
@pytest.mark.parametrize("kind", KINDS)
async def test_a_link_out_at_any_path_is_refused(ws: Path, kind: str, way: str) -> None:
    mine = _full_repository(ws / "repo", "MINE", kind)
    other = _full_repository(ws.parent / "other", "OTHER", kind)
    before = _tree(other)
    call = _caller(ws, confined=True)
    for folder in (".", "wt", "sub"):  # all three work as they are
        for tool in READS:
            result = await call(tool, workdir=f"repo/{folder}")
            assert not result.is_error, result.content

    paths = _paths(mine, other)
    assert len(paths) > 60
    for path in paths:
        target = other / ".git" / path
        if not target.exists():
            target = other / ".git"
        if way != "direct":
            inside = ws / "inside"
            inside.mkdir(exist_ok=True)
            (inside / "link").unlink(missing_ok=True)
            os.symlink(target, inside / "link", target_is_directory=target.is_dir())
            target = inside
        with _in_place_of(mine / ".git" / path, ws / "aside"):
            os.symlink(target, mine / ".git" / path, target_is_directory=target.is_dir())
            for tool in TOOLS:
                result = await call(tool, workdir=f"repo/{_work_folder(path)}")
                assert result.is_error, (path, tool, result.content)
                assert "git blocked: " in result.content, (path, tool, result.content)
                assert "OTHER" not in result.content, (path, tool)
                assert str(other) not in result.content, (path, tool)
    assert _tree(other) == before


@pytest.mark.parametrize("kind", KINDS)
async def test_a_path_out_in_any_file_shows_nothing(ws: Path, kind: str) -> None:
    """The same with a file that names the place, as ``commondir`` does."""
    mine = _full_repository(ws / "repo", "MINE", kind)
    other = _full_repository(ws.parent / "other", "OTHER", kind)
    head = _git(other, "rev-parse", "HEAD")
    before = _tree(other)
    call = _caller(ws, confined=True)

    out = (other / ".git").as_posix()
    pointers = {
        "commondir": f"{out}\n",
        "alternates": f"{out}/objects\n",
        "tables.list": f"{out}/reftable/x\n",
    }
    answers = {tool: 0 for tool in TOOLS}
    for number, path in enumerate(_paths(mine)):
        # A file among the objects or logs is no pointer, whatever its name is.
        name = path.rpartition("/")[2]
        if path.startswith(("objects/", "modules/sub/objects/", "logs/")) and name not in pointers:
            continue
        if os.name == "nt" and number % 4 and name not in pointers:
            continue  # over 2,000 gits for all of them, and each takes far longer to start there
        folder = _work_folder(path)
        with _in_place_of(mine / ".git" / path, ws / "aside"):
            text = pointers.get(name, f"gitdir: {out}\n")
            (mine / ".git" / path).write_text(text, encoding="utf-8", newline="\n")
            # A commit is made in a copy: it would change what the next path finds.
            copy = f"copies/{number}"
            shutil.copytree(mine, ws / copy, symlinks=True)
            in_copy = copy if folder == "wt" else f"{copy}/{folder}"
            for tool in TOOLS:
                workdir = in_copy if tool == "git_commit" else f"repo/{folder}"
                result = await call(tool, workdir=workdir)
                answers[tool] += not result.is_error
                assert "OTHER" not in result.content, (path, tool, result.content)
                assert head[:7] not in result.content, (path, tool, result.content)
    assert all(answers.values()), "git answered nowhere, so this showed nothing"
    assert _tree(other) == before


# ── The files that name a place ─────────────────────────────────────────────


def _planted(ws: Path, name: str, **files: bytes) -> Path:
    """A folder with a git directory of these files, ``__`` for a folder in it."""
    folder = ws / name
    git_dir = folder / ".git"
    for part in ("objects/info", "refs/heads"):
        (git_dir / part).mkdir(parents=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n")
    for file, data in files.items():
        (git_dir / file.replace("__", "/")).write_bytes(data)
    return folder


def _make_folder_not_utf8(path: bytes) -> bool:
    """Whether there is one now. macOS refuses such a name (``EILSEQ``)."""
    try:
        os.mkdir(path)
    except OSError as error:
        if error.errno != errno.EILSEQ:
            raise
        return False
    return True


@pytest.mark.parametrize(
    "written",
    [
        pytest.param(lambda place: place + b"\n", id="plain"),
        pytest.param(lambda place: place + b"\r\n", id="carriage return"),
        pytest.param(lambda place: place + b"/\xff/..\n", id="not UTF-8"),
        pytest.param(lambda place: place + b"\0\n", id="zero byte"),
        pytest.param(lambda place: b"../" * 40 + place[1:] + b"\n", id="relative"),
        pytest.param(lambda place: b"x/../" + b"../" * 40 + place[1:] + b"\n", id="up again"),
        pytest.param(lambda place: place + b"\n" * 70_000, id="long"),
    ],
)
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_common_directory_outside(
    ws: Path, tool: str, written: Callable[[bytes], bytes]
) -> None:
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    place = os.fsencode((other / ".git").as_posix())
    _planted(ws, "folder", commondir=written(place))
    if b"\xff" in written(place) and os.name == "posix":
        # Without it git itself gets nowhere; what is asked for is refused all the same.
        _make_folder_not_utf8(os.fsencode(other / ".git") + b"/\xff")

    result = await _caller(ws, confined=True)(tool, workdir="folder")
    assert "git blocked: the repository is kept outside the workspace" in result.content or (
        "cannot be understood" in result.content
    )
    assert "OTHER" not in result.content
    assert _git(other, "log", "--format=%s") == "OTHER-HISTORY"


@pytest.mark.parametrize("name", [".git", "commondir", "objects/info/alternates", "tables.list"])
async def test_a_pointer_that_is_no_file_is_refused(ws: Path, name: str) -> None:
    """Never taken for one that is not there: what git makes of it would be a guess."""
    folder = _planted(ws, "folder")
    pointer = folder / ".git" / name
    if name == ".git":
        _git(ws, "init", "-q", "real")
        shutil.rmtree(folder / ".git")
        pointer = folder / ".git"
        pointer.symlink_to(ws / "real" / ".git" / "HEAD")
    else:
        pointer.mkdir()
    result = await _caller(ws, confined=True)("git_log", workdir="folder")
    assert "in the repository is not an ordinary file" in result.content


@pytest.mark.parametrize("line", ["#x\n{}", '"{}"', "missing\n{}"])
async def test_borrowed_objects_outside(ws: Path, line: str) -> None:
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    store = (other / ".git" / "objects").as_posix()
    folder = _planted(ws, "folder", objects__info__alternates=line.format(store).encode() + b"\n")
    (folder / ".git" / "refs" / "heads" / "main").write_text(_git(other, "rev-parse", "HEAD"))
    assert "OTHER" in _git(folder, "log", "--format=%s")

    result = await _caller(ws, confined=True)("git_log", workdir="folder")
    assert "git blocked: " in result.content


@pytest.mark.skipif(os.name == "nt", reason="no such file name on Windows")
@pytest.mark.parametrize("file", [".git", "commondir", "alternates"])
async def test_a_name_with_a_line_end_in_it(ws: Path, file: str) -> None:
    """Read as text it is the name of another folder, one that is inside."""
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    os.symlink(other, ws / "a\rb", target_is_directory=True)
    _repo(ws / "a\nb", "DECOY")
    if file == ".git":
        folder = ws / "folder"
        folder.mkdir()
        (folder / ".git").write_bytes(b"gitdir: ../a\rb/.git\n")
    elif file == "commondir":
        folder = _planted(ws, "folder", commondir=b"../../a\rb/.git\n")
    else:
        store = b"../../../a\rb/.git/objects\n"
        folder = _planted(ws, "folder", objects__info__alternates=store)
        (folder / ".git" / "refs" / "heads" / "main").write_text(_git(other, "rev-parse", "HEAD"))
    assert _git(folder, "log", "--format=%s") == "OTHER-HISTORY"

    result = await _caller(ws, confined=True)("git_log", workdir="folder")
    assert "outside the workspace" in result.content


@pytest.mark.parametrize("info", ["info", "INFO"])
async def test_borrowed_objects_named_through_a_link(ws: Path, info: str) -> None:
    """The list is found where git finds it, whatever the folder it is in is called."""
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    folder = _planted(ws, "folder")
    (folder / ".git" / "refs" / "heads" / "main").write_text(_git(other, "rev-parse", "HEAD"))
    (ws / "list").mkdir()
    (ws / "list" / "alternates").write_bytes(b"../../../../other/.git/objects\n")
    (folder / ".git" / "objects" / "info").rmdir()
    os.symlink(ws / "list", folder / ".git" / "objects" / info, target_is_directory=True)
    if info == "info":
        assert _git(folder, "log", "--format=%s") == "OTHER-HISTORY"

    result = await _caller(ws, confined=True)("git_log", workdir="folder")
    assert result.is_error
    assert "OTHER" not in result.content


async def test_borrowed_objects_inside_work(ws: Path) -> None:
    """A shared clone, and one that borrows from a borrower."""
    _repo(ws / "first", "FIRST")
    _git(ws, "clone", "-q", "--shared", "first", "second")
    _git(ws, "clone", "-q", "--shared", "second", "third")
    call = _caller(ws, confined=True)
    assert "FIRST" in (await call("git_log", workdir="third")).content

    outside = _repo(ws.parent / "other", "OTHER-HISTORY")
    info = ws / "first" / ".git" / "objects" / "info" / "alternates"
    store = (outside / ".git" / "objects").as_posix()
    info.write_text(f"{store}\n", encoding="utf-8", newline="\n")
    assert "leads outside the workspace" in (await call("git_log", workdir="third")).content


async def test_a_path_that_older_gits_read_differently_is_refused(ws: Path) -> None:
    """``link/..`` is the folder the link is in for them, and is above its target for others."""
    _repo(ws / "other", "DECOY")
    (ws / "deep" / "er").mkdir(parents=True)
    os.symlink(ws / "deep" / "er", ws / "link", target_is_directory=True)
    store = b"../../../link/../../other/.git/objects\n"
    _planted(ws, "folder", objects__info__alternates=store)
    result = await _caller(ws, confined=True)("git_log", workdir="folder")
    assert "a path in the repository cannot be understood" in result.content


@pytest.mark.parametrize("laid_out", [False, True])
async def test_a_worktree_entry_made_up_outside_is_not_believed(ws: Path, laid_out: bool) -> None:
    """Whoever can write a folder outside cannot vouch there for a third repository."""
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    folder = ws / "folder"
    folder.mkdir()
    entry = ws.parent / "shared" / "worktrees" / "x"
    entry.mkdir(parents=True)
    if laid_out:
        for part in ("HEAD", "objects", "refs"):
            (ws.parent / "shared" / part).mkdir()
    (entry / "HEAD").write_text("ref: refs/heads/main\n")
    (entry / "gitdir").write_text(f"{(folder / '.git').as_posix()}\n")
    (entry / "commondir").write_text(f"{(other / '.git').as_posix()}\n")
    (folder / ".git").write_text(f"gitdir: {entry.as_posix()}\n")
    assert "OTHER-HISTORY" in _git(folder, "log", "--format=%s")

    result = await _caller(ws, confined=True)("git_log", workdir="folder")
    assert "kept outside the workspace" in result.content


@pytest.mark.parametrize("way", ["link", "borrowed objects", "included settings"])
async def test_the_repository_of_a_worktree_is_looked_over_too(ws: Path, way: str) -> None:
    main = _repo(ws / "main", "PROJECT-HISTORY")
    third = _repo(ws.parent / "third", "OTHER-HISTORY")
    _git(main, "worktree", "add", "-q", str(ws / "wt"), "-b", "topic")
    call = _caller(ws, confined=True)
    assert "PROJECT-HISTORY" in (await call("git_log", workdir="wt")).content

    if way == "link":
        os.symlink(third / ".git" / "refs" / "heads", main / ".git" / "refs" / "third")
    elif way == "borrowed objects":
        info = main / ".git" / "objects" / "info" / "alternates"
        store = (third / ".git" / "objects").as_posix()
        info.write_text(f"{store}\n", encoding="utf-8", newline="\n")
    else:
        _git(main, "config", "include.path", (third / ".git" / "config").as_posix())
    assert "git blocked: " in (await call("git_log", workdir="wt")).content


@pytest.mark.parametrize("form", ["absolute", "relative", "from a file inside", "condition"])
async def test_settings_included_from_outside_are_not_read(ws: Path, form: str) -> None:
    """A status names the upstream branch, so it would show another repository's."""
    lines = ws.parent / "other.gitconfig"
    lines.write_text(
        '[branch "main"]\n\tremote = OTHER-REMOTE\n\tmerge = refs/heads/x\n'
        '[remote "OTHER-REMOTE"]\n\tfetch = +refs/heads/*:refs/remotes/OTHER-REMOTE/*\n',
        encoding="utf-8",
    )
    repo = _repo(ws / "repo")
    path = lines.as_posix() if form != "relative" else "../../../other.gitconfig"
    if form == "from a file inside":
        (repo / "more").write_text(f"[include]\n\tpath = {path}\n", encoding="utf-8")
        path = "../more"
    key = "includeIf.onbranch:main.path" if form == "condition" else "include.path"
    _git(repo, "config", key, path)
    assert "OTHER-REMOTE" in _git(repo, "status", "--short", "--branch")

    for workdir in ("repo", "repo/.git/.."):
        result = await _caller(ws, confined=True)("git_status", workdir=workdir)
        assert "include a file outside the workspace" in result.content


@pytest.mark.parametrize("there", ["settings", "something else", "a folder", "nothing"])
@pytest.mark.parametrize("key", ["include.path", "includeIf.onbranch:other.path"])
async def test_an_include_does_not_say_what_is_outside(ws: Path, key: str, there: str) -> None:
    place = ws.parent / "place"
    if there == "a folder":
        place.mkdir()
    elif there != "nothing":
        place.write_text("[a]\n\tb = c\n" if there == "settings" else "]\n", encoding="utf-8")
    repo = _repo(ws / "repo")
    settings = (repo / ".git" / "config").read_text(encoding="utf-8")
    section = '[includeIf "onbranch:other"]' if key.startswith("includeIf") else "[include]"
    for value in ("../../../place", place.as_posix(), "~/place", "%(prefix)/place"):
        line = f'{settings}{section}\n\tpath = "{value}"\n'
        (repo / ".git" / "config").write_text(line, encoding="utf-8")
        result = await _caller(ws, confined=True)("git_status", workdir="repo")
        assert "or they include a file outside the workspace" in result.content, value


@pytest.mark.parametrize(
    "path", ["../up/../../outside", "../out", "{outer}/outside", "../../../outside", "gone"]
)
@pytest.mark.parametrize("main", ["file:.git/config", "file:{ws}/repo/.git/config", "mounted"])
def test_a_settings_file_git_read_is_placed_as_the_system_does(
    ws: Path, path: str, main: str
) -> None:
    """Whatever git says it read is looked up as it says it, wherever the workspace is mounted."""
    repo = _repo(ws / "repo")
    (ws.parent / "outside").touch()
    os.symlink(ws.parent / "outside", repo / "out")
    os.symlink("..", repo / "up", target_is_directory=True)
    main = "file:/workspace/repo/.git/config" if main == "mounted" else main.format(ws=ws)
    place = path.format(outer=ws.parent)
    origin = f"file:{place}" if place != path else main.removesuffix("config") + path
    look = confined_git._Look((ws,), ProtectedPlaces.of((ws,), workspace=ws))
    found = look.open(repo)
    assert found is not None
    file = look._settings_file(found, repo, main.encode(), main.encode())
    assert Path(os.path.realpath(file)) == repo / ".git" / "config"
    with pytest.raises(SafeToolError, match="outside the workspace|cannot be found"):
        look._settings_file(found, repo, origin.encode(), main.encode())


def test_a_tracked_folder_is_looked_at_even_if_it_is_ignored(ws: Path) -> None:
    repo = _repo(ws / "repo")
    for name in ("tracked", "other"):
        _repo(repo / name)
    look = confined_git._Look((ws,), ProtectedPlaces.of((ws,), workspace=ws))
    top = look.open(repo)
    assert top is not None
    found, _folders = look._tree(top, [b"tracked"], b"tracked/\0other/\0")
    assert list(found) == [b"tracked"]


async def test_settings_included_from_inside_are_read(ws: Path) -> None:
    repo = _repo(ws / "repo")
    (repo / "sub").mkdir()
    (repo / "shared.gitconfig").write_text("[include]\n\tpath = sub/more\n", encoding="utf-8")
    # Each from the folder of the file that names it.
    (repo / "sub" / "more").write_text("[include]\n\tpath = ../../most\n", encoding="utf-8")
    (ws / "most").write_text("[status]\n\tbranch = true\n", encoding="utf-8")
    _git(repo, "config", "include.path", "../shared.gitconfig")
    _git(repo, "config", "--add", "include.path", "../not-there")
    for workdir in ("repo", "repo/sub"):
        result = await _caller(ws, confined=True)("git_status", workdir=workdir)
        assert not result.is_error, result.content


@pytest.mark.parametrize("storage", ["refStorage", "objectStorage"])
@pytest.mark.parametrize("value", ["files://{}", "files:{}", "{}"])
async def test_a_storage_kept_elsewhere_is_refused(ws: Path, storage: str, value: str) -> None:
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    repo = _repo(ws / "repo")
    _git(repo, "config", "core.repositoryFormatVersion", "1")
    with (repo / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(f'[extensions]\n\t{storage} = "{value.format((other / ".git").as_posix())}"\n')
    result = await _caller(ws, confined=True)("git_log", workdir="repo")
    assert "git blocked: " in result.content


async def test_a_format_not_known_here_is_refused(ws: Path) -> None:
    """In a repository of the oldest format git itself takes no notice of it."""
    repo = _repo(ws / "repo")
    _git(repo, "config", "extensions.future", "/somewhere")
    result = await _caller(ws, confined=True)("git_log", workdir="repo")
    assert "a format not known here (future)" in result.content


@since_2_45
async def test_tables_named_outside_are_refused(ws: Path) -> None:
    repo = ws / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", "--ref-format=reftable")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "first")
    call = _caller(ws, confined=True)
    assert "first" in (await call("git_log", workdir="repo")).content

    store = repo / ".git" / "reftable"
    outside = ws.parent / "outside"
    shutil.copytree(store, outside)
    names = (store / "tables.list").read_text().split()
    lines = "".join(f"../../../../outside/{name}\n" for name in names)
    (store / "tables.list").write_text(lines, encoding="utf-8", newline="\n")
    assert _git(repo, "log", "--format=%s") == "first"
    assert "git blocked: " in (await call("git_log", workdir="repo")).content


async def test_the_index_over_several_packs_is_not_used(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It names the packs by path. git finds them in their folder without it."""
    repo = _repo(ws / "repo")
    _git(repo, "gc", "-q")
    _git(repo, "multi-pack-index", "write")
    trace = ws / "trace"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))
    monkeypatch.setenv("GIT_TRACE2_CONFIG_PARAMS", "core.multiPackIndex")
    assert "first" in (await _caller(ws, confined=True)("git_log", workdir="repo")).content
    lines = [line for line in trace.read_text().splitlines() if "core.multipackindex" in line]
    assert lines and all('"value":"false"' in line for line in lines)


@since_2_45
async def test_no_fetch_is_started(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Which would ask a server for more than the object, before any protocol is refused."""
    repo = _repo(ws / "repo")
    shared.SETTINGS["fetch of a missing object"][0](repo, "true")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    trace = ws / "trace"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))
    for confined in (True, False):
        await _caller(ws, confined=confined)("git_diff", workdir="repo")
        assert ('"fetch"' in trace.read_text()) is not confined


async def test_a_repository_too_large_to_look_over_is_refused(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(ws / "repo")
    call = _caller(ws, confined=True)
    assert confined_git.MAX_ENTRIES == 500_000
    assert not (await call("git_log", workdir="repo")).is_error
    monkeypatch.setattr(confined_git, "MAX_ENTRIES", 10)
    assert "has more than" in (await call("git_log", workdir="repo")).content


# ── What the index names ────────────────────────────────────────────────────


def _write_index(repo: Path, names: Iterable[tuple[str, int]], sha: str) -> None:
    """An index of these entries, whatever their names are."""
    entries = sorted((os.fsencode(name), mode) for name, mode in names)
    body = bytearray(b"DIRC" + struct.pack(">II", 2, len(entries)))
    for name, mode in entries:
        entry = struct.pack(">10I", 1, 0, 1, 0, 0, 0, mode, 0, 0, 1) + bytes.fromhex(sha)
        entry += struct.pack(">H", min(len(name), 0xFFF)) + name
        body += entry + b"\0" * (8 - len(entry) % 8)
    (repo / ".git" / "index").write_bytes(body + hashlib.sha1(body).digest())


@pytest.mark.parametrize("name", ["../../other/a.txt", "{outer}/other/a.txt", "x/../../../other"])
@pytest.mark.parametrize("mode", [0o100644, 0o160000])
async def test_an_index_that_names_files_outside(ws: Path, name: str, mode: int) -> None:
    _repo(ws.parent / "other", "OTHER-HISTORY", "OTHER-TEXT")
    repo = _repo(ws / "repo")
    _write_index(repo, [(name.format(outer=ws.parent), mode)], _git(repo, "rev-parse", "HEAD:"))
    for tool in ("git_status", "git_diff", "git_commit"):
        result = await _caller(ws, confined=True)(tool, workdir="repo")
        assert "names files outside it" in result.content, tool
    # The history is read without the index.
    result = await _caller(ws, confined=True)("git_log", workdir="repo")
    assert result.content.endswith(" first\n")


async def test_a_conflict_said_to_be_outside_is_not_recorded(ws: Path) -> None:
    """A commit copies each file it is told was in conflict, to take the solution from."""
    (ws.parent / "outside").write_text("OTHER-TEXT\n", encoding="utf-8")
    repo = _repo(ws / "repo")
    conflict = "1" * 40
    cache = repo / ".git" / "rr-cache" / conflict
    cache.mkdir(parents=True)
    (cache / "preimage").write_text("<<<<<<<\na\n=======\nb\n>>>>>>>\n", encoding="utf-8")
    listed = f"{conflict}\t../../outside\0".encode()

    (repo / ".git" / "MERGE_RR").write_bytes(listed)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    assert not (await _caller(ws, confined=True)("git_commit", workdir="repo")).is_error
    assert not (cache / "postimage").exists()

    (repo / ".git" / "MERGE_RR").write_bytes(listed)
    _git(repo, "commit", "-qm", "by hand", "--allow-empty")
    assert "OTHER-TEXT" in (cache / "postimage").read_text(encoding="utf-8")


def _untracked_cache(repo: Path, folder: bytes) -> bytes:
    """An empty index whose untracked cache says that *folder* is one of the top folder's."""
    about = repo.stat()
    place = f"Location {repo}, system {os.uname().sysname}\0".encode()
    size = len(place)
    body = bytes([size] if size < 128 else [127 + (size >> 7), size & 127]) + place
    body += bytes(72) + struct.pack(">I", 6) + bytes(40) + b".gitignore\0"
    body += b"\2" + b"\0\1\0" + b"\0\0" + folder + b"\0"
    body += struct.pack(">IIQQI", 2, 2, 1 << 33, 1, 0) + struct.pack(">IIQI", 2, 1, 0, 0) * 2
    seconds = int(about.st_mtime)
    body += struct.pack(">9I", seconds, 0, seconds, 0, 0, 0, 0, 0, about.st_size) + b"\0"
    index = b"DIRC" + struct.pack(">II", 2, 0) + b"UNTR" + struct.pack(">I", len(body)) + body
    return index + hashlib.sha1(index).digest()


@pytest.mark.skipif(os.name == "nt", reason="the cache is written as on POSIX")
async def test_folders_an_index_says_to_look_in_are_not(ws: Path) -> None:
    """git lists the files in them, wherever they are."""
    (ws.parent / "outside").mkdir()
    (ws.parent / "outside" / "OTHER-NAME").touch()
    repo = _repo(ws / "repo")
    _git(repo, "config", "core.trustCtime", "false")
    _git(repo, "config", "core.checkStat", "minimal")
    (repo / ".git" / "info" / "exclude").unlink(missing_ok=True)  # the cache says there is none
    os.utime(repo, (1_700_000_000, 1_700_000_000))
    index = _untracked_cache(repo, b"../../outside")

    (repo / ".git" / "index").write_bytes(index)
    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert not result.is_error, result.content
    assert "OTHER-NAME" not in result.content
    (repo / ".git" / "index").write_bytes(index)
    assert "OTHER-NAME" in _git(repo, "status", "--short")


async def test_names_that_only_look_like_a_way_out_work(ws: Path) -> None:
    repo = _repo(ws / "repo")
    names = ["..a", "c...d"]
    if os.name != "nt":  # which leaves the dots at the end of a name out
        names.append("b..")
    for name in names:
        (repo / name).mkdir()
        (repo / name / "..x").write_text("one\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    assert not (await call("git_commit", workdir="repo")).is_error
    assert not (await call("git_status", workdir="repo")).is_error


# ── Submodules ──────────────────────────────────────────────────────────────


def _with_submodule(ws: Path) -> Path:
    source = _repo(ws / "source")
    _with_attribute(source, "*.txt filter=mine")
    repo = _repo(ws / "repo")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _git(repo, "commit", "-qm", "submodule")
    (repo / "sub" / "a.txt").write_text("two\n", encoding="utf-8")
    return repo


def _place_head_link(repo: Path) -> None:
    """HEAD as a link to a branch, as old gits wrote it."""
    (repo / ".git" / "modules" / "sub" / "HEAD").unlink()
    os.symlink("refs/heads/main", repo / ".git" / "modules" / "sub" / "HEAD")


def _place_elsewhere(repo: Path) -> None:
    _git(repo / "sub", "config", "core.worktree", (repo / "sub").as_posix())
    (repo / ".git" / "modules" / "sub").rename(repo / "kept")
    _write_over(repo / "sub" / ".git", b"gitdir: ../kept\n")


def _place_through_a_link(repo: Path) -> None:
    _place_elsewhere(repo)
    os.symlink(repo / "kept", repo / ".git" / "modules" / "sub")
    _write_over(repo / "sub" / ".git", b"gitdir: ../.git/modules/sub\n")


def _rename_not_utf8(folder: Path, to: bytes) -> None:
    if not _make_folder_not_utf8(to):
        pytest.skip("the file system keeps no name that is not UTF-8")
    os.rename(folder, to)  # over the empty one


def _place_not_utf8(repo: Path) -> None:
    _place_elsewhere(repo)
    _rename_not_utf8(repo / "kept", os.fsencode(repo) + b"/\xff")
    _write_over(repo / "sub" / ".git", b"gitdir: ../\xff\n")


def _place_usual_not_utf8(repo: Path) -> None:
    place = os.fsencode(repo / ".git" / "modules") + b"/\xff"
    _rename_not_utf8(repo / ".git" / "modules" / "sub", place)
    _write_over(repo / "sub" / ".git", b"gitdir: ../.git/modules/\xff\n")


def _place_included(repo: Path) -> None:
    config = repo / ".git" / "modules" / "sub" / "config"
    text = config.read_text(encoding="utf-8")
    at = text.index("[filter")
    (config.parent / "more").write_text(text[at:], encoding="utf-8")
    config.write_text(
        f'{text[:at]}[includeIf "gitdir:**/modules/**"]\n\tpath = more\n', encoding="utf-8"
    )


@posix_programs
@pytest.mark.parametrize(
    ("place", "said"),
    [
        (_place_elsewhere, "is not where git puts one"),
        (_place_through_a_link, "is not where git puts one"),
        (_place_not_utf8, "is not where git puts one"),
        (_place_included, "are in several files"),
        (_place_usual_not_utf8, None),
        (_place_head_link, None),
    ],
)
async def test_a_submodule_git_finds_differently(
    ws: Path, marker: Path, program: str, place: Callable[[Path], None], said: str | None
) -> None:
    """For ``add`` git starts itself in there, with what it finds by itself."""
    repo = _with_submodule(ws)
    _git(repo / "sub", "config", "filter.mine.clean", program)
    place(repo)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    call = _caller(ws, confined=True)

    for tool in READS:
        result = await call(tool, workdir="repo")
        assert not result.is_error, result.content
    result = await call("git_commit", workdir="repo")
    assert not marker.exists()
    assert said in result.content if said else not result.is_error, result.content
    # The program does run where nothing stops it.
    (repo / "a.txt").write_text("three\n", encoding="utf-8")
    assert not (await _caller(ws, confined=False)("git_commit", workdir="repo")).is_error
    assert marker.exists()


async def test_a_submodule_kept_outside_is_not_read(ws: Path) -> None:
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    repo = _with_submodule(ws)
    _write_over(repo / "sub" / ".git", f"gitdir: {(other / '.git').as_posix()}\n".encode())
    head = _git(other, "rev-parse", "HEAD")
    assert head in _git(repo, "diff")
    for tool in ("git_status", "git_diff", "git_commit"):
        result = await _caller(ws, confined=True)(tool, workdir="repo")
        assert "kept outside the workspace" in result.content, tool
        assert head[:7] not in result.content


async def test_a_repository_in_a_folder_of_this_one(ws: Path) -> None:
    """``add`` writes down which commit it is at, so it has to be inside as well."""
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    repo = _repo(ws / "repo")
    nested = _repo(repo / "nested")
    call = _caller(ws, confined=True)
    assert not (await call("git_commit", workdir="repo")).is_error
    assert _git(repo, "rev-parse", "HEAD:nested") == _git(nested, "rev-parse", "HEAD")

    planted = repo / "planted"
    planted.mkdir()
    (planted / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
    result = await call("git_commit", workdir="repo")
    assert "kept outside the workspace" in result.content
    assert _git(repo, "diff", "--cached", "--name-only") == ""


async def test_what_git_ignores_does_not_stop_a_status(ws: Path) -> None:
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    repo = _repo(ws / "repo")
    (repo / ".gitignore").write_text("/ignored/\n", encoding="utf-8")
    for name in ("clone", "tracked"):
        (repo / "ignored" / name).mkdir(parents=True)
    (repo / "ignored" / "tracked" / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "add", "-f", "ignored/tracked/a.txt")
    _git(repo, "commit", "-qm", "second")
    pointer = f"gitdir: {(other / '.git').as_posix()}\n"
    (repo / "ignored" / "clone" / ".git").write_text(pointer)
    call = _caller(ws, confined=True)
    for tool in TOOLS:
        assert "kept outside" not in (await call(tool, workdir="repo")).content, tool

    # git does go to what it tracks, ignored or not.
    (repo / "ignored" / "tracked" / "a.txt").unlink()
    (repo / "ignored" / "tracked" / "a.txt").mkdir()
    (repo / "ignored" / "tracked" / "a.txt" / ".git").write_text(pointer)
    assert _git(other, "rev-parse", "HEAD") in _git(repo, "diff")
    for tool in ("git_status", "git_diff", "git_commit"):
        assert "kept outside" in (await call(tool, workdir="repo")).content, tool


@pytest.mark.parametrize("state", ["empty", "gone", "with its parent gone", "a plain folder"])
async def test_a_submodule_that_is_not_checked_out(ws: Path, state: str) -> None:
    repo = _repo(ws / "repo")
    entry = f"160000,{'1' * 40},libs/sub"
    _git(repo, "update-index", "--add", "--cacheinfo", entry)
    if state != "with its parent gone":
        (repo / "libs").mkdir()
    if state in {"empty", "a plain folder"}:
        (repo / "libs" / "sub").mkdir()
    if state == "a plain folder":
        (repo / "libs" / "sub" / "a.txt").write_text("one\n", encoding="utf-8")
    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert not result.is_error, result.content


@pytest.mark.parametrize("way", ["in its place", "on the way"])
@pytest.mark.parametrize("there", [True, False])
async def test_a_link_to_a_submodule_is_refused(ws: Path, way: str, there: bool) -> None:
    """The same answer whether something is there or not."""
    outside = ws.parent / "outside"
    outside.mkdir()
    if there:
        _repo(outside / "sub", "OTHER-HISTORY")
    repo = _repo(ws / "repo")
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},libs/sub")
    if way == "on the way":
        os.symlink(outside, repo / "libs", target_is_directory=True)
    else:
        (repo / "libs").mkdir()
        os.symlink(outside / "sub", repo / "libs" / "sub", target_is_directory=True)
    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert "the submodule libs/sub cannot be found by its name" in result.content


async def test_a_folder_that_only_looks_like_a_repository(ws: Path) -> None:
    """git takes it for an ordinary one, so a status still works, and looks further inside."""
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    repo = _repo(ws / "repo")
    (repo / "moved" / "inner").mkdir(parents=True)
    (repo / "moved" / ".git").write_text("gitdir: ../gone/.git/worktrees/moved\n")
    (repo / "empty" / ".git").mkdir(parents=True)
    call = _caller(ws, confined=True)
    assert not (await call("git_status", workdir="repo")).is_error
    (repo / "moved" / "inner" / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
    assert "kept outside" in (await call("git_status", workdir="repo")).content


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs modes"
)
async def test_a_folder_that_cannot_be_read(ws: Path) -> None:
    repo = _repo(ws / "repo")
    closed = repo / "closed"
    closed.mkdir()
    call = _caller(ws, confined=True)
    try:
        closed.chmod(0o000)  # git cannot get at anything in it either
        assert not (await call("git_status", workdir="repo")).is_error
        closed.chmod(0o111)  # what is in it can be opened, by who knows its name
        assert "cannot be read" in (await call("git_status", workdir="repo")).content
    finally:
        closed.chmod(0o755)


@pytest.mark.parametrize("where", ["top", "sub", "wt"])
async def test_ordinary_work_with_submodules_and_worktrees(ws: Path, where: str) -> None:
    repo = _with_submodule(ws)
    _git(repo, "worktree", "add", "-q", str(ws / "wt"), "-b", "topic")
    folder = {"top": repo, "sub": repo / "sub", "wt": ws / "wt"}[where]
    (folder / "a.txt").write_text("three\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    workdir = str(folder.relative_to(ws))
    for tool in (*READS, "git_commit"):
        result = await call(tool, workdir=workdir)
        assert not result.is_error, result.content
    assert _git(folder, "log", "-1", "--format=%s") == "made by the tool"


# ── What the answer says about it ───────────────────────────────────────────


async def test_a_status_says_what_it_leaves_out(ws: Path) -> None:
    repo = _with_submodule(ws)
    _git(repo, "config", "filter.lfs.clean", "git-lfs clean -- %f")
    _git(repo, "config", "filter.lfs.required", "true")
    filters = "(the filter 'lfs' was not run: files it handles may show as changed)"
    submodules = "(changes inside submodules are not shown)"
    call = _caller(ws, confined=True)
    for tool in ("git_status", "git_diff"):
        content = (await call(tool, workdir="repo")).content
        assert content.endswith(f"{filters}\n{submodules}"), tool
    assert "(" not in (await _caller(ws, confined=False)("git_status", workdir="repo")).content
    # Nothing is left out here, and nothing is said.
    assert "(" not in (await call("git_status", workdir="source")).content


@posix_programs
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_git_too_old_for_this_is_named(
    ws: Path, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(ws / "repo")
    tools = ws.parent / "bin"
    tools.mkdir()
    (tools / "git").write_text(
        '#!/bin/sh\ncase "$*" in *--show-scope*) echo usage >&2; exit 129;; esac\n'
        f'exec {shutil.which("git")} "$@"\n'
    )
    (tools / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    result = await _caller(ws, confined=True)(tool, workdir="repo")
    assert "needs git 2.26 or newer" in result.content


@posix_programs
@pytest.mark.parametrize("place", ["with git", "in the workspace", "another file"])
async def test_the_settings_apples_git_brings_along(
    ws: Path, place: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It lists them under a scope of its own, ``unknown``, in every repository."""
    _repo(ws / "repo")
    tools = ws.parent / "bin"
    tools.mkdir()
    origin = {
        "with git": ws.parent / "usr" / "share" / "git-core" / "gitconfig",
        "in the workspace": ws / "usr" / "share" / "git-core" / "gitconfig",
        "another file": ws.parent / "gitconfig",
    }[place]
    listed = rf"unknown\0file:{origin}\0init.defaultbranch\nmain\0"
    (tools / "git").write_text(
        f"#!/bin/sh\ncase \"$*\" in *--show-scope*) printf '{listed}';; esac\n"
        f'exec {shutil.which("git")} "$@"\n'
    )
    (tools / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    refused = "settings cannot be understood" in result.content
    assert refused == (place != "with git"), result.content
    assert result.is_error == refused


async def test_settings_git_cannot_read_are_named(ws: Path) -> None:
    repo = _repo(ws / "repo")
    (repo / ".git" / "config").write_text("[core\n", encoding="utf-8")
    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert "git cannot read the settings of this repository" in result.content
    assert "--mode auto" in result.content


async def test_a_sandbox_that_changes_what_git_prints_is_refused(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(ws / "repo")
    configure_runtime(SandboxSettings(sandbox=True, backend="noop"), workspace=ws)

    async def run(request: SandboxRequest, **_: object) -> SandboxResult:
        return SandboxResult(
            returncode=0, stdout="", stderr="", wall_time_s=0.0, backend_used="noop"
        )

    monkeypatch.setattr(git_tools, "run_under_backend", run)
    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert "does not pass on what git prints as it is" in result.content


@posix_programs
@pytest.mark.parametrize("tool", ["git_status", "git_log"])
async def test_a_call_nobody_waits_for_leaves_no_git(
    ws: Path, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository somebody else wrote can keep it busy for long."""
    _repo(ws / "repo")
    tools, started = ws.parent / "bin", ws.parent / "started"
    tools.mkdir()
    (tools / "git").write_text(f'#!/bin/sh\necho $$ > "{started}"\nexec sleep 60\n')
    (tools / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    waiting = asyncio.create_task(_caller(ws, confined=True)(tool, workdir="repo"))
    while not started.exists() or not started.read_text().strip():
        await asyncio.sleep(0.01)
    waiting.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await waiting
    process = int(started.read_text())
    for _ in range(200):
        try:
            os.kill(process, 0)
        except ProcessLookupError:
            return
        await asyncio.sleep(0.05)
    os.kill(process, 9)
    pytest.fail("git was left running")


async def test_a_git_that_is_stopped_is_stopped_as_a_whole(ws: Path) -> None:
    """On Windows the git on the PATH can be a small program that starts the real one."""
    proc = await asyncio.create_subprocess_exec(
        *("git", "cat-file", "--batch"),
        cwd=_repo(ws / "repo"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        start_new_session=os.name == "posix",
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(b"HEAD\n")
    assert b" commit " in await proc.stdout.readline()  # it is there, and waits for more
    async with asyncio.timeout(20):
        await git_tools._stop(proc)
        await proc.stdout.read()  # nobody holds the other end any more
    assert proc.returncode is not None


async def test_on_windows_all_a_git_started_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    """By the same way as a command of the shell tool."""
    stopped: list[object] = []

    async def whole_tree(proc: object) -> None:
        stopped.append(proc)

    monkeypatch.setattr("agentos.tools.builtin.shell._terminate_exec_process_tree", whole_tree)
    proc: Any = object()
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "nt")
        await git_tools._stop(proc)
    assert stopped == [proc]


@posix_programs
async def test_in_the_sandbox(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The workspace is mounted elsewhere there, and an answer is cut short."""
    repo = _repo(ws / "repo")
    (repo / "sub").mkdir()
    for number in range(40):
        (repo / "sub" / f"{number}.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    (repo / "more").write_text("[status]\n\tbranch = true\n", encoding="utf-8")
    _git(repo, "config", "include.path", "../more")
    configure_runtime(SandboxSettings(sandbox=True, backend="noop"), workspace=ws)

    async def run(request: SandboxRequest, **_: object) -> SandboxResult:
        plain = request.argv[request.argv.index("env") :]
        assert plain[:3] == ("env", "GIT_NO_LAZY_FETCH=1", "git")
        assert request.argv == git_tools._with_limit(plain)
        done = subprocess.run(request.argv, cwd=request.cwd, capture_output=True)
        out = done.stdout.replace(os.fsencode(ws), b"/workspace")
        cap = request.output_cap or 500
        return SandboxResult(
            returncode=done.returncode,
            stdout=out[:cap].decode(),
            stderr=done.stderr.decode(),
            wall_time_s=0.0,
            backend_used="noop",
            truncated_stdout=len(out) > cap,
            stdout_bytes=out[:cap] if request.output_cap else None,
        )

    monkeypatch.setattr(git_tools, "run_under_backend", run)
    call = _caller(ws, confined=True)
    for workdir in ("repo", "repo/sub"):
        result = await call("git_status", workdir=workdir)
        assert not result.is_error, result.content
        assert len(result.content) <= 500

    with monkeypatch.context() as patch:
        patch.setattr(git_tools, "_LISTING_BYTES", 1000)
        assert "too large to be read" in (await call("git_status", workdir="repo")).content

    (ws.parent / "other.gitconfig").write_text("[status]\n\tbranch = true\n", encoding="utf-8")
    _git(repo, "config", "include.path", "../../../other.gitconfig")
    for workdir in ("repo", "repo/sub"):
        result = await call("git_status", workdir=workdir)
        assert "include a file outside the workspace" in result.content
