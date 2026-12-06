"""A gateway that loses the pid lock must not touch the running one's operator file.

``wallets/operator.secret`` is how the CLI on the gateway's machine proves it is
the owner. A second ``gateway run`` (or a desktop app spawning one beside a
gateway started from a terminal) used to rotate that file before it found the
lock held and exited, leaving the running gateway with a secret nobody had: every
local CLI command was then bound as an agent ("… is the user's action; an agent
cannot do it") until the gateway restarted.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agentos.gateway import boot
from agentos.gateway.config import GatewayConfig


def _config(tmp_path: Path) -> GatewayConfig:
    return GatewayConfig(
        state_dir=str(tmp_path / "state"),
        workspace_dir=str(tmp_path / "workspace"),
        control_ui={"enabled": False},
        channels={"channels": []},
    )


def test_losing_the_pid_lock_leaves_the_operator_file_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[object] = []
    monkeypatch.setattr(
        "agentos.gateway.agent_surface.ensure_operator_file",
        lambda *args, **kwargs: written.append(args),
    )
    monkeypatch.setattr(boot, "_setup_file_logging", lambda config: None)
    monkeypatch.setattr(boot, "emit_skill_filter_banner", lambda config: None)

    def held(self: object) -> None:
        raise SystemExit(1)

    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.acquire", held)

    with pytest.raises(SystemExit):
        asyncio.run(boot.start_gateway_server(config=_config(tmp_path), run=True))

    assert written == []


def test_the_lock_holder_writes_the_operator_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    monkeypatch.setattr(
        "agentos.gateway.agent_surface.ensure_operator_file",
        lambda *args, **kwargs: order.append("operator_file"),
    )
    monkeypatch.setattr(boot, "_setup_file_logging", lambda config: None)
    monkeypatch.setattr(boot, "emit_skill_filter_banner", lambda config: None)

    class _StopError(Exception):
        pass

    def acquired(self: object) -> None:
        order.append("pid_lock")

    class _StopTracker:
        def start(self) -> bool:
            raise _StopError

    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.acquire", acquired)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.release", lambda self: None)

    with pytest.raises(_StopError):
        asyncio.run(
            boot.start_gateway_server(
                config=_config(tmp_path), run=True, boot_tracker=_StopTracker()
            )
        )

    assert order == ["pid_lock", "operator_file"]
