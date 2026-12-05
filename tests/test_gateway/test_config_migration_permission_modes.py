"""An older config's permission keys are brought onto ``permissions.mode`` on load.

Every save writes the whole config, so a config saved before the permission
modes (2026.12.5) carries ``default_mode`` but no ``mode``, and the defaults of
the releases just before: ``owner_dm_mode = "on"`` and ``[acp]
owner_worktree_mode = "approve-all"``. Left there, those two read as choices.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
import tomli_w

from agentos import __version__
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_migration import (
    LEGACY_DEFAULT_MODE_TO_MODE,
    migrate_config_payload,
)
from agentos.onboarding.config_store import load_config
from agentos.permission_modes import configured_mode, mode_from_legacy_config
from agentos.permissions import configured_default_elevated, configured_owner_dm_mode

OLD = "2026.12.3.post1"


def _old_config(**permissions: object) -> dict[str, object]:
    """The shape a 2026.12.3 / 2026.12.4 save wrote."""
    return {
        "version": OLD,
        "permissions": {
            "default_mode": "bypass",
            "cron_default_mode": "bypass",
            "owner_dm_mode": "on",
            **permissions,
        },
        "acp": {"permission_mode": "ask", "owner_worktree_mode": "approve-all"},
    }


@pytest.mark.parametrize(("legacy", "mode"), sorted(LEGACY_DEFAULT_MODE_TO_MODE.items()))
def test_default_mode_gets_the_mode_it_already_meant(legacy: str, mode: str) -> None:
    result = migrate_config_payload({"permissions": {"default_mode": legacy}})

    permissions = result.payload["permissions"]
    assert permissions["mode"] == mode
    # Kept: ``agentos sandbox`` still writes it, and ``mode`` wins over it.
    assert permissions["default_mode"] == legacy
    assert result.changed


@pytest.mark.parametrize("legacy", sorted(LEGACY_DEFAULT_MODE_TO_MODE))
def test_the_translation_is_the_one_turns_use(legacy: str) -> None:
    before = SimpleNamespace(mode=None, default_mode=legacy)
    migrated = migrate_config_payload({"permissions": {"default_mode": legacy}}).payload
    after = SimpleNamespace(**migrated["permissions"])

    assert mode_from_legacy_config(legacy) is configured_mode(after)
    assert configured_mode(before) is configured_mode(after)


def test_the_default_default_mode_is_left_alone() -> None:
    """Every save writes ``default_mode = "bypass"``; it is Auto, what no ``mode`` is.

    Writing ``mode`` for it would make every saved config differ from the
    running one on its next read, and the gateway refuses to write over that.
    """
    result = migrate_config_payload({"permissions": {"default_mode": "bypass"}})

    assert "mode" not in result.payload["permissions"]
    assert not result.changed
    assert configured_mode(SimpleNamespace(**result.payload["permissions"])).value == "auto"


def test_a_fresh_config_survives_a_save_and_load_unchanged() -> None:
    payload = GatewayConfig().to_toml_dict()

    assert not migrate_config_payload(payload).changed


def test_the_sandboxed_posture_is_left_alone() -> None:
    """``default_mode = "off"`` with no ``mode`` is ``agentos sandbox on``; no mode names it."""
    config = {"permissions": {"default_mode": "off"}}
    result = migrate_config_payload(config)

    assert "mode" not in result.payload["permissions"]
    assert not result.changed
    assert configured_default_elevated(GatewayConfig(**result.payload)) is None


def test_a_mode_already_set_wins_and_is_untouched() -> None:
    result = migrate_config_payload({"permissions": {"mode": "ask", "default_mode": "full"}})

    assert result.payload["permissions"] == {"mode": "ask", "default_mode": "full"}
    assert not result.changed


def test_an_old_save_drops_the_stale_defaults() -> None:
    result = migrate_config_payload(_old_config())

    permissions = result.payload["permissions"]
    assert "mode" not in permissions  # default_mode = "bypass" is Auto already
    assert "owner_dm_mode" not in permissions
    assert "owner_worktree_mode" not in result.payload["acp"]
    assert result.payload["acp"]["permission_mode"] == "ask"
    assert set(result.removed_fields) == {
        "permissions.owner_dm_mode",
        "acp.owner_worktree_mode",
    }
    assert len(result.warnings) == 2
    # Marked as saved by this release, so a value set by hand later stays.
    assert result.payload["version"] == __version__


def test_your_direct_message_runs_as_the_old_on_did() -> None:
    """The old ``on`` asked only about warned commands: that is Auto now, not Ask."""
    before = GatewayConfig(
        **migrate_config_payload({"permissions": {"owner_dm_mode": "on"}}).payload
    )
    after = GatewayConfig(**migrate_config_payload(_old_config()).payload)

    assert configured_owner_dm_mode(before) == "on"  # Ask: every change and command
    assert configured_owner_dm_mode(after) == "bypass"  # Auto


def test_under_ask_your_direct_message_still_asks() -> None:
    after = GatewayConfig(**migrate_config_payload(_old_config(default_mode="on")).payload)

    assert after.permissions.mode == "ask"
    assert configured_owner_dm_mode(after) == "on"


@pytest.mark.parametrize("version", ["2026.12.5", "2026.12.5.post1", "2027.1.1"])
def test_a_save_by_this_release_or_later_is_a_choice(version: str) -> None:
    config = _old_config()
    config["version"] = version
    result = migrate_config_payload(config)

    assert result.payload["permissions"]["owner_dm_mode"] == "on"
    assert result.payload["acp"]["owner_worktree_mode"] == "approve-all"
    assert result.payload["version"] == version


@pytest.mark.parametrize("version", [None, "", "dev", 5])
def test_a_hand_written_file_is_not_second_guessed(version: object) -> None:
    config = _old_config()
    if version is None:
        config.pop("version")
    else:
        config["version"] = version
    result = migrate_config_payload(config)

    assert result.payload["permissions"]["owner_dm_mode"] == "on"
    assert result.payload["acp"]["owner_worktree_mode"] == "approve-all"


def test_other_values_from_an_old_save_are_choices() -> None:
    config = _old_config(owner_dm_mode="off")
    config["acp"] = {"owner_worktree_mode": "approve-reads"}
    result = migrate_config_payload(config)

    assert result.payload["permissions"]["owner_dm_mode"] == "off"
    assert result.payload["acp"]["owner_worktree_mode"] == "approve-reads"
    assert result.payload["version"] == OLD


def test_the_migration_runs_once() -> None:
    first = migrate_config_payload(_old_config())
    second = migrate_config_payload(first.payload)

    assert not second.changed
    assert second.payload == first.payload


def test_a_config_without_permissions_is_untouched() -> None:
    result = migrate_config_payload({"version": OLD, "llm": {"provider": "openrouter"}})

    assert "permissions" not in result.payload
    assert "acp" not in result.payload
    assert not result.changed


def test_loading_an_old_config_rewrites_it_with_a_backup(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    target.write_text(tomli_w.dumps(_old_config()), encoding="utf-8")

    config = load_config(target)

    assert configured_mode(config.permissions).value == "auto"
    assert config.permissions.owner_dm_mode is None
    assert config.acp.owner_worktree_mode is None
    on_disk = tomllib.loads(target.read_text(encoding="utf-8"))
    assert on_disk["permissions"]["default_mode"] == "bypass"
    assert "owner_dm_mode" not in on_disk["permissions"]
    assert "owner_worktree_mode" not in on_disk["acp"]
    backups = list(tmp_path.glob("config.toml.backup.*"))
    assert len(backups) == 1
    assert tomllib.loads(backups[0].read_text(encoding="utf-8")) == _old_config()

    # A second load finds nothing to do and writes no second backup.
    load_config(target)
    assert len(list(tmp_path.glob("config.toml.backup.*"))) == 1
