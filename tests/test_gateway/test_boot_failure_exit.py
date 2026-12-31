"""A gateway whose boot fails after its services are built ends, and soon.

The services hold SQLite connections, and each one runs a thread the
interpreter waits for at exit: a boot that raised without closing them
reported its error and then stayed, so a supervisor never restarted it.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import boot
from agentos.gateway.boot_lifecycle import (
    BootLedger,
    BootTracker,
    get_boot_tracker,
    set_boot_tracker,
)
from agentos.gateway.config import GatewayConfig
from agentos.gateway.readiness import set_gateway_readiness
from agentos.gateway.restart import set_restarter

# Runs ``agentos gateway run`` with a registry check that fails. By then the
# session database is open: the marker line says how many of its threads run.
_FAILING_GATEWAY = """
import sys, threading
from agentos.cli import gateway_cmd
from agentos.cli.main import app
from agentos.gateway.config import GatewayConfigError
from agentos.gateway.rpc import registry

error, survivor = sys.argv.pop(1), sys.argv.pop(1)

def fail(methods):
    sqlite = [t for t in threading.enumerate() if "_connection_worker" in t.name]
    print("OPEN-DATABASES", bool(sqlite), flush=True)
    if survivor == "survivor":
        gateway_cmd.FAILED_EXIT_GRACE_S = 0.2
        threading.Thread(target=threading.Event().wait).start()
    raise {"config": GatewayConfigError, "drift": RuntimeError}[error]("registry drift")

registry.validate_device_classes = fail
app()
"""


def _run_failing_gateway(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AGENTOS_GATEWAY_", "AGENTOS_AUTH_"))
    }
    env.update(
        AGENTOS_STATE_DIR=str(tmp_path / "state"),
        AGENTOS_OPENROUTER_LIVE_PRICING="0",
        AGENTOS_NO_UPDATE_NOTICE="1",
        NO_COLOR="1",
        PYTHONIOENCODING="utf-8",
    )
    # subprocess.run kills the process when the timeout runs out.
    return subprocess.run(
        [sys.executable, "-c", _FAILING_GATEWAY, *args, "gateway", "run", "--port", "18999"],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("survivor", ["closed", "survivor"])
@pytest.mark.parametrize(("error", "code"), [("drift", 1), ("config", 78)])
def test_a_failed_registry_check_ends_the_process(
    tmp_path: Path, error: str, code: int, survivor: str
) -> None:
    done = _run_failing_gateway(tmp_path, error, survivor)

    assert "OPEN-DATABASES True" in done.stdout
    assert done.returncode == code, done.stdout
    # The error is reported in full before the process ends.
    assert "registry drift" in done.stdout
    assert ("Traceback" in done.stdout) is (error == "drift")
    # The orderly shutdown ran, and nothing claimed to serve.
    assert "gateway.stopped" in done.stdout
    assert "gateway.started" not in done.stdout
    # Only a thread nothing closes needs the hard end.
    assert ("did not stop" in done.stdout) is (survivor == "survivor")


def _service_threads() -> set[threading.Thread]:
    return {
        thread
        for thread in threading.enumerate()
        if not thread.daemon and thread is not threading.main_thread()
    }


@pytest.fixture
def boot_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(boot, "emit_skill_filter_banner", lambda config: None)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.acquire", lambda self: None)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.release", lambda self: None)
    monkeypatch.setenv("AGENTOS_OPENROUTER_LIVE_PRICING", "0")
    # The boot sets this one itself; registered here, it is undone afterwards.
    monkeypatch.setenv("AGENTOS_GATEWAY_PORT", "18999")
    yield
    # What a shutdown that stopped half-way leaves installed.
    set_boot_tracker(None)
    set_gateway_readiness(None)
    set_restarter(None)


@pytest.mark.parametrize(
    "failing",
    [
        "build_turn_runner_from_services",  # the first step after the services
        "create_gateway_app",
        "uvicorn_config_kwargs",
        "bind_listen_sockets",
    ],
)
@pytest.mark.parametrize("close_trips", [False, True], ids=["clean-close", "close-trips"])
async def test_services_are_closed_whichever_step_fails(
    tmp_path: Path,
    boot_env: None,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
    close_trips: bool,
) -> None:
    def _fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boot step failed")

    monkeypatch.setattr(boot, failing, _fail)
    if close_trips:
        # A shutdown step before the services that raises must not keep them open.
        monkeypatch.setattr("agentos.gateway.lifecycle_hooks.run_shutdown_hooks_once", _fail)
    ledger = BootLedger(tmp_path / "boots.db")
    before = _service_threads()
    config = GatewayConfig(
        host="127.0.0.1",
        port=18999,
        state_dir=str(tmp_path / "state"),
        workspace_dir=str(tmp_path / "workspace"),
        control_ui={"enabled": False},
        channels={"channels": []},
    )

    with pytest.raises(RuntimeError, match="boot step failed"):
        await boot.start_gateway_server(
            config=config,
            run=True,
            boot_tracker=BootTracker(ledger),
            extra_listen_hosts=("localhost",),
        )

    # A database thread told to stop reports that just before it ends.
    left = {t for t in _service_threads() - before if "asyncio" not in t.name}
    for thread in left:
        thread.join(timeout=5)
    assert not {t for t in left if t.is_alive()}
    # Like any other failed start it does not count toward safe mode.
    assert ledger.unclean_since(0) == []
    if not close_trips:
        assert get_boot_tracker() is None


async def test_a_boot_stopped_by_a_signal_waits_for_that_shutdown() -> None:
    """The signal's own close() is under way: the failure must not cut it short."""
    closed: list[str] = []

    class _Services:
        task_runtime = None

        async def close(self) -> None:
            await asyncio.sleep(0)
            closed.append("services")

    class _Tracker:
        def note_stopping(self, reason: str) -> None: ...

        def mark_clean(self, reason: str) -> None:
            closed.append("clean")

        def mark_startup_failed(self, reason: str) -> None:
            closed.append("failed")

    handle = boot.GatewayServer(app=None, config=GatewayConfig())  # type: ignore[arg-type]
    handle._services = _Services()  # type: ignore[assignment]
    handle._boot_tracker = _Tracker()
    handle.request_shutdown("signal:SIGTERM")
    await handle.abort_startup(RuntimeError("cut off"))
    assert closed == ["services", "clean"]
