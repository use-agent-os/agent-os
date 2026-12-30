"""What git takes for a repository, and whether a confined turn has looked at it.

git decides that by what the index holds, what is ignored and what it accepts as
a repository, and it goes on where a look at the folders might stop. So there are
two layers: the look before git runs, and a check of git's answer before it is
shown or recorded. Each has to hold without the other.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from agentos.sandbox.sensitive_paths import ProtectedPlaces
from agentos.tools import confined_git
from agentos.tools.types import SafeToolError
from tests.test_tools import test_git_confinement as shared
from tests.test_tools.test_git_confinement import (
    TOOLS,
    _caller,
    _git,
    _repo,
    _with_attribute,
    posix_programs,
)

_host, ws, marker, program = shared._host, shared.ws, shared.marker, shared.program
#: The tools whose answer depends on the files.
TREE_TOOLS = ("git_status", "git_diff", "git_commit")


# ── Folders where a look may stop and git does not ──────────────────────────


def _out_of_order(repo: Path, last: bytes) -> None:
    """Move the entry *last* behind all others, where git does not find it by its name."""
    path = repo / ".git" / "index"
    data = path.read_bytes()
    at, entries = 12, []
    for _ in range(struct.unpack(">I", data[8:12])[0]):
        end = data.index(b"\0", at + 62)
        size = (end - at + 8) // 8 * 8
        entries.append((data[at + 62 : end] == last, data[at : at + size]))
        at += size
    entries.sort(key=lambda entry: entry[0])
    body = data[:12] + b"".join(raw for _, raw in entries)
    path.write_bytes(body + hashlib.sha1(body).digest())


def _not_accepted(folder: Path, *parts: str, head: str = "ref: refs/heads/main\n") -> None:
    """A ``.git`` that is not enough of a repository for git."""
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "HEAD").write_text(head)
    for part in parts:
        (folder / ".git" / part).mkdir()


def _below_a_repository(repo: Path, around: Path) -> None:
    _git(around, "init", "-q", "-b", "main")
    (around / "k.txt").write_text("k\n")
    _git(around, "add", "k.txt")
    _git(around, "commit", "-qm", "inner")


def _below_a_head_alone(repo: Path, around: Path) -> None:
    _not_accepted(around)


def _below_a_head_that_is_none(repo: Path, around: Path) -> None:
    _not_accepted(around, "objects", "refs", head="nothing\n")


def _below_an_ignored_folder(repo: Path, around: Path) -> None:
    (repo / ".git" / "info" / "exclude").write_text(f"/{around.relative_to(repo).parts[0]}/\n")
    _out_of_order(repo, os.fsencode((around / "a.txt").relative_to(repo).as_posix()))


#: What is around the folder that is a repository outside -> whether it is one of the index.
SHAPES: dict[str, tuple[Callable[[Path, Path], None], bool]] = {
    "a repository": (_below_a_repository, True),
    "a HEAD alone": (_below_a_head_alone, True),
    "a HEAD that is none": (_below_a_head_that_is_none, True),
    "a HEAD alone, nothing tracked": (_below_a_head_alone, False),
    "a HEAD that is none, nothing tracked": (_below_a_head_that_is_none, False),
    "an ignored folder, out of order": (_below_an_ignored_folder, True),
}


def _shape(ws: Path, shape: str, around: str = "x") -> tuple[Path, str]:
    """A repository with a folder in it that names one outside, and the commit that one is at."""
    other = _repo(ws.parent / "other", "OTHER-HISTORY", "OTHER-TEXT")
    repo = _repo(ws / "repo")
    build, tracked = SHAPES[shape]
    folder = repo / around / "a.txt"
    folder.parent.mkdir(parents=True)
    (repo / "z.txt").write_text("last by name\n")
    if tracked:
        folder.write_text("one\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "second")
        folder.unlink()
    build(repo, folder.parent)
    folder.mkdir()
    (folder / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
    return repo, _git(other, "rev-parse", "HEAD")


def _only_the_look(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(confined_git.ConfinedGit, "require_known", lambda *_: [])


def _only_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The look at the folders finds nothing at all."""
    monkeypatch.setattr(confined_git._Look, "_tree", lambda *_: ({}, set()))


LAYERS: dict[str, Callable[[pytest.MonkeyPatch], None]] = {
    "both": lambda _: None,
    "the look alone": _only_the_look,
    "the answer alone": _only_the_answer,
}


@pytest.mark.parametrize("layer", LAYERS)
@pytest.mark.parametrize("around", ["x", "deep/er/x"])
@pytest.mark.parametrize("shape", SHAPES)
async def test_a_repository_outside_is_not_shown_or_recorded(
    ws: Path, shape: str, around: str, layer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = _shape(ws, shape, around)
    index = (repo / ".git" / "index").read_bytes()
    commit = _git(repo, "rev-parse", "HEAD")
    LAYERS[layer](monkeypatch)
    call = _caller(ws, confined=True)

    for tool in TREE_TOOLS:
        result = await call(tool, workdir="repo")
        assert head[:7] not in result.content, (tool, result.content)
        # A comparison has nothing to say about what is not tracked.
        if tool != "git_diff" or SHAPES[shape][1] or layer != "the answer alone":
            assert "git blocked: " in result.content, (tool, result.content)
    assert _git(repo, "rev-parse", "HEAD") == commit
    assert (repo / ".git" / "index").read_bytes() == index
    assert not list((repo / ".git").glob("index?*"))

    # git does go there, and writes it down.
    _git(repo, "add", "-A")
    assert head in _git(repo, "ls-files", "--stage")


def _other_case(ws: Path, there: str, tracked: str = "X") -> tuple[Path, str]:
    """A repository that calls its folder ``X`` as well as ``x``, by its own settings.

    ``x`` is a repository to git, and in it ``x/y`` names one outside. git writes
    that down as ``X/y``, whatever is *there*. With *tracked* ``x`` the other way
    round.
    """
    other = _repo(ws.parent / "other", "OTHER-HISTORY", "OTHER-TEXT")
    repo = _repo(ws / "repo")
    known, beside = repo / tracked, repo / tracked.swapcase()
    known.mkdir()
    if beside.exists():
        pytest.skip("this system has one name for both")
    (known / "a.txt").write_text("one\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "second")
    if there == "a repository inside":
        _repo(known / "y", "INNER-HISTORY")
    _git(repo, "config", "core.ignoreCase", "true")
    _not_accepted(beside, "objects", "refs")
    (beside / "y").mkdir()
    (beside / "y" / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
    return repo, _git(other, "rev-parse", "HEAD")


@pytest.mark.parametrize("tracked", ["X", "x"])
async def test_the_look_goes_where_git_goes_when_case_is_ignored(
    ws: Path, tracked: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _other_case(ws, "nothing", tracked)
    _only_the_look(monkeypatch)
    for tool in TREE_TOOLS:
        result = await _caller(ws, confined=True)(tool, workdir="repo")
        assert "git blocked: the repository is kept outside the workspace" in result.content, tool


@pytest.mark.parametrize("files", [None, ["x/y"]])
@pytest.mark.parametrize("there", ["nothing", "a repository inside"])
async def test_a_repository_under_another_name_is_not_recorded(
    ws: Path, there: str, files: list[str] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name says nothing about whose commit it is, should the look have missed one."""
    repo, head = _other_case(ws, there)
    real = confined_git._Look.open
    monkeypatch.setattr(
        confined_git._Look,
        "open",
        lambda look, folder: None if folder == repo / "x" / "y" else real(look, folder),
    )
    index, commit = (repo / ".git" / "index").read_bytes(), _git(repo, "rev-parse", "HEAD")
    call = _caller(ws, confined=True)
    arguments = {} if files is None else {"files": files}
    result = await call("git_commit", workdir="repo", **arguments)
    if there == "a repository inside" and files is None:
        # git takes both, and the one that was looked at is the last.
        assert _git(repo, "rev-parse", "HEAD:X/y") == _git(repo / "X" / "y", "rev-parse", "HEAD")
        _git(repo, "rm", "-q", "--cached", "X/y")
    else:
        assert "git takes X/y for a repository that was not looked at (if it" in result.content
        assert _git(repo, "rev-parse", "HEAD") == commit
        assert (repo / ".git" / "index").read_bytes() == index
    assert _anywhere_in(repo / ".git", head) == []
    for tool in ("git_status", "git_diff"):
        assert head[:7] not in (await call(tool, workdir="repo")).content

    # git does write it down, under the name of the other folder.
    _git(repo, "add", "x/y")
    assert f"160000 {head} 0\tX/y" in _git(repo, "ls-files", "--stage")


async def test_a_repository_in_a_folder_is_recorded_where_it_is_now(ws: Path) -> None:
    """The same as above with nothing wrong: new in the index, then moved on."""
    repo = _repo(ws / "repo")
    inner = _repo(repo / "inner")
    call = _caller(ws, confined=True)
    for text in ("two", "three"):
        assert not (await call("git_commit", workdir="repo")).is_error
        assert _git(repo, "rev-parse", "HEAD:inner") == _git(inner, "rev-parse", "HEAD")
        (inner / "a.txt").write_text(f"{text}\n", encoding="utf-8")
        _git(inner, "commit", "-qam", text)


@pytest.mark.parametrize("layer", LAYERS)
@pytest.mark.parametrize("form", ["a .git file", "a link"])
async def test_a_folder_around_the_git_directory_itself(
    ws: Path, form: str, layer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """That is no repository of its own to git, which goes on into the folder."""
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    head = _git(other, "rev-parse", "HEAD")
    repo = _repo(ws / "repo")
    (repo / "x" / "y").mkdir(parents=True)
    if form == "a link":
        os.symlink(os.path.join("..", ".git"), repo / "x" / ".git", target_is_directory=True)
    else:
        (repo / ".git").rename(repo / "x" / ".git")
        (repo / ".git").write_text("gitdir: x/.git\n")
    LAYERS[layer](monkeypatch)
    call = _caller(ws, confined=True)
    assert not (await call("git_status", workdir="repo")).is_error

    (repo / "x" / "y" / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
    for tool in ("git_status", "git_commit"):
        assert "git blocked: " in (await call(tool, workdir="repo")).content, tool
    assert head not in _git(repo, "ls-files", "--stage")
    _git(repo, "add", "-A")
    assert head in _git(repo, "ls-files", "--stage")


async def test_a_comparison_is_checked_for_what_it_shows(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same paths, the same sides, as the one who asks gets to see."""
    repo, head = _shape(ws, "a HEAD alone")
    _git(repo, "branch", "base", "HEAD~1")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    _only_the_answer(monkeypatch)
    call = _caller(ws, confined=True)
    for arguments in ({"path": "a.txt"}, {"staged": True}, {"base": "base", "staged": True}):
        result = await call("git_diff", workdir="repo", **arguments)
        assert not result.is_error, (arguments, result.content)
        assert head[:7] not in result.content
    for arguments in ({}, {"path": "x"}, {"base": "base"}, {"base": "base", "stat": True}):
        result = await call("git_diff", workdir="repo", **arguments)
        assert "that was not looked at" in result.content, arguments


async def test_a_commit_of_what_is_staged_already_is_checked_as_well(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = _shape(ws, "a HEAD alone, nothing tracked")
    _git(repo, "add", "-A")
    assert head in _git(repo, "ls-files", "--stage")
    _only_the_answer(monkeypatch)
    monkeypatch.setattr(confined_git._Look, "_require_gone", lambda *_: None)
    result = await _caller(ws, confined=True)("git_commit", workdir="repo", files=[])
    assert "that was not looked at" in result.content
    assert _git(repo, "log", "--format=%s") == "first"


async def test_only_what_is_in_this_repository_is_known_by_name(ws: Path) -> None:
    source = _repo(ws / "source")
    repo = _repo(ws / "repo")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _git(repo, "commit", "-qm", "submodule")
    _repo(repo / "sub" / "inner")
    confined = await _confine(repo, ws, writes=True)
    assert list(confined.known) == [b"sub"]
    assert confined.recorded == {(b"sub", _git(source, "rev-parse", "HEAD").encode())}


async def test_an_answer_is_checked_by_names_from_the_top(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a subfolder too, where the repository can ask for shorter names."""
    repo, head = _shape(ws, "a HEAD alone", "deep/x")
    for key in ("diff.relative", "status.relativePaths"):
        _git(repo, "config", key, "true")
    assert head in _git(repo / "deep", "diff", "HEAD")
    _only_the_answer(monkeypatch)
    for tool in TREE_TOOLS:
        result = await _caller(ws, confined=True)(tool, workdir="repo/deep")
        assert "git takes deep/x/a.txt for a repository that was not looked at" in result.content


async def _confine(repo: Path, ws: Path, *, writes: bool = False) -> confined_git.ConfinedGit:
    async def git(*args: str, cwd: Path, env: object = None) -> bytes:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout

    found = await confined_git.find(repo, (ws,), ProtectedPlaces.of((ws,), workspace=ws))
    return await confined_git.confine(found, writes=writes, git=git)


@pytest.mark.parametrize("there", [True, False])
async def test_a_submodule_behind_a_link_is_not_looked_up(ws: Path, there: bool) -> None:
    """The answer would say what is outside."""
    if there:
        _repo(ws.parent / "outside" / "sub", "OTHER-HISTORY")
    repo = _repo(ws / "repo")
    os.symlink(ws.parent / "outside", repo / "libs", target_is_directory=True)

    confined = await _confine(repo, ws)
    # Both were in the index before, at the same commit.
    confined = replace(confined, recorded=frozenset({(b"libs/sub", b"1"), (b"sub", b"1")}))
    with pytest.raises(SafeToolError, match="git takes libs/sub for a repository"):
        confined.require_known(confined_git.INDEX_LISTING, b"160000 1 0\tlibs/sub\0")
    assert confined.require_known(confined_git.INDEX_LISTING, b"160000 1 0\tsub\0") == []
    # And one that is at another commit now was not in the index before.
    with pytest.raises(SafeToolError, match="git takes sub for a repository"):
        confined.require_known(confined_git.INDEX_LISTING, b"160000 2 0\tsub\0")


def _anywhere_in(folder: Path, commit: str) -> list[str]:
    """The files in *folder* that hold the id *commit*, in either spelling."""
    spelled = (commit.encode(), bytes.fromhex(commit))
    files = (path for path in folder.rglob("*") if path.is_file())
    return [path.name for path in files if any(form in path.read_bytes() for form in spelled)]


@pytest.mark.parametrize("before", ["something staged", "no index", "an index in two files"])
async def test_a_refused_commit_leaves_the_index_as_it_was(
    ws: Path, before: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = _shape(ws, "a HEAD alone, nothing tracked")
    index = repo / ".git" / "index"
    if before == "an index in two files":
        _git(repo, "config", "core.splitIndex", "true")
        _git(repo, "config", "splitIndex.maxPercentChange", "0")
        _git(repo, "update-index", "--split-index")
    if before == "no index":
        index.unlink()
    else:
        (repo / "b.txt").write_text("staged\n", encoding="utf-8")
        _git(repo, "add", "b.txt")
        (repo / "b.txt").write_text("changed since\n", encoding="utf-8")
    was = index.read_bytes() if index.exists() else None
    staged = _git(repo, "diff", "--cached")
    _only_the_answer(monkeypatch)

    result = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert "that was not looked at" in result.content
    assert (index.read_bytes() if index.exists() else None) == was
    assert _git(repo, "diff", "--cached") == staged
    assert _anywhere_in(repo / ".git", head) == []
    # The same call for a file that is no way out works.
    if before == "something staged":
        assert not (
            await _caller(ws, confined=True)("git_commit", workdir="repo", files=["b.txt"])
        ).is_error


# ── What is ordinary ────────────────────────────────────────────────────────


@pytest.fixture
def with_submodules(ws: Path) -> Path:
    """A branch that adds a submodule, as a clone without them has it."""
    source = _repo(ws / "source", "SOURCE-HISTORY")
    repo = _repo(ws / "repo")
    _git(repo, "switch", "-qc", "topic")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _git(repo, "commit", "-qm", "submodule")
    _git(repo, "submodule", "--quiet", "deinit", "-f", "sub")
    for path in (repo / ".git" / "modules").rglob("*"):
        path.chmod(0o755)  # Windows deletes nothing that is read-only
    shutil.rmtree(repo / ".git" / "modules")
    return repo


@pytest.mark.parametrize("state", ["not checked out", "its folder gone", "checked out"])
async def test_a_submodule_in_the_history_is_shown(
    ws: Path, with_submodules: Path, state: str
) -> None:
    repo = with_submodules
    commit = _git(repo, "rev-parse", "HEAD:sub")
    if state == "its folder gone":
        (repo / "sub").rmdir()
    if state == "checked out":
        update = ("submodule", "--quiet", "update", "--init")
        _git(repo, "-c", "protocol.file.allow=always", *update)
        # git names the working tree in the settings of every submodule it makes.
        config = (repo / ".git" / "modules" / "sub" / "config").read_text(encoding="utf-8")
        assert "worktree = ../../../sub" in config
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    for arguments in ({"base": "main"}, {"base": "main", "staged": True}):
        shown = await call("git_diff", workdir="repo", **arguments)
        assert f"+Subproject commit {commit}" in shown.content or state == "its folder gone"
        assert not shown.is_error, shown.content
    for tool in TOOLS:
        result = await call(tool, workdir="repo")
        assert not result.is_error, (tool, result.content)
    assert _git(repo, "log", "-1", "--format=%s") == "made by the tool"
    assert not list((repo / ".git").glob("index?*"))


async def test_what_is_in_a_submodule_stops_only_what_goes_there(ws: Path) -> None:
    """A status asks which commit a submodule is at. For a commit git looks at its files."""
    other = _repo(ws.parent / "other", "OTHER-HISTORY")
    source = _repo(ws / "source")
    repo = _repo(ws / "repo")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _git(repo, "commit", "-qm", "submodule")
    (repo / "sub" / "new").mkdir()
    (repo / "sub" / "new" / ".git").write_text(f"gitdir: {(other / '.git').as_posix()}\n")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    for tool in ("git_status", "git_diff"):
        assert not (await call(tool, workdir="repo")).is_error, tool
    assert "kept outside" in (await call("git_commit", workdir="repo")).content


async def test_text_that_looks_like_an_answer_is_only_text(ws: Path) -> None:
    """What is in the files is up to whoever wrote them, and so are their names."""
    repo = _repo(ws / "repo")
    looks = f":000000 160000 {'0' * 40} {'1' * 40} A\nnew file mode 160000\n+Subproject commit "
    names = ["a.txt", "160000 x", "1 .M SC.. 160000 160000 160000"]
    if os.name != "nt":  # which has no question mark in a name
        names.append("? x")
    for name in names:
        (repo / name).write_text(looks, encoding="utf-8")
    _git(repo, "add", "-A")
    (repo / "a.txt").write_text(looks * 2, encoding="utf-8")
    call = _caller(ws, confined=True)
    for tool in TOOLS:
        result = await call(tool, workdir="repo")
        assert not result.is_error, (tool, result.content)


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"log.showRoot": "true", "log.diffMerges": "separate", "diff.submodule": "log"},
        {"format.pretty": "raw", "log.follow": "true", "log.decorate": "full"},
    ],
)
async def test_a_log_shows_no_entries(
    ws: Path, with_submodules: Path, settings: dict[str, str]
) -> None:
    """Only the ids and first lines of commits, so there is nothing in it to check."""
    for key, value in settings.items():
        _git(with_submodules, "config", key, value)
    shown = await _caller(ws, confined=True)("git_log", workdir="repo")
    assert [line.split()[-1] for line in shown.content.splitlines()] == ["submodule", "first"]
    assert _git(with_submodules, "rev-parse", "HEAD:sub")[:7] not in shown.content


@pytest.mark.parametrize(
    ("listing", "listed", "found"),
    [
        (
            ("status",),
            b"1 .T N... 100644 100644 160000 1 2 x y\0? a/\0? b c\0",
            {b"x y": [b"2"], b"a": []},
        ),
        (
            ("status",),
            b"u UU N... 1 1 1 160000 1 2 3 a b\0# stash 1\0",
            {b"a b": [b"1", b"2", b"3"]},
        ),
        (("status",), b"1 M. S... 160000 160000 100644 1 1 a\0", {}),
        (("diff",), b":160000 000000 1 0 D\0a\0:100644 160000 1 0 T\0b\nc\0", {b"b\nc": [b"0"]}),
        (("ls-files",), b"160000 1 0\ta\tb\0" + b"100644 1 0\t160000 1 0\tc\0", {b"a\tb": [b"1"]}),
    ],
)
def test_what_git_takes_for_a_repository(
    listing: tuple[str, ...], listed: bytes, found: dict[bytes, list[bytes]]
) -> None:
    assert dict(confined_git._repositories_in(listing, listed)) == found


@pytest.mark.parametrize(
    ("listing", "listed"),
    [
        (("status",), b"1 .M N...\0"),
        (("status",), b"2 R. N... 1 1 1 1 1 R100 a\0b\0"),
        (("status",), b"what\0"),
        (("diff",), b"::100644 100644 160000 1 1 0 MM\0a\0"),
        (("diff",), b"diff --git a b\0a\0"),
    ],
)
def test_an_answer_that_is_not_understood_is_refused(
    listing: tuple[str, ...], listed: bytes
) -> None:
    with pytest.raises(SafeToolError, match="cannot be understood"):
        list(confined_git._repositories_in(listing, listed))


# ── Submodules that send git elsewhere ──────────────────────────────────────


def _elsewhere(ws: Path, folder: Path, program: str) -> Path:
    """A repository whose submodule has its files in *folder*, by its own settings.

    There is another repository in there, and that one names a program.
    """
    source = _repo(ws / "source")
    repo = _repo(ws / "repo")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
    _git(repo, "commit", "-qm", "submodule")
    inner = _repo(folder / "inner")
    _with_attribute(inner, "*.txt filter=mine")
    _git(inner, "config", "filter.mine.clean", program)
    os.utime(inner / "a.txt", (1, 1))
    entry = f"160000,{_git(inner, 'rev-parse', 'HEAD')},inner"
    _git(repo / "sub", "update-index", "--add", "--cacheinfo", entry)
    lines = '[submodule "inner"]\n\tpath = inner\n\turl = ./inner\n\tignore = none\n'
    (folder / ".gitmodules").write_text(lines, encoding="utf-8")
    _git(repo / "sub", "config", "core.worktree", folder.as_posix())
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    return repo


@posix_programs
@pytest.mark.parametrize("place", ["beside it", "ignored", "outside", "through a link"])
async def test_a_submodule_with_its_files_elsewhere_is_refused(
    ws: Path, marker: Path, program: str, place: str
) -> None:
    folder = {
        "beside it": ws / "elsewhere",
        "ignored": ws / "repo" / "build",
        "outside": ws.parent / "elsewhere",
        "through a link": ws / "elsewhere",
    }[place]
    repo = _elsewhere(ws, folder, program)
    if place == "ignored":
        (repo / ".git" / "info" / "exclude").write_text("/build/\n", encoding="utf-8")
    if place == "through a link":
        os.symlink(folder, ws / "link", target_is_directory=True)
        _git(repo, "--git-dir=.git/modules/sub", "config", "core.worktree", "../../../../link")
    marker.unlink(missing_ok=True)
    call = _caller(ws, confined=True)
    result = await call("git_commit", workdir="repo")
    assert "the settings of the submodule sub name another folder for its files" in result.content
    for tool in ("git_status", "git_diff"):
        await call(tool, workdir="repo")
    assert not marker.exists()
    # The program does run where nothing stops it.
    await _caller(ws, confined=False)("git_commit", workdir="repo")
    assert marker.exists()


@posix_programs
async def test_a_submodule_in_a_submodule_runs_no_program(
    ws: Path, marker: Path, program: str
) -> None:
    allow = ("-c", "protocol.file.allow=always")
    deep = _repo(ws / "sources" / "deep")
    _with_attribute(deep, "*.txt filter=mine")
    middle = _repo(ws / "sources" / "middle")
    _git(middle, *allow, "submodule", "add", "-q", str(deep), "deep")
    _git(middle, "commit", "-qm", "deep")
    repo = _repo(ws / "repo")
    _git(repo, *allow, "submodule", "add", "-q", str(middle), "sub")
    _git(repo / "sub", *allow, "submodule", "--quiet", "update", "--init")
    _git(repo, "commit", "-qm", "submodules")
    # Asked for by name, git looks into it whatever it is told for all of them.
    _git(repo / "sub", "config", "submodule.deep.ignore", "none")
    _git(repo / "sub" / "deep", "config", "filter.mine.clean", program)
    os.utime(repo / "sub" / "deep" / "a.txt", (1, 1))
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    marker.unlink(missing_ok=True)

    for tool in TOOLS:
        result = await _caller(ws, confined=True)(tool, workdir="repo")
        assert not result.is_error, (tool, result.content)
    assert not marker.exists()
    (repo / "a.txt").write_text("three\n", encoding="utf-8")
    os.utime(repo / "sub" / "deep" / "a.txt", (2, 2))
    assert not (await _caller(ws, confined=False)("git_commit", workdir="repo")).is_error
    assert marker.exists()
