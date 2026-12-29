"""The check of a change runs in bubblewrap or not at all.

Tests with ``confined`` run real bubblewrap. They are skipped where it is not
installed or may not create its namespaces, with a warning, as a quiet run does
not say why it skipped something. The others give the runner a stand-in backend.
"""

from __future__ import annotations

import os
import shlex
import socket
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from agentos.gateway import work_checks
from agentos.gateway.work_checks import (
    CannotConfineError,
    CheckRunner,
    read_path_allowed,
)
from agentos.sandbox import sensitive_paths
from agentos.sandbox.backend.base import Backend
from agentos.sandbox.backend.bubblewrap import NETWORK_ENV_NAMES, BubblewrapBackend
from agentos.sandbox.types import SandboxBackendError, SandboxRequest, SandboxResult
from agentos.tools.env_passthrough import clear_env_passthrough, register_env_passthrough
from tests.test_work.git_rig import NEEDS_GIT, Place, tree_bytes

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="checks run on Linux only")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "state/work/trees/t1-1-check"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("one\n", encoding="utf-8")
    return folder


@pytest.fixture
async def confined() -> None:
    if await CheckRunner(["true"], timeout_s=10).hold_reason():
        reason = "bubblewrap is not installed or may not create namespaces on this machine"
        warnings.warn(f"confined checks were not tested: {reason}", stacklevel=1)
        pytest.skip(reason)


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
            stderr="",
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
    with pytest.raises(CannotConfineError) as caught:
        await runner.run(folder)
    assert (caught.value.code, str(caught.value)) == ("cannot_confine", "cannot_confine")
    assert stand.requests == []


@LINUX
@pytest.mark.parametrize("how", ["missing", "always 0", "always 1", "raises"])
async def test_without_a_working_bubblewrap_the_command_never_starts(
    tmp_path: Path, folder: Path, how: str
) -> None:
    log, touched = tmp_path / "calls", tmp_path / "touched"
    backend: Backend = BubblewrapBackend(binary=str(tmp_path / "bwrap"))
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


@LINUX
async def test_a_probe_comes_right_before_every_check_and_is_set_up_the_same(folder: Path) -> None:
    stand = Stand(0, 0)
    runner = CheckRunner(["make", "test"], timeout_s=90, backend=stand)
    await runner.run(folder)
    await runner.run(folder)
    probe, check, *again = stand.requests
    assert [request.argv for request in again] == [probe.argv, check.argv]
    assert probe.argv[-3:] == ("sh", "-c", "(exit 37); exit $?")
    assert check.argv[-6:] == ("sh", "-c", 'exec "$@" 2>&1', "check", "make", "test")
    limits = check.argv[:-6]
    assert probe.argv[:-3] == limits
    assert (probe.cwd, probe.env, probe.policy.mounts, probe.policy.network) == (
        *(check.cwd, check.env, check.policy.mounts, check.policy.network),
    )
    assert check.policy.limits.wall_timeout_s == 90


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
async def test_limits_never_ask_for_more_than_the_gateway_has(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import resource

    given = {resource.RLIMIT_NPROC: 100, resource.RLIMIT_CPU: resource.RLIM_INFINITY}
    monkeypatch.setattr(
        resource, "getrlimit", lambda which: (0, given.get(which, resource.RLIM_INFINITY))
    )
    monkeypatch.setattr(work_checks.shutil, "which", lambda name, path: f"/usr/bin/{name}")
    assert work_checks._limited(61) == (
        "/usr/bin/prlimit",
        f"--data={4 * 1024**3}",
        "--nproc=100",
        f"--fsize={1024**3}",
        "--cpu=61",
    )
    monkeypatch.setattr(work_checks.shutil, "which", lambda name, path: None)
    assert work_checks._limited(61) == ()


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


# ── real bubblewrap ──────────────────────────────────────────────────────────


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


@LINUX
async def test_the_limits_are_in_force_inside(confined: None, folder: Path) -> None:
    if not work_checks._limited(1):
        pytest.skip("prlimit is not installed")
    result = await _bash("ulimit -d; ulimit -u; ulimit -f; ulimit -t", timeout_s=20).run(folder)
    assert result.output.split() == ["4194304", "512", "1048576", "20"]


@LINUX
async def test_a_file_that_grows_too_large_ends_the_check(
    confined: None, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not work_checks._limited(1):
        pytest.skip("prlimit is not installed")
    monkeypatch.setattr(work_checks, "_LIMITS", (("fsize", "RLIMIT_FSIZE", 1_000_000),))
    result = await _bash("head -c 2000000 /dev/zero > big").run(folder)
    assert result.state == "failed"
    assert (folder / "big").stat().st_size == 1_000_000
