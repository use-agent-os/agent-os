"""The files a repository keeps its index in, looked at before git reads them.

git has all of an index in memory before it prints a word. Each file it would read
is therefore gone through here first, by the rules git reads it with, and what is
made of it is counted: for git, and for the gateway that does the counting.
"""

from __future__ import annotations

import hashlib
import os
import random
import struct
import subprocess
import tracemalloc
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from agentos.sandbox.sensitive_paths import ProtectedPlaces
from agentos.tools import confined_git
from agentos.tools.builtin import git as git_tools
from agentos.tools.types import SafeToolError
from tests.test_tools import test_git_confinement as shared
from tests.test_tools.test_git_confinement import _caller, _git, _repo

_host, ws = shared._host, shared.ws

WRITTEN_OUT = "the names in the index of the repository are too long"
TOO_LARGE = "the index of the repository is too large"
UNREADABLE = "git cannot read the index of this repository"
TOO_LONG = "a path in the repository cannot be understood"


def _look(ws: Path) -> confined_git._Look:
    return confined_git._Look((ws,), ProtectedPlaces.of((ws,), workspace=ws))


def _varint(value: int) -> bytes:
    out = [value & 127]
    while value := value >> 7:
        value -= 1
        out.insert(0, 128 | (value & 127))
    return bytes(out)


def _entry(gone: int, end: bytes, length: int, *, width: int = 20) -> bytes:
    """An entry in version 4: the name before without its last *gone* bytes, and then *end*."""
    about = struct.pack(">10I", 1, 0, 1, 0, 0, 0, 0o100644, 0, 0, 1) + b"\x11" * width
    return about + struct.pack(">H", min(length, 0xFFF)) + _varint(gone) + end + b"\0"


def _file(entries: Sequence[bytes], *, version: int = 4, count: int | None = None) -> bytes:
    head = struct.pack(">II", version, len(entries) if count is None else count)
    return b"DIRC" + head + b"".join(entries) + b"\0" * 20  # git takes no sum of zeros amiss


def _long_names(count: int, length: int, *, width: int = 20) -> list[bytes]:
    """*count* names of *length* bytes that differ in the last four."""
    first = _entry(0, b"a" * (length - 4) + b"%04d" % 0, length, width=width)
    others = (_entry(4, b"%04d" % number, length, width=width) for number in range(1, count))
    return [first, *others]


async def _ran(
    ws: Path, monkeypatch: pytest.MonkeyPatch, tool: str = "git_status"
) -> tuple[str, list[tuple[str, ...]]]:
    """What the *tool* of a confined turn answers in ``repo``, and the gits it ran for it."""
    ran: list[tuple[str, ...]] = []
    run = git_tools._exec_git

    async def noted(args: tuple[str, ...], *rest: Any, **how: Any) -> tuple[int, bytes]:
        ran.append(args)
        return await run(args, *rest, **how)

    with monkeypatch.context() as patch:
        patch.setattr(git_tools, "_exec_git", noted)
        result = await _caller(ws, confined=True)(tool, workdir="repo")
    return result.content, ran


def _reads_no_index(args: tuple[str, ...]) -> bool:
    return not {"config", "--show-object-format", "ls-tree"}.isdisjoint(args)


def _read(ws: Path, data: bytes, width: int = 20) -> confined_git._Look:
    """A look that has gone through the index *data*."""
    look = _look(ws)
    look._read_index(ws / "repo" / ".git" / "index", data, width, confined_git._Index())
    return look


# ── Too much ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("tool", ["git_status", "git_diff", "git_commit"])
async def test_names_are_measured_before_git_writes_them_out(
    ws: Path, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = _repo(ws / "repo") / ".git" / "index"
    index.write_bytes(_file(_long_names(600, 2_000)))
    assert index.stat().st_size < 50_000
    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", 1_000_000)
    said, ran = await _ran(ws, monkeypatch, tool)
    assert WRITTEN_OUT in said
    assert [args for args in ran if not _reads_no_index(args)] == []
    assert "first" in (await _ran(ws, monkeypatch, "git_log"))[0]  # which reads no index

    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", 2_000_000)
    assert WRITTEN_OUT not in (await _ran(ws, monkeypatch))[0]


async def test_a_name_longer_than_a_path_is_refused(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = _repo(ws / "repo") / ".git" / "index"
    for end in (b"b" * 97, b"b" * 5_000):
        entries = [_entry(0, b"a" * 4_000, 4_000), _entry(0, end, 4_000 + len(end))]
        index.write_bytes(_file(entries))
        answer, ran = await _ran(ws, monkeypatch)
        assert TOO_LONG in answer
        assert [args for args in ran if not _reads_no_index(args)] == []
    _read(ws, _file([_entry(0, b"a" * 4_000, 4_000), _entry(0, b"b" * 96, 4_096)]))


@pytest.mark.parametrize("version", [2, 4])
async def test_an_index_file_can_be_only_so_large(
    ws: Path, version: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws / "repo")
    _git(repo, "update-index", f"--index-version={version}", "--force-write-index")
    size = (repo / ".git" / "index").stat().st_size
    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", size)
    assert "##" in (await _ran(ws, monkeypatch))[0]
    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", size - 1)
    said, ran = await _ran(ws, monkeypatch)
    assert TOO_LARGE in said
    assert [args for args in ran if not _reads_no_index(args)] == []


async def test_an_entry_counts_once(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """In the file, or in the list where git makes more of them out of trees."""
    look = _look(ws)
    repo = _repo(ws / "repo")
    for number in range(50):
        (repo / f"{number}").touch()
    _git(repo, "add", "-A")
    index, before = repo / ".git" / "index", look._left
    data, found = look._index_file(index), confined_git._Index()
    assert data is not None
    look._read_index(index, data, 20, found)
    assert found.entries == 51
    assert 51 < before - look._left < 100  # with what following the path takes
    before = look._left
    line = b"H 100644 " + b"1" * 40 + b" 0\t%d\0"
    look._index(b"".join(line % number for number in range(51)), 51)
    assert look._left == before
    look._index(b"".join(line % number for number in range(60)), 51)
    assert look._left == before - 9
    monkeypatch.setattr(confined_git, "MAX_ENTRIES", 60)
    assert "has more than 60 files" in (await _ran(ws, monkeypatch))[0]


# ── As git reads it ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("ids", ["sha1", "sha256"])
def test_an_index_git_wrote_is_read_as_git_reads_it(ws: Path, ids: str) -> None:
    """Names that share much or nothing, long ones, and an entry with more flags."""
    repo = ws / "repo"
    _git(ws, "init", "-q", "-b", "main", f"--object-format={ids}", "repo")
    chance = random.Random(4)
    names = {
        "/".join(chance.choices(["a", "bb", "c" * 200, "é", "link"], k=chance.randrange(1, 17)))
        + f"/{number}"
        for number in range(300)
    }
    names |= {"x" * 100 + "/" + "y" * (length - 101) for length in (4_094, 4_095, 4_096)}
    blob = "1" * (64 if ids == "sha256" else 40)
    entries = "".join(f"100644 {blob}\t{name}\n" for name in names).encode()
    subprocess.run(["git", "update-index", "--index-info"], cwd=repo, input=entries, check=True)
    (repo / "later").touch()
    _git(repo, "add", "--intent-to-add", "later")
    _git(repo, "update-index", "--index-version=4", "--force-write-index")
    data = (repo / ".git" / "index").read_bytes()
    assert confined_git._index_head(data) == (4, len(names) + 1)
    count = sum(len(name.encode()) for name in names) + len("later")
    assert _read(ws, data, 32 if ids == "sha256" else 20)._name_bytes == count
    _git(repo, "update-index", "--index-version=2", "--force-write-index")
    data = (repo / ".git" / "index").read_bytes()
    assert confined_git._index_head(data) == (3, len(names) + 1)  # 2 has no room for the flags
    assert _read(ws, data, 32 if ids == "sha256" else 20)._name_bytes == count


@pytest.mark.parametrize("ids", ["sha1", "sha256"])
async def test_ordinary_work_in_version_4(ws: Path, ids: str) -> None:
    repo = ws / "repo"
    _git(ws, "init", "-q", "-b", "main", f"--object-format={ids}", "repo")
    _git(repo, "config", "feature.manyFiles", "true")
    for number in range(20):
        (repo / f"file{number}").write_text("one\n", encoding="utf-8")
    call = _caller(ws, confined=True)
    assert "file19" in (await call("git_commit", workdir="repo")).content
    assert (repo / ".git" / "index").read_bytes()[7] == 4
    (repo / "file7").write_text("two\n", encoding="utf-8")
    assert " M file7" in (await call("git_status", workdir="repo")).content
    assert "+two" in (await call("git_diff", workdir="repo")).content
    assert "1 file changed" in (await call("git_commit", workdir="repo")).content
    assert _git(repo, "status", "--short") == ""


async def test_ids_are_as_long_as_git_says(ws: Path) -> None:
    """git goes by the ``config`` of the repository alone, not by a file that includes."""
    repo = _repo(ws / "repo")
    (repo / ".git" / "index").write_bytes(_file(_long_names(3, 4_090)))
    (repo / ".git" / "more").write_text("[extensions]\n\tobjectformat = sha256\n")
    _git(repo, "config", "include.path", "more")
    _git(repo, "config", "status.renames", "false")  # there are no files behind the names
    assert "aaaa0002" in (await _caller(ws, confined=True)("git_status", workdir="repo")).content


async def test_an_index_is_read_from_its_front(ws: Path) -> None:
    """Told to use threads, git begins at places that the index lists itself."""
    repo = _repo(ws / "repo")
    for name in "bcd":
        (repo / name).write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "four files")
    _git(repo, "config", "index.threads", "4")
    _git(repo, "update-index", "--force-write-index")
    index = repo / ".git" / "index"
    data = index.read_bytes()
    table = data.index(b"IEOT") + 12  # its name, its size and its version
    places = [data[at : at + 8] for at in range(table, table + 32, 8)]
    assert [int.from_bytes(place[4:]) for place in places] == [1, 1, 1, 1]
    index.write_bytes(data[:table] + places[0] * 4 + data[table + 32 :])
    if _git(repo, "ls-files").split() == ["a.txt", "b", "c", "d"]:
        pytest.skip("this git uses no threads here")
    result = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert result.content.strip() == "## main"


# ── A file with changes to another one ──────────────────────────────────────


def _split(repo: Path) -> tuple[Path, bytes]:
    """Have git keep the index of *repo* in two files: the second one, and what is in it."""
    _git(repo, "config", "splitIndex.maxPercentChange", "100")
    _git(repo, "update-index", "--split-index")
    (base,) = (repo / ".git").glob("sharedindex.*")
    return base, base.read_bytes()


@pytest.mark.parametrize("ids", ["sha1", "sha256"])
@pytest.mark.parametrize("version", [2, 4])
async def test_an_index_in_two_files(
    ws: Path, version: int, ids: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, width = ws / "repo", 32 if ids == "sha256" else 20
    _git(ws, "init", "-q", "-b", "main", f"--object-format={ids}", "repo")
    _repo(repo)
    _git(repo, "update-index", f"--index-version={version}", "--force-write-index")
    base, data = _split(repo)
    (repo / "b.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    assert (await _ran(ws, monkeypatch))[0].splitlines()[1:] == ["A  b.txt"]

    # git asks for no more than that the second file ends with the name the first has for it.
    names = _long_names(600, 2_000, width=width)
    base.write_bytes(_file(names)[:-20] + data[-width:])
    assert len(_git(repo, "ls-files").split()) == 601
    size = base.stat().st_size + (repo / ".git" / "index").stat().st_size
    # Too long in the second, too long together, and too large together.
    for most, said_then in (
        (1_000_000, WRITTEN_OUT),
        (1_200_000, WRITTEN_OUT),
        (size - 1, TOO_LARGE),
    ):
        monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", most)
        said, ran = await _ran(ws, monkeypatch)
        assert said_then in said
        assert [args for args in ran if not _reads_no_index(args)] == []
    base.write_bytes(b"DIRC")
    assert UNREADABLE in (await _ran(ws, monkeypatch))[0]


async def test_the_index_of_a_submodule_and_of_a_linked_tree(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, lib = _repo(ws / "repo"), _repo(ws / "lib")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "sub")
    _git(repo, "commit", "-qm", "a submodule")
    _git(repo, "worktree", "add", "-q", "../tree")
    call = _caller(ws, confined=True)
    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", 1_000_000)

    inner = repo / ".git" / "modules" / "sub" / "index"
    kept = inner.read_bytes()
    inner.write_bytes(_file(_long_names(600, 2_000)))
    assert not (await call("git_status", workdir="repo")).is_error  # git does not read it
    assert WRITTEN_OUT in (await call("git_commit", workdir="repo")).content
    assert WRITTEN_OUT in (await call("git_status", workdir="repo/sub")).content
    inner.write_bytes(kept)

    (repo / ".git" / "worktrees" / "tree" / "index").write_bytes(_file(_long_names(600, 2_000)))
    assert WRITTEN_OUT in (await call("git_status", workdir="tree")).content
    assert not (await call("git_status", workdir="repo")).is_error


# ── What is no index ────────────────────────────────────────────────────────

_GOOD = [_entry(0, b"a.txt", 5), _entry(3, b"b", 3), _entry(0, b"b", 4)]
BROKEN = {
    "nothing in it": b"",
    "a head that ends": b"DIRC\0\0\0",
    "another file": b"PACK" + _file(_GOOD)[4:],
    "version 0": _file(_GOOD, version=0),
    "version 5": _file(_GOOD, version=5),
    "more entries than there can be": _file(_GOOD, count=2**32 - 1),
    "one more than there are": _file(_GOOD, count=4) + b"\0" * 100 + b"x",
    "cut off": _file([*_GOOD, _entry(0, b"c" * 99, 103)])[:-90],
    # A length of 4,095 or more says that it is not told.
    "more taken off than there is": _file([_entry(1, b"a", 4_095)]),
    "much more": _file([_GOOD[0], _entry(2**60, b"a", 4_095)]),
    "a number without end": _file([_entry(0, b"a", 1)[:62] + b"\xff" * 500_000]),
    "a length that is too small": _file([_entry(0, b"a.txt", 1)]),
    "a length that is too large": _file([_entry(0, b"a.txt", 900)]),
    "ids of another length": _file([_entry(0, b"a.txt", 5, width=32)]),
}


@pytest.mark.parametrize("what", BROKEN)
async def test_what_is_no_index_is_refused(
    ws: Path, what: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws / "repo")
    (repo / ".git" / "index").write_bytes(BROKEN[what])
    for tool in ("git_status", "git_commit"):
        said, ran = await _ran(ws, monkeypatch, tool)
        assert UNREADABLE in said
        assert [args for args in ran if not _reads_no_index(args)] == []


@pytest.mark.parametrize("version", [2, 4])
def test_no_file_ends_in_anything_but_an_answer_or_a_refusal(ws: Path, version: int) -> None:
    """Cut at each place, and with bytes changed anywhere."""
    chance = random.Random(1)
    good = _file(_GOOD) if version == 4 else _file([_plain(b"a.txt"), _plain(b"b/c")], version=2)
    good = good[:-20] + b"".join(_part(kind, PARTS[kind]) for kind in PARTS) + good[-20:]
    broken = [good[:cut] for cut in range(len(good) - 20)]
    for _ in range(2_000):
        data = bytearray(good)
        for _ in range(chance.randrange(1, 5)):
            data[chance.randrange(4, len(data))] = chance.randrange(256)
        broken.append(bytes(data))
    index, look = ws / "index", _look(ws)
    refused = 0
    for data in broken:
        index.write_bytes(data)
        look._left = 1_000
        try:
            assert look._index_file(index) == data
            look._read_index(index, data, 20, confined_git._Index())
        except SafeToolError:
            refused += 1
    assert len(good) - 100 <= refused < len(broken)


def _folder(index: Path) -> None:
    index.mkdir()


def _pipe(index: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("no pipes in folders here")
    os.mkfifo(index)


def _device(index: Path) -> None:
    if os.name == "nt":
        pytest.skip("no devices in folders there")
    os.symlink(os.devnull, index)


def _link_out(index: Path) -> None:
    other = index.parents[3] / "other"
    other.write_bytes(_file(_GOOD))
    os.symlink(other, index)


@pytest.mark.parametrize("put", [_folder, _pipe, _device, _link_out])
async def test_only_a_file_in_the_workspace_is_opened(
    ws: Path, put: Callable[[Path], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    index = _repo(ws / "repo") / ".git" / "index"
    index.unlink()
    put(index)
    said, ran = await _ran(ws, monkeypatch)
    assert UNREADABLE in said or "leads outside the workspace" in said
    assert [args for args in ran if not _reads_no_index(args)] == []
    # By itself as well, whatever was asked before.
    with pytest.raises(SafeToolError):
        _look(ws)._index_file(index)


async def test_no_index_is_an_empty_one(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(ws / "repo")
    (repo / ".git" / "index").unlink()
    assert (await _ran(ws, monkeypatch))[0].splitlines()[1:] == ["D  a.txt", "?? a.txt"]


# ── What a list of the index does not show ─────────────────────────────────


def _plain(name: bytes, *, told: int | None = None, width: int = 20) -> bytes:
    """An entry in version 2, for a name that has *told* bytes, or so it says."""
    entry = _entry(0, b"", len(name) if told is None else told, width=width)[:-2] + name
    return entry + b"\0" * (8 - len(entry) % 8)


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("tool", ["git_status", "git_diff", "git_commit"])
async def test_a_name_ends_where_it_says(
    ws: Path, tool: str, version: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not at a zero byte before that, up to which git prints it."""
    repo = _repo(ws / "repo")
    _git(repo, "config", "core.ignoreCase", "true")
    names = [b"%d\0/" % number + b"a/" * 500 + b"b" for number in range(3)]
    data = _file([_plain(b"a.txt"), *map(_plain, names)], version=version)
    (repo / ".git" / "index").write_bytes(data)
    assert _git(repo, "ls-files").split() == ["a.txt", "0", "1", "2"]
    said, ran = await _ran(ws, monkeypatch, tool)
    assert UNREADABLE in said
    assert [args for args in ran if not _reads_no_index(args)] == []


def test_a_length_that_is_not_the_one_of_the_name(ws: Path) -> None:
    for told in (0, 4, 6, 4_094):
        with pytest.raises(SafeToolError, match=UNREADABLE):
            _read(ws, _file([_plain(b"a.txt", told=told)] * 2, version=2))
    # 4,095 is for all that are as long or longer, and git looks for the end itself.
    for name in (b"a.txt", b"b" * 4_095, b"b" * 4_096):
        look = _read(ws, _file([_plain(name, told=4_095), _plain(b"c")], version=2))
        assert look._name_bytes == len(name) + 1


def _part(kind: bytes, data: bytes) -> bytes:
    return kind + struct.pack(">I", len(data)) + data


def _bitmap(words: int = 0) -> bytes:
    return struct.pack(">II", 0, words) + bytes(8 * words + 4)


def _untracked(count: int, folders: bytes) -> bytes:
    head = _varint(3) + b"abc" + bytes(76 + 2 * 20) + b".gitignore\0" + _varint(count)
    return head + folders + 3 * _bitmap() + b"\0"


#: One of each part that git makes something of, as small as it can be.
PARTS = {
    b"TREE": b"\0-1 1\nb\0" + b"1 0\n" + b"\x11" * 20,
    b"UNTR": _untracked(2, b"\1\1\0new\0" + b"\0\0b\0"),
    b"REUC": b"a\0" + b"100644\0" + b"0\0" * 2 + b"\x11" * 20,
    b"FSMN": struct.pack(">I", 2) + b"now\0" + struct.pack(">I", 20) + _bitmap(1),
    b"link": bytes(20) + 2 * _bitmap(1),
}
#: Of which git makes more than 2,500 things each.
MANY = {
    "folders that were changed": (b"TREE", b"\0-1 3000\n" + b"a\0-1 0\n" * 3_000),
    "folders in folders": (b"TREE", b"\0-1 1\n" * 3_000 + b"\0-1 0\n"),
    "more folders than there are": (b"TREE", b"\0-1 3000\n"),
    "folders without files": (b"UNTR", _untracked(3_001, b"\0" + _varint(3_000) + bytes(9_001))),
    "more folders without files": (b"UNTR", _untracked(1, b"\0" + _varint(3_000) + b"\0")),
    "files without a name": (b"UNTR", _untracked(1, _varint(3_000) + bytes(3_002))),
    "more files than there are": (b"UNTR", _untracked(1, _varint(2**31) + b"\0\0")),
    "room for more than there are": (b"UNTR", _untracked(2**31, b"\0\0\0")),
    "solved conflicts": (b"REUC", b"".join(b"%d\0" % n + b"0\0" * 3 for n in range(1_000))),
}


@pytest.mark.parametrize("what", MANY)
async def test_what_is_behind_the_entries_is_counted(
    ws: Path, what: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    kind, data = MANY[what]
    whole = _file([_plain(b"a.txt")], version=2)[:-20] + _part(kind, data) + b"\0" * 20
    (_repo(ws / "repo") / ".git" / "index").write_bytes(whole)
    monkeypatch.setattr(confined_git, "MAX_INDEX_PARTS", 2_500)
    said, ran = await _ran(ws, monkeypatch)
    assert TOO_LARGE in said
    assert [args for args in ran if not _reads_no_index(args)] == []


def _in_two(repo: Path, first: bytes, second: bytes) -> None:
    """Write an index that is changes to a *second* file: *first* is what it has of its own."""
    second = second[:-20] + hashlib.sha1(second[:-20]).digest()
    (repo / ".git" / f"sharedindex.{second[-20:].hex()}").write_bytes(second)
    none = struct.pack(">IIQI", 0, 1, 0, 0)
    link = _part(b"link", second[-20:] + none + none)
    (repo / ".git" / "index").write_bytes(first[:-20] + link + b"\0" * 20)


async def test_what_is_behind_the_entries_of_the_second_file_is_counted_too(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, entries = _repo(ws / "repo"), [_plain(b"a.txt")]
    blob = bytes.fromhex(_git(repo, "rev-parse", "HEAD:a.txt"))
    solved = _part(b"REUC", MANY["solved conflicts"][1])  # 4,000 things
    without = _file([], version=2)
    second = _file(entries, version=2).replace(b"\x11" * 20, blob)
    more = second[:-20] + solved + b"\0" * 20
    for own, other, most, passes in (
        (without, more, 4_000, True),
        (without, more, 3_999, False),
        (without[:-20] + solved + b"\0" * 20, second, 4_000, True),
        (without[:-20] + solved + b"\0" * 20, more, 7_999, False),  # the two together
    ):
        _in_two(repo, own, other)
        monkeypatch.setattr(confined_git, "MAX_INDEX_PARTS", most)
        said, ran = await _ran(ws, monkeypatch)
        assert (TOO_LARGE in said) is not passes
        assert passes or [args for args in ran if not _reads_no_index(args)] == []
    _in_two(repo, without, second[:-20] + _part(b"TREE", b"\0") + b"\0" * 20)
    assert UNREADABLE in (await _ran(ws, monkeypatch))[0]


def _saved(count: int, length: int, *, skipped: bool = False) -> bytes:
    """An index made of *count* folders in one whose name has *length* bytes."""
    folder = b" 0\n" + b"\x11" * 20
    inner = b"".join(b"%d\0" % number + b"0" + folder for number in range(count))
    trees = b"\x001 1\n" + b"\x11" * 20 + b"d" * length + b"\x001 %d\n" % count + b"\x11" * 20
    entry = _plain(b"a.txt")
    if skipped:  # one that is not in the working tree
        entry = entry[:60] + struct.pack(">HH", 5 | 0x4000, 0x4000) + b"a.txt" + b"\0" * 3
    whole = _file([entry], version=3)[:-20] + _part(b"TREE", trees + inner)
    return whole + b"\0" * 20


@pytest.mark.parametrize("tool", ["git_status", "git_diff", "git_commit"])
async def test_the_paths_of_saved_trees_are_measured(
    ws: Path, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = _repo(ws / "repo") / ".git" / "index"
    index.write_bytes(_saved(300, 1_000))
    assert index.stat().st_size < 10_000
    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", 300_000)
    said, ran = await _ran(ws, monkeypatch, tool)
    assert WRITTEN_OUT in said
    assert [args for args in ran if not _reads_no_index(args)] == []
    monkeypatch.setattr(confined_git, "MAX_INDEX_BYTES", 310_000)
    assert WRITTEN_OUT not in (await _ran(ws, monkeypatch, tool))[0]


def test_saved_trees_are_kept_for_a_sparse_checkout_only(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway has no use for them otherwise."""
    kept = {}
    for skipped in (False, True):
        data, found = _saved(2_000, 2_000, skipped=skipped), confined_git._Index()
        look = _look(ws)
        tracemalloc.start()
        try:
            look._read_index(ws / "index", data, 20, found)
            kept[skipped] = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert len(found.trees) == (2_002 if skipped else 0)
    assert kept[False] < 500_000 < 4_000_000 < kept[True]
    monkeypatch.setattr(confined_git, "MAX_TREE_NAMES", 2_001)
    _read(ws, _saved(2_000, 10))
    with pytest.raises(SafeToolError, match="too many files and folders"):
        _read(ws, data)


def test_only_so_many_kinds_of_parts(ws: Path) -> None:
    """git passes over those it does not know."""
    for count, passes in ((100, True), (101, False)):
        parts = b"".join(_part(b"Z%03d" % number, b"") for number in range(count))
        data = _file([_plain(b"a.txt")], version=2)[:-20] + parts + b"\0" * 20
        if passes:
            _read(ws, data)
        else:
            with pytest.raises(SafeToolError, match=UNREADABLE):
                _read(ws, data)


def test_saved_trees_go_no_deeper_than_a_path(ws: Path) -> None:
    """Nor does git, which has no folder for a longer one."""
    for depth, passes in ((4_000, True), (4_200, False)):
        chain = _part(b"TREE", b"\0-1 1\n" * depth + b"\0-1 0\n")
        data = _file([_plain(b"a.txt")], version=2)[:-20] + chain + b"\0" * 20
        if passes:
            _read(ws, data)
        else:
            with pytest.raises(SafeToolError, match=TOO_LONG):
                _read(ws, data)


def test_a_part_ends_where_it_says(ws: Path) -> None:
    head = _file([_plain(b"a.txt")], version=2)[:-20]
    rest = b"\0" * 20
    for kind, data in PARTS.items():
        _read(ws, head + _part(kind, data) + rest)
        whole = head + _part(kind, data)
        broken = {
            "cut off": whole[:-1] + rest,
            "twice": whole + _part(kind, data) + rest,
            "longer than the file": head + kind + b"\0\1\0\0" + data + rest,
        }
        if kind != b"REUC":  # of which only the size counts
            broken["shorter than what is in it"] = head + _part(kind, data[:-13]) + rest
        for what, file in broken.items():
            with pytest.raises(SafeToolError, match=UNREADABLE):
                _read(ws, file)
                pytest.fail(f"{kind!r} {what}")
    for count in (1, 3):  # git makes room for as many folders as it is told there are
        two = _untracked(count, b"\0\1\0" + b"\0\0b\0")
        with pytest.raises(SafeToolError, match=UNREADABLE):
            _read(ws, head + _part(b"UNTR", two) + rest)
    # A bitmap that is longer than its part.
    for kind, back in ((b"link", 40), (b"link", 20), (b"FSMN", 20), (b"UNTR", 37), (b"UNTR", 13)):
        data = PARTS[kind]
        at = len(data) - back + 4
        data = data[:at] + b"\xff" * 4 + data[at + 4 :]
        with pytest.raises(SafeToolError, match=UNREADABLE):
            _read(ws, head + _part(kind, data) + rest)


@pytest.mark.parametrize("version", [2, 4])
async def test_the_parts_git_writes_are_no_hindrance(ws: Path, version: int) -> None:
    repo = _repo(ws / "repo")
    for number in range(300):
        folder = repo / f"d{number % 20}" / f"e{number % 60}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{number}").write_text("one\n", encoding="utf-8")
        (folder / "new").touch()
    _git(repo, "add", "*0")
    _git(repo, "commit", "-qm", "many files")
    for name in ("other", "main"):
        _git(repo, "checkout", "-q", *(["-b", name] if name == "other" else [name]))
        (repo / "a.txt").write_text(f"{name}\n", encoding="utf-8")
        _git(repo, "commit", "-qam", name)
    with pytest.raises(subprocess.CalledProcessError):
        _git(repo, "merge", "-q", "other")
    _git(repo, "add", "a.txt")
    _git(repo, "update-index", "--untracked-cache", f"--index-version={version}")
    _git(repo, "status")
    data = (repo / ".git" / "index").read_bytes()
    assert all(kind in data for kind in (b"TREE", b"UNTR", b"REUC"))
    assert 150 < _read(ws, data)._index_parts < 1_500
    answer = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert answer.content.splitlines()[1:] == _git(repo, "status", "--short").splitlines()


@pytest.mark.parametrize("ids", ["sha1", "sha256"])
async def test_a_file_full_of_the_mark_of_a_second_one(ws: Path, ids: str) -> None:
    """Only what is in its place is one, so nothing is searched for."""
    _git(ws, "init", "-q", f"--object-format={ids}", "repo")
    (ws / "repo" / "links").touch()
    _git(ws / "repo", "add", "links")
    index = ws / "repo" / ".git" / "index"
    index.write_bytes(_file([], version=2, count=0)[:-20] + b"link" * 100_000)
    assert UNREADABLE in (await _caller(ws, confined=True)("git_status", workdir="repo")).content


def test_a_look_that_was_given_up_ends(ws: Path) -> None:
    """In each of its loops at the next step, whatever comes before and after."""
    look, found, rest = _look(ws), confined_git._Index(), b"\0" * 20
    look._given_up = True
    unknown = b"".join(_part(b"L%03d" % number, b"link") for number in range(5))
    names, files = _file([_plain(b"a.txt")], version=2), _untracked(1, b"\3\0\0a\0b\0c\0")
    solved = _file([], version=2)[:-20] + _part(b"REUC", PARTS[b"REUC"]) + rest
    trees = {b"1" * 40 + b"\tb": None}
    loops: list[Callable[[], object]] = [
        lambda: look._read_index(ws / "index", names, 20, found),
        lambda: look._read_index(ws / "index", _file(_GOOD), 20, found),
        lambda: look._read_index(ws / "index", solved, 20, found),
        lambda: look._kinds(unknown + rest, 0, 20),
        lambda: look._saved_trees(PARTS[b"TREE"], 0, len(PARTS[b"TREE"]), 20, found),
        lambda: look._untracked(files, 0, len(files), 20),
        lambda: look._leave_out(trees, b"040000 tree " + b"1" * 40 + b"\tb\0", b""),
        lambda: look._index(b"H 100644 " + b"1" * 40 + b" 0\ta\0", 1),
    ]
    for loop in loops:
        with pytest.raises(SafeToolError, match="given up"):
            loop()
    assert trees
    # And at each step, not only at the first one.
    three = b"".join(b"H 100644 " + b"1" * 40 + b" 0\t%d\0" % number for number in range(3))
    for loop, steps in (
        (lambda: look._untracked(files, 0, len(files), 20), 3),
        (lambda: look._index(three, 3), 3),
    ):
        asked: list[int] = []
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(look, "spend", lambda cost=1, asked=asked: asked.append(cost))
            loop()
        assert len(asked) > steps
