"""``usage.daily``: per-day usage for a date range in the caller's time zone."""

from __future__ import annotations

import sqlite3
import zoneinfo
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from agentos.engine.usage import UsageTracker
from agentos.gateway.access import CONTROL_ONLY
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.http_rpc import HTTP_RPC_METHODS
from agentos.gateway.rpc import RpcHandlerError, get_dispatcher
from agentos.gateway.rpc_usage import _handle_usage_daily, _time_zone
from agentos.gateway.websocket import CONCURRENT_READ_METHODS


def _ctx(tracker: Any, agent: AgentBinding | None = None) -> Any:
    return SimpleNamespace(usage_tracker=tracker, access=SimpleNamespace(agent=agent))


def _tracker(tmp_path: Path, *created: str) -> UsageTracker:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    conn = sqlite3.connect(db)
    with conn:
        conn.executemany(
            "INSERT INTO usage_records (session_key, agent_id, model, provider, input_tokens,"
            " output_tokens, billed_cost_usd, created_at) VALUES (?, 'main', 'm', 'p', 10, 1,"
            " 0.5, ?)",
            [
                ("agent:main:webchat:a", int(datetime.fromisoformat(c).timestamp() * 1000))
                for c in created
            ],
        )
    conn.close()
    return tracker


async def test_days_follow_the_iana_zone_the_caller_names(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, "2026-12-01T20:00:00+00:00")  # Dec 2, 03:00 in Bangkok

    utc = await _handle_usage_daily(
        {"startDate": "2026-12-01", "endDate": "2026-12-02"}, _ctx(tracker)
    )
    bangkok = await _handle_usage_daily(
        {"startDate": "2026-12-01", "endDate": "2026-12-02", "timeZone": "Asia/Bangkok"},
        _ctx(tracker),
    )

    assert utc["timeZone"] == "UTC" and utc["recording"] is True
    assert [d["inputTokens"] for d in utc["days"]] == [10, 0]
    assert bangkok["timeZone"] == "Asia/Bangkok"
    assert [d["inputTokens"] for d in bangkok["days"]] == [0, 10]
    assert bangkok["totals"]["costUsd"] == 0.5


@pytest.mark.parametrize(
    ("raw", "name", "tokens"),
    [("+07:00", "+07:00", [0, 10]), ("-0500", "-05:00", [10, 0]), ("UTC+7", "+07:00", [0, 10])],
)
async def test_a_utc_offset_is_accepted(
    tmp_path: Path, raw: str, name: str, tokens: list[int]
) -> None:
    tracker = _tracker(tmp_path, "2026-12-01T20:00:00+00:00")
    result = await _handle_usage_daily(
        {"startDate": "2026-12-01", "endDate": "2026-12-02", "timeZone": raw}, _ctx(tracker)
    )
    assert result["timeZone"] == name
    assert [d["inputTokens"] for d in result["days"]] == tokens


async def test_the_range_defaults_to_the_last_seven_days_in_the_zone(tmp_path: Path) -> None:
    result = await _handle_usage_daily({"timeZone": "Asia/Bangkok"}, _ctx(_tracker(tmp_path)))
    # Today in Bangkok, whatever zone this machine is in.
    end = datetime.now(ZoneInfo("Asia/Bangkok")).date()
    assert result["endDate"] == end.isoformat()
    assert result["startDate"] == (end - timedelta(days=6)).isoformat()
    assert len(result["days"]) == 7


async def test_an_unresolvable_zone_name_falls_back_to_the_callers_offset(
    tmp_path: Path,
) -> None:
    """A browser may report a legacy alias this host's tz database lacks."""
    tracker = _tracker(tmp_path, "2026-12-01T20:00:00+00:00")
    result = await _handle_usage_daily(
        {
            "startDate": "2026-12-01",
            "endDate": "2026-12-02",
            "timeZone": "Asia/Nowhere",
            "utcOffsetMinutes": 420,
        },
        _ctx(tracker),
    )
    assert result["timeZone"] == "+07:00"
    assert [d["inputTokens"] for d in result["days"]] == [0, 10]


def test_an_iana_zone_resolves_without_a_system_tz_database() -> None:
    """The bundled `tzdata` dependency covers hosts with no system database.

    An empty TZPATH simulates such a host: `zoneinfo` can then only resolve
    names from the `tzdata` package. Without that dependency `_time_zone`
    falls back to the caller's fixed offset (+01:00 here), which is an hour
    off for the summer side of a range spanning a DST change (#4163 item 4).
    """

    original = zoneinfo.TZPATH
    zoneinfo.reset_tzpath([])
    ZoneInfo.clear_cache()
    try:
        tz, name = _time_zone("Europe/Berlin", 60)
    finally:
        zoneinfo.reset_tzpath(original)
        ZoneInfo.clear_cache()

    assert name == "Europe/Berlin"
    assert datetime(2026, 1, 15, 12, tzinfo=tz).utcoffset() == timedelta(hours=1)
    assert datetime(2026, 7, 15, 12, tzinfo=tz).utcoffset() == timedelta(hours=2)


@pytest.mark.parametrize(
    "params",
    [
        {"timeZone": "Asia/Nowhere", "utcOffsetMinutes": 15 * 60},
        {"timeZone": "Asia/Nowhere", "utcOffsetMinutes": "420"},
        {"timeZone": "Mars/Olympus"},
        {"timeZone": "+15:00"},
        {"timeZone": 7},
        {"startDate": "2026-13-01"},
        {"startDate": "2026-12-02", "endDate": "2026-12-01"},
        {"startDate": "2020-01-01", "endDate": "2026-12-01"},
        {"endDate": "0001-01-02"},
        {"endDate": "9999-12-31"},
        {"startDate": "20261202"},
    ],
)
async def test_bad_params_are_refused(tmp_path: Path, params: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        await _handle_usage_daily(params, _ctx(_tracker(tmp_path)))


async def test_the_console_gets_usage_split_by_agent(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, "2026-12-01T10:00:00+00:00", "2026-12-02T10:00:00+00:00")
    conn = sqlite3.connect(tmp_path / "usage.db")
    with conn:
        conn.execute(
            "INSERT INTO usage_records (session_key, agent_id, model, provider, input_tokens,"
            " output_tokens, billed_cost_usd, created_at) VALUES ('agent:coder:webchat:z',"
            " 'coder', 'm', 'p', 70, 7, 3.0, ?)",
            (int(datetime.fromisoformat("2026-12-02T12:00:00+00:00").timestamp() * 1000),),
        )
    conn.close()

    result = await _handle_usage_daily(
        {"startDate": "2026-12-01", "endDate": "2026-12-02"},
        _ctx(tracker, AgentBinding(via="unbound")),
    )

    assert [
        (a["agentId"], a["inputTokens"], a["outputTokens"], a["costUsd"], a["sessions"])
        for a in result["agents"]
    ] == [("coder", 70, 7, 3.0, 1), ("main", 20, 2, 1.0, 1)]
    assert sum(a["totalTokens"] for a in result["agents"]) == result["totals"]["totalTokens"]
    # The existing figures keep their shape beside the new split.
    assert [d["inputTokens"] for d in result["days"]] == [10, 80]
    assert [(m["model"], m["provider"], m["modelCalls"]) for m in result["models"]] == [
        ("m", "p", 3)
    ]
    assert result["totals"]["costUsd"] == 4.0


@pytest.mark.parametrize("via", ["token", "process", "window"])
async def test_a_recognized_agent_is_refused(tmp_path: Path, via: str) -> None:
    tracker = _tracker(tmp_path, "2026-12-01T10:00:00+00:00")
    binding = AgentBinding(via=via, session_key="agent:worker:main", agent_id="worker")
    ctx = _ctx(tracker, binding)
    with pytest.raises(RpcHandlerError) as caught:
        await _handle_usage_daily({"startDate": "2026-12-01", "endDate": "2026-12-01"}, ctx)
    assert caught.value.code == "usage.operator_required"
    # The refusal names only who was refused: no per-agent split, no figures.
    assert caught.value.details == binding.to_dict()


async def test_the_users_own_unbound_console_is_answered(tmp_path: Path) -> None:
    ctx = _ctx(_tracker(tmp_path), AgentBinding(via="unbound"))
    assert (await _handle_usage_daily({}, ctx))["recording"] is True


async def test_an_in_memory_tracker_reports_no_history_rather_than_inventing_one() -> None:
    tracker = UsageTracker()
    tracker.add("agent:main:webchat:a", input_tokens=10, output_tokens=1, model_id="m")

    result = await _handle_usage_daily({"startDate": "2026-12-01"}, _ctx(tracker))

    assert result["recording"] is False
    assert result["days"] == [] and result["totals"] is None
    assert result["models"] == [] and result["agents"] == []
    assert result["recordedSince"] is None


def test_usage_daily_is_a_control_only_read() -> None:
    import agentos.gateway.rpc_usage  # noqa: F401 - registers the handlers

    entry = get_dispatcher()._methods["usage.daily"]
    assert entry.audiences == CONTROL_ONLY
    assert "usage.daily" in HTTP_RPC_METHODS
    assert "usage.daily" in CONCURRENT_READ_METHODS


async def test_a_corrupt_history_file_is_replaced_instead_of_an_internal_error(
    tmp_path: Path,
) -> None:
    """#4163: the file is moved aside once; the answer is a history that just began."""
    tracker = _tracker(tmp_path, "2026-12-01T20:00:00+00:00")
    garbage = b"not a database" * 100
    (tmp_path / "usage.db").write_bytes(garbage)
    params = {"startDate": "2026-12-01", "endDate": "2026-12-02"}

    result = await _handle_usage_daily(params, _ctx(tracker))
    again = await _handle_usage_daily(params, _ctx(tracker))
    tracker.close()

    assert result == again
    assert result["recording"] is True and result["recordedSince"] is None
    assert [d["modelCalls"] for d in result["days"]] == [0, 0]
    assert result["models"] == [] and result["agents"] == []
    (moved,) = [p for p in tmp_path.iterdir() if p.name.startswith("usage.db.corrupt-")]
    assert moved.read_bytes() == garbage
