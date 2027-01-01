"""How many names a commit has, or what an index has from trees, asked before git builds on them.

git makes something of each name for a comparison. ``git ls-tree`` prints them and
keeps none, so that is asked first.
"""

from __future__ import annotations

import struct
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agentos.tools import confined_git
from agentos.tools.builtin import git as git_tools
from agentos.tools.types import SafeToolError
from tests.test_tools import test_git_confinement as shared
from tests.test_tools.test_git_confinement import _caller, _git, _repo
from tests.test_tools.test_git_index_files import (
    _file,
    _in_two,
    _look,
    _part,
    _plain,
)

_host, ws = shared._host, shared.ws

TOO_MANY = "a commit of the repository has too many files and folders, or too long paths"


def _tree(repo: Path, *lines: str) -> str:
    text = "".join(f"{line}\n" for line in lines).encode()
    made = subprocess.run(["git", "mktree"], cwd=repo, input=text, capture_output=True, check=True)
    return made.stdout.decode().strip()


def _repeated(repo: Path, levels: int) -> str:
    """A tree with ten names on each of its *levels*."""
    entry, sha = "100644 blob", _git(repo, "hash-object", "a.txt")
    for _ in range(levels):
        sha = _tree(repo, *(f"{entry} {sha}\t{name}" for name in range(10)))
        entry = "040000 tree"
    return sha


def _commit(repo: Path, tree: str, branch: str = "main") -> None:
    _git(repo, "update-ref", f"refs/heads/{branch}", _git(repo, "commit-tree", "-m", "many", tree))


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The commands of git that could have built something of the names."""
    commands: list[str] = []
    run = git_tools._exec_git

    async def noted(args: tuple[str, ...], *rest: Any, **how: Any) -> tuple[int, bytes]:
        kept = {"status", "diff", "commit", "add"} & {*args}
        commands.extend(kept)
        return await run(args, *rest, **how)

    monkeypatch.setattr(git_tools, "_exec_git", noted)
    monkeypatch.setattr(confined_git, "MAX_TREE_NAMES", 200)
    return commands


@pytest.mark.parametrize("tool", ["git_status", "git_diff", "git_commit"])
async def test_the_last_commit_is_counted(ws: Path, tool: str, ran: list[str]) -> None:
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    _commit(repo, _repeated(repo, 2))
    assert "D  9/9" in (await call("git_status", workdir="repo")).content
    _commit(repo, _repeated(repo, 3))
    ran.clear()
    assert TOO_MANY in (await call(tool, workdir="repo")).content
    assert ran == []
    assert "many" in (await call("git_log", workdir="repo")).content  # which goes into no tree
    if tool != "git_commit":
        assert not (await _caller(ws, confined=False)(tool, workdir="repo")).is_error


async def test_the_commit_a_diff_goes_back_to_is_counted(ws: Path, ran: list[str]) -> None:
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    good = _git(repo, "rev-parse", "HEAD^{tree}")
    _commit(repo, _repeated(repo, 3))
    _git(repo, "branch", "base")
    after = _git(repo, "commit-tree", "-p", "HEAD", "-m", "after", good)
    _git(repo, "update-ref", "HEAD", after)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    assert "+two" in (await call("git_diff", workdir="repo")).content
    ran.clear()
    assert TOO_MANY in (await call("git_diff", workdir="repo", base="base")).content
    assert ran == []
    assert "+two" in (await call("git_diff", workdir="repo", base="main")).content


async def test_a_base_that_git_finds_no_common_commit_for(ws: Path, ran: list[str]) -> None:
    """``diff`` does not run then: it takes some for a commit that ``merge-base`` does not."""
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    good = _git(repo, "rev-parse", "HEAD^{tree}")
    _commit(repo, _repeated(repo, 3))
    _git(repo, "update-ref", "HEAD", _git(repo, "commit-tree", "-p", "HEAD", "-m", "y", good))
    _git(repo, "update-ref", "refs/heads/apart", _git(repo, "commit-tree", "-m", "x", good))
    for base in ("none", "apart", "HEAD^@", "HEAD^{tree}"):
        answer = (await call("git_diff", workdir="repo", base=base)).content
        assert f"git_diff: '{base}' is no commit here, or has none in common with HEAD." in answer
        assert ran == []
    assert not (await call("git_diff", workdir="repo", base="HEAD^{}")).is_error
    # Where nothing is confined git still says it itself.
    answer = await _caller(ws, confined=False)("git_diff", workdir="repo", base="none")
    assert answer.is_error and "is no commit here" not in answer.content


async def test_what_is_only_counted_is_not_kept(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The gateway reads the list of a commit, and needs it for a sparse checkout only."""
    repo, call, kept = _repo(ws / "repo"), _caller(ws, confined=True), list[bytes]()
    (repo / "b").mkdir()
    (repo / "b" / "c").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a folder")
    run = git_tools._exec_git

    async def noted(args: tuple[str, ...], *rest: Any, **how: Any) -> tuple[int, bytes]:
        said = await run(args, *rest, **how)
        kept.extend([said[1]] if "ls-tree" in args else [])
        return said

    monkeypatch.setattr(git_tools, "_exec_git", noted)
    assert not (await call("git_diff", workdir="repo", base="HEAD~1")).is_error
    assert kept == [b"\0" * 3, b"\0"]  # the last commit, and the one it goes back to
    monkeypatch.setattr(confined_git, "MAX_TREE_NAMES", 2)
    assert TOO_MANY in (await call("git_status", workdir="repo")).content
    monkeypatch.setattr(confined_git, "MAX_TREE_NAMES", 3)
    _git(repo, "sparse-checkout", "set", "--cone", "x")
    kept.clear()
    assert not (await call("git_status", workdir="repo")).is_error
    assert [listed.count(b"b/c") for listed in kept] == [1]


async def test_long_names_are_counted_by_their_length(
    ws: Path, ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    sha = _repeated(repo, 1)
    _commit(repo, _tree(repo, *(f"040000 tree {sha}\t{'d' * 200}{n}" for n in range(9))))
    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", 30_000)
    assert not (await call("git_status", workdir="repo")).is_error
    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", 20_000)
    ran.clear()
    assert (
        "a commit of this repository are too large"
        in (await call("git_status", workdir="repo")).content
    )
    assert ran == []


async def test_the_commit_of_a_submodule_is_counted(ws: Path, ran: list[str]) -> None:
    """``add`` asks each submodule for its changes, which compares it with its last commit."""
    repo, lib = _repo(ws / "repo"), _repo(ws / "lib")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "sub")
    _git(repo, "commit", "-qm", "a submodule")
    _commit(repo / "sub", _repeated(repo / "sub", 3))
    call = _caller(ws, confined=True)
    assert " M sub" in (await call("git_status", workdir="repo")).content  # goes into no tree of it
    ran.clear()
    assert TOO_MANY in (await call("git_commit", workdir="repo")).content
    assert ran == []


async def test_a_commit_is_counted_as_it_would_be_made(ws: Path, ran: list[str]) -> None:
    """Out of the trees the index says it was made of, whatever its entries are."""
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    index = repo / ".git" / "index"
    blob = bytes.fromhex(_git(repo, "rev-parse", "HEAD:a.txt"))
    data = _file([_plain(b"a.txt"), _plain(b"b/c")], version=2).replace(b"\x11" * 20, blob)
    for levels, made in ((2, True), (3, False)):
        folder = b"b\x001 0\n" + bytes.fromhex(_repeated(repo, levels))
        index.write_bytes(data[:-20] + _part(b"TREE", b"\0-1 1\n" + folder) + b"\0" * 20)
        ran.clear()
        answer = await call("git_commit", workdir="repo", files=[])
        assert ("100 files changed" in answer.content) if made else (TOO_MANY in answer.content)
        assert ("commit" in ran) is made
        _git(repo, "reset", "-q", "--hard", "HEAD~1" if made else "HEAD")
    assert _git(repo, "log", "--format=%s") == "first"


def _sparse(repo: Path) -> bytes:
    """Make *repo* a sparse checkout without files in folders: the id of ``a.txt``."""
    _git(repo, "sparse-checkout", "set", "--cone", "x")
    _git(repo, "config", "index.sparse", "true")
    return bytes.fromhex(_git(repo, "rev-parse", "HEAD:a.txt"))


def _skipped(name: bytes, what: bytes, mode: int) -> bytes:
    """An entry that is not in the working tree."""
    head = struct.pack(">10I", 1, 0, 1, 0, 0, 0, mode, 0, 0, 1)
    entry = head + what + struct.pack(">HH", len(name) | 0x4000, 0x4000) + name
    return entry + b"\0" * (8 - len(entry) % 8)


def _stands_for(repo: Path, tree: str) -> bytes:
    """An index with a folder that stands for *tree*."""
    blob = _sparse(repo)
    folder = _skipped(b"b/", bytes.fromhex(tree), 0o040000)
    file = _plain(b"a.txt").replace(b"\x11" * 20, blob)
    return _file([file, folder], version=3)[:-20] + _part(b"sdir", b"") + b"\0" * 20


def _is_folded(repo: Path, tree: str) -> bytes:
    """One of which some gits make such a folder, by what it says of its trees."""
    blob = _sparse(repo)
    files = [_plain(b"a.txt").replace(b"\x11" * 20, blob), _skipped(b"b/c", blob, 0o100644)]
    root = bytes.fromhex(_git(repo, "rev-parse", "HEAD^{tree}"))
    trees = b"\x002 1\n" + root + b"b\x001 0\n" + bytes.fromhex(tree)
    return _file(files, version=3)[:-20] + _part(b"TREE", trees) + b"\0" * 20


def _is_folded_in_two(repo: Path, tree: str) -> bytes:
    """The same where all of it is in the second file of an index."""
    _in_two(repo, _file([], version=3), _is_folded(repo, tree))
    return (repo / ".git" / "index").read_bytes()


def _is_folded_apart(repo: Path, tree: str) -> bytes:
    """The same where the first file has the trees, and only the second one is sparse."""
    whole = _is_folded(repo, tree)
    at = whole.rindex(b"TREE")
    _in_two(repo, _file([], version=3)[:-20] + whole[at:], whole[:at] + b"\0" * 20)
    return (repo / ".git" / "index").read_bytes()


@pytest.mark.parametrize("index", [_stands_for, _is_folded, _is_folded_in_two, _is_folded_apart])
@pytest.mark.parametrize("tool", ["git_status", "git_diff", "git_commit"])
async def test_a_folder_of_a_sparse_index_is_counted(
    ws: Path, tool: str, index: Callable[[Path, str], bytes], ran: list[str]
) -> None:
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    (repo / ".git" / "index").write_bytes(index(repo, _repeated(repo, 2)))
    assert not (await call("git_status", workdir="repo")).is_error
    (repo / ".git" / "index").write_bytes(index(repo, _repeated(repo, 3)))
    ran.clear()
    assert TOO_MANY in (await call(tool, workdir="repo")).content
    assert ran == []


async def test_all_folders_of_a_sparse_index_are_counted_together(ws: Path, ran: list[str]) -> None:
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    blob, trees = (
        _sparse(repo),
        [_repeated(repo, 2), _tree(repo, f"040000 tree {_repeated(repo, 2)}\tx")],
    )
    files = [_plain(b"a.txt").replace(b"\x11" * 20, blob)]
    files += [_skipped(b"%c/" % (98 + n), bytes.fromhex(trees[n]), 0o040000) for n in range(2)]
    for count, passes in ((1, True), (2, False)):
        data = _file(files[: count + 1], version=3)[:-20] + _part(b"sdir", b"") + b"\0" * 20
        (repo / ".git" / "index").write_bytes(data)
        answer = (await call("git_status", workdir="repo")).content
        assert ("A  b/9/9" in answer) if passes else (TOO_MANY in answer)
    # A folder in a folder that is there as a whole: git would fill in both.
    below = _skipped(b"b/1/", bytes.fromhex(_repeated(repo, 1)), 0o040000)
    beside = _skipped(b"b-x/", bytes.fromhex(_repeated(repo, 1)), 0o040000)
    data = _file([files[0], beside, files[1], below], version=3)[:-20]
    data += _part(b"sdir", b"") + b"\0" * 20
    (repo / ".git" / "index").write_bytes(data)
    answer = (await call("git_status", workdir="repo")).content
    assert "git cannot read the index of this repository" in answer


async def test_a_folder_counts_at_each_path(ws: Path, ran: list[str]) -> None:
    """Also when the last commit, or one that was counted, has the same tree elsewhere."""
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    many = _repeated(repo, 2)  # 110 names
    around = _tree(repo, f"040000 tree {many}\tz")
    index, file = repo / ".git" / "index", _plain(b"a.txt").replace(b"\x11" * 20, _sparse(repo))

    def stands_for(*folders: tuple[bytes, str]) -> bytes:
        entries = [_skipped(name, bytes.fromhex(tree), 0o040000) for name, tree in folders]
        return _file([file, *entries], version=3)[:-20] + _part(b"sdir", b"") + b"\0" * 20

    for folders, passes in (
        ([(b"b/", around)], True),
        ([(b"b/", around), (b"z/", many)], False),  # it is in b as well
    ):
        index.write_bytes(stands_for(*folders))
        answer = (await call("git_status", workdir="repo")).content
        assert (TOO_MANY in answer) is not passes
    _commit(repo, _tree(repo, f"040000 tree {many}\tx"))
    for folders, passes in (
        ([(b"x/", many)], True),
        ([(b"b/", many)], True),
        ([(b"b/", many), (b"c/", many)], False),
    ):
        index.write_bytes(stands_for(*folders))
        answer = (await call("git_status", workdir="repo")).content
        assert (TOO_MANY in answer) is not passes


async def test_the_trees_of_both_files_count_together(
    ws: Path, ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    trees = [_repeated(repo, 2), _tree(repo, f"040000 tree {_repeated(repo, 2)}\tx")]
    second = _is_folded(repo, trees[0])
    part = second[second.rindex(b"TREE") : -20]
    other = part.replace(b"b\0", b"c\0").replace(*map(bytes.fromhex, trees))
    none = _file([], version=3)
    _in_two(repo, none, second)
    assert TOO_MANY not in (await call("git_status", workdir="repo")).content
    _in_two(repo, none[:-20] + other + none[-20:], second)
    ran.clear()
    assert TOO_MANY in (await call("git_status", workdir="repo")).content
    assert ran == []
    # No more of them are kept than there may be, either: here two in each file.
    index = repo / ".git" / "index"
    monkeypatch.setattr(confined_git, "MAX_TREE_NAMES", 3)
    with pytest.raises(SafeToolError, match=TOO_MANY):
        _look(ws)._read_index(index, index.read_bytes(), 20, confined_git._Index())


async def test_a_name_in_the_commit_cannot_vouch_for_a_folder(ws: Path, ran: list[str]) -> None:
    """A file can be called what git prints for a folder."""
    repo = _repo(ws / "repo")
    many = _repeated(repo, 3)
    blob = _git(repo, "rev-parse", "HEAD:a.txt")
    names = ("a.txt", f"x040000 tree {many}\tb")
    text = "".join(f"100644 blob {blob}\t{name}\0" for name in names)
    made = subprocess.run(
        ["git", "mktree", "-z"], cwd=repo, input=text.encode(), capture_output=True, check=True
    )
    _commit(repo, made.stdout.decode().strip())
    (repo / ".git" / "index").write_bytes(_stands_for(repo, many))
    call = _caller(ws, confined=True)
    assert TOO_MANY in (await call("git_status", workdir="repo")).content
    assert ran == []


async def test_a_sparse_checkout_that_is_like_the_commit_is_asked_for_once(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However many folders there are that are not checked out."""
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    for number in range(40):
        (repo / f"d{number}" / "e").mkdir(parents=True)
        (repo / f"d{number}" / "e" / "file").write_text(f"{number}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "folders")
    _git(repo, "sparse-checkout", "set", "--cone", "--sparse-index", "d0")
    assert "040000" in _git(repo, "ls-files", "--sparse", "--stage")
    (repo / "d0" / "e" / "file").write_text("new\n", encoding="utf-8")
    asked: list[str] = []
    real = confined_git.list_tree

    async def noted(options: Any, top: Path, tree: str, git: Any) -> bytes:
        asked.append(tree)
        return await real(options, top, tree, git)

    monkeypatch.setattr(confined_git, "list_tree", noted)
    assert " M d0/e/file" in (await call("git_status", workdir="repo")).content
    assert len(asked) <= 2 and asked[0] == "HEAD"
    # After a step back all of them are other ones than in the last commit.
    _git(repo, "reset", "-q", "--soft", "HEAD~1")
    asked.clear()
    assert "A  d39/e/file" in (await call("git_status", workdir="repo")).content
    assert len(asked) <= 40
    # Where the index has the files and not the folders, a change makes it none of any tree.
    _git(repo, "sparse-checkout", "set", "--cone", "--no-sparse-index", "d0")
    _git(repo, "add", "d0")
    asked.clear()
    assert "A  d39/e/file" in (await call("git_status", workdir="repo")).content
    assert asked == ["HEAD"]


async def test_without_a_commit_there_is_nothing_to_count(ws: Path) -> None:
    _git(ws, "init", "-q", "-b", "main", "repo")
    (ws / "repo" / "a.txt").write_text("one\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    assert "?? a.txt" in (await call("git_status", workdir="repo")).content
    assert "1 file changed" in (await call("git_commit", workdir="repo")).content


async def test_a_commit_that_cannot_be_counted_is_refused(ws: Path) -> None:
    """Of a tree that is gone git may need nothing, and go on to the next one."""
    repo = _repo(ws / "repo")
    gone, blob = _repeated(repo, 1), _git(repo, "rev-parse", "HEAD:a.txt")
    _commit(repo, _tree(repo, f"100644 blob {blob}\ta", f"040000 tree {gone}\tb"))
    missing = repo / ".git" / "objects" / gone[:2] / gone[2:]
    missing.chmod(0o644)  # Windows deletes nothing that is read-only
    missing.unlink()
    answer = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert "git cannot read all folders of a commit in this repository" in answer.content


async def test_a_commit_has_the_tree_it_says(ws: Path) -> None:
    """Not the one that a list of commits has for it, by which git goes otherwise."""
    repo = _repo(ws / "repo")
    tree, other = _git(repo, "rev-parse", "HEAD^{tree}"), _repeated(repo, 1)
    _git(repo, "commit-graph", "write", "--reachable")
    graph = repo / ".git" / "objects" / "info" / "commit-graph"
    data = graph.read_bytes().replace(bytes.fromhex(tree), bytes.fromhex(other))
    graph.chmod(0o644)  # git makes it read-only
    graph.write_bytes(data)
    assert "D  9" in _git(repo, "status", "--short")
    answer = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert answer.content.strip() == "## main"
