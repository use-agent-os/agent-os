"""Shared gateway RPC helpers for CLI commands."""

from __future__ import annotations

import asyncio
import os
import re
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import typer

from agentos.cli.output import emit_error
from agentos.cli.url_utils import normalize_gateway_url


def default_gateway_url() -> str:
    """Return the configured gateway WebSocket URL."""

    if gateway_url := os.environ.get("AGENTOS_GATEWAY_URL"):
        return normalize_gateway_url(gateway_url)
    if config_path := os.environ.get("AGENTOS_GATEWAY_CONFIG_PATH"):
        return gateway_url_from_config(config_path)
    # The config the gateway itself would load (``./agentos.toml``, else
    # ``~/.agentos/config.toml``), as the token below is read from: a ``port``
    # set there is where the gateway listens, so the CLI dials it too. Only the
    # port: a config found in the current directory must not choose the host
    # your token is sent to, so the host stays loopback.
    from agentos.onboarding.config_store import resolve_config_path

    implicit, _source = resolve_config_path(None)
    if implicit.is_file():
        try:
            return _loopback_gateway_url_from_config(implicit)
        except Exception:  # noqa: BLE001 - an unreadable config keeps the default
            pass
    return normalize_gateway_url("ws://localhost:18791/ws")


def _loopback_gateway_url_from_config(config_path: str | Path) -> str:
    """The config's ``port`` on this machine, whatever ``host`` it names."""

    from agentos.gateway.access import is_loopback_bind
    from agentos.onboarding.config_store import load_config

    config = load_config(config_path)
    host = _client_host(str(config.host or "127.0.0.1"))
    if not is_loopback_bind(host):
        host = "localhost"
    return normalize_gateway_url(f"ws://{_format_url_host(host)}:{int(config.port)}/ws")


def _client_host(host: str) -> str:
    if host == "0.0.0.0":
        return "127.0.0.1"
    if host == "::":
        return "::1"
    return host


def _format_url_host(host: str) -> str:
    if ":" in host and not (host.startswith("[") and host.endswith("]")):
        return f"[{host}]"
    return host


def gateway_url_from_config(config_path: str | Path) -> str:
    """Return the WebSocket URL implied by an AgentOS config file."""

    from agentos.onboarding.config_store import load_config

    config = load_config(config_path)
    host = _format_url_host(_client_host(str(config.host or "127.0.0.1")))
    return normalize_gateway_url(f"ws://{host}:{int(config.port)}/ws")


def _target_gateway_url(
    *,
    gateway_url: str | None,
    config_path: str | Path | None,
) -> str:
    if gateway_url is not None:
        return normalize_gateway_url(gateway_url)
    if config_path is not None:
        return gateway_url_from_config(config_path)
    return default_gateway_url()


def default_gateway_token(config_path: str | Path | None = None) -> str | None:
    """Resolve the auth token used to connect to the gateway.

    Resolution order (matches the gateway's own config-loading
    precedence, so a single ``agentos.toml`` works for both ends):

      1. ``AGENTOS_GATEWAY_TOKEN`` env var (explicit override)
      2. ``GatewayConfig.auth.token`` (from the explicit CLI config path,
         ``AGENTOS_GATEWAY_CONFIG_PATH`` env var,
         ``./agentos.toml``, or ``~/.agentos/config.toml``)
      3. ``None`` — the connect handshake omits ``auth`` and only
         works against ``[auth] mode = "none"`` deployments.

    Returns ``None`` instead of raising on any load failure so the
    CLI still tries to connect (UNAUTHORIZED is more informative than
    a config-loader crash).
    """
    env = os.environ.get("AGENTOS_GATEWAY_TOKEN", "").strip()
    if env:
        return env
    try:
        from agentos.gateway.config import GatewayConfig

        effective_config_path = (
            str(config_path)
            if config_path is not None
            else os.environ.get("AGENTOS_GATEWAY_CONFIG_PATH", "").strip()
        )
        cfg = GatewayConfig.load(effective_config_path or None)
        token = getattr(getattr(cfg, "auth", None), "token", None)
        if isinstance(token, str) and token.strip():
            return token.strip()
    except Exception:  # noqa: BLE001 — config-loader robustness
        pass
    return None


def rpc_error_exit_code(code: str | None) -> int:
    """Map gateway error codes to the CLI exit-code convention."""

    normalized = (code or "").upper()
    if normalized in {"INVALID_REQUEST", "NOT_FOUND", "METHOD_NOT_FOUND"}:
        return 2
    if normalized in {"CONFLICT", "STATE_CONFLICT", "LIFECYCLE_CONFLICT"}:
        return 3
    return 1


def _apply_version_skew_policy(client: Any, *, json_output: bool) -> None:
    """Warn (gateway older) or refuse (gateway newer) on CLI/gateway skew.

    Runs once per invocation off the version reported in the connect
    handshake. A gateway-newer refusal exits non-zero with remediation; the
    ``AGENTOS_ALLOW_VERSION_SKEW=1`` escape hatch is honoured inside the policy.
    """

    from agentos import __version__
    from agentos.cli.version_skew import SkewReporter, VersionSkewError

    gateway_version = getattr(client, "server_version", None)
    try:
        SkewReporter().check(cli_version=__version__, gateway_version=gateway_version)
    except VersionSkewError as exc:
        emit_error(str(exc), json_output=json_output, code="VERSION_SKEW")
        raise typer.Exit(3) from exc


def _maybe_emit_update_notice(*, config_path: str | Path | None) -> None:
    """Best-effort passive update notice; never affects command outcome."""

    try:
        from agentos import __version__
        from agentos.cli.update_notice import maybe_emit_update_notice
        from agentos.gateway.config import GatewayConfig

        try:
            config = GatewayConfig.load(
                str(config_path)
                if config_path is not None
                else os.environ.get("AGENTOS_GATEWAY_CONFIG_PATH") or None
            )
        except Exception:  # noqa: BLE001 - config-loader robustness; notice is optional
            config = None
        maybe_emit_update_notice(current_version=__version__, config=config)
    except Exception:  # noqa: BLE001 - a courtesy line must never break a command
        pass


async def run_gateway_call(
    action: Callable[[Any], Awaitable[Any]],
    *,
    gateway_url: str | None = None,
    config_path: str | Path | None = None,
    pairing_code: str | None = None,
    json_output: bool = False,
) -> Any:
    """Connect to the gateway, run ``action(client)``, and close cleanly."""

    from agentos.cli import gateway_client as gateway_client_module

    client = gateway_client_module.GatewayClient()
    try:
        target_url = _target_gateway_url(gateway_url=gateway_url, config_path=config_path)
        token = default_gateway_token(config_path)
        if pairing_code and not token:
            token = "pair:" + pairing_code
        await client.connect(target_url, token=token)
        _apply_version_skew_policy(client, json_output=json_output)
        result = await action(client)
        _maybe_emit_update_notice(config_path=config_path)
        return result
    except SystemExit as exc:
        message = str(exc)
        emit_error(message, json_output=json_output, code="GATEWAY_UNAVAILABLE")
        raise typer.Exit(1) from exc
    except gateway_client_module.GatewayRPCError as exc:
        emit_error(
            exc.message,
            json_output=json_output,
            code=exc.code,
            details=exc.data,
        )
        raise typer.Exit(rpc_error_exit_code(exc.code)) from exc
    except (ConnectionError, OSError) as exc:
        emit_error(str(exc), json_output=json_output, code="GATEWAY_UNAVAILABLE")
        raise typer.Exit(1) from exc
    finally:
        await client.close()


def run_gateway_sync(
    action: Callable[[Any], Awaitable[Any]],
    *,
    gateway_url: str | None = None,
    config_path: str | Path | None = None,
    pairing_code: str | None = None,
    json_output: bool = False,
) -> Any:
    """Synchronous Typer-friendly wrapper around :func:`run_gateway_call`."""

    return asyncio.run(
        run_gateway_call(
            action,
            pairing_code=pairing_code,
            gateway_url=gateway_url,
            config_path=config_path,
            json_output=json_output,
        )
    )


def _stdin_isatty() -> bool:
    """Whether someone can answer a prompt (a function so tests can replace it).

    A terminal, or the pty Git Bash / MSYS2 / Cygwin terminals (mintty) give a
    native Windows program: a named pipe that ``isatty()`` reads as no terminal.
    """
    try:
        if sys.stdin.isatty():
            return True
    except (AttributeError, ValueError):
        return False
    return sys.platform == "win32" and _is_mintty_pty(_stdin_pipe_name())


#: The pipe name an MSYS2 / Cygwin pty gives the program at its end, e.g.
#: ``\msys-1888ae32e00d56aa-pty0-from-master`` (Git for Windows' Git Bash).
_MINTTY_PTY = re.compile(r"^\\(?:cygwin|msys)-[0-9a-f]+-pty\d+-from-master$")


def _is_mintty_pty(pipe_name: str | None) -> bool:
    return bool(pipe_name) and _MINTTY_PTY.match(pipe_name or "") is not None


def _stdin_pipe_name() -> str | None:  # pragma: no cover - Windows only
    """The name of the pipe stdin is, on Windows; ``None`` when it is none."""
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        handle = msvcrt.get_osfhandle(sys.stdin.fileno())  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        file_type_pipe = 3
        if kernel32.GetFileType(wintypes.HANDLE(handle)) != file_type_pipe:
            return None

        class _FileNameInfo(ctypes.Structure):
            _fields_ = [  # noqa: RUF012 - ctypes layout
                ("FileNameLength", wintypes.DWORD),
                ("FileName", wintypes.WCHAR * 512),
            ]

        info = _FileNameInfo()
        file_name_info = 2  # FILE_INFO_BY_HANDLE_CLASS.FileNameInfo
        if not kernel32.GetFileInformationByHandleEx(
            wintypes.HANDLE(handle), file_name_info, ctypes.byref(info), ctypes.sizeof(info)
        ):
            return None
        return str(info.FileName[: info.FileNameLength // 2])
    except Exception:  # noqa: BLE001 - unknown: not a terminal
        return None


def confirm_or_exit(
    prompt: str, *, yes: bool, json_output: bool = False, flag: str = "--yes"
) -> None:
    """Require confirmation unless *flag* (``--yes``) was passed.

    The one rule for every confirmation prompt of the CLI. Without the flag
    the question is only asked on a terminal. With ``--json``, or with stdin
    not a terminal (a pipe: ``echo y |`` does not answer it), it exits 2 at
    once and names the flag.
    """

    if yes:
        return
    if json_output:
        emit_error(
            f"confirmation required; rerun with {flag} to execute",
            json_output=True,
            code="CONFIRMATION_REQUIRED",
        )
        raise typer.Exit(2)
    if not _stdin_isatty():
        # Nobody can answer: a prompt here waits forever on an open pipe.
        emit_error(
            "confirmation required, but stdin is not a terminal; "
            f"rerun with {flag} to execute without the prompt",
            code="CONFIRMATION_REQUIRED",
        )
        raise typer.Exit(2)
    typer.confirm(prompt, abort=True)
