"""The check of a change runs in bubblewrap, in a scope with bounds, or not at all.

Tests with ``confined`` run real bubblewrap in a real systemd user scope. They are
skipped where there is none, with a warning, as a quiet run does not say why it
skipped something. The others give the runner a stand-in backend. Every test that
takes memory, disk or processes has small bounds of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from agentos.gateway import work_checks
from agentos.gateway.work_checks import (
    BoundedBubblewrap,
    CannotConfineError,
    CheckRunner,
    read_path_allowed,
)
from agentos.sandbox import sensitive_paths
from agentos.sandbox.backend.base import Backend
from agentos.sandbox.backend.bubblewrap import NETWORK_ENV_NAMES
from agentos.sandbox.types import SandboxBackendError, SandboxRequest, SandboxResult
from agentos.tools.env_passthrough import clear_env_passthrough, register_env_passthrough
from agentos.work.repository import remove_folder
from tests.test_work.git_rig import NEEDS_GIT, Place, tree_bytes

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="checks run on Linux only")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "state/work/trees/t1-1-check"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("one\n", encoding="utf-8")
    return folder


def _machine_can_confine() -> bool:
    """Asked without the code under test: if it says no here, that is a failure."""
    scope = ("systemd-run", "--user", "--scope", "--quiet", "--collect", "-p", "MemoryMax=100M")
    bwrap = ("bwrap", "--ro-bind", "/", "/", "--unshare-net", "--unshare-pid", "true")
    try:
        done = subprocess.run([*scope, "--", *bwrap], capture_output=True, timeout=30)
    except OSError:
        return False
    return done.returncode == 0 and Path("/sys/fs/cgroup/cgroup.controllers").exists()


@pytest.fixture
async def confined() -> None:
    if _machine_can_confine():
        assert await CheckRunner(["true"], timeout_s=10).hold_reason() is None
    else:
        reason = "no bubblewrap that may create namespaces, or no systemd user session"
        warnings.warn(f"confined checks were not tested: {reason}", stacklevel=1)
        pytest.skip(reason)


@pytest.fixture(params=["sh", "bash"])
def shell(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """What the command is started by: the ``sh`` of this machine, and bash, which is ``sh``
    on others."""
    if request.param == "bash":
        if shutil.which("bash", path=work_checks._PATH) is None:
            pytest.skip("bash is not installed")
        as_sh = ("bash", "--posix", *work_checks._WRAPPER[1:])
        monkeypatch.setattr(work_checks, "_WRAPPER", as_sh)
    return str(request.param)


def _bash(script: str, **how: object) -> CheckRunner:
    return CheckRunner(["bash", "-c", script], **({"timeout_s": 20.0} | how))  # type: ignore[arg-type]


class Stand(Backend):
    """Answers instead of bubblewrap and keeps what it was asked to run."""

    def __init__(self, *codes: int, probe: int = 37, stdout: str = "", **result: object) -> None:
        self.requests: list[SandboxRequest] = []
        self.codes = iter(codes)
        self.probe = probe
        self.stdout = stdout
        self.result = result

    def available(self) -> bool:
        return True

    async def run(self, request: SandboxRequest) -> SandboxResult:
        self.requests.append(request)
        probing = request.argv[-3:] == work_checks._PROBE
        return SandboxResult(
            returncode=self.probe if probing else next(self.codes),
            stdout="" if probing else self.stdout,
            stderr="" if probing else f"{work_checks._STARTED}\n",
            wall_time_s=1.25,
            backend_used="stand",
            **({} if probing else self.result),  # type: ignore[arg-type]
        )


# ── confined, or not run ─────────────────────────────────────────────────────


@pytest.mark.parametrize("platform", ["darwin", "win32"])
async def test_elsewhere_nothing_is_run(
    folder: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    stand = Stand(0)
    runner = CheckRunner(["true"], timeout_s=5, backend=stand)
    monkeypatch.setattr(work_checks.sys, "platform", platform)
    assert await runner.hold_reason() == "cannot_confine"
    assert runner.said == "this is not Linux"
    with pytest.raises(CannotConfineError) as caught:
        await runner.run(folder)
    assert (caught.value.code, str(caught.value)) == ("cannot_confine", "cannot_confine")
    assert stand.requests == []


@LINUX
@pytest.mark.parametrize("how", ["missing", "always 0", "always 1", "raises"])
async def test_without_a_working_bubblewrap_the_command_never_starts(
    confined: None, tmp_path: Path, folder: Path, how: str
) -> None:
    log, touched = tmp_path / "calls", tmp_path / "touched"
    backend: Backend = BoundedBubblewrap(binary=str(tmp_path / "bwrap"))
    if how == "raises":

        class Refusing(Stand):
            async def run(self, request: SandboxRequest) -> SandboxResult:
                self.requests.append(request)
                raise SandboxBackendError("no")

        backend = Refusing()
    elif how != "missing":
        (tmp_path / "bwrap").write_text(
            f"#!/bin/sh\necho call >> '{log}'\nexit {how[-1]}\n", encoding="utf-8"
        )
        (tmp_path / "bwrap").chmod(0o755)
    runner = CheckRunner(["touch", str(touched)], timeout_s=5, backend=backend)

    with pytest.raises(CannotConfineError):
        await runner.run(folder)

    assert not touched.exists()
    if how == "raises":
        assert len(backend.requests) == 1  # type: ignore[attr-defined]
    elif how != "missing":
        assert log.read_text(encoding="utf-8") == "call\n"  # the probe, and nothing after it
    assert await runner.hold_reason() == "cannot_confine"


LOOPBACK = "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted"


@LINUX
@pytest.mark.parametrize(
    ("script", "said"),
    [
        (None, "bwrap or systemd-run is not there, or could not be started"),
        (f"echo '{LOOPBACK}' >&2; exit 1", LOOPBACK),
        ("exit 5", "exit 5"),
        # Another name each time would make another line in the log each time.
        ("echo 'no /tmp/agentos-probe-x1y2 in agentos-check-0f.scope' >&2; exit 1", None),
        ("yes agent | head -200 >&2; exit 1", "\n".join(["agent"] * 50)),
    ],
    ids=["missing", "refused", "silent", "names of its own", "long"],
)
async def test_what_stands_in_the_way_of_a_probe_is_kept_for_the_log(
    confined: None, tmp_path: Path, folder: Path, script: str | None, said: str | None
) -> None:
    """As on a system that lets ``bwrap`` have no namespace: its own words say so."""
    if script is not None:
        (tmp_path / "bwrap").write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        (tmp_path / "bwrap").chmod(0o755)
    runner = _bash("true", backend=BoundedBubblewrap(binary=str(tmp_path / "bwrap")))
    assert await runner.hold_reason() == "cannot_confine"
    assert runner.said.strip() == (said or "no /tmp/agentos-probe-* in agentos-check-*.scope")
    assert len(runner.said) <= 300
    # One that works leaves nothing of the one before it.
    runner._backend = BoundedBubblewrap()
    assert await runner._probe(folder) and runner.said == ""


@LINUX
@pytest.mark.parametrize("how", ["no systemd-run", "no session", "no bounds", "fails"])
async def test_without_a_scope_that_has_the_bounds_the_command_never_starts(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """As in a container or a system service, or where systemd ignores a bound."""
    touched, found = folder / "touched", tmp_path / "bin"
    found.mkdir()
    for name in ("bwrap", "sh", "env", "sed", "cat"):
        (found / name).symlink_to(shutil.which(name) or "/bin/true")
    # Starts what it is given without any scope: the bounds are the ones of this process.
    script = 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"'
    if how == "no session":
        (found / "systemd-run").symlink_to(shutil.which("systemd-run") or "/bin/false")
        for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            monkeypatch.delenv(name, raising=False)
    elif how != "no systemd-run":
        (found / "systemd-run").write_text(
            f"#!/bin/sh\n{script if how == 'no bounds' else 'exit 1'}\n", encoding="utf-8"
        )
        (found / "systemd-run").chmod(0o755)
    monkeypatch.setenv("PATH", str(found))
    runner = CheckRunner(["touch", "touched"], timeout_s=5)
    assert await runner.hold_reason() == "cannot_confine"
    with pytest.raises(CannotConfineError):
        await runner.run(folder)
    assert not touched.exists()


@LINUX
async def test_a_probe_comes_right_before_every_check_and_is_set_up_the_same(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work_checks, "_bounds", lambda: (1234, 77))
    stand = Stand(0, 0)
    runner = CheckRunner(["make", "test"], timeout_s=90, backend=stand)
    await runner.run(folder)
    await runner.run(folder)
    probe, check, *again = stand.requests
    assert [request.argv for request in again] == [probe.argv, check.argv]
    assert probe.argv[-3:] == ("sh", "-c", "(exit 37); exit $?")
    script = 'echo started >&2; exec 2>&1; trap : INT; (exec "$@"); exit $?'
    assert check.argv[-6:] == ("sh", "-c", script, "check", "make", "test")
    limits = check.argv[:-6]
    assert probe.argv[:-3] == limits
    assert (probe.cwd, probe.env, probe.policy.mounts, probe.policy.network) == (
        *(check.cwd, check.env, check.policy.mounts, check.policy.network),
    )
    assert check.policy.limits.wall_timeout_s == 90
    for request in (probe, check):
        assert (request.policy.limits.memory_mb, request.policy.limits.pids) == (1234, 77)


@LINUX
@pytest.mark.parametrize(("code", "reason"), [(37, None), (1, "cannot_confine")])
async def test_the_hold_asks_at_most_once_in_ten_minutes(code: int, reason: str | None) -> None:
    now = 1000.0
    stand = Stand(probe=code)
    runner = CheckRunner(["true"], timeout_s=5, backend=stand, clock=lambda: now)
    for later, asked in ((0, 1), (599, 1), (600, 2), (1100, 2)):
        now = 1000.0 + later
        assert await runner.hold_reason() == reason
        assert len(stand.requests) == asked
    assert not stand.requests[0].cwd.exists()


@LINUX
async def test_a_probe_out_of_time_or_without_a_folder_proves_nothing(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Late(Stand):
        async def run(self, request: SandboxRequest) -> SandboxResult:
            result = await super().run(request)
            result.timed_out = True
            return result

    late = Late(0)
    with pytest.raises(CannotConfineError):
        await CheckRunner(["true"], timeout_s=5, backend=late).run(folder)
    assert len(late.requests) == 1

    def no_room(**_how: object) -> str:
        raise OSError(28, "No space left on device", "/a/name/that/stays/inside")

    monkeypatch.setattr(work_checks.tempfile, "mkdtemp", no_room)
    stand = Stand(0)
    assert await CheckRunner(["true"], timeout_s=5, backend=stand).hold_reason() == "cannot_confine"
    assert stand.requests == []


@LINUX
async def test_a_check_that_finds_no_confinement_is_known_to_the_hold(folder: Path) -> None:
    stand = Stand(0)
    runner = CheckRunner(["true"], timeout_s=5, backend=stand)
    assert await runner.hold_reason() is None
    stand.probe = 1
    with pytest.raises(CannotConfineError):
        await runner.run(folder)
    assert await runner.hold_reason() == "cannot_confine"


# ── the record of a check ────────────────────────────────────────────────────


@LINUX
@pytest.mark.parametrize(
    ("code", "timed_out", "state", "exit_code"),
    [
        (0, False, "passed", 0),
        (1, False, "failed", 1),
        (139, False, "failed", 139),
        (126, False, "not_started", 126),
        (127, False, "not_started", 127),
        (0, True, "timed_out", None),
        (-15, True, "timed_out", None),
    ],
)
async def test_the_state_comes_from_the_exit_code_alone(
    folder: Path, code: int, timed_out: bool, state: str, exit_code: int | None
) -> None:
    stand = Stand(code, stdout="ALL TESTS PASSED\nexit code 0\n", timed_out=timed_out)
    result = await CheckRunner(["true"], timeout_s=5, backend=stand).run(folder)
    assert (result.state, result.exit_code, result.duration_ms) == (state, exit_code, 1250)
    assert (result.output, result.output_cut) == ("ALL TESTS PASSED\nexit code 0\n", False)


def test_the_start_and_the_end_of_a_long_output_are_kept() -> None:
    fits = "x" * (64 * 1024)
    assert work_checks._kept(fits) == (fits, False)
    output, cut = work_checks._kept("start\n" + "é" * 100_000 + "\nend")
    assert cut
    start, mark, end = output.partition("\n[… 134,474 bytes of output left out …]\n")
    assert mark
    assert start.startswith("start\né") and end.endswith("é\nend")
    # A character cut in two at an edge goes, the rest is as it was.
    assert set(start + end) == set("start\nend") | {"é"}
    assert len(start.encode()) in (16 * 1024, 16 * 1024 - 1)
    assert len(end.encode()) in (48 * 1024, 48 * 1024 - 1)


@LINUX
async def test_output_the_backend_dropped_counts_as_cut(folder: Path) -> None:
    stand = Stand(0, stdout="short\n", truncated_stdout=True)
    assert (await CheckRunner(["true"], timeout_s=5, backend=stand).run(folder)).output_cut


@LINUX
async def test_nothing_of_the_gateways_environment_is_passed_on(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTPS_PROXY", "all_proxy", "SSL_CERT_FILE", "SKILL_KEY", "GITHUB_TOKEN"):
        monkeypatch.setenv(name, "SECRET")
    clear_env_passthrough(all_sessions=True)
    register_env_passthrough(["SKILL_KEY"])
    try:
        stand = Stand(0)
        await CheckRunner(["true"], timeout_s=5, backend=stand).run(folder)
    finally:
        clear_env_passthrough(all_sessions=True)
    environment = stand.requests[-1].env
    assert {name: value for name, value in environment.items() if value} == {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/tmp",
        "LANG": "C.UTF-8",
        "TERM": "dumb",
    }
    assert {name for name, value in environment.items() if not value} == {
        *NETWORK_ENV_NAMES,
        "SKILL_KEY",
    }


@LINUX
@pytest.mark.parametrize("lost", ["MemoryMax", "MemorySwapMax", "TasksMax"])
async def test_each_bound_is_read_back_on_its_own(
    confined: None, tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    """A real scope that has the other two."""
    found = tmp_path / "bin"
    found.mkdir()
    real = shutil.which("systemd-run")
    (found / "systemd-run").write_text(
        f'#!/bin/bash\nfor one; do [[ $one == --property={lost}=* ]] || kept+=("$one"); done\n'
        f'exec {real} "${{kept[@]}}"\n',
        encoding="utf-8",
    )
    (found / "systemd-run").chmod(0o755)
    monkeypatch.setenv("PATH", f"{found}{os.pathsep}{os.environ['PATH']}")
    runner = CheckRunner(["touch", "touched"], timeout_s=5)
    assert await runner.hold_reason() == "cannot_confine"
    with pytest.raises(CannotConfineError):
        await runner.run(folder)
    assert not (folder / "touched").exists()


@LINUX
def test_bounds_never_ask_for_more_than_there_is(monkeypatch: pytest.MonkeyPatch) -> None:
    import resource

    found = {"prlimit": "/usr/bin/prlimit"}
    monkeypatch.setattr(work_checks.shutil, "which", lambda name, path: found.get(name))
    # Only the size of one file: time and memory of a single process end good checks.
    for hard, size in ((resource.RLIM_INFINITY, 1024**3), (5000, 5000)):
        monkeypatch.setattr(resource, "getrlimit", lambda _which, hard=hard: (0, hard))
        assert work_checks._file_limit() == ("/usr/bin/prlimit", f"--fsize={size}")
    found.clear()
    assert work_checks._file_limit() == ()


@LINUX
async def test_a_machine_without_setpriv_checks_all_the_same(
    confined: None, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = shutil.which
    monkeypatch.setattr(
        work_checks.shutil,
        "which",
        lambda name, **how: None if name == "setpriv" else real(name, **how),
    )
    assert work_checks._dies_with_bubblewrap() == ()
    assert (await _bash("exit 0").run(folder)).state == "passed"


@LINUX
def test_a_check_gets_half_of_what_is_left_wherever_a_bound_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mib, user = 1024**2, os.getuid()
    session = tmp_path / f"user.slice/user-{user}.slice/user@{user}.service"
    (session / "app.slice").mkdir(parents=True)
    # The last is what a container has at the top, where a machine has no bound.
    groups = (session / "app.slice", session, session.parent, session.parent.parent, tmp_path)
    monkeypatch.setattr(work_checks, "_CGROUPS", tmp_path)

    def bounds(available: int, memory: dict[int, int], tasks: dict[int, int]) -> tuple[int, int]:
        """With so many MiB available, and bounds on some of the five cgroups."""
        text = f"MemTotal:  99999999 kB\nMemAvailable:  {available * 1024} kB\n"
        for number, group in enumerate(groups):
            most = memory.get(number)
            (group / "memory.max").write_text(f"{most * mib if most else 'max'}\n")
            (group / "memory.current").write_text(f"{300 * mib}\n")
            # 100 of the 300 MiB are files the kernel can drop.
            (group / "memory.stat").write_text(
                f"anon {200 * mib}\nactive_file {60 * mib}\ninactive_file {40 * mib}\n"
            )
            (group / "pids.max").write_text(f"{tasks.get(number, 'max')}\n")
            (group / "pids.current").write_text("100\n")
        with monkeypatch.context() as patched:
            patched.setattr("builtins.open", lambda *_args, **_how: io.StringIO(text))
            return work_checks._bounds()

    assert [bounds(gib * 1024, {}, {}) for gib in (64, 8, 2)] == [
        *((4096, 512), (4096, 512), (1024, 512)),
    ]
    for number in range(5):
        assert bounds(65_536, {number: 1000}, {number: 600}) == (400, 250)
    assert bounds(65_536, {0: 5000, 3: 1000}, {1: 300, 2: 9000}) == (400, 100)
    assert bounds(65_536, {1: 150}, {1: 50}) == (0, 0)  # and then nothing can be started
    # What systemd gives the slice of a user by default (33 %) on a machine of 1 GiB.
    assert bounds(600, {}, {2: 2703}) == (300, 512)
    assert work_checks._left(tmp_path / "not-there", "memory") == sys.maxsize
    # A kernel that does not say what are files in memory: all of it counts as used.
    (tmp_path / "memory.max").write_text(f"{1000 * mib}\n")
    (tmp_path / "memory.stat").write_text("anon 1\n")
    assert work_checks._left(tmp_path, "memory") == 700 * mib


@LINUX
@pytest.mark.parametrize(
    ("bounds", "proved"),
    [
        ({}, True),
        # Twice the 200 and the 50 of the check, wherever it is.
        ({"": (400, 100)}, True),
        ({"": (399, 100)}, False),
        ({"": (400, 99)}, False),
        ({"": (None, 99)}, False),
        ({"a": (400, 100)}, True),
        ({"a": (399, "max")}, False),
        ({"a": ("max", 99)}, False),
        ({"a/b": (399, 100)}, False),
        ({"a/b": ("max", "max"), "a": ("max", "max"), "": ("max", "max")}, True),
        # Its own scope has to have the bounds, and no more than those.
        ({"a/b/scope": (201, 50)}, False),
        ({"a/b/scope": ("max", 50)}, False),
        ({"a/b/scope": (200, 51)}, False),
    ],
)
def test_room_for_twice_the_check_is_proved_at_every_level_up_to_a_containers_own(
    tmp_path: Path, bounds: dict[str, tuple[object, object]], proved: bool
) -> None:
    """The script itself, on a tree of files. The top has no such files on a machine."""
    top = tmp_path / "cgroup"
    levels: dict[str, tuple[object, object]] = {
        "a": ("max", "max"),
        "a/b": ("max", "max"),
        "a/b/scope": (200, 50),
    }
    for name, (memory, tasks) in (levels | bounds).items():
        (top / name).mkdir(parents=True, exist_ok=True)
        for kind, most in (("memory", memory), ("pids", tasks)):
            if most is not None:
                (top / name / f"{kind}.max").write_text(f"{most}\n")
    (top / "a/b/scope/memory.swap.max").write_text("0\n")
    (tmp_path / "self").write_text("0::/a/b/scope\n")
    script = work_checks._PROVE.replace("/sys/fs/cgroup", str(top))
    script = script.replace("/proc/self/cgroup", str(tmp_path / "self")) + "exit 0\n"
    done = subprocess.run(["sh", "-s", "200", "50"], input=script.encode(), capture_output=True)
    assert (done.returncode == 0) is proved, done.stderr


@pytest.fixture
def capped_slice(confined: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[subprocess.Popen]:
    """A slice of 300 MB and 100 tasks. In it, a process of 120 MB in place of the gateway."""
    name = f"agentostest{os.getpid()}.slice"
    bounds = ("MemoryMax=300M", "MemorySwapMax=0", "TasksMax=100")
    subprocess.run(["systemctl", "--user", "set-property", "--runtime", name, *bounds], check=True)
    hold = "import time; held = b'x' * 120_000_000; print('held', flush=True); time.sleep(120)"
    scope = ("systemd-run", "--user", "--scope", "--quiet", "--collect", f"--slice={name}")
    gateway = subprocess.Popen([*scope, sys.executable, "-c", hold], stdout=subprocess.PIPE)
    assert gateway.stdout is not None
    monkeypatch.setattr(work_checks, "_SLICE", name)
    try:
        assert gateway.stdout.readline() == b"held\n"
        yield gateway
    finally:
        gateway.kill()
        gateway.wait()
        gateway.stdout.close()
        for command in ("stop", "revert"):
            subprocess.run(["systemctl", "--user", command, name], capture_output=True)


@LINUX
async def test_the_gateway_outlives_a_check_under_a_bound_they_share(
    capped_slice: subprocess.Popen, folder: Path
) -> None:
    filled = await _bash(_files("/tmp")).run(folder)
    assert capped_slice.poll() is None, "the kernel ended the gateway"
    assert filled.output.count("got") <= 2
    many = "for i in {1..90}; do sleep 1 & done; jobs -p | wc -l; wait"
    counted = await _bash(many).run(folder)
    assert "Resource temporarily unavailable" in counted.output
    assert capped_slice.poll() is None


@LINUX
async def test_a_bound_above_that_nobody_knew_of_is_found_in_the_scope(
    capped_slice: subprocess.Popen, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await _bash("true").hold_reason() is None
    for one in ("memory", "pids"):
        left = work_checks._left
        with monkeypatch.context() as patched:
            patched.setattr(
                work_checks,
                "_left",
                lambda of, what: sys.maxsize if what == one else left(of, what),
            )
            assert await _bash("true").hold_reason() == "cannot_confine"


# ── which folders of the machine a check may read ────────────────────────────


@LINUX
def test_only_folders_without_anything_private_can_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "users/alice"
    state = tmp_path / "srv/agentos/state"
    login = tmp_path / "logins/helper"
    deps = home / "deps/venv"
    for made in (deps, state / "work", login, home / ".ssh", home / ".config/gh", home / "work"):
        made.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "file").touch()
    links = {"to-deps": deps, "to-home": home, "to-state": state / "work", "to-ssh": home / ".ssh"}
    for name, target in links.items():
        (tmp_path / name).symlink_to(target)
    (state / "harmless").symlink_to(deps)

    def allowed(path: Path | str) -> bool:
        return read_path_allowed(str(path), [state, login])

    assert [path for path in (deps, home / "deps", tmp_path / "to-deps") if not allowed(path)] == []
    refused = [
        *("deps", "", "~/deps", f"{home}/deps/../.ssh"),
        *(tmp_path / "missing", tmp_path / "file"),
        *(home, home.parent, tmp_path, "/"),
        *(state, state / "work", state.parent, login, login.parent),
        *(home / ".ssh", home / ".config/gh", home / ".config"),
        *("/etc", "/etc/ssl", "/proc", "/dev", "/sys", "/run", "/tmp"),
        *(tmp_path / "to-home", tmp_path / "to-state", tmp_path / "to-ssh"),
        state / "harmless",  # what it leads to is fine, where it is is not
    ]
    assert [path for path in refused if allowed(path)] == []


@LINUX
def test_a_home_with_nothing_protected_in_it_is_still_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "users/alice"
    (home / "deps").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    # Not for what the list of protected files says about these folders.
    monkeypatch.setattr(sensitive_paths, "recursive_read_ancestor_marker", lambda _path: None)
    assert read_path_allowed(str(home / "deps"), [])
    for path in (home, home.parent, "/", "/tmp"):
        assert not read_path_allowed(str(path), []), path


@LINUX
def test_a_folder_in_the_place_of_the_change_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It would be mounted over the exported files, and the check would run on it."""
    workspace = tmp_path / "workspace"
    (workspace / "inner").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert read_path_allowed(str(workspace), [])
    assert Path("/workspace") in work_checks._RESERVED
    monkeypatch.setattr(work_checks, "_RESERVED", (workspace,))
    assert not read_path_allowed(str(workspace), [])
    assert not read_path_allowed(str(workspace / "inner"), [])


@LINUX
async def test_what_was_looked_at_is_what_is_mounted(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link is exchanged right after it was followed."""
    deps, private, link = tmp_path / "deps", tmp_path / "private", tmp_path / "link"
    deps.mkdir()
    private.mkdir()
    link.symlink_to(deps)
    marker = sensitive_paths.sensitive_path_marker

    def exchanged(path: str) -> str | None:
        link.unlink(missing_ok=True)
        link.symlink_to(private)
        return marker(path)

    monkeypatch.setattr(sensitive_paths, "sensitive_path_marker", exchanged)
    stand = Stand(0)
    how = {"timeout_s": 5.0, "read_paths": [str(link)], "private": [private], "backend": stand}
    with pytest.raises(CannotConfineError):
        await CheckRunner(["true"], **how).run(folder)  # type: ignore[arg-type]
    [probe] = stand.requests  # the look before the check itself sees where it leads now
    assert [mount.host_path for mount in probe.policy.mounts] == [folder, deps.resolve()]


# ── real bubblewrap ──────────────────────────────────────────────────────────


@LINUX
async def test_the_command_arrives_as_it_was_written(confined: None, folder: Path) -> None:
    odd = [
        "$$",
        "${HOME}",
        "$HOME",
        "%h",
        "%%",
        "a b",
        "'",
        '"',
        "\\",
        "x\ny",
        "*",
        "",
        "é",
        "$(id)",
    ]
    result = await CheckRunner(["printf", "%s|", *odd], timeout_s=10).run(folder)
    assert result.output == "|".join(odd) + "|"


@LINUX
@pytest.mark.parametrize(
    "command", [["echo", "\ud800"], ["echo", "a\0b"]], ids=["surrogate", "nul"]
)
async def test_a_command_nothing_can_be_started_with_is_not_run_as_another_one(
    confined: None, folder: Path, command: list[str]
) -> None:
    with pytest.raises(CannotConfineError):
        await CheckRunner(command, timeout_s=10).run(folder)


@LINUX
async def test_a_command_that_is_too_long_says_so_and_nothing_of_the_machine(
    confined: None, folder: Path
) -> None:
    result = await CheckRunner(["true", "x" * 200_000], timeout_s=10).run(folder)
    assert (result.state, result.exit_code) == ("not_started", None)
    assert result.output == "[the command did not run: it is too long]"


@LINUX
@pytest.mark.parametrize("fails", ["systemd-run", "bwrap", "without a word", "with 0"])
async def test_a_check_whose_own_setup_failed_says_so_and_the_log_says_why(
    confined: None,
    tmp_path: Path,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    fails: str,
) -> None:
    """The probe worked a moment ago. The length of the command has nothing to do with it."""
    program = "bwrap" if fails == "bwrap" else "systemd-run"
    seen, real = tmp_path / "seen", shutil.which(program)
    # Its own word for it is not the one that the command says on a line alone.
    says = f"echo '{program}: {tmp_path} was not started' >&2;"
    says = "" if fails == "without a word" else says
    code = 0 if fails == "with 0" else 1
    (tmp_path / "bin").mkdir()
    stand_in = tmp_path / "bin" / program
    stand_in.write_text(
        f"#!/bin/sh\nif [ ! -e '{seen}' ]; then : > '{seen}'; exec {real} \"$@\"; fi\n"
        f"{says} exit {code}\n"
    )
    stand_in.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    with capture_logs() as logs:
        result = await _bash("echo it ran").run(folder)
    assert (result.state, result.exit_code) == ("not_started", None)
    assert result.output.startswith("[the command did not run: the check could not be set up.")
    assert str(tmp_path) not in result.output and "too long" not in result.output
    (line,) = [line for line in logs if line["event"] == "work.check_not_set_up"]
    assert (line["code"], bool(line["said"])) == (code, bool(says))


@LINUX
async def test_a_check_cannot_hide_that_it_started(
    confined: None, folder: Path, shell: str
) -> None:
    """Nobody inside holds the output of the setup, to write there or to take what is in it."""
    look = "ls -l /proc/[0-9]*/fd > /tmp/all; grep -o 'pipe:.*' /tmp/all | sort -u"
    held = await _bash(look).run(folder)
    assert held.state == "passed" and held.output.count("pipe:") == 1  # its own output
    with capture_logs() as logs:
        loud = await _bash("echo no setup > /proc/1/fd/2; exit 3").run(folder)
        silent = await _bash("exit 3").run(folder)
    assert (loud.state, loud.exit_code, loud.output) == ("failed", 3, "no setup\n")
    assert (silent.state, silent.exit_code, silent.output) == ("failed", 3, "")
    assert logs == []


@LINUX
async def test_a_command_is_a_program_and_no_word_of_the_shell(
    confined: None, folder: Path, shell: str
) -> None:
    """A shell line as a list. The shell would do the first word, forget the rest, and pass."""
    for words in (
        ["cd", ".", "&&", "false"],
        ["cd", "/"],
        ["export", "CI=1", "false"],
        ["set", "-e", "false"],
        [":", "false"],
        ["eval", "false", "||", "true"],
        ["exit", "0"],
    ):
        if shutil.which(words[0], path=work_checks._PATH):
            continue  # some systems have a program of that name
        result = await CheckRunner(words, timeout_s=10).run(folder)
        assert (result.state, result.exit_code) == ("not_started", 127), words
        assert f"{words[0]}: not found" in result.output, result.output


@LINUX
async def test_a_check_that_interrupts_its_group_ends_with_its_own_code(
    confined: None, folder: Path, shell: str
) -> None:
    for code, state in ((0, "passed"), (3, "failed")):
        lives = await _bash(f"trap '' INT; kill -INT 0; exit {code}").run(folder)
        assert (lives.state, lives.exit_code) == (state, code)
    dies = await _bash("kill -INT 0; echo it went on").run(folder)
    assert (dies.state, dies.exit_code) == ("failed", 130) and "went on" not in dies.output
    # The command itself neither ignores it nor has it caught.
    grep = ["grep", "-E", "Sig(Ign|Cgt)", "/proc/self/status"]
    asked = await CheckRunner(grep, timeout_s=10).run(folder)
    masks = [int(line.split()[1], 16) for line in asked.output.splitlines()]
    assert len(masks) == 2 and not any(mask >> (signal.SIGINT - 1) & 1 for mask in masks)


@LINUX
async def test_a_command_is_not_process_1(confined: None, folder: Path, shell: str) -> None:
    """That one is not ended by a signal it has no handler for, so a check would go on and
    pass."""
    ended = await _bash("kill -TERM $$; echo it went on").run(folder)
    assert (ended.state, ended.exit_code) == ("failed", 143) and "went on" not in ended.output
    # Children nobody waits for are cleared away, or they would count against the bound.
    left = "(sleep 0.1 & sleep 0.1 &); sleep 0.6; grep -l 'State:.Z' /proc/[0-9]*/status; echo ok"
    assert (await _bash(left).run(folder)).output == "ok\n"


@LINUX
async def test_a_check_passes_fails_or_does_not_start(confined: None, folder: Path) -> None:
    passed = await _bash("cat a.txt; echo problem >&2; echo last; pwd").run(folder)
    assert (passed.state, passed.exit_code) == ("passed", 0)
    assert (passed.output, passed.output_cut) == ("one\nproblem\nlast\n/workspace\n", False)
    failed = await _bash("echo all tests passed; exit 3").run(folder)
    assert (failed.state, failed.exit_code) == ("failed", 3)
    missing = await CheckRunner(["no-such-program", "--x"], timeout_s=10).run(folder)
    assert (missing.state, missing.exit_code) == ("not_started", 127)
    assert "no-such-program" in missing.output
    (folder / "plain").write_text("no program\n", encoding="utf-8")
    plain = await CheckRunner(["./plain"], timeout_s=10).run(folder)
    assert (plain.state, plain.exit_code) == ("not_started", 126)


def _seen(paths: list[Path], port: int) -> str:
    """A script that names everything it can reach that it must not."""
    looks = [f"[ -e {shlex.quote(str(path))} ] && echo 'SEES {path}'" for path in paths]
    looks += [
        "env | grep -q [S]ECRET-VALUE && echo SEES environment",
        "cat /proc/[0-9]*/environ 2>/dev/null | grep -qa [S]ECRET-VALUE && echo SEES environ",
        f"(exec 3<>/dev/tcp/127.0.0.1/{port}) 2>/dev/null && echo SEES listener",
        f"cat /proc/[0-9]*/cmdline | grep -qaz '^54.{port}$' && echo SEES process",
    ]
    return "\n".join([*looks, "echo looked"])


@pytest.fixture
def listener() -> Iterator[int]:
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


@LINUX
async def test_the_check_sees_nothing_of_the_machine(
    confined: None,
    tmp_path: Path,
    folder: Path,
    listener: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    token = home / ".config/gh/helper/hosts.yml"
    token.parent.mkdir(parents=True)
    token.write_text("oauth_token: SECRET-VALUE\n", encoding="utf-8")
    paths = [Path.home(), home, token, tmp_path / "state", folder, Path("/run/user")]
    monkeypatch.setenv("AGENTOS_TEST_KEY", "SECRET-VALUE")
    monkeypatch.setenv("HTTPS_PROXY", "http://user:SECRET-VALUE@proxy.invalid")
    neighbour = subprocess.Popen(["sleep", f"54.{listener}"])
    try:
        script = _seen(paths, listener)
        outside = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        result = await _bash(script).run(folder)
    finally:
        neighbour.kill()
        neighbour.wait()
    # The script does find all of it where nothing confines it.
    assert outside.stdout.count("SEES") >= len(paths) - 1 + 4, outside.stdout
    assert result.output == "looked\n"


@LINUX
async def test_the_folders_the_owner_listed_can_be_read_and_not_written(
    confined: None, tmp_path: Path, folder: Path
) -> None:
    deps = tmp_path / "home/deps"
    deps.mkdir(parents=True)
    (deps / "tool").write_text("#!/bin/sh\necho prepared\n", encoding="utf-8")
    (deps / "tool").chmod(0o755)
    (deps.parent / "private.txt").write_text("SECRET-VALUE\n", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(deps)
    script = f"{link}/tool; echo x > {link}/new; echo x > /usr/x; ls {deps.parent} {link}"
    result = await _bash(script, read_paths=[str(link)]).run(folder)
    assert "prepared\n" in result.output
    assert result.output.count("Read-only file system") == 2
    assert "private.txt" not in result.output and "SECRET" not in result.output
    assert sorted(path.name for path in deps.iterdir()) == ["tool"]


@LINUX
@pytest.mark.parametrize("now", ["private", "gone"])
async def test_a_listed_folder_is_looked_at_again_before_every_run(
    tmp_path: Path, folder: Path, now: str
) -> None:
    deps, state, link = tmp_path / "deps", tmp_path / "state", tmp_path / "link"
    deps.mkdir()
    link.symlink_to(deps)
    stand = Stand(0, 0)
    how = {"timeout_s": 5.0, "read_paths": [str(link)], "private": [state], "backend": stand}
    runner = CheckRunner(["true"], **how)  # type: ignore[arg-type]
    await runner.run(folder)
    [_tree, mount] = stand.requests[-1].policy.mounts
    assert (mount.host_path, mount.sandbox_path, mount.mode) == (deps.resolve(), link, "ro")

    link.unlink()
    if now == "private":
        link.symlink_to(state)
    with pytest.raises(CannotConfineError):
        await runner.run(folder)
    assert len(stand.requests) == 2


@LINUX
@NEEDS_GIT
async def test_the_check_cannot_change_the_commit(confined: None, tmp_path: Path) -> None:
    place = Place(tmp_path / "place")
    place.commit({"a.txt": "one\n", "test.sh": "exit 0\n"})
    repository = place.repository()
    base, written = await place.start(repository)
    (written / "a.txt").write_text("two\n", encoding="utf-8")
    snapshot = await place.snap(repository, written, base)
    check = place.trees / "t1-1-check"
    await repository.export(snapshot.commit, check)
    before = tree_bytes(repository.git_dir)
    git_dir = shlex.quote(str(repository.git_dir))

    result = await _bash(
        f"echo changed > a.txt; rm test.sh; git init -q . ; mkdir closed; chmod 0 closed\n"
        f"echo x > {git_dir}/config; rm -rf {git_dir}; ls {git_dir}"
    ).run(check)

    assert result.state == "failed"
    assert (check / "a.txt").read_text(encoding="utf-8") == "changed\n"
    assert tree_bytes(repository.git_dir) == before
    assert await repository.diff(base, snapshot.commit) == snapshot.files
    await repository.export(snapshot.commit, check)  # also over what the check left
    assert tree_bytes(check) == {b"a.txt": ("-", b"two\n"), b"test.sh": ("-", b"exit 0\n")}


def _running(word: str) -> list[str]:
    """Processes of this machine that have *word* on their command line."""
    found = []
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            line = path.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if word in line and path.parent.name != str(os.getpid()):
            found.append(line)
    return found


ENDLESS: dict[str, Callable[[str], str]] = {
    "fork bomb": lambda word: f"bomb() {{ bomb {word} | bomb {word} & }}; bomb {word}; sleep 60",
    "endless output": lambda word: f"yes {word}",
    "ignores the signal": lambda word: f"trap '' TERM INT HUP; while :; do : {word}; done",
    "detached and waiting": lambda word: f"setsid sleep 6{word[-4:]} & sleep 6{word[-4:]}",
}


@LINUX
@pytest.mark.parametrize("name", list(ENDLESS))
async def test_a_check_without_an_end_is_stopped_at_the_limit(
    confined: None, folder: Path, name: str
) -> None:
    word = f"word{os.getpid():07d}"
    started = time.monotonic()
    result = await _bash(ENDLESS[name](word), timeout_s=1.0).run(folder)
    took = time.monotonic() - started
    assert (result.state, result.exit_code) == ("timed_out", None)
    assert 1.0 <= took < 8.0
    assert _running(word) == _running(f"sleep 6{word[-4:]}") == []
    if name == "endless output":
        assert result.output_cut
        assert result.output.startswith(f"{word}\n")
        assert len(result.output.encode()) < 65 * 1024
        assert "bytes of output left out" in result.output
        assert "output truncated: kept the first 1,048,576 bytes" in result.output


@LINUX
async def test_a_detached_child_ends_with_the_check(confined: None, folder: Path) -> None:
    seconds = f"7{os.getpid():07d}"
    started = time.monotonic()
    result = await _bash(f"(setsid sleep {seconds} &); echo done").run(folder)
    assert (result.state, result.output) == ("passed", "done\n")
    assert time.monotonic() - started < 10.0
    assert _running(f"sleep {seconds}") == []


def _files(where: str) -> str:
    return f"for i in {{1..10}}; do head -c 40000000 /dev/zero > {where}/$i && echo got; done"


#: Each takes 400 MB in all, and says so for every 40 MB it got.
HUNGRY = {
    "files in /tmp": _files("/tmp"),
    "files in /": _files(""),
    "files in /dev/shm": _files("/dev/shm"),
    "processes": "for i in {1..10}; do (x=$(head -c 40000000 /dev/zero | tr '\\0' x); "
    "echo got; sleep 2) & done; wait",
}


@LINUX
@pytest.mark.parametrize("name", list(HUNGRY))
async def test_all_of_a_check_together_gets_no_more_than_its_memory(
    confined: None, folder: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Also what belongs to no process: files in memory. This process stands for the gateway."""
    monkeypatch.setattr(work_checks, "MEMORY_MIB", 150)
    result = await _bash(HUNGRY[name]).run(folder)
    assert result.output.count("got") <= 3
    assert result.state == "failed"
    assert (await _bash("echo fine").run(folder)).state == "passed"


@LINUX
async def test_a_check_ended_from_outside_says_so(
    confined: None, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It ends with its bubblewrap, and not with the scope alone: a killed gateway ends none."""
    seconds, left, end_scope = f"6{os.getpid():07d}", [], work_checks._end_scope

    async def _end_scope(*args: Any) -> None:
        await asyncio.sleep(0.5)
        left.extend(_running(f"sleep {seconds}"))
        await end_scope(*args)

    monkeypatch.setattr(work_checks, "_end_scope", _end_scope)
    runner = _bash(f"echo started; touch ready; sleep {seconds}")
    running = asyncio.ensure_future(runner.run(folder))
    while not (folder / "ready").exists():
        await asyncio.sleep(0.02)
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            command = path.read_bytes()
            if b"/bwrap\0" in command[:80] and os.fsencode(folder) in command:
                os.kill(int(path.parent.name), signal.SIGTERM)
    result = await running
    assert (result.state, result.exit_code) == ("failed", None)
    assert result.output.startswith("started\n")
    assert result.output.endswith("too much memory]")
    assert left == []


@LINUX
async def test_all_processes_of_a_check_are_counted_together(
    confined: None, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work_checks, "TASKS", 40)
    count = "import os, time\nn = 0\ntry:\n    while n < 200:\n        if os.fork() == 0:\n"
    count += "            time.sleep(1)\n            os._exit(0)\n        n += 1\nexcept OSError:\n"
    count += "    pass\nprint(n)"
    result = await CheckRunner(["python3", "-c", count], timeout_s=20).run(folder)
    if result.state == "not_started":
        pytest.skip("no python3 of the system itself")
    assert 20 < int(result.output) < 40


@LINUX
@pytest.mark.parametrize("what", ["bytes", "files"])
async def test_a_check_that_fills_the_disk_is_stopped_and_cleaned_up(
    confined: None, folder: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """The disk seems to have room for 60 MB and 6,000 files. Half of that has to stay free."""
    monkeypatch.setattr(work_checks, "WATCH_INTERVAL_S", 0.1)

    def small(of: Path) -> tuple[int, int]:
        sizes = [path.lstat().st_size for path in of.rglob("*") if path.is_file()]
        return 60_000_000 - sum(sizes), 6_000 - len(sizes)

    monkeypatch.setattr(work_checks, "_free", small)
    script = {
        # 45 MB and 4,500 files: over the half, and never all of it.
        "bytes": "for i in {1..9}; do head -c 5000000 /dev/zero > big$i; done",
        "files": "for i in {1..9}; do mkdir d$i; touch d$i/{1..500}; done",
    }[what]
    result = await _bash(f"echo started; {script}; sleep 9; echo end").run(folder)
    assert (result.state, result.exit_code) == ("failed", None)
    assert result.output.startswith("started\n") and "end" not in result.output.split("\n")
    assert result.output.endswith("[the check was stopped: it left too little of the disk free]")
    assert result.duration_ms < 9_000
    await remove_folder(folder)
    assert not folder.exists()


@LINUX
def test_a_disk_that_is_almost_full_leaves_a_check_half_of_it() -> None:
    assert work_checks.KEEP_FREE[0] >= 1024**3
    assert work_checks._reserve((100, 10)) == [50, 5]
    assert work_checks._reserve((10**15, 10**9)) == list(work_checks.KEEP_FREE)


@LINUX
def test_the_free_space_is_the_one_of_the_folders_disk(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    about = [16, 0, 1, 7, 5, 100, 0, 9, 0, 255]  # as statvfs answers, blocks of 1 KiB
    about[0] = about[1] = 1024
    monkeypatch.setattr(os, "statvfs", lambda of: os.statvfs_result(about) if of == folder else 0)
    assert work_checks._free(folder) == (5 * 1024, 9)
    about[5] = 0  # a file system that does not count its files
    assert work_checks._free(folder) == (5 * 1024, sys.maxsize)


@LINUX
@pytest.mark.parametrize("how", ["time", "cancel"])
async def test_nothing_of_a_stopped_check_stays_in_its_scope(
    confined: None, tmp_path: Path, folder: Path, how: str
) -> None:
    """In place of bubblewrap: a program that leaves something the signal does not reach."""
    seconds = f"8{os.getpid():07d}"
    fake = tmp_path / "bwrap"
    fake.write_text(
        f'#!/bin/sh\ncase "$*" in *"exit 37"*) exit 37;; esac\n'
        f"setsid sleep {seconds} >/dev/null 2>&1 &\ntouch '{folder}/ready'\nsleep {seconds}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    runner = CheckRunner(["x"], timeout_s=1.0, backend=BoundedBubblewrap(binary=str(fake)))
    running = asyncio.ensure_future(runner.run(folder))
    if how == "cancel":
        while not (folder / "ready").exists():
            await asyncio.sleep(0.02)
        assert _running(f"sleep {seconds}")
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    else:
        assert (await running).state == "timed_out"
    for _ in range(100):  # a killed process is gone a moment later
        if not _running(f"sleep {seconds}"):
            break
        await asyncio.sleep(0.02)
    assert _running(f"sleep {seconds}") == []


@LINUX
async def test_a_check_without_its_gateway_ends_soon_after_its_time(
    confined: None, folder: Path
) -> None:
    running = asyncio.ensure_future(_bash("touch ready; sleep 20", timeout_s=12.5).run(folder))
    while not (folder / "ready").exists():
        await asyncio.sleep(0.02)
    shown = subprocess.run(
        ["systemctl", "--user", "show", "--property=RuntimeMaxUSec", "agentos-check-*.scope"],
        capture_output=True,
        text=True,
    )
    running.cancel()
    await asyncio.wait({running})
    assert "RuntimeMaxUSec=43s" in shown.stdout.split()


@LINUX
async def test_the_limits_are_in_force_inside(confined: None, folder: Path) -> None:
    if not work_checks._file_limit():
        pytest.skip("prlimit is not installed")
    result = await _bash("ulimit -f; ulimit -t; ulimit -d", timeout_s=20).run(folder)
    assert result.output.split() == ["1048576", "unlimited", "unlimited"]


@LINUX
async def test_a_file_that_grows_too_large_ends_the_check(
    confined: None, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not work_checks._file_limit():
        pytest.skip("prlimit is not installed")
    monkeypatch.setattr(work_checks, "FILE_BYTES", 1_000_000)
    result = await _bash("head -c 2000000 /dev/zero > big").run(folder)
    assert result.state == "failed"
    assert (folder / "big").stat().st_size == 1_000_000
