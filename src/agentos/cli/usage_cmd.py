"""``agentos usage``: subscription quota windows of the Claude Code and Codex CLIs."""

from __future__ import annotations

import math
import time
from datetime import datetime
from typing import Any, cast

import typer
from rich.table import Table

from agentos.cli.gateway_rpc import run_gateway_sync
from agentos.cli.output import print_json
from agentos.cli.ui import ACCENT_HEADER, console

app = typer.Typer(help="Show subscription quota windows (Claude Code, Codex).")


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _when(epoch: Any, now: float) -> str:
    value = _finite(epoch)
    if value is None:
        return "-"
    try:
        stamp = datetime.fromtimestamp(value).strftime("%a %H:%M")
    except (OverflowError, OSError, ValueError):
        return "-"
    delta = value - now
    if delta <= 0:
        return f"{stamp} (passed)"
    hours, rest = divmod(int(delta), 3600)
    return f"{stamp} (in {hours}h{rest // 60:02d}m)"


def _ago(epoch: Any, now: float) -> str:
    value = _finite(epoch)
    if value is None:
        return "-"
    minutes = max(0, int(now - value) // 60)
    return f"{minutes}m ago" if minutes < 120 else f"{minutes // 60}h ago"


@app.command("quota")
def quota(
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Show the 5-hour and weekly windows: % used, reset time, source and age.

    Read from what the CLIs reported in runs the gateway performed (harness
    turns and the claude_cli / codex_cli providers); nothing is fetched.
    """

    async def _run(client: Any) -> dict[str, Any]:
        return cast(dict[str, Any], await client.usage_quota())

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return
    now = float(payload.get("now") or time.time())
    table = Table(header_style=ACCENT_HEADER)
    for column in ("Harness", "Account", "Window", "Used", "Resets", "Observed", "Source"):
        table.add_column(column)
    rows = 0
    for harness in payload.get("harnesses") or []:
        for account in harness.get("accounts") or []:
            for window in account.get("windows") or []:
                pct = _finite(window.get("used_pct"))
                used = "-" if pct is None else f"{min(max(pct, 0.0), 100.0):.0f}%"
                if window.get("stale"):
                    used += " (stale)"
                table.add_row(
                    str(harness.get("harness")),
                    str(account.get("account")),
                    str(window.get("window")),
                    used,
                    _when(window.get("resets_at"), now),
                    _ago(window.get("observed_at"), now),
                    str(window.get("source") or ""),
                )
                rows += 1
    if rows:
        console.print(table)
    else:
        console.print(
            "No quota readings yet: they are recorded when a Claude Code or Codex run reports them."
        )
    defer = int(payload.get("deferPct") or 0)
    console.print(
        f"Scheduled runs wait for a window's reset at {defer}% used ([usage] quota_defer_pct)."
        if defer
        else "Scheduled runs never wait for a quota window ([usage] quota_defer_pct = 0)."
    )
