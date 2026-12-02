"""#4160 S4: with ``[sandbox] reap_detached`` on, what a host command detached
with ``setsid`` ends with the command.

``exec_command`` kills its process group when the command ends, but
``setsid`` leaves the group: 50 of 50 ``(setsid sleep 60 &)`` children
outlived the command. With the setting on (Linux) the host shell runs under
``agentos/sandbox/subreaper.py``, which makes itself the child subreaper, so
orphans are re-parented to it, and stops every descendant when the command
ends, times out or is cancelled. Off, the default, the shell runs bare as it
always did: build servers and services dev tools daemonise on purpose survive.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.config_roots import OPERATOR_ONLY_CONFIG_ROOTS, touches_root
from agentos.sandbox import integration, subreaper
from agentos.sandbox.config import SandboxSettings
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
def reap_detached(request: pytest.FixtureRequest) -> Iterator[bool]:
    """Configure the sandbox runtime (sandbox off) with ``reap_detached`` on or off."""
    enabled = bool(getattr(request, "param", True))
    previous = integration.get_runtime()
    integration.configure_runtime(SandboxSettings(reap_detached=enabled))
    try:
        yield enabled
    finally:
        integration._runtime = previous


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
async def test_fifty_setsid_children_end_with_the_command(
    reap_detached: bool, pidfile: Path
) -> None:
    result = await shell.exec_command(_escape(pidfile, ESCAPEES), timeout=30)

    assert result.startswith("exit_code=0\n"), result
    pids = _pids(pidfile)
    assert len(pids) == ESCAPEES
    survivors = _survivors(pids)
    assert not survivors, f"{len(survivors)}/{ESCAPEES} setsid children survived"
    assert result.endswith(
        f"[{ESCAPEES} leftover process(es) stopped at command end "
        "([sandbox] reap_detached); use background_process for long-running services]"
    ), result[-300:]


@pytest.mark.asyncio
async def test_setsid_children_end_with_a_timeout(reap_detached: bool, pidfile: Path) -> None:
    command = _escape(pidfile, 5) + "; sleep 60"

    result = await shell.exec_command(command, timeout=2)

    assert result.startswith("[timeout after 2")
    pids = _pids(pidfile)
    assert len(pids) == 5
    assert not _survivors(pids), "setsid children survived the timeout"


@pytest.mark.asyncio
async def test_setsid_children_end_with_a_cancelled_call(
    reap_detached: bool, pidfile: Path
) -> None:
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
async def test_exit_status_is_the_commands(reap_detached: bool) -> None:
    assert (await shell.exec_command("echo out; exit 3", timeout=10)).startswith("exit_code=3\nout")
    assert (await shell.exec_command("kill -TERM $$", timeout=10)).startswith("exit_code=-15\n")


@pytest.mark.asyncio
async def test_environment_is_passed_through_unchanged(
    reap_detached: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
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


@pytest.mark.asyncio
async def test_no_leftover_no_note(reap_detached: bool) -> None:
    result = await shell.exec_command("echo hi", timeout=10)

    assert result == "exit_code=0\nhi\n"


async def _bare_and_wrapped(command: str) -> tuple[str, str]:
    """*command*'s output from a bare ``/bin/sh -c`` and through ``exec_command``."""
    bare = await asyncio.create_subprocess_shell(
        command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    bare_out, _ = await asyncio.wait_for(bare.communicate(), timeout=10)
    wrapped = await shell.exec_command(command, timeout=10)
    return f"exit_code={bare.returncode}\n{bare_out.decode()}", wrapped


@pytest.mark.asyncio
async def test_signal_dispositions_are_a_bare_shells(reap_detached: bool, tmp_path: Path) -> None:
    """CPython ignores SIGPIPE and SIGXFSZ, and ignoring survives ``exec``:
    the wrapper must reset them, as ``restore_signals`` does for a bare shell."""
    assert shell._host_shell_argv("true") is not None
    # From a script: exec_command refuses a command line naming /proc.
    probe = tmp_path / "signals.sh"
    probe.write_text("grep -E '^Sig(Ign|Blk)' /proc/self/status\n")

    bare, wrapped = await _bare_and_wrapped(f"sh {probe}")

    assert "SigIgn:" in bare
    assert wrapped == bare


@pytest.mark.asyncio
async def test_a_pipe_into_head_ends_at_once(reap_detached: bool) -> None:
    started = time.monotonic()
    result = await shell.exec_command(
        "yes | head -1; while :; do echo y; done | head -1; echo done", timeout=20
    )

    assert result == "exit_code=0\ny\ny\ndone\n"
    assert time.monotonic() - started < 5
    assert "Broken pipe" not in result


@pytest.mark.parametrize("reap_detached", [False], indirect=True)
@pytest.mark.asyncio
async def test_off_by_default_detached_processes_survive(
    reap_detached: bool, pidfile: Path
) -> None:
    """The default: the shell runs bare, as before, and a daemon it started
    with ``setsid`` (a build server, ``pg_ctl start``) keeps running."""
    assert SandboxSettings().reap_detached is False
    result = await shell.exec_command(_escape(pidfile, 2), timeout=30)

    assert result.startswith("exit_code=0\n"), result
    assert "leftover" not in result
    pids = _pids(pidfile)
    assert len(pids) == 2
    assert all(_alive(pid) for pid in pids)


def test_off_without_a_runtime() -> None:
    previous = integration.get_runtime()
    integration.reset_runtime()
    try:
        assert shell._reap_detached_enabled() is False
    finally:
        integration._runtime = previous


def test_the_setting_is_owner_only() -> None:
    assert touches_root("sandbox.reap_detached", OPERATOR_ONLY_CONFIG_ROOTS)


def test_the_host_shell_runs_under_the_wrapper() -> None:
    argv = shell._host_shell_argv("true", 7)

    assert argv is not None
    assert argv[1:3] == ["-I", "-S"]
    assert argv[3] == subreaper.__file__
    assert argv[4:] == ["--report-fd", "7", "/bin/sh", "-c", "true"]


def test_descendants_scan_fallback_matches_the_children_files() -> None:
    """Against a parent of our own, so other children of the test process
    coming and going between the two reads cannot flake it."""
    parent = subprocess.Popen(
        ["/bin/sh", "-c", "sleep 30 & sleep 30 & sleep 30 & wait"],
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 10
        while len(subreaper._children(parent.pid)) < 3:
            assert time.monotonic() < deadline, "the children never started"
            time.sleep(0.01)
        tree = subreaper._children_by_parent()

        assert sorted(tree.get(parent.pid, [])) == sorted(subreaper._children(parent.pid))
    finally:
        os.killpg(parent.pid, signal.SIGKILL)
        parent.wait()
