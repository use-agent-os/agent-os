"""``agentos console``: the web console link; ``--unlock`` carries a single-use nonce."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli.main import app

runner = CliRunner()
SECRET = "s3cret-_value"
NONCE = "n0nce-_value"
_AGENT_ENV = ("AGENTOS_AGENT_TOKEN", "AGENTOS_SESSION_KEY", "AGENTOS_AGENT", "AGENTOS_ACP_LEASE")


@pytest.fixture
def secret_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "operator.secret"
    path.write_text(SECRET + "\n", encoding="utf-8")
    monkeypatch.setenv("AGENTOS_OPERATOR_SECRET_FILE", str(path))
    monkeypatch.setenv("AGENTOS_GATEWAY_URL", "http://127.0.0.1:18791")
    for name in _AGENT_ENV:
        monkeypatch.delenv(name, raising=False)
    # The real marker runs: no ancestor of the test runner is a gateway.
    monkeypatch.setattr("agentos.cli.gateway_client._ancestors", lambda: [])
    monkeypatch.setattr("agentos.cli.gateway_client._gateway_pid_candidates", lambda: set())
    return path


@pytest.fixture
def minted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Stand in for the running gateway: records what the CLI asked it."""
    calls: list[tuple[str, dict[str, Any]]] = []

    class _Client:
        async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            calls.append((method, params))
            return {"nonce": NONCE, "expiresInMs": 120_000}

    def fake(action: Any, **_: Any) -> Any:
        import asyncio

        return asyncio.run(action(_Client()))

    monkeypatch.setattr("agentos.cli.gateway_rpc.run_gateway_sync", fake)
    return calls


def test_the_plain_link_carries_nothing(secret_file: Path) -> None:
    result = runner.invoke(app, ["console"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "http://127.0.0.1:18791/control/"
    assert SECRET not in result.output


def test_unlock_puts_only_the_nonce_in_the_fragment(
    secret_file: Path, minted: list[tuple[str, dict[str, Any]]]
) -> None:
    result = runner.invoke(app, ["console", "--unlock"])
    assert result.exit_code == 0, result.output
    assert minted == [("operator.unlock.mint", {})]
    assert result.stdout.strip() == f"http://127.0.0.1:18791/control/inbox#unlock={NONCE}"
    assert SECRET not in result.output
    assert "120 seconds" in result.output and "Single-use" in result.output
    assert "the console's dialog 'Unlock this browser'" in result.output


def test_unlock_with_open_is_refused_and_nothing_is_minted(
    secret_file: Path, minted: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url, *a, **k: opened.append(url) or True)
    result = runner.invoke(app, ["console", "--unlock", "--open"])
    assert result.exit_code == 2
    assert "copy the printed link into your browser" in result.output
    assert minted == [] and opened == []  # no nonce minted, no browser argv
    assert NONCE not in result.output and SECRET not in result.output


def test_open_alone_still_opens_the_plain_link(
    secret_file: Path, minted: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url, *a, **k: opened.append(url) or True)
    result = runner.invoke(app, ["console", "--open"])
    assert result.exit_code == 0, result.output
    assert opened == ["http://127.0.0.1:18791/control/"] and minted == []


def test_lock_all_asks_the_gateway_to_revoke_every_session(
    secret_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class _Client:
        async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            calls.append(method)
            return {"revoked": 3}

    def fake(action: Any, **_: Any) -> Any:
        import asyncio

        return asyncio.run(action(_Client()))

    monkeypatch.setattr("agentos.cli.gateway_rpc.run_gateway_sync", fake)
    monkeypatch.setattr("agentos.cli.console_cmd._gateway_listening", lambda *a, **k: True)
    result = runner.invoke(app, ["console", "--lock-all"])
    assert result.exit_code == 0, result.output
    assert calls == ["operator.session.revoke_all"]
    assert "3 revoked" in result.output


def test_lock_all_works_while_the_gateway_is_stopped(
    secret_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from contextlib import closing

    state = tmp_path / "state"
    state.mkdir()
    with closing(sqlite3.connect(state / "sessions.db")) as conn:
        conn.execute("CREATE TABLE operator_proofs (id TEXT PRIMARY KEY, digest TEXT)")
        conn.executemany("INSERT INTO operator_proofs VALUES (?, ?)", [("a", "x"), ("b", "y")])
        conn.commit()
    config = tmp_path / "agentos.toml"
    config.write_text(f"state_dir = '{state}'\n", encoding="utf-8")  # literal: Windows paths
    monkeypatch.setattr("agentos.cli.console_cmd._gateway_listening", lambda *a, **k: False)

    result = runner.invoke(app, ["console", "--lock-all", "--config", str(config)])

    assert result.exit_code == 0, result.output
    assert "not running" in result.output and "2 remembered" in result.output
    with closing(sqlite3.connect(state / "sessions.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM operator_proofs").fetchone() == (0,)


def test_lock_all_with_no_database_yet_removes_nothing(
    secret_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "agentos.toml"
    config.write_text(f"state_dir = '{tmp_path / 'none'}'\n", encoding="utf-8")
    monkeypatch.setattr("agentos.cli.console_cmd._gateway_listening", lambda *a, **k: False)

    result = runner.invoke(app, ["console", "--lock-all", "--config", str(config)])

    assert result.exit_code == 0, result.output
    assert "removed 0" in result.output


@pytest.mark.parametrize("name", _AGENT_ENV)
def test_lock_all_is_refused_from_an_agents_session(
    secret_file: Path,
    minted: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    monkeypatch.setenv(name, "1")
    result = runner.invoke(app, ["console", "--lock-all"])
    assert result.exit_code == 1
    assert minted == []


@pytest.mark.parametrize("name", _AGENT_ENV)
def test_unlock_is_refused_from_an_agents_session_by_its_environment(
    secret_file: Path,
    minted: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    monkeypatch.setenv(name, "1")
    result = runner.invoke(app, ["console", "--unlock"])
    assert result.exit_code == 1
    assert "agent's session" in result.output
    assert minted == []  # the gateway was never asked
    assert SECRET not in result.output and NONCE not in result.output


def test_unlock_is_refused_when_a_gateway_is_an_ancestor_even_with_a_clean_environment(
    secret_file: Path, minted: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "agentos.cli.gateway_client._ancestors",
        lambda: [(4242, ["/usr/bin/python", "-m", "agentos", "gateway", "run"])],
    )
    result = runner.invoke(app, ["console", "--unlock"])
    assert result.exit_code == 1
    assert minted == []


def test_unlock_is_refused_for_a_remote_gateway(
    secret_file: Path, minted: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTOS_GATEWAY_URL", "https://gw.example.com")
    result = runner.invoke(app, ["console", "--unlock"])
    assert result.exit_code == 1
    assert minted == []
    assert SECRET not in result.output
