"""Managed git worktrees (real git, temporary repositories, no network)."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
from pathlib import Path

import pytest

from agentos.acp.worktree import (
    WorktreeDirtyError,
    WorktreeError,
    _shell_quote,
    create_worktree,
    find_worktree,
    list_worktrees,
    remove_worktree,
    repo_fingerprint,
    validate_worktree_name,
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


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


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


async def test_create_list_find_remove(repo: Path, tmp_path: Path) -> None:
    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo / ".", name="feature/x", root=root)
    path = Path(info.path)
    assert path.is_dir() and (path / "a.txt").exists()
    assert path.parent.name == repo_fingerprint(repo) and path.name == "feature-x"
    assert info.branch == "feature/x" and info.base_ref == "HEAD"
    assert _git(path, "rev-parse", "--abbrev-ref", "HEAD") == "feature/x"
    meta = json.loads((path.parent / "feature-x.json").read_text())
    assert meta["repo_root"] == str(repo.resolve())

    assert [w.name for w in list_worktrees(root)] == ["feature/x"]
    assert find_worktree(root, "feature/x") == info
    assert find_worktree(root, info.path) == info

    await remove_worktree(info)
    assert not path.exists()
    assert list_worktrees(root) == []


async def test_subdirectory_resolves_to_repo_and_base_ref(repo: Path, tmp_path: Path) -> None:
    (repo / "pkg").mkdir()
    first = _git(repo, "rev-parse", "HEAD")
    (repo / "b.txt").write_text("b\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "two")
    info = await create_worktree(repo / "pkg", name="old", root=tmp_path / "wt", base_ref=first)
    assert info.repo_root == str(repo.resolve())
    assert not (Path(info.path) / "b.txt").exists()


async def test_dirty_worktree_is_kept_unless_forced(repo: Path, tmp_path: Path) -> None:
    info = await create_worktree(repo, name="dirty", root=tmp_path / "wt")
    (Path(info.path) / "new.txt").write_text("uncommitted\n")
    with pytest.raises(WorktreeDirtyError):
        await remove_worktree(info)
    assert Path(info.path).exists()
    await remove_worktree(info, force=True, delete_branch=True)
    assert not Path(info.path).exists()
    assert "dirty" not in _git(repo, "branch", "--list", "dirty")


async def test_cap_evicts_merged_first_and_never_dirty(repo: Path, tmp_path: Path) -> None:
    root = tmp_path / "wt"
    merged = await create_worktree(repo, name="merged", root=root)
    unmerged = await create_worktree(repo, name="unmerged", root=root)
    (Path(unmerged.path) / "c.txt").write_text("c\n")
    _git(Path(unmerged.path), "add", "c.txt")
    _git(Path(unmerged.path), "commit", "-q", "-m", "ahead")
    # "merged" points at main's HEAD -> merged; "unmerged" is ahead -> not.
    third = await create_worktree(repo, name="third", root=root, cap=2)
    names = {w.name for w in list_worktrees(root)}
    assert names == {"unmerged", "third"}
    assert not Path(merged.path).exists()

    (Path(third.path) / "x.txt").write_text("dirty\n")
    (Path(unmerged.path) / "y.txt").write_text("dirty\n")
    with pytest.raises(WorktreeError, match="cap"):
        await create_worktree(repo, name="fourth", root=root, cap=2)


async def test_errors(repo: Path, tmp_path: Path) -> None:
    for bad in ("", "../x", "-x", "a..b", "x.lock", "a b", "x/"):
        with pytest.raises(WorktreeError):
            validate_worktree_name(bad)
    assert validate_worktree_name("acp-1234/fix_v2.1") == "acp-1234/fix_v2.1"
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(WorktreeError, match="Not inside a git repository"):
        await create_worktree(plain, name="x", root=tmp_path / "wt")
    await create_worktree(repo, name="dup", root=tmp_path / "wt")
    with pytest.raises(WorktreeError, match="already exists"):
        await create_worktree(repo, name="dup", root=tmp_path / "wt")
    with pytest.raises(WorktreeError, match="Invalid base ref"):
        await create_worktree(repo, name="y", root=tmp_path / "wt", base_ref="--upload-pack=x")
    with pytest.raises(WorktreeError, match="git worktree add failed"):
        await create_worktree(repo, name="z", root=tmp_path / "wt", base_ref="no-such-ref")


async def test_spawn_with_worktree(repo: Path, tmp_path: Path) -> None:
    from acp_s_harness import acp_rig

    from agentos.tools.builtin import sessions as sessions_tool

    async with acp_rig(tmp_path, allowed_cwds=[str(repo)]) as rig:
        out = json.loads(
            await sessions_tool.sessions_spawn(
                task="refactor",
                runtime="acp",
                acp_agent="claude",
                cwd=str(repo),
                worktree=True,
            )
        )
        wt = out["worktree"]
        assert wt["branch"].startswith("acp-") and Path(wt["path"]).is_dir()
        assert out["cwd"] == wt["path"]
        assert Path(wt["path"]).is_relative_to(tmp_path / "state" / "acp" / "worktrees")
        await rig.task_runtime.wait(out["task_id"], timeout=5)
        spec = rig.runtime.calls[0][1]
        assert spec.cwd == wt["path"]
        row = await rig.sessions.get_session(out["session_key"])
        assert row.origin["worktree"]["repo_root"] == str(repo.resolve())


async def test_failed_spawn_removes_its_worktree(repo: Path, tmp_path: Path) -> None:
    from acp_s_harness import acp_rig

    from agentos.tools.builtin import sessions as sessions_tool
    from agentos.tools.types import ToolError

    async def _no_children(_mgr, _agent):
        return {"max_children_per_session": 0}

    async with acp_rig(tmp_path, allowed_cwds=[str(repo)]):
        original = sessions_tool._resolve_subagent_policy
        sessions_tool._resolve_subagent_policy = _no_children  # type: ignore[assignment]
        try:
            with pytest.raises(ToolError, match="Max active children"):
                await sessions_tool.sessions_spawn(
                    task="x",
                    runtime="acp",
                    acp_agent="claude",
                    cwd=str(repo),
                    worktree=True,
                    worktree_name="gone",
                )
        finally:
            sessions_tool._resolve_subagent_policy = original  # type: ignore[assignment]
        assert list_worktrees(worktrees_root(tmp_path / "state" / "acp")) == []
        assert _git(repo, "branch", "--list", "gone") == ""


# ── What a harness left behind (worktree_report) ─────────────────────────────


async def test_report_counts_commits_edits_and_uncommitted_files(
    repo: Path, tmp_path: Path
) -> None:
    info = await create_worktree(repo, name="acp-1", root=worktrees_root(tmp_path / "state"))
    path = Path(info.path)

    clean = await worktree_report(info.to_dict())
    assert clean is not None
    assert (clean["commits"], clean["diff_stat"], clean["uncommitted"]) == (0, "", 0)

    (path / "a.txt").write_text("a\nb\n")
    _git(path, "commit", "-q", "-am", "edit")
    (path / "a.txt").write_text("a\nb\nc\n")
    (path / "new.txt").write_text("n\n")
    report = await worktree_report(info.to_dict())

    assert report is not None
    assert report["path"] == info.path and report["branch"] == "acp-1"
    assert report["commits"] == 1 and report["uncommitted"] == 2
    # Committed and uncommitted edits of tracked files, since the branch left main.
    assert report["diff_stat"] == "1 file changed, 2 insertions(+)"
    assert report["merge_command"] == f"git -C {_shell_quote(info.repo_root)} merge acp-1"
    _git(repo, "merge", "-q", "acp-1")  # the command's own arguments work
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    # The main checkout moving on does not change what the branch added.
    (repo / "main.txt").write_text("m\n")
    _git(repo, "add", "main.txt")
    _git(repo, "commit", "-q", "-m", "main moves")
    later = await worktree_report(info.to_dict())
    assert later is not None and later["commits"] == 1
    assert later["diff_stat"] == "1 file changed, 2 insertions(+)"


async def test_report_quotes_a_path_with_a_space_and_skips_a_removed_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in _GIT_ENV.items():
        monkeypatch.setenv(key, value)
    spaced = tmp_path / "my repo"
    spaced.mkdir()
    _git(spaced, "init", "-q", "-b", "main")
    (spaced / "a.txt").write_text("a\n")
    _git(spaced, "add", "a.txt")
    _git(spaced, "commit", "-q", "-m", "init")
    info = await create_worktree(spaced, name="acp-2", root=worktrees_root(tmp_path / "state"))

    report = await worktree_report(info.to_dict())
    assert report is not None
    quoted = report["merge_command"].removeprefix("git -C ").removesuffix(" merge acp-2")
    assert quoted != info.repo_root and info.repo_root in quoted  # quoted as one argument

    await remove_worktree(info, force=True, delete_branch=True)
    assert await worktree_report(info.to_dict()) is None
    assert await worktree_report({"path": 3}) is None


# ── The gateway's git runs no command the repository's config names ──────────
#
# A harness that can write the shared git directory (`config`, `info/`) can name
# filter and diff drivers there. git runs them on checkout, `status` and `diff`:
# the gateway's own calls switch every one of them off.


def _marker_command(mark: Path) -> str:
    return f"touch '{mark.as_posix()}'; cat"


def _plant_filter(repo: Path, mark: Path, *, var: str, attributes: str = "* filter=x") -> None:
    """What a harness in any worktree can do: name a filter in the shared config,
    and switch it on for every path in the shared ``info/attributes``."""
    _git(repo, "config", f"filter.x.{var}", _marker_command(mark))
    common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    (common / "info").mkdir(exist_ok=True)
    (common / "info" / "attributes").write_text(attributes + "\n")


async def test_a_planted_smudge_filter_does_not_run_on_spawn(repo: Path, tmp_path: Path) -> None:
    """Security: a smudge filter planted in the shared config does not run when
    the gateway cuts a worktree for a spawn."""
    from acp_s_harness import acp_rig

    from agentos.tools.builtin import sessions as sessions_tool

    mark = tmp_path / "SMUDGED"
    _plant_filter(repo, mark, var="smudge")
    _git(repo, "config", "filter.x.required", "true")
    (repo / "a.txt").unlink()
    _git(repo, "checkout", "-q", "--", "a.txt")  # the filter does run for git
    assert mark.exists()
    mark.unlink()

    async with acp_rig(tmp_path, allowed_cwds=[str(repo)]) as rig:
        out = json.loads(
            await sessions_tool.sessions_spawn(
                task="t", runtime="acp", acp_agent="claude", cwd=str(repo), worktree=True
            )
        )
        await rig.task_runtime.wait(out["task_id"], timeout=5)
    assert not mark.exists()
    assert (Path(out["worktree"]["path"]) / "a.txt").read_text() == "a\n"


async def test_a_filter_only_the_new_worktree_sees_does_not_run(repo: Path, tmp_path: Path) -> None:
    """Security: a filter included only for linked worktrees (``includeIf`` on
    their git directory) is read where the checkout runs, inside the new one."""
    mark = tmp_path / "SMUDGED"
    common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    (common / "linked.cfg").write_text(f'[filter "y"]\n\tsmudge = "{_marker_command(mark)}"\n')
    _git(repo, "config", f"includeIf.gitdir:{common.as_posix()}/worktrees/**.path", "linked.cfg")
    (common / "info").mkdir(exist_ok=True)
    (common / "info" / "attributes").write_text("* filter=y\n")
    _git(repo, "worktree", "add", "-q", "-b", "probe", str(tmp_path / "probe"))
    assert mark.exists()  # git itself runs it in a linked worktree
    mark.unlink()

    info = await create_worktree(repo, name="acp-y", root=worktrees_root(tmp_path / "state"))
    assert not mark.exists()
    assert (Path(info.path) / "a.txt").read_text() == "a\n"


@pytest.mark.parametrize("var", ["clean", "process"])
async def test_a_planted_clean_filter_does_not_run_after_a_turn(
    repo: Path, tmp_path: Path, var: str
) -> None:
    """Security: the report read when a harness turn ends (``git status``,
    ``git diff``) runs no clean or long-running filter the shared config names."""
    info = await create_worktree(repo, name="acp-c", root=worktrees_root(tmp_path / "state"))
    path = Path(info.path)
    mark = tmp_path / "CLEANED"
    _plant_filter(path, mark, var=var)
    # Same size, another time: git reads the file through the filter to compare.
    (path / "a.txt").write_text("b\n")
    os.utime(path / "a.txt", (900_000_000, 900_000_000))
    _git(path, "status", "--porcelain")  # the filter does run for git
    assert mark.exists()
    mark.unlink()
    os.utime(path / "a.txt", (1_000_000_000, 1_000_000_000))  # stat changed: re-read

    report = await worktree_report(info.to_dict())
    assert not mark.exists()
    assert report is not None and report["uncommitted"] == 1
    assert report["diff_stat"] == "1 file changed, 1 insertion(+), 1 deletion(-)"
    assert "notice" not in report
    os.utime(path / "a.txt", (1_100_000_000, 1_100_000_000))
    await remove_worktree(info, force=True)
    assert not mark.exists()


async def test_planted_diff_drivers_do_not_run_after_a_turn(repo: Path, tmp_path: Path) -> None:
    """Security: no textconv or external diff command the shared config names
    runs in the report's ``git diff``."""
    info = await create_worktree(repo, name="acp-d", root=worktrees_root(tmp_path / "state"))
    path = Path(info.path)
    mark = tmp_path / "DIFFED"
    _git(path, "config", "diff.t.textconv", f"touch '{mark.as_posix()}'; cat")
    _git(path, "config", "diff.t.command", f"touch '{mark.as_posix()}'; true")
    _git(path, "config", "diff.external", f"touch '{mark.as_posix()}'; true")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("* diff=t\n")
    (path / "a.txt").write_text("a\nb\n")
    _git(path, "diff")  # git runs them
    assert mark.exists()
    mark.unlink()

    report = await worktree_report(info.to_dict())
    assert not mark.exists()
    assert report is not None and report["diff_stat"] == "1 file changed, 1 insertion(+)"


async def test_unreadable_git_config_runs_no_git(repo: Path, tmp_path: Path) -> None:
    """Fail closed: when the filters cannot be read, or one cannot be switched
    off, no worktree is cut and the report says its changes were not read."""
    from agentos.acp.worktree import WORKTREE_REPORT_SKIPPED, WorktreeGitConfigError

    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo, name="acp-u", root=root)
    config = repo / ".git" / "config"
    intact = config.read_text()

    config.write_text(intact + '[filter "a=b"]\n\tsmudge = cat\n')
    with pytest.raises(WorktreeGitConfigError, match="cannot be switched off") as caught:
        await create_worktree(repo, name="acp-v", root=root)
    assert caught.value.code == "ACP_WORKTREE_GIT_CONFIG_REFUSED"
    report = await worktree_report(info.to_dict())
    assert report is not None and report["notice"] == WORKTREE_REPORT_SKIPPED

    config.write_text(intact + "[broken\n")
    with pytest.raises(WorktreeGitConfigError, match="cannot read the git config"):
        await create_worktree(repo, name="acp-w", root=root)
    report = await worktree_report(info.to_dict())
    assert report is not None and report["notice"] == WORKTREE_REPORT_SKIPPED
    assert [w.name for w in list_worktrees(root)] == ["acp-u"]

    config.write_text(intact)
    report = await worktree_report(info.to_dict())
    assert report is not None and "notice" not in report


async def test_one_repositorys_unsafe_git_config_does_not_block_eviction_elsewhere(
    repo: Path, tmp_path: Path
) -> None:
    """At the global cap, a repository the gateway cannot run git under is skipped."""
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    (other / "b.txt").write_text("b\n")
    _git(other, "add", "b.txt")
    _git(other, "commit", "-q", "-m", "init")
    root = worktrees_root(tmp_path / "state")
    await create_worktree(repo, name="acp-a", root=root)
    evicted = await create_worktree(other, name="acp-b", root=root)
    config = repo / ".git" / "config"
    config.write_text(config.read_text() + '[filter "a=b"]\n\tsmudge = cat\n')

    await create_worktree(other, name="acp-c", root=root, cap=2)
    assert {w.name for w in list_worktrees(root)} == {"acp-a", "acp-c"}
    assert not Path(evicted.path).exists()


async def test_one_worktrees_unsafe_git_config_does_not_block_eviction_of_another(
    repo: Path, tmp_path: Path
) -> None:
    """A worktree's own config (``config.worktree``) the gateway cannot run git
    under keeps only that worktree; another of the same repository is evicted."""
    root = worktrees_root(tmp_path / "state")
    poisoned = await create_worktree(repo, name="acp-a", root=root)
    evicted = await create_worktree(repo, name="acp-b", root=root)
    _git(repo, "config", "extensions.worktreeConfig", "true")
    _git(Path(poisoned.path), "config", "--worktree", "filter.a=b.smudge", "cat")

    await create_worktree(repo, name="acp-c", root=root, cap=2)
    assert {w.name for w in list_worktrees(root)} == {"acp-a", "acp-c"}
    assert Path(poisoned.path).exists() and not Path(evicted.path).exists()


# ── Guards of the main-checkout resolver, one test each ──────────────────────


async def test_core_worktree_inside_the_git_directory_is_refused(repo: Path) -> None:
    """Security: ``core.worktree`` naming a directory inside ``.git``, with the
    spawn's ``cwd`` under it: the directory is inside the top git reports, but
    that top is in the git directory, so it is no working tree."""
    from agentos.acp.worktree import repo_root

    inner = repo / ".git" / "x"
    (inner / "y").mkdir(parents=True)
    _git(repo, "config", "core.worktree", str(inner))
    with pytest.raises(WorktreeError, match="core.worktree"):
        await repo_root(inner / "y")


async def test_a_top_inside_a_git_directory_not_named_git_is_refused(tmp_path: Path) -> None:
    """Security: a git directory is known by its layout too (``HEAD``,
    ``objects/``, ``refs/``), not only by the name ``.git``: a bare repository
    whose ``core.worktree`` names a directory inside it has no working tree."""
    from agentos.acp.worktree import repo_root

    bare = tmp_path / "store"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    (bare / "wt").mkdir()
    _git(bare, "config", "core.bare", "false")
    _git(bare, "config", "core.worktree", str(bare / "wt"))
    with pytest.raises(WorktreeError, match="core.worktree"):
        await repo_root(bare / "wt")


async def test_a_main_checkout_under_the_managed_root_is_never_used(
    repo: Path, tmp_path: Path
) -> None:
    """Security: a managed worktree its harness turned into a repository of its
    own, recorded as its own ``repo_root``, is never a main checkout: its files
    are the harness's."""
    from agentos.acp.worktree import _write_meta, main_checkout

    root = worktrees_root(tmp_path / "state")
    info = await create_worktree(repo, name="acp-m", root=root)
    path = Path(info.path)
    (path / ".git").unlink()
    _git(path, "init", "-q", "-b", "main")
    _write_meta(dataclasses.replace(info, repo_root=info.path))

    assert (await main_checkout(path, managed_root=root)).path is None
    assert (await main_checkout(path)).path == path


async def test_checkout_and_report_use_private_config(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.acp import worktree

    original = worktree._filter_overrides
    checked = set()

    async def change_after_read(cwd: str | os.PathLike[str]) -> tuple[str, ...]:
        overrides = await original(cwd)
        if Path(cwd) != repo:
            _git(Path(cwd), "config", "agentos.test", "changed")
        return overrides

    run = worktree._run_git

    async def check_config(*args, cwd, env=None):
        if args[0] in {"reset", "status", "diff"}:
            rc, _, _ = await run("config", "--get", "agentos.test", cwd=cwd, env=env)
            assert rc == 1
            checked.add(args[0])
        return await run(*args, cwd=cwd, env=env)

    monkeypatch.setattr(worktree, "_filter_overrides", change_after_read)
    monkeypatch.setattr(worktree, "_run_git", check_config)
    info = await create_worktree(repo, name="private", root=worktrees_root(tmp_path / "state"))
    assert _git(repo, "config", "--get", "agentos.test") == "changed"
    assert (Path(info.path) / "a.txt").read_text() == "a\n"
    await worktree_report(info.to_dict())
    assert checked == {"reset", "diff", "status"}
