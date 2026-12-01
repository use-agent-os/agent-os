"""CLI: agentos console [--unlock | --lock-all] [--open] -- print (or open) the web console link.

``--unlock`` asks the running gateway, over this CLI's operator-proved connection, for a
**single-use unlock nonce** (about two minutes) and puts only that in the link's fragment
(``#unlock=<nonce>``). The operator file secret is never in a URL, argv or history. The console
redeems the nonce over its own WebSocket and gets a per-tab session proof from the gateway
(``gateway.rpc_operator``). The nonce travels only through this command's terminal output,
which the user copies into their own browser: ``--unlock`` never opens a browser (its argv
would hand the nonce to any process that can read ``/proc/*/cmdline``) and refuses ``--open``.
The link stays in the browser's history, dead once the nonce is spent or expired. The command
refuses to mint one from an agent's session, for a remote gateway, or when the gateway is not
reachable as the operator.

``--lock-all`` revokes every console session proof (``operator.session.revoke_all``) under the
same operator-only conditions. When no gateway answers on this machine it deletes the stored
proof rows itself, so a remembered browser stays locked after the next start.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse, urlunparse

import typer

from agentos.cli.output import emit_error

CONSOLE_UNLOCK_FRAGMENT = "unlock"
_DEFAULT_BASE_PATH = "/control"


def console_url(
    *,
    gateway_url: str | None = None,
    config_path: str | Path | None = None,
    nonce: str | None = None,
) -> str:
    """The console URL for the gateway; with *nonce*, the Inbox with ``#unlock=<nonce>``."""
    from agentos.cli.gateway_rpc import _target_gateway_url

    ws = urlparse(_target_gateway_url(gateway_url=gateway_url, config_path=config_path))
    scheme = "https" if ws.scheme == "wss" else "http"
    base = _DEFAULT_BASE_PATH
    if config_path is not None:
        from agentos.onboarding.config_store import load_config

        base = str(load_config(config_path).control_ui.base_path or _DEFAULT_BASE_PATH)
    path = "/" + base.strip("/") + "/" if base.strip("/") else "/"
    if nonce:
        # The Inbox is where setup requests wait, and unlike the console root it does not
        # redirect, which would drop the fragment before the console could redeem it.
        path += "inbox"
    fragment = f"{CONSOLE_UNLOCK_FRAGMENT}={quote(nonce, safe='')}" if nonce else ""
    return urlunparse((scheme, ws.netloc, path, "", "", fragment))


def _require_local_operator(gateway_url: str | None, config_path: str | Path | None) -> None:
    """Exit unless this is the operator's own terminal on the gateway's machine."""
    from agentos.cli.gateway_client import agent_session_marker, gateway_base_is_local

    url = console_url(gateway_url=gateway_url, config_path=config_path)
    if agent_session_marker() is not None:
        emit_error("Unlocking the console is the user's: this is an agent's session.")
        raise typer.Exit(1)
    if not gateway_base_is_local(url):
        emit_error(
            "The operator proof lives on the gateway host: run this on the machine "
            "that runs the gateway, or use the desktop app."
        )
        raise typer.Exit(1)


def _mint_nonce(gateway_url: str | None, config_path: str | Path | None) -> tuple[str, int]:
    """Ask the gateway for a single-use unlock nonce, or exit with a reason."""
    from agentos.cli.gateway_rpc import run_gateway_sync

    _require_local_operator(gateway_url, config_path)

    async def _call(client: Any) -> Any:
        return await client.call("operator.unlock.mint", {})

    payload = run_gateway_sync(_call, gateway_url=gateway_url, config_path=config_path)
    nonce = payload.get("nonce") if isinstance(payload, dict) else None
    if not isinstance(nonce, str) or not nonce:
        emit_error("The gateway did not issue an unlock link.")
        raise typer.Exit(1)
    return nonce, int(payload.get("expiresInMs") or 0) // 1000


def _gateway_listening(gateway_url: str | None, config_path: str | Path | None) -> bool:
    """Whether something accepts connections at the gateway's address (a plain TCP probe)."""
    import socket

    from agentos.cli.gateway_rpc import _target_gateway_url

    parsed = urlparse(_target_gateway_url(gateway_url=gateway_url, config_path=config_path))
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme in {"wss", "https"} else 80)
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def _lock_all_offline(config_path: str | Path | None) -> int:
    """Delete every stored console proof from ``sessions.db`` (the gateway is not running)."""
    import sqlite3
    from contextlib import closing

    from agentos.onboarding.config_store import load_config
    from agentos.paths import default_agentos_home

    state_dir = load_config(config_path).state_dir
    db = Path(state_dir) if state_dir else default_agentos_home() / "state"
    db = db / "sessions.db"
    if not db.exists():
        return 0
    with closing(sqlite3.connect(db)) as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'operator_proofs'"
        ).fetchone()
        if exists is None:
            return 0
        removed = conn.execute("DELETE FROM operator_proofs").rowcount
        conn.commit()
        return removed


def _lock_all(gateway_url: str | None, config_path: str | Path | None) -> None:
    """Revoke every console session proof and unspent nonce."""
    from agentos.cli.gateway_rpc import run_gateway_sync

    _require_local_operator(gateway_url, config_path)
    if not _gateway_listening(gateway_url, config_path):
        removed = _lock_all_offline(config_path)
        typer.echo(
            f"The gateway is not running: removed {removed} remembered console session(s) "
            "from its database."
        )
        return

    async def _call(client: Any) -> Any:
        return await client.call("operator.session.revoke_all", {})

    payload = run_gateway_sync(_call, gateway_url=gateway_url, config_path=config_path)
    revoked = payload.get("revoked") if isinstance(payload, dict) else None
    if not isinstance(revoked, int):
        emit_error("The gateway did not confirm the lock.")
        raise typer.Exit(1)
    typer.echo(f"Locked every console session ({revoked} revoked).")


def console_command(
    unlock: bool = typer.Option(
        False,
        "--unlock",
        help="Print a single-use link (about two minutes) that lets the console approve "
        "setup proposals. Local gateway and your own terminal only.",
    ),
    lock_all: bool = typer.Option(
        False,
        "--lock-all",
        help="Revoke every console session proof: all unlocked tabs lock again.",
    ),
    open_browser: bool = typer.Option(
        False,
        "--open",
        help="Open the plain console link in the default browser (not with --unlock).",
    ),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway URL."),
    config_path: Path | None = typer.Option(None, "--config", help="Config file."),
) -> None:
    """Print the web console link (``--unlock`` lets it approve setup proposals)."""
    if unlock and open_browser:
        emit_error(
            "--unlock cannot be combined with --open: a browser's command line would expose "
            "the unlock nonce to other processes. Run `agentos console --unlock` and copy "
            "the printed link into your browser."
        )
        raise typer.Exit(2)
    if unlock and lock_all:
        emit_error("--unlock and --lock-all cannot be combined.")
        raise typer.Exit(2)
    if lock_all:
        _lock_all(gateway_url, config_path)
        return
    nonce: str | None = None
    ttl_s = 0
    if unlock:
        nonce, ttl_s = _mint_nonce(gateway_url, config_path)
    link = console_url(gateway_url=gateway_url, config_path=config_path, nonce=nonce)
    if open_browser:
        import webbrowser

        webbrowser.open(link)
        typer.echo("Opened the console in your browser.")
    else:
        typer.echo(link)
    if unlock:
        typer.secho(
            f"Single-use link, valid {ttl_s} seconds: copy it into your own browser, do not "
            "share it. It is dead once used or expired, so its history entry is harmless. "
            "Or paste the operator secret in the "
            "console's Unlock approvals instead.",
            fg=typer.colors.YELLOW,
            err=True,
        )
