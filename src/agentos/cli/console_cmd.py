"""CLI: agentos console [--unlock] [--open] -- print (or open) the web console link.

``--unlock`` asks the running gateway, over this CLI's operator-proved connection, for a
**single-use unlock nonce** (about two minutes) and puts only that in the link's fragment
(``#unlock=<nonce>``). The operator file secret is never in a URL, argv or history. The console
redeems the nonce over its own WebSocket and gets a per-tab session proof from the gateway
(``gateway.rpc_operator``). The link stays in the browser's history and, with ``--open``, in
the browser's argv: both are dead once the nonce is spent or expired. The command refuses to
mint one from an agent's session, for a remote gateway, or when the gateway is not reachable
as the operator.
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
    """The console URL for the gateway, with ``#unlock=<nonce>`` when *nonce* is given."""
    from agentos.cli.gateway_rpc import _target_gateway_url

    ws = urlparse(_target_gateway_url(gateway_url=gateway_url, config_path=config_path))
    scheme = "https" if ws.scheme == "wss" else "http"
    base = _DEFAULT_BASE_PATH
    if config_path is not None:
        from agentos.onboarding.config_store import load_config

        base = str(load_config(config_path).control_ui.base_path or _DEFAULT_BASE_PATH)
    path = "/" + base.strip("/") + "/" if base.strip("/") else "/"
    fragment = f"{CONSOLE_UNLOCK_FRAGMENT}={quote(nonce, safe='')}" if nonce else ""
    return urlunparse((scheme, ws.netloc, path, "", "", fragment))


def _mint_nonce(
    gateway_url: str | None, config_path: str | Path | None
) -> tuple[str, int]:
    """Ask the gateway for a single-use unlock nonce, or exit with a reason."""
    from agentos.cli.gateway_client import agent_session_marker, gateway_base_is_local
    from agentos.cli.gateway_rpc import run_gateway_sync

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

    async def _call(client: Any) -> Any:
        return await client.call("operator.unlock.mint", {})

    payload = run_gateway_sync(_call, gateway_url=gateway_url, config_path=config_path)
    nonce = payload.get("nonce") if isinstance(payload, dict) else None
    if not isinstance(nonce, str) or not nonce:
        emit_error("The gateway did not issue an unlock link.")
        raise typer.Exit(1)
    return nonce, int(payload.get("expiresInMs") or 0) // 1000


def console_command(
    unlock: bool = typer.Option(
        False,
        "--unlock",
        help="Print a single-use link (about two minutes) that lets the console approve "
        "setup proposals. Local gateway and your own terminal only.",
    ),
    open_browser: bool = typer.Option(
        False, "--open", help="Open the link in the default browser instead of printing it."
    ),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway URL."),
    config_path: Path | None = typer.Option(None, "--config", help="Config file."),
) -> None:
    """Print the web console link (``--unlock`` lets it approve setup proposals)."""
    nonce: str | None = None
    ttl_s = 0
    if unlock:
        nonce, ttl_s = _mint_nonce(gateway_url, config_path)
    link = console_url(gateway_url=gateway_url, config_path=config_path, nonce=nonce)
    if open_browser:
        import webbrowser

        webbrowser.open(link)
        typer.echo("Opened the console in your browser." if not unlock else "Opened (unlocking).")
    else:
        typer.echo(link)
    if unlock:
        typer.secho(
            f"Single-use link, valid {ttl_s} seconds: open it in your own browser, do not "
            "share it. It is dead once used or expired, so its history entry (and the "
            "browser's command line) is harmless. Or paste the operator secret in the "
            "console's Unlock approvals instead.",
            fg=typer.colors.YELLOW,
            err=True,
        )
