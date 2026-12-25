"""Operator-only node commands preserve connection and device identities."""

import json
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from agentos.cli.gateway_client import GatewayClient
from agentos.cli.nodes_cmd import app


@pytest.fixture
def rpc(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: None)
    monkeypatch.setattr(GatewayClient, "connect", AsyncMock())
    monkeypatch.setattr(GatewayClient, "close", AsyncMock())
    monkeypatch.setattr("agentos.cli.gateway_rpc._maybe_emit_update_notice", lambda **kw: None)
    call = AsyncMock(return_value={"state": "pending"})
    monkeypatch.setattr(GatewayClient, "call", call)
    return call


@pytest.mark.parametrize(
    ("args", "method", "params"),
    [
        (["list"], "node.list", {}),
        (["describe", "n"], "node.describe", {"id": "n"}),
        (["approvals"], "node.pair.list", {}),
        (["approve", "n", "-y"], "node.pair.approve", {"id": "n", "dangerous": []}),
        (
            ["approve", "n", "-y", "--dangerous", "camera.one", "--dangerous", "screen.capture"],
            "node.pair.approve",
            {"id": "n", "dangerous": ["camera.one", "screen.capture"]},
        ),
        (["reject", "n"], "node.pair.reject", {"id": "n"}),
        (["remove", "d"], "node.pair.remove", {"deviceId": "d"}),
    ],
)
def test_node_rpc(rpc: AsyncMock, args: list[str], method: str, params: dict) -> None:
    result = CliRunner().invoke(app, ["--json", *args])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"state": "pending"}
    rpc.assert_awaited_once_with(method, params)


def test_approval_requires_confirmation_and_an_operator(
    rpc: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = CliRunner().invoke(app, ["--json", "approve", "n"])
    assert result.exit_code == 2
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: "agent:main")
    assert CliRunner().invoke(app, ["approve", "n", "-y"]).exit_code == 1
    rpc.assert_not_awaited()
