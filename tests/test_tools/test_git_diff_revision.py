"""``git_diff`` must return the staged + unstaged view its description promises.

Bare ``git diff`` compares the working tree against the *index*, so staged work
is absent from it entirely — and on a fully staged tree it returns an empty
string with exit 0, which the model reads as "nothing to review" (#1963). These
tests pin the combined view, the ``staged=True`` view that must stay narrow, the
first-commit repository where ``HEAD`` does not resolve yet, and the sandbox
fingerprint that has to keep describing what actually runs (#614).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tools.builtin import git
from agentos.tools.types import SafeToolError, ToolContext, current_tool_context


def _git(repo: Path, *args: str) -> None:
    """Run git with the ambient user/system config neutralised.

    A maintainer's global ``commit.gpgsign`` or commit template would otherwise
    decide whether this test can make a commit, and the env is copied rather
    than replaced because git on Windows needs the ambient ``SYSTEMROOT``.
    """
    missing = str(repo.parent / "no-such-gitconfig")
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env={
            **os.environ,
            "GIT_CONFIG_GLOBAL": missing,
            "GIT_CONFIG_SYSTEM": missing,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )


@pytest.fixture
def empty_repo(tmp_path: Path) -> Iterator[Path]:
    """A repository with no commit yet — ``HEAD`` does not resolve.

    The sandbox runtime is configured with ``sandbox=False`` so the
    ``@sandboxed`` gate runs the handler inline instead of refusing
    fail-closed, mirroring ``test_web_fetch_download_cap``.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    configure_runtime(
        SandboxSettings(sandbox=False, security_grading=False, allow_legacy_mode=True),
        workspace=repo,
    )
    token = current_tool_context.set(ToolContext(workspace_dir=str(repo)))
    try:
        yield repo
    finally:
        current_tool_context.reset(token)
        reset_runtime()


@pytest.fixture
def repo(empty_repo: Path) -> Path:
    """One commit, then a staged edit, a staged new file and an unstaged edit."""
    (empty_repo / "tracked.txt").write_text("one\n", encoding="utf-8", newline="\n")
    _git(empty_repo, "add", "-A")
    _git(empty_repo, "commit", "-qm", "init")

    (empty_repo / "tracked.txt").write_text("one\nstaged\n", encoding="utf-8", newline="\n")
    (empty_repo / "added.txt").write_text("brand new\n", encoding="utf-8", newline="\n")
    _git(empty_repo, "add", "-A")
    (empty_repo / "tracked.txt").write_text(
        "one\nstaged\nunstaged\n", encoding="utf-8", newline="\n"
    )
    return empty_repo


async def test_default_diff_includes_a_staged_hunk(repo: Path) -> None:
    """The line that only exists in the index must reach the model."""
    out = await git.git_diff()

    assert "+staged" in out


async def test_default_diff_includes_a_staged_new_file(repo: Path) -> None:
    """A staged addition is the sharpest case: the whole file is missing, not a hunk."""
    out = await git.git_diff()

    assert "added.txt" in out
    assert "+brand new" in out


async def test_default_diff_still_includes_an_unstaged_hunk(repo: Path) -> None:
    """Guard for the direction the report did not cover — passes either way by design."""
    out = await git.git_diff()

    assert "+unstaged" in out


async def test_fully_staged_tree_is_not_reported_as_empty(repo: Path) -> None:
    """``git add -A`` is what ``git_commit`` itself runs; the diff must survive it."""
    _git(repo, "add", "-A")

    out = await git.git_diff()

    assert out.strip() != ""
    assert "+staged" in out
    assert "+unstaged" in out
    assert "added.txt" in out


async def test_staged_only_view_excludes_the_unstaged_edit(repo: Path) -> None:
    """``staged=True`` stays the narrow index-vs-HEAD view it has always been."""
    out = await git.git_diff(staged=True)

    assert "+staged" in out
    assert "+unstaged" not in out


async def test_path_filter_still_scopes_the_diff(repo: Path) -> None:
    """The revision is inserted before ``--``, so pathspec filtering is unaffected."""
    out = await git.git_diff(path="added.txt")

    assert "added.txt" in out
    assert "tracked.txt" not in out


async def test_repository_without_a_commit_still_diffs(empty_repo: Path) -> None:
    """``git diff HEAD`` exits 128 before the first commit; fall back, do not crash."""
    (empty_repo / "first.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    _git(empty_repo, "add", "-A")

    out = await git.git_diff()

    assert "first.txt" in out
    assert "+hello" in out


async def test_repository_without_a_commit_includes_staged_and_unstaged(
    empty_repo: Path,
) -> None:
    """A file staged and further modified before first commit must report both."""
    (empty_repo / "first.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    _git(empty_repo, "add", "-A")
    (empty_repo / "first.txt").write_text("hello\nworld\n", encoding="utf-8", newline="\n")

    out = await git.git_diff()

    assert "+hello" in out
    assert "+world" in out


async def test_repository_without_a_commit_staged_only_excludes_unstaged(
    empty_repo: Path,
) -> None:
    """``staged=True`` before first commit shows only the indexed content."""
    (empty_repo / "first.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    _git(empty_repo, "add", "-A")
    (empty_repo / "first.txt").write_text("hello\nworld\n", encoding="utf-8", newline="\n")

    out = await git.git_diff(staged=True)

    assert "+hello" in out
    assert "+world" not in out


async def test_sha256_repository_without_a_commit_includes_staged_and_unstaged(
    empty_repo: Path,
) -> None:
    """The empty tree is the SHA-256 one here; the SHA-1 id is an unknown revision."""
    sha256_repo = empty_repo / "sha256"
    sha256_repo.mkdir()
    try:
        _git(sha256_repo, "init", "-q", "--object-format=sha256")
    except subprocess.CalledProcessError:
        pytest.skip("this git cannot create a SHA-256 repository")
    (sha256_repo / "first.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    _git(sha256_repo, "add", "-A")
    (sha256_repo / "first.txt").write_text("hello\nworld\n", encoding="utf-8", newline="\n")

    out = await git.git_diff(workdir="sha256")

    assert "+hello" in out
    assert "+world" in out


async def test_unknown_object_format_keeps_the_cached_fallback(
    empty_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No known empty tree must degrade to the staged half, not to an error."""
    monkeypatch.setattr(git, "_EMPTY_TREES", {})
    (empty_repo / "first.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    _git(empty_repo, "add", "-A")

    out = await git.git_diff()

    assert "+hello" in out


async def test_diff_revision_resolves_head_only_when_a_commit_exists(
    empty_repo: Path,
) -> None:
    """Unit-level pin on the branch the fallback hangs off."""
    assert await git._diff_revision(str(empty_repo)) is None

    (empty_repo / "first.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    _git(empty_repo, "add", "-A")
    _git(empty_repo, "commit", "-qm", "init")

    assert await git._diff_revision(str(empty_repo)) == "HEAD"


async def test_git_log_in_repository_without_commits(empty_repo: Path) -> None:
    """git_log returns informative message rather than failing with exit 128."""
    out = await git.git_log()
    assert out == "No commits yet in repository."


async def test_git_log_in_non_repository_raises(empty_repo: Path, tmp_path: Path) -> None:
    """git_log outside a git repository raises the underlying git error."""
    non_repo = tmp_path / "plain_dir"
    non_repo.mkdir()
    with pytest.raises(RuntimeError, match="not a git repository"):
        await git.git_log(workdir=str(non_repo))


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({}, ("git", "diff", "HEAD")),
        ({"staged": True}, ("git", "diff", "--cached", "HEAD")),
        ({"path": "pkg/mod.py"}, ("git", "diff", "HEAD", "--", "pkg/mod.py")),
        (
            {"staged": True, "path": "pkg/mod.py"},
            ("git", "diff", "--cached", "HEAD", "--", "pkg/mod.py"),
        ),
    ],
)
async def test_fingerprint_argv_matches_the_executed_argv(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, object],
    expected: tuple[str, ...],
) -> None:
    """The approval surface must name the command that runs (#614).

    Asserted against the argv git is actually handed, not against a second copy
    of the expectation, so the fingerprint cannot drift away from the body again.
    """
    seen: list[tuple[str, ...]] = []

    class _Proc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, None]:
            return (b"", None)

    async def fake_exec(*argv: str, **kwargs: object) -> _Proc:
        seen.append(tuple(argv))
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    await git.git_diff(**kwargs)  # type: ignore[arg-type]

    # The first call is the ``rev-parse`` probe, which the stub reports as
    # successful; the diff itself is the last one.
    assert seen[-1] == expected
    assert git._git_diff_argv(kwargs) == expected


# ── base= : a branch against where it forked ───────────────────────────────


@pytest.fixture
def branch_repo(empty_repo: Path) -> Path:
    """``main`` moves on after ``feature`` forks; feature has a commit and an edit."""
    (empty_repo / "shared.txt").write_text("base\n", encoding="utf-8", newline="\n")
    _git(empty_repo, "add", "-A")
    _git(empty_repo, "commit", "-qm", "init")
    _git(empty_repo, "checkout", "-qb", "feature")
    (empty_repo / "feature.txt").write_text("committed on feature\n", encoding="utf-8")
    _git(empty_repo, "add", "-A")
    _git(empty_repo, "commit", "-qm", "feature work")
    _git(empty_repo, "checkout", "-q", "main")
    (empty_repo / "main_only.txt").write_text("landed on main later\n", encoding="utf-8")
    _git(empty_repo, "add", "-A")
    _git(empty_repo, "commit", "-qm", "main moves on")
    _git(empty_repo, "checkout", "-q", "feature")
    (empty_repo / "shared.txt").write_text("base\nuncommitted\n", encoding="utf-8", newline="\n")
    return empty_repo


async def test_base_diff_is_the_branch_since_its_fork_point(branch_repo: Path) -> None:
    """Committed and uncommitted branch work, and nothing main gained afterwards."""
    out = await git.git_diff(base="main")

    assert "+committed on feature" in out
    assert "+uncommitted" in out
    # A plain ``git diff main`` would report this as deleted by the branch.
    assert "main_only.txt" not in out


async def test_base_diff_stat_and_path_narrow_the_view(branch_repo: Path) -> None:
    stat = await git.git_diff(base="main", stat=True)
    assert "feature.txt" in stat and "shared.txt" in stat
    assert "+committed on feature" not in stat

    one = await git.git_diff(base="main", path="feature.txt")
    assert "+committed on feature" in one
    assert "shared.txt" not in one


async def test_stat_without_base_summarises_uncommitted_work(repo: Path) -> None:
    stat = await git.git_diff(stat=True)
    assert "added.txt" in stat and "tracked.txt" in stat
    assert "+brand new" not in stat


@pytest.mark.parametrize("base", ["--output=/tmp/x", "-p", "main..feature", "a b", "main;id", ""])
async def test_base_must_name_one_revision(branch_repo: Path, base: str) -> None:
    """The value is one git argument: never an option, a range or shell text."""
    if base == "":
        # Empty means "not given": the default uncommitted view.
        assert "+uncommitted" in await git.git_diff(base=base)
        return
    with pytest.raises(SafeToolError, match="Invalid base"):
        await git.git_diff(base=base)


def test_diff_fingerprint_describes_a_base_diff() -> None:
    assert git._git_diff_argv({"base": "origin/main", "stat": True, "path": "src"}) == (
        "git",
        "diff",
        "--stat",
        "--merge-base",
        "origin/main",
        "--",
        "src",
    )
