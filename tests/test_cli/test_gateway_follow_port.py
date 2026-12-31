"""``gateway restart`` / ``stop`` / ``status`` and ``upgrade`` find the running gateway.

They looked at the config's port only. With the gateway on another one,
``restart`` started a second gateway in the same state directory, which could
not run, and waited a minute for it. ``upgrade`` said that no gateway ran and
left the old version running. The same goes for a gateway started with
``--listen``, on another host than the config's.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.application.gateway_pidlock import LOCK_FILENAME, PID_FILENAME, try_lock
from agentos.cli import gateway_cmd, gateway_lifecycle, upgrade_cmd
from agentos.cli.main import app
from agentos.gateway.pidlock import GatewayPidLock
from agentos.paths import default_agentos_home

runner = CliRunner()
Manager = gateway_lifecycle.GatewayLifecycleManager

CONFIG_PORT = 18791
OTHER_PORT = 19876
GATEWAY_PID = 4242


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "home"))
    monkeypatch.delenv("AGENTOS_GATEWAY_PORT", raising=False)
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    monkeypatch.setattr(gateway_cmd, "gateway_handshake_version", lambda **_: None)
    monkeypatch.setattr(gateway_cmd, "gateway_runtime_probe", lambda **_: None)

    def _no_spawn(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("no second gateway may be started")

    monkeypatch.setattr(gateway_lifecycle.subprocess, "Popen", _no_spawn)


@pytest.fixture
def hold_lock() -> Iterator[Callable[..., None]]:
    """Write ``gateway.pid`` and, for a live gateway, hold its lock."""
    handles: list[Any] = []

    def _hold(
        *,
        port: int | None,
        live: bool = True,
        start_ts: str = "first",
        state: Path | None = None,
    ) -> None:
        state = state or default_agentos_home() / "state"
        state.mkdir(parents=True, exist_ok=True)
        record: dict[str, Any] = {"pid": GATEWAY_PID, "start_ts": start_ts}
        if port is not None:
            record["port"] = port
        (state / PID_FILENAME).write_text(json.dumps(record), encoding="utf-8")
        handle = open(state / LOCK_FILENAME, "a+b")
        handles.append(handle)
        if live:
            assert try_lock(handle)

    yield _hold
    for handle in handles:
        handle.close()


def _answering(monkeypatch: pytest.MonkeyPatch, *ports: int) -> None:
    monkeypatch.setattr(Manager, "_probe_health", lambda self: self.port in ports)
    monkeypatch.setattr(Manager, "_probe_ready", lambda self: self.port in ports)


def _pids(monkeypatch: pytest.MonkeyPatch, *pids: int) -> None:
    monkeypatch.setattr(Manager, "_pid_running", lambda self, pid: pid in pids)


def _managed_record(port: int, *, config_path: str | None = None, host: str = "127.0.0.1") -> None:
    path = gateway_lifecycle.gateway_pidfile_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {"pid": GATEWAY_PID, "host": host, "port": port}
    if config_path is not None:
        record["configPath"] = config_path
    path.write_text(json.dumps(record), encoding="utf-8")


def _invoke(*args: str) -> tuple[int, dict[str, Any]]:
    result = runner.invoke(app, ["gateway", *args, "--json"])
    assert result.stdout, result.exception
    return result.exit_code, json.loads(result.stdout)


def test_the_running_gateway_records_its_port(tmp_path: Path) -> None:
    lock = GatewayPidLock(tmp_path / "state", port=OTHER_PORT)
    lock.acquire()
    try:
        record = json.loads((tmp_path / "state" / PID_FILENAME).read_text(encoding="utf-8"))
        assert record["port"] == OTHER_PORT
    finally:
        lock.release()


def _rpc(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []

    def _call(*, gateway_url: str, config_path: str | None, mode: str) -> dict[str, Any]:
        urls.append(gateway_url)
        path = default_agentos_home() / "state" / PID_FILENAME
        record = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**record, "start_ts": "second"}), encoding="utf-8")
        return {"accepted": True, "restartId": "r1", "mode": mode}

    monkeypatch.setattr(gateway_cmd, "_call_gateway_restart", _call)
    return urls


def test_restart_reaches_a_gateway_run_on_another_port(monkeypatch, hold_lock) -> None:
    hold_lock(port=OTHER_PORT)
    _answering(monkeypatch, OTHER_PORT)
    urls = _rpc(monkeypatch)

    code, payload = _invoke("restart")

    assert (code, payload["state"], payload["port"]) == (0, "running", OTHER_PORT)
    assert urls == [f"ws://127.0.0.1:{OTHER_PORT}/ws"]


def test_an_explicit_port_wins_over_the_running_gateway(monkeypatch, hold_lock) -> None:
    hold_lock(port=OTHER_PORT)
    _answering(monkeypatch, OTHER_PORT, 18999)
    urls = _rpc(monkeypatch)

    code, _payload = _invoke("restart", "--port", "18999")

    assert code == 0
    assert urls == ["ws://127.0.0.1:18999/ws"]


def test_status_and_stop_look_at_the_port_in_use(monkeypatch, hold_lock) -> None:
    hold_lock(port=OTHER_PORT)
    _answering(monkeypatch, OTHER_PORT)

    code, payload = _invoke("status")
    assert (code, payload["state"], payload["port"]) == (0, "unmanaged", OTHER_PORT)

    code, payload = _invoke("stop")
    assert (code, payload["code"], payload["port"]) == (3, "UNMANAGED_GATEWAY_RUNNING", OTHER_PORT)


def test_a_record_left_by_a_crash_falls_back_to_the_config(monkeypatch, hold_lock) -> None:
    hold_lock(port=OTHER_PORT, live=False)
    _managed_record(OTHER_PORT)
    _pids(monkeypatch)
    _answering(monkeypatch)
    spawned: list[list[str]] = []

    def _popen(argv: list[str], **_kwargs: Any) -> Any:
        spawned.append(argv)
        return SimpleNamespace(pid=5555)

    monkeypatch.setattr(gateway_lifecycle.subprocess, "Popen", _popen)
    monkeypatch.setattr(Manager, "_wait_for_health", lambda self: True)

    code, payload = _invoke("restart")

    assert (code, payload["port"]) == (0, CONFIG_PORT)
    assert spawned[0][spawned[0].index("--port") + 1] == str(CONFIG_PORT)


def test_a_recorded_pid_another_program_has_now_is_not_followed(monkeypatch) -> None:
    """Following it would send the stop's SIGTERM to that program."""
    _managed_record(OTHER_PORT)
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch)

    def _no_signal(self: Any, pid: int) -> bool:
        raise AssertionError("must not signal an unverified pid")

    monkeypatch.setattr(Manager, "_terminate_pid", _no_signal)

    code, payload = _invoke("stop")

    assert (code, payload["state"], payload["port"]) == (3, "target_mismatch", CONFIG_PORT)


@pytest.mark.parametrize("verified_by", ["lock", "health"])
def test_a_managed_gateway_restarts_on_its_own_port_and_config(
    monkeypatch, hold_lock, tmp_path: Path, verified_by: str
) -> None:
    """Also one of an earlier release, whose ``gateway.pid`` has no port."""
    config = tmp_path / "own.toml"
    config.write_text("", encoding="utf-8")
    _managed_record(OTHER_PORT, config_path=str(config))
    _pids(monkeypatch, GATEWAY_PID)
    if verified_by == "lock":
        hold_lock(port=None)
        _answering(monkeypatch)
    else:
        _answering(monkeypatch, OTHER_PORT)
    stopped: list[int] = []
    spawned: list[list[str]] = []

    def _terminate(self: Any, pid: int) -> bool:
        stopped.append(pid)
        _answering(monkeypatch)
        return True

    def _popen(argv: list[str], **_kwargs: Any) -> Any:
        spawned.append(argv)
        return SimpleNamespace(pid=5555)

    monkeypatch.setattr(Manager, "_terminate_pid", _terminate)
    monkeypatch.setattr(Manager, "_wait_for_health", lambda self: True)
    monkeypatch.setattr(gateway_lifecycle.subprocess, "Popen", _popen)

    code, payload = _invoke("restart")

    assert (code, payload["port"]) == (0, OTHER_PORT)
    assert stopped == [GATEWAY_PID]
    argv = spawned[0]
    assert argv[argv.index("--port") + 1] == str(OTHER_PORT)
    assert argv[argv.index("--config") + 1] == str(config)


def test_restart_keeps_the_gateway_when_its_config_is_not_found(monkeypatch) -> None:
    _managed_record(OTHER_PORT, config_path="relative-and-gone.toml")
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, OTHER_PORT)

    def _no_stop(self: Any, pid: int) -> bool:
        raise AssertionError("must not stop what it cannot start again")

    monkeypatch.setattr(Manager, "_terminate_pid", _no_stop)

    code, payload = _invoke("restart")

    assert (code, payload["code"]) == (1, "RECORDED_CONFIG_MISSING")


def test_a_gateway_of_another_config_is_not_followed(monkeypatch, tmp_path: Path) -> None:
    _managed_record(OTHER_PORT, config_path=str(tmp_path / "first.toml"))
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, OTHER_PORT)

    code, payload = _invoke("stop", "--config", str(tmp_path / "second.toml"))

    assert (code, payload["state"], payload["port"]) == (3, "target_mismatch", CONFIG_PORT)


@pytest.mark.parametrize(
    ("recorded", "args"), [(None, ()), (OTHER_PORT, ("--port", "18999"))], ids=["old", "explicit"]
)
def test_restart_refuses_at_once_when_the_running_gateway_does_not_answer(
    monkeypatch, hold_lock, recorded: int | None, args: tuple[str, ...]
) -> None:
    hold_lock(port=recorded)
    _answering(monkeypatch)

    code, payload = _invoke("restart", *args)

    assert (code, payload["code"]) == (3, "GATEWAY_RUNNING_ELSEWHERE")
    assert str(GATEWAY_PID) in payload["message"]
    assert payload["details"]["recordedPort"] == recorded


NEW_VERSION = "99999.2.0"


def _versions(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    asked: list[dict[str, Any]] = []

    def _version(**kwargs: Any) -> str | None:
        asked.append(kwargs)
        reached = f":{OTHER_PORT}/" in (kwargs.get("gateway_url") or "")
        return NEW_VERSION if reached else None

    monkeypatch.setattr(gateway_cmd, "gateway_handshake_version", _version)
    monkeypatch.setattr(upgrade_cmd, "_VERIFY_TIMEOUT_S", 0.2)
    monkeypatch.setattr(upgrade_cmd, "_VERIFY_POLL_S", 0.05)
    return asked


def _finish(**kwargs: Any) -> bool:
    return upgrade_cmd._restart_and_verify(
        config_path=None, expected_version=NEW_VERSION, json_output=False, **kwargs
    )


def _record_spawns(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    spawned: list[list[str]] = []

    def _popen(argv: list[str], **_kwargs: Any) -> Any:
        spawned.append(argv)
        return SimpleNamespace(pid=5555)

    def _terminate(self: Any, pid: int) -> bool:
        _answering(monkeypatch)
        return True

    monkeypatch.setattr(gateway_lifecycle.subprocess, "Popen", _popen)
    monkeypatch.setattr(Manager, "_terminate_pid", _terminate)
    monkeypatch.setattr(Manager, "_wait_for_health", lambda self: True)
    return spawned


def test_upgrade_restarts_and_verifies_a_gateway_run_on_another_port(
    monkeypatch, hold_lock
) -> None:
    hold_lock(port=OTHER_PORT)
    _answering(monkeypatch, OTHER_PORT)
    urls = _rpc(monkeypatch)
    asked = _versions(monkeypatch)

    assert _finish() is True
    assert urls == [f"ws://127.0.0.1:{OTHER_PORT}/ws"]
    assert asked[0]["gateway_url"] == f"ws://127.0.0.1:{OTHER_PORT}/ws"


def test_upgrade_restarts_a_managed_gateway_on_its_own_port_and_config(
    monkeypatch, tmp_path: Path
) -> None:
    config = tmp_path / "own.toml"
    config.write_text("", encoding="utf-8")
    _managed_record(OTHER_PORT, config_path=str(config))
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, OTHER_PORT)
    asked = _versions(monkeypatch)
    spawned = _record_spawns(monkeypatch)

    assert _finish() is True
    argv = spawned[0]
    assert argv[argv.index("--port") + 1] == str(OTHER_PORT)
    # The version is asked with the token of the config the gateway runs with.
    assert asked[0]["config_path"] == str(config)


def test_upgrade_fails_when_the_running_gateway_cannot_be_reached(monkeypatch, hold_lock) -> None:
    """It still runs the old code, so "nothing to restart" would be wrong."""
    hold_lock(port=OTHER_PORT)
    _answering(monkeypatch)
    _versions(monkeypatch)

    assert _finish() is False


def test_restoring_a_snapshot_sees_a_gateway_on_another_port(monkeypatch, hold_lock) -> None:
    hold_lock(port=OTHER_PORT)
    _answering(monkeypatch, OTHER_PORT)

    assert upgrade_cmd._gateway_answering(None) is True


@pytest.mark.parametrize("installed", [True, False])
def test_windows_upgrade_starts_the_gateway_where_it_ran(
    monkeypatch, tmp_path: Path, installed: bool
) -> None:
    """Windows stops it before the install, and its record is gone afterwards."""
    config = tmp_path / "own.toml"
    config.write_text("", encoding="utf-8")
    _managed_record(OTHER_PORT, config_path=str(config))
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, OTHER_PORT)
    asked = _versions(monkeypatch)
    spawned = _record_spawns(monkeypatch)

    manager = upgrade_cmd._stop_gateway_before_upgrade(None)

    assert manager is not None
    assert not manager.pidfile.exists()
    if installed:
        argv = upgrade_cmd._finish_argv(
            config_path=manager.config_path,
            expected_version=NEW_VERSION,
            json_output=False,
            start_only=True,
            snapshot_dir=None,
            result_file=str(tmp_path / "result.json"),
            gateway_port=manager.port,
            gateway_bind_mode="loopback",
        )
        result = runner.invoke(app, argv[argv.index("upgrade") :])
        assert result.exit_code == 0, result.output
        assert asked[0]["gateway_url"] == f"ws://127.0.0.1:{OTHER_PORT}/ws"
        assert spawned[0][spawned[0].index("--bind-mode") + 1] == "loopback"
    else:
        upgrade_cmd._start_gateway_after_failed_upgrade(manager)
    (argv,) = spawned
    assert argv[argv.index("--port") + 1] == str(OTHER_PORT)
    assert argv[argv.index("--config") + 1] == str(config)


def test_windows_upgrade_keeps_a_gateway_whose_config_is_not_found(monkeypatch) -> None:
    _managed_record(OTHER_PORT, config_path="relative-and-gone.toml")
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, OTHER_PORT)

    assert upgrade_cmd._stop_gateway_before_upgrade(None) is None
    assert gateway_lifecycle.gateway_pidfile_path().exists()


# (what the config says, the host the gateway was started on with --listen)
HOSTS = pytest.mark.parametrize(
    ("config", "host"),
    [
        ("", "0.0.0.0"),
        ('host = "0.0.0.0"', "127.0.0.1"),
        ('[gateway]\nbind = "lan"', "127.0.0.1"),
    ],
    ids=["wide", "loopback-host", "loopback-bind"],
)


def _host_setup(monkeypatch: pytest.MonkeyPatch, config: str, host: str, *, port: int) -> None:
    home = default_agentos_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(config, encoding="utf-8")
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(home / "config.toml"))
    _managed_record(port, host=host)
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, port)


def _bind(argv: list[str]) -> list[str]:
    assert "--bind-mode" not in argv
    return [argv[argv.index("--listen") + 1], argv[argv.index("--port") + 1]]


@HOSTS
@pytest.mark.parametrize("port", [CONFIG_PORT, OTHER_PORT])
def test_restart_keeps_the_host_of_the_gateway(
    monkeypatch, config: str, host: str, port: int
) -> None:
    _host_setup(monkeypatch, config, host, port=port)
    spawned = _record_spawns(monkeypatch)

    code, payload = _invoke("restart")

    assert (code, payload["host"]) == (0, host)
    assert [_bind(argv) for argv in spawned] == [[host, str(port)]]


@HOSTS
def test_status_and_stop_find_a_gateway_on_another_host(
    monkeypatch, config: str, host: str
) -> None:
    _host_setup(monkeypatch, config, host, port=CONFIG_PORT)
    _record_spawns(monkeypatch)

    code, payload = _invoke("status")
    assert (code, payload["state"], payload["host"]) == (0, "running", host)

    code, payload = _invoke("stop")
    assert (code, payload["state"], payload["pid"]) == (0, "stopped", GATEWAY_PID)


@HOSTS
def test_upgrade_restarts_a_gateway_on_another_host(monkeypatch, config: str, host: str) -> None:
    _host_setup(monkeypatch, config, host, port=OTHER_PORT)
    asked = _versions(monkeypatch)
    spawned = _record_spawns(monkeypatch)

    assert upgrade_cmd._gateway_answering(None) is True
    assert _finish() is True
    assert [_bind(argv) for argv in spawned] == [[host, str(OTHER_PORT)]]
    assert asked[0]["gateway_url"] == f"ws://127.0.0.1:{OTHER_PORT}/ws"


@HOSTS
def test_windows_upgrade_starts_the_gateway_on_the_host_it_ran_on(
    monkeypatch, tmp_path: Path, config: str, host: str
) -> None:
    _host_setup(monkeypatch, config, host, port=OTHER_PORT)
    _versions(monkeypatch)
    spawned = _record_spawns(monkeypatch)

    manager = upgrade_cmd._stop_gateway_before_upgrade(None)

    assert manager is not None
    argv = upgrade_cmd._finish_argv(
        config_path=manager.config_path,
        expected_version=NEW_VERSION,
        json_output=False,
        start_only=True,
        snapshot_dir=None,
        result_file=str(tmp_path / "result.json"),
        gateway_port=manager.port,
        gateway_bind_mode=manager.bind_mode,
        gateway_host=manager.host,
    )
    result = runner.invoke(app, argv[argv.index("upgrade") :])
    assert result.exit_code == 0, result.output
    assert [_bind(argv) for argv in spawned] == [[host, str(OTHER_PORT)]]


@pytest.mark.parametrize("flag", ["--listen", "--bind"])
def test_an_explicit_host_is_not_replaced_by_the_running_gateways(monkeypatch, flag: str) -> None:
    _host_setup(monkeypatch, "", "0.0.0.0", port=CONFIG_PORT)

    code, payload = _invoke("restart", flag, "127.0.0.1")

    assert (code, payload["state"]) == (3, "target_mismatch")


def test_a_host_left_by_a_crash_is_not_used_again(monkeypatch) -> None:
    """The config decides then, so an old ``--listen 0.0.0.0`` does not come back."""
    _host_setup(monkeypatch, "", "0.0.0.0", port=CONFIG_PORT)
    _pids(monkeypatch)
    _answering(monkeypatch)
    spawned = _record_spawns(monkeypatch)

    code, _payload = _invoke("restart")

    assert code == 0
    assert [_bind(argv) for argv in spawned] == [["127.0.0.1", str(CONFIG_PORT)]]


def _first_and_second(tmp_path: Path) -> tuple[Path, Path]:
    first, second = tmp_path / "first.toml", tmp_path / "second.toml"
    for config in (first, second):
        config.write_text("", encoding="utf-8")
    return first, second


def _upgrade(monkeypatch: pytest.MonkeyPatch, *args: str) -> tuple[Any, list[str]]:
    """Run ``agentos upgrade`` with a fake installer on Windows; also what it installed."""
    from agentos.compat.install_method import InstallMethod, UpgradePlan

    installed: list[str] = []

    def _install(*_args: Any, **_kwargs: Any) -> upgrade_cmd.UpgradeRunResult:
        installed.append("installed")
        return upgrade_cmd.UpgradeRunResult(
            ok=True, timed_out=False, returncode=0, stdout="", stderr=""
        )

    plan = UpgradePlan(
        method=InstallMethod.UV_TOOL, delegated=True, tool="uv", command=["uv"], manual_hint="uv"
    )
    choice = upgrade_cmd.ReleaseChoice(source="pypi", spec="x", pypi=NEW_VERSION, github=None)
    monkeypatch.setattr(upgrade_cmd, "_ON_WINDOWS", True)
    monkeypatch.setattr(upgrade_cmd, "_choose_release", lambda source: choice)
    monkeypatch.setattr(upgrade_cmd, "build_upgrade_plan", lambda **_: plan)
    monkeypatch.setattr(upgrade_cmd, "installed_from_directory", lambda: None)
    monkeypatch.setattr(upgrade_cmd, "_installed_version_via", lambda *a, **k: NEW_VERSION)
    monkeypatch.setattr(upgrade_cmd, "_run_upgrade_subprocess", _install)
    monkeypatch.setattr(
        upgrade_cmd, "_finish_in_fresh_process", lambda **kwargs: {"verified": True}
    )
    return runner.invoke(app, ["upgrade", "--no-snapshot", *args]), installed


def test_upgrade_restarts_a_managed_gateway_that_does_not_answer(monkeypatch, hold_lock) -> None:
    hold_lock(port=OTHER_PORT)
    _managed_record(OTHER_PORT)
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch)
    _versions(monkeypatch)
    spawned = _record_spawns(monkeypatch)

    assert _finish() is True
    assert [_bind(argv) for argv in spawned] == [["127.0.0.1", str(OTHER_PORT)]]


@pytest.mark.parametrize("requested", [None, "second.toml"])
def test_upgrade_leaves_a_recorded_pid_another_program_has_now(
    monkeypatch, tmp_path: Path, hold_lock, requested: str | None
) -> None:
    """No gateway holds the lock, so there is none to restart or to complain about."""
    first, _second = _first_and_second(tmp_path)
    hold_lock(port=CONFIG_PORT, live=False)
    _managed_record(CONFIG_PORT, config_path=str(first))
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch)
    if requested is not None:
        monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(tmp_path / requested))

    def _no_signal(self: Any, pid: int) -> bool:
        raise AssertionError("must not signal an unverified pid")

    monkeypatch.setattr(Manager, "_terminate_pid", _no_signal)

    assert _finish() is True
    assert upgrade_cmd._stop_gateway_before_upgrade(requested) is None


@pytest.mark.parametrize("own_state_dir", [False, True])
def test_upgrade_names_the_config_of_a_gateway_it_did_not_restart(
    monkeypatch, tmp_path: Path, hold_lock, capsys, own_state_dir: bool
) -> None:
    first, second = _first_and_second(tmp_path)
    own_state = tmp_path / "own-state" if own_state_dir else None
    if own_state is not None:
        first.write_text(f"state_dir = {json.dumps(str(own_state))}\n", encoding="utf-8")
    hold_lock(port=OTHER_PORT, state=own_state)
    _managed_record(OTHER_PORT, config_path=str(first))
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, OTHER_PORT)
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(second))

    assert _finish() is False
    out = capsys.readouterr().out
    assert "not running" not in out
    assert f"agentos gateway restart --config {first}" in out.replace("'", "").replace('"', "")
    assert upgrade_cmd._gateway_answering(None) is True


def test_windows_upgrade_stops_a_gateway_that_does_not_answer(monkeypatch, hold_lock) -> None:
    hold_lock(port=OTHER_PORT)
    _managed_record(OTHER_PORT)
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch)
    _record_spawns(monkeypatch)

    manager = upgrade_cmd._stop_gateway_before_upgrade(None)

    assert manager is not None
    assert manager.port == OTHER_PORT
    assert not manager.pidfile.exists()


def test_windows_upgrade_refuses_before_the_install_when_another_config_runs(
    monkeypatch, tmp_path: Path, hold_lock
) -> None:
    first, second = _first_and_second(tmp_path)
    hold_lock(port=OTHER_PORT)
    _managed_record(OTHER_PORT, config_path=str(first))
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, OTHER_PORT)

    result, installed = _upgrade(monkeypatch, "--config", str(second))

    assert (result.exit_code, installed) == (1, [])
    out = result.stdout.replace("'", "").replace('"', "")
    assert f"agentos upgrade --config {first}" in out
    assert f"agentos gateway stop --config {first}" in out
    assert gateway_lifecycle.gateway_pidfile_path().exists()


def test_a_config_is_recorded_absolute_and_found_however_it_is_typed(
    monkeypatch, tmp_path: Path
) -> None:
    first, second = _first_and_second(tmp_path)
    monkeypatch.chdir(tmp_path)
    _answering(monkeypatch)
    _record_spawns(monkeypatch)
    code, _payload = _invoke("start", "--config", "./first.toml")
    assert code == 0
    record = json.loads(gateway_lifecycle.gateway_pidfile_path().read_text(encoding="utf-8"))
    assert record["configPath"] == str(first)

    _pids(monkeypatch, 5555)
    _answering(monkeypatch, CONFIG_PORT)
    for typed in ("./first.toml", "first.toml", str(first)):
        assert _invoke("status", "--config", typed)[1]["state"] == "running"
    assert _invoke("status", "--config", str(second))[1]["state"] == "target_mismatch"
    monkeypatch.chdir(tmp_path.parent)
    assert _invoke("status", "--config", "first.toml")[1]["state"] == "target_mismatch"


def test_a_relative_config_of_an_older_record_matches_as_typed(monkeypatch, tmp_path: Path) -> None:
    """The folder it was typed in is not known, so nothing else can be compared."""
    first, _second = _first_and_second(tmp_path)
    monkeypatch.chdir(tmp_path)
    _managed_record(CONFIG_PORT, config_path="./first.toml")
    _pids(monkeypatch, GATEWAY_PID)
    _answering(monkeypatch, CONFIG_PORT)

    assert _invoke("status", "--config", "./first.toml")[1]["state"] == "running"
    assert _invoke("status", "--config", str(first))[1]["state"] == "target_mismatch"
