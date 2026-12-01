"""/rollback text commands (shared by the REPL, gateway RPC and channels)."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from agentos.checkpoints.commands import describe_age, resolve_checkpoint, run_rollback
from agentos.checkpoints.store import CheckpointError, CheckpointStore, list_checkpoints

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _two_checkpoints(workspace: Path) -> None:
    store = CheckpointStore(workspace)
    (workspace / "a.txt").write_text("v1")
    store.snapshot(session="s1", turn=1, tool="write_file", files=["a.txt"])
    (workspace / "a.txt").write_text("v2")
    store.snapshot(session="s1", turn=2, tool="exec_command", detail="rm b")
    (workspace / "a.txt").write_text("v3")


def test_empty_listing_explains_itself() -> None:
    reply = run_rollback("", session_key="nobody")
    assert reply.ok and "No checkpoints yet" in reply.text


def test_list_is_newest_first_and_session_scoped(workspace: Path) -> None:
    _two_checkpoints(workspace)
    CheckpointStore(workspace).snapshot(session="other", turn=1, tool="write_file")
    text = run_rollback("list", session_key="s1").text
    lines = text.splitlines()
    assert lines[0].startswith("Checkpoints")
    assert "turn 2" in lines[1] and "exec_command" in lines[1] and "rm b" in lines[1]
    assert "turn 1" in lines[2] and "a.txt" in lines[2]
    assert len(lines) == 3


def test_restore_without_yes_only_previews(workspace: Path) -> None:
    _two_checkpoints(workspace)
    reply = run_rollback("2", session_key="s1")
    assert "would change" in reply.text and "a.txt" in reply.text
    assert "/rollback 2 --yes" in reply.text
    assert (workspace / "a.txt").read_text() == "v3"


def test_restore_with_yes_applies_and_offers_undo(workspace: Path) -> None:
    _two_checkpoints(workspace)
    reply = run_rollback("2 --yes", session_key="s1")
    assert reply.ok and reply.text.startswith("Restored checkpoint")
    assert (workspace / "a.txt").read_text() == "v1"
    assert "/rollback" in reply.text and "--yes" in reply.text
    # the undo checkpoint is now number 1 and brings v3 back
    run_rollback("1 --yes", session_key="s1")
    assert (workspace / "a.txt").read_text() == "v3"


def test_restore_single_file_and_diff(workspace: Path) -> None:
    _two_checkpoints(workspace)
    (workspace / "b.txt").write_text("keep me")
    diff = run_rollback("diff 2", session_key="s1").text
    assert "a.txt" in diff and "b.txt" in diff
    scoped = run_rollback("diff 2 a.txt", session_key="s1").text
    assert "a.txt" in scoped and "b.txt" not in scoped
    run_rollback("2 a.txt --yes", session_key="s1")
    assert (workspace / "a.txt").read_text() == "v1"
    assert (workspace / "b.txt").read_text() == "keep me"


def test_bad_arguments_give_readable_errors(workspace: Path) -> None:
    _two_checkpoints(workspace)
    assert "no checkpoint #9" in run_rollback("9 --yes", session_key="s1").text
    assert not run_rollback("9", session_key="s1").ok
    assert "no checkpoint 'zzzz'" in run_rollback("zzzz", session_key="s1").text
    assert run_rollback("diff", session_key="s1").text.startswith("Usage:")


def test_a_checkpoint_can_be_addressed_by_its_short_id(workspace: Path) -> None:
    _two_checkpoints(workspace)
    short = CheckpointStore(workspace).list(session="s1")[1].short
    run_rollback(f"{short} --yes", session_key="s1")
    assert (workspace / "a.txt").read_text() == "v1"


def test_an_all_digit_short_id_is_not_mistaken_for_a_list_number(workspace: Path) -> None:
    """A hex short id like ``12345678`` (about 1 in 40) still resolves as an id."""
    _two_checkpoints(workspace)
    rows = list_checkpoints(session="s1")
    digits = "12345678"
    store, older = rows[1]
    rows[1] = (store, replace(older, commit=digits + older.commit[8:]))

    assert resolve_checkpoint(digits, rows)[1] == rows[1][1]
    assert resolve_checkpoint("2", rows)[1] == rows[1][1]
    with pytest.raises(CheckpointError, match="no checkpoint #9; there are 2"):
        resolve_checkpoint("9", rows)
    with pytest.raises(CheckpointError, match="no checkpoint #87654321"):
        resolve_checkpoint("87654321", rows)


def test_describe_age_buckets() -> None:
    assert describe_age(100, now=130) == "30s ago"
    assert describe_age(0, now=600) == "10m ago"
    assert describe_age(0, now=7200) == "2h ago"
