"""Session change summary and diffs: first checkpoint -> current workspace."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from agentos.checkpoints import summary
from agentos.checkpoints.store import (
    CheckpointPolicy,
    CheckpointStore,
    _parse_numstat,
    _parse_raw,
)

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

SESSION = "agent:main:webchat:sum"
LINES = "".join(f"line {n}\n" for n in range(1, 21))


def _snap(root: Path, session: str = SESSION, turn: int = 1) -> None:
    CheckpointStore(root).snapshot(session=session, turn=turn, tool="write_file")


def _seed_changes(root: Path) -> None:
    """Baseline with keep/drop/move/blob, then edit, delete, rename, add, binary."""
    (root / "keep.py").write_text("a\nb\nc\n")
    (root / "drop.txt").write_text("gone\nsoon\n")
    (root / "old_name.md").write_text(LINES)
    (root / "blob.bin").write_bytes(b"\x00\x01\x02" * 10)
    _snap(root)
    (root / "keep.py").write_text("a\nB\nc\nd\n")  # +2 -1
    (root / "drop.txt").unlink()  # -2
    (root / "old_name.md").rename(root / "new_name.md")
    (root / "sub").mkdir()
    (root / "sub" / "new.txt").write_text("x\ny\nz\n")  # +3
    (root / "blob.bin").write_bytes(b"\x00\xff" * 50)


def _by_path(payload: dict) -> dict[str, dict]:
    return {f["path"]: f for f in payload["files"]}


# -- pure parsers ------------------------------------------------------------------


def test_parse_raw_and_numstat_handle_renames_binaries_and_gitlinks() -> None:
    zero = "0" * 40
    raw = (
        f":100644 100644 {zero} {zero} M\0a.txt\0"
        f":100644 100644 {zero} {zero} R087\0old dir/x.md\0new dir/x.md\0"
        f":000000 100644 {zero} {zero} A\0b.bin\0"
        f":160000 160000 {zero} {zero} M\0vendor/sub\0"
        f":100644 000000 {zero} {zero} D\0c.txt\0"
    ).encode()
    assert _parse_raw(raw) == [
        ("a.txt", None, "modified"),
        ("new dir/x.md", "old dir/x.md", "renamed"),
        ("b.bin", None, "added"),
        ("c.txt", None, "deleted"),
    ]
    numstat = b"3\t1\ta.txt\x001\t1\t\x00old dir/x.md\x00new dir/x.md\x00-\t-\tb.bin\x00"
    assert _parse_numstat(numstat) == {
        "a.txt": (3, 1),
        "new dir/x.md": (1, 1),
        "b.bin": (None, None),
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("src/a.py", "src/a.py"),
        ("./src/a.py", "src/a.py"),
        ("src\\win\\a.py", "src/win/a.py"),
    ],
)
def test_normalize_rel_path_accepts_relative_and_windows_separators(
    raw: str, expected: str
) -> None:
    assert summary.normalize_rel_path(raw) == expected


@pytest.mark.parametrize("bad", ["", "/etc/passwd", "C:\\Users\\x", "c:/x", "../up", "a/../../b"])
def test_normalize_rel_path_refuses_absolute_and_parent_paths(bad: str) -> None:
    with pytest.raises(ValueError):
        summary.normalize_rel_path(bad)


# -- no checkpoints ----------------------------------------------------------------


def test_no_checkpoints_and_disabled_have_the_full_unavailable_shape(workspace: Path) -> None:
    none = summary.summary_payload(summary.session_changes(SESSION))
    off = summary.summary_payload(summary.session_changes(SESSION, CheckpointPolicy(enabled=False)))
    for payload, reason in ((none, "no_checkpoints"), (off, "disabled")):
        assert payload["available"] is False and payload["reason"] == reason
        assert payload["added"] == payload["removed"] == payload["files_changed"] == 0
        assert payload["files"] == [] and payload["roots"] == []
        assert payload["files_truncated"] is False and payload["baseline"] is None
    assert summary.session_diff(summary.session_changes(SESSION), "a.txt")["text"] == ""


@needs_git
def test_disabled_hides_existing_checkpoints(workspace: Path) -> None:
    (workspace / "a.txt").write_text("1\n")
    _snap(workspace)
    changes = summary.session_changes(SESSION, CheckpointPolicy(enabled=False))
    assert changes.reason == "disabled" and changes.roots == []


# -- summary on real workspaces -----------------------------------------------------


@needs_git
def test_summary_counts_lines_and_lists_every_kind_of_change(workspace: Path) -> None:
    _seed_changes(workspace)
    payload = summary.summary_payload(summary.session_changes(SESSION))

    assert payload["available"] is True and payload["reason"] is None
    files = _by_path(payload)
    assert set(files) == {"keep.py", "drop.txt", "new_name.md", "sub/new.txt", "blob.bin"}
    assert files["keep.py"] | {"root": None} == {
        "path": "keep.py",
        "old_path": None,
        "status": "modified",
        "added": 2,
        "removed": 1,
        "binary": False,
        "root": None,
    }
    assert files["drop.txt"]["status"] == "deleted" and files["drop.txt"]["removed"] == 2
    assert files["new_name.md"]["status"] == "renamed"
    assert files["new_name.md"]["old_path"] == "old_name.md"
    assert (files["new_name.md"]["added"], files["new_name.md"]["removed"]) == (0, 0)
    assert files["sub/new.txt"]["status"] == "added" and files["sub/new.txt"]["added"] == 3
    blob = files["blob.bin"]
    assert blob["binary"] is True and blob["added"] is None and blob["removed"] is None
    assert (payload["added"], payload["removed"]) == (5, 3)
    assert payload["files_changed"] == 5 and payload["binary_files"] == 1
    assert payload["files_truncated"] is False
    [root] = payload["roots"]
    assert Path(root["root"]) == workspace.resolve()
    assert root["baseline"] == payload["baseline"]
    assert {f["root"] for f in payload["files"]} == {root["root"]}


@needs_git
def test_baseline_is_the_sessions_oldest_checkpoint_and_other_sessions_are_ignored(
    workspace: Path,
) -> None:
    (workspace / "a.txt").write_text("1\n")
    _snap(workspace, turn=1)
    (workspace / "a.txt").write_text("1\n2\n")
    _snap(workspace, turn=2)
    _snap(workspace, session="agent:main:other", turn=1)
    (workspace / "a.txt").write_text("1\n2\n3\n")

    changes = summary.session_changes(SESSION)
    [root] = changes.roots
    assert root.baseline.turn == 1 and root.newest.turn == 2
    assert summary.summary_payload(changes)["added"] == 2


@needs_git
def test_tmp_git_workspace_users_git_is_never_touched(workspace: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], cwd=workspace, check=True)
    (workspace / "a.txt").write_text("one\n")
    subprocess.run([*git, "add", "a.txt"], cwd=workspace, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=workspace, check=True)
    _snap(workspace)
    (workspace / "a.txt").write_text("one\ntwo\n")

    def _fingerprint() -> str:
        digest = hashlib.sha256()
        for path in sorted((workspace / ".git").rglob("*")):
            if path.is_file():
                digest.update(str(path.relative_to(workspace)).encode())
                digest.update(path.read_bytes())
        return digest.hexdigest()

    before = _fingerprint()
    changes = summary.session_changes(SESSION, refresh=True)
    diff = summary.session_diff(changes, "a.txt")
    assert _fingerprint() == before
    payload = summary.summary_payload(changes)
    assert [f["path"] for f in payload["files"]] == ["a.txt"]  # .git itself is excluded
    assert payload["added"] == 1 and "+two" in diff["text"]


@needs_git
def test_non_git_workspace(workspace: Path) -> None:
    assert not (workspace / ".git").exists()
    (workspace / "notes.txt").write_text("a\n")
    _snap(workspace)
    (workspace / "notes.txt").write_text("a\nb\n")
    payload = summary.summary_payload(summary.session_changes(SESSION))
    assert payload["available"] is True and payload["added"] == 1
    assert not (workspace / ".git").exists()


@needs_git
def test_file_list_is_capped_but_totals_count_every_file(workspace: Path) -> None:
    (workspace / "seed.txt").write_text("s\n")
    _snap(workspace)
    for n in range(7):
        (workspace / f"f{n}.txt").write_text("x\n")
    payload = summary.summary_payload(summary.session_changes(SESSION), file_limit=3)
    assert len(payload["files"]) == 3 and payload["files_truncated"] is True
    assert payload["files_changed"] == 7 and payload["added"] == 7


@needs_git
def test_summary_spans_every_workspace_the_session_checkpointed(tmp_path: Path) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    for root in (first, second):
        root.mkdir()
        (root / "same.txt").write_text("a\n")
        _snap(root)
        (root / "same.txt").write_text("a\nb\n")
    changes = summary.session_changes(SESSION)
    payload = summary.summary_payload(changes)
    assert payload["added"] == 2 and len(payload["roots"]) == 2
    with pytest.raises(summary.UnknownPathError, match="pass root"):
        summary.session_diff(changes, "same.txt")
    picked = summary.session_diff(changes, "same.txt", root=str(second))
    assert Path(picked["root"]) == second.resolve() and "+b" in picked["text"]


# -- cache ----------------------------------------------------------------------------


@needs_git
def test_summary_is_cached_until_a_new_checkpoint_ttl_or_refresh(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "a.txt").write_text("1\n")
    _snap(workspace, turn=1)
    (workspace / "a.txt").write_text("1\n2\n")
    first = summary.session_changes(SESSION).roots[0]

    (workspace / "a.txt").write_text("1\n2\n3\n")  # no checkpoint yet: still cached
    assert summary.session_changes(SESSION).roots[0] is first
    assert summary.session_changes(SESSION, refresh=True).roots[0].added == 2

    summary.clear_cache()
    cached = summary.session_changes(SESSION).roots[0]
    (workspace / "a.txt").write_text("1\n2\n3\n4\n")
    _snap(workspace, turn=2)  # the session checkpointed again: recomputed
    assert summary.session_changes(SESSION).roots[0].added == 3 != cached.added

    clock = [1000.0]
    monkeypatch.setattr(summary.time, "monotonic", lambda: clock[0])
    summary.clear_cache()
    held = summary.session_changes(SESSION).roots[0]
    clock[0] += summary.CACHE_TTL_SECONDS - 1
    assert summary.session_changes(SESSION).roots[0] is held
    clock[0] += 2
    assert summary.session_changes(SESSION).roots[0] is not held


@needs_git
def test_git_failure_is_reported_not_raised(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "a.txt").write_text("1\n")
    _snap(workspace)

    def _boom(self: CheckpointStore) -> str:
        from agentos.checkpoints.store import CheckpointError

        raise CheckpointError("scanning the workspace timed out")

    monkeypatch.setattr(CheckpointStore, "current_tree", _boom)
    payload = summary.summary_payload(summary.session_changes(SESSION))
    assert payload["available"] is False and payload["reason"] == "error"
    assert "timed out" in payload["message"] and payload["errors"][0]["message"]


# -- diffs ----------------------------------------------------------------------------


@needs_git
def test_diff_of_one_file_renamed_deleted_binary_and_whole(workspace: Path) -> None:
    _seed_changes(workspace)
    changes = summary.session_changes(SESSION)

    one = summary.session_diff(changes, "keep.py")
    assert one["path"] == "keep.py" and one["status"] == "modified"
    assert "-b" in one["text"] and "+B" in one["text"] and "+d" in one["text"]
    assert "drop.txt" not in one["text"] and one["truncated"] is False

    renamed = summary.session_diff(changes, "new_name.md")
    assert renamed["old_path"] == "old_name.md"
    assert "rename from old_name.md" in renamed["text"]
    assert summary.session_diff(changes, "old_name.md")["path"] == "new_name.md"

    deleted = summary.session_diff(changes, "drop.txt")
    assert "deleted file" in deleted["text"] and "-gone" in deleted["text"]

    binary = summary.session_diff(changes, "blob.bin")
    assert binary["binary"] is True and "Binary files" in binary["text"]

    nested = summary.session_diff(changes, "sub\\new.txt")  # a Windows-style path
    assert nested["path"] == "sub/new.txt" and "+x" in nested["text"]

    whole = summary.session_diff(changes, None)
    assert whole["path"] is None and Path(whole["root"]) == workspace.resolve()
    for name in ("keep.py", "drop.txt", "new_name.md", "sub/new.txt", "blob.bin"):
        assert name in whole["text"]


@needs_git
def test_diff_is_capped_with_a_truncated_flag(workspace: Path) -> None:
    (workspace / "big.txt").write_text("")
    _snap(workspace)
    (workspace / "big.txt").write_text("".join(f"row {n:05d}\n" for n in range(5000)))
    changes = summary.session_changes(SESSION)

    capped = summary.session_diff(changes, "big.txt", max_bytes=2048)
    assert capped["truncated"] is True
    assert len(capped["text"].encode()) <= 2048 and capped["text"].endswith("\n")
    full = summary.session_diff(changes, "big.txt", max_bytes=summary.MAX_DIFF_BYTES)
    assert full["truncated"] is False and "+row 04999" in full["text"]
    whole = summary.session_diff(changes, None, max_bytes=1024)
    assert whole["truncated"] is True and len(whole["text"].encode()) <= 1024


@needs_git
def test_diff_matches_the_summary_it_belongs_to(workspace: Path) -> None:
    (workspace / "a.txt").write_text("1\n")
    _snap(workspace)
    (workspace / "a.txt").write_text("1\n2\n")
    changes = summary.session_changes(SESSION)
    (workspace / "a.txt").write_text("1\n2\nlater\n")  # after the summary was taken
    assert "later" not in summary.session_diff(changes, "a.txt")["text"]


@needs_git
def test_diff_refuses_paths_outside_the_change_list(workspace: Path) -> None:
    (workspace / "a.txt").write_text("1\n")
    (workspace / "same.txt").write_text("1\n")
    _snap(workspace)
    (workspace / "a.txt").write_text("2\n")
    changes = summary.session_changes(SESSION)
    with pytest.raises(summary.UnknownPathError):
        summary.session_diff(changes, "same.txt")
    with pytest.raises(ValueError):
        summary.session_diff(changes, "../a.txt")
