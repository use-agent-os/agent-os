"""A sandboxed command that is given up ends as a whole, however far it has come.

What runs in the sandbox ends with bwrap only once its first process has asked
for that. Given up before, a command went on without any time limit.
"""

from __future__ import annotations

import asyncio
import os
import random
import shutil
import signal
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentos.sandbox.backend import bubblewrap
from agentos.sandbox.backend.bubblewrap import BubblewrapBackend
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.sandbox.policy import build_policy
from agentos.sandbox.types import SandboxBackendError, SandboxRequest, SecurityLevel
from agentos.tool_boundary import ToolCall
from agentos.tools.builtin import shell
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import get_default_registry
from agentos.tools.types import CallerKind, ToolContext
from tests.fakes.bwrap import plain_bwrap, slow_bwrap

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="bubblewrap is Linux-only"
)


def _request(workspace: Path, *argv: str) -> SandboxRequest:
    policy = build_policy(
        SecurityLevel.STANDARD, "shell.exec", workspace, SandboxSettings(sandbox=True)
    )
    return SandboxRequest(argv=argv, cwd=workspace, action_kind="shell.exec", policy=policy)


async def _until(path: Path) -> None:
    async with asyncio.timeout(20):
        while not path.exists():
            await asyncio.sleep(0.005)


def _runs(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()[0]
    except OSError:
        return False
    return state not in {"Z", "X"}


@pytest.mark.parametrize("how", ["cancelled", "cancelled twice", "a background command"])
async def test_what_bwrap_has_started_ends_before_it(tmp_path: Path, how: str) -> None:
    backend = BubblewrapBackend(slow_bwrap(tmp_path))
    request = _request(tmp_path, "true")
    if how == "a background command":
        pipe = asyncio.subprocess.PIPE
        proc = await backend.start(request, stdin=pipe, stdout=pipe, stderr=pipe)
        await _until(tmp_path / "pid")
        await shell._terminate_bg_session(
            shell._BgSession(session_id="1", command="true", process=proc, stop=backend.stop)
        )
        assert proc.returncode == -15
    else:
        running = asyncio.create_task(backend.run(request))
        await _until(tmp_path / "pid")
        running.cancel()
        if how == "cancelled twice":
            await asyncio.sleep(0)
            running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    assert not _runs(int((tmp_path / "pid").read_text()))


async def test_it_returns_when_what_ran_inside_has_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kernel takes a moment to end a sandbox with many processes in it."""
    real = bubblewrap._about
    looks: list[int] = []

    def lingers(pid: int) -> tuple[str, str] | None:
        if not (tmp_path / "pid").exists() or pid != int((tmp_path / "pid").read_text()):
            return real(pid)
        looks.append(pid)
        return ("S", "1") if len(looks) < 5 else None

    monkeypatch.setattr(bubblewrap, "_about", lingers)
    running = asyncio.create_task(
        BubblewrapBackend(slow_bwrap(tmp_path)).run(_request(tmp_path, "true"))
    )
    await _until(tmp_path / "pid")
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert len(looks) == 5


@pytest.mark.parametrize("ends", ["process kill", "its own time limit"])
async def test_the_background_tool_ends_its_sandbox_that_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    settings = SandboxSettings(
        sandbox=True, security_grading=True, backend="noop", allow_legacy_mode=True
    )
    runtime = configure_runtime(settings, workspace=tmp_path)
    monkeypatch.setattr(runtime, "backend", BubblewrapBackend(slow_bwrap(tmp_path)))
    ctx = ToolContext(
        caller_kind=CallerKind.CLI,
        workspace_dir=str(tmp_path),
        allowed_tools={"background_process", "process"},
    )
    handler = build_tool_handler(get_default_registry(), ctx)

    async def call(name: str, **arguments: object) -> str:
        result = await handler(ToolCall(tool_use_id="1", tool_name=name, arguments=arguments))
        return result.content

    try:
        limit = {} if ends == "process kill" else {"timeout": 0.5}
        started = await call("background_process", command="true", **limit)
        session = shell._bg_sessions[started.split("session_id=")[1].split()[0]]
        await _until(tmp_path / "pid")
        if ends == "process kill":
            await call("process", action="kill", session_id=session.session_id)
        assert session.collector_task is not None
        await asyncio.wait_for(session.collector_task, 20)
    finally:
        reset_runtime()
    assert not _runs(int((tmp_path / "pid").read_text()))


async def test_a_signal_that_is_not_allowed_does_not_keep_the_others_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kill = os.kill

    def not_held(pid: int, sig: int) -> None:
        if sig == signal.SIGSTOP:
            raise PermissionError
        kill(pid, sig)

    monkeypatch.setattr(bubblewrap, "_HOLD_S", 0.0)
    running = asyncio.create_task(
        BubblewrapBackend(slow_bwrap(tmp_path)).run(_request(tmp_path, "true"))
    )
    await _until(tmp_path / "pid")
    monkeypatch.setattr(bubblewrap.os, "kill", not_held)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert not _runs(int((tmp_path / "pid").read_text()))


async def test_nothing_that_is_given_becomes_an_option(tmp_path: Path) -> None:
    """A NUL ends an option in the pipe, and what follows would be the next one."""
    more = f"\0--ro-bind\0{tmp_path}\0/more"
    folder = replace(_request(tmp_path, "true"), cwd=Path(f"{tmp_path}/sub{more}"))
    value = _request(tmp_path, "true")
    value.env["LANG"] = f"C{more}"
    for request in (folder, value):
        with pytest.raises(SandboxBackendError, match="has a NUL in it"):
            await BubblewrapBackend(plain_bwrap(tmp_path)).run(request)


async def test_a_time_limit_ends_it_as_well(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = BubblewrapBackend(slow_bwrap(tmp_path))
    real = bubblewrap.collect

    async def out_of_time(proc: Any, **kwargs: Any) -> Any:
        await _until(tmp_path / "pid")
        return await real(proc, **{**kwargs, "timeout": 0.0})

    monkeypatch.setattr(bubblewrap, "collect", out_of_time)
    result = await backend.run(_request(tmp_path, "true"))
    assert result.timed_out and result.returncode == -15
    assert not _runs(int((tmp_path / "pid").read_text()))


async def test_a_start_that_is_given_up_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the start of bwrap and the moment the gateway has it, nobody could stop it."""
    start = asyncio.create_subprocess_exec
    started: list[asyncio.subprocess.Process] = []

    async def given_up(*argv: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        started.append(await start(*argv, **kwargs))
        raise asyncio.CancelledError

    monkeypatch.setattr(bubblewrap.asyncio, "create_subprocess_exec", given_up)
    with pytest.raises(asyncio.CancelledError):
        await BubblewrapBackend(slow_bwrap(tmp_path)).run(_request(tmp_path, "true"))
    await _until(tmp_path / "nothing")
    assert await started[0].wait() == 1
    assert not (tmp_path / "pid").exists()


async def test_the_command_line_names_no_folder_and_no_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every user of the machine can read it, and so can what runs in the sandbox."""
    monkeypatch.setenv("HTTPS_PROXY", "http://user:not-a-real-password@proxy:3128")
    seen: list[tuple[Any, ...]] = []
    start = asyncio.create_subprocess_exec

    async def noted(*argv: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        seen.append(argv)
        return await start(*argv, **kwargs)

    monkeypatch.setattr(bubblewrap.asyncio, "create_subprocess_exec", noted)
    binary = plain_bwrap(tmp_path)
    result = await BubblewrapBackend(binary).run(_request(tmp_path, "sh", "-c", "echo hi; exit 3"))
    assert (result.returncode, result.stdout) == (3, "hi\n")
    (argv,) = seen
    assert argv[0] == binary and argv[1] == "--args" and argv[2].isdigit()
    assert argv[3:] == ("--", "sh", "-c", "echo hi; exit 3")


async def test_a_bwrap_that_ends_at_once_is_reported(tmp_path: Path) -> None:
    """Also when nobody reads what it is told, however long that is."""
    script = tmp_path / "bwrap"
    script.write_text("#!/bin/sh\necho no namespaces >&2\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)
    request = _request(tmp_path, "true")
    request.env["LANG"] = "x" * 100_000  # more than a pipe holds
    async with asyncio.timeout(20):
        result = await BubblewrapBackend(str(script)).run(request)
    assert result.returncode == 1 and "no namespaces" in result.stderr


def _bwrap_works() -> bool:
    binary = shutil.which("bwrap")
    if binary is None:
        return False
    probe = [binary, "--ro-bind", "/", "/", "--unshare-pid", "true"]
    return subprocess.run(probe, capture_output=True, timeout=10, check=False).returncode == 0


async def test_live_bwrap_leaves_nothing_behind(tmp_path: Path) -> None:
    """At any moment of the first milliseconds. One in eight went on before."""
    if not _bwrap_works():
        pytest.skip("bwrap missing or unable to create namespaces on this host")
    moments = random.Random(1)
    for n in range(60):
        mark = f"600.{os.getpid()}{n:03d}"
        command = _request(tmp_path, "sh", "-c", f"sleep {mark}; :")
        running = asyncio.create_task(BubblewrapBackend().run(command))
        await asyncio.sleep(moments.uniform(0, 0.012))
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert _with_mark(mark) == []


def _with_mark(mark: str) -> list[int]:
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            line = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            continue
        if mark.encode() in line and _runs(int(pid)):
            found.append(int(pid))
    return found
