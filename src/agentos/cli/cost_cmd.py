"""Usage/cost CLI commands."""

from __future__ import annotations

import csv
import io
import json
import os
from collections import defaultdict
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import typer
from rich.table import Table

from agentos.cli.gateway_rpc import run_gateway_sync
from agentos.cli.output import print_json, print_text
from agentos.cli.ui import ACCENT_HEADER, console
from agentos.observability.decision_log import _default_log_dir
from agentos.observability.savings_pdf import render_savings_pdf
from agentos.observability.savings_report import SavingsReport, build_savings_report

app = typer.Typer(help="Inspect usage and estimated cost.")


@app.callback(invoke_without_command=True)
def cost(
    ctx: typer.Context,
    by_model: bool = typer.Option(False, "--by-model", help="Group aggregate rows by model"),
    by_agent: bool = typer.Option(
        False, "--by-agent", help="Sum the date range by agent (default: the last 7 days)"
    ),
    daily: bool = typer.Option(
        False, "--daily", help="Sum the date range by day (default: the last 7 days)"
    ),
    time_zone: str = typer.Option(
        None,
        "--tz",
        help="With --daily or --by-agent: where a day starts, as an IANA name or a UTC "
        "offset like +07:00 (default: this machine's time zone)",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    csv_output: bool = typer.Option(False, "--csv", help="Emit machine-readable CSV"),
    start_date: str = typer.Option(None, "--start-date", help="Filter by start date (YYYY-MM-DD)"),
    end_date: str = typer.Option(None, "--end-date", help="Filter by end date (YYYY-MM-DD)"),
    agent_id: str = typer.Option(None, "--agent-id", help="Filter by agent ID"),
    channel_type: str = typer.Option(None, "--channel-type", help="Filter by channel type"),
    tool_name: str = typer.Option(None, "--tool-name", help="Filter by tool name"),
    skill: str = typer.Option(None, "--skill", help="Filter by skill name"),
    limit: int = typer.Option(
        None,
        "--limit",
        help="Max breakdown rows to show, most recent first (default 500, max 5000)",
    ),
    export_path: str = typer.Option(None, "--export", help="Path to export results (JSON/CSV)"),
) -> None:
    """Show aggregate usage/cost from the running gateway."""

    # The group is invoke_without_command, so this callback also runs ahead of
    # every subcommand. Subcommands own their own output (and `savings` reads
    # the local decision log, with no gateway to talk to).
    if ctx.invoked_subcommand is not None:
        return

    if by_model + by_agent + daily > 1:
        raise typer.BadParameter("use one of --by-model, --by-agent and --daily")
    if by_agent or daily:
        # ``usage.daily`` sums the whole range and takes no filter: refuse one
        # rather than print unfiltered figures under it.
        unsupported = {
            "--agent-id": agent_id,
            "--channel-type": channel_type,
            "--tool-name": tool_name,
            "--skill": skill,
            "--limit": limit,
        }
        given = [name for name, value in unsupported.items() if value is not None]
        if given:
            raise typer.BadParameter(
                f"{', '.join(given)} cannot be combined with --daily or --by-agent"
            )
        _range_report(
            by_agent=by_agent,
            start_date=start_date,
            end_date=end_date,
            time_zone=time_zone,
            json_output=json_output,
            csv_output=csv_output,
            export_path=export_path,
        )
        return
    if time_zone is not None:
        raise typer.BadParameter("--tz needs --daily or --by-agent")

    params: dict[str, Any] = {}
    if start_date:
        params["startDate"] = start_date
    if end_date:
        params["endDate"] = end_date
    if agent_id:
        params["agentId"] = agent_id
    if channel_type:
        params["channelType"] = channel_type
    if tool_name:
        params["toolName"] = tool_name
    if skill:
        params["skill"] = skill
    if limit is not None:
        params["limit"] = limit

    async def _run(client) -> dict[Any, Any]:
        return cast(dict[Any, Any], await client.usage_cost(params))

    payload = run_gateway_sync(_run, json_output=(json_output or csv_output or bool(export_path)))

    rows = payload.get("breakdown", [])
    truncated = bool(payload.get("truncated"))
    # An older gateway does not send ``missedCalls``.
    missed = bool(payload.get("missedCalls"))
    missed_note = _MISSED_COST_LINE if missed else None

    if by_model:
        _by_model_report(
            payload, json_output=json_output, csv_output=csv_output, export_path=export_path
        )
        return

    if export_path:
        path = Path(export_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        is_csv = csv_output or path.suffix.lower() == ".csv"
        if is_csv:
            f = io.StringIO()
            writer = csv.writer(f)
            writer.writerow(
                [
                    "Session",
                    "Model",
                    "Provider",
                    "Agent",
                    "Channel",
                    "Tool",
                    "Skill",
                    "Input",
                    "Output",
                    "Cost",
                    "CreatedAt",
                ]
            )
            for row in rows:
                writer.writerow(
                    [
                        row.get("session") or row.get("sessionKey") or "",
                        row.get("model") or "",
                        row.get("provider") or "",
                        row.get("agent_id") or row.get("agentId") or "",
                        row.get("channel")
                        or row.get("channel_type")
                        or row.get("channelType")
                        or "",
                        row.get("tool_name") or row.get("toolName") or "",
                        row.get("skill") or "",
                        int(row.get("input_tokens") or row.get("inputTokens") or 0),
                        int(row.get("output_tokens") or row.get("outputTokens") or 0),
                        float(row.get("cost_usd") or row.get("costUsd") or 0.0),
                        int(row.get("created_at") or row.get("createdAt") or 0),
                    ]
                )
            path.write_text(f.getvalue(), encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        console.print(f"Exported usage data to {export_path}")
        if truncated:
            typer.echo(_truncated_line(len(rows)), err=True)
        if is_csv and missed_note:
            typer.echo(missed_note, err=True)
        return

    if csv_output:
        f = io.StringIO()
        writer = csv.writer(f)
        writer.writerow(
            [
                "Session",
                "Model",
                "Provider",
                "Agent",
                "Channel",
                "Tool",
                "Skill",
                "Input",
                "Output",
                "Cost",
                "CreatedAt",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row.get("session") or row.get("sessionKey") or "",
                    row.get("model") or "",
                    row.get("provider") or "",
                    row.get("agent_id") or row.get("agentId") or "",
                    row.get("channel") or row.get("channel_type") or row.get("channelType") or "",
                    row.get("tool_name") or row.get("toolName") or "",
                    row.get("skill") or "",
                    int(row.get("input_tokens") or row.get("inputTokens") or 0),
                    int(row.get("output_tokens") or row.get("outputTokens") or 0),
                    float(row.get("cost_usd") or row.get("costUsd") or 0.0),
                    int(row.get("created_at") or row.get("createdAt") or 0),
                ]
            )
        print_text(f.getvalue().strip())
        if truncated:
            typer.echo(_truncated_line(len(rows)), err=True)
        if missed_note:
            typer.echo(missed_note, err=True)
        return

    if json_output:
        print_json(payload)
        return

    table = Table(title="Cost", show_header=True, header_style=ACCENT_HEADER)
    table.add_column("Session")
    table.add_column("Model")
    table.add_column("Agent")
    table.add_column("Channel")
    table.add_column("Tool")
    table.add_column("Skill")
    table.add_column("Input", justify="right")
    table.add_column("Output", justify="right")
    table.add_column("Cost", justify="right")
    for row in rows:
        table.add_row(
            str(row.get("session") or row.get("sessionKey") or ""),
            str(row.get("model") or ""),
            str(row.get("agent_id") or row.get("agentId") or ""),
            str(row.get("channel") or row.get("channel_type") or row.get("channelType") or ""),
            str(row.get("tool_name") or row.get("toolName") or ""),
            str(row.get("skill") or ""),
            f"{int(row.get('input_tokens') or row.get('inputTokens') or 0):,}",
            f"{int(row.get('output_tokens') or row.get('outputTokens') or 0):,}",
            f"${float(row.get('cost_usd') or row.get('costUsd') or 0.0):.6f}",
        )
    console.print(table)
    total = _cost_text({"costUsd": payload.get("totalCostUsd"), "missedCalls": missed})
    console.print(f"[dim]total: {total}[/dim]")
    if missed_note:
        console.print(f"[dim]{missed_note}[/dim]")
    basis = _basis_line(payload)
    if basis:
        console.print(f"[dim]{basis}[/dim]")
    if truncated:
        console.print(f"[dim]{_truncated_line(len(rows))}[/dim]")


def _by_model_report(
    payload: dict[Any, Any], *, json_output: bool, csv_output: bool, export_path: str | None
) -> None:
    """``--by-model``: the rows of ``usage.cost`` summed per model."""
    rows = payload.get("breakdown", [])
    truncated = bool(payload.get("truncated"))
    missed = bool(payload.get("missedCalls"))
    grouped: dict[str, dict[str, float]] = defaultdict(
        lambda: {"input": 0, "output": 0, "cost": 0.0}
    )
    for row in rows:
        model = row.get("model") or "unknown"
        grouped[model]["input"] += int(row.get("input_tokens") or row.get("inputTokens") or 0)
        grouped[model]["output"] += int(row.get("output_tokens") or row.get("outputTokens") or 0)
        grouped[model]["cost"] += float(row.get("cost_usd") or row.get("costUsd") or 0.0)
    models = sorted(grouped.items())
    report = {
        "byModel": [
            {
                "model": model,
                "inputTokens": int(data["input"]),
                "outputTokens": int(data["output"]),
                "costUsd": data["cost"],
            }
            for model, data in models
        ],
        "totalCostUsd": payload.get("totalCostUsd"),
        "missedCalls": missed,
        "truncated": truncated,
        "limit": payload.get("limit"),
    }

    path = Path(export_path) if export_path else None
    is_csv = csv_output or (path is not None and path.suffix.lower() == ".csv")
    if path is not None or is_csv:
        if is_csv:
            f = io.StringIO()
            writer = csv.writer(f)
            writer.writerow(["Model", "Input", "Output", "Cost"])
            for model, data in models:
                writer.writerow([model, int(data["input"]), int(data["output"]), data["cost"]])
            text = f.getvalue()
        else:
            text = json.dumps(report, indent=2)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="")
            console.print(f"Exported usage data to {export_path}")
        else:
            print_text(text.strip())
        if truncated:
            typer.echo(_truncated_line(len(rows), grouped=True), err=True)
        if is_csv and missed:
            typer.echo(_MISSED_COST_LINE, err=True)
        return
    if json_output:
        print_json(report)
        return

    table = Table(title="Cost by Model", show_header=True, header_style=ACCENT_HEADER)
    table.add_column("Model")
    table.add_column("Input", justify="right")
    table.add_column("Output", justify="right")
    table.add_column("Cost", justify="right")
    for model, data in models:
        table.add_row(
            model,
            f"{int(data['input']):,}",
            f"{int(data['output']):,}",
            f"${data['cost']:.6f}",
        )
    console.print(table)
    if missed:
        console.print(f"[dim]{_MISSED_COST_LINE}[/dim]")
    if truncated:
        console.print(f"[dim]{_truncated_line(len(rows), grouped=True)}[/dim]")


_SUM_FIELDS = (
    ("Input", "inputTokens"),
    ("Output", "outputTokens"),
    ("CacheRead", "cacheReadTokens"),
    ("CacheWrite", "cacheWriteTokens"),
    ("Calls", "modelCalls"),
)


def _range_report(
    *,
    by_agent: bool,
    start_date: str | None,
    end_date: str | None,
    time_zone: str | None,
    json_output: bool,
    csv_output: bool,
    export_path: str | None,
) -> None:
    """``--daily`` and ``--by-agent``: the sums ``usage.daily`` keeps for a date range.

    The gateway sums every recorded call of the range, so unlike a grouping of
    the ``usage.cost`` rows neither these rows nor the total depend on a row limit.
    """
    params: dict[str, Any] = {}
    if time_zone is not None:
        params["timeZone"] = time_zone
    else:
        params["timeZone"], params["utcOffsetMinutes"] = _local_time_zone()
    if start_date is not None:
        params["startDate"] = start_date
    if end_date is not None:
        params["endDate"] = end_date

    async def _run(client: Any) -> dict[str, Any]:
        return cast(dict[str, Any], await client.usage_daily(params))

    payload = run_gateway_sync(_run, json_output=(json_output or csv_output or bool(export_path)))
    report = _range_payload(payload, by_agent=by_agent)
    rows = report["byAgent" if by_agent else "days"]

    path = Path(export_path) if export_path else None
    if csv_output or (path is not None and path.suffix.lower() == ".csv"):
        text = _range_csv(rows, by_agent=by_agent)
        note = _missed_line(report)
        if by_agent and note:
            # The days have a column for it; which agents were hit is not known.
            typer.echo(note, err=True)
    else:
        text = json.dumps(report, indent=2)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
        console.print(f"Exported usage data to {export_path}")
        return
    if csv_output:
        print_text(text.strip())
        return
    if json_output:
        print_json(report)
        return
    _render_range_table(report, rows, by_agent=by_agent)


def _local_time_zone() -> tuple[str, int]:
    """This machine's time zone, and its offset now for a gateway that lacks the name."""
    from agentos.session.manager import _resolve_local_tz_name

    now = datetime.now().astimezone()
    offset = now.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    name = _resolve_local_tz_name()
    if name == "UTC" and minutes and not os.environ.get("AGENTOS_TIMEZONE"):
        # The name could not be found (Windows has no IANA one): the offset still can.
        name = now.strftime("%:z")
    return name, minutes


def _named_zone(name: str) -> tzinfo:
    """The zone an answer's ``timeZone`` names: an IANA name or an offset like ``+07:00``."""
    if name[:1] in {"+", "-"}:
        return cast(tzinfo, datetime.strptime(name, "%z").tzinfo)
    return ZoneInfo(name)


def _range_payload(payload: dict[str, Any], *, by_agent: bool) -> dict[str, Any]:
    """The JSON of ``--daily`` / ``--by-agent``.

    ``usage.daily`` lists a day from before the first recorded call as zeros,
    and so a day on which calls were made but none could be recorded. Their
    usage is not known, so their figures are ``null`` here and
    ``recorded`` is false; so is ``totals`` when no day of the range is recorded.

    ``missedCalls`` on a day, or on the report for the whole range, says that
    calls are missing from the figures: they are too low.
    """
    since = payload.get("recordedSince")
    first_day = None
    if payload.get("recording") and since is not None:
        first = datetime.fromtimestamp(since / 1000, _named_zone(payload["timeZone"]))
        first_day = first.date().isoformat()
    report = {
        key: payload.get(key)
        for key in ("timeZone", "startDate", "endDate", "recording", "recordedSince")
    }
    days = []
    for day in payload.get("days") or []:
        # An older gateway does not send ``missedCalls``.
        missed = bool(day.get("missedCalls"))
        recorded = (
            first_day is not None
            and day["date"] >= first_day
            and not (missed and not day["modelCalls"])
        )
        figures = {
            k: v if recorded else None for k, v in day.items() if k not in ("date", "missedCalls")
        }
        days.append({"date": day["date"], "recorded": recorded, "missedCalls": missed, **figures})
    if by_agent:
        report["byAgent"] = payload.get("agents") or []
    else:
        report["days"] = days
    report["missedCalls"] = any(day["missedCalls"] for day in days)
    covered = any(day["recorded"] for day in days)
    report["totals"] = payload.get("totals") if covered else None
    return report


def _range_csv(rows: list[dict[str, Any]], *, by_agent: bool) -> str:
    """One record per row; the figures of a day that was not recorded are empty.

    A day's last column says whether calls are missing from its figures.
    """
    f = io.StringIO()
    writer = csv.writer(f)
    fields = [*_SUM_FIELDS, *([("Sessions", "sessions")] if by_agent else []), ("Cost", "costUsd")]
    header = ["Agent" if by_agent else "Date", *(name for name, _ in fields)]
    writer.writerow(header if by_agent else [*header, "MissedCalls"])
    for row in rows:
        label = row["agentId"] if by_agent else row["date"]
        record = [label, *(row.get(key) for _, key in fields)]
        writer.writerow(record if by_agent else [*record, str(row["missedCalls"]).lower()])
    return f.getvalue()


def _render_range_table(
    report: dict[str, Any], rows: list[dict[str, Any]], *, by_agent: bool
) -> None:
    window = f"{report['startDate']} to {report['endDate']}, {report['timeZone']}"
    if not report["recording"]:
        console.print("This gateway keeps no per-call usage history (in-memory session store).")
        return
    if by_agent:
        title = f"Cost by Agent ({window})"
        label = "Agent"
    else:
        title = f"Cost by Day ({window})"
        label = "Date"
    table = Table(title=title, show_header=True, header_style=ACCENT_HEADER)
    table.add_column(label)
    columns = [("Input", "inputTokens"), ("Output", "outputTokens"), ("Calls", "modelCalls")]
    if by_agent:
        columns.append(("Sessions", "sessions"))
    for name, _ in columns:
        table.add_column(name, justify="right")
    table.add_column("Cost", justify="right")
    for row in rows:
        if by_agent:
            name = row["agentId"] or "Unattributed"
        else:
            name = row["date"]
        if row.get("recorded") is False:
            table.add_row(name, *("-" for _ in columns), "not recorded")
            continue
        table.add_row(
            name,
            *(f"{int(row.get(key) or 0):,}" for _, key in columns),
            _cost_text(row),
        )
    console.print(table)
    totals = report["totals"]
    if totals is None:
        console.print("[dim]total: not recorded[/dim]")
    else:
        total = _cost_text({**totals, "missedCalls": report["missedCalls"]})
        console.print(f"[dim]total: {total}[/dim]")
        note = _missed_line(report)
        if note:
            console.print(f"[dim]{note}[/dim]")
    if report["recordedSince"] is None:
        console.print("[dim]Per-call history starts with the next model call.[/dim]")
    else:
        basis = _basis_line({"source": "records", "recordedSince": report["recordedSince"]})
        console.print(f"[dim]{basis}[/dim]")


def _cost_text(figures: dict[str, Any]) -> str:
    """A cost, as a lower bound where calls are missing from it."""
    text = f"${float(figures.get('costUsd') or 0.0):.6f}"
    return f"at least {text}" if figures.get("missedCalls") else text


def _missed_line(report: dict[str, Any]) -> str | None:
    """Say that the range's figures are incomplete, so a low total is not read as all of it."""
    if not report["missedCalls"]:
        return None
    return (
        "Incomplete: some calls in this range could not be recorded, "
        "so tokens, calls and cost are too low."
    )


# "May be": which session, agent or model made the lost calls is not known, and
# the report can be filtered, or be an agent's own.
_MISSED_COST_LINE = (
    "Incomplete: some calls in this range could not be recorded, so tokens and cost may be too low."
)


def _truncated_line(shown: int, *, grouped: bool = False) -> str:
    """Say the breakdown was capped, so a partial list is never read as all of it."""
    subject = f"Grouped from the {shown} most recent rows" if grouped else f"Showing {shown} rows"
    return (
        f"{subject}; more match (truncated). Raise --limit or narrow the filters. "
        "The total covers every matching row."
    )


def _basis_line(payload: dict[Any, Any]) -> str | None:
    """Which history the figures come from, so a jump in totals is explained."""
    since = payload.get("recordedSince")
    if payload.get("source") == "records" and isinstance(since, int):
        first = datetime.fromtimestamp(since / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")
        return f"Recorded per model call since {first}; earlier usage is not included."
    if payload.get("source") == "session_totals":
        return "Lifetime session totals; per-call history starts with the next model call."
    return None


@app.command("savings")
def savings(
    pdf: str = typer.Option(None, "--pdf", help="Write a branded PDF report to this path"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    csv_output: bool = typer.Option(False, "--csv", help="Emit machine-readable CSV"),
    start_date: str = typer.Option(None, "--start-date", help="Filter by start date (YYYY-MM-DD)"),
    end_date: str = typer.Option(None, "--end-date", help="Filter by end date (YYYY-MM-DD)"),
    log_dir: str = typer.Option(None, "--log-dir", help="Decision-log directory to read"),
) -> None:
    """Report what the Pilot Router saved against the baseline model.

    Reads the local decision log (``~/.agentos/logs/decisions-*.jsonl``), so it
    works with the gateway stopped. Routing only — the other savings mechanisms
    are excluded so the number is attributable to the router.
    """

    directory = Path(log_dir) if log_dir else _default_log_dir()
    report = build_savings_report(directory, start_date=start_date, end_date=end_date)

    if pdf:
        path = render_savings_pdf(report, Path(pdf))
        if json_output:
            print_json({**_savings_payload(report), "pdfPath": str(path)})
        else:
            # soft_wrap keeps the path on one line so it stays copy-pasteable.
            console.print(f"Wrote Pilot Router savings report to {path}", soft_wrap=True)
        return

    if json_output:
        print_json(_savings_payload(report))
        return

    if csv_output:
        f = io.StringIO()
        writer = csv.writer(f)
        writer.writerow(
            [
                "RequestedModel",
                "RoutedModel",
                "Turns",
                "AvgSavingsPct",
                "AvgConfidence",
                "SavedUsd",
            ]
        )
        for row in report.by_route:
            writer.writerow(
                [
                    row.requested_model,
                    row.routed_model,
                    row.turns,
                    "" if row.avg_savings_pct is None else f"{row.avg_savings_pct:.2f}",
                    "" if row.avg_confidence is None else f"{row.avg_confidence:.4f}",
                    f"{row.savings_usd:.6f}",
                ]
            )
        print_text(f.getvalue().strip())
        return

    _render_savings_table(report)


def _savings_payload(report: SavingsReport) -> dict[str, Any]:
    """Camel-case the report for the CLI JSON contract."""

    return {
        "startDate": report.start_date,
        "endDate": report.end_date,
        "turnsTotal": report.turns_total,
        "turnsRouted": report.turns_routed,
        "turnsRerouted": report.turns_rerouted,
        "turnsKept": report.turns_kept,
        "turnsAtTopTier": report.turns_at_top_tier,
        "actualCostUsd": report.actual_cost_usd,
        "routingSavingsUsd": report.routing_savings_usd,
        "topTierCostUsd": report.top_tier_cost_usd,
        "savingsPct": report.savings_pct,
        "avgConfidence": report.avg_confidence,
        "tokensInput": report.tokens_input,
        "tokensOutput": report.tokens_output,
        "byRoute": [
            {
                "requestedModel": row.requested_model,
                "routedModel": row.routed_model,
                "turns": row.turns,
                "avgSavingsPct": row.avg_savings_pct,
                "avgConfidence": row.avg_confidence,
                "savingsUsd": row.savings_usd,
            }
            for row in report.by_route
        ],
        "byDay": [
            {
                "date": row.date,
                "turns": row.turns,
                "savingsUsd": row.savings_usd,
                "actualCostUsd": row.actual_cost_usd,
            }
            for row in report.by_day
        ],
    }


def _render_savings_table(report: SavingsReport) -> None:
    """Print the savings summary and the per-route breakdown."""

    window = (
        f"{report.start_date} to {report.end_date}"
        if report.start_date and report.end_date
        else "no routed turns in window"
    )
    console.print(
        f"[bold]Pilot Router savings[/bold] [dim]({window})[/dim]\n"
        f"  saved                      ≈ [bold]${report.routing_savings_usd:,.2f}[/bold] "
        f"({report.savings_pct:.1f}% of the estimated top-tier total)\n"
        f"  actual (whole turns)       ${report.actual_cost_usd:,.2f}\n"
        f"  top tier (actual + saved)  ${report.top_tier_cost_usd:,.2f}\n"
        f"  turns                      {report.turns_routed:,} routed of "
        f"{report.turns_total:,} logged "
        f"({report.turns_rerouted:,} moved off the request, {report.turns_kept:,} kept, "
        f"{report.turns_at_top_tier:,} on the top tier)\n"
        f"[dim]  Estimate at list prices vs. sending every routed turn to the\n"
        f'  priciest model in \\[router.tiers]. "saved" counts input tokens\n'
        f'  only; "actual" is the whole turn (input + output).[/dim]'
    )

    if not report.by_route:
        return

    table = Table(title="Savings by Route", show_header=True, header_style=ACCENT_HEADER)
    table.add_column("Requested")
    table.add_column("Routed To")
    table.add_column("Turns", justify="right")
    table.add_column("Avg %", justify="right")
    table.add_column("Avg Conf", justify="right")
    table.add_column("Saved", justify="right")
    for row in report.by_route:
        table.add_row(
            row.requested_model,
            row.routed_model,
            f"{row.turns:,}",
            "-" if row.avg_savings_pct is None else f"{row.avg_savings_pct:.1f}%",
            "-" if row.avg_confidence is None else f"{row.avg_confidence:.2f}",
            f"${row.savings_usd:,.2f}",
        )
    console.print(table)
