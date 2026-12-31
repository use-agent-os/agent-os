"""``gateway start`` stops waiting when the gateway it started has exited.

It polled the port for its whole readiness timeout (60 s) although the child
had ended at once, for example because the port was taken, and then said only
that the gateway did not become ready.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli import gateway_lifecycle
from agentos.cli.main import app

runner = CliRunner()
Manager = gateway_lifecycle.GatewayLifecycleManager


class _Clock:
    """Stands in for ``time`` in the lifecycle module: sleeping costs nothing."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Child:
    """A spawned gateway that writes ``output`` and exits at ``exits_at``."""

    pid = 4242

    def __init__(self, clock: _Clock, log: Any, *, code: int, output: str, exits_at: float) -> None:
        self._clock, self._log, self._output = clock, log, output
        self._code, self._exits_at = code, exits_at

    def poll(self) -> int | None:
        return self._code if self._clock.now >= self._exits_at else None

    def write(self) -> None:
        self._log.write(self._output.encode())
        self._log.flush()


@pytest.fixture
def clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Clock:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "home"))
    monkeypatch.delenv("AGENTOS_GATEWAY_PORT", raising=False)
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    fake = _Clock()
    monkeypatch.setattr(gateway_lifecycle, "time", fake)
    monkeypatch.setattr(Manager, "_probe_health", lambda self: False)
    monkeypatch.setattr(Manager, "_probe_ready", lambda self: False)
    return fake


def _spawn(monkeypatch: pytest.MonkeyPatch, clock: _Clock, **child: Any) -> None:
    def _popen(argv: list[str], *, stdout: Any, **_kwargs: Any) -> _Child:
        process = _Child(clock, stdout, **child)
        process.write()
        return process

    monkeypatch.setattr(gateway_lifecycle.subprocess, "Popen", _popen)


def _no_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    def _terminate(self: Any, pid: int) -> bool:
        raise AssertionError("the pid may belong to another program by now")

    monkeypatch.setattr(Manager, "_terminate_pid", _terminate)


def _start(*args: str) -> tuple[int, dict[str, Any]]:
    result = runner.invoke(app, ["gateway", "start", "--port", "18888", *args, "--json"])
    assert result.stdout, result.exception
    return result.exit_code, json.loads(result.stdout)


@pytest.mark.parametrize("code", [1, 78, 0])
def test_start_ends_when_the_gateway_exits(monkeypatch, clock: _Clock, code: int) -> None:
    _no_signal(monkeypatch)
    log = gateway_lifecycle.gateway_log_path()
    log.parent.mkdir(parents=True)
    log.write_text("Gateway could not start: an older start\n", encoding="utf-8")
    _spawn(
        monkeypatch,
        clock,
        code=code,
        exits_at=1.0,
        output=(
            "Starting AgentOS gateway on 127.0.0.1:18888\n"
            "\x1b[31mGateway could not start:\x1b[0m cannot listen on 127.0.0.1:18888\n"
            "Choose another port with --port.\n"
        ),
    )

    exit_code, payload = _start()

    assert clock.now < 2.0
    assert exit_code == 1
    assert (payload["state"], payload["code"]) == ("start_failed", "GATEWAY_EXITED")
    assert payload["details"] == {
        "exitCode": code,
        "reason": (
            "Gateway could not start: cannot listen on 127.0.0.1:18888\n"
            "Choose another port with --port."
        ),
    }
    assert payload["details"]["reason"] in payload["message"]
    assert str(log) in payload["message"]
    assert not gateway_lifecycle.gateway_pidfile_path().exists()


def test_the_reason_of_a_crash_is_its_last_line(monkeypatch, clock: _Clock) -> None:
    _no_signal(monkeypatch)
    _spawn(
        monkeypatch,
        clock,
        code=1,
        exits_at=0.0,
        output="Traceback (most recent call last):\n  File x\nImportError: no module\n\n",
    )

    _code, payload = _start()

    assert payload["details"]["reason"] == "ImportError: no module"


def test_a_gateway_that_answers_does_not_hide_the_exit(monkeypatch, clock: _Clock) -> None:
    """Another one took the port in between: this start did not succeed."""
    _no_signal(monkeypatch)
    monkeypatch.setattr(Manager, "_probe_ready", lambda self: True)
    _spawn(monkeypatch, clock, code=1, exits_at=0.0, output="")

    exit_code, payload = _start()

    assert (exit_code, payload["code"], payload["details"]["reason"]) == (1, "GATEWAY_EXITED", "")


def test_a_gateway_that_still_boots_gets_the_whole_timeout(monkeypatch, clock: _Clock) -> None:
    stopped: list[int] = []
    monkeypatch.setattr(Manager, "_terminate_pid", lambda self, pid: stopped.append(pid) or True)
    _spawn(monkeypatch, clock, code=1, exits_at=1000.0, output="")

    exit_code, payload = _start("--timeout", "20")

    assert clock.now > 20
    assert (exit_code, payload["code"], stopped) == (1, "HEALTH_TIMEOUT", [4242])
