"""CLI tests for ``agentos config set``."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentos.cli.config_cmd import _set_key
from agentos.cli.main import app
from agentos.gateway.config import GatewayConfig
from agentos.onboarding.config_store import load_config
from agentos.skills.config_vars import _value_at

runner = CliRunner()


def test_set_key_creates_nested_skills_config() -> None:
    data = GatewayConfig().to_toml_dict()
    assert "config" not in data.get("skills", {})
    assert _set_key(data, "skills.config.wiki.path", "/srv/wiki") is True
    assert data["skills"]["config"]["wiki"]["path"] == "/srv/wiki"
    cfg = GatewayConfig.model_validate(data)
    assert _value_at(cfg, "wiki.path") == "/srv/wiki"


def test_set_key_rejects_unknown_keys_outside_skills_config() -> None:
    data = GatewayConfig().to_toml_dict()
    assert _set_key(data, "skills.no_such_key", "x") is False
    assert _set_key(data, "skills.max_skills_prompt_chars", 32000) is True


def test_config_set_persists_documented_wiki_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "state"))
    cfg_path = tmp_path / "config.toml"
    result = runner.invoke(
        app,
        [
            "config",
            "set",
            "skills.config.wiki.path",
            "/srv/wiki",
            "--config",
            str(cfg_path),
        ],
    )
    assert result.exit_code == 0, result.output
    loaded = load_config(cfg_path)
    assert _value_at(loaded, "wiki.path") == "/srv/wiki"


def test_config_set_existing_model_field_still_works(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "state"))
    cfg_path = tmp_path / "config.toml"
    result = runner.invoke(
        app,
        [
            "config",
            "set",
            "skills.max_skills_prompt_chars",
            "32000",
            "--config",
            str(cfg_path),
        ],
    )
    assert result.exit_code == 0, result.output
    loaded = load_config(cfg_path)
    assert loaded.skills.max_skills_prompt_chars == 32000


def test_config_set_unknown_key_still_fails(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "state"))
    cfg_path = tmp_path / "config.toml"
    result = runner.invoke(
        app,
        ["config", "set", "skills.no_such_key", "x", "--config", str(cfg_path)],
    )
    assert result.exit_code == 1
    assert "Key not found" in result.output
    assert not cfg_path.exists()


@pytest.fixture
def gateway_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A state dir of its own, no config file named or in the cwd: the default file."""
    home = tmp_path / "state"
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(home))
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "200")
    return home


def test_config_set_without_config_rejects_unknown_key(gateway_home: Path) -> None:
    result = runner.invoke(app, ["config", "set", "gateway.port", "18791"])
    assert result.exit_code == 1
    assert "Key not found" in result.output
    assert not (gateway_home / "config.toml").exists()


class TestSetWritesTheGatewaysFile:
    """Without ``--config`` the setting lands in the file the gateway loads."""

    def test_the_default_file_under_the_state_dir(self, gateway_home: Path) -> None:
        result = runner.invoke(app, ["config", "set", "acp.allowed_cwds", '["~/Code/my-app"]'])

        assert result.exit_code == 0, result.output
        target = gateway_home / "config.toml"
        assert GatewayConfig.load(target).acp.allowed_cwds == ["~/Code/my-app"]
        assert str(target) in result.output and "default in $HOME" in result.output
        assert "export " not in result.output

    def test_the_file_the_environment_names(self, gateway_home: Path, monkeypatch) -> None:
        named = gateway_home.parent / "named.toml"
        monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(named))

        result = runner.invoke(app, ["config", "set", "skills.config.wiki.path", "/srv/wiki"])

        assert result.exit_code == 0, result.output
        assert _value_at(load_config(named), "wiki.path") == "/srv/wiki"
        assert str(named) in result.output and "AGENTOS_GATEWAY_CONFIG_PATH" in result.output
        assert not (gateway_home / "config.toml").exists()

    def test_an_agentos_toml_in_the_cwd(self, gateway_home: Path) -> None:
        local = gateway_home.parent / "agentos.toml"
        local.write_text("port = 18790\n", encoding="utf-8")

        result = runner.invoke(app, ["config", "set", "port", "18800"])

        assert result.exit_code == 0, result.output
        assert load_config(local).port == 18800
        assert "found in cwd" in result.output
        assert not (gateway_home / "config.toml").exists()

    def test_it_says_whether_a_restart_is_needed(self, gateway_home: Path) -> None:
        restart = runner.invoke(app, ["config", "set", "port", "18800"])
        live = runner.invoke(app, ["config", "set", "memory.recall.enabled", "false"])

        assert "Restart the gateway to apply this setting." in restart.output
        assert "applies this setting without a restart" in live.output

    def test_an_owner_only_key_a_running_gateway_holds_names_config_reload(
        self, gateway_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A running gateway: this process may not approve the owner-only key it wrote.
        monkeypatch.setattr(
            "agentos.gateway.config_approval.record_write",
            lambda _before, _after, _path: ["acp.allowed_cwds"],
        )

        result = runner.invoke(app, ["config", "set", "acp.allowed_cwds", '["~/Code/my-app"]'])

        assert result.exit_code == 0, result.output
        assert "Not applied until you approve them: acp.allowed_cwds" in result.output
        assert "agentos config reload" in result.output

    def test_a_value_with_markup_or_spaces_is_written_as_given(self, gateway_home: Path) -> None:
        for value in ("/srv/team data/My Projects", "/srv/projects[archive]/ws"):
            result = runner.invoke(app, ["config", "set", "workspace_dir", value])
            assert result.exit_code == 0, result.output
            assert load_config(gateway_home / "config.toml").workspace_dir == value


def test_config_reload_asks_the_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    """``agentos config reload`` is the operator's way to apply held file edits."""
    from agentos.cli import gateway_rpc

    calls: list[tuple[str, dict]] = []

    class _Client:
        async def call(self, method: str, params: dict | None = None) -> dict:
            calls.append((method, params or {}))
            return {"changed": ["trading.daily_cap_usd"], "restartRequired": []}

    def fake_sync(action, **_kwargs):  # type: ignore[no-untyped-def]
        import asyncio

        return asyncio.run(action(_Client()))

    monkeypatch.setattr(gateway_rpc, "run_gateway_sync", fake_sync)
    # A gateway owns the state: it applies the file (and decides who asks).
    from agentos.gateway import config_approval

    monkeypatch.setattr(config_approval, "owning_gateway_pid", lambda _payload: 4242)
    result = runner.invoke(app, ["config", "reload"])
    assert result.exit_code == 0, result.output
    assert calls == [("config.reload", {})]
    assert "trading.daily_cap_usd" in result.output
