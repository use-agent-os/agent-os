"""The gateway's git calls that need the repository's real git directory.

A harness can write the git directory its managed worktree shares, at any
moment: between the gateway reading the config and git reading it again. These
tests plant what it could write there and prove, with a marker file, that no
command the config names runs in the gateway's removal, branch and history
calls (#4284).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from agentos.acp.worktree import (
    WorktreeDirtyError,
    WorktreeError,
    WorktreeGitConfigError,
    create_worktree,
    head_commit,
    list_worktrees,
    remove_worktree,
    worktree_report,
    worktrees_root,
)

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **_GIT_ENV}
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)


def _git(cwd: Path, *args: str) -> str:
    done = _run(cwd, *args)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _touch(mark: Path) -> str:
    return f"touch '{mark.as_posix()}'"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key, value in _GIT_ENV.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("a\n")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _plant_clean_filter(worktree: Path, mark: Path) -> None:
    """Name a clean filter in the shared config and switch it on for every path."""
    _git(worktree, "config", "filter.x.clean", f"{_touch(mark)}; cat")
    common = Path(_git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    (common / "info").mkdir(exist_ok=True)
    (common / "info" / "attributes").write_text("* filter=x\n")


async def test_removal_runs_no_filter_added_after_the_gateways_check(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Security: a clean filter that enters the shared config after the gateway
    read it, right before ``git worktree remove`` starts, does not run. git's
    own cleanliness check in the worktree used to run it."""
    from agentos.acp import worktree

    info = await create_worktree(repo, name="acp-r", root=worktrees_root(tmp_path / "state"))
    path = Path(info.path)
    mark = tmp_path / "CLEANED"
    run = worktree._run_git
    planted: list[bool] = []

    async def plant_then_run(*args, cwd, env=None):
        if "worktree" in args and "remove" in args and not planted:
            planted.append(True)
            _plant_clean_filter(path, mark)
            # Same content, another time: git reads the file through the filter.
            os.utime(path / "a.txt", (900_000_000, 900_000_000))
            _git(path, "status", "--porcelain")  # the filter does run for git
            assert mark.exists()
            mark.unlink()
            os.utime(path / "a.txt", (1_000_000_000, 1_000_000_000))
        return await run(*args, cwd=cwd, env=env)

    monkeypatch.setattr(worktree, "_run_git", plant_then_run)
    await remove_worktree(info)

    assert planted
    assert not mark.exists()
    assert not path.exists()
    assert str(path) not in _git(repo, "worktree", "list", "--porcelain")


async def test_config_named_hooks_do_not_run_when_the_gateway_updates_refs(
    repo: Path, tmp_path: Path
) -> None:
    """Security: a hook the config names (``hook.<name>.command``, git 2.54 and
    later) is not under ``core.hooksPath``, so it is switched off by name."""
    mark = tmp_path / "HOOKED"
    _git(repo, "config", "hook.h.command", _touch(mark))
    for event in ("reference-transaction", "post-checkout"):
        _git(repo, "config", "--add", "hook.h.event", event)
    _git(repo, "branch", "probe")
    if not mark.exists():
        pytest.skip("this git runs no hooks named in the config")
    mark.unlink()

    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo, name="acp-h", root=root)
    assert not mark.exists()
    await remove_worktree(info, delete_branch=True)
    assert not mark.exists()
    assert _git(repo, "branch", "--list", "acp-h") == ""
    info = await create_worktree(repo, name="acp-h", root=root)
    await remove_worktree(info, force=True, delete_branch=True)
    assert not mark.exists()
    assert _git(repo, "branch", "--list", "acp-h") == ""


async def test_a_hook_name_that_cannot_be_switched_off_runs_no_git(
    repo: Path, tmp_path: Path
) -> None:
    """Fail closed, as for a filter: ``-c`` cannot carry a name with ``=`` in it."""
    root = worktrees_root(tmp_path / "state")
    config = repo / ".git" / "config"
    config.write_text(config.read_text() + '[hook "a=b"]\n\tcommand = true\n')
    with pytest.raises(WorktreeGitConfigError, match="cannot be switched off"):
        await create_worktree(repo, name="acp-n", root=root)
    assert list_worktrees(root) == []


async def test_a_planted_promisor_remote_is_never_fetched_from(repo: Path, tmp_path: Path) -> None:
    """Security: a ref naming an object the repository lacks makes git fetch it
    from a promisor remote, through the program ``remote.<name>.uploadpack``
    names. The gateway's git calls fetch nothing."""
    info = await create_worktree(repo, name="acp-l", root=worktrees_root(tmp_path / "state"))
    mark = tmp_path / "FETCHED"
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "config", "core.repositoryformatversion", "1")
    _git(repo, "config", "extensions.partialClone", "origin")
    _git(repo, "config", "remote.origin.promisor", "true")
    _git(repo, "config", "remote.origin.url", (tmp_path / "nowhere").as_posix())
    _git(repo, "config", "remote.origin.uploadpack", f"{_touch(mark)};")
    ghost = "1" * len(head)
    (repo / ".git" / "refs" / "heads" / "acp-l").write_text(ghost + "\n")
    _run(repo, "merge-base", "HEAD", "acp-l")  # git itself fetches, and runs it
    assert mark.exists()
    mark.unlink()

    report = await worktree_report(info.to_dict())
    assert report is not None and report["commits"] == 0
    with pytest.raises(WorktreeError):
        await head_commit(info.path)
    assert not mark.exists()
    await remove_worktree(info, force=True, delete_branch=True)
    assert not mark.exists()
    assert not Path(info.path).exists()


# ── Removal keeps what git's own check refused ───────────────────────────────


async def test_removal_still_refuses_modified_and_untracked_files(
    repo: Path, tmp_path: Path
) -> None:
    root = worktrees_root(tmp_path / "state")
    edited = await create_worktree(repo, name="acp-m", root=root)
    (Path(edited.path) / "a.txt").write_text("changed\n")
    added = await create_worktree(repo, name="acp-u", root=root)
    (Path(added.path) / "new.txt").write_text("new\n")
    for info in (edited, added):
        with pytest.raises(WorktreeDirtyError):
            await remove_worktree(info)
        assert Path(info.path).exists()
        assert info.name in [w.name for w in list_worktrees(root)]
    await remove_worktree(edited, force=True)
    assert not Path(edited.path).exists()


async def test_removal_still_refuses_a_worktree_holding_a_submodule(
    repo: Path, tmp_path: Path
) -> None:
    """git refuses to remove a worktree with a checked-out submodule (its
    repository, unpushed commits included, lives in the worktree's git
    directory). The gateway's check keeps that, and ``force`` still removes."""
    lib = tmp_path / "lib"
    lib.mkdir()
    _git(lib, "init", "-q", "-b", "main")
    (lib / "l.txt").write_text("l\n")
    _git(lib, "add", "l.txt")
    _git(lib, "commit", "-q", "-m", "lib")
    allow = ("-c", "protocol.file.allow=always")
    _git(repo, *allow, "submodule", "add", "-q", lib.as_posix(), "sub")
    _git(repo, "commit", "-q", "-m", "sub")
    root = worktrees_root(tmp_path / "state")

    bare = await create_worktree(repo, name="acp-s0", root=root)
    await remove_worktree(bare)  # the submodule is not checked out there
    assert not Path(bare.path).exists()

    info = await create_worktree(repo, name="acp-s", root=root)
    path = Path(info.path)
    _git(path, *allow, "submodule", "update", "-q", "--init")
    assert (path / "sub" / "l.txt").exists()
    with pytest.raises(WorktreeError, match="submodule") as caught:
        await remove_worktree(info)
    assert not isinstance(caught.value, WorktreeDirtyError)
    assert path.exists()
    await remove_worktree(info, force=True)
    assert not path.exists()


async def test_a_worktree_deleted_by_hand_is_pruned(repo: Path, tmp_path: Path) -> None:
    import shutil

    info = await create_worktree(repo, name="acp-p", root=worktrees_root(tmp_path / "state"))
    shutil.rmtree(info.path)
    await remove_worktree(info, delete_branch=True)
    assert Path(info.path).name not in _git(repo, "worktree", "list", "--porcelain")
    assert _git(repo, "branch", "--list", "acp-p") == ""
