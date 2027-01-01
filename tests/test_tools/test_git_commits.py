"""A confined commit works in a copy of the index, which is git's own lock.

So nobody else changes the index meanwhile, what is checked is what is recorded,
and whatever goes wrong, the index is as it was. The owner works in the same
repository, in a terminal or an editor, and loses nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agentos.tools import confined_git
from agentos.tools.builtin import git as git_tools
from tests.test_tools import test_git_confinement as shared
from tests.test_tools.test_git_confinement import _caller, _git, _repo, posix_programs
from tests.test_tools.test_git_repository_places import since_2_45

_host, ws = shared._host, shared.ws


@pytest.fixture
def busy(tmp_path: Path) -> Path:
    """A filter of the owner's that runs for a minute; the file has its process id by then."""
    started = tmp_path / "started"
    script = tmp_path / "busy.sh"
    script.write_text(
        f'#!/bin/sh\necho $$ > "{started}.new"\nmv "{started}.new" "{started}"\nexec sleep 60\n'
    )
    script.chmod(0o755)
    _git(tmp_path, "config", "--global", "filter.busy.clean", str(script))
    return started


def _slow_to_add(repo: Path) -> None:
    (repo / ".gitattributes").write_text("*.slow filter=busy\n", encoding="utf-8")
    _git(repo, "add", ".gitattributes")
    _git(repo, "commit", "-qm", "attributes")
    (repo / "b.slow").write_text("b\n", encoding="utf-8")


def _state(repo: Path) -> tuple[bytes, int, int, list[str]]:
    """The index with its time and mode, and what else is there by that name."""
    index = repo / ".git" / "index"
    about = index.stat()
    names = sorted(path.name for path in (repo / ".git").glob("index*"))
    return index.read_bytes(), about.st_mtime_ns, about.st_mode, names


async def _until(path: Path) -> None:
    while not path.exists():
        await asyncio.sleep(0.01)


def _runs(process: int) -> bool:
    said = subprocess.run(["ps", "-o", "stat=", "-p", str(process)], capture_output=True, text=True)
    return said.stdout.strip()[:1] not in {"", "Z"}  # one that nobody has waited for yet has ended


# ── Beside other gits ───────────────────────────────────────────────────────


async def _killed(proc: asyncio.subprocess.Process) -> None:
    os.killpg(proc.pid, signal.SIGKILL)
    await proc.wait()


@posix_programs
@pytest.mark.parametrize("at_once", [False, True])
async def test_a_commit_that_is_given_up_leaves_nothing(
    ws: Path, busy: Path, at_once: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git and what it started have ended by then, so nothing is written later.

    Not even what git cleans up itself, unless it is ended *at_once*.
    """
    if at_once:
        monkeypatch.setattr(git_tools, "_stop", _killed)
    repo = _repo(ws / "repo")
    _slow_to_add(repo)
    (repo / "a.txt").write_text("staged\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    before = _state(repo)
    call = _caller(ws, confined=True)

    commit = asyncio.create_task(call("git_commit", workdir="repo"))
    await _until(busy)
    commit.cancel()
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(20):  # and not when the filter's minute is over
            await commit
    assert not _runs(int(busy.read_text()))
    assert _state(repo) == before
    assert not (await call("git_commit", workdir="repo", files=["a.txt"])).is_error


@posix_programs
async def test_other_gits_wait_their_turn(
    ws: Path, busy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By git's own rule for the owner, and with a reason for another confined turn."""
    repo = _repo(ws / "repo")
    _slow_to_add(repo)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    before = _state(repo)
    monkeypatch.setattr(git_tools, "_LOCK_SECONDS", 0.2)
    first = asyncio.create_task(_caller(ws, confined=True)("git_commit", workdir="repo"))
    await _until(busy)

    for command in (("add", "a.txt"), ("commit", "-qam", "the owner's")):
        done = subprocess.run(["git", *command], cwd=repo, capture_output=True, text=True)
        assert "index.lock" in done.stderr and done.returncode
    call = _caller(ws, confined=True)
    refused = await call("git_commit", workdir="repo", files=["a.txt"])
    assert "another git is using the index of this repository" in refused.content
    # Who only reads sees the index as it was.
    assert " M a.txt" in (await call("git_status", workdir="repo")).content
    assert _state(repo)[:3] == before[:3]

    first.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await first
    assert _state(repo) == before
    _git(repo, "commit", "-qam", "the owner's")
    assert _git(repo, "log", "-1", "--format=%s") == "the owner's"


async def test_a_lock_of_somebody_else_is_not_touched(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    lock = repo / ".git" / "index.lock"
    lock.write_bytes(b"theirs")
    before = _state(repo)
    call = _caller(ws, confined=True)
    monkeypatch.setattr(git_tools, "_LOCK_SECONDS", 0.1)
    refused = await call("git_commit", workdir="repo")
    assert "another git is using the index" in refused.content
    assert "the owner can delete it" in refused.content
    assert _state(repo) == before and lock.read_bytes() == b"theirs"

    # One that is held for a moment only is waited for.
    monkeypatch.setattr(git_tools, "_LOCK_SECONDS", 20.0)
    asyncio.get_running_loop().call_later(0.2, lock.unlink)
    assert not (await call("git_commit", workdir="repo")).is_error


async def test_two_commits_at_once_are_both_made(ws: Path) -> None:
    repo = _repo(ws / "repo")
    for name in ("b.txt", "c.txt"):
        (repo / name).write_text(f"{name}\n", encoding="utf-8")
    calls = (
        _caller(ws, confined=True)("git_commit", workdir="repo", message=name, files=[name])
        for name in ("b.txt", "c.txt")
    )
    results = await asyncio.gather(*calls)
    assert [result.is_error for result in results] == [False, False]
    assert sorted(_git(repo, "log", "--format=%s").splitlines()) == ["b.txt", "c.txt", "first"]
    assert _git(repo, "log", "--format=", "--name-only").split() != ["a.txt"]
    assert _git(repo, "status", "--short") == ""


async def test_an_owner_who_works_meanwhile_loses_nothing(ws: Path) -> None:
    """Either git refuses the one or the other, or both are recorded."""
    repo = _repo(ws / "repo")
    call = _caller(ws, confined=True)
    made: list[str] = []

    def owner() -> None:
        for number in range(40):
            (repo / "owner.txt").write_text(f"{number}\n", encoding="utf-8")
            command = ["git", "add", "owner.txt"]
            if subprocess.run(command, cwd=repo, capture_output=True).returncode:
                continue
            command = ["git", "commit", "-qm", f"owner {number}", "--", "owner.txt"]
            done = subprocess.run(command, cwd=repo, capture_output=True)
            # What git says on Windows when the commit is made and another one has the index open.
            made_it = os.name == "nt" and b"repository has been updated" in done.stderr
            if not done.returncode or made_it:
                made.append(f"owner {number}")
                assert _git(repo, "show", "HEAD:owner.txt") == str(number)

    working = asyncio.create_task(asyncio.to_thread(owner))
    # The owner's first one is made alone: on a slow machine one job right after the
    # other can keep the index locked through all of the owner's tries.
    while not made and not working.done():
        await asyncio.sleep(0.01)
    number = 0
    while not working.done():
        number += 1
        (repo / "job.txt").write_text(f"{number}\n", encoding="utf-8")
        await call("git_commit", workdir="repo", message=f"job {number}", files=["job.txt"])
    await working
    assert made
    assert [
        line
        for line in _git(repo, "log", "--reverse", "--format=%s").splitlines()
        if line.startswith("owner")
    ] == made
    # No commit took back what another one had.
    kept = _git(repo, "log", "--reverse", "--format=", "-p", "--", "owner.txt").splitlines()
    values = [int(line[1:]) for line in kept if line[:1] == "+" and line[1:].isdigit()]
    assert values == sorted(values)


# ── However it ends ─────────────────────────────────────────────────────────


async def test_a_commit_that_fails_leaves_the_index_as_it_was(ws: Path) -> None:
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    before = _state(repo)
    assert (await _caller(ws, confined=True)("git_commit", workdir="repo", message="")).is_error
    assert _state(repo) == before


async def test_a_commit_given_up_after_it_was_made_keeps_its_index(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the index from before it the next commit would undo it."""
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    run = git_tools._run_git

    async def given_up_late(*args: str, cwd: str | None = None) -> str:
        said = await run(*args, cwd=cwd)
        if args[0] == "commit":
            # What git leaves when it is stopped while it writes the copy.
            (repo / ".git" / "index.lock.lock").touch()
            raise asyncio.CancelledError
        return said

    monkeypatch.setattr(git_tools, "_run_git", given_up_late)
    with pytest.raises(asyncio.CancelledError):
        await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert _git(repo, "log", "-1", "--format=%s") == "made by the tool"
    assert _git(repo, "status", "--short") == ""
    assert _state(repo)[3] == ["index"]


@posix_programs
async def test_a_commit_gets_time_to_end_when_it_is_given_up(
    ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git leaves ``HEAD.lock`` when it is stopped just while it moves the branch."""
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    started, goes_on = tmp_path / "signing", tmp_path / "goes-on"
    sign = tmp_path / "sign.sh"
    sign.write_text(
        f'#!/bin/sh\ntouch "{started}"\n'
        f'for i in $(seq 3000); do [ -e "{goes_on}" ] && break; sleep 0.01; done\n'
        "echo '[GNUPG:] SIG_CREATED ' >&2\necho signature\n"
    )
    sign.chmod(0o755)
    _git(repo, "config", "--global", "commit.gpgsign", "true")
    _git(repo, "config", "--global", "gpg.program", str(sign))
    stopped = []
    stop = git_tools._stop

    async def noted(proc: asyncio.subprocess.Process) -> None:
        stopped.append(proc.pid)
        await stop(proc)

    monkeypatch.setattr(git_tools, "_stop", noted)
    monkeypatch.setattr(git_tools, "_COMMIT_SECONDS", 30.0)
    call = _caller(ws, confined=True)
    commit = asyncio.create_task(call("git_commit", workdir="repo"))
    await _until(started)
    commit.cancel()
    await asyncio.sleep(0.05)
    commit.cancel()  # asked twice: it still gets its time
    goes_on.touch()
    with pytest.raises(asyncio.CancelledError):
        await commit
    assert stopped == []
    assert _git(repo, "log", "-1", "--format=%s") == "made by the tool"
    assert _git(repo, "status", "--short") == ""

    # But no longer than that.
    goes_on.unlink()
    started.unlink()
    monkeypatch.setattr(git_tools, "_COMMIT_SECONDS", 0.05)
    (repo / "a.txt").write_text("three\n", encoding="utf-8")
    before = _state(repo)
    commit = asyncio.create_task(call("git_commit", workdir="repo"))
    await _until(started)
    commit.cancel()
    with pytest.raises(asyncio.CancelledError):
        await commit
    assert len(stopped) == 1
    assert _state(repo) == before


async def test_a_lock_taken_since_is_not_deleted(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once the commit's own one is renamed, the next one belongs to somebody else."""
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    lock = repo / ".git" / "index.lock"
    put = git_tools._Index.put

    def then_another(self: Any) -> None:
        put(self)
        lock.write_text("of another git\n", encoding="utf-8")

    monkeypatch.setattr(git_tools._Index, "put", then_another)
    assert not (await _caller(ws, confined=True)("git_commit", workdir="repo")).is_error
    assert lock.read_text(encoding="utf-8") == "of another git\n"


@pytest.mark.parametrize("tries", [2, 1000])
async def test_an_index_that_cannot_be_replaced(
    ws: Path, monkeypatch: pytest.MonkeyPatch, tries: int
) -> None:
    """For a moment while another program has it open, or for good."""
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    replace, failed = os.replace, []

    def not_yet(source: Any, target: Any) -> None:
        if len(failed) < tries:
            failed.append(source)
            raise PermissionError(13, "in use")
        replace(source, target)

    monkeypatch.setattr(git_tools, "_RENAME_WAITS", (0.0, 0.0))
    monkeypatch.setattr(git_tools.os, "replace", not_yet)
    result = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert _git(repo, "log", "-1", "--format=%s") == "made by the tool"
    if tries == 2:
        assert not result.is_error, result.content
    else:
        assert "The commit is made, but the index could not be written" in result.content
        # What it says to do is right.
        replace(repo / ".git" / "index.lock", repo / ".git" / "index")
    assert _state(repo)[3] == ["index"]
    assert _git(repo, "status", "--short") == ""


async def test_a_status_leaves_the_index_alone(ws: Path) -> None:
    """git would take its lock to note new file times, and be in the owner's way."""
    repo = _repo(ws / "repo")
    os.utime(repo / "a.txt", (1_700_000_000, 1_700_000_000))
    before = _state(repo)
    status = await _caller(ws, confined=True)("git_status", workdir="repo")
    assert status.content == "## main\n"
    assert _state(repo) == before
    # The owner's own turn does as git does.
    await _caller(ws, confined=False)("git_status", workdir="repo")
    assert _state(repo) != before


async def test_a_change_git_can_only_find_by_the_time_of_the_index(ws: Path) -> None:
    """Same size, same time as when it was added: git reads the file if the index is no newer."""
    repo = _repo(ws / "repo")
    _git(repo, "config", "core.trustCtime", "false")
    then = 1_700_000_000_000_000_000
    os.utime(repo / "a.txt", ns=(then, then))
    _git(repo, "update-index", "--refresh")
    (repo / "a.txt").write_text("two\n", encoding="utf-8", newline="\n")
    os.utime(repo / "a.txt", ns=(then, then))
    os.utime(repo / ".git" / "index", ns=(then, then))
    made = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert not made.is_error, made.content
    assert _git(repo, "show", "HEAD:a.txt") == "two"


async def test_a_call_given_up_while_the_index_is_copied(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    before = _state(repo)
    fill = git_tools._Index._fill

    def slowly(self: Any) -> None:
        time.sleep(0.3)
        fill(self)

    monkeypatch.setattr(git_tools._Index, "_fill", slowly)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.15):
            await _caller(ws, confined=True)("git_commit", workdir="repo")
    await asyncio.sleep(0.5)
    assert _state(repo) == before


@pytest.mark.parametrize("leads", ["inside", "nowhere"])
async def test_an_index_behind_a_link_is_refused(ws: Path, leads: str) -> None:
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    index, moved = repo / ".git" / "index", repo / ".git" / "moved"
    index.rename(moved)
    was = moved.read_bytes()
    index.symlink_to("moved" if leads == "inside" else "not-there")
    refused = await _caller(ws, confined=True)("git_commit", workdir="repo")
    assert "the index of the repository is a link" in refused.content
    assert index.is_symlink() and moved.read_bytes() == was
    assert not (repo / ".git" / "index.lock").exists()


# ── Every kind of repository ────────────────────────────────────────────────


def _as_it_is(repo: Path) -> Path:
    return repo


def _new(repo: Path) -> Path:
    fresh = repo.parent / "fresh"
    fresh.mkdir()
    _git(fresh, "init", "-q", "-b", "main")
    return fresh


def _split(repo: Path) -> Path:
    _git(repo, "config", "core.splitIndex", "true")
    _git(repo, "update-index", "--split-index")
    return repo


def _sparse(repo: Path) -> Path:
    _git(repo, "sparse-checkout", "init", "--cone", "--sparse-index")
    _git(repo, "sparse-checkout", "set", "in")
    assert not (repo / "out").exists()
    return repo


def _many_files(repo: Path) -> Path:
    _git(repo, "config", "feature.manyFiles", "true")
    _git(repo, "update-index", "--untracked-cache")
    return repo


def _worktree(repo: Path) -> Path:
    _git(repo, "worktree", "add", "-q", str(repo.parent / "wt"), "-b", "topic")
    return repo.parent / "wt"


def _submodule(repo: Path) -> Path:
    allow = ("-c", "protocol.file.allow=always")
    source = _repo(repo.parent / "source")
    _git(repo, *allow, "submodule", "add", "-q", str(source), "sub")
    _git(repo, "commit", "-qm", "submodule")
    return repo


def _in_a_submodule(repo: Path) -> Path:
    return _submodule(repo) / "sub"


def _repository_in_a_folder(repo: Path) -> Path:
    _repo(repo / "nested")
    return repo


KINDS: dict[str, Callable[[Path], Path]] = {
    "ordinary": _as_it_is,
    "without a commit": _new,
    "split index": _split,
    "sparse": _sparse,
    "many files": _many_files,
    "linked worktree": _worktree,
    "with a submodule": _submodule,
    "in a submodule": _in_a_submodule,
    "with a repository in a folder": _repository_in_a_folder,
}


@pytest.mark.parametrize("where", [".", "in"])
@pytest.mark.parametrize("kind", KINDS)
async def test_a_commit_in_every_kind_of_repository(ws: Path, kind: str, where: str) -> None:
    repo = _repo(ws / "repo")
    for folder in ("in", "out"):
        (repo / folder).mkdir()
        (repo / folder / "b.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "folders")
    repo = KINDS[kind](repo)
    (repo / "in").mkdir(exist_ok=True)
    (repo / "in" / "b.txt").write_text("two\n", encoding="utf-8")
    (repo / "in" / "new.txt").write_text("new\n", encoding="utf-8")
    workdir = str((repo / where).relative_to(ws))

    call = _caller(ws, confined=True)
    made = await call("git_commit", workdir=workdir, files=[str(repo / "in" / "new.txt")])
    assert not made.is_error, made.content
    assert _git(repo, "show", "--name-only", "--format=") == "in/new.txt"
    made = await call("git_commit", workdir=workdir)
    assert not made.is_error, made.content
    assert _git(repo, "status", "--short") == ""
    assert _git(repo, "show", "HEAD:in/b.txt") == "two"
    folder = Path(_git(repo, "rev-parse", "--absolute-git-dir"))
    assert not list(folder.glob("index.*"))


@since_2_45
@pytest.mark.parametrize("option", ["--ref-format=reftable", "--object-format=sha256"])
async def test_a_commit_in_every_format(ws: Path, option: str) -> None:
    repo = ws / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", option)
    call = _caller(ws, confined=True)
    for text in ("one", "two"):
        (repo / "a.txt").write_text(f"{text}\n", encoding="utf-8")
        made = await call("git_commit", workdir="repo", message=text)
        assert not made.is_error, made.content
    assert _git(repo, "log", "--format=%s") == "two\none"
    assert _git(repo, "status", "--short") == ""


# ── One git beside the other ────────────────────────────────────────────────


async def test_when_one_of_two_fails_the_other_is_stopped() -> None:
    ended = asyncio.Event()

    async def goes_on() -> None:
        try:
            await asyncio.sleep(60)
        finally:
            ended.set()

    async def fails() -> None:
        await asyncio.sleep(0)
        raise ValueError("no")

    for pair in ((goes_on(), fails()), (fails(), goes_on())):
        ended.clear()
        with pytest.raises(ValueError, match="no"):
            await confined_git.both(*pair)
        assert ended.is_set()


async def test_a_list_git_cannot_make_is_no_empty_one(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(ws / "repo")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    ask = git_tools._ask

    async def fails(options: Any, listing: tuple[str, ...], *rest: Any) -> tuple[int, bytes]:
        if "rev-parse" in listing:
            return await ask(options, listing, *rest)
        return 128, b""

    monkeypatch.setattr(git_tools, "_ask", fails)
    for tool in ("git_status", "git_diff", "git_commit"):
        result = await _caller(ws, confined=True)(tool, workdir="repo")
        assert "git cannot say what it takes for a repository here" in result.content, tool
    assert _git(repo, "log", "--format=%s") == "first"


async def test_a_confined_turn_runs_no_git_that_was_not_prepared(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool that forgets to would run it as the owner does."""
    monkeypatch.setattr(git_tools.filesystem, "_strict_read_roots", lambda: (ws,))
    with pytest.raises(RuntimeError, match="only as _confined prepares it"):
        await git_tools._run_git("status", cwd=str(_repo(ws / "repo")))
