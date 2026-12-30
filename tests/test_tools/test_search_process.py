"""A search runs beside the gateway, not in it, and never longer than it should.

A regular expression cannot be interrupted and holds the interpreter it runs
in. The patterns come from the model and from the ``.gitignore`` files of the
folder searched, so one of them could stop everything the gateway does.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tool_boundary import ToolCall, ToolResult
from agentos.tools import search_ignore, search_process, search_worker
from agentos.tools.builtin import filesystem as fs
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import get_default_registry
from agentos.tools.types import CallerKind, InteractionMode, SafeToolError, ToolContext

#: Half a minute and more on this line: every way to split the run is tried.
SLOW_PATTERN = "(a+)+$"
SLOW_LINE = "a" * 30 + "b\n"


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_process, "SILENCE_SECONDS", 0.8)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.subprocess.Process]:
    """The processes the searches start."""
    processes: list[asyncio.subprocess.Process] = []
    start = asyncio.create_subprocess_exec

    async def spy(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        processes.append(await start(*args, **kwargs))
        return processes[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    return processes


@pytest.fixture
def confined(tmp_path: Path) -> Iterator[Any]:
    configure_runtime(SandboxSettings(sandbox=False), workspace=tmp_path)
    ctx = ToolContext(
        caller_kind=CallerKind.CHANNEL,
        interaction_mode=InteractionMode.UNATTENDED,
        workspace_dir=str(tmp_path),
        workspace_strict=True,
    )
    handler = build_tool_handler(get_default_registry(), ctx)

    async def call(name: str, **arguments: object) -> ToolResult:
        return await handler(ToolCall(tool_use_id="1", tool_name=name, arguments=arguments))

    yield call
    reset_runtime()


async def _beside(call: Any) -> tuple[Any, int]:
    """What *call* returned, and how often the loop came round meanwhile."""
    rounds = 0

    async def count() -> None:
        nonlocal rounds
        while True:
            await asyncio.sleep(0.01)
            rounds += 1

    counting = asyncio.create_task(count())
    try:
        return await call, rounds
    finally:
        counting.cancel()


async def test_a_slow_pattern_is_stopped_and_the_loop_runs_on(
    quick: None, started: list[Any], confined: Any, tmp_path: Path
) -> None:
    (tmp_path / "line.txt").write_text(SLOW_LINE, encoding="utf-8")

    result, rounds = await _beside(confined("grep_search", pattern=SLOW_PATTERN))
    assert result.is_error
    assert "one pattern took more than 0.8 seconds" in result.content
    assert rounds >= 10
    assert started[0].returncode is not None


@pytest.mark.parametrize("tool", ["glob_search", "grep_search"])
async def test_a_slow_ignore_rule_is_stopped_too(
    quick: None, confined: Any, tmp_path: Path, tool: str
) -> None:
    """A cloned repository alone was enough: any search in it ran into this."""
    (tmp_path / ".gitignore").write_text("*a" * 7 + "b\n", encoding="utf-8")
    (tmp_path / ("a" * 60)).write_text("text\n", encoding="utf-8")
    pattern = "*" if tool == "glob_search" else "text"

    result, rounds = await _beside(confined(tool, pattern=pattern))
    assert result.is_error
    assert "include_ignored=true" in result.content
    assert rounds >= 10

    result = await confined(tool, pattern=pattern, include_ignored=True)
    assert not result.is_error
    assert "a" * 60 in result.content


async def test_a_cancelled_search_leaves_no_process(started: list[Any], tmp_path: Path) -> None:
    (tmp_path / "line.txt").write_text("a" * 60 + "b\n", encoding="utf-8")
    search = asyncio.create_task(fs.grep_search(SLOW_PATTERN, str(tmp_path)))
    while not started:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    assert started[0].returncode is None

    search.cancel()
    with pytest.raises(asyncio.CancelledError):
        await search
    assert started[0].returncode is not None


async def test_a_search_with_enough_results_ends_its_process(
    started: list[Any], tmp_path: Path
) -> None:
    for number in range(50):
        (tmp_path / f"{number:02}.txt").write_text("hit\n" * 2_000, encoding="utf-8")

    found = (await fs.grep_search("hit", str(tmp_path), max_results=3)).splitlines()
    assert [line.rpartition("00.txt")[2] for line in found[:3]] == [":1: hit", ":2: hit", ":3: hit"]
    assert "Showing the first 3 matches" in found[3]
    assert started[0].returncode is not None


def _worker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str) -> None:
    script = tmp_path / "worker.py"
    script.write_text(f"import sys, time\nsys.stdin.readline()\n{body}\n", encoding="utf-8")
    monkeypatch.setattr(search_process, "_WORKER", script)


async def test_a_long_search_that_shows_signs_of_life_goes_on(
    quick: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    beats = "for _ in range(10):\n    time.sleep(0.1)\n    print(flush=True)\n"
    _worker(monkeypatch, tmp_path, beats + 'print(\'{"skipped": 0, "done": true}\')')
    assert await fs.grep_search("x", str(tmp_path)) == "No matches for 'x'"


async def test_a_worker_that_fails_is_an_error_not_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _worker(monkeypatch, tmp_path, "sys.exit('no such module')")
    with capture_logs() as logs:
        with pytest.raises(SafeToolError, match="ended before it was done.*Restart the gateway"):
            await fs.grep_search("x", str(tmp_path))
    assert [(entry["exit_code"], entry["stderr"].strip()) for entry in logs] == [
        (1, "no such module")
    ]


@pytest.mark.parametrize("python", ["missing", "not executable"])
async def test_a_python_that_was_replaced_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, confined: Any, python: str
) -> None:
    """An upgrade under a running gateway; the folder searched has nothing to do with it."""
    executable = tmp_path / "python"
    if python != "missing":
        executable.write_text("", encoding="utf-8")
    monkeypatch.setattr(search_process, "python_invocation", lambda _: (str(executable), {}))
    for tool in ("glob_search", "grep_search"):
        content = (await confined(tool, pattern="x")).content
        assert "The search could not start: " in content
        assert "Restart the gateway" in content


async def test_the_worker_runs_in_the_python_scripts_run_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[str] = []

    def invocation(python: str) -> tuple[str, dict[str, str]]:
        asked.append(python)
        return python, {}

    monkeypatch.setattr(search_process, "python_invocation", invocation)
    assert await fs.grep_search("x", str(tmp_path)) == "No matches for 'x'"
    assert asked == [sys.executable]


async def test_the_worker_is_given_no_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SOME_PROVIDER_API_KEY", "x")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    body = "import json, os\nprint(json.dumps({'error': ' '.join([os.getcwd(), *os.environ])}))"
    _worker(monkeypatch, tmp_path, body)
    with pytest.raises(SafeToolError) as given:
        await fs.grep_search("x", str(tmp_path))
    folder, *names = str(given.value).upper().split()
    # Nor does it start in the gateway's.
    assert folder == Path(search_process._WORKER).anchor.upper()
    assert "PATH" in names and "LC_ALL" in names
    assert "SOME_PROVIDER_API_KEY" not in names


async def test_an_answer_that_waited_for_this_process_is_taken() -> None:
    """The gateway may have stood still itself, longer than a pattern may take."""
    assert search_process.SILENCE_SECONDS == 10.0
    reader = asyncio.StreamReader()
    asyncio.get_running_loop().call_later(0.1, reader.feed_data, b"here\n")
    assert await search_process._next_line(reader, 0.01) == b"here\n"


async def test_the_file_a_search_ended_in_is_named(
    quick: None, confined: Any, tmp_path: Path
) -> None:
    large = tmp_path / "large.txt"
    large.write_text("text\n" * 20_000 + SLOW_LINE, encoding="utf-8")
    content = (await confined("grep_search", pattern=SLOW_PATTERN)).content
    assert "large.txt" in content and "leave that file out" in content

    # It is not the file when the search was through with it.
    large.write_text("text\n" * 20_000, encoding="utf-8")
    (tmp_path / "small.txt").write_text(SLOW_LINE, encoding="utf-8")
    content = (await confined("grep_search", pattern=SLOW_PATTERN)).content
    assert "one pattern took more than" in content and "large.txt" not in content


def test_a_stuck_worker_ends_without_its_gateway(tmp_path: Path) -> None:
    (tmp_path / "line.txt").write_text("a" * 60 + "b\n", encoding="utf-8")
    request = {
        "tool": "grep",
        "beat": 0.02,
        "pattern": SLOW_PATTERN,
        "ignore_case": False,
        "base": str(tmp_path),
        "include": None,
        "roots": [],
        "binary_suffixes": [],
        "wanted": 1,
        "around": 0,
        "include_ignored": True,
        "content": True,
    }
    argv = [sys.executable, "-I", "-S", str(search_process._WORKER)]
    body = json.dumps(request).encode() + b"\n"
    done = subprocess.run(argv, input=body, capture_output=True, timeout=30)
    assert done.returncode == 1


async def test_a_file_in_another_encoding_is_searched(tmp_path: Path) -> None:
    (tmp_path / "latin.txt").write_bytes("café hit\n".encode("latin-1"))
    (tmp_path / "other.txt").write_text("hit\n", encoding="utf-8")
    shown = await fs.grep_search("hit", str(tmp_path))
    assert "latin.txt:1: caf\ufffd hit" in shown and "other.txt:1: hit" in shown


async def test_a_file_with_very_many_matches(tmp_path: Path) -> None:
    """Its matches come as one line, longer than what is read at once by default."""
    (tmp_path / "a.txt").write_text(f"{'hit' * 40}\n" * 2_000, encoding="utf-8")
    shown = await fs.grep_search("hit", str(tmp_path), max_results=2_000)
    assert shown.count("a.txt:") == 2_000


async def test_a_glob_that_names_nothing_is_refused(tmp_path: Path, confined: Any) -> None:
    (tmp_path / "a.txt").touch()
    assert "Unacceptable pattern" in (await confined("glob_search", pattern=".")).content
    with pytest.raises(SafeToolError, match="Unacceptable pattern"):
        await fs.glob_search(".", str(tmp_path))


async def test_bad_patterns_are_explained(tmp_path: Path) -> None:
    with pytest.raises(SafeToolError, match="Invalid regex pattern: "):
        await fs.grep_search("[", str(tmp_path))


async def test_context_past_both_ends_of_a_file(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    shown = await fs.grep_search("two", str(tmp_path), context=10**9)
    assert [line.rpartition("a.txt")[2] for line in shown.splitlines()] == [
        "-1- one",
        ":2: two",
        "-3- three",
    ]


@pytest.mark.parametrize("pattern", ["*/D:../D:../*", "*/D:/*", "D:/*", "*/a.txt:x"])
def test_a_confined_glob_names_no_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str
) -> None:
    """On Windows ``D:..`` in a pattern is the folder above, under another name."""
    request = {"base": str(tmp_path), "pattern": pattern, "roots": [str(tmp_path)]}
    said: list[dict[str, Any]] = []
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "nt")
        search_worker.glob({**request, "filtered": False}, said.append, search_ignore)
    assert len(said) == 1 and "names a drive" in said[0]["error"]


def test_only_a_confined_glob_is_asked_about_drives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's own search goes on as before."""
    request = {"base": str(tmp_path), "pattern": "*/a.txt:x", "roots": [], "filtered": False}
    said: list[dict[str, Any]] = []
    with monkeypatch.context() as patch:
        patch.setattr(search_worker, "Path", type(tmp_path))  # not the one of the other system
        patch.setattr(os, "name", "nt")
        search_worker.glob(request, said.append, search_ignore)
    assert said == [{"paths": [], "skipped": 0, "done": True}]
