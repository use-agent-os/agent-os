"""The agent's own files stay out of git when your project is its workspace."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agentos.identity.bootstrap import (
    GIT_EXCLUDE_PATTERNS,
    ensure_agent_workspace,
    exclude_agent_files_from_git,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

AGENT_FILES = ("AGENTS.md", "SOUL.md", "IDENTITY.md", "MEMORY.md", "USER.md", "TOOLS.md")


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    done = subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout


def _project(tmp_path: Path) -> Path:
    repo = tmp_path / "project"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _git(repo, "add", "calc.py")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_agent_files_survive_add_all_and_reset_hard(tmp_path: Path) -> None:
    repo = _project(tmp_path)

    ensure_agent_workspace(repo)
    (repo / "memory" / "2026-12-02.md").write_text("note\n", encoding="utf-8")

    assert _git(repo, "status", "--porcelain") == ""
    (repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["feature.py"]
    _git(repo, "commit", "-q", "-m", "feature")
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    _git(repo, "clean", "-fdq")

    for name in AGENT_FILES:
        assert (repo / name).is_file(), name
    assert (repo / "memory" / "2026-12-02.md").is_file()
    assert (repo / ".agentos" / "workspace-state.json").is_file()
    assert not (repo / "feature.py").exists()


def test_without_the_exclude_the_same_commands_delete_them(tmp_path: Path) -> None:
    repo = _project(tmp_path)
    ensure_agent_workspace(repo)
    (repo / ".git" / "info" / "exclude").write_text("", encoding="utf-8")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "everything")
    _git(repo, "reset", "-q", "--hard", "HEAD~1")

    assert not (repo / "AGENTS.md").exists()


def test_the_exclude_is_written_once_and_keeps_what_was_there(tmp_path: Path) -> None:
    repo = _project(tmp_path)
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("*.log\n/MEMORY.md", encoding="utf-8")

    added = exclude_agent_files_from_git(repo)
    first = exclude.read_text(encoding="utf-8")

    assert "/MEMORY.md" not in added and set(added) == set(GIT_EXCLUDE_PATTERNS) - {"/MEMORY.md"}
    assert first.startswith("*.log\n/MEMORY.md\n# AgentOS agent files")
    # A line you removed is your choice (you track that file): it is not put back.
    exclude.write_text(first.replace("/AGENTS.md\n", ""), encoding="utf-8")
    assert exclude_agent_files_from_git(repo) == ()
    ensure_agent_workspace(repo)
    assert "/AGENTS.md" not in exclude.read_text(encoding="utf-8")


def test_a_file_the_project_tracks_under_the_same_name_is_still_tracked(tmp_path: Path) -> None:
    repo = _project(tmp_path)
    (repo / "AGENTS.md").write_text("# Project instructions\n", encoding="utf-8")
    _git(repo, "add", "AGENTS.md")
    _git(repo, "commit", "-q", "-m", "agents")

    ensure_agent_workspace(repo)
    (repo / "AGENTS.md").write_text("# Project instructions, edited\n", encoding="utf-8")

    assert _git(repo, "status", "--porcelain").split() == ["M", "AGENTS.md"]


def test_a_workspace_that_is_not_a_checkout_gets_no_git_files(tmp_path: Path) -> None:
    plain = tmp_path / "workspace"
    ensure_agent_workspace(plain)
    assert not (plain / ".git").exists()

    # A folder inside a checkout is not its top: the root-anchored lines would not fit.
    repo = _project(tmp_path)
    inner = repo / "agents" / "main"
    ensure_agent_workspace(inner)
    exclude = repo / ".git" / "info" / "exclude"
    assert not exclude.exists() or "AgentOS" not in exclude.read_text(encoding="utf-8")


def test_a_linked_worktree_uses_the_repositorys_exclude(tmp_path: Path) -> None:
    repo = _project(tmp_path)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "side", str(linked))

    ensure_agent_workspace(linked)

    assert _git(linked, "status", "--porcelain") == ""
    assert "/AGENTS.md" in (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
