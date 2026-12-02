"""#4160 S4: what a host command detached with ``setsid`` ends with the command.

``exec_command`` kills its process group when the command ends, but
``setsid`` leaves the group: 50 of 50 ``(setsid sleep 60 &)`` children
outlived the command. On Linux the host shell now runs under
``agentos/sandbox/subreaper.py``, which makes itself the child subreaper, so
orphans are re-parented to it, and stops every descendant when the command
ends, times out or is cancelled.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.sandbox import subreaper
from agentos.tools.builtin import shell

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="PR_SET_CHILD_SUBREAPER is Linux-only"
)

ESCAPEES = 50


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _survivors(pids: list[int], within: float = 2.0) -> list[int]:
    deadline = time.monotonic() + within
    while True:
        left = [pid for pid in pids if _alive(pid)]
        if not left or time.monotonic() > deadline:
            return left
        time.sleep(0.02)


def _pids(pidfile: Path) -> list[int]:
    with contextlib.suppress(OSError):
        return [int(line) for line in pidfile.read_text().split()]
    return []


@pytest.fixture
def pidfile(tmp_path: Path) -> Iterator[Path]:
    """Where each escapee writes its pid; anything still alive is killed after."""
    path = tmp_path / "escapees.pids"
    yield path
    for pid in _pids(path):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def _escape(pidfile: Path, count: int) -> str:
    """Start *count* ``setsid`` sleepers, then wait until all wrote their pid."""
    return (
        f"for i in $(seq {count}); do "
        f"(setsid sh -c 'echo $$ >> {pidfile}; exec sleep 60' &); done; "
        f'while [ "$(wc -l < {pidfile} 2>/dev/null || echo 0)" -lt {count} ]; '
        "do sleep 0.02; done"
    )


@pytest.mark.asyncio
async def test_fifty_setsid_children_end_with_the_command(pidfile: Path) -> None:
    result = await shell.exec_command(_escape(pidfile, ESCAPEES), timeout=30)

    assert result.startswith("exit_code=0\n"), result
    pids = _pids(pidfile)
    assert len(pids) == ESCAPEES
    survivors = _survivors(pids)
    assert not survivors, f"{len(survivors)}/{ESCAPEES} setsid children survived"


@pytest.mark.asyncio
async def test_setsid_children_end_with_a_timeout(pidfile: Path) -> None:
    command = _escape(pidfile, 5) + "; sleep 60"

    result = await shell.exec_command(command, timeout=2)

    assert result.startswith("[timeout after 2")
    pids = _pids(pidfile)
    assert len(pids) == 5
    assert not _survivors(pids), "setsid children survived the timeout"


@pytest.mark.asyncio
async def test_setsid_children_end_with_a_cancelled_call(pidfile: Path) -> None:
    task = asyncio.ensure_future(shell.exec_command(_escape(pidfile, 5) + "; sleep 60"))
    try:
        deadline = time.monotonic() + 20
        while len(_pids(pidfile)) < 5:
            assert time.monotonic() < deadline, "the escapees never started"
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=10)
        assert not _survivors(_pids(pidfile)), "setsid children survived the cancel"
    finally:
        task.cancel()


# ── what the wrapper must not change ───────────────────────────────────────


@pytest.mark.asyncio
async def test_exit_status_is_the_commands() -> None:
    assert (await shell.exec_command("echo out; exit 3", timeout=10)).startswith("exit_code=3\nout")
    assert (await shell.exec_command("kill -TERM $$", timeout=10)).startswith("exit_code=-15\n")


@pytest.mark.asyncio
async def test_environment_is_passed_through_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """Under the C locale the wrapper's interpreter sets ``LC_CTYPE`` in its
    own environment (PEP 538); the command must not inherit that."""
    monkeypatch.setenv("LANG", "C")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_CTYPE", raising=False)

    result = await shell.exec_command(
        'echo "ctype=${LC_CTYPE-unset} extra=$AGENTOS_TEST_EXTRA"',
        timeout=10,
        env={"AGENTOS_TEST_EXTRA": "kept"},
    )

    assert "ctype=unset extra=kept" in result


def test_the_host_shell_runs_under_the_wrapper() -> None:
    argv = shell._host_shell_argv("true")

    assert argv is not None
    assert argv[1:3] == ["-I", "-S"]
    assert argv[3] == subreaper.__file__
    assert argv[4:] == ["/bin/sh", "-c", "true"]


def test_descendants_scan_fallback_matches_the_children_files() -> None:
    proc = os.getpid()
    tree = subreaper._children_by_parent()

    assert sorted(tree.get(proc, [])) == sorted(subreaper._children(proc))
