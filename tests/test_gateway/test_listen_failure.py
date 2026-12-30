"""A gateway that cannot listen on its port ends, with its services closed.

uvicorn answers a failed bind with ``sys.exit`` in a background task. The
gateway's own shutdown tripped on that before it closed its databases, and
their threads kept the process alive: it logged the error and stayed.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import boot
from agentos.gateway.boot import GatewayListenError
from agentos.gateway.boot_lifecycle import BootLedger, BootTracker, get_boot_tracker
from agentos.gateway.config import GatewayConfig


@pytest.fixture
def taken_port() -> Iterator[int]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield int(sock.getsockname()[1])


def test_gateway_run_on_a_taken_port_exits_with_an_error(tmp_path: Path, taken_port: int) -> None:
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
    done = subprocess.run(
        [sys.executable, "-m", "agentos.cli.main", "gateway", "run", "--port", str(taken_port)],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        check=False,
    )

    assert done.returncode == 1, done.stdout
    assert f"Gateway could not start: cannot listen on 127.0.0.1:{taken_port}" in done.stdout
    assert "--port" in done.stdout
    assert "Traceback" not in done.stdout
    # The orderly shutdown ran to its end, and nothing claimed to serve.
    assert "gateway.stopped" in done.stdout
    assert "gateway.started" not in done.stdout


def _service_threads() -> set[threading.Thread]:
    return {
        thread
        for thread in threading.enumerate()
        if not thread.daemon and thread is not threading.main_thread()
    }


@pytest.mark.parametrize("extra_hosts", [(), ("localhost",)], ids=["one-host", "two-hosts"])
async def test_services_are_closed_when_the_port_is_taken(
    tmp_path: Path,
    taken_port: int,
    extra_hosts: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(boot, "emit_skill_filter_banner", lambda config: None)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.acquire", lambda self: None)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.release", lambda self: None)
    monkeypatch.setenv("AGENTOS_OPENROUTER_LIVE_PRICING", "0")
    # The boot sets this one itself; registered here, it is undone afterwards.
    monkeypatch.setenv("AGENTOS_GATEWAY_PORT", str(taken_port))
    closed: list[Any] = []
    real_close = boot.ServiceContainer.close

    async def _close(self: Any) -> None:
        await real_close(self)
        closed.append(self)

    monkeypatch.setattr(boot.ServiceContainer, "close", _close)
    ledger = BootLedger(tmp_path / "boots.db")
    tracker = BootTracker(ledger)
    before = _service_threads()
    config = GatewayConfig(
        host="127.0.0.1",
        port=taken_port,
        state_dir=str(tmp_path / "state"),
        workspace_dir=str(tmp_path / "workspace"),
        control_ui={"enabled": False},
        channels={"channels": []},
    )

    with pytest.raises(GatewayListenError, match=f"cannot listen on 127.0.0.1:{taken_port}"):
        await boot.start_gateway_server(
            config=config, run=True, boot_tracker=tracker, extra_listen_hosts=extra_hosts
        )

    assert closed
    # Database threads that are left would keep the process alive. One that was
    # told to stop reports that just before it ends, so each gets time to end.
    left = {t for t in _service_threads() - before if "asyncio" not in t.name}
    for thread in left:
        thread.join(timeout=5)
    assert not {t for t in left if t.is_alive()}
    assert get_boot_tracker() is None
    # Like any other failed start it does not count toward safe mode.
    assert ledger.unclean_since(0) == []


def test_a_failed_bind_closes_the_listeners_before_it(
    taken_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Bound:
        closed = False

        def close(self) -> None:
            self.closed = True

    first = _Bound()

    def _bind(host: str, port: int) -> Any:
        if host == "first":
            return first
        raise GatewayListenError("taken")

    monkeypatch.setattr(boot, "bind_listen_socket", _bind)
    with pytest.raises(GatewayListenError):
        boot.bind_listen_sockets(["first", "second"], taken_port)
    assert first.closed


async def test_a_web_server_that_ends_during_startup_fails_the_start() -> None:
    class _Server:
        started = False
        should_exit = False

        async def serve(self) -> None:
            return None

    closed: list[str] = []

    class _Services:
        task_runtime = None

        async def close(self) -> None:
            closed.append("services")

    handle = boot.GatewayServer(app=None, config=GatewayConfig())  # type: ignore[arg-type]
    handle._server = _Server()  # type: ignore[assignment]
    handle._services = _Services()  # type: ignore[assignment]
    with pytest.raises(GatewayListenError, match="ended before it was ready"):
        await handle.listen(["127.0.0.1"], 18999)
    assert closed == ["services"]
