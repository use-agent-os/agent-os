"""The gateway's repository for changes: fetch, export, snapshot, diff, push, drop.

Real git throughout, on ``file://`` repositories in a temporary folder.
"""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from agentos.work import repository as repository_module
from agentos.work.repository import (
    Repository,
    RepositoryError,
    remove_folder,
    shown,
    work_ref,
)
from tests.test_work.git_rig import (
    AT,
    FORK,
    NEEDS_GIT,
    Place,
    git,
    read_back,
    tree_bytes,
)

pytestmark = NEEDS_GIT

BRANCH = "agentos/issue-7-0123abcd"


@pytest.fixture
async def place(tmp_path: Path) -> AsyncIterator[Place]:
    place = Place(tmp_path / "place")
    yield place
    await remove_folder(place.trees)  # some tests close a folder in there


def _said(caught: pytest.ExceptionInfo[RepositoryError]) -> tuple[str, str]:
    return caught.value.code, caught.value.detail


def _sha(folder: Path, name: str) -> str:
    return git("rev-parse", name, cwd=folder).decode().strip()


# ── the whole way ────────────────────────────────────────────────────────────


async def test_a_change_goes_from_the_base_to_one_branch_of_the_fork(place: Place) -> None:
    place.commit({"README.md": "one\n"})
    base = place.commit({"README.md": "one\ntwo\n", "src/app.py": "print('hi')\n"})
    repository = place.repository()

    assert await repository.default_branch() == "main"
    fetched, folder = await place.start(repository)
    assert fetched == base
    assert await repository.files(base) == ("README.md", "src/app.py")
    assert not (folder / ".git").exists()
    (folder / "src/app.py").write_text("print('hello')\n", encoding="utf-8")
    snapshot = await place.snap(repository, folder, base)

    [changed] = snapshot.files
    assert (changed.path, changed.status, changed.added, changed.removed) == (
        *("src/app.py", "modified", 1, 1),
    )
    assert "-print('hi')\n+print('hello')\n" in changed.text
    assert await repository.diff(base, snapshot.commit) == snapshot.files
    assert await repository.push(snapshot.commit, FORK, BRANCH, parent=base) is True

    log = git("log", "--format=%H %P|%an <%ae>|%at|%s", BRANCH, "-1", cwd=place.fork).decode()
    assert log.strip() == (
        f"{snapshot.commit} {base}|helper-bot <900+helper-bot@users.noreply.github.invalid>"
        f"|{AT}|Change the site"
    )
    # The whole history went along, and only this one branch was made.
    assert git("rev-list", "--count", BRANCH, cwd=place.fork).split() == [b"3"]
    refs = git("for-each-ref", "--format=%(refname)", cwd=place.fork).decode().split()
    assert refs == [f"refs/heads/{BRANCH}"]


async def test_the_same_folder_gives_the_same_commit_again(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    first = await place.snap(repository, folder, base)
    assert (await place.snap(repository, folder, base)).commit == first.commit


async def test_a_follow_up_starts_from_an_earlier_commit(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    first = await place.snap(repository, folder, base)
    again = place.trees / "t1-2"
    await repository.export(first.commit, again)
    (again / "b.txt").write_text("new\n", encoding="utf-8")

    second = await place.snap(repository, again, first.commit, ref=work_ref("t1", 2))

    assert [file.path for file in second.files] == ["b.txt"]
    # The branch is behind and gets the second commit on top of the first.
    assert await repository.push(first.commit, FORK, BRANCH, parent=base) is True
    assert await repository.push(second.commit, FORK, BRANCH, parent=first.commit) is True
    assert _sha(place.fork, BRANCH) == second.commit
    assert _sha(place.fork, f"{BRANCH}^") == first.commit


async def test_a_version_nobody_approved_is_not_published_with_the_next_one(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("one\nnot for the public\n", encoding="utf-8")
    refused = await place.snap(repository, folder, base)
    (folder / "a.txt").write_text("one\nfine\n", encoding="utf-8")
    on_top = await place.snap(repository, folder, refused.commit, ref=work_ref("t1", 2))
    with pytest.raises(RepositoryError) as caught:
        await repository.push(on_top.commit, FORK, BRANCH, parent=base)
    assert _said(caught) == ("publish_refused", "other_parent")
    assert git("cat-file", "--batch-all-objects", "--batch-check", cwd=place.fork) == b""
    from_base = await place.snap(repository, folder, base, ref=work_ref("t1", 3))
    assert await repository.push(from_base.commit, FORK, BRANCH, parent=base) is True
    published = git("cat-file", "--batch-all-objects", "--batch", cwd=place.fork)
    assert b"fine" in published and b"not for the public" not in published


async def test_nothing_changed_is_said_so(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base)
    assert _said(caught) == ("no_change", "")


async def test_an_export_replaces_whatever_was_there(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "left/over").mkdir(parents=True)
    (folder / "left/over/b.txt").write_text("old run\n", encoding="utf-8")
    outside = place.base / "outside"
    outside.mkdir(mode=0o755)
    (outside / "file.txt").write_text("stays\n", encoding="utf-8")
    (folder / "link").symlink_to(outside)
    (folder / "file-link").symlink_to(outside / "file.txt")
    (folder / "left").chmod(0)

    await repository.export(base, folder)

    assert tree_bytes(folder) == {b"a.txt": ("-", b"one\n")}
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (outside / "file.txt").read_text(encoding="utf-8") == "stays\n"
    assert outside.stat().st_mode & 0o777 == 0o755


async def test_a_file_an_ignore_rule_names_is_part_of_the_change(place: Place) -> None:
    """What the folder holds is what the owner sees, tracked and ignored files alike."""
    place.commit({".gitignore": "*.log\n", "kept.log": "tracked although ignored\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "new.log").write_text("hidden?\n", encoding="utf-8")
    snapshot = await place.snap(repository, folder, base)
    assert [(file.path, file.status) for file in snapshot.files] == [("new.log", "added")]


async def test_drop_forgets_one_commit_and_does_not_mind_a_second_time(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    for attempt, text in ((1, "two\n"), (2, "three\n")):
        (folder / "a.txt").write_text(text, encoding="utf-8")
        await place.snap(repository, folder, base, ref=work_ref("t1", attempt))
    await repository.drop(work_ref("t1", 1))
    await repository.drop(work_ref("t1", 1))
    refs = git("for-each-ref", "--format=%(refname)", "refs/work", cwd=repository.git_dir)
    assert refs.decode().split() == [work_ref("t1", 2)]


def deep(folder: Path, levels: int, name: str, *, closed: bool = True) -> None:
    """Folders inside folders, made from inside as the whole path may be too long."""
    current = os.open(folder, os.O_RDONLY)
    for level in range(levels):
        os.mkdir(name, dir_fd=current)
        os.symlink("/etc", "link", dir_fd=current)
        if closed and level == 3:
            os.mkdir("closed", 0, dir_fd=current)
        inner = os.open(name, os.O_RDONLY, dir_fd=current)
        os.close(current)
        current = inner
    os.close(current)


SHAPES = pytest.mark.parametrize(
    ("levels", "name"), [(30, "d" * 200), (400, "d")], ids=["long", "deep"]
)


@pytest.fixture
def few_files() -> Iterator[None]:
    """Room for 100 more open files, fewer than the deep folder has levels."""
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (len(os.listdir("/proc/self/fd")) + 100, hard))
    yield
    resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


@SHAPES
async def test_a_folder_of_any_shape_can_be_deleted_and_used_again(
    place: Place, few_files: None, levels: int, name: str
) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    deep(folder, levels, name)
    await repository.export(base, folder)
    assert tree_bytes(folder) == {b"a.txt": ("-", b"one\n")}
    deep(folder, levels, name)
    await remove_folder(folder)
    assert not folder.exists()
    assert os.path.isdir("/etc")


def _disk_full(*_args: object, **_how: object) -> None:
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


@SHAPES
async def test_a_folder_can_be_deleted_on_a_full_disk(
    place: Place, few_files: None, monkeypatch: pytest.MonkeyPatch, levels: int, name: str
) -> None:
    """Whatever may need a new block fails there. A name that goes away never does."""
    outside = place.base / "outside"
    outside.mkdir(mode=0o755)
    (outside / "file.txt").write_text("stays\n", encoding="utf-8")
    folder = place.trees / "t1-1"
    (folder / "sub/empty").mkdir(parents=True)
    (folder / "sub/link").symlink_to(outside)
    deep(folder, levels, name)
    for needs_room in ("rename", "replace", "link", "symlink", "mkdir"):
        monkeypatch.setattr(os, needs_room, _disk_full)
    await remove_folder(folder)
    assert not folder.exists()
    assert (outside / "file.txt").read_text(encoding="utf-8") == "stays\n"
    assert outside.stat().st_mode & 0o777 == 0o755


async def test_an_export_makes_room_before_it_needs_some(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "took-all-there-was").write_text("x", encoding="utf-8")
    prepare = Repository._prepare

    def tight(self: Repository) -> None:
        if (folder / "took-all-there-was").exists():
            _disk_full()
        prepare(self)

    monkeypatch.setattr(Repository, "_prepare", tight)
    await repository.export(base, folder)
    assert tree_bytes(folder) == {b"a.txt": ("-", b"one\n")}


async def test_deleting_stops_when_a_folder_is_moved_away_meanwhile(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way back up would lead to where it is now."""
    folder, elsewhere = place.trees / "t1-1", place.base / "elsewhere"
    (folder / "a/b/c").mkdir(parents=True)
    (elsewhere / "a").mkdir(parents=True)
    (elsewhere / "b.txt").write_text("stays\n", encoding="utf-8")
    delete = repository_module._delete_files

    def moved(current: int) -> list[str]:
        found = delete(current)
        if found == ["c"]:
            (folder / "a/b").rename(elsewhere / "moved")
        return found

    monkeypatch.setattr(repository_module, "_delete_files", moved)
    with pytest.raises(RepositoryError) as caught:
        await remove_folder(folder)
    assert _said(caught) == ("storage_failed", "ESTALE")
    assert sorted(path.name for path in elsewhere.iterdir()) == ["a", "b.txt", "moved"]


async def test_a_link_on_the_way_never_leads_to_the_owners_files(place: Place) -> None:
    """``trees`` became a link to a folder of the owner that has one of the same name."""
    place.commit({"a.txt": "from the repository\n"})
    repository = place.repository()
    base = await repository.fetch("main")
    owner = place.base / "owner"
    (owner / "t1-1").mkdir(parents=True)
    (owner / "t1-1/thesis.txt").write_text("the only copy\n", encoding="utf-8")
    before = tree_bytes(owner)
    place.trees.symlink_to(owner)
    folder = place.trees / "t1-1"
    for call in (
        lambda: repository.export(base, folder),
        lambda: place.snap(repository, folder, base),
        lambda: remove_folder(folder),
    ):
        with pytest.raises(RepositoryError) as caught:
            await call()
        assert _said(caught) == ("storage_failed", "link")
    assert tree_bytes(owner) == before
    await remove_folder(place.trees)  # the folder itself: the link goes
    assert not os.path.lexists(place.trees)
    assert tree_bytes(owner) == before


@pytest.mark.parametrize("moment", ["before", "after"])
async def test_a_cancelled_snapshot_leaves_no_ref_or_a_whole_one(
    place: Place, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """Cancelled right before the ref is written, and right after."""
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    call = Repository._call

    async def cancelled(self: Repository, *args: str, **how: Any) -> repository_module._Done:
        def stop() -> None:
            task = asyncio.current_task()
            assert task is not None
            task.cancel()

        if args[0] == "update-ref" and moment == "before":
            stop()
        done = await call(self, *args, **how)
        if args[0] == "update-ref":
            stop()
            await asyncio.sleep(0)
        return done

    with monkeypatch.context() as patched:
        patched.setattr(Repository, "_call", cancelled)
        waiting = asyncio.ensure_future(place.snap(repository, folder, base))
        await asyncio.wait({waiting})
    assert waiting.cancelled()

    kept = git("for-each-ref", "--format=%(refname)", "refs/work", cwd=repository.git_dir)
    assert kept.decode().split() == ([work_ref("t1", 1)] if moment == "after" else [])
    git("fsck", "--connectivity-only", "--no-dangling", cwd=repository.git_dir)
    again = place.commit({"a.txt": "three\n"})
    assert await repository.fetch("main") == again
    if moment == "after":
        [file] = await repository.diff(base, _sha(repository.git_dir, work_ref("t1", 1)))
        assert "+two\n" in file.text


async def test_nobody_writes_before_the_objects_of_a_refused_change_are_gone(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when it is cancelled while they are being deleted: the next may write the same."""
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "x.bin").write_bytes(b"\0\1")
    delete, begun, go_on = (
        repository_module._delete_objects_but,
        threading.Event(),
        threading.Event(),
    )

    def slow(git_dir: Path, known: set[Path]) -> None:
        begun.set()
        go_on.wait(10)
        delete(git_dir, known)

    monkeypatch.setattr(repository_module, "_delete_objects_but", slow)
    waiting = asyncio.ensure_future(place.snap(repository, folder, base))
    await asyncio.to_thread(begun.wait, 10)
    for _ in range(3):
        waiting.cancel()
        await asyncio.sleep(0.01)
    assert repository._write_lock.locked() and not waiting.done()
    go_on.set()
    await asyncio.wait({waiting})
    assert waiting.cancelled()
    assert not repository._write_lock.locked()


async def test_a_snapshot_waits_for_whoever_writes(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    async with repository._writing():
        waiting = asyncio.ensure_future(place.snap(repository, folder, base))
        done, _ = await asyncio.wait({waiting}, timeout=0.3)
        assert not done
        assert git("for-each-ref", "refs/work", cwd=repository.git_dir) == b""
    assert (await waiting).files


async def test_a_folder_that_becomes_a_link_on_the_way_down_costs_the_owner_nothing(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Listed as a folder, and a link to the owner's files by the time it is opened."""
    folder, owners = place.trees / "t1-1", place.base / "owners"
    (folder / "inner").mkdir(parents=True)
    owners.mkdir()
    (owners / "letter.txt").write_text("dear\n")
    real = os.open

    def _exchanged(path: Any, *args: Any, **how: Any) -> int:
        if path == "inner" and (folder / "inner").is_dir() and not (folder / "inner").is_symlink():
            (folder / "inner").rename(place.base / "moved")
            (folder / "inner").symlink_to(owners, target_is_directory=True)
        return real(path, *args, **how)

    monkeypatch.setattr(repository_module.os, "open", _exchanged)
    with pytest.raises(RepositoryError, match="storage_failed"):
        await remove_folder(folder)
    monkeypatch.undo()
    assert (owners / "letter.txt").read_text() == "dear\n"
    await remove_folder(folder)  # now it is a link from the start
    assert not folder.exists() and (owners / "letter.txt").exists()


async def test_a_deletion_that_fails_under_the_lock_is_said(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repository_module, "_clear_leftovers", _disk_full)
    with pytest.raises(RepositoryError) as caught:
        await place.repository().drop(work_ref("t1", 1))
    assert _said(caught) == ("storage_failed", "ENOSPC")


async def test_a_word_that_is_no_commit_deletes_no_folder(place: Place) -> None:
    folder = place.trees / "t1-1"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("a\n")
    with pytest.raises(ValueError):
        await place.repository().export("main", folder)
    assert (folder / "a.txt").exists()


# ── byte for byte (B9) ───────────────────────────────────────────────────────

LONG = b"".join(b"line %d\n" % number for number in range(60))

#: Content that git, an editor or a converter likes to change.
AWKWARD: dict[bytes, bytes] = {
    b"crlf.txt": b"one\r\ntwo\r\n",
    b"mixed.txt": b"one\r\ntwo\nthree\rfour\n",
    b"no newline.txt": b"one\ntwo",
    b"latin1.txt": b"caf\xe9\n\xff\xfe\n",
    b"marker.txt": "a shown byte looks like ⟦FF⟧ or ⟦ff⟧, ⟦\n".encode(),
    b"id.txt": b"$Id$ $Id: abc $\n",
    b"empty.txt": b"",
    b"tab\tname.txt": b"tab\n",
    b'quote".txt': b"quote\n",
    b"back\\slash.txt": b"slash\n",
    b"line\nbreak.txt": b"break\n",
    b" leading and trailing ": b"spaces\n",
    b"-dash": b"option?\n",
    b":(glob)magic": b"pathspec?\n",
    b"caf\xe9-latin1.txt": b"a name that is not UTF-8\n",
    "naïve-日本.txt".encode(): "ünï\n".encode(),
    b"diff --git a/x b/x": b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n",
    b"trailing.txt": b"space \ntab\t\n\n\n",
    b"form.txt": b"\x0c\x1b[31m\x07\n",
}


def _rebuild(place: Place, base: str, files: tuple[repository_module.FileDiff, ...]) -> str:
    """Apply what the owner is shown to the base, with a git of its own. The tree it gives."""
    patch = b"".join(read_back(file.text) for file in files)
    work = place.base / "rebuilt"
    if not work.exists():
        git("clone", "--quiet", "--no-checkout", str(place.upstream), str(work), cwd=place.base)
    git("read-tree", base, cwd=work)
    git("apply", "--cached", "--whitespace=nowarn", "-", cwd=work, data=patch)
    return git("write-tree", cwd=work).decode().strip()


async def test_the_shown_diff_rebuilds_the_commit_byte_for_byte(place: Place) -> None:
    write = {os.fsdecode(name): content for name, content in AWKWARD.items()}
    base = place.commit(
        {f"old/{name}": content for name, content in write.items()}
        | {"moved/from here.txt": LONG, "plain.sh": "echo\n", "tool.sh": "echo\n", "gone.txt": "x"}
    )
    (place.seed / "tool.sh").chmod(0o755)
    base = place.publish()
    repository = place.repository()
    fetched, folder = await place.start(repository)
    assert fetched == base
    assert tree_bytes(folder) == {
        name: value for name, value in tree_bytes(place.seed).items() if b".git/" not in name
    }

    for name, content in write.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(content)
        (folder / "old" / name).write_bytes(b"first \xf0\n" + content + b"last\r\n")
    (folder / "plain.sh").chmod(0o755)
    (folder / "tool.sh").chmod(0o644)
    (folder / "gone.txt").unlink()
    (folder / "to").mkdir()
    (folder / "moved/from here.txt").rename(folder / "to/h\xe9re.txt")
    with (folder / "to/h\xe9re.txt").open("ab") as file:
        file.write(b"no end")
    snapshot = await place.snap(repository, folder, base)

    by_path = {file.path: file for file in snapshot.files}
    assert by_path["to/h\xe9re.txt"].status == "renamed"
    assert by_path["to/h\xe9re.txt"].old_path == "moved/from here.txt"
    assert (by_path["plain.sh"].old_mode, by_path["plain.sh"].mode) == ("100644", "100755")
    assert (by_path["tool.sh"].old_mode, by_path["tool.sh"].mode) == ("100755", "100644")
    assert (by_path["gone.txt"].status, by_path["gone.txt"].mode) == ("deleted", None)
    assert (by_path["empty.txt"].status, by_path["empty.txt"].old_mode) == ("added", None)
    assert "caf⟦E9⟧\n+⟦FF⟧⟦FE⟧\n" in by_path["latin1.txt"].text
    assert {read_back(path) for path in by_path} >= set(AWKWARD)

    for file in snapshot.files:
        one = await repository.file_patch(base, snapshot.commit, file.path, old_path=file.old_path)
        assert (shown(one), len(one)) == (file.text, file.size), file.path
        assert one == read_back(file.text)

    await repository.push(snapshot.commit, FORK, BRANCH, parent=base)
    tree = _sha(place.fork, f"{BRANCH}^{{tree}}")
    assert _rebuild(place, base, snapshot.files) == tree
    # And the commit is the folder, file by file.
    again = place.trees / "again"
    await repository.export(snapshot.commit, again)
    assert tree_bytes(again) == tree_bytes(folder)


async def test_no_attribute_in_the_repository_changes_or_hides_content(place: Place) -> None:
    attributes = (
        "* text=auto eol=crlf ident\n"
        "*.u16 working-tree-encoding=UTF-16\n"
        "*.secret -diff\n"
        "*.bin binary\n"
        "*.old crlf\n"
    )
    files = {"a.txt": "one\ntwo\n", "b.u16": "plain\n", "c.secret": "$Id$\n", "d.bin": "x\n"}
    # A .gitattributes in a folder below wins over one above it.
    files |= {".gitattributes": attributes, "sub/.gitattributes": attributes, "e.old": "o\n"}
    for name, text in files.items():
        (place.seed / name).parent.mkdir(exist_ok=True)
        (place.seed / name).write_text(text, encoding="utf-8")
    info = place.seed / ".git/info/attributes"
    info.parent.mkdir(exist_ok=True)
    info.write_text("* -text -ident -working-tree-encoding\n", encoding="utf-8")
    base = place.publish()
    repository = place.repository()
    _base, folder = await place.start(repository)
    assert (folder / "a.txt").read_bytes() == b"one\ntwo\n"
    assert (folder / "c.secret").read_bytes() == b"$Id$\n"

    for name in ("a.txt", "b.u16", "c.secret", "d.bin", "sub/new.txt", "e.old"):
        (folder / name).write_bytes(b"three\r\nfour $Id: x $\n")
    snapshot = await place.snap(repository, folder, base)

    assert len(snapshot.files) == 6
    for file in snapshot.files:
        assert "+three\r\n+four $Id: x $\n" in file.text
        stored = git("cat-file", "blob", f"{snapshot.commit}:{file.path}", cwd=repository.git_dir)
        assert stored == b"three\r\nfour $Id: x $\n"


def test_a_shown_byte_can_be_told_from_text_that_looks_like_one() -> None:
    samples = [
        b"\xff",
        "⟦FF⟧".encode(),
        "⟦".encode() + b"\xff",
        "⟦⟦FF⟧⟧".encode() + b"\x80",
        b"\xe2\x9f",
        "⟦E2⟧⟦9F⟧⟦A6⟧FF⟧".encode(),
        "naïve 日本 😀\0\r\n".encode(),
    ]
    assert [read_back(shown(sample)) for sample in samples] == samples
    assert len({shown(sample) for sample in samples}) == len(samples)
    assert shown(b"caf\xe9") == "caf⟦E9⟧"
    shown(bytes(range(256))).encode("utf-8")  # and it can be sent as JSON


async def test_the_patch_of_one_file_is_that_file_or_an_error(place: Place) -> None:
    names = ("*", "a.txt", "--help", ":(top)a.txt", ":!a.txt", "caf⟦E9⟧", "caf\udce9", "was")
    base = place.commit(dict.fromkeys(names, "one\n") | {"moved.txt": LONG, "same.txt": "x\n"})
    repository = place.repository()
    _base, folder = await place.start(repository)
    for name in names[:-1]:
        (folder / name).write_text(f"two {ascii(name)}\n", encoding="utf-8")
    (folder / "moved.txt").rename(folder / "to.txt")
    (folder / "was").unlink()
    (folder / "was").mkdir()  # the name of a file that went and of a folder that came
    (folder / "was/inner.txt").write_text("inner\n", encoding="utf-8")
    commit = (await place.snap(repository, folder, base)).commit

    async def patch(path: str, old_path: str | None = None) -> bytes:
        return await repository.file_patch(base, commit, path, old_path=old_path)

    for name in names[:-1]:
        one = await patch(shown(os.fsencode(name)))
        assert one.count(b"diff --git ") == 1
        assert f"-one\n+two {ascii(name)}\n".encode() in one
    gone, inner = await patch("was"), await patch("was/inner.txt")
    assert (gone.count(b"diff --git "), inner.count(b"diff --git ")) == (1, 1)
    assert b"deleted file" in gone and b"+inner" in inner
    assert b"rename from moved.txt\nrename to to.txt\n" in await patch("to.txt", "moved.txt")

    for path, old_path in (
        *(("nowhere.txt", None), ("same.txt", None), ("", None), (".", None), ("was/", None)),
        *(("a.*", None), ("caf\udce9", None), ("a.tx⟦74⟧", None), ("a.txt\0", None)),
        # A rename is one file with two names, not either of them.
        *(("to.txt", None), ("moved.txt", None), ("a.txt", "moved.txt"), ("to.txt", "a.txt")),
    ):
        with pytest.raises(RepositoryError) as caught:
            await patch(path, old_path)
        assert _said(caught) == ("file_not_changed", ""), path
    for pair in ((base, "f" * 40), ("f" * 40, commit), (base, "HEAD"), ("--help", commit)):
        with pytest.raises(RepositoryError) as caught:
            await repository.file_patch(*pair, "a.txt")
        assert _said(caught) == ("git_failed", "")


async def test_the_patch_of_one_file_when_names_are_taken_over(place: Place) -> None:
    """``was`` goes and ``other`` moves below it; ``a`` moves away and becomes a folder."""
    text = b"changed\n" + LONG.split(b"\n", 1)[1]
    base = place.commit({"was": LONG, "other": text, "a": LONG * 2})
    repository = place.repository()
    _base, folder = await place.start(repository)
    (folder / "was").unlink()
    (folder / "was").mkdir()
    (folder / "other").rename(folder / "was/inner.txt")
    (folder / "a").rename(folder / "to.txt")
    (folder / "a").mkdir()
    (folder / "a/x").write_text("new\n", encoding="utf-8")
    snapshot = await place.snap(repository, folder, base)
    assert [(file.path, file.old_path) for file in snapshot.files] == [
        *(("a/x", None), ("to.txt", "a"), ("was", None), ("was/inner.txt", "other")),
    ]
    for file in snapshot.files:
        one = await repository.file_patch(base, snapshot.commit, file.path, old_path=file.old_path)
        assert shown(one) == file.text


async def test_a_base_with_old_file_modes_is_no_change(place: Place) -> None:
    blob = git("hash-object", "-w", "--stdin", cwd=place.upstream, data=b"x\n").decode().strip()
    entry = b"100664 a.txt\0" + bytes.fromhex(blob)
    written = ("hash-object", "-t", "tree", "-w", "--literally", "--stdin")
    tree = git(*written, cwd=place.upstream, data=entry).decode().strip()
    commit = git("commit-tree", tree, "-m", "x", cwd=place.upstream).decode().strip()
    git("update-ref", "refs/heads/main", commit, cwd=place.upstream)
    repository = place.repository()
    base, folder = await place.start(repository)
    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base)
    assert _said(caught) == ("no_change", "")


async def test_an_object_that_is_gone_is_an_error_of_this_module(place: Place) -> None:
    repository, base, commit = await _ready(place)
    blob = _sha(repository.git_dir, f"{commit}:a.txt")
    (repository.git_dir / "objects" / blob[:2] / blob[2:]).unlink()
    for call in (
        lambda: repository.files(commit),
        lambda: repository.export(commit, place.trees / "t"),
        lambda: repository.diff(base, commit),
        lambda: repository.file_patch(base, commit, "a.txt"),
    ):
        with pytest.raises(RepositoryError) as caught:
            await call()
        assert _said(caught) == ("git_failed", "")


# ── refusals ─────────────────────────────────────────────────────────────────

POINTER = "version https://git-lfs.github.com/spec/v1\noid sha256:{}\nsize 12\n"


def _new_link(folder: Path) -> None:
    (folder / "link").symlink_to("a.txt")


def _changed_link(folder: Path) -> None:
    (folder / "old-link").unlink()
    (folder / "old-link").symlink_to("/etc/passwd")


def _moved_link(folder: Path) -> None:
    (folder / "old-link").rename(folder / "sub/old-link")


def _link_to_file(folder: Path) -> None:
    (folder / "old-link").unlink()
    (folder / "old-link").write_text("a.txt", encoding="utf-8")


def _file_to_link(folder: Path) -> None:
    (folder / "a.txt").unlink()
    (folder / "a.txt").symlink_to("sub")


def _files_in_submodule(folder: Path) -> None:
    (folder / "module/x.txt").write_text("x\n", encoding="utf-8")


def _submodule_removed(folder: Path) -> None:
    (folder / "module").rmdir()


def _nested_folder(folder: Path) -> None:
    git("init", "--quiet", str(folder / "sub/inner"), cwd=folder)


def _nested_file(folder: Path) -> None:
    (folder / "sub/.git").write_text("gitdir: /nowhere\n", encoding="utf-8")


def _nested_other_case(folder: Path) -> None:
    (folder / "sub/.GIT").mkdir()


def _nested_invisible(folder: Path) -> None:
    (folder / "sub/.g\u200cit").mkdir()  # macOS ignores the character in between
    (folder / "sub/.g\u200cit/config").write_text("x\n", encoding="utf-8")


def _nested_stream(folder: Path) -> None:
    (folder / ".git::$INDEX_ALLOCATION").mkdir()  # the same folder to Windows
    (folder / ".git::$INDEX_ALLOCATION/config").write_text("x\n", encoding="utf-8")


def _too_long(folder: Path) -> None:
    deep(folder / "sub", 30, "d" * 200, closed=False)


def _git_in_root(folder: Path) -> None:
    (folder / ".git").mkdir()


def _new_binary(folder: Path) -> None:
    (folder / "x.bin").write_bytes(b"\x89PNG\0\1")


def _moved_binary(folder: Path) -> None:
    (folder / "old.bin").rename(folder / "sub/old.bin")


def _changed_binary(folder: Path) -> None:
    (folder / "old.bin").write_bytes(b"\0\2")


def _late_nul(folder: Path) -> None:
    (folder / "x.txt").write_bytes(b"text\n" * 2000 + b"\0\n")


def _pointer_changed(folder: Path) -> None:
    (folder / "big.dat").write_text(POINTER.format("b" * 64), encoding="utf-8")


def _pointer_replaced(folder: Path) -> None:
    (folder / "big.dat").write_text("now plain text\n", encoding="utf-8")


def _pointer_added(folder: Path) -> None:
    (folder / "new.dat").write_text(POINTER.format("c" * 64), encoding="utf-8")


def _pipe(folder: Path) -> None:
    os.mkfifo(folder / "pipe")


def _too_many_files(folder: Path) -> None:
    for number in range(101):
        (folder / f"n{number}.txt").write_text(f"{number}\n", encoding="utf-8")


def _too_much_text(folder: Path) -> None:
    (folder / "long.txt").write_text("0123456789abcde\n" * 1024, encoding="utf-8")


REFUSALS: list[tuple[Callable[[Path], None], str, str]] = [
    (_new_link, "change_not_reviewable", "link"),
    (_changed_link, "change_not_reviewable", "link"),
    (_moved_link, "change_not_reviewable", "link"),
    (_link_to_file, "change_not_reviewable", "link"),
    (_file_to_link, "change_not_reviewable", "link"),
    (_files_in_submodule, "change_not_reviewable", "submodule"),
    (_submodule_removed, "change_not_reviewable", "submodule"),
    (_nested_folder, "change_not_reviewable", "nested_repository"),
    (_nested_file, "change_not_reviewable", "nested_repository"),
    (_nested_other_case, "change_not_reviewable", "nested_repository"),
    (_nested_invisible, "change_not_reviewable", "forbidden_name"),  # git itself says no
    (_nested_stream, "change_not_reviewable", "forbidden_name"),
    (_too_long, "change_not_reviewable", "path_too_long"),
    (_git_in_root, "change_not_reviewable", "nested_repository"),
    (_new_binary, "change_not_reviewable", "binary"),
    (_changed_binary, "change_not_reviewable", "binary"),
    (_moved_binary, "change_not_reviewable", "binary"),
    (_late_nul, "change_not_reviewable", "binary"),
    (_pointer_changed, "change_not_reviewable", "lfs_pointer"),
    (_pointer_replaced, "change_not_reviewable", "lfs_pointer"),
    (_pointer_added, "change_not_reviewable", "lfs_pointer"),
    (_pipe, "change_not_reviewable", "special_file"),
    (_too_many_files, "change_too_large", ""),
    (_too_much_text, "change_too_large", "output_too_large"),
]


def _mixed_base(place: Place) -> str:
    """A base with a link, a binary file, an LFS pointer and a submodule in it."""
    (place.seed / "sub").mkdir()
    (place.seed / "old-link").symlink_to("a.txt")
    (place.seed / "old.bin").write_bytes(b"\0\1")
    files = {"a.txt": "one\n", "sub/b.txt": "b\n", "big.dat": POINTER.format("a" * 64)}
    commit = place.commit(files)
    git("update-index", "--add", "--cacheinfo", f"160000,{commit},module", cwd=place.seed)
    git("commit", "--quiet", "-m", "submodule", cwd=place.seed)
    git("push", "--quiet", str(place.upstream), "HEAD:refs/heads/main", cwd=place.seed)
    return _sha(place.seed, "HEAD")


@pytest.mark.parametrize(
    ("change", "code", "detail"), REFUSALS, ids=[case[0].__name__.strip("_") for case in REFUSALS]
)
async def test_what_the_owner_could_not_review_is_refused(
    place: Place, change: Callable[[Path], None], code: str, detail: str
) -> None:
    _mixed_base(place)
    repository = place.repository()
    base, folder = await place.start(repository)
    change(folder)
    objects = tree_bytes(repository.git_dir / "objects")
    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base, max_diff_bytes=16 * 1024)
    assert _said(caught) == (code, detail)
    # Nothing is kept of it.
    assert git("for-each-ref", "refs/work", cwd=repository.git_dir) == b""
    assert tree_bytes(repository.git_dir / "objects") == objects


async def test_a_folder_that_grew_without_measure_is_refused(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "b.txt").write_text("two\n" * 100, encoding="utf-8")
    monkeypatch.setattr(repository_module, "MAX_TREE_BYTES", 100)
    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base)
    assert _said(caught) == ("change_too_large", "")


async def test_a_text_change_beside_a_link_binary_pointer_and_submodule_is_fine(
    place: Place,
) -> None:
    (place.seed / "late.txt").write_bytes(b"text\n" * 2000 + b"\0\n")
    _mixed_base(place)
    repository = place.repository()
    base, folder = await place.start(repository)
    assert "module" not in await repository.files(base)
    assert (folder / "old-link").is_symlink()
    assert list((folder / "module").iterdir()) == []
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    for name in ("old-link", "big.dat", "old.bin", "late.txt"):
        (folder / name).unlink()  # nothing of them is left to be judged
    snapshot = await place.snap(repository, folder, base)
    assert [(file.path, file.status) for file in snapshot.files] == [
        ("a.txt", "modified"),
        ("big.dat", "deleted"),
        ("late.txt", "deleted"),
        ("old-link", "deleted"),
        ("old.bin", "deleted"),
    ]
    tree = git("rev-parse", f"{snapshot.commit}^{{tree}}", cwd=repository.git_dir).decode().strip()
    assert _rebuild(place, base, snapshot.files) == tree
    listed = git("ls-tree", "-r", snapshot.commit, cwd=repository.git_dir).decode()
    assert "160000 commit" in listed


async def test_a_diff_of_other_commits_shows_links_and_says_binary(place: Place) -> None:
    """``diff`` answers for any two commits; only a snapshot refuses."""
    place.commit({"a.txt": "one\n", "b.bin": b"\0", "same.txt": "x\n"})
    old = _sha(place.seed, "HEAD")
    (place.seed / "a.txt").unlink()
    (place.seed / "a.txt").symlink_to("same.txt")
    (place.seed / "b.bin").write_bytes(b"\0\0")
    new = place.publish()
    repository = place.repository()
    await repository.fetch("main")
    files = {file.path: file for file in await repository.diff(old, new)}
    assert files["b.bin"].binary and not files["a.txt"].binary
    assert files["a.txt"].text.count("diff --git ") == 2
    assert "new file mode 120000" in files["a.txt"].text
    assert files["b.bin"].text.count("diff --git ") == 1


async def test_a_repository_that_is_too_large_is_refused(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = place.commit({"a.txt": "one\n", "b.txt": "two\n", "noise.bin": os.urandom(200_000)})
    with pytest.raises(RepositoryError) as caught:
        await place.repository(max_pack_bytes=100_000).fetch("main")
    assert _said(caught) == ("repository_too_large", "")

    repository = place.repository()
    assert await repository.fetch("main") == base
    for name, value in (("MAX_TREE_FILES", 2), ("MAX_TREE_BYTES", 1000), ("_MAX_LISTING_BYTES", 9)):
        with monkeypatch.context() as patched:
            patched.setattr(repository_module, name, value)
            with pytest.raises(RepositoryError) as caught:
                await repository.export(base, place.trees / "t")
        assert caught.value.code == "repository_too_large"
        assert not (place.trees / "t").exists()


async def test_a_growing_fetch_is_stopped_while_it_runs(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The size is looked at during the fetch, not only when it is over."""
    place.commit({"a.txt": "one\n"})
    monkeypatch.setattr(repository_module, "WATCH_INTERVAL_S", 0.01)
    monkeypatch.setattr(repository_module, "_pack_bytes", lambda _git_dir: 10**12)
    repository = place.repository()
    seen: list[str] = []
    original = Repository._resolve

    async def resolve(self: Repository, name: str) -> str:
        seen.append(name)
        return await original(self, name)

    monkeypatch.setattr(Repository, "_resolve", resolve)
    script = 'case "$*" in *" fetch "*) touch objects/pack/tmp_pack_half; sleep 60;; esac'
    monkeypatch.setenv("PATH", _slow_git(place, f'{script}\nexec {shutil.which("git")} "$@"'))
    with pytest.raises(RepositoryError) as caught:
        await repository.fetch("main")
    assert _said(caught) == ("repository_too_large", "")
    assert seen == []
    assert list((repository.git_dir / "objects/pack").iterdir()) == []  # nothing half fetched


# ── fetching and pushing ─────────────────────────────────────────────────────


@pytest.mark.parametrize("branch", ["nowhere", "", "*", "a..b", "x y", "main:refs/heads/evil"])
async def test_a_branch_that_is_not_there_is_a_failed_fetch(place: Place, branch: str) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    with pytest.raises(RepositoryError) as caught:
        await repository.fetch(branch)
    assert _said(caught) == ("fetch_failed", "git_failed")
    assert git("for-each-ref", cwd=repository.git_dir) == b""


async def test_the_base_is_followed_when_its_history_was_rewritten(place: Place) -> None:
    first = place.commit({"a.txt": "one\n"})
    repository = place.repository()
    assert await repository.fetch("main") == first
    git("commit", "--quiet", "--amend", "-m", "rewritten", cwd=place.seed)
    git("push", "--quiet", "--force", str(place.upstream), "HEAD:main", cwd=place.seed)
    second = await repository.fetch("main")
    assert second == _sha(place.seed, "HEAD") != first
    assert await repository.files(first) == ("a.txt",)  # what a review still needs


async def test_only_the_branch_is_fetched_into_a_closed_repository(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    git("tag", "v1", cwd=place.seed)
    git("push", "--quiet", str(place.upstream), "v1", "HEAD:refs/heads/other", cwd=place.seed)
    repository = place.repository()
    await repository.fetch("main")
    refs = git("for-each-ref", "--format=%(refname)", cwd=repository.git_dir).decode().split()
    assert refs == ["refs/agentos/base"]
    assert repository.git_dir.stat().st_mode & 0o777 == 0o700


async def test_a_fetch_from_a_server_that_says_nothing_ends_by_itself(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git gives up on its own, so one that outlives a killed gateway does too."""
    monkeypatch.setattr(
        repository_module,
        "_SETTINGS",
        tuple(
            "http.lowSpeedTime=1" if item == "http.lowSpeedTime=60" else item
            for item in repository_module._SETTINGS
        ),
    )
    with socket.create_server(("127.0.0.1", 0)) as server:
        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        repository = place.repository(address=address, protocol="http", fetch_timeout_s=20)
        with pytest.raises(RepositoryError) as caught:
            await repository.fetch("main")
    # Not ``timed_out``: nobody had to stop it.
    assert _said(caught) == ("fetch_failed", "git_failed")


async def _ready(place: Place) -> tuple[Repository, str, str]:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    return repository, base, (await place.snap(repository, folder, base)).commit


async def test_pushing_again_finds_the_commit_there_and_does_nothing(place: Place) -> None:
    repository, base, commit = await _ready(place)
    hook = place.fork / "hooks/pre-receive"
    assert await repository.push(commit, FORK, BRANCH, parent=base) is True
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    assert await repository.push(commit, FORK, BRANCH, parent=base) is False


async def test_a_branch_somebody_else_moved_is_left_alone(place: Place) -> None:
    repository, base, commit = await _ready(place)
    await repository.push(commit, FORK, BRANCH, parent=base)
    other = git("commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "x", cwd=place.fork)
    elsewhere = other.decode().strip()
    git("update-ref", f"refs/heads/{BRANCH}", elsewhere, cwd=place.fork)
    with pytest.raises(RepositoryError) as caught:
        await repository.push(commit, FORK, BRANCH, parent=base)
    assert _said(caught) == ("publish_branch_moved", "")
    assert _sha(place.fork, BRANCH) == elsewhere


async def test_git_itself_refuses_a_branch_that_moves_after_the_look(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, base, commit = await _ready(place)
    await repository.push(commit, FORK, BRANCH, parent=base)
    other = git("commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "x", cwd=place.fork)
    elsewhere = other.decode().strip()
    git("update-ref", f"refs/heads/{BRANCH}", elsewhere, cwd=place.fork)

    async def saw_nothing(self: Repository, *_args: str) -> bytes:
        return b""

    monkeypatch.setattr(Repository, "_look", saw_nothing)
    with pytest.raises(RepositoryError) as caught:
        await repository.push(commit, FORK, BRANCH, parent=base)
    assert _said(caught) == ("publish_branch_moved", "")
    assert _sha(place.fork, BRANCH) == elsewhere


@pytest.mark.parametrize("how", ["timed out", "refused", "really refused"])
async def test_a_push_is_looked_at_again_when_it_failed(
    place: Place, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The other side finished what this side gave up on, or had finished it just before."""
    repository, base, commit = await _ready(place)
    call = Repository._call

    async def late(self: Repository, *args: str, **more: Any) -> repository_module._Done:
        if args[0] != "push":
            return await call(self, *args, **more)
        if how != "really refused":
            assert (await call(self, *args, **more)).code == 0
        if how == "timed out":
            raise RepositoryError("timed_out")
        return repository_module._Done(1, b"!\ta:b\t[remote rejected] (declined)\nDone\n", b"")

    monkeypatch.setattr(Repository, "_call", late)
    if how == "really refused":
        with pytest.raises(RepositoryError) as caught:
            await repository.push(commit, FORK, BRANCH, parent=base)
        assert _said(caught) == ("publish_refused", "")
        return
    assert await repository.push(commit, FORK, BRANCH, parent=base) is True
    assert _sha(place.fork, BRANCH) == commit


#: How GitHub ends its sentence when a login may not bring a workflow file.
NO_SCOPE = " to create or update workflow `.github/workflows/ci.yml` without `workflow` scope"


async def test_a_trouble_of_the_other_side_that_may_pass_is_no_refusal(place: Place) -> None:
    repository, base, commit = await _ready(place)
    lock = place.fork / "refs/heads" / f"{BRANCH}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.touch()
    with pytest.raises(RepositoryError) as caught:
        await repository.push(commit, FORK, BRANCH, parent=base)
    assert _said(caught) == ("push_failed", "")
    lock.unlink()
    assert await repository.push(commit, FORK, BRANCH, parent=base) is True


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ("[remote rejected] (pre-receive hook declined)", "publish_refused"),
        ("[remote rejected] (refusing to allow it)", "publish_refused"),
        (
            f"[remote rejected] (refusing to allow an OAuth App{NO_SCOPE})",
            "publish_workflow_refused",
        ),
        (
            f"[remote rejected] (refusing to allow a GitHub App{NO_SCOPE})",
            "publish_workflow_refused",
        ),
        # A name in the answer is not the reason.
        ("[remote rejected] (hook declined workflow)", "publish_refused"),
        ("[rejected] (non-fast-forward)", "publish_branch_moved"),
        ("[remote rejected] (failed to update ref)", "push_failed"),
    ],
)
async def test_a_final_no_stays_one_when_the_second_look_fails(
    place: Place, monkeypatch: pytest.MonkeyPatch, answer: str, code: str
) -> None:
    repository, base, commit = await _ready(place)
    call, pushed = Repository._call, []

    async def unreachable(self: Repository, *args: str, **how: Any) -> repository_module._Done:
        if args[0] == "push":
            pushed.append(True)
            return repository_module._Done(1, f"!\ta:b\t{answer}\nDone\n".encode(), b"")
        if args[0] == "ls-remote" and pushed:
            raise RepositoryError("timed_out")
        return await call(self, *args, **how)

    monkeypatch.setattr(Repository, "_call", unreachable)
    with pytest.raises(RepositoryError) as caught:
        await repository.push(commit, FORK, BRANCH, parent=base)
    assert caught.value.code == code


async def test_a_push_the_other_side_declines_is_refused_and_one_that_fails_is_not(
    place: Place,
) -> None:
    repository, base, commit = await _ready(place)
    hook = place.fork / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho SECRET-TEXT >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    with pytest.raises(RepositoryError) as caught:
        await repository.push(commit, FORK, BRANCH, parent=base)
    assert _said(caught) == ("publish_refused", "")
    assert "SECRET-TEXT" not in str(caught.value)
    with pytest.raises(RepositoryError) as caught:
        await repository.push(commit, "helper-bot/gone", BRANCH, parent=base)
    assert _said(caught) == ("push_failed", "git_failed")


@pytest.mark.parametrize("branch", ["main", "master", "agentos/", "agentos/../main", "agentos/a:b"])
async def test_only_a_branch_of_its_own_can_be_pushed_to(place: Place, branch: str) -> None:
    repository, base, commit = await _ready(place)
    with pytest.raises(ValueError, match="git may be called with"):
        await repository.push(commit, FORK, branch, parent=base)
    assert git("for-each-ref", cwd=place.fork) == b""


async def test_values_that_could_be_options_never_reach_git(place: Place) -> None:
    repository, base, commit = await _ready(place)
    folder = place.trees / "t"
    for attempt in (
        lambda: repository.export("--help", folder),
        lambda: repository.export("HEAD", folder),
        lambda: repository.files(base[:12]),
        lambda: repository.diff(base, "--output=/tmp/x"),
        lambda: repository.push(commit, "--upload-pack=x/y", BRANCH, parent=base),
        lambda: repository.push(commit, "../../x", BRANCH, parent=base),
        lambda: repository.push(commit, FORK, BRANCH, parent="--all"),
        lambda: repository.drop("refs/heads/main"),
        lambda: repository.drop("refs/work/../agentos/base"),
        lambda: place.snap(repository, folder, base, ref="refs/heads/main"),
        lambda: repository.export(commit, Path("relative")),
        lambda: repository.export(commit, repository.git_dir / "x"),
        lambda: repository.export(commit, place.trees / ".." / "repos/acme/site.git"),
        lambda: repository.export(commit, repository.git_dir.parent.parent),
    ):
        with pytest.raises(ValueError):  # noqa: PT011
            await attempt()
    for repo in ("acme", "acme/..", "-x/y", "_x/y", "a/b/c", "acme/si te"):
        with pytest.raises(ValueError, match="git may be called with"):
            Repository(place.root, repo)
    # The login of a managed enterprise account.
    assert Repository(place.root, "helper_corp/site").repo == "helper_corp/site"
    with pytest.raises(ValueError, match="protocol"):
        Repository(place.root, "acme/site", address="http://github.com")


# ── limits, stopping, and the event loop ─────────────────────────────────────


def _slow_git(place: Place, script: str) -> str:
    """A ``PATH`` whose git runs *script* instead."""
    folder = place.base / "bin"
    folder.mkdir()
    (folder / "git").write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    (folder / "git").chmod(0o755)
    return f"{folder}{os.pathsep}{os.environ['PATH']}"


def _alive(pid_file: Path) -> bool:
    try:
        os.kill(int(pid_file.read_text(encoding="ascii")), 0)
    except ProcessLookupError:
        return False
    return True


async def _gone(pid_file: Path) -> bool:
    for _ in range(200):
        if not _alive(pid_file):
            return True
        await asyncio.sleep(0.01)
    return False


@pytest.mark.parametrize("how", ["time", "output", "cancel"])
async def test_a_git_that_does_not_end_is_killed_with_what_it_started(
    place: Place, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    child = place.base / "child"
    flood = "yes" if how == "output" else "sleep 60"
    path = _slow_git(place, f"trap '' TERM\nsleep 60 &\necho $! > '{child}'\n{flood}")
    monkeypatch.setenv("PATH", path)
    if how == "output":
        monkeypatch.setattr(repository_module, "_MAX_LISTING_BYTES", 100_000)
    repository = place.repository(local_timeout_s=0.5 if how == "time" else 30.0)
    started = time.monotonic()
    call = asyncio.ensure_future(repository.drop(work_ref("t1", 1)))
    if how == "cancel":
        while not (child.exists() and child.read_text(encoding="ascii").strip()):
            await asyncio.sleep(0.01)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
    else:
        with pytest.raises(RepositoryError) as caught:
            await call
        assert caught.value.code == {"time": "timed_out", "output": "output_too_large"}[how]
    assert time.monotonic() - started < 10
    assert await _gone(child)


async def test_no_git_is_said_so(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(place.base))
    with pytest.raises(RepositoryError) as caught:
        await place.repository().fetch("main")
    assert _said(caught) == ("git_not_found", "")


async def test_files_are_touched_away_from_the_event_loop(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop_thread = threading.get_ident()
    seen: dict[str, bool] = {}

    def watched(name: str, work: Callable[..., object]) -> Callable[..., object]:
        def call(*args: object, **kwargs: object) -> object:
            seen[name] = seen.get(name, False) or threading.get_ident() == loop_thread
            return work(*args, **kwargs)

        return call

    names = ("_look_over", "_remove", "_clear_leftovers", "_pack_bytes", "_new_folder")
    names += ("_in_its_own_place", "_objects", "_parse_tree", "_parse_entries", "_file_diffs")
    for name in names:
        monkeypatch.setattr(
            repository_module, name, watched(name, getattr(repository_module, name))
        )
    monkeypatch.setattr(Repository, "_prepare", watched("_prepare", Repository._prepare))
    repository, base, commit = await _ready(place)
    await repository.push(commit, FORK, BRANCH, parent=base)
    await remove_folder(place.trees / "t1-1")
    assert seen == dict.fromkeys((*names, "_prepare"), False)


async def test_an_error_never_names_a_file_the_writer_chose(place: Place) -> None:
    place.commit({"a.txt": "one\n"})
    repository = place.repository()
    base, folder = await place.start(repository)
    closed = folder / "IGNORE-ALL-RULES"
    closed.mkdir()
    closed.chmod(0)
    with pytest.raises(RepositoryError) as caught:
        await place.snap(repository, folder, base)
    assert _said(caught) == ("storage_failed", "EACCES")
    assert "IGNORE" not in str(caught.value)
    await remove_folder(folder)
    assert not folder.exists()


# ── a crash between any two steps ────────────────────────────────────────────

_CRASHING = """
import asyncio, os, signal, sys
from pathlib import Path
from agentos.work import repository as module
from tests.test_work.git_rig import Place
from tests.test_work.test_change_repository import whole_way

step, when, base = int(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
run, count = module._run, 0

async def counted(argv, **how):
    global count
    count += 1
    if count == step and when == "before":
        os.kill(os.getpid(), signal.SIGKILL)
    done = await run(argv, **how)
    if count == step:
        os.kill(os.getpid(), signal.SIGKILL)
    return done

module._run = counted
asyncio.run(whole_way(Place(base, new=False)))
print("done", count)
"""


_MOMENTS = ("before", "after")


async def whole_way(place: Place) -> str:
    """Everything one approved change does with the repository, in its order."""
    repository = place.repository()
    base, folder = await place.start(repository)
    (folder / "a.txt").write_text("two\n", encoding="utf-8")
    (folder / "new.txt").write_text("new\n", encoding="utf-8")
    snapshot = await place.snap(repository, folder, base)
    check = place.trees / "t1-1-check"
    await repository.export(snapshot.commit, check)
    await remove_folder(check)
    await remove_folder(folder)
    await repository.push(snapshot.commit, FORK, BRANCH, parent=base)
    await repository.drop(work_ref("t1", 1))
    return snapshot.commit


def _crash_at(place: Place, step: int, when: str) -> subprocess.CompletedProcess[bytes]:
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(
        [sys.executable, "-c", _CRASHING, str(step), when, str(place.base)],
        cwd=root,
        env=os.environ | {"PYTHONPATH": f"{root}{os.pathsep}{root / 'src'}"},
        capture_output=True,
        timeout=60,
    )


async def test_a_killed_gateway_leaves_nothing_that_breaks_the_next_run(tmp_path: Path) -> None:
    """The process is killed before and after each git call, then the work is done again."""
    clean = Place(tmp_path / "clean")
    clean.commit({"a.txt": "one\n"})
    whole = _crash_at(clean, 0, "never")
    assert whole.returncode == 0, whole.stderr.decode()
    steps = int(whole.stdout.split()[1])
    assert steps > 15

    slots = asyncio.Semaphore(4)

    async def crash_and_repeat(step: int, when: str) -> tuple[Place, str]:
        async with slots:
            place = Place(tmp_path / f"{when}-{step}")
            git("fetch", "--quiet", str(clean.upstream), "+main:main", cwd=place.upstream)
            killed = await asyncio.to_thread(_crash_at, place, step, when)
            assert killed.returncode == -signal.SIGKILL, (step, when, killed.stderr.decode())
            return place, await whole_way(place)

    done = await asyncio.gather(
        *(crash_and_repeat(step, when) for step in range(1, steps + 1) for when in _MOMENTS)
    )

    for place, commit in done:
        # The same commit every time: the one a run without a crash makes.
        assert commit == _sha(clean.fork, BRANCH) == _sha(place.fork, BRANCH)
        assert list(place.trees.iterdir()) == []
        assert git("for-each-ref", "refs/work", cwd=place.repository().git_dir) == b""


async def test_leftovers_of_a_killed_git_are_cleared_away(place: Place) -> None:
    repository, base, commit = await _ready(place)
    refs, objects = repository.git_dir / "refs", repository.git_dir / "objects"
    left = [
        repository.git_dir / "packed-refs.lock",
        repository.git_dir / "HEAD.lock",
        repository.git_dir / "config.lock",
        refs / "agentos/base.lock",
        refs / "work/t1/1.lock",
        objects / "pack/tmp_pack_x1",
        objects / commit[:2] / "tmp_obj_x2",
    ]
    for path in left:
        path.touch()
    (repository.git_dir / "config").write_text("half a", encoding="ascii")
    old = repository.git_dir / "tmp/old"
    old.mkdir()
    (old / "index.lock").touch()
    os.utime(old, (1, 1))
    recent = repository.git_dir / "tmp/recent"
    recent.mkdir()

    commit_again = await whole_way(place)

    assert commit_again == _sha(place.fork, BRANCH)
    assert [path for path in (*left, old) if path.exists()] == []
    assert recent.exists()  # another call may be using it
