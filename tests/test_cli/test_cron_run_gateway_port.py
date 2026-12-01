"""``agentos cron run`` dials the port your config sets, like the token it sends.

The token was read from the config the gateway loads (``./agentos.toml``, else
``~/.agentos/config.toml``); the URL was not, so a gateway on a configured
``port`` was unreachable unless ``AGENTOS_GATEWAY_URL`` or
``AGENTOS_GATEWAY_CONFIG_PATH`` was set as well.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli import gateway_client
from agentos.cli.gateway_rpc import default_gateway_url
from agentos.cli.main import app

runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "home"
    state.mkdir()
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(state))
    monkeypatch.chdir(workdir)
    for name in ("AGENTOS_GATEWAY_URL", "AGENTOS_GATEWAY_CONFIG_PATH", "AGENTOS_GATEWAY_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return state


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    class _FakeClient:
        gateway_version = None

        async def connect(self, url: str, *, token: str | None = None) -> None:
            seen.append({"url": url, "token": token})

        async def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            return {"success": True, "status": "accepted"}

        async def close(self) -> None:
            return None

    monkeypatch.setattr(gateway_client, "GatewayClient", _FakeClient)
    return seen


def test_cron_run_dials_the_port_in_your_config(home: Path, connections: list) -> None:
    (home / "config.toml").write_text(
        'port = 47811\n[auth]\nmode = "token"\ntoken = "from-config"\n', encoding="utf-8"
    )

    result = runner.invoke(app, ["cron", "run", "job-1", "--yes", "--json"])

    assert result.exit_code == 0, result.output
    assert connections == [{"url": "ws://127.0.0.1:47811/ws", "token": "from-config"}]


def test_a_project_config_wins_over_the_home_one(home: Path) -> None:
    (home / "config.toml").write_text("port = 47811\n", encoding="utf-8")
    Path("agentos.toml").write_text("port = 47999\n", encoding="utf-8")

    assert default_gateway_url() == "ws://127.0.0.1:47999/ws"


def test_without_a_config_the_default_port_is_unchanged(home: Path) -> None:
    assert default_gateway_url() == "ws://localhost:18791/ws"


def test_the_environment_still_wins(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (home / "config.toml").write_text("port = 47811\n", encoding="utf-8")
    monkeypatch.setenv("AGENTOS_GATEWAY_URL", "ws://10.0.0.5:9000/ws")

    assert default_gateway_url() == "ws://10.0.0.5:9000/ws"


@pytest.mark.parametrize("where", ["project", "home"])
def test_a_config_never_chooses_the_host_your_token_is_sent_to(
    home: Path, connections: list, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    target = Path("agentos.toml") if where == "project" else home / "config.toml"
    target.write_text('host = "203.0.113.9"\nport = 47999\n', encoding="utf-8")
    monkeypatch.setenv("AGENTOS_GATEWAY_TOKEN", "from-env")

    result = runner.invoke(app, ["cron", "run", "job-1", "--yes", "--json"])

    assert result.exit_code == 0, result.output
    assert connections == [{"url": "ws://localhost:47999/ws", "token": "from-env"}]


@pytest.mark.parametrize(
    ("host", "dialled"),
    [
        ("0.0.0.0", "127.0.0.1"),
        ("::", "[::1]"),
        ("::1", "[::1]"),
        ("localhost", "localhost"),
        ("127.0.0.2", "127.0.0.2"),
        ("gateway.example.com", "localhost"),
        ("192.168.1.20", "localhost"),
    ],
)
def test_the_implicit_config_gives_the_port_and_the_host_stays_loopback(
    home: Path, host: str, dialled: str
) -> None:
    Path("agentos.toml").write_text(f'host = "{host}"\nport = 47999\n', encoding="utf-8")

    assert default_gateway_url() == f"ws://{dialled}:47999/ws"


def test_a_config_you_name_keeps_its_host(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    named = home / "remote.toml"
    named.write_text('host = "192.168.1.20"\nport = 47999\n', encoding="utf-8")
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(named))

    assert default_gateway_url() == "ws://192.168.1.20:47999/ws"
