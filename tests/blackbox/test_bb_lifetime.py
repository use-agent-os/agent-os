"""How the fixture starts, watches and stops a gateway process.

These run stand-in processes (and one real gateway that fails to boot), not
the shared gateway, so they need no stub model.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import bb_gateway
import pytest
from bb_gateway import (
    OWNER_FILE,
    READY_TIMEOUT_S,
    SCRATCH_PREFIX,
    Gateway,
    _wait_ready,
    config_toml,
    free_port,
    start_gateway,
    stop_gateway,
    sweep_stale_scratch,
)

POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")


def _stand_in(tmp_path: Path, script: str) -> Gateway:
    """A process in its own group, launched the way the fixture launches a gateway."""
    root = tmp_path / "root"
    root.mkdir()
    log_path = root / "gateway.log"
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            start_new_session=sys.platform != "win32",
        )
    return Gateway(
        proc=proc,
        port=free_port(),
        root=root,
        log_path=log_path,
        netguard_log=root / "netguard.log",
    )


def _wait_for_line(path: Path, containing: str = "", timeout: float = 30.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        if text.endswith("\n") and containing in text:
            return text.strip()
        time.sleep(0.05)
    raise AssertionError(f"nothing written to {path}")


# The leader starts a child that ignores SIGTERM, so only the group SIGKILL
# ends it, and reports the child's pid.
_LEADER = (
    "import signal, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', "
    "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "print(1, flush=True); time.sleep(600)'], stdout=subprocess.PIPE)\n"
    "child.stdout.readline()\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(600)\n"
)


@POSIX_ONLY
def test_stop_signals_the_group_only_before_the_leader_is_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _stand_in(tmp_path, _LEADER)
    child_pid = int(_wait_for_line(gateway.log_path))
    sent: list[tuple[int, int | None]] = []
    real_signal_group = bb_gateway._signal_group

    def recording(pgid: int, sig: int) -> None:
        sent.append((sig, gateway.proc.returncode))
        real_signal_group(pgid, sig)

    monkeypatch.setattr(bb_gateway, "_signal_group", recording)

    stop_gateway(gateway)
    assert sent == [(signal.SIGTERM, None), (signal.SIGKILL, None)]
    assert gateway.proc.returncode == -signal.SIGTERM
    assert not gateway.root.exists()

    stop_gateway(gateway)  # A second stop signals nothing.
    assert len(sent) == 2

    # The SIGTERM-proof child went with its group (and its new parent reaps it).
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(child_pid, signal.SIGKILL)
        raise AssertionError("a child in the gateway's group outlived stop_gateway")


@POSIX_ONLY
def test_stop_does_not_signal_a_gateway_that_was_already_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _stand_in(tmp_path, "pass")
    gateway.proc.wait(timeout=30)
    sent: list[int] = []
    monkeypatch.setattr(bb_gateway, "_signal_group", lambda pgid, sig: sent.append(sig))
    stop_gateway(gateway)
    stop_gateway(gateway)
    assert sent == []


def test_stop_twice_is_harmless(tmp_path: Path) -> None:
    gateway = _stand_in(tmp_path, "import time; time.sleep(600)")
    stop_gateway(gateway)
    assert gateway.proc.returncode is not None
    stop_gateway(gateway)
    assert not gateway.root.exists()


def test_a_boot_failure_that_does_not_exit_ends_the_wait_quickly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway prints its traceback, then hangs at interpreter exit."""
    # The stand-in never exits and writes nothing more, so the test need not
    # sit out the grace a real gateway gets to finish its error and exit.
    monkeypatch.setattr(bb_gateway, "BOOT_FAILURE_EXIT_GRACE_S", 0.5)
    gateway = _stand_in(
        tmp_path,
        "import time\n"
        "print('Starting AgentOS gateway on 127.0.0.1', flush=True)\n"
        "print('Traceback (most recent call last):', flush=True)\n"
        "print('RuntimeError: bb stand-in boot failure', flush=True)\n"
        "time.sleep(600)\n",
    )
    try:
        # Timed from when the failure is in the log, so the stand-in's own
        # interpreter start (seconds on a loaded Windows runner) is not counted.
        _wait_for_line(gateway.log_path, "bb stand-in boot failure")
        started = time.monotonic()
        with pytest.raises(AssertionError) as failure:
            _wait_ready(gateway)
        elapsed = time.monotonic() - started
        assert gateway.proc.poll() is None, "the stand-in should still be running"
    finally:
        stop_gateway(gateway)
    message = str(failure.value)
    assert "boot failed and it is still running" in message
    assert "RuntimeError: bb stand-in boot failure" in message
    # Far under the 120 s readiness timeout it guards against. The wait reads
    # the log before probing and caps each connect probe, so a Windows refused
    # connection (about 2 s on its own) no longer stalls a round; the 15 s
    # bound still leaves room for a slow runner.
    assert elapsed < 15, f"the wait took {elapsed:.1f}s"


# Longer than a lull the wait may take for the end of the error: the CLI
# prints a config error one line at a time and only then exits.
MID_ERROR_PAUSE_S = 1.5


def test_a_boot_failure_still_being_written_is_reported_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first line of an error, then a pause, then the rest and the exit."""
    release = tmp_path / "release"
    gateway = _stand_in(
        tmp_path,
        "import os, sys, time\n"
        "print('AgentOS config error: the gateway configuration is invalid', flush=True)\n"
        "for _ in range(3000):\n"
        f"    if os.path.exists({str(release)!r}):\n"
        "        break\n"
        "    time.sleep(0.02)\n"
        "print('  updates.notify: Input should be a valid boolean', flush=True)\n"
        "sys.exit(78)\n",
    )
    try:
        _wait_for_line(gateway.log_path, "AgentOS config error")
        held_from = time.monotonic()

        def probe(port: int) -> bool:
            # Runs once a round, after the wait has looked at the log.
            if time.monotonic() - held_from >= MID_ERROR_PAUSE_S:
                release.touch()
            return False

        monkeypatch.setattr(bb_gateway, "_listening", probe)
        with pytest.raises(AssertionError) as failure:
            _wait_ready(gateway)
    finally:
        stop_gateway(gateway)
    message = str(failure.value)
    assert "gateway exited with 78" in message, message
    assert "AgentOS config error" in message, message
    assert "updates.notify" in message, message


def test_a_gateway_that_cannot_boot_fails_fast_with_its_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real gateway with an invalid config value: no retry, no 120 s wait."""
    bad = config_toml("http://127.0.0.1:9/v1").replace(
        "[updates]\nnotify = false", '[updates]\nnotify = "sometimes"'
    )
    assert 'notify = "sometimes"' in bad
    spawned: list[int] = []
    real_spawn = bb_gateway._spawn

    def counting(root: Path, port: int, stub_url: str, *launcher: Any) -> Gateway:
        spawned.append(port)
        return real_spawn(root, port, stub_url, *launcher)

    monkeypatch.setattr(bb_gateway, "_spawn", counting)
    started = time.monotonic()
    with pytest.raises(AssertionError) as failure:
        start_gateway("http://127.0.0.1:9/v1", config_text=bad)
    elapsed = time.monotonic() - started
    message = str(failure.value)
    assert "AgentOS config error" in message, message
    assert "updates.notify" in message, message
    assert len(spawned) == 1, "a config error is not retried"
    # Most of this is the real gateway's own start-up (interpreter, imports,
    # config load), which no fixture change can shorten; the bound only has
    # to tell a prompt failure from waiting out the ready timeout.
    assert elapsed < READY_TIMEOUT_S / 4, f"the boot failure took {elapsed:.1f}s to surface"


def test_stale_scratch_dirs_of_a_gone_run_are_swept(tmp_path: Path) -> None:
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=30)
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        owners = {"stale": gone.pid, "live": running.pid, "ours": os.getpid()}
        roots = {name: tmp_path / f"{SCRATCH_PREFIX}{name}" for name in (*owners, "unowned")}
        for name, root in roots.items():
            (root / "state").mkdir(parents=True)
            if name in owners:
                (root / OWNER_FILE).write_text(str(owners[name]), encoding="ascii")

        assert sweep_stale_scratch(tmp_path) == [roots["stale"]]
    finally:
        running.kill()
        running.wait(timeout=10)
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        f"{SCRATCH_PREFIX}{name}" for name in ("live", "ours", "unowned")
    ]
