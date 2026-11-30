"""CLI: agentos console [--unlock] [--open] -- print (or open) the web console link.

``--unlock`` puts the operator secret the local gateway wrote at boot in the
link's *fragment* (``#unlock=...``). A fragment never leaves the browser: it
is not sent in any HTTP request, so no proxy or access log sees it. The
console reads it once, keeps it in ``sessionStorage`` for that tab and strips
it from the address bar. The secret lets the console approve setup proposals
(``gateway.agent_surface``, rule 6), so the command refuses to print it from
an agent's session, for a remote gateway, or when the file is unreadable.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, urlparse, urlunparse

import typer

from agentos.cli.output import emit_error

CONSOLE_UNLOCK_FRAGMENT = "unlock"
_DEFAULT_BASE_PATH = "/control"


def console_url(
    *,
    gateway_url: str | None = None,
    config_path: str | Path | None = None,
    secret: str | None = None,
) -> str:
    """The console URL for the gateway, with ``#unlock=<secret>`` when *secret* is given."""
    from agentos.cli.gateway_rpc import _target_gateway_url

    ws = urlparse(_target_gateway_url(gateway_url=gateway_url, config_path=config_path))
    scheme = "https" if ws.scheme == "wss" else "http"
    base = _DEFAULT_BASE_PATH
    if config_path is not None:
        from agentos.onboarding.config_store import load_config

        base = str(load_config(config_path).control_ui.base_path or _DEFAULT_BASE_PATH)
    path = "/" + base.strip("/") + "/" if base.strip("/") else "/"
    fragment = f"{CONSOLE_UNLOCK_FRAGMENT}={quote(secret, safe='')}" if secret else ""
    return urlunparse((scheme, ws.netloc, path, "", "", fragment))


def console_command(
    unlock: bool = typer.Option(
        False,
        "--unlock",
        help="Put the operator secret in the link's fragment so the console can approve "
        "setup proposals. Local gateway and your own terminal only.",
    ),
    open_browser: bool = typer.Option(
        False, "--open", help="Open the link in the default browser instead of printing it."
    ),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway URL."),
    config_path: Path | None = typer.Option(None, "--config", help="Config file."),
) -> None:
    """Print the web console link (``--unlock`` lets it approve setup proposals)."""
    secret: str | None = None
    if unlock:
        from agentos.cli.gateway_client import (
            agent_session_marker,
            gateway_base_is_local,
            read_operator_secret,
        )

        url = console_url(gateway_url=gateway_url, config_path=config_path)
        if agent_session_marker() is not None:
            emit_error("Unlocking the console is the user's: this is an agent's session.")
            raise typer.Exit(1)
        if not gateway_base_is_local(url):
            emit_error(
                "The operator secret lives on the gateway host: run this on the machine "
                "that runs the gateway, or use the desktop app."
            )
            raise typer.Exit(1)
        secret = read_operator_secret()
        if secret is None:
            emit_error(
                "No operator secret found. Start the gateway on this machine "
                "(it writes the secret at every boot) and run this again."
            )
            raise typer.Exit(1)
    link = console_url(gateway_url=gateway_url, config_path=config_path, secret=secret)
    if open_browser:
        import webbrowser

        webbrowser.open(link)
        typer.echo("Opened the console in your browser." if not unlock else "Opened (unlocked).")
        return
    typer.echo(link)
    if unlock:
        typer.secho(
            "This link carries the operator secret in its fragment: open it yourself, "
            "do not share or paste it anywhere. It stops working when the gateway restarts.",
            fg=typer.colors.YELLOW,
            err=True,
        )
