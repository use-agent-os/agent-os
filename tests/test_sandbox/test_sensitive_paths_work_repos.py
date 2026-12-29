"""The gateway's own repositories are off limits to agents; the folders of a run are not.

What the owner approves is read from ``state/work/repos`` and pushed from there.
A run writes its change in ``state/work/trees`` with the file tools, so that
folder beside it must stay writable.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.paths import state_dir
from agentos.sandbox.sensitive_paths import (
    is_sensitive_path,
    scan_tiers,
    sensitive_path_in_text,
)
from agentos.tools.builtin import filesystem
from agentos.tools.types import CallerKind, ToolContext, current_tool_context


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "agentos-state"))
    work = state_dir("work")
    for name in ("repos/acme/site.git", "trees/t1-1"):
        (work / name).mkdir(parents=True)
    return work


def test_the_repositories_are_on_the_list_no_mode_opens(work: Path) -> None:
    for path in (work / "repos", work / "repos/acme/site.git/config"):
        marker, floor = scan_tiers(lambda path=path: is_sensitive_path(str(path)))
        assert (marker, floor) == (str(work / "repos"), True)


def test_what_lies_beside_them_is_not(work: Path) -> None:
    for name in ("", "trees", "trees/t1-1/a.txt", "repos-notes", "repository"):
        assert is_sensitive_path(str(work / name)) is None, name


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell semantics")
def test_a_command_that_names_them_is_caught(work: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    for command in (
        f"git --git-dir={work}/repos/acme/site.git config x.y z",
        f"cd {work} && rm -rf repos/acme",
        f"cat {work}/rep*/acme/site.git/config",
    ):
        assert sensitive_path_in_text(command, workspace=workspace, cwd=workspace), command


@pytest.fixture
def writing_run(work: Path) -> Iterator[Path]:
    """A turn whose workspace is the folder of its run."""
    tree = work / "trees/t1-1"
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            session_key="agent:main:work",
            workspace_dir=str(tree),
            workspace_strict=True,
        )
    )
    yield tree
    current_tool_context.reset(token)


async def test_the_file_tools_write_in_the_folder_of_a_run_and_not_in_a_repository(
    writing_run: Path, work: Path
) -> None:
    # The tool itself, without the wrapper that asks for a configured sandbox.
    write_file = filesystem.write_file.__wrapped__.__wrapped__  # type: ignore[attr-defined]
    await write_file("src/new.py", "x = 1\n")
    assert (writing_run / "src/new.py").read_text(encoding="utf-8") == "x = 1\n"
    config = work / "repos/acme/site.git/config"
    refused = json.loads(await write_file(str(config), "[core]\n"))
    assert (refused["status"], refused["reason"]) == ("blocked", "sensitive_path"), refused
    assert not config.exists()
