"""The shadow-git store: snapshot, dedupe, diff, restore, caps, pruning."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from agentos.checkpoints.store import (
    CheckpointError,
    CheckpointStore,
    WorkspaceTooLargeError,
    list_checkpoints,
    prune_all,
    store_key,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _snap(store: CheckpointStore, session: str = "s1", turn: int = 1, **kw: object):
    return store.snapshot(session=session, turn=turn, tool="write_file", **kw)  # type: ignore[arg-type]


def test_snapshot_records_metadata_and_dedupes(workspace: Path, make_store) -> None:
    (workspace / "a.txt").write_text("one")
    store = make_store()

    first = _snap(store, files=["a.txt"], detail="  edit\n a ")

    assert first is not None
    assert (first.session, first.turn, first.tool) == ("s1", 1, "write_file")
    assert first.files == ("a.txt",)
    assert first.detail == "edit a"
    assert first.reason == "pre-tool"
    assert abs(first.created - time.time()) < 60
    assert _snap(store) is None  # nothing changed since

    (workspace / "a.txt").write_text("two")
    assert _snap(store, turn=2) is not None
    assert [c.turn for c in store.list(session="s1")] == [2, 1]


def test_dedupe_is_per_session(workspace: Path, make_store) -> None:
    (workspace / "a.txt").write_text("one")
    store = make_store()
    assert _snap(store, session="s1") is not None
    assert _snap(store, session="s2") is not None  # s2 still gets its own rollback point
    assert [c.session for c in store.list()] == ["s2", "s1"] or len(store.list()) == 2
    assert len(store.list(session="s1")) == 1


def test_restore_reverts_modified_deleted_and_created_files(workspace: Path, make_store) -> None:
    (workspace / "keep.txt").write_text("keep")
    (workspace / "edit.txt").write_text("before")
    (workspace / "gone.txt").write_text("gone")
    (workspace / "pkg").mkdir()
    (workspace / "pkg" / "mod.py").write_text("x = 1\n")
    store = make_store()
    cp = _snap(store)
    assert cp is not None

    (workspace / "edit.txt").write_text("after")
    (workspace / "gone.txt").unlink()
    (workspace / "pkg" / "mod.py").unlink()
    (workspace / "new").mkdir()
    (workspace / "new" / "file.txt").write_text("created later")

    result = store.restore(cp)

    assert (workspace / "edit.txt").read_text() == "before"
    assert (workspace / "gone.txt").read_text() == "gone"
    assert (workspace / "pkg" / "mod.py").read_text() == "x = 1\n"
    assert (workspace / "keep.txt").read_text() == "keep"
    assert not (workspace / "new").exists()  # file and its now-empty directory are gone
    assert sorted(result.restored) == ["edit.txt", "gone.txt", "pkg/mod.py"]
    assert result.deleted == ("new/file.txt",)


def test_restore_takes_a_checkpoint_first_so_it_can_be_undone(workspace: Path, make_store) -> None:
    (workspace / "a.txt").write_text("v1")
    store = make_store()
    cp = _snap(store)
    assert cp is not None
    (workspace / "a.txt").write_text("v2")
    (workspace / "b.txt").write_text("extra")

    result = store.restore(cp)
    assert result.undo is not None and result.undo.reason == "pre-restore"
    assert (workspace / "a.txt").read_text() == "v1"
    assert not (workspace / "b.txt").exists()

    store.restore(result.undo)  # the undo of the undo
    assert (workspace / "a.txt").read_text() == "v2"
    assert (workspace / "b.txt").read_text() == "extra"


def test_restore_single_path_leaves_the_rest_alone(workspace: Path, make_store) -> None:
    (workspace / "a.txt").write_text("a1")
    (workspace / "b.txt").write_text("b1")
    (workspace / "d").mkdir()
    (workspace / "d" / "c.txt").write_text("c1")
    store = make_store()
    cp = _snap(store)
    assert cp is not None
    for name in ("a.txt", "b.txt", "d/c.txt"):
        (workspace / name).write_text("changed", encoding="utf-8")

    store.restore(cp, "a.txt")
    assert (workspace / "a.txt").read_text() == "a1"
    assert (workspace / "b.txt").read_text() == "changed"

    store.restore(cp, "d")  # a directory prefix
    assert (workspace / "d" / "c.txt").read_text() == "c1"
    assert (workspace / "b.txt").read_text() == "changed"


def test_restore_when_nothing_differs_is_a_no_op(workspace: Path, make_store) -> None:
    (workspace / "a.txt").write_text("v1")
    store = make_store()
    cp = _snap(store)
    assert cp is not None
    result = store.restore(cp)
    assert result.restored == () and result.deleted == ()


def test_diff_shows_changes_since_the_checkpoint(workspace: Path, make_store) -> None:
    (workspace / "a.txt").write_text("alpha\n")
    store = make_store()
    cp = _snap(store)
    assert cp is not None
    assert store.diff(cp).strip() == ""

    (workspace / "a.txt").write_text("beta\n")
    (workspace / "n.txt").write_text("new\n")
    text = store.diff(cp)
    assert "a.txt" in text and "-alpha" in text and "+beta" in text and "n.txt" in text
    only = store.diff(cp, "n.txt")
    assert "n.txt" in only and "a.txt" not in only
    assert "a.txt" in store.diff(cp, stat_only=True) and "+beta" not in store.diff(
        cp, stat_only=True
    )
    assert len(store.diff(cp, max_chars=40)) < 100


def run_git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_users_own_git_repository_is_never_touched(workspace: Path, make_store) -> None:
    run_git(workspace, "init", "-q")
    (workspace / "a.txt").write_text("one")
    run_git(workspace, "add", "a.txt")
    run_git(workspace, "commit", "-qm", "init")
    head = run_git(workspace, "rev-parse", "HEAD")
    status = run_git(workspace, "status", "--porcelain")
    git_files = sorted(p.name for p in (workspace / ".git").iterdir())
    store = make_store()

    cp = _snap(store)
    assert cp is not None
    (workspace / "a.txt").write_text("two")
    store.restore(cp)

    assert (workspace / "a.txt").read_text() == "one"
    assert run_git(workspace, "rev-parse", "HEAD") == head
    assert run_git(workspace, "status", "--porcelain") == status
    assert sorted(p.name for p in (workspace / ".git").iterdir()) == git_files
    assert ".git" not in {p.split("/")[0] for p in _tracked(store)}


def _tracked(store: CheckpointStore) -> list[str]:
    return [p for p in store._git("ls-files", "-z").decode().split("\0") if p]  # noqa: SLF001


def test_ignored_and_dependency_directories_are_skipped(workspace: Path, make_store) -> None:
    (workspace / ".gitignore").write_text("secret.log\n")
    (workspace / "secret.log").write_text("s")
    (workspace / "keep.txt").write_text("k")
    for directory in ("node_modules", ".venv", "__pycache__"):
        (workspace / directory).mkdir()
        (workspace / directory / "junk.bin").write_text("junk")
    store = make_store()

    cp = _snap(store)
    assert cp is not None
    tracked = set(_tracked(store))

    assert {"keep.txt", ".gitignore"} <= tracked
    assert not any(t.startswith(("node_modules", ".venv", "__pycache__")) for t in tracked)
    assert "secret.log" not in tracked
    (workspace / "node_modules" / "junk.bin").write_text("changed")
    assert _snap(store) is None  # excluded directories do not trigger snapshots


def test_works_in_a_plain_non_git_workspace_with_odd_names(workspace: Path, make_store) -> None:
    names = ["spaced name.txt", "ünïcode-файл.txt", "dir with space/inner.txt", "-dash.txt"]
    for name in names:
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(name, encoding="utf-8")
    store = make_store()
    cp = _snap(store)
    assert cp is not None
    for name in names:
        (workspace / name).write_text("changed", encoding="utf-8")

    store.restore(cp)

    for name in names:
        assert (workspace / name).read_text(encoding="utf-8") == name


def test_oversize_files_are_left_out_and_stay_untouched(workspace: Path, make_store) -> None:
    (workspace / "small.txt").write_text("s1")
    (workspace / "big.bin").write_bytes(b"x" * 5000)
    store = make_store(max_file_bytes=1000)
    cp = _snap(store)
    assert cp is not None
    assert set(_tracked(store)) == {"small.txt"}

    (workspace / "small.txt").write_text("s2")
    (workspace / "big.bin").write_bytes(b"y" * 5000)
    store.restore(cp)
    assert (workspace / "small.txt").read_text() == "s1"
    assert (workspace / "big.bin").read_bytes() == b"y" * 5000  # not ours to roll back


def test_file_that_grows_past_the_cap_is_dropped_from_later_snapshots(
    workspace: Path, make_store
) -> None:
    (workspace / "grow.txt").write_text("tiny")
    store = make_store(max_file_bytes=100)
    assert _snap(store) is not None
    (workspace / "grow.txt").write_text("z" * 500)
    assert _snap(store, turn=2) is not None
    assert "grow.txt" not in _tracked(store)


def test_too_many_files_or_bytes_raises_without_snapshotting(workspace: Path, make_store) -> None:
    for i in range(6):
        (workspace / f"f{i}.txt").write_text("x" * 10)
    with pytest.raises(WorkspaceTooLargeError, match="more than 3 files"):
        _snap(make_store(max_files=3))
    with pytest.raises(WorkspaceTooLargeError, match="MiB"):
        _snap(make_store(max_total_bytes=20))
    assert make_store().list() == []


def test_symlinks_inside_the_workspace_are_not_followed(workspace: Path, make_store) -> None:
    outside = workspace.parent / "outside.txt"
    outside.write_text("outside")
    try:
        os.symlink(outside, workspace / "link.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    store = make_store()
    cp = _snap(store)
    assert cp is not None
    outside.write_text("outside changed")
    (workspace / "link.txt").unlink()
    store.restore(cp)
    assert (workspace / "link.txt").is_symlink()
    assert outside.read_text() == "outside changed"  # the target was never written through


def test_list_checkpoints_spans_workspaces_and_filters(tmp_path: Path) -> None:
    roots = []
    for name in ("w1", "w2"):
        root = tmp_path / name
        root.mkdir()
        (root / "f.txt").write_text(name)
        roots.append(root)
    CheckpointStore(roots[0]).snapshot(session="a", turn=1, tool="write_file")
    CheckpointStore(roots[1]).snapshot(session="b", turn=1, tool="exec_command")

    assert {cp.session for _, cp in list_checkpoints()} == {"a", "b"}
    assert [cp.session for _, cp in list_checkpoints(session="b")] == ["b"]
    assert [cp.session for _, cp in list_checkpoints(root=roots[0])] == ["a"]
    assert store_key(roots[0]) != store_key(roots[1])


def test_prune_by_age_and_count(workspace: Path, make_store) -> None:
    store = make_store(retention_days=1, max_per_workspace=2)
    for turn in range(1, 5):
        (workspace / "a.txt").write_text(f"v{turn}")
        assert _snap(store, turn=turn) is not None
    store._last_prune = {}  # noqa: SLF001 - prune is rate limited; call it directly below

    assert store.prune() == 2  # cap: the two oldest go
    assert [c.turn for c in store.list()] == [4, 3]

    assert store.prune(now=time.time() + 3 * 86400) == 2  # everything is now too old
    assert not store.dir.exists()
    assert prune_all() == 0


def test_prune_keeps_restorable_objects(workspace: Path, make_store) -> None:
    store = make_store(max_per_workspace=1)
    (workspace / "a.txt").write_text("v1")
    _snap(store, turn=1)
    (workspace / "a.txt").write_text("v2")
    newest = _snap(store, turn=2)
    assert newest is not None
    store.prune()
    (workspace / "a.txt").write_text("v3")
    store.restore(newest)  # gc must not have eaten the surviving checkpoint
    assert (workspace / "a.txt").read_text() == "v2"


def test_missing_git_is_reported_not_raised_by_the_service(
    workspace: Path, make_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_store()
    monkeypatch.setattr("agentos.checkpoints.store.shutil.which", lambda _name: None)
    with pytest.raises(CheckpointError, match="git is not installed"):
        _snap(store)


def test_a_new_repository_inside_the_workspace_does_not_stop_checkpoints(
    workspace: Path, make_store
) -> None:
    (workspace / "a.txt").write_text("one")
    nested = workspace / "new app"
    nested.mkdir()
    (nested / "inner.txt").write_text("inner")
    run_git(nested, "init", "-q")
    store = make_store()

    cp = _snap(store)  # git refuses to add a repository without a commit
    assert cp is not None
    assert _tracked(store) == ["a.txt"]

    (workspace / "a.txt").write_text("two")
    (nested / "inner.txt").write_text("changed")
    store.restore(cp)
    assert (workspace / "a.txt").read_text() == "one"
    assert (nested / "inner.txt").read_text() == "changed"  # has its own history

    # The same once it has a commit.
    run_git(nested, "add", "-A")
    run_git(nested, "commit", "-qm", "init")
    assert store.current_tree() == cp.tree
    store.restore(cp)
    assert (nested / "inner.txt").read_text() == "changed"


def test_a_repository_recorded_by_an_older_version_is_dropped(workspace: Path, make_store) -> None:
    (workspace / "a.txt").write_text("one")
    nested = workspace / "lib"
    nested.mkdir()
    run_git(nested, "init", "-q")
    run_git(nested, "commit", "-q", "--allow-empty", "-m", "init")
    store = make_store()
    store._ensure_repo()  # noqa: SLF001
    store._git("add", "-A")  # noqa: SLF001 - what a snapshot used to do
    assert _tracked(store) == ["a.txt", "lib"]

    (nested / ".git").rename(workspace.parent / "old.git")  # read-only files on Windows
    run_git(nested, "init", "-q")
    assert _snap(store) is not None
    assert _tracked(store) == ["a.txt"]


@pytest.mark.parametrize("path", [None, "conf"])
def test_restore_keeps_a_file_the_checkpoint_ignored(
    workspace: Path, make_store, path: str | None
) -> None:
    (workspace / ".gitignore").write_text(".env\nlocal/\n!keep.env\n")
    (workspace / "conf" / "local").mkdir(parents=True)
    (workspace / "conf" / ".env").write_text("KEY=1")
    (workspace / "conf" / "local" / "é.txt").write_text("mine")
    store = make_store()
    cp = _snap(store)
    assert cp is not None
    assert _tracked(store) == [".gitignore"]

    (workspace / ".gitignore").write_text("")
    (workspace / "conf" / "new.txt").write_text("new")
    result = store.restore(cp, path)

    assert result.deleted == ("conf/new.txt",)
    assert (workspace / "conf" / ".env").read_text() == "KEY=1"
    assert (workspace / "conf" / "local" / "é.txt").read_text() == "mine"
    assert (workspace / ".gitignore").read_text() == ("" if path else ".env\nlocal/\n!keep.env\n")


def test_restore_keeps_a_file_that_was_over_the_cap(workspace: Path, make_store) -> None:
    (workspace / "a.txt").write_text("one")
    store = make_store(max_file_bytes=100)
    before = _snap(store)
    assert before is not None
    (workspace / "dätä.log").write_text("x" * 500)
    cp = _snap(store, turn=2)  # the same tree, but there is a file it does not hold
    assert cp is not None and cp.tree == before.tree
    assert _snap(store, turn=3) is None

    (workspace / "dätä.log").write_text("short")
    (workspace / "new.txt").write_text("new")
    result = store.restore(cp)

    assert result.deleted == ("new.txt",)
    assert (workspace / "dätä.log").read_text() == "short"


def test_restore_keeps_the_files_of_a_folder_that_was_a_repository(
    workspace: Path, make_store
) -> None:
    (workspace / "a.txt").write_text("one")
    nested = workspace / "app"
    nested.mkdir()
    (nested / "inner.txt").write_text("inner")
    run_git(nested, "init", "-q")
    store = make_store()
    cp = _snap(store)
    assert cp is not None

    (nested / ".git").rename(workspace.parent / "old.git")  # read-only files on Windows
    (workspace / "app2").mkdir()
    (workspace / "app2" / "new.txt").write_text("new")
    result = store.restore(cp)

    assert result.deleted == ("app2/new.txt",)
    assert (nested / "inner.txt").read_text() == "inner"
