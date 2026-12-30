"""``agentos nodes invoke`` sends one command and asks before a dangerous one."""

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from agentos.cli.gateway_client import GatewayClient
from agentos.cli.nodes_cmd import app

_ANSWER = {"id": "n", "command": "notify", "ok": True, "result": {"shown": True}, "durationMs": 3}


@pytest.fixture
def rpc(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: None)
    monkeypatch.setattr(GatewayClient, "connect", AsyncMock())
    monkeypatch.setattr(GatewayClient, "close", AsyncMock())
    monkeypatch.setattr("agentos.cli.gateway_rpc._maybe_emit_update_notice", lambda **kw: None)
    call = AsyncMock(return_value=_ANSWER)
    monkeypatch.setattr(GatewayClient, "call", call)
    return call


@pytest.mark.parametrize(
    ("args", "params"),
    [
        (["n", "notify"], {"id": "n", "command": "notify"}),
        (
            ["n", "notify", "--params", '{"title": "hi"}', "--timeout", "2.5"],
            {"id": "n", "command": "notify", "params": {"title": "hi"}, "timeoutMs": 2500},
        ),
        (["n", "system.run", "--yes"], {"id": "n", "command": "system.run"}),
        (["n", "Camera.Snap", "-y"], {"id": "n", "command": "Camera.Snap"}),
    ],
)
def test_invoke(rpc: AsyncMock, args: list[str], params: dict[str, Any]) -> None:
    result = CliRunner().invoke(app, ["--json", "invoke", *args])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == _ANSWER
    rpc.assert_awaited_once_with("node.invoke", params)


def test_the_answer_is_printed_for_a_person(rpc: AsyncMock) -> None:
    result = CliRunner().invoke(app, ["invoke", "n", "notify"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == _ANSWER and "\n" in result.output.strip()


@pytest.mark.parametrize(
    "command", ["system.run", "clipboard.read", "screen.capture", "camera.snap", "SYSTEM.RUN"]
)
def test_a_dangerous_command_is_confirmed(
    rpc: AsyncMock, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    # A script gets no prompt to answer, with ``--json`` or on a pipe.
    assert CliRunner().invoke(app, ["--json", "invoke", "n", command]).exit_code == 2
    assert CliRunner().invoke(app, ["invoke", "n", command], input="y\n").exit_code == 2
    rpc.assert_not_awaited()
    monkeypatch.setattr("agentos.cli.gateway_rpc._stdin_isatty", lambda: True)
    declined = CliRunner().invoke(app, ["invoke", "n", command], input="n\n")
    assert declined.exit_code != 0 and command in declined.output
    rpc.assert_not_awaited()
    accepted = CliRunner().invoke(app, ["invoke", "n", command], input="y\n")
    assert accepted.exit_code == 0, accepted.output
    rpc.assert_awaited_once_with("node.invoke", {"id": "n", "command": command})


def test_a_failure_the_node_reported_exits_1_with_the_answer(rpc: AsyncMock) -> None:
    failed = {**_ANSWER, "ok": False, "error": {"code": "denied", "message": "no"}}
    del failed["result"]
    rpc.return_value = failed
    result = CliRunner().invoke(app, ["--json", "invoke", "n", "notify"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == failed


@pytest.mark.parametrize(
    "args",
    [
        ["--params", "{not json"],
        ["--params", "[1]"],
        ["--params", '"text"'],
        ["--timeout", "0"],
        ["--timeout", "121"],
        ["--timeout", "-1"],
    ],
)
def test_bad_input_sends_nothing(rpc: AsyncMock, args: list[str]) -> None:
    assert CliRunner().invoke(app, ["--json", "invoke", "n", "notify", *args]).exit_code == 2
    rpc.assert_not_awaited()


def test_an_agent_session_cannot_invoke(rpc: AsyncMock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: "agent:main")
    assert CliRunner().invoke(app, ["invoke", "n", "notify"]).exit_code == 1
    rpc.assert_not_awaited()


def test_system_run_shows_params_before_confirmation(rpc, monkeypatch):
    monkeypatch.setattr("agentos.cli.gateway_rpc._stdin_isatty", lambda: True)
    args = ["invoke", "n", "system.run", "--params", '{"argv": ["uptime"]}']
    result = CliRunner().invoke(app, args, input="n\\n")
    assert result.exit_code != 0 and '"argv": ["uptime"]' in result.output
    rpc.assert_not_awaited()
