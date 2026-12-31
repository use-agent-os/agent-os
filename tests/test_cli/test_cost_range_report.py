"""``agentos cost --daily`` and ``--by-agent`` print the gateway's own range sums.

The CLI talks to the real ``usage.daily`` handler over a scratch ``usage.db``;
only the connection is faked.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli import cost_cmd
from agentos.cli.main import app
from agentos.engine.usage import UsageTracker
from agentos.gateway.rpc_usage import _handle_usage_daily

runner = CliRunner()

_RANGE = ["--start-date", "2026-12-01", "--end-date", "2026-12-03"]


class _Gateway:
    tracker: Any = None
    calls: list[dict[str, Any]] = []

    async def connect(self, url: str, *, token: str | None = None) -> None:
        pass

    async def close(self) -> None:
        pass

    async def usage_daily(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        type(self).calls.append(dict(params or {}))
        ctx: Any = SimpleNamespace(
            usage_tracker=type(self).tracker, access=SimpleNamespace(agent=None)
        )
        return await _handle_usage_daily(params, ctx)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> type[_Gateway]:
    _Gateway.tracker = None
    _Gateway.calls = []
    monkeypatch.setattr("agentos.cli.gateway_client.GatewayClient", _Gateway)
    monkeypatch.setenv("AGENTOS_TIMEZONE", "UTC")
    monkeypatch.setenv("COLUMNS", "200")
    return _Gateway


def _tracker(tmp_path: Path, *calls: tuple[str, str, str, float]) -> UsageTracker:
    """A history of ``(session, agent, ISO time, cost)`` calls."""
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    conn = sqlite3.connect(db)
    with conn:
        conn.executemany(
            "INSERT INTO usage_records (session_key, agent_id, model, provider, input_tokens,"
            " output_tokens, billed_cost_usd, created_at) VALUES (?, ?, 'm', 'p', 10, 1, ?, ?)",
            [
                (session, agent, cost, int(datetime.fromisoformat(at).timestamp() * 1000))
                for session, agent, at, cost in calls
            ],
        )
    conn.close()
    return tracker


def _run(*args: str) -> str:
    result = runner.invoke(app, ["cost", *args])
    assert result.exit_code == 0, result.output
    return result.output


def _line(output: str, label: str) -> str:
    return next(line for line in output.splitlines() if label in line and "│" in line)


def test_daily_tells_an_unrecorded_day_from_a_day_without_usage(
    gateway: type[_Gateway], tmp_path: Path
) -> None:
    gateway.tracker = _tracker(tmp_path, ("s1", "main", "2026-12-02T09:00:00+00:00", 0.5))

    table = _run("--daily", *_RANGE)
    assert "not recorded" in _line(table, "2026-12-01") and "$" not in _line(table, "2026-12-01")
    assert "$0.500000" in _line(table, "2026-12-02")
    assert "$0.000000" in _line(table, "2026-12-03")
    assert "total: $0.500000" in table
    assert "Recorded per model call since 2026-12-02 09:00 UTC" in table

    report = json.loads(_run("--daily", "--json", *_RANGE))
    assert [(d["date"], d["recorded"], d["costUsd"]) for d in report["days"]] == [
        ("2026-12-01", False, None),
        ("2026-12-02", True, 0.5),
        ("2026-12-03", True, 0.0),
    ]
    assert report["totals"]["costUsd"] == 0.5

    header, *rows = csv.reader(io.StringIO(_run("--daily", "--csv", *_RANGE)))
    figures = ["Input", "Output", "CacheRead", "CacheWrite", "Calls", "Cost"]
    assert header == ["Date", *figures, "MissedCalls"]
    assert rows[0] == ["2026-12-01", "", "", "", "", "", "", "false"]
    assert rows[1] == ["2026-12-02", "10", "1", "0", "0", "1", "0.5", "false"]


def test_daily_tells_a_day_of_missed_calls_from_a_day_without_usage(
    gateway: type[_Gateway], tmp_path: Path
) -> None:
    gateway.tracker = _tracker(
        tmp_path,
        ("s1", "main", "2026-12-01T09:00:00+00:00", 0.5),
        ("s1", "main", "2026-12-04T09:00:00+00:00", 0.25),
    )
    conn = sqlite3.connect(tmp_path / "usage.db")
    with conn:
        conn.executemany(
            "INSERT INTO missed_usage_records (slot) VALUES (?)",
            [
                (int(datetime.fromisoformat(at).timestamp()) // 900,)
                for at in ("2026-12-02T09:00:00+00:00", "2026-12-04T10:00:00+00:00")
            ],
        )
    conn.close()
    days = ["--start-date", "2026-12-01", "--end-date", "2026-12-04"]

    table = _run("--daily", *days)
    assert "not recorded" in _line(table, "2026-12-02") and "$" not in _line(table, "2026-12-02")
    assert "$0.000000" in _line(table, "2026-12-03")
    assert "$0.250000" in _line(table, "2026-12-04")

    report = json.loads(_run("--daily", "--json", *days))
    keys = ("date", "recorded", "missedCalls", "costUsd")
    assert [tuple(d[k] for k in keys) for d in report["days"]] == [
        ("2026-12-01", True, False, 0.5),
        ("2026-12-02", False, True, None),
        ("2026-12-03", True, False, 0.0),
        ("2026-12-04", True, True, 0.25),
    ]
    assert report["totals"]["costUsd"] == 0.75

    _, *rows = csv.reader(io.StringIO(_run("--daily", "--csv", *days)))
    assert [(r[0], r[-2], r[-1]) for r in rows] == [
        ("2026-12-01", "0.5", "false"),
        ("2026-12-02", "", "true"),
        ("2026-12-03", "0.0", "false"),
        ("2026-12-04", "0.25", "true"),
    ]

    only = ["--start-date", "2026-12-02", "--end-date", "2026-12-02"]
    for flag in ("--daily", "--by-agent"):
        assert "total: not recorded" in _run(flag, *only)


def test_figures_that_miss_calls_are_marked_incomplete(
    gateway: type[_Gateway], tmp_path: Path
) -> None:
    gateway.tracker = _tracker(
        tmp_path,
        ("s1", "main", "2026-12-01T09:00:00+00:00", 0.5),
        ("s1", "main", "2026-12-02T09:00:00+00:00", 0.25),
    )
    conn = sqlite3.connect(tmp_path / "usage.db")
    with conn:
        slot = int(datetime.fromisoformat("2026-12-02T10:00:00+00:00").timestamp()) // 900
        conn.execute("INSERT INTO missed_usage_records (slot) VALUES (?)", (slot,))
    conn.close()

    table = _run("--daily", *_RANGE)
    assert "at least" not in _line(table, "2026-12-01")
    assert "at least $0.250000" in _line(table, "2026-12-02")
    for flag in ("--daily", "--by-agent"):
        table = _run(flag, *_RANGE)
        assert "total: at least $0.750000" in table and "Incomplete: some calls" in table
        assert json.loads(_run(flag, "--json", *_RANGE))["missedCalls"] is True

    # The agents' rows cannot say it themselves; stdout stays plain CSV.
    result = runner.invoke(app, ["cost", "--by-agent", "--csv", *_RANGE])
    assert "Incomplete: some calls" in result.stderr
    assert "Incomplete" not in result.stdout

    whole = ["--start-date", "2026-12-01", "--end-date", "2026-12-01"]
    for flag in ("--daily", "--by-agent"):
        table = _run(flag, *whole)
        assert "total: $0.500000" in table and "Incomplete" not in table
        assert json.loads(_run(flag, "--json", *whole))["missedCalls"] is False
    assert runner.invoke(app, ["cost", "--by-agent", "--csv", *whole]).stderr == ""


@pytest.mark.parametrize("flag", ["--daily", "--by-agent"])
def test_a_range_before_the_first_record_has_no_total(
    gateway: type[_Gateway], tmp_path: Path, flag: str
) -> None:
    gateway.tracker = _tracker(tmp_path, ("s1", "main", "2026-12-20T09:00:00+00:00", 0.5))
    table = _run(flag, *_RANGE)
    assert "total: not recorded" in table and "$" not in table
    assert json.loads(_run(flag, "--json", *_RANGE))["totals"] is None

    empty = tmp_path / "empty"
    empty.mkdir()
    gateway.tracker = _tracker(empty)
    table = _run(flag, *_RANGE)
    assert "total: not recorded" in table and "next model call" in table


def test_a_gateway_without_history_says_so(gateway: type[_Gateway]) -> None:
    gateway.tracker = UsageTracker()
    assert "keeps no per-call usage history" in _run("--daily")
    report = json.loads(_run("--daily", "--json"))
    assert (report["recording"], report["days"], report["totals"]) == (False, [], None)


def test_by_agent_covers_more_sessions_than_the_breakdown_row_limit(
    gateway: type[_Gateway], tmp_path: Path
) -> None:
    at = "2026-12-01T09:00:00+00:00"
    calls = [(f"agent:main:s{i}", "main", at, 0.01) for i in range(600)]
    calls += [("agent:ops:s", "ops", at, 9.0), ("old", "", at, 1.0)]
    gateway.tracker = _tracker(tmp_path, *calls)

    table = _run("--by-agent", *_RANGE)
    assert re.search(r"\b600\b.*\$6\.000000", _line(table, "main"))
    assert "$9.000000" in _line(table, "ops")
    assert "$1.000000" in _line(table, "Unattributed")
    assert "total: $16.000000" in table

    report = json.loads(_run("--by-agent", "--json", *_RANGE))
    assert [(a["agentId"], a["costUsd"], a["sessions"]) for a in report["byAgent"]] == [
        ("ops", 9.0, 1),
        ("main", 6.0, 600),
        ("", 1.0, 1),
    ]
    assert report["totals"]["costUsd"] == 16.0


def test_days_are_cut_in_the_local_zone_unless_tz_names_one(
    gateway: type[_Gateway], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Dec 2, 03:00 in Bangkok: the first record, so there Dec 1 is unrecorded.
    gateway.tracker = _tracker(tmp_path, ("s1", "main", "2026-12-01T20:00:00+00:00", 0.5))
    monkeypatch.setenv("AGENTOS_TIMEZONE", "Asia/Bangkok")

    def costs(*args: str) -> list[float | None]:
        return [d["costUsd"] for d in json.loads(_run("--daily", "--json", *_RANGE, *args))["days"]]

    assert costs() == [None, 0.5, 0.0]
    assert costs("--tz", "+07:00") == [None, 0.5, 0.0]
    assert costs("--tz", "UTC") == [0.5, 0.0, 0.0]
    assert gateway.calls[0]["timeZone"] == "Asia/Bangkok"
    # A named zone is never quietly replaced by this machine's offset.
    assert "utcOffsetMinutes" not in gateway.calls[1]
    # No dates given: the gateway's own default range (the last 7 days).
    assert len(json.loads(_run("--daily", "--json"))["days"]) == 7


def test_an_offset_stands_in_for_a_zone_name_the_machine_does_not_have(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cost_cmd, "datetime", SimpleNamespace(now=lambda: _Fixed("2026-12-01T12:00:00-03:30"))
    )
    monkeypatch.delenv("AGENTOS_TIMEZONE", raising=False)
    monkeypatch.setattr("agentos.session.manager._resolve_local_tz_name", lambda: "UTC")
    assert cost_cmd._local_time_zone() == ("-03:30", -210)


class _Fixed:
    """A local time whose zone does not depend on the test host."""

    def __init__(self, iso: str) -> None:
        self._at = datetime.fromisoformat(iso)

    def astimezone(self) -> datetime:
        return self._at


def test_export_writes_the_same_report(gateway: type[_Gateway], tmp_path: Path) -> None:
    gateway.tracker = _tracker(tmp_path, ("s1", "main", "2026-12-01T09:00:00+00:00", 0.5))
    exported_json, exported_csv = tmp_path / "out.json", tmp_path / "out.csv"
    _run("--daily", *_RANGE, "--export", str(exported_json))
    _run("--daily", *_RANGE, "--export", str(exported_csv))

    assert json.loads(exported_json.read_text(encoding="utf-8")) == json.loads(
        _run("--daily", "--json", *_RANGE)
    )
    assert list(csv.reader(io.StringIO(exported_csv.read_text(encoding="utf-8")))) == list(
        csv.reader(io.StringIO(_run("--daily", "--csv", *_RANGE)))
    )


@pytest.mark.parametrize(
    "args",
    [
        ["--daily", "--by-agent"],
        ["--daily", "--by-model"],
        ["--daily", "--agent-id", "main"],
        ["--by-agent", "--skill", "x"],
        ["--by-agent", "--limit", "5"],
        ["--tz", "UTC"],
    ],
)
def test_options_the_report_cannot_honour_are_refused(
    gateway: type[_Gateway], args: list[str]
) -> None:
    result = runner.invoke(app, ["cost", *args])
    assert result.exit_code == 2, result.output
    assert gateway.calls == []
