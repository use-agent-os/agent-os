"""TurnCheckpointer: one snapshot per root per turn, and it never fails the call."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from agentos.checkpoints import CheckpointPolicy, TurnCheckpointer
from agentos.checkpoints.store import CheckpointStore, store_key

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _checkpoints(workspace: Path, session: str = "s1"):
    return CheckpointStore(workspace).list(session=session)


@pytest.mark.asyncio
async def test_first_mutating_call_snapshots_the_pre_call_state(workspace: Path) -> None:
    (workspace / "a.txt").write_text("before")
    cp = TurnCheckpointer(CheckpointPolicy(), "s1")
    cp.begin_turn(1)

    await cp.before_tool("write_file", {"path": "a.txt"}, workspace)
    (workspace / "a.txt").write_text("after")

    (only,) = _checkpoints(workspace)
    assert (only.turn, only.tool, only.files) == (1, "write_file", ("a.txt",))
    CheckpointStore(workspace).restore(only)
    assert (workspace / "a.txt").read_text() == "before"


@pytest.mark.asyncio
async def test_one_snapshot_per_root_per_turn_even_with_concurrent_calls(workspace: Path) -> None:
    (workspace / "a.txt").write_text("v0")
    cp = TurnCheckpointer(CheckpointPolicy(), "s1")
    cp.begin_turn(1)

    await asyncio.gather(
        *(cp.before_tool("write_file", {"path": f"f{i}.txt"}, workspace) for i in range(5))
    )
    (workspace / "a.txt").write_text("v1")
    await cp.before_tool("edit_file", {"path": "a.txt"}, workspace)
    assert len(_checkpoints(workspace)) == 1

    cp.begin_turn(2)
    await cp.before_tool("edit_file", {"path": "a.txt"}, workspace)
    assert [c.turn for c in _checkpoints(workspace)] == [2, 1]


@pytest.mark.asyncio
async def test_unchanged_workspace_skips_the_snapshot(workspace: Path) -> None:
    (workspace / "a.txt").write_text("v0")
    cp = TurnCheckpointer(CheckpointPolicy(), "s1")
    cp.begin_turn(1)
    await cp.before_tool("write_file", {"path": "a.txt"}, workspace)
    cp.begin_turn(2)
    await cp.before_tool("write_file", {"path": "a.txt"}, workspace)  # nothing changed since
    assert len(_checkpoints(workspace)) == 1


@pytest.mark.asyncio
async def test_non_mutating_calls_and_disabled_policy_do_nothing(workspace: Path) -> None:
    (workspace / "a.txt").write_text("v0")
    cp = TurnCheckpointer(CheckpointPolicy(), "s1")
    cp.begin_turn(1)
    await cp.before_tool("read_file", {"path": "a.txt"}, workspace)
    await cp.before_tool("exec_command", {"command": "ls"}, workspace)
    off = TurnCheckpointer(CheckpointPolicy(enabled=False), "s1")
    off.begin_turn(1)
    await off.before_tool("write_file", {"path": "a.txt"}, workspace)
    assert _checkpoints(workspace) == []


@pytest.mark.asyncio
async def test_a_failing_store_never_raises_and_pauses_retries(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "a.txt").write_text("v0")
    calls = 0

    def boom(self: CheckpointStore, **_: object) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("disk full")

    monkeypatch.setattr(CheckpointStore, "snapshot", boom)
    cp = TurnCheckpointer(CheckpointPolicy(), "s1")
    cp.begin_turn(1)
    await cp.before_tool("write_file", {"path": "a.txt"}, workspace)  # no exception
    cp.begin_turn(2)
    await cp.before_tool("write_file", {"path": "a.txt"}, workspace)
    assert calls == 1  # cooldown: the second turn did not hammer a broken store
    assert store_key(workspace)


@pytest.mark.asyncio
async def test_missing_git_is_a_quiet_no_op(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentos.checkpoints.service.git_available", lambda: False)
    cp = TurnCheckpointer(CheckpointPolicy(), "s1")
    cp.begin_turn(1)
    await cp.before_tool("write_file", {"path": "a.txt"}, workspace)
    assert not (Path(workspace) / ".git").exists()


@pytest.mark.asyncio
async def test_too_large_workspace_is_skipped(workspace: Path) -> None:
    for i in range(4):
        (workspace / f"f{i}.txt").write_text("x")
    cp = TurnCheckpointer(CheckpointPolicy(max_files=2), "s1")
    cp.begin_turn(1)
    await cp.before_tool("write_file", {"path": "f0.txt"}, workspace)
    assert _checkpoints(workspace) == []
