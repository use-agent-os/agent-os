"""#4160 S2: an ``execute_code`` timeout stops the whole tree and returns on time.

The interpreter ran in the gateway's process group and a timeout killed only
it, then waited in ``communicate()`` for pipes its grandchild still held: a
2 s timeout returned after the grandchild's own 60 s, and the grandchild ran
on. Both host paths (sandbox off, and the re-run after an approved sandbox
denial) now start the interpreter in a session of its own, kill the group on
timeout and stop reading the pipes shortly after.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.sandbox.procio import INCOMPLETE_NOTE
from agentos.sandbox.types import SandboxResult
from agentos.tools.builtin import code_exec
from agentos.tools.types import current_tool_context

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")

TIMEOUT = 2
# The issue asked for timeout + 0.5 s; the kill path alone can take about
# 0.75 s (SIGTERM, 0.25 s, SIGKILL, 0.25 s, drain 0.25 s), so leave a loaded
# CI runner room. A regression waits for the 60 s grandchild.
RETURN_BOUND = 3.5


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        with contextlib.suppress(OSError):
            return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    return True


def _gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.02)
    return not _alive(pid)


def _code(pidfile: Path, *, own_session: bool) -> str:
    """A script whose 60 s grandchild inherits its stdout and stderr."""
    extra = ", start_new_session=True" if own_session else ""
    return (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']"
        f"{extra})\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )


@pytest.fixture(params=["host", "escalated"])
def exec_path(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Route ``execute_code`` to one of its two host-subprocess paths."""
    token = current_tool_context.set(None)
    if request.param == "host":
        monkeypatch.setattr(
            code_exec,
            "get_runtime",
            lambda: SimpleNamespace(effective=SimpleNamespace(sandbox_enabled=False)),
        )
    else:
        monkeypatch.setattr(code_exec, "get_runtime", lambda: None)

        async def _gate(**_kwargs: object) -> tuple[object, object, object]:
            request = code_exec.SandboxRequest(
                argv=("python", "-c", "pass"), cwd=Path("."), action_kind="code.exec", policy=None
            )
            return object(), None, request

        async def _noted(*_args: object, **_kwargs: object) -> SandboxResult:
            return SandboxResult(
                returncode=1,
                stdout="",
                stderr="",
                wall_time_s=0.0,
                backend_used="seatbelt",
                backend_notes=("filesystem.read: denied",),
            )

        async def _escalate(*_args: object, **_kwargs: object) -> None:
            return None

        monkeypatch.setattr(code_exec, "gate_action", _gate)
        monkeypatch.setattr(code_exec, "run_under_backend", _noted)
        monkeypatch.setattr(code_exec, "escalate_backend_denial", _escalate)
    yield request.param
    current_tool_context.reset(token)


async def _run(code: str) -> tuple[dict[str, object], float]:
    started = time.monotonic()
    # The outer bound only keeps a regression from hanging the run for 60 s.
    out = await asyncio.wait_for(code_exec.execute_code(code, timeout=TIMEOUT), timeout=20)
    return json.loads(out), time.monotonic() - started


def _kill_leftover(pidfile: Path) -> None:
    with contextlib.suppress(OSError, ValueError):
        os.kill(int(pidfile.read_text()), signal.SIGKILL)


@pytest.mark.asyncio
async def test_timeout_returns_on_time_and_kills_the_grandchild(
    exec_path: str, tmp_path: Path
) -> None:
    pidfile = tmp_path / "grandchild.pid"
    try:
        result, elapsed = await _run(_code(pidfile, own_session=False))

        assert result["timed_out"] is True
        assert elapsed <= RETURN_BOUND, f"{exec_path}: returned after {elapsed:.2f} s"
        pid = int(pidfile.read_text())
        assert _gone_within(pid, 1.0), f"{exec_path}: grandchild {pid} survived the timeout"
    finally:
        _kill_leftover(pidfile)


@pytest.mark.asyncio
async def test_a_grandchild_outside_the_group_cannot_hold_the_return(
    exec_path: str, tmp_path: Path
) -> None:
    """A ``setsid`` grandchild escapes the group kill but still holds the
    pipes; the bounded drain is what lets the call return anyway."""
    pidfile = tmp_path / "grandchild.pid"
    try:
        result, elapsed = await _run(_code(pidfile, own_session=True))

        assert result["timed_out"] is True
        assert elapsed <= RETURN_BOUND, f"{exec_path}: returned after {elapsed:.2f} s"
    finally:
        _kill_leftover(pidfile)


@pytest.mark.asyncio
async def test_output_before_the_timeout_is_kept(exec_path: str) -> None:
    code = "import sys, time\nprint('partial', flush=True)\ntime.sleep(60)\n"

    result, _elapsed = await _run(code)

    assert result["timed_out"] is True
    assert result["stdout"] == "partial\n"
    assert str(result["stderr"]).endswith(f"Execution timed out after {float(TIMEOUT)}s")


@pytest.mark.asyncio
async def test_a_normal_run_is_unchanged(exec_path: str) -> None:
    result, _elapsed = await _run("import sys\nprint('out')\nprint('err', file=sys.stderr)\n")

    assert result["exit_code"] == 0
    assert result["timed_out"] is False
    assert result["stdout"] == "out\n"
    assert result["stderr"] == "err\n"


@pytest.mark.asyncio
async def test_cancellation_kills_the_tree(exec_path: str, tmp_path: Path) -> None:
    pidfile = tmp_path / "grandchild.pid"
    task = asyncio.ensure_future(
        code_exec.execute_code(_code(pidfile, own_session=False), timeout=60)
    )
    try:
        deadline = time.monotonic() + 20
        while not pidfile.exists() or not pidfile.read_text():
            assert time.monotonic() < deadline, "the grandchild never started"
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=10)
        pid = int(pidfile.read_text())
        assert _gone_within(pid, 1.0), f"{exec_path}: grandchild {pid} survived the cancel"
    finally:
        task.cancel()
        _kill_leftover(pidfile)


@pytest.mark.asyncio
async def test_a_finished_script_is_not_reported_as_timed_out(
    exec_path: str, tmp_path: Path
) -> None:
    """The script exits at once; a child it started keeps its pipes open."""
    pidfile = tmp_path / "grandchild.pid"
    code = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "print('done')\n"
    )
    try:
        result, elapsed = await _run(code)

        assert result["exit_code"] == 0, result
        assert result["timed_out"] is False
        assert result["stdout"] == "done\n"
        assert INCOMPLETE_NOTE in str(result["stderr"])
        assert elapsed < TIMEOUT, f"{exec_path}: returned after {elapsed:.2f} s"
    finally:
        _kill_leftover(pidfile)
