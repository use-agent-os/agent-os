"""``collect`` returns when the process exits, whoever still holds its pipes.

A script that exits while a child it started keeps stdout open used to wait
for the timeout and come back as timed out (``execute_code``: exit code -1,
"Execution timed out"). Now the readers get a short bounded drain after the
exit, the real exit status is kept and the result says output may be
incomplete.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from agentos.sandbox.backend import bubblewrap
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.policy import build_policy
from agentos.sandbox.procio import INCOMPLETE_NOTE, collect, terminate_process_group
from agentos.sandbox.types import SandboxRequest, SecurityLevel

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")


def _script(pidfile: Path, code: int) -> str:
    return (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "print('done', flush=True)\n"
        f"sys.exit({code})\n"
    )


def _kill(pidfile: Path) -> None:
    with contextlib.suppress(OSError, ValueError):
        os.kill(int(pidfile.read_text()), signal.SIGKILL)


@pytest.mark.asyncio
async def test_exit_with_a_child_holding_the_pipes(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _script(pidfile, 3),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        started = time.monotonic()
        collected = await collect(proc, timeout=10, terminate=terminate_process_group)
        elapsed = time.monotonic() - started

        assert collected.timed_out is False
        assert collected.incomplete is True
        assert proc.returncode == 3
        assert collected.stdout.text() == "done\n"
        assert collected.stderr_with_notes() == INCOMPLETE_NOTE
        assert elapsed < 5, f"returned after {elapsed:.2f} s"
    finally:
        _kill(pidfile)


@pytest.mark.asyncio
async def test_a_plain_exit_is_complete() -> None:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "print('ok')",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    collected = await collect(proc, timeout=10, terminate=terminate_process_group)

    assert (collected.timed_out, collected.incomplete) == (False, False)
    assert collected.stdout.text().splitlines() == ["ok"]
    assert collected.stderr_with_notes() == ""


@pytest.mark.asyncio
async def test_bubblewrap_backend_keeps_the_exit_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pidfile = tmp_path / "child.pid"
    monkeypatch.setattr(
        bubblewrap,
        "build_bwrap_argv",
        lambda _request, *, binary: [sys.executable, "-c", _script(pidfile, 0)],
    )
    backend = bubblewrap.BubblewrapBackend()
    monkeypatch.setattr(backend, "available", lambda: True)
    policy = build_policy(
        SecurityLevel.STANDARD, "shell.exec", tmp_path, SandboxSettings(sandbox=True)
    )
    request = SandboxRequest(argv=("true",), cwd=tmp_path, action_kind="shell.exec", policy=policy)
    try:
        result = await backend.run(request)

        assert result.timed_out is False
        assert result.returncode == 0
        assert result.stdout == "done\n"
        assert INCOMPLETE_NOTE in result.stderr
    finally:
        _kill(pidfile)
