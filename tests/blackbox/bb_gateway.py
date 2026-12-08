"""Start a real ``agentos gateway run`` process for the black-box suite.

The process runs from a scratch directory that holds its home, state, logs,
vault key and config, so nothing it writes reaches the developer's own
gateway. It binds a free loopback port, authenticates with a fixed token,
and talks to the stub model (:mod:`bb_stub_llm`) for every LLM call. The
network guard in ``netguard/sitecustomize.py`` refuses and records any
connection to a non-loopback address.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
NETGUARD_DIR = HERE / "netguard"
TOKEN = "bb-test-token-not-a-secret"
READY_POLL_S = 0.15
READY_TIMEOUT_S = 120.0
STOP_TIMEOUT_S = 20.0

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

    def blocked_connections(self) -> list[str]:
        if not self.netguard_log.exists():
            return []
        return self.netguard_log.read_text(encoding="utf-8").splitlines()

    def assert_alive(self) -> None:
        if self.proc.poll() is not None:
            raise AssertionError(
                f"gateway exited with {self.proc.returncode}\n--- log tail ---\n{self.log_tail()}"
            )


def log_tail(path: Path, lines: int = 60) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(no log)"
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
        PYTHONPATH=str(NETGUARD_DIR),
        PYTHONUNBUFFERED="1",
        PYTHONIOENCODING="utf-8",
        NO_COLOR="1",
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
    )
    return env


def _get(url: str, timeout: float = 2.0) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as res:
            return int(res.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def _wait_ready(gateway: Gateway) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_S
    while time.monotonic() < deadline:
        gateway.assert_alive()
        with contextlib.suppress(OSError):
            if _get(f"{gateway.http_url}/ready") == 200:
                return
        time.sleep(READY_POLL_S)
    raise AssertionError(
        f"gateway not ready after {READY_TIMEOUT_S:.0f}s\n--- log tail ---\n{gateway.log_tail()}"
    )


def _spawn(root: Path, port: int, stub_url: str) -> Gateway:
    log_path = root / f"gateway-{port}.log"
    netguard_log = root / "netguard.log"
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "agentos.cli.main",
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
        )
    return Gateway(proc=proc, port=port, root=root, log_path=log_path, netguard_log=netguard_log)


def start_gateway(stub_base_url: str) -> Gateway:
    """Boot a gateway; retry on a port another process grabbed meanwhile."""
    root = Path(tempfile.mkdtemp(prefix="agentos-bb-"))
    for name in ("home", "state", "logs", "vault-keys", "cwd"):
        (root / name).mkdir()
    (root / "config.toml").write_text(config_toml(stub_base_url), encoding="utf-8")
    last_error: AssertionError | None = None
    for _attempt in range(3):
        gateway = _spawn(root, free_port(), stub_base_url)
        try:
            _wait_ready(gateway)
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
    proc = gateway.proc
    if proc.poll() is None:
        if sys.platform == "win32":
            proc.terminate()
        else:
            proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=STOP_TIMEOUT_S)
    if remove:
        remove_tree(gateway.root)


def remove_tree(root: Path) -> None:
    # Windows may hold SQLite or log handles for a moment after the exit.
    for _attempt in range(10):
        shutil.rmtree(root, ignore_errors=True)
        if not root.exists():
            return
        time.sleep(0.2)
