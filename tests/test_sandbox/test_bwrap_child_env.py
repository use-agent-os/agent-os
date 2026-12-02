"""#4160 S1: a bubblewrap child gets only the allowlisted environment.

bwrap passes its own environment on to the child and ``--setenv`` only adds
to it, so starting bwrap with the gateway's environment handed every provider
key to the sandboxed command. The backend now starts bwrap with ``env=`` set
to the allowlist.

The unit tests swap the bwrap binary for a process that prints its
environment, which is exactly what bwrap would have inherited. The live test
runs real bwrap and is skipped where bwrap is missing or cannot create its
namespaces.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.sandbox.backend import bubblewrap
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.policy import build_policy
from agentos.sandbox.types import SandboxPolicy, SandboxRequest, SecurityLevel
from agentos.tools.env_passthrough import clear_env_passthrough, register_env_passthrough

LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="bubblewrap is Linux-only"
)

SECRET_KEY = "AGENTOS_TEST_PROVIDER_API_KEY"
SECRET_VALUE = "sk-test-not-a-real-key"
_PRINT_ENV = "import json, os; print(json.dumps(dict(os.environ)))"


def _request(workspace: Path, env: dict[str, str] | None = None) -> SandboxRequest:
    policy = build_policy(
        SecurityLevel.STANDARD, "shell.exec", workspace, SandboxSettings(sandbox=True)
    )
    return SandboxRequest(
        argv=("env",),
        cwd=workspace,
        action_kind="shell.exec",
        policy=policy,
        env=env or {},
    )


def _allowed(policy: SandboxPolicy) -> set[str]:
    """The allowlist, plus proxy and CA settings the runner may happen to have."""
    return set(policy.env_allowlist) | bubblewrap.NETWORK_ENV_NAMES


def test_child_env_is_the_allowlist_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SECRET_KEY, SECRET_VALUE)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    request = _request(tmp_path, env={"LANG": "C.UTF-8", "AWS_SECRET_ACCESS_KEY": "x"})

    env = bubblewrap._child_env(request.policy, request.env)

    assert set(env) <= _allowed(request.policy)
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["LANG"] == "C.UTF-8"
    assert SECRET_KEY not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env


@pytest.fixture
def passthrough() -> Iterator[object]:
    clear_env_passthrough(all_sessions=True)
    yield register_env_passthrough
    clear_env_passthrough(all_sessions=True)


_NETWORK = {
    "HTTPS_PROXY": "http://proxy.corp:3128",
    "http_proxy": "http://proxy.corp:3128",
    "NO_PROXY": "localhost,.corp",
    "no_proxy": "localhost",
    "SSL_CERT_FILE": "/etc/corp/ca.pem",
    "SSL_CERT_DIR": "/etc/corp/certs",
    "REQUESTS_CA_BUNDLE": "/etc/corp/ca.pem",
    "NODE_EXTRA_CA_CERTS": "/etc/corp/ca.pem",
}


@LINUX_ONLY  # Windows folds http_proxy into HTTP_PROXY; bwrap is Linux-only anyway
def test_proxy_and_certificate_settings_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, passthrough: object
) -> None:
    for key, value in _NETWORK.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv(SECRET_KEY, SECRET_VALUE)
    request = _request(tmp_path, env={"HTTP_PROXY": "http://override:8080"})

    env = bubblewrap._child_env(request.policy, request.env)

    for key, value in _NETWORK.items():
        assert env[key] == value
    assert env["HTTP_PROXY"] == "http://override:8080"
    assert SECRET_KEY not in env


def test_a_declared_passthrough_name_passes_and_others_stay_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, passthrough: object
) -> None:
    """The names a skill declared (``metadata.requires.env``), as
    ``execute_code`` honours them; nothing else the gateway holds."""
    monkeypatch.setenv("WEATHER_API_KEY", "w-123")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-not-declared")
    monkeypatch.setenv(SECRET_KEY, SECRET_VALUE)
    assert register_env_passthrough(["WEATHER_API_KEY"]) == []
    request = _request(tmp_path, env={"WEATHER_API_KEY": "w-override", "GITHUB_TOKEN": "x"})

    env = bubblewrap._child_env(request.policy, request.env)

    assert env["WEATHER_API_KEY"] == "w-override"
    assert "GITHUB_TOKEN" not in env
    assert SECRET_KEY not in env


def test_a_hub_skill_cannot_pass_a_provider_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, passthrough: object
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-provider")
    refused = register_env_passthrough(["OPENAI_API_KEY"])
    request = _request(tmp_path)

    env = bubblewrap._child_env(request.policy, request.env)

    assert "OPENAI_API_KEY" in refused
    assert "OPENAI_API_KEY" not in env


@LINUX_ONLY
def test_argv_sets_only_allowlisted_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SECRET_KEY, SECRET_VALUE)
    argv = bubblewrap.build_bwrap_argv(_request(tmp_path))

    keys = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--setenv"]
    assert keys
    assert set(keys) <= _allowed(_request(tmp_path).policy)
    assert SECRET_VALUE not in argv


@LINUX_ONLY
@pytest.mark.asyncio
async def test_process_bwrap_starts_does_not_inherit_the_gateway_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What bwrap inherits is what the sandboxed child inherits."""
    monkeypatch.setenv(SECRET_KEY, SECRET_VALUE)
    monkeypatch.setattr(
        bubblewrap,
        "build_bwrap_argv",
        lambda _request, *, binary: [sys.executable, "-c", _PRINT_ENV],
    )
    backend = bubblewrap.BubblewrapBackend()
    monkeypatch.setattr(backend, "available", lambda: True)
    request = _request(tmp_path)

    result = await backend.run(request)

    assert result.returncode == 0, result.stderr
    child_env = json.loads(result.stdout)
    assert SECRET_KEY not in child_env
    assert set(child_env) <= _allowed(request.policy)
    assert child_env.get("PATH") == bubblewrap.os.environ.get("PATH")


def _bwrap_works() -> bool:
    binary = shutil.which("bwrap")
    if binary is None:
        return False
    probe = subprocess.run(
        [binary, "--ro-bind", "/", "/", "--unshare-pid", "true"],
        capture_output=True,
        timeout=10,
        check=False,
    )
    return probe.returncode == 0


@LINUX_ONLY
@pytest.mark.asyncio
async def test_live_bwrap_child_sees_only_allowlisted_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _bwrap_works():
        pytest.skip("bwrap missing or unable to create namespaces on this host")
    monkeypatch.setenv(SECRET_KEY, SECRET_VALUE)
    request = _request(tmp_path)

    result = await bubblewrap.BubblewrapBackend().run(request)

    assert result.returncode == 0, result.stderr
    keys = {line.split("=", 1)[0] for line in result.stdout.splitlines() if "=" in line}
    assert SECRET_KEY not in keys
    assert SECRET_VALUE not in result.stdout
    assert keys <= _allowed(request.policy)
