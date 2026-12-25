"""Operator commands for the gateway's node inventory and decisions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from agentos.cli.gateway_rpc import confirm_or_exit, run_gateway_sync
from agentos.cli.output import emit_error, print_json, print_text

app = typer.Typer(help="Inspect connected nodes and manage their command approvals.")


@app.callback()
def options(
    ctx: typer.Context,
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway WebSocket URL."),
    config_path: Path | None = typer.Option(None, "--config", help="Gateway config file."),
    json_output: bool = typer.Option(False, "--json", help="Print compact JSON for scripts."),
) -> None:
    from agentos.cli.gateway_client import agent_session_marker

    if agent_session_marker() is not None:
        emit_error("Only the operator can manage nodes.", json_output=json_output)
        raise typer.Exit(1)
    ctx.obj = dict(gateway_url=gateway_url, config_path=config_path, json_output=json_output)


def _call(ctx: typer.Context, method: str, **params: Any) -> None:
    async def action(client: Any) -> Any:
        return await client.call(method, params)

    result = run_gateway_sync(action, **ctx.obj)
    if ctx.obj["json_output"]:
        print_json(result)
    else:
        print_text(json.dumps(result, indent=2))


@app.command("list")
def list_nodes(ctx: typer.Context) -> None:
    """List live connection IDs, declarations and approval states."""
    _call(ctx, "node.list")


@app.command()
def describe(ctx: typer.Context, node_id: str) -> None:
    """Inspect a connected node before deciding which commands to approve."""
    _call(ctx, "node.describe", id=node_id)


@app.command()
def approvals(ctx: typer.Context) -> None:
    """List decisions by device ID, including offline nodes."""
    _call(ctx, "node.pair.list")


@app.command()
def approve(
    ctx: typer.Context,
    node_id: str,
    dangerous: list[str] = typer.Option(
        [], "--dangerous", help="Also approve this exact dangerous command. Repeat for each."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Replace the decision with this node's declaration, excluding unnamed dangerous commands."""
    confirm_or_exit(
        "Approve the current declaration and replace the previous decision?",
        yes=yes,
        json_output=ctx.obj["json_output"],
    )
    _call(ctx, "node.pair.approve", id=node_id, dangerous=dangerous)


@app.command()
def reject(ctx: typer.Context, node_id: str) -> None:
    """Reject a connected node and clear its approved commands."""
    _call(ctx, "node.pair.reject", id=node_id)


@app.command()
def remove(ctx: typer.Context, device_id: str) -> None:
    """Forget a decision by paired device ID, even while the node is offline."""
    _call(ctx, "node.pair.remove", deviceId=device_id)
