"""``agentos console``: the web console link, with the operator secret only on request."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentos.cli.main import app

runner = CliRunner()
SECRET = "s3cret-_value"


@pytest.fixture
def secret_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "operator.secret"
    path.write_text(SECRET + "\n", encoding="utf-8")
    monkeypatch.setenv("AGENTOS_OPERATOR_SECRET_FILE", str(path))
    monkeypatch.setenv("AGENTOS_GATEWAY_URL", "http://127.0.0.1:18791")
    for name in (
        "AGENTOS_AGENT_TOKEN",
        "AGENTOS_SESSION_KEY",
        "AGENTOS_AGENT",
        "AGENTOS_ACP_LEASE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: None)
    return path


def test_the_plain_link_carries_no_secret(secret_file: Path) -> None:
    result = runner.invoke(app, ["console"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "http://127.0.0.1:18791/control/"
    assert SECRET not in result.output


def test_unlock_puts_the_secret_in_the_fragment_only(secret_file: Path) -> None:
    result = runner.invoke(app, ["console", "--unlock"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == f"http://127.0.0.1:18791/control/#unlock={SECRET}"
    link = result.stdout.strip()
    assert "?" not in link.split("#")[0] and SECRET not in link.split("#")[0]


def test_unlock_is_refused_from_an_agents_session(
    secret_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: "AGENTOS_AGENT")
    result = runner.invoke(app, ["console", "--unlock"])
    assert result.exit_code == 1
    assert SECRET not in result.output


def test_unlock_is_refused_for_a_remote_gateway(
    secret_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTOS_GATEWAY_URL", "https://gw.example.com")
    result = runner.invoke(app, ["console", "--unlock"])
    assert result.exit_code == 1
    assert SECRET not in result.output


def test_unlock_without_a_secret_file_says_so(
    secret_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_file.unlink()
    result = runner.invoke(app, ["console", "--unlock"])
    assert result.exit_code == 1
    assert "No operator secret" in result.output
