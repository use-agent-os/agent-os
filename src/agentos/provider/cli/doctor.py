"""Health checks for a subscription CLI: installed, version, logged in.

Used by ``agentos providers status`` and ``agentos doctor``. The login check
runs the CLI's own status command and looks at its exit code only; its output
(which may name the account) is discarded, never read or logged.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

from .process import signal_tree
from .provider import backend_for, resolve_command
from .settings import settings_for

_VERSION_CHARS = 80


@dataclass(frozen=True)
class CliDiagnosis:
    provider_id: str
    command: str
    found: bool
    path: str = ""
    version: str = ""
    # None: the check could not run (timed out, or the binary is missing).
    logged_in: bool | None = None
    login_hint: str = ""

    def to_payload(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "found": self.found,
            "path": self.path,
            "version": self.version,
            "loggedIn": self.logged_in,
            "loginHint": self.login_hint,
        }


async def _run(
    argv: list[str], *, env: dict[str, str], capture: bool, timeout_s: float
) -> tuple[int | None, str]:
    """Exit status (``None``: did not finish) and, with ``capture``, stdout."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
    except OSError:
        return None, ""
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
    except TimeoutError:
        signal_tree(proc.pid, 9)
        with contextlib.suppress(Exception):
            await proc.wait()
        return None, ""
    return proc.returncode, (stdout or b"").decode("utf-8", errors="replace")


async def diagnose_cli(
    provider_id: str,
    *,
    timeout_s: float = 15.0,
    argv_prefix: list[str] | None = None,
) -> CliDiagnosis:
    """Check the CLI behind ``provider_id``.

    ``argv_prefix`` replaces the resolved binary, as it does on
    :class:`~agentos.provider.cli.CliProvider`.
    """
    backend = backend_for(provider_id)
    settings = settings_for(provider_id)
    command = settings.command or backend.default_command
    path = resolve_command(backend, settings) if argv_prefix is None else argv_prefix[0]
    if path is None:
        return CliDiagnosis(
            provider_id=provider_id,
            command=command,
            found=False,
            login_hint=backend.login_hint,
        )
    prefix = argv_prefix or [path]
    env = backend.child_env(settings)
    (_, version_out), (status, _) = await asyncio.gather(
        _run([*prefix, "--version"], env=env, capture=True, timeout_s=timeout_s),
        _run([*prefix, *backend.auth_status_args], env=env, capture=False, timeout_s=timeout_s),
    )
    lines = version_out.strip().splitlines()
    return CliDiagnosis(
        provider_id=provider_id,
        command=command,
        found=True,
        path=path,
        version=lines[0][:_VERSION_CHARS] if lines else "",
        logged_in=None if status is None else status == 0,
        login_hint=backend.login_hint,
    )
