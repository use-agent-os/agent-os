"""Start a real ``agentos gateway run`` process for the black-box suite.

The process runs from a scratch directory that holds its home, state, logs,
vault key and config, so nothing it writes reaches the developer's own
gateway. It binds a free loopback port, authenticates with a fixed token,
and talks to the stub model (:mod:`bb_stub_llm`) for every LLM call. The
network guard in ``netguard/sitecustomize.py`` refuses and records any
connection to a non-loopback address.

Lifetime: the fixture stops the gateway at the end of the session. If that
never runs, an ``atexit`` hook stops it when pytest exits; if pytest is
killed outright, the guard's watchdog ends the gateway within a second. On
POSIX the gateway leads its own process group and is stopped with the whole
group; on Windows ``taskkill /T`` ends its process tree. A killed run leaves
its scratch directory behind; the next run removes every one whose owner
process is gone.

A boot that fails normally ends the process, and the wait for ``/ready``
reports it from that exit, when the log is whole. A boot that fails does not
always exit, though (the gateway can print its traceback and then hang at
interpreter exit), so the wait also watches the gateway's log and gives up
once a boot failure has sat there with nothing further written for
``BOOT_FAILURE_EXIT_GRACE_S``, with the log tail in the failure.

Polling here sleeps for real: the gateway is a real process with a real
clock, so there is no clock to fake. Each wait is bounded by a deadline.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
NETGUARD_DIR = HERE / "netguard"
TOKEN = "bb-test-token-not-a-secret"
READY_POLL_S = 0.15
READY_TIMEOUT_S = 120.0
# Bounds the probe of a port nobody listens on yet; loopback connects to a
# listening gateway take well under this.
READY_CONNECT_TIMEOUT_S = 0.25
STOP_TIMEOUT_S = 20.0
# Lines only a failed boot prints: the uncaught traceback and the CLI's own
# refusals.
BOOT_FAILURE_MARKERS = (
    "Traceback (most recent call last)",
    "Gateway could not start",
    "AgentOS config error",
)
# How long a gateway whose log shows a boot failure may go without writing
# more or exiting before the wait calls it hung. The exit is what says the
# error is complete (the CLI prints a config error a line at a time, then
# exits), so this bounds only the boot that never exits; it is not how long a
# lull in the log has to be to pass for the end of the error. A handled
# traceback a healthy boot logs is followed by more log or by readiness.
BOOT_FAILURE_EXIT_GRACE_S = 10.0
SCRATCH_PREFIX = "agentos-bb-"
OWNER_FILE = "owner.pid"
# A harmless name the suite asks the gateway to resolve, to prove the guard
# refuses lookups inside the process it talks to (RFC 6761: never resolves).
CANARY_HOST = "bb-netguard-canary.invalid"

# Inherited variables that would point the child at another gateway, another
# provider, a proxy, or the parent's own state.
_SCRUB_PREFIXES = ("AGENTOS_", "OPENROUTER_", "OPENAI_", "ANTHROPIC_", "PYTEST_")
_SCRUB_SUFFIXES = ("_API_KEY", "_BASE_URL", "_PROXY", "_proxy")
_SCRUB_NAMES = frozenset({"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "COLUMNS", "LINES"})


@dataclass
class Gateway:
    """A running gateway process and where it keeps its files."""

    proc: subprocess.Popen[bytes]
    port: int
    root: Path
    log_path: Path
    netguard_log: Path

    @property
    def http_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    def log_tail(self, lines: int = 60) -> str:
        return log_tail(self.log_path, lines)

    def _guard_lines(self) -> list[str]:
        if not self.netguard_log.exists():
            return []
        return self.netguard_log.read_text(encoding="utf-8").splitlines()

    def blocked_connections(self, *, canary: bool = False) -> list[str]:
        """Attempts the guard refused; the suite's own canary lookups only when asked."""
        blocked = [line for line in self._guard_lines() if line.startswith("blocked ")]
        return [line for line in blocked if (CANARY_HOST in line) is canary]

    def armed_pids(self) -> set[int]:
        """Processes that imported the net guard (the gateway and its Python children)."""
        return {
            int(line.split("=", 1)[1])
            for line in self._guard_lines()
            if line.startswith("armed pid=")
        }

    def assert_alive(self) -> None:
        code = exit_code(self.proc)
        if code is not None:
            raise AssertionError(f"gateway exited with {code}\n--- log tail ---\n{self.log_tail()}")


def exit_code(proc: subprocess.Popen[bytes]) -> int | None:
    """The exit code once the process has ended; on POSIX it stays unreaped.

    An unreaped leader keeps its pid, so its process group id cannot pass to
    an unrelated process before :func:`stop_gateway` signals the group.
    """
    if proc.returncode is not None or sys.platform == "win32" or not hasattr(os, "waitid"):
        return proc.poll()
    try:
        info = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return proc.poll()
    if info is None:
        return None
    return info.si_status if info.si_code == os.CLD_EXITED else -info.si_status


def log_tail(path: Path, lines: int = 60) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(no log)"
    return _last_lines(text, lines)


def _last_lines(text: str, lines: int = 60) -> str:
    return "\n".join(text.splitlines()[-lines:])


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def config_toml(stub_base_url: str) -> str:
    return f"""\
[llm]
provider = "openai"
base_url = {json.dumps(stub_base_url)}
model = "stub-model"
api_key = "bb-stub-key"

[agentos_router]
enabled = false

[auth]
mode = "token"
token = {json.dumps(TOKEN)}

[updates]
notify = false

# Boot normalises this URL and resolves its host (a metadata-endpoint check)
# even when the tool is off; a loopback host keeps that lookup off the network.
[x_search]
enabled = false
base_url = "https://127.0.0.1/v1"
"""


def child_env(root: Path, stub_url: str, netguard_log: Path) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(_SCRUB_PREFIXES)
        and not key.endswith(_SCRUB_SUFFIXES)
        and key not in _SCRUB_NAMES
    }
    home = root / "home"
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        AGENTOS_STATE_DIR=str(root / "state"),
        AGENTOS_LOG_DIR=str(root / "logs"),
        AGENTOS_VAULT_KEK_DIR=str(root / "vault-keys"),
        AGENTOS_GATEWAY_CONFIG_PATH=str(root / "config.toml"),
        AGENTOS_NO_UPDATE_NOTICE="1",
        AGENTOS_TURN_CALL_LOG="0",
        AGENTOS_OPENCAP_LIVE_PRICING="0",
        AGENTOS_SURPLUS_LIVE_PRICING="0",
        AGENTOS_OPENROUTER_LIVE_PRICING="0",
        # Any OpenRouter lookup that still happens lands on the stub.
        OPENROUTER_BASE_URL=stub_url,
        AGENTOS_BB_NETGUARD_LOG=str(netguard_log),
        AGENTOS_BB_PARENT_PID=str(os.getpid()),
        PYTHONPATH=str(NETGUARD_DIR),
        PYTHONUNBUFFERED="1",
        PYTHONIOENCODING="utf-8",
        NO_COLOR="1",
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
    )
    return env


def _listening(port: int) -> bool:
    """Whether anything accepts a connection on the port, within a short bound.

    Windows answers a connect to a closed loopback port only after retrying
    it for a second or more, so a plain refusal is not quick there.
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=READY_CONNECT_TIMEOUT_S):
            return True
    except OSError:
        return False


def _get(url: str, timeout: float = 2.0) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as res:
            return int(res.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


class _BootFailureWatch:
    """Notices a gateway that logged a boot failure and then did not exit.

    A gateway that exits is reported from its exit, never from here. Growth
    is judged on the bytes of one read, and the same bytes are the report, so
    the report is never older or newer than what the decision was made on.
    """

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.size = -1
        self.changed_at = time.monotonic()

    def hung_log(self) -> str | None:
        """The log, once it shows a boot failure and has stopped growing."""
        try:
            data = self.log_path.read_bytes()
        except OSError:
            return None
        now = time.monotonic()
        if len(data) != self.size:
            self.size, self.changed_at = len(data), now
            return None
        if now - self.changed_at < BOOT_FAILURE_EXIT_GRACE_S:
            return None
        text = data.decode("utf-8", errors="replace")
        if not any(marker in text for marker in BOOT_FAILURE_MARKERS):
            return None
        return text


def _wait_ready(gateway: Gateway) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_S
    watch = _BootFailureWatch(gateway.log_path)
    while time.monotonic() < deadline:
        # An exit is the whole outcome: nothing more will reach the log.
        gateway.assert_alive()
        # The log before the port: how soon a hung boot failure shows must not
        # depend on how long a connect to a port nobody listens on takes.
        hung = watch.hung_log()
        if hung is not None:
            raise AssertionError(
                f"gateway boot failed and it is still running\n--- log tail ---\n"
                f"{_last_lines(hung)}"
            )
        if _listening(gateway.port):
            with contextlib.suppress(OSError):
                if _get(f"{gateway.http_url}/ready") == 200:
                    return
        time.sleep(max(0.0, min(READY_POLL_S, deadline - time.monotonic())))
    raise AssertionError(
        f"gateway not ready after {READY_TIMEOUT_S:.0f}s\n--- log tail ---\n{gateway.log_tail()}"
    )


#: How the gateway's CLI is started. A test that has to reach inside the
#: process (a router that hangs) passes its own launcher instead: a script
#: that changes one thing and then runs this same module.
CLI_LAUNCHER = (sys.executable, "-m", "agentos.cli.main")


def _spawn(
    root: Path, port: int, stub_url: str, launcher: Sequence[str] = CLI_LAUNCHER
) -> Gateway:
    log_path = root / f"gateway-{port}.log"
    netguard_log = root / "netguard.log"
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    # POSIX: the gateway leads a new process group, so stopping it stops its
    # children too, and an interrupt at the terminal reaches only pytest.
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            [
                *launcher,
                "gateway",
                "run",
                "--port",
                str(port),
                "--bind",
                "127.0.0.1",
                "--config",
                str(root / "config.toml"),
            ],
            cwd=root / "cwd",
            env=child_env(root, stub_url, netguard_log),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            start_new_session=sys.platform != "win32",
        )
    return Gateway(proc=proc, port=port, root=root, log_path=log_path, netguard_log=netguard_log)


def start_gateway(
    stub_base_url: str,
    config_text: str | None = None,
    *,
    launcher: Sequence[str] = CLI_LAUNCHER,
) -> Gateway:
    """Boot a gateway; retry on a port another process grabbed meanwhile."""
    sweep_stale_scratch(Path(tempfile.gettempdir()))
    root = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX))
    (root / OWNER_FILE).write_text(str(os.getpid()), encoding="ascii")
    for name in ("home", "state", "logs", "vault-keys", "cwd"):
        (root / name).mkdir()
    if config_text is None:
        config_text = config_toml(stub_base_url)
    (root / "config.toml").write_text(config_text, encoding="utf-8")
    last_error: AssertionError | None = None
    for _attempt in range(3):
        gateway = _spawn(root, free_port(), stub_base_url, launcher)
        try:
            _wait_ready(gateway)
            atexit.register(stop_gateway, gateway)
            return gateway
        except AssertionError as exc:
            last_error = exc
            stop_gateway(gateway, remove=False)
            if "address already in use" not in str(exc).lower() and "10048" not in str(exc):
                break
    remove_tree(root)
    assert last_error is not None
    raise last_error


def stop_gateway(gateway: Gateway, *, remove: bool = True) -> None:
    """Stop the gateway and every process it started; safe to call twice.

    Nothing is signalled once the gateway has been reaped, so a second call
    only removes the scratch directory.
    """
    atexit.unregister(stop_gateway)
    proc = gateway.proc
    if proc.returncode is None:
        if sys.platform == "win32":
            _stop_tree_windows(proc)
        else:
            _stop_group_posix(proc)
    if remove:
        remove_tree(gateway.root)


def _stop_tree_windows(proc: subprocess.Popen[bytes]) -> None:
    # Popen holds a handle to the process until it is collected, and Windows
    # never hands out a pid that still has an open handle, so this pid is
    # still the gateway's.
    if proc.poll() is None:
        # The whole tree: the venv launcher, the interpreter, its children.
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            timeout=STOP_TIMEOUT_S,
            check=False,
        )
    try:
        proc.wait(timeout=STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=STOP_TIMEOUT_S)


def _stop_group_posix(proc: subprocess.Popen[bytes]) -> None:
    # The group id is the leader's pid. Signal the group only while that pid
    # is still ours: alive, or ended but not yet reaped (a zombie keeps its
    # pid, so no other process can lead a group with that id). Waiting with
    # WNOWAIT (exit_code) sees the exit without reaping; only the last step
    # reaps. Signalling after the reap could hit a stranger's group.
    _signal_group(proc.pid, signal.SIGTERM)
    if not hasattr(os, "waitid") and hasattr(select, "kqueue"):
        # macOS Python 3.12 lacks waitid. Popen.poll() would reap the
        # leader and prevent the final group signal. Observe exit instead.
        event = select.kevent(
            proc.pid,
            filter=select.KQ_FILTER_PROC,
            flags=select.KQ_EV_ADD,
            fflags=select.KQ_NOTE_EXIT,
        )
        with contextlib.closing(select.kqueue()) as queue, contextlib.suppress(ProcessLookupError):
            queue.control([event], 1, STOP_TIMEOUT_S)
    else:
        deadline = time.monotonic() + STOP_TIMEOUT_S
        while exit_code(proc) is None and time.monotonic() < deadline:
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
    if proc.returncode is None:  # Still unreaped, so the group id is still ours.
        # Children that outlived the gateway, and a gateway that ignored
        # SIGTERM, share its group id.
        _signal_group(proc.pid, signal.SIGKILL)
    proc.wait(timeout=STOP_TIMEOUT_S)


def _signal_group(pgid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, sig)


def _pid_alive(pid: int) -> bool:
    """Whether a process with this pid exists; a reused pid counts as alive."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such pid
        try:
            return bool(kernel32.WaitForSingleObject(handle, 0) == 0x102)  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sweep_stale_scratch(tmp: Path) -> list[Path]:
    """Remove scratch directories whose owning pytest process is gone (best effort).

    A run killed outright never reaches its own clean-up. Directories with no
    readable owner file, or whose owner still runs, are left alone.
    """
    removed: list[Path] = []
    for root in tmp.glob(f"{SCRATCH_PREFIX}*"):
        try:
            owner = int((root / OWNER_FILE).read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            continue
        if owner != os.getpid() and not _pid_alive(owner):
            shutil.rmtree(root, ignore_errors=True)
            removed.append(root)
    return removed


def remove_tree(root: Path) -> None:
    # Windows may hold SQLite or log handles for a moment after the exit; a
    # real, bounded wait for the OS to release them.
    for _attempt in range(10):
        shutil.rmtree(root, ignore_errors=True)
        if not root.exists():
            return
        time.sleep(0.2)
