"""How much memory one git of a confined turn may take, where the system can limit it.

What a repository holds is counted before git runs. This is for the rest.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agentos.tools.builtin import git as git_tools
from tests.test_tools import test_git_confinement as shared
from tests.test_tools.test_git_confinement import _caller, _git, _repo

_host, ws = shared._host, shared.ws

linux = pytest.mark.skipif(sys.platform != "linux", reason="only Linux has such a limit")


def _repeated(repo: Path, levels: int) -> None:
    """Make the commit of *repo* one with ten names on each of its *levels*."""
    entry, sha = "100644 blob", _git(repo, "rev-parse", "HEAD:a.txt")
    for _ in range(levels):
        tree = "".join(f"{entry} {sha}\t{name}\n" for name in range(10))
        made = subprocess.run(
            ["git", "mktree"], cwd=repo, input=tree.encode(), capture_output=True, check=True
        )
        entry, sha = "040000 tree", made.stdout.decode().strip()
    _git(repo, "update-ref", "HEAD", _git(repo, "commit-tree", "-m", "many", sha))


@linux
async def test_git_ends_where_a_repository_takes_too_much(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usual, repeated = _repo(ws / "usual"), _repo(ws / "repeated")
    (usual / "a.txt").write_text("two\n", encoding="utf-8")
    _repeated(repeated, 5)
    call = _caller(ws, confined=True)
    assert "D  9/9/9/9/9" in (await call("git_status", workdir="repeated")).content

    monkeypatch.setattr(git_tools, "_MEMORY_KB", 16 * 1024)
    assert (await call("git_status", workdir="repeated")).is_error
    assert (await call("git_diff", workdir="repeated")).is_error
    assert " M a.txt" in (await call("git_status", workdir="usual")).content
    assert "+two" in (await call("git_diff", workdir="usual")).content
    assert "1 file changed" in (await call("git_commit", workdir="usual")).content
    owner = await _caller(ws, confined=False)("git_status", workdir="repeated")
    assert "D  9/9/9/9/9" in owner.content


@linux
async def test_the_limit_is_that_of_every_program_git_starts(ws: Path) -> None:
    """Seen by a filter of the owner's own settings, which run in a confined turn too."""
    repo, seen = _repo(ws / "repo"), ws.parent / "seen"
    _git(repo, "config", "--global", "filter.own.clean", f"ulimit -d >> '{seen}'; cat")
    (repo / ".gitattributes").write_text("*.txt filter=own\n", encoding="utf-8")
    limit = str(git_tools._MEMORY_KB)
    for confined in (True, False):
        seen.write_text("", encoding="utf-8")
        (repo / "a.txt").write_text(f"{confined}\n", encoding="utf-8")
        assert not (await _caller(ws, confined=confined)("git_diff", workdir="repo")).is_error
        said = set(seen.read_text(encoding="utf-8").split())
        assert said and (said == {limit} if confined else limit not in said)


def _limits(before: str) -> list[str]:
    """What a git started here may take at most, and what it may take and how large a stack."""
    asks = "ulimit -H -d; ulimit -S -d; ulimit -S -s; exit 3"
    command = git_tools._with_limit(("sh", "-c", asks))
    done = subprocess.run(
        ["sh", "-c", f'{before}; exec "$@"', "sh", *command], capture_output=True, text=True
    )
    assert (done.stderr, done.returncode) == ("", 3)
    return done.stdout.split()


@linux
def test_what_a_git_may_take() -> None:
    """No program it starts can lift that again. A lower limit that is as firm stays."""
    memory = str(2 * 1024 * 1024)
    assert _limits("ulimit -S -s 1024") == [memory, memory, "8192"]
    assert _limits("ulimit -S -d 1000000") == [memory, memory, "8192"]
    assert _limits("ulimit -d 500000; ulimit -s 4096") == ["500000", "500000", "4096"]


@linux
async def test_many_threads_with_large_stacks(ws: Path) -> None:
    """git starts one for each 500 files, and the whole stack of each counts."""
    repo = _repo(ws / "repo")
    for number in range(8_000):
        (repo / f"{number}").touch()
    _git(repo, "add", "-A")
    limited = git_tools._with_limit(("git", "status", "--short"))
    larger = ["sh", "-c", 'ulimit -S -s 262144; exec "$@"', "sh", *limited]
    done = subprocess.run(larger, cwd=repo, capture_output=True, text=True)
    assert (done.returncode, done.stderr) == (0, "")
    assert len(done.stdout.splitlines()) == 8_000


SAYS_SO = "ran out of memory. In a turn confined to its workspace each git may take"


def _large(repo: Path, word: str) -> None:
    lines = (f"{number} {word} {number * 7919 % 100_003}\n" for number in range(400_000))
    (repo / "large").write_bytes("".join(lines).encode())


@linux
async def test_the_answer_says_that_memory_was_the_reason(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, call = _repo(ws / "repo"), _caller(ws, confined=True)
    _large(repo, "one")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "large")
    _large(repo, "two")
    monkeypatch.setattr(git_tools, "_MEMORY_KB", 16 * 1024)
    answer = await call("git_diff", workdir="repo")
    assert f"git diff {SAYS_SO} 0.015625 GB" in answer.content
    assert "leave it out" in answer.content
    assert " M large" in (await call("git_status", workdir="repo")).content

    # A commit is in the log before git compares it with the one before.
    answer = await call("git_commit", workdir="repo")
    assert MADE in answer.content
    assert "git commit " + SAYS_SO in answer.content and "leave it out" not in answer.content
    assert _git(repo, "log", "--format=%s").splitlines() == ["made by the tool", "large", "first"]
    assert _git(repo, "status", "--short") == ""

    # Before that, when a file is added that git has to change.
    monkeypatch.setattr(git_tools, "_MEMORY_KB", 4 * 1024)
    (repo / ".gitattributes").write_text("large text\n", encoding="utf-8")
    _large(repo, "three\r\n")
    answer = await call("git_commit", workdir="repo")
    assert "git add ran out of memory. No commit was made." in answer.content
    assert len(_git(repo, "log", "--format=%s").splitlines()) == 3


MADE = "the commit is made, but git failed after that. Do not make it again."
UNKNOWN = "git failed, and cannot say whether the commit was made."


@pytest.mark.parametrize("fails", [0, 2, 9])
@pytest.mark.parametrize("made", [True, False])
@pytest.mark.parametrize("first", [True, False])
async def test_a_commit_is_said_to_be_made_only_when_git_says_so(
    ws: Path, monkeypatch: pytest.MonkeyPatch, first: bool, made: bool, fails: int
) -> None:
    """git fails after or before it made the commit, and *fails* times when it is asked then."""
    if first:
        _git(ws, "init", "-q", "-b", "main", "repo")
    repo = ws / "repo" if first else _repo(ws / "repo")
    (repo / "new").write_text("one\n", encoding="utf-8")
    index, run, ask = repo / ".git" / "index", git_tools._run_git, git_tools._ask
    before, left = index.read_bytes() if index.exists() else None, 0

    async def ends(*args: str, cwd: str | None = None) -> str:
        nonlocal left
        if args[0] != "commit":
            return await run(*args, cwd=cwd)
        if made:
            await run(*args, cwd=cwd)
        left = fails
        raise RuntimeError("git commit failed (exit -9)")

    async def asked(options: Any, listing: tuple[str, ...], *rest: Any) -> tuple[int, bytes]:
        nonlocal left
        if "rev-parse" in listing and left:
            left -= 1
            if left % 2:
                raise BlockingIOError("no more processes")
            return -9 if first else 1, b""  # with 1 there would be no commit any more
        return await ask(options, listing, *rest)

    monkeypatch.setattr(git_tools, "_run_git", ends)
    monkeypatch.setattr(git_tools, "_ask", asked)
    answer = (await _caller(ws, confined=True)("git_commit", workdir="repo")).content
    known = fails < 3
    assert (MADE in answer) is (known and made)
    assert (UNKNOWN in answer) is not known
    # The index is the one of the commit, unless there is none for sure.
    status = _git(repo, "status", "--short")
    assert status == ("" if made else "?? new" if known else "A  new")
    if known and not made:
        assert (index.read_bytes() if index.exists() else None) == before
    assert not list((repo / ".git").glob("*.lock*"))


async def test_an_index_that_cannot_be_put_claims_no_commit(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, run, ask, fails = _repo(ws / "repo"), git_tools._run_git, git_tools._ask, False
    (repo / "new").write_text("one\n", encoding="utf-8")

    async def ends(*args: str, cwd: str | None = None) -> str:
        nonlocal fails
        if args[0] != "commit":
            return await run(*args, cwd=cwd)
        fails = True
        raise RuntimeError("git commit failed (exit -9)")

    async def asked(options: Any, listing: tuple[str, ...], *rest: Any) -> tuple[int, bytes]:
        return (-9, b"") if fails else await ask(options, listing, *rest)

    def in_use(*_: Any) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(git_tools, "_run_git", ends)
    monkeypatch.setattr(git_tools, "_ask", asked)
    monkeypatch.setattr(git_tools.os, "replace", in_use)
    answer = (await _caller(ws, confined=True)("git_commit", workdir="repo")).content
    assert "Git cannot say whether the commit is made, and the index could not be" in answer
    assert "The commit is made" not in answer


async def test_no_commit_is_begun_when_git_cannot_say_where_it_is(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, ask = _repo(ws / "repo"), git_tools._ask
    (repo / "new").write_text("one\n", encoding="utf-8")

    async def asked(options: Any, listing: tuple[str, ...], *rest: Any) -> tuple[int, bytes]:
        return (-9, b"") if "rev-parse" in listing else await ask(options, listing, *rest)

    monkeypatch.setattr(git_tools, "_ask", asked)
    answer = (await _caller(ws, confined=True)("git_commit", workdir="repo")).content
    assert "git cannot say which commit this repository is at" in answer
    assert _git(repo, "log", "--format=%s") == "first"
    assert _git(repo, "status", "--short") == "?? new"


@pytest.mark.parametrize(
    ("said", "memory"),
    [
        (b"fatal: Out of memory, malloc failed (tried to allocate 9 bytes)", True),
        (b"diff --git a/a b/a\nSchwerwiegend: Out of memory, realloc failed\n", True),
        (b"fatal : Out of memory, calloc failed", True),
        (b"error: inflate: out of memory (no message)", True),
        (b"fatal: deflate: out of memory", True),
        (b"fatal: deflateInit2: out of memory (no message)", True),
        (b"fatal: unable to create threaded lstat: Cannot allocate memory\n", True),
        (b"warning: x\nfatal: mmap failed: Cannot allocate memory", True),
        (b"+fatal: mmap failed: Cannot allocate memory\nfatal: bad object", False),
        (b"@@ -1 +1 @@ a: b: Cannot allocate memory\nfatal: bad object", False),
        (b'error: open("a: Cannot allocate memory"): Permission denied', False),
        (b"+fatal: Out of memory, malloc failed\nfatal: bad object", False),
        (b" Out of memory\n-Out of memory\n", False),
        (b"fatal: pathspec 'Out of memory' did not match any files", False),
    ],
)
def test_what_is_read_as_out_of_memory(said: bytes, memory: bool) -> None:
    assert bool(git_tools._OUT_OF_MEMORY.search(said)) is memory


@pytest.mark.skipif(os.name != "posix", reason="a link to the shell")
async def test_without_git_that_is_what_is_said(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(ws / "repo")
    programs = ws.parent / "programs"
    programs.mkdir()
    os.symlink("/bin/sh", programs / "sh")
    monkeypatch.setenv("PATH", str(programs))
    answer = (await _caller(ws, confined=True)("git_status", workdir="repo")).content
    if sys.platform == "linux":
        assert "there is no git on the PATH" in answer
    assert "outside the workspace" not in answer


@pytest.mark.parametrize("system", ["win32", "darwin"])
def test_elsewhere_git_runs_as_it_did(monkeypatch: pytest.MonkeyPatch, system: str) -> None:
    monkeypatch.setattr(sys, "platform", system)
    assert git_tools._with_limit(("git", "status")) == ("git", "status")
