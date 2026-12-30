"""A cancel that comes while git, ``gh`` or a check is being started ends all of it at once.

The test holds the event loop until the program's own child is there. So the cancel always
comes after the program was started and before the call that starts it has returned.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from agentos.gateway import work_checks
from agentos.gateway.work_checks import CheckRunner
from agentos.work import process, repository
from agentos.work.github import GhProcess, GitHubError
from agentos.work.repository import RepositoryError

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="process groups, and a shell to make one"
)


def _git(program: Path) -> Awaitable[object]:
    return repository._run(
        [str(program)],
        cwd=program.parent,
        environment=dict(os.environ),
        stdin=b"",
        limit=1000,
        timeout_s=120.0,
        watch=None,
    )


def _gh(program: Path) -> Awaitable[object]:
    return GhProcess(str(program.parent), command=(str(program),), timeout_s=120.0)(["api"], b"x")


def _check(program: Path) -> Awaitable[object]:
    """``systemd-run`` is the program, as :func:`_starts` sees to."""
    folder = program.parent / "folder"
    folder.mkdir()
    return CheckRunner(["true"], timeout_s=120)._confined(folder, ["true"], 120.0)


STARTERS = [_git, _gh, _check]


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """It starts a child that holds its pipes for two minutes, and notes which one."""
    path = tmp_path / "program"
    child = tmp_path / "child"
    path.write_text(
        f"#!/bin/sh\ntrap '' TERM\nsleep 120 &\necho $! > '{child}.new'\n"
        f"mv '{child}.new' '{child}'\nsleep 120\n"
    )
    path.chmod(0o755)
    which = work_checks.shutil.which
    monkeypatch.setattr(
        work_checks.shutil,
        "which",
        lambda name, **how: str(path) if name == "systemd-run" else which(name, **how) or name,
    )
    return path


def _alive(pid: int) -> bool:
    try:
        about = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return about.rsplit(")", 1)[1].split()[0] != "Z"


@pytest.mark.parametrize("cancels", [1, 3])
@pytest.mark.parametrize("starter", STARTERS)
async def test_a_cancel_during_the_start_ends_what_was_started(
    program: Path,
    monkeypatch: pytest.MonkeyPatch,
    starter: Callable[[Path], Awaitable[object]],
    cancels: int,
) -> None:
    real, starting = asyncio.create_subprocess_exec, asyncio.Event()

    async def _noticed(*argv: str, **how: object) -> asyncio.subprocess.Process:
        starting.set()
        return await real(*argv, **how)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _noticed)
    before = asyncio.all_tasks()
    call = asyncio.ensure_future(starter(program))
    await starting.wait()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", real)
    child, until = program.parent / "child", time.monotonic() + 20
    while not child.exists():  # the loop stands still meanwhile
        assert time.monotonic() < until, "the program was not started"
        time.sleep(0.005)
    assert not call.done() and _alive(int(child.read_text()))

    began = time.monotonic()
    for _ in range(cancels):
        call.cancel()
        await asyncio.sleep(0)
    with pytest.raises(asyncio.CancelledError):
        await call
    assert time.monotonic() - began < 20
    for _ in range(200):
        if not _alive(int(child.read_text())) and asyncio.all_tasks() <= before:
            break
        await asyncio.sleep(0.05)
    assert not _alive(int(child.read_text())), "what it started goes on"
    assert asyncio.all_tasks() <= before


async def test_a_program_that_is_not_there_is_said_and_a_cancel_stays_one(tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    with pytest.raises(RepositoryError, match="git_failed"):
        await _git(gone)
    with pytest.raises(GitHubError, match="gh_not_runnable"):
        await _gh(gone)

    starting = asyncio.ensure_future(process.start(str(gone)))
    await asyncio.sleep(0)
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting


async def test_a_time_limit_during_the_start_is_still_one(program: Path) -> None:
    """A publication has one for all of its steps, and a push may just be starting then."""
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0):
            await _git(program)
    assert time.monotonic() - began < 20
