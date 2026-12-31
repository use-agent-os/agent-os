"""Tests for config_store persistence."""

from __future__ import annotations

import datetime as dt
import os
import stat
import tomllib

import pytest

import agentos.gateway.config_migration as migration_module
from agentos.gateway.config import AgentEntryConfig, GatewayConfig
from agentos.onboarding.config_store import (
    PersistResult,
    default_config_path,
    load_config,
    persist_config,
    resolve_config_path,
    validate_config_payload,
)


def test_default_config_path_under_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    monkeypatch.delenv("AGENTOS_STATE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)  # no agentos.toml here
    p = default_config_path()
    assert p == tmp_path / ".agentos" / "config.toml"


def test_default_path_uses_env_when_set(tmp_path, monkeypatch):
    target = tmp_path / "explicit.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.chdir(tmp_path)
    assert default_config_path() == target


def test_default_path_prefers_cwd_when_present(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "agentos.toml").write_text("")
    monkeypatch.chdir(project)
    assert default_config_path() == project / "agentos.toml"


def test_resolve_config_path_ignores_cwd_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    monkeypatch.delenv("AGENTOS_STATE_DIR", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "agentos.toml").mkdir()
    monkeypatch.chdir(tmp_path)

    path, source = resolve_config_path(None)

    assert path == home / ".agentos" / "config.toml"
    assert source == "home"


def test_default_path_falls_back_to_home(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    monkeypatch.delenv("AGENTOS_STATE_DIR", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)  # no agentos.toml in cwd
    assert default_config_path() == home / ".agentos" / "config.toml"


def test_resolve_config_path_returns_source(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    project = tmp_path / "project"
    project.mkdir()
    (project / "agentos.toml").write_text("")
    monkeypatch.chdir(project)
    path, source = resolve_config_path(None)
    assert path == project / "agentos.toml"
    assert source == "cwd"


def test_persist_creates_file_with_mode_0600(tmp_path):
    cfg = GatewayConfig()
    target = tmp_path / "config.toml"
    result = persist_config(cfg, path=target)
    assert isinstance(result, PersistResult)
    assert target.exists()
    mode = stat.S_IMODE(os.stat(target).st_mode)
    if os.name == "nt":
        assert mode & stat.S_IWRITE
    else:
        assert mode == 0o600


def test_persist_creates_backup_when_target_exists(tmp_path):
    target = tmp_path / "config.toml"
    target.write_text("port = 18791\n")
    cfg = GatewayConfig()
    result = persist_config(cfg, path=target)
    assert result.backup_path is not None
    assert result.backup_path.exists()
    assert result.backup_path.name.startswith("config.toml.backup.")


def test_persist_atomic_no_leftover_tmp(tmp_path):
    target = tmp_path / "config.toml"
    cfg = GatewayConfig()
    persist_config(cfg, path=target)
    leftovers = [p for p in tmp_path.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []


def test_persist_validates_before_writing():
    with pytest.raises(Exception):
        validate_config_payload({"port": "not-a-port"})


def test_load_returns_gateway_config(tmp_path):
    target = tmp_path / "config.toml"
    target.write_text("port = 18792\n")
    cfg = load_config(target)
    assert cfg.port == 18792


def test_load_sets_config_path_for_existing_config(tmp_path):
    target = tmp_path / "config.toml"
    target.write_text("port = 18792\n")
    cfg = load_config(target)
    assert cfg.config_path == str(target)


def test_load_migrates_legacy_memory_config_before_validation(tmp_path):
    target = tmp_path / "config.toml"
    target.write_text(
        "\n".join(
            [
                "[memory]",
                'capture_mode = "archive_turn_pair"',
                "index_captured_turns = false",
                "prefetch_enabled = true",
                "prefetch_max_results = 3",
                "prefetch_min_score = 0.3",
                "",
            ]
        )
    )

    cfg = load_config(target)

    assert cfg.memory.capture_mode == "turn_pair"
    assert cfg.config_path == str(target)
    backups = sorted(tmp_path.glob("config.toml.backup.*"))
    assert backups
    backup_text = backups[-1].read_text()
    assert 'capture_mode = "archive_turn_pair"' in backup_text
    assert "index_captured_turns = false" in backup_text
    data = tomllib.loads(target.read_text())
    assert data["memory"]["capture_mode"] == "turn_pair"
    assert "index_captured_turns" not in data["memory"]
    assert "prefetch_enabled" not in data["memory"]
    assert "prefetch_max_results" not in data["memory"]
    assert "prefetch_min_score" not in data["memory"]


def test_migration_then_persist_keeps_distinct_backups_on_name_collision(
    tmp_path, monkeypatch
):
    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 5, 19, 20, 40, 0)
            if tz is not None:
                return value.replace(tzinfo=tz)
            return value

    monkeypatch.setattr(migration_module.datetime, "datetime", FixedDateTime)
    target = tmp_path / "config.toml"
    target.write_text(
        "\n".join(
            [
                "[memory]",
                'capture_mode = "archive_turn_pair"',
                "index_captured_turns = false",
                "",
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(target)
    cfg.port = 18793
    persist_config(cfg, path=target, backup=True)

    backups = sorted(tmp_path.glob("config.toml.backup.*"))
    assert len(backups) == 2
    backup_texts = [path.read_text(encoding="utf-8") for path in backups]
    assert any('capture_mode = "archive_turn_pair"' in text for text in backup_texts)
    assert any('capture_mode = "turn_pair"' in text for text in backup_texts)


def test_validate_config_payload_does_not_migrate_legacy_memory_payload() -> None:
    with pytest.raises(Exception):
        validate_config_payload({"memory": {"capture_mode": "archive_turn_pair"}})

    with pytest.raises(Exception):
        validate_config_payload({"memory": {"index_captured_turns": False}})

    with pytest.raises(Exception):
        validate_config_payload({"memory": {"prefetch_enabled": True}})

    with pytest.raises(Exception):
        validate_config_payload({"memory": {"cost": {"embedding_cache": True}}})


def test_persist_round_trip_preserves_unrelated(tmp_path):
    target = tmp_path / "config.toml"
    target.write_text(
        '[llm]\nprovider = "openrouter"\n'
        'model = "deepseek/deepseek-v4-flash"\n'
        'base_url = "https://openrouter.ai/api/v1"\n'
    )
    cfg = load_config(target)
    cfg.port = 18793
    persist_config(cfg, path=target)
    text = target.read_text()
    assert "openrouter" in text
    assert "18793" in text


def _save(target, change, chosen):
    cfg = load_config(target)
    change(cfg)
    before = cfg.model_dump()
    persist_config(cfg, path=target, chosen_paths=chosen)
    # Whatever is left out of the file, it still means the same config.
    after = load_config(target)
    assert after.model_dump() == before
    return tomllib.loads(target.read_text(encoding="utf-8"))


#: What every save writes, whatever it is about.
_STAMPS = {"version", "config_path", "state_dir", "workspace_dir"}


def test_a_save_adds_no_other_default_to_the_file(tmp_path):
    target = tmp_path / "config.toml"
    target.write_text(
        'log_level = "info"\n[llm]\nmodel = "some/model"\n[memory]\n', encoding="utf-8"
    )

    def change(cfg):
        cfg.search_max_results = 7

    saved = _save(target, change, {"search_max_results"})

    assert set(saved) - _STAMPS == {"log_level", "llm", "memory", "search_max_results"}
    assert saved["llm"] == {"model": "some/model"}
    assert saved["search_max_results"] == 7


def test_a_key_in_the_file_set_back_to_its_default_stays(tmp_path):
    target = tmp_path / "config.toml"
    target.write_text("search_max_results = 7\n[scheduler]\n", encoding="utf-8")
    default = GatewayConfig().search_max_results

    def change(cfg):
        cfg.search_max_results = default

    saved = _save(target, change, {"search_max_results"})

    assert saved["search_max_results"] == default


def test_a_chosen_default_is_written_though_the_file_had_no_such_key(tmp_path):
    target = tmp_path / "config.toml"
    target.write_text("", encoding="utf-8")

    saved = _save(target, lambda cfg: None, {"agentos_router.enabled"})

    assert saved["agentos_router"] == {"enabled": True}


def test_a_default_the_environment_overrides_is_written(tmp_path, monkeypatch):
    """Left out, the setting would come back as the environment's at the next start."""
    monkeypatch.setenv("AGENTOS_GATEWAY_SEARCH_MAX_RESULTS", "9")
    target = tmp_path / "config.toml"
    target.write_text("", encoding="utf-8")
    default = GatewayConfig.model_fields["search_max_results"].default

    def change(cfg):
        assert cfg.search_max_results == 9
        cfg.search_max_results = default

    saved = _save(target, change, set())

    assert saved["search_max_results"] == default


def test_a_default_that_depends_on_another_key_is_written(tmp_path):
    """Without its key, ``llm.base_url`` is the provider's own endpoint."""
    target = tmp_path / "config.toml"
    target.write_text("", encoding="utf-8")
    default_url = GatewayConfig().llm.base_url

    def change(cfg):
        cfg.agentos_router.enabled = False
        cfg.llm.provider = "anthropic"
        cfg.llm.base_url = default_url

    saved = _save(target, change, {"llm.provider"})

    assert saved["llm"]["base_url"] == default_url


def test_a_new_file_and_a_save_that_names_nothing_write_every_setting(tmp_path):
    target = tmp_path / "config.toml"
    persist_config(GatewayConfig(), path=target, chosen_paths={"port"})
    assert "search_max_results" in tomllib.loads(target.read_text(encoding="utf-8"))

    target.write_text("", encoding="utf-8")
    persist_config(GatewayConfig(), path=target)
    assert "search_max_results" in tomllib.loads(target.read_text(encoding="utf-8"))


def test_persist_omits_runtime_secret_paths(tmp_path):
    cfg = GatewayConfig()
    cfg.llm.api_key = "from-env"
    cfg.mark_runtime_secret("llm.api_key")

    target = tmp_path / "config.toml"
    persist_config(cfg, path=target)

    data = tomllib.loads(target.read_text())
    assert "api_key" not in data["llm"]


def test_env_sourced_llm_key_is_not_persisted(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-from-env")
    from agentos.gateway.llm_runtime import resolve_llm_runtime_config

    cfg = GatewayConfig(
        llm={
            "provider": "openrouter",
            "model": "deepseek/deepseek-v4-flash",
            "api_key": "",
            "api_key_env": "OPENROUTER_API_KEY",
        }
    )

    runtime = resolve_llm_runtime_config(cfg)
    assert runtime.api_key == "sk-from-env"

    target = tmp_path / "config.toml"
    persist_config(cfg, path=target)

    data = tomllib.loads(target.read_text())
    assert data["llm"]["api_key_env"] == "OPENROUTER_API_KEY"
    assert "api_key" not in data["llm"]
    assert "sk-from-env" not in target.read_text()


def test_load_nonexistent_returns_default(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    assert isinstance(cfg, GatewayConfig)
    assert cfg.port == 18791  # default


def test_persist_omits_empty_agents_table(tmp_path):
    target = tmp_path / "config.toml"

    persist_config(GatewayConfig(), path=target)

    data = tomllib.loads(target.read_text())
    assert "agents" not in data


def test_persist_round_trips_agents_list(tmp_path):
    target = tmp_path / "config.toml"
    cfg = GatewayConfig(agents=[AgentEntryConfig(id="ops", model="openai/test")])

    persist_config(cfg, path=target)
    loaded = load_config(target)

    assert len(loaded.agents) == 1
    assert loaded.agents[0].id == "ops"
    assert loaded.agents[0].model == "openai/test"


# -- config_write_lock ---------------------------------------------------------

_HOLD_LOCK = """
import sys, time
from agentos.onboarding.config_store import config_write_lock
with config_write_lock(sys.argv[1]):
    print("held", flush=True)
    if sys.argv[2] == "crash":
        import os
        os._exit(1)  # no release: the process dies holding it
    time.sleep(float(sys.argv[2]))
"""


def _hold_lock(path, mode: str):
    import subprocess
    import sys

    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLD_LOCK, str(path), mode],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "held"
    return proc


def test_config_write_lock_times_out_with_a_clear_error_while_another_process_holds_it(
    tmp_path,
):
    from agentos.onboarding.config_store import (
        ConfigChangedError,
        ConfigLockTimeoutError,
        config_write_lock,
    )

    target = tmp_path / "config.toml"
    holder = _hold_lock(target, "30")
    try:
        with pytest.raises(ConfigLockTimeoutError, match="nothing was saved") as caught:
            with config_write_lock(target, timeout=0.3):
                pass
        assert isinstance(caught.value, ConfigChangedError)  # the CLI's exit 2
    finally:
        holder.kill()
        holder.wait()
    # Its process gone, the lock is free again.
    with config_write_lock(target, timeout=5):
        pass


def test_config_write_lock_waits_for_the_holder_to_finish(tmp_path):
    import time

    from agentos.onboarding.config_store import config_write_lock

    target = tmp_path / "config.toml"
    holder = _hold_lock(target, "0.5")
    try:
        start = time.monotonic()
        with config_write_lock(target, timeout=20):
            waited = time.monotonic() - start
    finally:
        holder.wait()
    assert holder.returncode == 0
    assert waited > 0.1


def test_a_lock_left_by_a_crashed_command_blocks_no_one(tmp_path):
    from agentos.onboarding.config_store import config_write_lock

    target = tmp_path / "config.toml"
    crashed = _hold_lock(target, "crash")
    crashed.wait()
    assert (tmp_path / "config.toml.lock").exists()
    with config_write_lock(target, timeout=5):
        pass


def test_concurrent_writers_never_lose_a_write(tmp_path):
    """Each thread reads, then writes only if unchanged: every write lands or is refused."""
    import threading

    from agentos.onboarding.config_store import (
        ConfigChangedError,
        config_file_bytes,
        load_config,
        persist_config_unchanged_since,
    )

    target = tmp_path / "config.toml"
    persist_config(GatewayConfig(), path=target)
    saved: list[str] = []
    start = threading.Barrier(6)

    def writer(index: int) -> None:
        start.wait()
        for attempt in range(40):
            base = config_file_bytes(target)
            cfg = load_config(target)
            cfg.agents.append(AgentEntryConfig(id=f"w{index}"))
            try:
                persist_config_unchanged_since(cfg, base, path=target)
            except ConfigChangedError:
                continue
            saved.append(f"w{index}")
            return

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(a.id for a in load_config(target).agents) == sorted(saved)
    assert len(saved) == 6


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_config_write_lock_file_is_private(tmp_path):
    from agentos.onboarding.config_store import config_write_lock

    target = tmp_path / "config.toml"
    with config_write_lock(target):
        pass
    lock = tmp_path / "config.toml.lock"
    assert lock.stat().st_mode & 0o777 == 0o600
    lock.chmod(0o644)  # one created before the lock was private
    with config_write_lock(target):
        pass
    assert lock.stat().st_mode & 0o777 == 0o600
