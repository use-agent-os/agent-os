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
import sys
from pathlib import Path

import pytest

from agentos.acp.worktree import (
    WorktreeDirtyError,
    WorktreeError,
    WorktreeGitConfigError,
    create_worktree,
    head_commit,
    is_dirty,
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


def _append_config(repo: Path, raw: bytes) -> None:
    """Add *raw* to the repository's config as bytes: git config names are bytes."""
    with (repo / ".git" / "config").open("ab") as handle:
        handle.write(raw)


#: Names whose bytes are not UTF-8. The bad byte comes first in three of them:
#: in a UTF-8 locale git's own regex (``config --get-regexp``) matches no such
#: key, so a listing that filters with it reports no hook at all.
_UNDECODABLE_NAMES = (b"x\xff", b"\xff", b"\xffabc", b"\xc3", b"\xed\xa0\x80")
_LOCALES = ("C", "C.UTF-8", "en_US.UTF-8")


@pytest.mark.parametrize("locale", _LOCALES)
@pytest.mark.parametrize("name", _UNDECODABLE_NAMES, ids=repr)
async def test_a_hook_name_that_is_not_utf8_runs_no_git(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: bytes, locale: str
) -> None:
    """Security: a name the gateway cannot decode cannot be switched off by
    name (the override would name another hook), so its command would run on
    every ref update. The gateway refuses, when cutting and when removing,
    wherever the bad byte sits and whatever locale git runs in."""
    for key in ("LC_ALL", "LC_CTYPE", "LANG"):
        monkeypatch.setenv(key, locale)
    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo, name="acp-k", root=root)
    mark = tmp_path / "HOOKED"
    _append_config(
        repo,
        b'[hook "'
        + name
        + b'"]\n\tcommand = '
        + _touch(mark).encode()
        + b"\n\tevent = reference-transaction\n",
    )

    with pytest.raises(WorktreeGitConfigError, match="cannot be switched off"):
        await create_worktree(repo, name="acp-k2", root=root)
    assert not mark.exists()
    assert [w.name for w in list_worktrees(root)] == ["acp-k"]
    assert _git(repo, "branch", "--list", "acp-k2") == ""

    for force in (False, True):
        with pytest.raises(WorktreeGitConfigError, match="cannot be switched off"):
            await remove_worktree(info, force=force, delete_branch=True)
        assert not mark.exists()
        assert Path(info.path).exists()
        assert _git(repo, "branch", "--list", "acp-k") != ""


@pytest.mark.parametrize("locale", _LOCALES)
@pytest.mark.parametrize("name", _UNDECODABLE_NAMES, ids=repr)
async def test_a_filter_name_that_is_not_utf8_runs_no_git(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: bytes, locale: str
) -> None:
    """The same refusal for a filter driver: its name is read the same way."""
    for key in ("LC_ALL", "LC_CTYPE", "LANG"):
        monkeypatch.setenv(key, locale)
    root = worktrees_root(tmp_path / "state")
    mark = tmp_path / "FILTERED"
    filtered = _touch(mark).encode() + b"; cat"
    _append_config(
        repo,
        b'[filter "' + name + b'"]\n\tclean = ' + filtered + b"\n\tsmudge = " + filtered + b"\n",
    )
    with pytest.raises(WorktreeGitConfigError, match="cannot be switched off"):
        await create_worktree(repo, name="acp-y", root=root)
    assert not mark.exists()
    assert list_worktrees(root) == []


async def test_names_are_listed_without_gits_regex(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing asks git for every key and sorts them here: a pattern git
    matches itself depends on the locale and on the bytes of the name."""
    import agentos.acp.worktree as worktree

    seen: list[tuple[str, ...]] = []
    real = worktree._run_git

    async def spy(*args: str, **kwargs: object) -> tuple[int, str, str]:
        seen.append(args)
        return await real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(worktree, "_run_git", spy)
    _git(repo, "config", "hook.h.command", "true")
    _git(repo, "config", "filter.f.clean", "cat")
    _git(repo, "config", "user.name", "someone")
    overrides = await worktree._filter_overrides(repo)
    assert seen == [("config", "--name-only", "-z", "--list")]
    assert overrides == (
        "-c",
        "hook.h.enabled=false",
        "-c",
        "filter.f.smudge=",
        "-c",
        "filter.f.clean=",
        "-c",
        "filter.f.process=",
        "-c",
        "filter.f.required=false",
    )


async def test_hook_and_filter_names_in_valid_utf8_are_switched_off(
    repo: Path, tmp_path: Path
) -> None:
    """A name outside ASCII that is valid UTF-8 is carried as it is: the hook
    does not run, and the worktree is cut and removed."""
    mark = tmp_path / "HOOKED"
    _append_config(
        repo,
        '[hook "h\u00e9llo-\u65e5\u672c"]\n\tcommand = '.encode()
        + _touch(mark).encode()
        + b"\n\tevent = reference-transaction\n"
        + '[filter "f\u00efltre-\u65e5\u672c"]\n\tclean = '.encode()
        + _touch(mark).encode()
        + b"; cat\n",
    )
    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo, name="acp-v", root=root)
    assert (Path(info.path) / "a.txt").read_text() == "a\n"
    assert not mark.exists()
    await remove_worktree(info, delete_branch=True)
    assert not mark.exists()
    assert not Path(info.path).exists()
    assert _git(repo, "branch", "--list", "acp-v") == ""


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


@pytest.fixture
def submodule_repo(repo: Path, tmp_path: Path) -> Path:
    lib = tmp_path / "lib"
    lib.mkdir()
    _git(lib, "init", "-q", "-b", "main")
    (lib / "l.txt").write_text("l\n")
    _git(lib, "add", "l.txt")
    _git(lib, "commit", "-q", "-m", "lib")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", lib.as_posix(), "sub")
    _git(repo, "commit", "-q", "-m", "sub")
    return repo


async def test_removal_still_refuses_a_worktree_holding_a_submodule(
    submodule_repo: Path, tmp_path: Path
) -> None:
    """A checked-out submodule can hold unpushed commits. Only force may remove it."""
    repo = submodule_repo
    root = worktrees_root(tmp_path / "state")

    bare = await create_worktree(repo, name="acp-s0", root=root)
    await remove_worktree(bare)  # the submodule is not checked out there
    assert not Path(bare.path).exists()

    info = await create_worktree(repo, name="acp-s", root=root)
    path = Path(info.path)
    _git(path, "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
    assert (path / "sub" / "l.txt").exists()
    with pytest.raises(WorktreeError, match="submodule") as caught:
        await remove_worktree(info)
    assert not isinstance(caught.value, WorktreeDirtyError)
    assert path.exists()
    await remove_worktree(info, force=True)
    assert not path.exists()


async def test_missing_uninitialised_submodule_allows_eviction(
    submodule_repo: Path, tmp_path: Path
) -> None:
    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(submodule_repo, name="acp-old", root=root, cap=1)
    (Path(info.path) / "sub").rmdir()
    new = await create_worktree(submodule_repo, name="acp-new", root=root, cap=1)
    assert not Path(info.path).exists()
    assert list_worktrees(root) == [new]


@pytest.mark.parametrize("action", ["remove", "evict"])
@pytest.mark.parametrize("replacement", ["file", "symlink"])
async def test_unstaged_submodule_replacement_survives_cleanup(
    submodule_repo: Path, tmp_path: Path, action: str, replacement: str
) -> None:
    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(submodule_repo, name="acp-old", root=root, cap=1)
    sub = Path(info.path) / "sub"
    sub.rmdir()
    if replacement == "file":
        sub.write_text("new work\n")
    else:
        # A directory target catches checks that follow the symlink.
        target = tmp_path / "target"
        target.mkdir()
        try:
            sub.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("creating symlinks requires privileges on this host")
            raise

    if action == "remove":
        with pytest.raises(WorktreeDirtyError):
            await remove_worktree(info)
    else:
        with pytest.raises(WorktreeError, match="cap"):
            await create_worktree(submodule_repo, name="acp-new", root=root, cap=1)

    assert list_worktrees(root) == [info]
    if replacement == "file":
        assert sub.read_text() == "new work\n"
    else:
        assert sub.is_symlink() and sub.samefile(target)
    assert await is_dirty(info.path)
    await remove_worktree(info, force=True)
    assert not Path(info.path).exists()


def _sparse_repo(repo: Path) -> None:
    for name in ("in/a.txt", "out/b.txt"):
        (repo / name).parent.mkdir()
        (repo / name).write_text("committed\n")
    _git(repo, "add", "in", "out")
    _git(repo, "commit", "-q", "-m", "dirs")


_SPARSE_MODES = {
    "cone": ("--cone", "in"),
    "no-cone": ("--no-cone", "/in/"),
    "sparse-index": ("--cone", "--sparse-index", "in"),
}


@pytest.mark.parametrize("mode", sorted(_SPARSE_MODES))
async def test_removal_refuses_an_edit_outside_the_sparse_patterns(
    repo: Path, tmp_path: Path, mode: str
) -> None:
    """A tracked file outside a sparse checkout's patterns carries the
    skip-worktree bit, and a status that trusts the bit does not see it
    written back with new content. git's own removal check saw it."""
    _sparse_repo(repo)
    root = worktrees_root(tmp_path / "state")

    clean = await create_worktree(repo, name="acp-sc", root=root)
    _git(Path(clean.path), "sparse-checkout", "set", *_SPARSE_MODES[mode])
    assert not (Path(clean.path) / "out").exists()
    await remove_worktree(clean)  # sparse and clean: still removed
    assert not Path(clean.path).exists()

    info = await create_worktree(repo, name="acp-se", root=root)
    path = Path(info.path)
    _git(path, "sparse-checkout", "set", *_SPARSE_MODES[mode])
    (path / "out").mkdir()
    (path / "out" / "b.txt").write_text("the harness's edit\n")

    with pytest.raises(WorktreeDirtyError):
        await remove_worktree(info)
    assert (path / "out" / "b.txt").read_text() == "the harness's edit\n"
    assert info.name in [w.name for w in list_worktrees(root)]
    report = await worktree_report(info.to_dict())
    assert report is not None
    assert report["uncommitted"] == 1
    assert "1 file changed" in report["diff_stat"]

    await remove_worktree(info, force=True)
    assert not path.exists()


async def test_eviction_keeps_an_edit_outside_the_sparse_patterns(
    repo: Path, tmp_path: Path
) -> None:
    """At the cap the oldest clean worktree goes: one whose only change is
    outside its sparse patterns is not clean, so the new one is refused."""
    _sparse_repo(repo)
    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo, name="acp-e1", root=root, cap=1)
    path = Path(info.path)
    _git(path, "sparse-checkout", "set", "in")
    (path / "out").mkdir()
    (path / "out" / "b.txt").write_text("the harness's edit\n")

    with pytest.raises(WorktreeError, match="cap"):
        await create_worktree(repo, name="acp-e2", root=root, cap=1)
    assert (path / "out" / "b.txt").read_text() == "the harness's edit\n"
    assert [w.name for w in list_worktrees(root)] == ["acp-e1"]

    (path / "out" / "b.txt").write_text("committed\n")  # as committed: clean again
    await create_worktree(repo, name="acp-e2", root=root, cap=1)
    assert not path.exists()
    assert [w.name for w in list_worktrees(root)] == ["acp-e2"]


async def test_removal_refuses_an_edit_under_a_skip_worktree_bit_and_keeps_the_bit(
    repo: Path, tmp_path: Path
) -> None:
    """The same bit set by hand, with no sparse checkout: the edit is seen,
    and the gateway's check does not rewrite the worktree's index."""
    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo, name="acp-sk", root=root)
    path = Path(info.path)
    _git(path, "update-index", "--skip-worktree", "a.txt")
    (path / "a.txt").write_text("local only\n")

    report = await worktree_report(info.to_dict())
    assert report is not None and report["uncommitted"] == 1
    with pytest.raises(WorktreeDirtyError):
        await remove_worktree(info)
    assert (path / "a.txt").read_text() == "local only\n"
    assert _git(path, "ls-files", "-t") == "S a.txt"


async def test_private_status_and_diff_run_no_filter_or_hook_in_a_sparse_worktree(
    repo: Path, tmp_path: Path
) -> None:
    """Security: reading a sparse worktree's files back does not bring the
    repository's filters or hooks into the gateway's status and diff."""
    _sparse_repo(repo)
    info = await create_worktree(repo, name="acp-sf", root=worktrees_root(tmp_path / "state"))
    path = Path(info.path)
    _git(path, "sparse-checkout", "set", "in")
    mark = tmp_path / "RAN"
    _plant_clean_filter(path, mark)
    _git(path, "config", "hook.h.command", _touch(mark))
    _git(path, "config", "hook.h.event", "reference-transaction")
    os.utime(path / "in" / "a.txt", (900_000_000, 900_000_000))
    _git(path, "status", "--porcelain")  # the filter does run for git
    assert mark.exists()
    mark.unlink()
    (path / "out").mkdir()
    (path / "out" / "b.txt").write_text("the harness's edit\n")

    report = await worktree_report(info.to_dict())
    assert report is not None and report["uncommitted"] == 1
    with pytest.raises(WorktreeDirtyError):
        await remove_worktree(info)
    assert not mark.exists()


def _lib_commit(tmp_path: Path) -> str:
    lib = tmp_path / "lib"
    lib.mkdir()
    _git(lib, "init", "-q", "-b", "main")
    (lib / "l.txt").write_text("l\n")
    _git(lib, "add", "l.txt")
    _git(lib, "commit", "-q", "-m", "lib")
    return _git(lib, "rev-parse", "HEAD")


async def test_removal_refuses_a_staged_gitlink_with_no_submodule_checked_out(
    repo: Path, tmp_path: Path
) -> None:
    """A gitlink added, moved or dropped in the index is an uncommitted
    change, with or without a submodule on disk. The gateway's status stays
    out of submodules, so the index is compared with HEAD separately."""
    commit = _lib_commit(tmp_path)
    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo, name="acp-g", root=root, cap=1)
    path = Path(info.path)
    _git(path, "update-index", "--add", "--cacheinfo", f"160000,{commit},sub")

    with pytest.raises(WorktreeDirtyError):
        await remove_worktree(info)
    assert path.exists()
    with pytest.raises(WorktreeError, match="cap"):
        await create_worktree(repo, name="acp-g2", root=root, cap=1)
    assert path.exists()

    _git(path, "commit", "-q", "-m", "gitlink")  # committed: nothing staged
    _git(path, "rm", "-q", "--cached", "sub")  # and dropped again, in the index only
    with pytest.raises(WorktreeDirtyError):
        await remove_worktree(info)
    assert path.exists()

    _git(path, "reset", "-q")
    await remove_worktree(info)
    assert not path.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="git arguments are not bytes there")
async def test_removal_refuses_a_gitlink_whose_path_is_not_utf8(repo: Path, tmp_path: Path) -> None:
    """A committed gitlink at a path the gateway cannot decode: whether a
    submodule is checked out there cannot be asked, so removal takes it for
    one. ``force`` still removes."""
    commit = _lib_commit(tmp_path)
    info = await create_worktree(repo, name="acp-b", root=worktrees_root(tmp_path / "state"))
    path = Path(info.path)
    entry = f"160000,{commit},".encode() + b"s\xff"
    env = {**os.environ, **_GIT_ENV}
    subprocess.run(
        [b"git", b"update-index", b"--add", b"--cacheinfo", entry], cwd=path, env=env, check=True
    )
    _git(path, "commit", "-q", "-m", "gitlink")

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


def _plant_hook_before(
    monkeypatch: pytest.MonkeyPatch, repo: Path, mark: Path, command: tuple[str, ...]
) -> list[bool]:
    """Name a hook for every ref update in the shared config, after the gateway
    read it and right before git starts *command*."""
    from agentos.acp import worktree

    run = worktree._run_git
    planted: list[bool] = []

    async def plant_then_run(*args, cwd, env=None):
        if not planted and any(
            args[i : i + len(command)] == command for i in range(len(args) - len(command) + 1)
        ):
            planted.append(True)
            _git(repo, "config", "hook.late.command", _touch(mark))
            for event in ("reference-transaction", "post-checkout", "post-index-change"):
                _git(repo, "config", "--add", "hook.late.event", event)
            _git(repo, "branch", "probe")
            if not mark.exists():
                pytest.skip("this git runs no hooks named in the config")
            mark.unlink()
        return await run(*args, cwd=cwd, env=env)

    monkeypatch.setattr(worktree, "_run_git", plant_then_run)
    return planted


def _need_symlinks(tmp_path: Path) -> None:
    try:
        (tmp_path / "probe-link").symlink_to(tmp_path)
    except OSError:
        pytest.skip("no symlinks here: the documented limit")


async def test_cutting_a_worktree_runs_no_hook_added_after_the_check(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _need_symlinks(tmp_path)
    mark = tmp_path / "HOOKED"
    planted = _plant_hook_before(monkeypatch, repo, mark, ("worktree", "add"))
    info = await create_worktree(repo, name="acp-l", root=worktrees_root(tmp_path / "state"))

    assert planted
    assert not mark.exists()
    monkeypatch.undo()
    assert _git(Path(info.path), "symbolic-ref", "HEAD") == "refs/heads/acp-l"


@pytest.mark.parametrize("force", [False, True])
async def test_deleting_the_branch_runs_no_hook_added_after_the_check(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, force: bool
) -> None:
    _need_symlinks(tmp_path)
    info = await create_worktree(repo, name="acp-l", root=worktrees_root(tmp_path / "state"))
    mark = tmp_path / "HOOKED"
    planted = _plant_hook_before(monkeypatch, repo, mark, ("branch", "-D" if force else "-d"))
    await remove_worktree(info, force=force, delete_branch=True)

    assert planted
    assert not mark.exists()
    assert _run(repo, "rev-parse", "--verify", "refs/heads/acp-l").returncode != 0


@pytest.mark.parametrize(
    "command",
    [
        ("rev-parse", "--show-toplevel"),
        ("rev-parse", "--git-common-dir"),
        ("worktree", "remove"),
        ("worktree", "prune"),
        ("branch", "--merged"),
        ("merge-base",),
        ("rev-list",),
    ],
    ids=" ".join,
)
async def test_the_calls_left_on_the_repository_config_run_no_hook(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    """They update no ref, so a hook added right before one of them stays idle."""
    from agentos.acp import worktree

    root = worktrees_root(tmp_path / "state")
    mark = tmp_path / "HOOKED"
    old = await create_worktree(repo, name="acp-old", root=root)
    planted = _plant_hook_before(monkeypatch, repo, mark, command)
    await worktree._merged_branches(str(repo))
    await worktree_report(old.to_dict())
    await create_worktree(repo, name="acp-new", root=root)
    await remove_worktree(old)
    await worktree._git("worktree", "prune", cwd=repo)

    assert planted
    assert not mark.exists()


@pytest.mark.parametrize("init", [(), ("--object-format=sha256",), ("--ref-format=reftable",)])
@pytest.mark.parametrize("packed", [False, True])
async def test_the_repository_is_as_git_itself_would_leave_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, init: tuple[str, ...], packed: bool
) -> None:
    """Cut and delete, next to the same commands run by hand: the same upstream,
    per-worktree settings, sparse patterns, reflog and refs."""
    for key, value in _GIT_ENV.items():
        monkeypatch.setenv(key, value)
    for key in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(key, "1700000000 +0000")  # the same commit in both
    states = []
    for who in ("gateway", "hand"):
        base = tmp_path / who
        repo = base / "repo"
        repo.mkdir(parents=True)
        if _run(repo, "init", "-q", "-b", "main", *init).returncode:
            pytest.skip("this git has no such repository format")
        (repo / "in").mkdir()
        (repo / "in" / "a.txt").write_text("a\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "init")
        _git(repo, "remote", "add", "origin", "https://example.invalid/r.git")
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(repo, "config", "alias.odd", 'a "b" \\c\n#d ')
        _git(repo, "sparse-checkout", "set", "in")
        _git(repo, "config", "--worktree", "user.name", "per worktree")
        if packed:
            _git(repo, "pack-refs", "--all")
        path = base / "root" / "x"
        if who == "gateway":
            info = await create_worktree(
                repo, name="acp-x", root=base / "root", base_ref="origin/main"
            )
            path = Path(info.path)
        else:
            _git(repo, "worktree", "add", "-q", "-b", "acp-x", str(path), "origin/main")
        git_dir = Path(_git(path, "rev-parse", "--absolute-git-dir"))
        assert git_dir.parent == (repo / ".git" / "worktrees").resolve()
        cut = (
            _git(repo, "config", "--local", "--list"),
            _git(path, "config", "--worktree", "--list"),
            (git_dir / "info" / "sparse-checkout").read_text(),
            _git(repo, "for-each-ref"),
            _git(repo, "reflog", "show", "--format=%gn %gs", "acp-x"),
            _git(path, "status", "--porcelain", "--branch"),
        )
        if who == "gateway":
            await remove_worktree(info, delete_branch=True)
        else:
            _git(repo, "worktree", "remove", str(path))
            _git(repo, "branch", "-d", "acp-x")
        gone = (_git(repo, "config", "--local", "--list"), _git(repo, "for-each-ref"))
        assert "acp-x" not in "".join(gone)
        _git(repo, "fsck")
        states.append((cut, gone))
    assert states[0] == states[1]
    assert "branch.acp-x.merge=refs/heads/main" in states[0][0][0]


async def test_a_worktree_cut_from_a_linked_worktree_starts_at_its_head(
    repo: Path, tmp_path: Path
) -> None:
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
    _git(linked, "commit", "-q", "--allow-empty", "-m", "side")
    info = await create_worktree(linked, name="acp-s", root=worktrees_root(tmp_path / "state"))
    assert await head_commit(info.path) == _git(linked, "rev-parse", "HEAD")


async def test_without_symlinks_the_calls_still_work(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.acp import worktree

    monkeypatch.setattr(worktree, "_link_git_dir", lambda *_args: False)
    info = await create_worktree(repo, name="acp-w", root=worktrees_root(tmp_path / "state"))
    assert (Path(info.path) / "a.txt").is_file()
    await remove_worktree(info, delete_branch=True)
    assert _git(repo, "branch", "--list", "acp-w") == ""
