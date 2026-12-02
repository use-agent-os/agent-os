"""Checkpoints command: list, diff, restore and prune file checkpoints."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer

from agentos.checkpoints.commands import describe, render_list, render_restore, resolve_checkpoint
from agentos.checkpoints.store import (
    Checkpoint,
    CheckpointError,
    CheckpointPolicy,
    CheckpointStore,
    list_checkpoints,
    prune_all,
)
from agentos.cli.gateway_rpc import confirm_or_exit
from agentos.cli.output import print_json
from agentos.cli.ui import console, error_panel

app = typer.Typer(help="List, diff, restore and prune file checkpoints.")

_SessionOpt = Annotated[
    str | None, typer.Option("--session", "-s", help="Only checkpoints of this session key.")
]
_WorkspaceOpt = Annotated[
    Path | None, typer.Option("--workspace", "-w", help="Only checkpoints of this workspace.")
]


def _print(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


def _policy() -> CheckpointPolicy:
    """The configured policy, or the defaults when no config can be read."""
    try:
        from agentos.gateway.config import GatewayConfig

        return GatewayConfig.load(
            os.environ.get("AGENTOS_GATEWAY_CONFIG_PATH")
        ).checkpoints.policy()
    except Exception:  # noqa: BLE001 - a broken config must not hide the user's snapshots
        return CheckpointPolicy()


def _rows(session: str | None, workspace: Path | None) -> list[tuple[CheckpointStore, Checkpoint]]:
    return list_checkpoints(session=session, root=workspace, policy=_policy())


def _fail(exc: Exception) -> typer.Exit:
    console.print(error_panel(str(exc)))
    return typer.Exit(1)


@app.command("list")
def list_cmd(
    session: _SessionOpt = None,
    workspace: _WorkspaceOpt = None,
    json_output: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """List checkpoints, newest first. Numbers match `diff` and `restore`."""
    rows = _rows(session, workspace)
    if json_output:
        print_json([{**cp.to_payload(), "number": i} for i, (_, cp) in enumerate(rows, 1)])
        return
    _print(render_list(rows, with_root=True))


@app.command("diff")
def diff_cmd(
    target: Annotated[str, typer.Argument(help="Checkpoint number or id from `list`.")],
    path: Annotated[str | None, typer.Argument(help="Limit the diff to this path.")] = None,
    session: _SessionOpt = None,
    workspace: _WorkspaceOpt = None,
) -> None:
    """Show what changed in the workspace since a checkpoint."""
    try:
        store, checkpoint = resolve_checkpoint(target, _rows(session, workspace))
        text = store.diff(checkpoint, path)
    except CheckpointError as exc:
        raise _fail(exc) from exc
    _print(text.strip() or "No changes since this checkpoint.")


@app.command("restore")
def restore_cmd(
    target: Annotated[str, typer.Argument(help="Checkpoint number or id from `list`.")],
    path: Annotated[str | None, typer.Argument(help="Restore only this file or directory.")] = None,
    session: _SessionOpt = None,
    workspace: _WorkspaceOpt = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")] = False,
) -> None:
    """Restore the workspace (or one path) to a checkpoint; the current state is saved first."""
    try:
        store, checkpoint = resolve_checkpoint(target, _rows(session, workspace))
        if not yes:
            _print(f"Restore {describe(checkpoint)}")
            _print(f"in {store.root}")
            stat = store.diff(checkpoint, path, max_chars=2_000, stat_only=True).strip()
            _print(stat or "(workspace already matches)")
            confirm_or_exit("Restore these files?", yes=False)
        _print(render_restore(store.restore(checkpoint, path)))
    except CheckpointError as exc:
        raise _fail(exc) from exc


@app.command("prune")
def prune_cmd() -> None:
    """Drop checkpoints past `[checkpoints] retention_days` / `max_per_workspace`."""
    removed = prune_all(_policy())
    console.print(f"Pruned {removed} checkpoint(s).")
