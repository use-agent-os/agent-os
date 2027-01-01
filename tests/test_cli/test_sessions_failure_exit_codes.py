"""``sessions delete``, ``export`` and ``resume`` exit non-zero when they did nothing.

They used to print the reason and exit 0, so a script took a transcript that was
never written, or a session that is still there, for done.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli import chat_cmd, gateway_client, sessions_cmd
from agentos.cli.gateway_client import GatewayRPCError

runner = CliRunner()

COMMANDS = [["delete", "aaa", "--yes"], ["export", "aaa"], ["resume", "aaa"]]


class _Client:
    """A gateway with one session, ``aaa``."""

    reachable = True
    delete_errors: list[str] = []

    async def connect(self, url: str, *, token: str | None = None) -> None:
        if not self.reachable:
            raise SystemExit("Cannot connect to AgentOS gateway")

    async def close(self) -> None:
        return None

    async def resolve_session(self, key: str) -> dict[str, Any]:
        if key != "aaa":
            raise GatewayRPCError(
                "sessions.resolve", message=f"Session not found: {key}", code="NOT_FOUND"
            )
        return {"session_key": "agent:main:cli:aaa"}

    async def preview_sessions(self, keys: list[str]) -> dict[str, Any]:
        return {"previews": [{"lastMessage": "hello"}]}

    async def session_history(self, key: str, limit: int = 1000) -> dict[str, Any]:
        return {"messages": []}

    async def delete_sessions(self, keys: list[str]) -> dict[str, Any]:
        return {"deleted": [] if self.delete_errors else keys, "errors": self.delete_errors}


@pytest.fixture(autouse=True)
def chats(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """The sessions a chat was opened on."""
    opened: list[str] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(gateway_client, "GatewayClient", _Client)
    monkeypatch.setattr(chat_cmd, "run_chat", lambda session_id: opened.append(session_id))
    return opened


@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: command[0])
def test_no_gateway(
    command: list[str], chats: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(_Client, "reachable", False)

    result = runner.invoke(sessions_cmd.app, command)

    assert result.exit_code == 1
    assert "Cannot connect to AgentOS gateway" in result.stderr
    assert chats == [] and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: command[0])
def test_a_session_the_gateway_does_not_have(
    command: list[str], chats: list[str], tmp_path: Path
) -> None:
    result = runner.invoke(sessions_cmd.app, [command[0], "nope", *command[2:]])

    assert result.exit_code == 2  # as `sessions show` answers it
    assert "Session not found: nope" in result.stderr
    assert chats == [] and list(tmp_path.iterdir()) == []


def test_a_delete_the_gateway_could_not_do(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Client, "delete_errors", ["agent:main:cli:aaa: database is locked"])

    result = runner.invoke(sessions_cmd.app, ["delete", "aaa", "--yes"])

    assert result.exit_code == 1
    assert "database is locked" in result.stdout


def test_an_export_that_cannot_be_written(tmp_path: Path) -> None:
    result = runner.invoke(sessions_cmd.app, ["export", "aaa", "-o", str(tmp_path / "no" / "a.md")])

    assert result.exit_code == 1
    assert "Could not write" in result.stderr


@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: command[0])
def test_what_was_done_exits_0(command: list[str], chats: list[str], tmp_path: Path) -> None:
    result = runner.invoke(sessions_cmd.app, command)

    assert result.exit_code == 0, result.output
    assert chats == (["agent:main:cli:aaa"] if command[0] == "resume" else [])
    assert len(list(tmp_path.iterdir())) == (command[0] == "export")
