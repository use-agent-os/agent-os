"""``agentos upgrade`` — upgrade the package and restart the managed gateway.

Design derived from the OpenClaw / Nous Hermes daemon+CLI case studies. Two
regrets drive the whole command:

* **Silent version skew** — a "successful" upgrade that leaves the daemon on
  old code. So a successful package upgrade restarts the managed gateway by
  default and then VERIFIES the running version equals the new one before
  reporting success.
* **Upgrade subprocess hangs on macOS** (Hermes) — PATH gaps and no timeout.
  So the delegated tool is resolved to an absolute path against a hardened
  PATH, the subprocess runs under a bounded timeout, and on timeout the whole
  process group is killed with recovery guidance. Never a half-state.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from agentos import __version__
from agentos.cli.ui import console, markup_escape
from agentos.compat import upgrade_snapshot
from agentos.compat.install_method import (
    build_upgrade_plan,
    hardened_path_env,
    installed_from_directory,
    release_spec,
)

# Imported now, before the installer replaces the files on disk: everything the
# parent needs after the install has to be loaded already (see
# ``_finish_in_fresh_process``).
from agentos.safe_python import launch_env, python_argv

if TYPE_CHECKING:
    from agentos.cli.gateway_lifecycle import GatewayLifecycleManager, GatewayLifecycleResult

# Default upgrade-subprocess timeout (seconds). Overridable via --timeout.
_DEFAULT_TIMEOUT_S = 600.0
#: Windows will not let anything replace a file a live process holds open.
#: Read through this rather than ``os.name`` so the Windows-only stop-first
#: path can be exercised from either platform's test run.
_ON_WINDOWS = os.name == "nt"
#: What uv/pipx print when Windows refuses the replacement.
_FILE_LOCK_MARKERS = ("access is denied", "os error 5", "winerror 5")
# Bounded wait for the restarted gateway to report the new version.
_VERIFY_TIMEOUT_S = 30.0
_VERIFY_POLL_S = 0.5
#: Bound on the post-install child (restart + verify + data check). It covers
#: the lifecycle defaults (10s shutdown + 60s readiness), the version wait
#: above, and a stop/restore/start round for a corrupt database, with margin.
_FINISH_TIMEOUT_S = 300.0
#: Exit code Click gives an unknown option: a target release that predates the
#: hidden ``--finish-upgrade`` entry (a downgrade) answers with it.
_USAGE_ERROR_EXIT = 2
# Release lookups (PyPI + GitHub) share one bound so --check stays snappy.
_LOOKUP_TIMEOUT_S = 5.0

_SOURCES = ("auto", "pypi", "github")


@dataclass(frozen=True)
class ReleaseChoice:
    """Where the upgrade installs from, and what each source currently offers."""

    source: str  # "pypi" | "github"
    spec: str
    pypi: str | None
    github: str | None

    @property
    def latest(self) -> str | None:
        """The newest version either source offers."""

        from agentos.compat.version_utils import is_newer

        if self.pypi is None:
            return self.github
        if self.github is not None and is_newer(self.github, self.pypi):
            return self.github
        return self.pypi

    def to_payload(self) -> dict[str, object]:
        return {"source": self.source, "pypi": self.pypi, "github": self.github}


def _choose_release(source: str) -> ReleaseChoice:
    """Pick PyPI or the GitHub release asset according to ``--source``.

    ``auto`` prefers PyPI and falls back to GitHub only when GitHub is *ahead*
    — the "PyPI publish failed for this tag" case — or PyPI is unreachable. A
    bare ``dist[extras]`` spec is still handed to the installer when neither
    source answers, so an offline run fails inside ``uv`` with its own message
    rather than being refused here on a guess.
    """

    from agentos.compat import github_releases, pypi_client
    from agentos.compat.version_utils import is_newer

    pypi = None if source == "github" else pypi_client.latest_version(timeout=_LOOKUP_TIMEOUT_S)
    github = (
        None
        if source == "pypi"
        else github_releases.latest_release_version(timeout=_LOOKUP_TIMEOUT_S)
    )

    use_github = False
    if source == "github":
        use_github = True
    elif source == "auto" and github is not None:
        use_github = pypi is None or is_newer(github, pypi)

    if use_github and github is not None:
        return ReleaseChoice(
            source="github",
            spec=release_spec(wheel_url=github_releases.wheel_url(github)),
            pypi=pypi,
            github=github,
        )
    return ReleaseChoice(source="pypi", spec=release_spec(), pypi=pypi, github=github)


@dataclass
class UpgradeRunResult:
    ok: bool
    timed_out: bool
    returncode: int | None
    stdout: str
    stderr: str


def _installed_version_via(executable: str, *, env: dict[str, str]) -> str | None:
    """Read the installed dist version using a FRESH subprocess of ``executable``.

    Running in a fresh process of the (possibly upgraded) interpreter avoids
    the stale ``importlib.metadata`` cache of the currently-running process.
    """

    code = "import importlib.metadata as m; print(m.version('use-agent-os'))"
    try:
        proc = subprocess.run(  # noqa: S603 - argv built internally
            # ``-P``: no module from the working directory in this interpreter.
            [executable, "-P", "-c", code],
            capture_output=True,
            text=True,
            timeout=15.0,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = (proc.stdout or "").strip()
    return out or None


def _run_upgrade_subprocess(
    command: list[str],
    *,
    env: dict[str, str],
    timeout: float,
) -> UpgradeRunResult:
    """Run the delegated upgrade command under a hard timeout.

    On timeout the whole process group is killed (SIGKILL after SIGTERM) so no
    half-finished child survives — a hung ``uv``/``pipx`` invocation must never
    leave a background zombie.
    """

    start_new_session = os.name != "nt"
    try:
        proc = subprocess.Popen(  # noqa: S603 - argv built internally
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=start_new_session,
        )
    except OSError as exc:
        return UpgradeRunResult(
            ok=False, timed_out=False, returncode=None, stdout="", stderr=str(exc)
        )

    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5.0)
        except subprocess.TimeoutExpired:
            # The tree is dead, but orphaned grandchildren can keep the
            # inherited stdout/stderr pipe handles open, so communicate() would
            # block past the timeout it was supposed to enforce. Don't let a
            # stuck handle hang the CLI — give up on the streams.
            stdout, stderr = "", ""
        return UpgradeRunResult(
            ok=False,
            timed_out=True,
            returncode=proc.returncode,
            stdout=stdout or "",
            stderr=stderr or "",
        )

    return UpgradeRunResult(
        ok=proc.returncode == 0,
        timed_out=False,
        returncode=proc.returncode,
        stdout=stdout or "",
        stderr=stderr or "",
    )


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
        except (subprocess.TimeoutExpired, OSError):
            proc.kill()
        return
    try:
        pgid = os.getpgid(proc.pid)  # type: ignore[attr-defined]
    except ProcessLookupError:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):  # type: ignore[attr-defined]
        try:
            os.killpg(pgid, sig)  # type: ignore[attr-defined]
        except ProcessLookupError:
            return
        except OSError:
            return
        time.sleep(0.2)
        if proc.poll() is not None:
            return


def _query_gateway_version(config_path: str | None, gateway_url: str) -> str | None:
    """Return the version the gateway at ``gateway_url`` reports (or ``None``)."""

    from agentos.cli.gateway_cmd import gateway_handshake_version

    return gateway_handshake_version(gateway_url=gateway_url, config_path=config_path)


def _recorded_gateway_runs(
    manager: GatewayLifecycleManager, status: GatewayLifecycleResult
) -> bool:
    """Whether the live pid in the ``gateway start`` record is still a gateway.

    For the states where it did not answer or is not this command's target:
    after a crash or a reboot the pid may belong to another program. A gateway
    holds the lock of its state directory, which its config may set. When that
    config cannot be read there is no telling, and the pid counts as a gateway.
    """

    from agentos.gateway.config_approval import read_file_payload
    from agentos.gateway.pidlock import live_gateway_pid
    from agentos.paths import default_agentos_home

    recorded = manager.recorded_config_path()
    if recorded is not None and not Path(recorded).is_file():
        return True
    state_dirs = {str(default_agentos_home() / "state")}
    try:
        for path in (recorded, manager.config_path):
            state_dirs.add(str(read_file_payload(path).get("state_dir") or ""))
    except (OSError, ValueError):
        return True
    holders = {live_gateway_pid(Path(path).expanduser()) for path in state_dirs if path} - {None}
    # On Windows the record has the pid of the venv's launcher, not the gateway's.
    return bool(holders) if _ON_WINDOWS else status.pid in holders


def _gateway_status(manager: GatewayLifecycleManager) -> GatewayLifecycleResult:
    """``manager.status()``, with a pid another program has by now taken as stale."""

    status = manager.status()
    if status.state in ("unhealthy", "target_mismatch") and not _recorded_gateway_runs(
        manager, status
    ):
        status.state = "stale"
    return status


def _other_gateway_message(status: GatewayLifecycleResult) -> tuple[str, str]:
    """What runs instead of this command's target, and the ``--config`` that names it."""

    from agentos.cli_quoting import config_cli_arg

    config = status.details.get("recordedConfigPath")
    where = f"{status.details.get('recordedHost')}:{status.details.get('recordedPort')}"
    uses = f"with --config {config}" if config else "without --config"
    note = (
        " That path is relative to the folder it was started in, so run the command below there."
        if config and not os.path.isabs(str(config))
        else ""
    )
    return (
        f"The running gateway (pid {status.pid}, {where}) was started {uses}, "
        f"which is not the one this command targets.{note}",
        config_cli_arg(config),
    )


def _stop_gateway_before_upgrade(config_path: str | None) -> GatewayLifecycleManager | None:
    """Stop the managed gateway so Windows can replace the files it holds open.

    The managed gateway runs the *tool venv's own* interpreter, and Windows
    refuses to delete or overwrite a file a live process has open. Rebuilding
    that venv underneath it is what produces "Access is denied" — and, worse, a
    half-replaced ``Scripts`` directory afterwards with ``agentos`` no longer on
    PATH. POSIX replaces files under a running process happily, so it keeps the
    lower-downtime restart-afterwards path.

    A gateway of another config is not stopped: the command ends before it
    changes anything and says how to name that gateway.

    Returns the manager of a gateway that was stopped and has to be started
    again. Its record is gone by then, so the manager is what still knows the
    port, host, bind mode and config the gateway ran with.
    """

    from agentos.cli.gateway_cmd import _lifecycle_manager

    manager = _lifecycle_manager(
        port=None, bind=None, listen="", config_path=config_path, follow_port=True
    )
    status = _gateway_status(manager)
    if status.state == "target_mismatch":
        message, config_arg = _other_gateway_message(status)
        console.print(
            f"[red]Nothing was installed.[/red] {markup_escape(message)}\n"
            "Windows cannot replace the files it holds open. To upgrade and restart it, run:\n"
            f"    {markup_escape(f'agentos upgrade{config_arg}')}\n"
            "Or stop it first, then run this upgrade again:\n"
            f"    {markup_escape(f'agentos gateway stop{config_arg}')}",
            soft_wrap=True,
        )
        raise typer.Exit(1)
    if not (status.state in ("running", "unhealthy") and status.managed):
        return None
    missing_config = manager.adopt_recorded_config()
    if missing_config is not None:
        console.print(
            "[yellow]Not stopping the gateway:[/yellow] it was started with --config "
            f"{markup_escape(missing_config)}, which is not found from here."
        )
        return None

    console.print("Stopping managed gateway so the installed files can be replaced…")
    result = manager.stop()
    if result.exit_code != 0:
        # Leave it to the normal restart-afterwards path rather than claiming a
        # stop that did not happen; the upgrade may still fail, and then the
        # file-lock recovery guidance is what the operator needs.
        console.print(
            f"[yellow]Gateway stop failed:[/yellow] {result.message or result.code or result.state}"
        )
        return None
    return manager


def _start_gateway_after_failed_upgrade(manager: GatewayLifecycleManager) -> None:
    """Bring back the gateway we stopped when the upgrade did not go through."""

    result = manager.start()
    if result.exit_code != 0:
        console.print(
            "[red]The gateway stopped for the upgrade could not be started again.[/red]\n"
            "Recovery: run 'agentos gateway start'."
        )
        return
    console.print("Gateway started again on the previous version.")


def _looks_like_file_lock(result: UpgradeRunResult) -> bool:
    """True when the installer failed because a file was held open."""

    blob = f"{result.stdout}\n{result.stderr}".casefold()
    return any(marker in blob for marker in _FILE_LOCK_MARKERS)


def _emit_file_lock_recovery(manual_hint: str) -> None:
    """Say what actually holds the install open, and how to get ``agentos`` back.

    A failure here can leave the tool directory half-replaced, so the operator
    needs the PATH step as much as the retry command.
    """

    console.print(
        "[red]The installer could not replace the installed files (access denied).[/red]\n"
        "A running process still has them open — the gateway, an 'agentos chat' "
        "session, or another AgentOS/Python process.\n"
        "Recovery:\n"
        "  1. Run 'agentos gateway stop', then close every other AgentOS process.\n"
        f"  2. From a fresh terminal run: {markup_escape(manual_hint)}\n"
        "  3. If 'agentos' is then not found, put uv's tool bin directory back on "
        "PATH with 'uv tool update-shell' (or add the directory "
        "'uv tool dir --bin' prints)."
    )


def _restart_and_verify(
    *,
    config_path: str | None,
    expected_version: str,
    json_output: bool,
    start_only: bool = False,
    gateway_port: int | None = None,
    gateway_bind_mode: str | None = None,
    gateway_host: str | None = None,
) -> bool:
    """Restart the managed gateway (if running) and verify the new version.

    ``start_only`` is the Windows path: the gateway was already stopped before
    the upgrade so its files could be replaced, so there is nothing to restart —
    it has to be started, where ``gateway_port`` and ``gateway_bind_mode`` (or,
    without a mode, ``gateway_host``) say it ran. Otherwise the running gateway's
    own port and host are used.

    Returns True on verified restart (or nothing-to-restart), False on failure.
    """

    from agentos.cli.gateway_cmd import _lifecycle_manager, _running_elsewhere

    manager = _lifecycle_manager(
        port=gateway_port,
        bind=None,
        listen="" if gateway_bind_mode else gateway_host or "",
        config_path=config_path,
        bind_mode=gateway_bind_mode,
        follow_port=not start_only,
    )
    if start_only:
        console.print("Starting managed gateway…")
        result = manager.start()
        action = "start"
    else:
        status = _gateway_status(manager)
        if status.state == "unmanaged":
            # Started by the desktop app, launchd, systemd or a terminal: the
            # pidfile path cannot touch it, but it can restart itself in
            # place. Before this, the upgrade reported success here while the
            # old code kept running.
            from agentos.cli.gateway_cmd import restart_gateway_in_place

            console.print("Restarting the gateway in place (it was not started by this CLI)…")
            result = restart_gateway_in_place(manager, config_path=config_path)
            action = "restart"
        elif elsewhere := _running_elsewhere(manager, status, config_path=config_path):
            # Not found, but alive: it still runs the old code.
            result = elsewhere
            action = "restart"
        elif status.state == "target_mismatch":
            message, config_arg = _other_gateway_message(status)
            console.print(
                f"[red]The gateway was not restarted.[/red] {markup_escape(message)}\n"
                "It still runs the old version. Restart it with:\n"
                f"    {markup_escape(f'agentos gateway restart{config_arg}')}",
                soft_wrap=True,
            )
            return False
        elif not (status.state in ("running", "unhealthy") and status.managed):
            console.print(
                "[dim]Gateway is not running — nothing to restart. "
                "It will pick up the new version on next start.[/dim]"
            )
            return True
        else:
            console.print("Restarting managed gateway…")
            result = manager.restart()
            action = "restart"
    if result.exit_code != 0:
        console.print(
            f"[red]Gateway {action} failed:[/red] "
            f"{markup_escape(result.message or result.code or result.state)}"
        )
        return False

    deadline = time.monotonic() + _VERIFY_TIMEOUT_S
    observed: str | None = None
    while time.monotonic() <= deadline:
        observed = _query_gateway_version(manager.config_path, manager.ws_url)
        if observed == expected_version:
            console.print(f"Gateway: {action}ed and verified ({expected_version}).")
            return True
        time.sleep(_VERIFY_POLL_S)

    console.print(
        f"[red]Gateway {action} could not be verified.[/red] Expected "
        f"{expected_version}, gateway reports {observed or 'unreachable'}.\n"
        "Recovery: run 'agentos gateway status' to inspect, then "
        "'agentos gateway restart' to retry.",
    )
    return False


def _gateway_answering(config_path: str | None) -> bool:
    """True when a gateway (managed or not) answers on the port it runs on."""

    from agentos.cli.gateway_cmd import _lifecycle_manager

    manager = _lifecycle_manager(
        port=None, bind=None, listen="", config_path=config_path, follow_port=True
    )
    status = manager.status()
    if status.state == "target_mismatch":
        return _recorded_gateway_runs(manager, status)
    return status.state in ("running", "unmanaged", "unhealthy")


def _take_snapshot(*, json_output: bool) -> upgrade_snapshot.SnapshotResult | None:
    """Snapshot the critical state before touching the install; never blocks."""

    try:
        snap = upgrade_snapshot.create_snapshot(version=__version__)
    except (OSError, ValueError) as exc:
        console.print(f"[yellow]Could not snapshot state before upgrading:[/yellow] {exc}")
        return None
    if not json_output:
        console.print(
            f"[dim]Snapshot: {len(snap.entries)} file(s) → {markup_escape(str(snap.path))}[/dim]"
        )
        if snap.skipped:
            console.print(
                f"[dim]Skipped (too large or unreadable): {len(snap.skipped)} file(s).[/dim]"
            )
    return snap


def _verify_data_after_restart(
    *,
    config_path: str | None,
    snapshot: upgrade_snapshot.SnapshotResult | None,
    json_output: bool,
) -> dict[str, object]:
    """Check every state database now that the NEW gateway has migrated them.

    On corruption, and only when there is a snapshot to go back to, the managed
    gateway is stopped, the snapshot restored file for file, and the gateway
    started again — then the check is repeated so the report says what is
    actually on disk. A gateway this command does not manage is left alone and
    the operator gets the exact restore command instead.
    """

    from agentos.cli.gateway_cmd import _lifecycle_manager

    check = upgrade_snapshot.verify_state()
    payload: dict[str, object] = {"data": check.to_payload(), "restored": False}
    if check.ok:
        if not json_output and check.checked:
            console.print(f"Data: {len(check.checked)} database(s) verified.")
        return payload

    problems = ", ".join(
        f"{markup_escape(p['path'])} ({markup_escape(p['result'])})" for p in check.problems
    )
    console.print(f"[red]Data check failed after the upgrade:[/red] {problems}")
    if snapshot is None or not snapshot.entries:
        console.print("No pre-upgrade snapshot to restore from (see --no-snapshot).")
        return payload

    manager = _lifecycle_manager(
        port=None, bind=None, listen="", config_path=config_path, follow_port=True
    )
    status = manager.status()
    if not (status.state == "running" and status.managed) or manager.adopt_recorded_config():
        console.print(
            "Stop the gateway, then restore the snapshot with:\n    "
            f"agentos upgrade --restore-snapshot {markup_escape(str(snapshot.path))}"
        )
        return payload

    console.print("Restoring the pre-upgrade snapshot…")
    stop = manager.stop()
    if stop.exit_code != 0:
        console.print(f"[red]Could not stop the gateway:[/red] {stop.message or stop.state}")
        return payload
    try:
        restored = upgrade_snapshot.restore_snapshot(snapshot.path)
    except (OSError, ValueError) as exc:
        console.print(f"[red]Restore failed:[/red] {exc}")
        manager.start()
        return payload
    start = manager.start()
    if start.exit_code != 0:
        console.print(
            "[red]Gateway did not start after restore:[/red] "
            f"{markup_escape(start.message or start.state)}"
        )
    recheck = upgrade_snapshot.verify_state()
    payload["restored"] = True
    payload["restoredFiles"] = [str(p) for p in restored]
    payload["data"] = recheck.to_payload()
    console.print(
        f"Restored {len(restored)} file(s) from the snapshot; data check now "
        f"{'passes' if recheck.ok else 'STILL FAILS'}."
    )
    return payload


def _snapshot_from_path(path: str | None) -> upgrade_snapshot.SnapshotResult | None:
    """Rebuild the parent's snapshot from its manifest (the child only gets a path)."""

    if not path:
        return None
    root = Path(path)
    try:
        manifest = upgrade_snapshot.read_manifest(root)
    except (OSError, ValueError):
        return None
    entries: list[upgrade_snapshot.SnapshotEntry] = []
    raw_entries = manifest.get("entries")
    for raw in raw_entries if isinstance(raw_entries, list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            entries.append(
                upgrade_snapshot.SnapshotEntry(
                    kind=str(raw["kind"]),
                    source=str(raw["source"]),
                    relative=str(raw["relative"]),
                    size=int(raw["size"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    raw_skipped = manifest.get("skipped")
    skipped = [str(s) for s in raw_skipped] if isinstance(raw_skipped, list) else []
    return upgrade_snapshot.SnapshotResult(path=root, entries=entries, skipped=skipped)


def _finish_upgrade(
    *,
    config_path: str | None,
    expected_version: str,
    json_output: bool,
    start_only: bool,
    snapshot: upgrade_snapshot.SnapshotResult | None,
    gateway_port: int | None = None,
    gateway_bind_mode: str | None = None,
    gateway_host: str | None = None,
) -> dict[str, object]:
    """Restart, verify, then check the data: the work after a successful install.

    Runs in the child the parent starts from the freshly installed code, so it
    may import whatever it needs. Returns ``{"verified": bool, **data_payload}``.
    """

    verified = _restart_and_verify(
        config_path=config_path,
        expected_version=expected_version,
        json_output=json_output,
        start_only=start_only,
        gateway_port=gateway_port,
        gateway_bind_mode=gateway_bind_mode,
        gateway_host=gateway_host,
    )
    outcome: dict[str, object] = {"verified": verified}
    # Only a gateway that verifiably runs the new code has migrated the data;
    # checking before that would only ever look at the old gateway's files.
    if verified:
        outcome |= _verify_data_after_restart(
            config_path=config_path, snapshot=snapshot, json_output=json_output
        )
    return outcome


def _finish_command(
    *,
    config_path: str | None,
    expected_version: str,
    json_output: bool,
    start_only: bool,
    snapshot_dir: str | None,
    result_file: str,
    gateway_port: int | None = None,
    gateway_bind_mode: str | None = None,
    gateway_host: str | None = None,
) -> None:
    """Hidden ``--finish-upgrade`` entry: the child side of the handoff."""

    outcome = _finish_upgrade(
        config_path=config_path,
        expected_version=expected_version,
        json_output=json_output,
        start_only=start_only,
        gateway_port=gateway_port,
        gateway_bind_mode=gateway_bind_mode,
        gateway_host=gateway_host,
        snapshot=_snapshot_from_path(snapshot_dir),
    )
    target = Path(result_file)
    partial = target.with_name(target.name + ".partial")
    partial.write_text(json.dumps(outcome), encoding="utf-8")
    os.replace(partial, target)
    data = outcome.get("data")
    data_ok = not (isinstance(data, dict) and data.get("ok") is False)
    raise typer.Exit(0 if outcome["verified"] and data_ok else 1)


def _finish_argv(
    *,
    config_path: str | None,
    expected_version: str,
    json_output: bool,
    start_only: bool,
    snapshot_dir: str | None,
    result_file: str,
    gateway_port: int | None = None,
    gateway_bind_mode: str | None = None,
    gateway_host: str | None = None,
) -> list[str]:
    argv = [
        *python_argv("-m", "agentos.cli.main"),
        "upgrade",
        "--finish-upgrade",
        "--expected-version",
        expected_version,
        "--result-file",
        result_file,
    ]
    if config_path:
        argv += ["--config", config_path]
    if snapshot_dir:
        argv += ["--snapshot-dir", snapshot_dir]
    if start_only:
        argv.append("--start-only")
    if gateway_port is not None:
        argv += ["--gateway-port", str(gateway_port)]
    if gateway_bind_mode:
        argv += ["--gateway-bind-mode", gateway_bind_mode]
    if gateway_host:
        argv += ["--gateway-host", gateway_host]
    if json_output:
        argv.append("--json")
    return argv


def _stop_finish_child(proc: subprocess.Popen[bytes]) -> None:
    """End the child alone, never its process group or tree.

    A gateway the child (re)started runs in its own session on POSIX, but on
    Windows ``taskkill /T`` would take it down with the child, so the
    installer's ``_kill_process_group`` is deliberately not used here.
    """

    proc.terminate()
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _finish_in_fresh_process(
    *,
    config_path: str | None,
    expected_version: str,
    json_output: bool,
    start_only: bool,
    snapshot_path: str | None,
    env: dict[str, str],
    gateway_port: int | None = None,
    gateway_bind_mode: str | None = None,
    gateway_host: str | None = None,
) -> dict[str, object]:
    """Run ``_finish_upgrade`` in a new interpreter on the newly installed code.

    This process loaded the OLD release before the installer replaced the files
    on disk. Importing anything more here (the gateway lifecycle pulls in the
    whole tool registry) would mix new files with old modules already in
    ``sys.modules`` and fail with ``ImportError`` once an export moved, so after
    the install this process only spawns the child and reads its result file.
    The child inherits stdio, so its progress streams and Ctrl+C reaches it.
    """

    with tempfile.TemporaryDirectory(prefix="agentos-upgrade-") as tmp:
        result_file = os.path.join(tmp, "finish.json")
        argv = _finish_argv(
            config_path=config_path,
            expected_version=expected_version,
            json_output=json_output,
            start_only=start_only,
            gateway_port=gateway_port,
            gateway_bind_mode=gateway_bind_mode,
            gateway_host=gateway_host,
            snapshot_dir=snapshot_path,
            result_file=result_file,
        )
        try:
            proc = subprocess.Popen(argv, env=launch_env(env))  # noqa: S603 - argv built internally
        except OSError as exc:
            console.print(f"[red]Could not start the post-upgrade step:[/red] {exc}")
            _emit_finish_recovery()
            return {"verified": False}
        try:
            returncode = proc.wait(timeout=_FINISH_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _stop_finish_child(proc)
            console.print(
                f"[red]The post-upgrade restart did not finish within "
                f"{_FINISH_TIMEOUT_S:.0f}s.[/red]"
            )
            _emit_finish_recovery()
            return {"verified": False}
        except KeyboardInterrupt:
            # The child got the same Ctrl+C; give it a moment to unwind.
            try:
                proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                _stop_finish_child(proc)
            raise

        try:
            outcome = json.loads(Path(result_file).read_text(encoding="utf-8"))
        except FileNotFoundError:
            outcome = None
        except (OSError, ValueError):
            outcome = None
            returncode = returncode or 1

    if isinstance(outcome, dict) and isinstance(outcome.get("verified"), bool):
        return outcome
    if returncode == _USAGE_ERROR_EXIT:
        # The installed release predates the hidden entry (a downgrade).
        return _finish_in_process_fallback(
            config_path=config_path,
            expected_version=expected_version,
            json_output=json_output,
            start_only=start_only,
            gateway_port=gateway_port,
            gateway_bind_mode=gateway_bind_mode,
            gateway_host=gateway_host,
            snapshot_path=snapshot_path,
        )
    if returncode == 0:
        console.print("[red]The post-upgrade step exited without reporting a result.[/red]")
    else:
        console.print(f"[red]The post-upgrade step failed (exit {returncode}).[/red]")
    _emit_finish_recovery()
    return {"verified": False}


def _finish_in_process_fallback(
    *,
    config_path: str | None,
    expected_version: str,
    json_output: bool,
    start_only: bool,
    snapshot_path: str | None,
    gateway_port: int | None = None,
    gateway_bind_mode: str | None = None,
    gateway_host: str | None = None,
) -> dict[str, object]:
    """The pre-handoff behaviour, for a target release without ``--finish-upgrade``.

    It imports the installed files into this (newer) process, which may not fit
    together; then say what to run instead of printing a traceback.
    """

    try:
        return _finish_upgrade(
            config_path=config_path,
            expected_version=expected_version,
            json_output=json_output,
            start_only=start_only,
            gateway_port=gateway_port,
            gateway_bind_mode=gateway_bind_mode,
            gateway_host=gateway_host,
            snapshot=_snapshot_from_path(snapshot_path),
        )
    except Exception as exc:  # mixed old/new modules can fail in any way
        console.print(
            "[red]The new version is installed, but this process could not "
            f"restart the gateway:[/red] {markup_escape(str(exc))}"
        )
        _emit_finish_recovery()
        return {"verified": False}


def _emit_finish_recovery() -> None:
    console.print(
        "The upgrade itself is installed. Recovery: run 'agentos gateway restart', "
        "then 'agentos upgrade --verify-data'."
    )


def _restore_snapshot_command(target: str, *, config_path: str | None, json_output: bool) -> None:
    """``--restore-snapshot``: copy a snapshot back while the gateway is down."""

    from agentos.cli.output import print_json

    path = Path(target).expanduser()
    if target == "latest":
        latest = upgrade_snapshot.latest_snapshot()
        if latest is None:
            console.print("[red]No snapshot found.[/red]")
            raise typer.Exit(1)
        path = latest
    if not (path / upgrade_snapshot.MANIFEST_NAME).is_file():
        console.print(f"[red]Not a snapshot directory:[/red] {markup_escape(str(path))}")
        raise typer.Exit(1)
    if _gateway_answering(config_path):
        console.print(
            "[red]The gateway is running.[/red] Stop it first ('agentos gateway stop'), "
            "then retry: a live database would replay its journal over the restored file."
        )
        raise typer.Exit(1)
    try:
        restored = upgrade_snapshot.restore_snapshot(path)
    except (OSError, ValueError) as exc:
        console.print(f"[red]Restore failed:[/red] {exc}")
        raise typer.Exit(1) from exc
    check = upgrade_snapshot.verify_state()
    if json_output:
        print_json(
            {
                "snapshot": str(path),
                "restoredFiles": [str(p) for p in restored],
                "data": check.to_payload(),
            }
        )
    else:
        console.print(f"Restored {len(restored)} file(s) from {markup_escape(str(path))}.")
        console.print("Data check: " + ("ok" if check.ok else "FAILED"))
    raise typer.Exit(0 if check.ok else 1)


def _verify_data_command(*, json_output: bool) -> None:
    """``--verify-data``: run the post-upgrade data check on its own."""

    from agentos.cli.output import print_json

    check = upgrade_snapshot.verify_state()
    if json_output:
        print_json(check.to_payload())
    elif check.ok:
        console.print(f"Data: {len(check.checked)} database(s) verified.")
    else:
        for problem in check.problems:
            console.print(
                f"[red]{markup_escape(problem['path'])}:[/red] {markup_escape(problem['result'])}"
            )
        latest = upgrade_snapshot.latest_snapshot()
        if latest is not None:
            console.print(
                "Stop the gateway, then restore the last snapshot with:\n    "
                f"agentos upgrade --restore-snapshot {markup_escape(str(latest))}"
            )
    raise typer.Exit(0 if check.ok else 1)


def _emit_source_install_notice(source_dir: Path) -> None:
    """Tell a source installer that this command installs the RELEASE instead.

    ``agentos upgrade`` deliberately does not build from a checkout — only
    ``scripts/install_source.sh`` rebuilds the Control UI before installing. A
    source installer who is not told that would find their local code replaced
    with no idea how to get it back, so name the way back explicitly. Purely
    informational: it never blocks, prompts, or changes the exit code.
    """

    path = markup_escape(str(source_dir))
    console.print(
        f"[dim]This install was built from {path}.\n"
        "'agentos upgrade' installs the published PyPI release instead.\n"
        f"To install that checkout again: cd {path} && "
        "bash scripts/install_source.sh[/dim]"
    )


def _emit_no_restart_warning(new_version: str) -> None:
    old = __version__
    print(
        f"⚠ Gateway still running OLD version {old} — run 'agentos gateway restart' "
        f"to apply {new_version}.",
        file=sys.stderr,
    )


def upgrade_command(
    check: bool = typer.Option(
        False, "--check", help="Only report whether a newer version exists; change nothing."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print what would run and touch nothing."
    ),
    no_restart: bool = typer.Option(
        False, "--no-restart", help="Do not restart the managed gateway after upgrading."
    ),
    timeout: float = typer.Option(
        _DEFAULT_TIMEOUT_S, "--timeout", help="Upgrade subprocess timeout in seconds."
    ),
    config_path: str | None = typer.Option(None, "--config", help="Override config path."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
    source: str = typer.Option(
        "auto",
        "--source",
        help="Where to install from: auto (PyPI, or the GitHub release asset when "
        "it is ahead), pypi, or github.",
    ),
    snapshot: bool = typer.Option(
        True,
        "--snapshot/--no-snapshot",
        help="Snapshot config and state databases before upgrading (default on).",
    ),
    restore_snapshot: str | None = typer.Option(
        None,
        "--restore-snapshot",
        metavar="DIR|latest",
        help="Put a pre-upgrade snapshot back (gateway must be stopped) and exit.",
    ),
    verify_data: bool = typer.Option(
        False, "--verify-data", help="Only check the state databases; change nothing."
    ),
    # Internal: the parent re-runs this command on the newly installed code to
    # restart, verify and check data (``_finish_in_fresh_process``).
    finish_upgrade: bool = typer.Option(False, "--finish-upgrade", hidden=True),
    expected_version: str = typer.Option("", "--expected-version", hidden=True),
    result_file: str = typer.Option("", "--result-file", hidden=True),
    snapshot_dir: str | None = typer.Option(None, "--snapshot-dir", hidden=True),
    start_only: bool = typer.Option(False, "--start-only", hidden=True),
    gateway_port: int | None = typer.Option(None, "--gateway-port", hidden=True),
    gateway_bind_mode: str | None = typer.Option(None, "--gateway-bind-mode", hidden=True),
    gateway_host: str | None = typer.Option(None, "--gateway-host", hidden=True),
) -> None:
    """Upgrade AgentOS to the published release and restart the gateway to match.

    Detects the install method (uv-tool / pipx / pip / editable) and delegates
    to the right installer, targeting the release of ``use-agent-os[recommended]``
    on PyPI — or the same wheel from the GitHub release when PyPI is behind —
    including when the current install was built from a local checkout. To
    install a checkout instead, run ``bash scripts/install_source.sh``, which
    rebuilds the Control UI first.

    Before installing, config and the state databases are snapshotted under
    ``~/.agentos/state/snapshots/``; after the restarted gateway has migrated
    them they are checked, and restored from the snapshot if corrupt. Config
    migrations (with an automatic timestamped backup) run at gateway start.
    """

    from agentos.cli.output import print_json

    if finish_upgrade:
        if not expected_version or not result_file:
            console.print("[red]--finish-upgrade needs --expected-version and --result-file[/red]")
            # Not the usage-error code: the parent reads that as "no such entry".
            raise typer.Exit(1)
        _finish_command(
            config_path=config_path,
            expected_version=expected_version,
            json_output=json_output,
            start_only=start_only,
            gateway_port=gateway_port,
            gateway_bind_mode=gateway_bind_mode,
            gateway_host=gateway_host,
            snapshot_dir=snapshot_dir,
            result_file=result_file,
        )

    if source not in _SOURCES:
        console.print(f"[red]--source must be one of:[/red] {', '.join(_SOURCES)}")
        raise typer.Exit(2)

    if restore_snapshot is not None:
        _restore_snapshot_command(
            restore_snapshot, config_path=config_path, json_output=json_output
        )
    if verify_data:
        _verify_data_command(json_output=json_output)

    # --check: ask the release sources without changing anything.
    if check:
        from agentos.compat.version_utils import is_newer

        choice = _choose_release(source)
        latest = choice.latest
        if latest is None:
            if json_output:
                print_json(
                    {"current": __version__, "latest": None, "status": "offline"}
                    | choice.to_payload()
                )
            else:
                console.print("could not check (offline)")
            raise typer.Exit(0)
        newer = is_newer(latest, __version__)
        if json_output:
            print_json(
                {
                    "current": __version__,
                    "latest": latest,
                    "status": "outdated" if newer else "up-to-date",
                }
                | choice.to_payload()
            )
        elif newer:
            console.print(f"A newer version is available: {__version__} → {latest}")
        else:
            console.print(f"Up to date ({__version__}).")
        raise typer.Exit(0)

    choice = _choose_release(source)
    plan = build_upgrade_plan(spec=choice.spec)
    env = hardened_path_env()

    # Non-delegated installs: print the exact manual command, exit 3.
    if not plan.delegated:
        # The hint carries a ``dist[extras]`` spec, whose brackets Rich would
        # otherwise eat as markup — printing a command that silently drops the
        # extras is exactly the failure this whole change is about.
        message = (
            f"AgentOS was installed via {plan.method.value}; automatic upgrade is not "
            f"available for this method.\nRun this to upgrade:\n    "
            f"{markup_escape(plan.manual_hint)}"
        )
        if json_output:
            print_json(
                {
                    "method": plan.method.value,
                    "delegated": False,
                    "manualCommand": plan.manual_hint,
                }
            )
        else:
            console.print(message)
        raise typer.Exit(3)

    # This command always installs the published release. When the current
    # install was built from a local checkout, say so before touching anything.
    source_dir = installed_from_directory()

    # --dry-run: print what would run, touch nothing.
    if dry_run:
        printable = " ".join(plan.command)
        if json_output:
            print_json(
                {
                    "method": plan.method.value,
                    "command": plan.command,
                    "wouldRestart": not no_restart,
                    "wouldSnapshot": snapshot,
                    "dryRun": True,
                    "sourceDirectory": str(source_dir) if source_dir else None,
                }
                | choice.to_payload()
            )
        else:
            if source_dir is not None:
                _emit_source_install_notice(source_dir)
            console.print(f"Would run: {markup_escape(printable)}")
            console.print(
                "Would snapshot config and state databases first."
                if snapshot
                else "Would NOT snapshot state (--no-snapshot)."
            )
            console.print(
                "Would then restart and verify the managed gateway."
                if not no_restart
                else "Would NOT restart the gateway (--no-restart)."
            )
        raise typer.Exit(0)

    # Execute the delegated upgrade under a bounded timeout.
    if source_dir is not None:
        _emit_source_install_notice(source_dir)
    snap = _take_snapshot(json_output=json_output) if snapshot else None
    # Windows cannot replace files the managed gateway holds open, so it is
    # stopped first and started again below. --no-restart means "do not touch my
    # gateway", which this has to honour even though the upgrade may then fail.
    stopped_for_upgrade = (
        _stop_gateway_before_upgrade(config_path) if _ON_WINDOWS and not no_restart else None
    )
    console.print(f"Upgrading use-agent-os via {plan.method.value} from {choice.source}…")
    result = _run_upgrade_subprocess(plan.command, env=env, timeout=timeout)
    if result.stdout.strip():
        console.print(markup_escape(result.stdout.strip()))

    if result.timed_out:
        if stopped_for_upgrade is not None:
            _start_gateway_after_failed_upgrade(stopped_for_upgrade)
        console.print(
            f"[red]Upgrade timed out after {timeout:.0f}s and was terminated.[/red]\n"
            "The upgrade tool was killed (process group), so no half-finished child "
            "is left running.\nRecovery: re-run 'agentos upgrade' (optionally with a "
            f"larger --timeout), or run '{markup_escape(plan.manual_hint)}' manually.",
        )
        raise typer.Exit(1)

    if not result.ok:
        console.print(
            f"[red]Upgrade failed (exit {result.returncode}).[/red]\n"
            f"{markup_escape(result.stderr.strip())}"
        )
        if _looks_like_file_lock(result):
            _emit_file_lock_recovery(plan.manual_hint)
        if stopped_for_upgrade is not None:
            _start_gateway_after_failed_upgrade(stopped_for_upgrade)
        raise typer.Exit(1)

    # Report old → new by reading the version from a fresh subprocess of the
    # (now upgraded) executable, avoiding this process's stale metadata cache.
    new_version = _installed_version_via(sys.executable, env=env) or "unknown"
    console.print(f"Upgraded: {__version__} → {new_version}")
    console.print(
        "[dim]Config migrations (with an automatic timestamped backup) run at gateway start.[/dim]"
    )

    snapshot_payload = snap.to_payload() if snap is not None else None

    if no_restart:
        _emit_no_restart_warning(new_version)
        if json_output:
            print_json(
                {
                    "old": __version__,
                    "new": new_version,
                    "source": choice.source,
                    "restarted": False,
                    "gatewayVersionApplied": False,
                    "snapshot": snapshot_payload,
                    "sourceDirectory": str(source_dir) if source_dir else None,
                }
            )
        raise typer.Exit(0)

    # From here on this process runs the OLD code against NEW files on disk:
    # import nothing more, hand the rest to a fresh interpreter.
    outcome = _finish_in_fresh_process(
        config_path=stopped_for_upgrade.config_path if stopped_for_upgrade else config_path,
        expected_version=new_version,
        json_output=json_output,
        start_only=stopped_for_upgrade is not None,
        snapshot_path=str(snap.path) if snap is not None else None,
        env=env,
        gateway_port=stopped_for_upgrade.port if stopped_for_upgrade else None,
        gateway_bind_mode=stopped_for_upgrade.bind_mode if stopped_for_upgrade else None,
        gateway_host=stopped_for_upgrade.host if stopped_for_upgrade else None,
    )
    verified = outcome.get("verified") is True
    data_payload = {key: value for key, value in outcome.items() if key != "verified"}
    if json_output:
        print_json(
            {
                "old": __version__,
                "new": new_version,
                "source": choice.source,
                "restarted": True,
                "verified": verified,
                "snapshot": snapshot_payload,
                "sourceDirectory": str(source_dir) if source_dir else None,
            }
            | data_payload
        )
    if not verified:
        raise typer.Exit(1)
    data = data_payload.get("data")
    if isinstance(data, dict) and data.get("ok") is False:
        raise typer.Exit(1)
    raise typer.Exit(0)
