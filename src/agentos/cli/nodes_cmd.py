"""Operator commands for the gateway's node inventory, decisions and commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from agentos.cli.gateway_rpc import confirm_or_exit, run_gateway_sync
from agentos.cli.output import emit_error, print_json, print_text

app = typer.Typer(help="Inspect connected nodes, manage their approvals and run their commands.")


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


def _call(ctx: typer.Context, method: str, **params: Any) -> Any:
    async def action(client: Any) -> Any:
        return await client.call(method, params)

    result = run_gateway_sync(action, **ctx.obj)
    if ctx.obj["json_output"]:
        print_json(result)
    else:
        print_text(json.dumps(result, indent=2))
    return result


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


@app.command()
def invoke(
    ctx: typer.Context,
    node_id: str,
    command: str,
    params: str | None = typer.Option(None, "--params", help="Command params as a JSON object."),
    timeout: float | None = typer.Option(
        None, "--timeout", help="Seconds to wait for the node's answer (default 30, at most 120)."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip confirmation for a dangerous command."
    ),
) -> None:
    """Run a declared, approved and allowed command on a connected node."""
    from agentos.gateway.node_approvals import is_dangerous

    json_output = ctx.obj["json_output"]
    body: dict[str, Any] = {"id": node_id, "command": command}
    if params is not None:
        try:
            body["params"] = json.loads(params)
        except ValueError:
            body["params"] = None
        if not isinstance(body["params"], dict):
            emit_error("--params must be a JSON object.", json_output=json_output)
            raise typer.Exit(2)
    if timeout is not None:
        if not 0 < timeout <= 120:
            emit_error("--timeout must be more than 0 and at most 120.", json_output=json_output)
            raise typer.Exit(2)
        body["timeoutMs"] = max(1, round(timeout * 1000))
    if is_dangerous(command):
        details = ""
        if command.lower() == "system.run":
            details = f" with params {json.dumps(body.get('params', {}))}"
        confirm_or_exit(
            f"Run the dangerous command {command} on node {node_id}{details}?",
            yes=yes,
            json_output=json_output,
        )
    # The node's answer is printed either way; a failure it reported exits 1.
    if _call(ctx, "node.invoke", **body).get("ok") is not True:
        raise typer.Exit(1)
