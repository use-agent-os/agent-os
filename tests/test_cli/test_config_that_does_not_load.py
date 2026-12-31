"""A slip in a hand edit of the config is said in a line by every command.

``gateway run`` did so; ``config get``, ``config set``, ``mcp``, ``skills``, ``channels``
and others ended in a traceback, which for a bad value also printed that value.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentos.cli.main import app

runner = CliRunner()

COMMANDS = [
    ["config", "get"],
    ["config", "set", "port", "18999"],
    ["mcp", "list"],
    ["mcp", "add", "docs", "--url", "https://mcp.example.com/mcp"],
    ["skills", "list"],
    ["channels", "list"],
    ["agents", "list"],
    ["sandbox", "status"],
]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(path))
    return path


@pytest.mark.parametrize("command", COMMANDS, ids=" ".join)
def test_a_file_that_is_not_toml(command: list[str], config: Path) -> None:
    config.write_text("port = 18999\n[llm\n", encoding="utf-8")

    result = runner.invoke(app, command)

    assert result.exit_code == 2, result.output
    assert result.stderr.startswith("Error: the config file is not valid TOML: ")
    assert "line 2" in result.stderr
    assert config.read_text(encoding="utf-8") == "port = 18999\n[llm\n"


@pytest.mark.parametrize("command", COMMANDS, ids=" ".join)
def test_a_value_that_is_not_valid(command: list[str], config: Path) -> None:
    """The setting is named, and its value, which can be a secret, is not shown."""
    config.write_text('[auth]\ntoken = ["s3cr3t"]\n', encoding="utf-8")

    result = runner.invoke(app, command)

    assert result.exit_code == 2, result.output
    assert "the gateway configuration is invalid" in result.stderr
    assert "  auth.token: " in result.stderr
    assert "s3cr3t" not in result.output


def test_json_gets_the_error_envelope(config: Path) -> None:
    config.write_text("port = \n", encoding="utf-8")

    result = runner.invoke(app, ["mcp", "list", "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "CONFIG_ERROR" and "not valid TOML" in error["message"]


def test_another_error_is_not_taken_for_it(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.gateway.config import GatewayConfig

    def fails(*_args: object) -> None:
        raise ValueError("something else")

    monkeypatch.setattr(GatewayConfig, "load", fails)

    result = runner.invoke(app, ["config", "get"])

    assert isinstance(result.exception, ValueError)
    assert str(result.exception) == "something else"


@pytest.mark.parametrize(
    "command", [["config", "reload"], ["acp", "run", "claude", "hi"]], ids=" ".join
)
def test_commands_with_their_own_answer_do_not_show_the_value(
    command: list[str], config: Path
) -> None:
    config.write_text('[auth]\ntoken = ["s3cr3t"]\n', encoding="utf-8")

    result = runner.invoke(app, [*command, "--config", str(config)])

    assert result.exit_code == 1, result.output
    assert "auth.token: " in result.output
    assert "s3cr3t" not in result.output
