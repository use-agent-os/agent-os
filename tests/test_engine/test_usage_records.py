"""The per-call usage history: background writes, per-day sums, upgrades."""

from __future__ import annotations

import shutil
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from agentos.engine import usage as usage_module
from agentos.engine.usage import UNATTRIBUTED_AGENT_ID, UsageTracker, _UsageRecordWriter

SESSION = "agent:main:webchat:peer"

# The usage_records table exactly as main created it before this history was
# wired into the gateway (no index).
_MAIN_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_key TEXT NOT NULL,
    agent_id TEXT,
    channel_type TEXT,
    tool_name TEXT,
    skill TEXT,
    model TEXT NOT NULL,
    provider TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    billed_cost_usd REAL NOT NULL DEFAULT 0.0,
    created_at INTEGER NOT NULL
)
"""


def _ms(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp() * 1000)


def _insert(db: Path, *rows: tuple[str, str, int, int, float, int]) -> None:
    """Rows of (session_key, model, input, output, billed cost, created_at ms)."""
    conn = sqlite3.connect(db)
    with conn:
        conn.executemany(
            "INSERT INTO usage_records (session_key, agent_id, channel_type, model, provider,"
            " input_tokens, output_tokens, billed_cost_usd, created_at)"
            " VALUES (?, 'main', 'webchat', ?, 'test', ?, ?, ?, ?)",
            rows,
        )
    conn.close()


def _count(db: Path) -> int:
    conn = sqlite3.connect(db)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM usage_records").fetchone()[0])
    finally:
        conn.close()


def _add(tracker: UsageTracker, session_key: str = SESSION, **kw: Any) -> None:
    tracker.add(
        session_key,
        input_tokens=kw.get("input_tokens", 100),
        output_tokens=kw.get("output_tokens", 10),
        model_id=kw.get("model_id", "test-model"),
        billed_cost=kw.get("billed_cost", 0.5),
        provider_id="test",
    )


def test_every_model_call_gets_a_timestamped_row(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    before = int(datetime.now(UTC).timestamp() * 1000)

    _add(tracker, input_tokens=100, output_tokens=10)
    _add(tracker, "subagent:agent:main:subagent:child", model_id="other-model")
    assert tracker.flush_records()

    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT session_key, agent_id, model, input_tokens, output_tokens, billed_cost_usd,"
        " created_at FROM usage_records ORDER BY id"
    ).fetchall()
    conn.close()
    assert [r[:6] for r in rows] == [
        (SESSION, "main", "test-model", 100, 10, 0.5),
        ("subagent:agent:main:subagent:child", "main", "other-model", 100, 10, 0.5),
    ]
    assert all(r[6] >= before for r in rows)


def test_a_row_is_written_off_the_calling_thread(tmp_path: Path) -> None:
    """``add`` only queues; a stalled disk never holds up the turn."""
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    writer = tracker._records
    assert writer is not None
    release = threading.Event()
    writer_threads: list[str] = []
    real_write = _UsageRecordWriter._write

    def slow_write(self: _UsageRecordWriter, batch: list[tuple[Any, ...]]) -> None:
        writer_threads.append(threading.current_thread().name)
        release.wait(5)
        real_write(self, batch)

    writer._write = slow_write.__get__(writer)  # type: ignore[method-assign]

    _add(tracker)  # returns although the write is stalled
    assert not tracker.flush_records(timeout=0.05)
    release.set()
    assert tracker.flush_records()

    assert writer_threads == ["usage-records-writer"]
    assert _count(tmp_path / "usage.db") == 1


def test_a_failed_write_is_logged_and_never_raises(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    db.unlink()
    (tmp_path / "usage.db").mkdir()  # sqlite cannot open a directory

    _add(tracker)  # no exception reaches the turn
    assert tracker.flush_records()
    # In-memory totals and the spend mirror are unaffected.
    usage = tracker.get(SESSION)
    assert usage is not None and usage.input_tokens == 100


def test_a_queue_failure_never_reaches_the_turn(tmp_path: Path) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))

    def broken(row: tuple[Any, ...]) -> None:
        raise RuntimeError("queue gone")

    assert tracker._records is not None
    tracker._records.submit = broken  # type: ignore[method-assign]
    _add(tracker)
    assert tracker.get(SESSION) is not None


def test_close_writes_what_is_queued_and_drops_later_rows(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _add(tracker)
    tracker.close()
    _add(tracker)
    assert _count(db) == 1


def _ago_ms(days: float) -> int:
    return int((datetime.now(UTC) - timedelta(days=days)).timestamp() * 1000)


def test_rows_past_the_retention_are_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    monkeypatch.setattr(_UsageRecordWriter, "_PRUNE_BATCH", 2)  # several transactions
    tracker = UsageTracker(db_path=str(db), retention_days=30)
    old = [(SESSION, "old", 1, 0, 1.0, _ago_ms(31 + n)) for n in range(5)]
    _insert(db, *old, (SESSION, "kept", 1, 0, 1.0, _ago_ms(29)))

    pruned = threading.Event()
    writer = tracker._records
    assert writer is not None
    real_prune = writer._prune_if_due

    def prune() -> None:
        real_prune()
        pruned.set()

    writer._prune_if_due = prune  # type: ignore[method-assign]
    _add(tracker)
    assert pruned.wait(5)
    assert _count(db) == 2  # the one still in range, and the new one
    today = datetime.now(UTC).date()
    usage = tracker.daily_usage(start=today - timedelta(days=60), end=today, tz=UTC)
    assert usage is not None
    assert usage["recordedSince"] >= _ago_ms(30)

    # Not again before the interval is over.
    _insert(db, *old)
    pruned.clear()
    _add(tracker)
    assert pruned.wait(5)
    assert _count(db) == 8
    writer._pruned_at = None
    pruned.clear()
    _add(tracker)
    assert pruned.wait(5)
    assert _count(db) == 4


def test_the_history_is_kept_for_good_by_default(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _insert(db, (SESSION, "old", 1, 0, 1.0, _ago_ms(5_000)))
    _add(tracker)
    assert tracker.close()
    assert _count(db) == 2


def test_a_failed_prune_costs_no_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "usage.db"
    monkeypatch.setattr(usage_module, "_PRUNE_USAGE_RECORDS", "DELETE FROM nowhere")
    tracker = UsageTracker(db_path=str(db), retention_days=1)
    _add(tracker)
    _add(tracker)
    tracker.close()
    assert _count(db) == 2


def test_no_history_without_a_db_path() -> None:
    tracker = UsageTracker()
    _add(tracker)
    assert tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 1), tz=UTC) is None


def test_days_are_cut_at_midnight_in_the_callers_zone(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _insert(
        db,
        (SESSION, "m", 1, 0, 1.0, _ms("2026-12-01T16:59:00+00:00")),  # 23:59 Bangkok
        (SESSION, "m", 2, 0, 2.0, _ms("2026-12-01T17:00:00+00:00")),  # 00:00 Bangkok
        (SESSION, "m", 4, 0, 4.0, _ms("2026-12-01T18:20:00+00:00")),  # 23:50 India
        (SESSION, "m", 8, 0, 8.0, _ms("2026-12-01T18:35:00+00:00")),  # 00:05 India
    )

    def by_day(tz: Any) -> dict[str, int]:
        result = tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 2), tz=tz)
        assert result is not None
        return {d["date"]: d["inputTokens"] for d in result["days"]}

    assert by_day(UTC) == {"2026-12-01": 15, "2026-12-02": 0}
    assert by_day(ZoneInfo("Asia/Bangkok")) == {"2026-12-01": 1, "2026-12-02": 14}
    assert by_day(timezone(timedelta(hours=5, minutes=30))) == {
        "2026-12-01": 7,
        "2026-12-02": 8,
    }


def test_a_dst_day_keeps_its_own_hours(tmp_path: Path) -> None:
    """Berlin's 2026-10-25 is 25 hours long; both ends land on the right day."""
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _insert(
        db,
        (SESSION, "m", 1, 0, 0.0, _ms("2026-10-24T21:59:00+00:00")),  # 23:59 CEST, 24th
        (SESSION, "m", 2, 0, 0.0, _ms("2026-10-24T22:00:00+00:00")),  # 00:00 CEST, 25th
        (SESSION, "m", 4, 0, 0.0, _ms("2026-10-25T22:59:00+00:00")),  # 23:59 CET, 25th
        (SESSION, "m", 8, 0, 0.0, _ms("2026-10-25T23:00:00+00:00")),  # 00:00 CET, 26th
    )
    result = tracker.daily_usage(
        start=date(2026, 10, 24), end=date(2026, 10, 26), tz=ZoneInfo("Europe/Berlin")
    )
    assert result is not None
    assert [d["inputTokens"] for d in result["days"]] == [1, 6, 8]


def test_daily_sums_models_sessions_and_billed_or_estimated_cost(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _insert(
        db,
        ("agent:main:a", "big", 100, 10, 0.75, _ms("2026-12-01T10:00:00+00:00")),
        ("agent:main:b", "big", 50, 5, 0.25, _ms("2026-12-02T10:00:00+00:00")),
        ("agent:main:b", "small", 10, 1, 0.0, _ms("2026-12-02T11:00:00+00:00")),
        ("agent:main:c", "big", 999, 9, 9.0, _ms("2026-11-30T23:59:59+00:00")),  # before
    )
    conn = sqlite3.connect(db)
    with conn:  # the unbilled call carries only a pricing-table estimate
        conn.execute("UPDATE usage_records SET cost_usd = 0.01 WHERE model = 'small'")
    conn.close()

    result = tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 3), tz=UTC)

    assert result is not None
    assert [(d["date"], d["costUsd"], d["modelCalls"]) for d in result["days"]] == [
        ("2026-12-01", 0.75, 1),
        ("2026-12-02", 0.26, 2),
        ("2026-12-03", 0.0, 0),
    ]
    assert [(m["model"], m["costUsd"], m["sessions"]) for m in result["models"]] == [
        ("big", 1.0, 2),
        ("small", 0.01, 1),
    ]
    totals = result["totals"]
    assert (totals["inputTokens"], totals["outputTokens"], totals["sessions"]) == (160, 16, 2)
    assert totals["totalTokens"] == 176
    # The earliest row overall, even outside the range.
    assert result["recordedSince"] == _ms("2026-11-30T23:59:59+00:00")


def _insert_for_agents(db: Path, *rows: tuple[str, str | None, str, int, int, float, int]) -> None:
    """Rows of (session_key, agent_id, model, input, output, billed cost, created_at ms)."""
    conn = sqlite3.connect(db)
    with conn:
        conn.executemany(
            "INSERT INTO usage_records (session_key, agent_id, channel_type, model, provider,"
            " input_tokens, output_tokens, billed_cost_usd, created_at)"
            " VALUES (?, ?, 'webchat', ?, 'test', ?, ?, ?, ?)",
            rows,
        )
    conn.close()


def test_daily_splits_the_window_by_agent_and_the_split_adds_up(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _insert_for_agents(
        db,
        ("agent:main:webchat:a", "main", "big", 100, 10, 0.5, _ms("2026-12-01T10:00:00+00:00")),
        ("agent:main:webchat:b", "main", "small", 20, 2, 0.1, _ms("2026-12-02T10:00:00+00:00")),
        ("agent:main:webchat:b", "main", "big", 30, 3, 0.2, _ms("2026-12-02T11:00:00+00:00")),
        ("agent:coder:webchat:c", "coder", "big", 400, 40, 2.0, _ms("2026-12-02T12:00:00+00:00")),
        # Not billed: only the pricing-table estimate below counts.
        ("agent:research:webchat:r", "research", "small", 6, 1, 0.0, _ms("2026-12-03T09:00:00Z")),
        # Outside the window: counted nowhere.
        ("agent:coder:webchat:d", "coder", "big", 9, 9, 9.0, _ms("2026-11-30T23:59:59+00:00")),
        ("agent:other:webchat:e", "other", "big", 9, 9, 9.0, _ms("2026-12-04T00:00:00+00:00")),
    )

    conn = sqlite3.connect(db)
    with conn:
        conn.execute("UPDATE usage_records SET cost_usd = 0.03 WHERE agent_id = 'research'")
    conn.close()

    result = tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 3), tz=UTC)

    assert result is not None
    agents = result["agents"]
    assert [a["agentId"] for a in agents] == ["coder", "main", "research"]  # costliest first
    coder, main, research = agents
    assert coder == {
        "agentId": "coder",
        "inputTokens": 400,
        "outputTokens": 40,
        "cacheReadTokens": 0,
        "cacheWriteTokens": 0,
        "totalTokens": 440,
        "costUsd": 2.0,
        "modelCalls": 1,
        "sessions": 1,
    }
    assert (main["inputTokens"], main["outputTokens"], main["costUsd"]) == (150, 15, 0.8)
    assert (main["modelCalls"], main["sessions"]) == (3, 2)
    assert (research["costUsd"], research["totalTokens"]) == (0.03, 7)
    totals = result["totals"]
    for field in ("inputTokens", "outputTokens", "totalTokens", "modelCalls", "sessions"):
        assert sum(a[field] for a in agents) == totals[field]
    assert round(sum(a["costUsd"] for a in agents), 6) == totals["costUsd"]


def test_agents_with_equal_spend_are_ordered_by_calls_then_by_id(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    at = _ms("2026-12-01T10:00:00+00:00")
    _insert_for_agents(
        db,
        ("agent:alpha:webchat:a", "alpha", "m", 1, 0, 0.5, at),
        ("agent:beta:webchat:b", "beta", "m", 1, 0, 0.25, at),
        ("agent:beta:webchat:b", "beta", "m", 1, 0, 0.25, at),
        ("agent:delta:webchat:d", "delta", "m", 1, 0, 0.5, at),
        ("agent:gamma:webchat:g", "gamma", "m", 1, 0, 0.9, at),
    )

    result = tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 1), tz=UTC)

    assert result is not None
    assert [a["agentId"] for a in result["agents"]] == ["gamma", "beta", "alpha", "delta"]


def test_usage_with_no_agent_id_is_grouped_under_one_stable_key(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    at = _ms("2026-12-01T10:00:00+00:00")
    _insert_for_agents(
        db,
        ("legacy:a", None, "m", 1, 0, 0.1, at),
        ("legacy:b", "", "m", 2, 0, 0.1, at),
        ("legacy:c", "  ", "m", 4, 0, 0.1, at),
        ("agent:main:webchat:a", "main", "m", 8, 0, 0.1, at),
    )

    result = tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 1), tz=UTC)

    assert result is not None
    by_agent = {a["agentId"]: a for a in result["agents"]}
    assert set(by_agent) == {UNATTRIBUTED_AGENT_ID, "main"}
    assert UNATTRIBUTED_AGENT_ID == ""
    unattributed = by_agent[UNATTRIBUTED_AGENT_ID]
    assert (unattributed["inputTokens"], unattributed["sessions"]) == (7, 3)
    assert by_agent["main"]["inputTokens"] == 8


def test_agents_is_empty_when_nothing_was_recorded_in_the_window(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _insert_for_agents(
        db, ("agent:main:webchat:a", "main", "m", 5, 1, 0.5, _ms("2026-11-01T10:00:00+00:00"))
    )
    result = tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 2), tz=UTC)
    assert result is not None
    assert result["agents"] == []
    assert result["models"] == []


def test_recorded_calls_carry_the_agent_parsed_from_the_session_key(tmp_path: Path) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    _add(tracker, "agent:coder:webchat:x", input_tokens=5)
    _add(tracker, "agent:main:webchat:y", input_tokens=7)
    today = datetime.now(UTC).date()

    result = tracker.daily_usage(start=today - timedelta(days=1), end=today, tz=UTC)

    assert result is not None
    assert {a["agentId"]: a["inputTokens"] for a in result["agents"]} == {"coder": 5, "main": 7}


def test_recorded_since_is_none_before_the_first_row(tmp_path: Path) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    result = tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 1), tz=UTC)
    assert result is not None
    assert result["recordedSince"] is None
    assert result["days"] == [
        {
            "date": "2026-12-01",
            "inputTokens": 0,
            "outputTokens": 0,
            "cacheReadTokens": 0,
            "cacheWriteTokens": 0,
            "totalTokens": 0,
            "costUsd": 0.0,
            "modelCalls": 0,
            "missedCalls": False,
        }
    ]


def test_a_history_file_from_main_keeps_its_rows(tmp_path: Path) -> None:
    """Upgrade: a usage_records file in main's shape opens with its rows intact."""
    db = tmp_path / "usage.db"
    conn = sqlite3.connect(db)
    with conn:
        conn.execute(_MAIN_SCHEMA)
    conn.close()
    _insert(db, (SESSION, "m", 7, 1, 0.5, _ms("2026-12-01T09:00:00+00:00")))

    tracker = UsageTracker(db_path=str(db))
    _add(tracker, input_tokens=3)
    result = tracker.daily_usage(start=date(2026, 12, 1), end=date(2026, 12, 1), tz=UTC)

    assert result is not None and result["days"][0]["inputTokens"] == 7
    assert _count(db) == 2
    conn = sqlite3.connect(db)
    indexes = {row[1] for row in conn.execute("PRAGMA index_list(usage_records)")}
    conn.close()
    assert "idx_usage_records_created_at" in indexes


def test_query_usage_answers_one_row_per_session_and_model(tmp_path: Path) -> None:
    """``usage.cost`` must not grow by one row per model call forever."""
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    for _ in range(3):
        _add(tracker, input_tokens=10, billed_cost=0.1)
    _add(tracker, model_id="other-model", input_tokens=1)

    rows = tracker.query_usage(session_key=SESSION)

    assert sorted((r["model"], r["inputTokens"]) for r in rows) == [
        ("other-model", 1),
        ("test-model", 30),
    ]
    assert next(r for r in rows if r["model"] == "test-model")["billedCostUsd"] == pytest.approx(
        0.3
    )


def _day_of(tracker: UsageTracker, ms: int | None = None) -> dict[str, Any]:
    """``daily_usage`` for the UTC day of ``ms`` (default: now)."""
    at = datetime.now(UTC) if ms is None else datetime.fromtimestamp(ms / 1000, UTC)
    result = tracker.daily_usage(start=at.date(), end=at.date(), tz=UTC)
    assert result is not None
    (day,) = result["days"]
    return day


def _fail_writes(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """While ``down`` is true, no write of the history file succeeds."""
    state = {"down": True}
    real_connect = sqlite3.connect

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        writer = threading.current_thread().name == "usage-records-writer"
        if state["down"] and writer:
            raise sqlite3.OperationalError("database or disk is full")
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(usage_module.sqlite3, "connect", connect)
    return state


def test_a_day_whose_calls_could_not_be_written_is_told_from_a_day_without_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _insert(db, (SESSION, "m", 1, 1, 0.1, _ago_ms(3)))
    _fail_writes(monkeypatch)

    _add(tracker)
    assert tracker.flush_records()

    # The gateway that lost them says so even while nothing can be written.
    lost = _day_of(tracker)
    assert (lost["missedCalls"], lost["modelCalls"]) == (True, 0)
    quiet = _day_of(tracker, _ago_ms(1))
    assert (quiet["missedCalls"], quiet["modelCalls"]) == (False, 0)


def test_missed_calls_are_remembered_across_a_restart_once_writes_work_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _insert(db, (SESSION, "m", 1, 1, 0.1, _ago_ms(3)))
    writes = _fail_writes(monkeypatch)
    _add(tracker)
    assert tracker.flush_records()

    writes["down"] = False
    assert tracker.close()  # no later call: the stop itself writes it down

    assert _day_of(UsageTracker(db_path=str(db)))["missedCalls"] is True


def test_missed_calls_are_written_down_without_another_call_or_a_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    writer = tracker._records
    assert writer is not None
    writer._IDLE_EXIT_S = 0.01  # type: ignore[misc]
    writes = _fail_writes(monkeypatch)
    _add(tracker)
    assert tracker.flush_records()
    thread = writer._thread
    assert thread is not None  # kept while something is left to write down

    writes["down"] = False
    thread.join(5)
    assert not thread.is_alive()
    assert _day_of(UsageTracker(db_path=str(db)))["missedCalls"] is True


def test_a_day_with_some_calls_missed_keeps_the_figures_it_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    writes = _fail_writes(monkeypatch)
    _add(tracker)
    assert tracker.flush_records()
    writes["down"] = False
    _add(tracker)
    assert tracker.flush_records()

    day = _day_of(tracker)
    assert (day["missedCalls"], day["modelCalls"], day["costUsd"]) == (True, 1, 0.5)


def test_a_missed_call_marks_the_callers_local_day(tmp_path: Path) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    assert tracker._records is not None
    with tracker._records._lock:
        tracker._records._note_missed([(_ms("2026-12-01T23:50:00+00:00"),)])

    def missed(tz: Any) -> list[str]:
        result = tracker.daily_usage(start=date(2026, 11, 30), end=date(2026, 12, 3), tz=tz)
        assert result is not None
        return [d["date"] for d in result["days"] if d["missedCalls"]]

    assert missed(UTC) == ["2026-12-01"]
    assert missed(ZoneInfo("Europe/Berlin")) == ["2026-12-02"]
    tracker.close()
    assert missed(ZoneInfo("Europe/Berlin")) == ["2026-12-02"]


def test_a_history_file_without_the_missed_table_still_answers(tmp_path: Path) -> None:
    """The table is missing when it could not be created at start (a locked file)."""
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("DROP TABLE missed_usage_records")
    conn.close()
    _add(tracker)
    assert tracker.flush_records()
    day = _day_of(tracker)
    assert (day["missedCalls"], day["modelCalls"]) == (False, 1)


def test_missed_calls_past_the_retention_are_forgotten(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db), retention_days=30)
    assert tracker._records is not None
    with tracker._records._lock:
        tracker._records._note_missed([(_ago_ms(40),), (_ago_ms(5),)])
    _add(tracker)
    tracker.close()
    conn = sqlite3.connect(db)
    slots = [r[0] for r in conn.execute("SELECT slot FROM missed_usage_records")]
    conn.close()
    assert [slot > _ago_ms(30) // usage_module._DAY_SLOT_MS for slot in slots] == [True]


# ── Calls only the budget ledger knows of ────────────────────────────────────


def _ledger_gap(tmp_path: Path, spend: dict[str, float], *rows: tuple[str, float]) -> UsageTracker:
    """A history with *rows* (time, cost), and a ledger with *spend* per UTC day.

    The first row is at 2026-12-01 12:00 UTC. What the ledger has on top was
    spent by a version that writes the ledger and no history.
    """
    ledger = tmp_path / "spend_ledger.db"
    older = UsageTracker(ledger_db_path=str(ledger))
    for day, cost in spend.items():
        older._persist_ledger(day, (("gateway", "global"), ("agent", "main")), SESSION, cost)
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"), ledger_db_path=str(ledger))
    _insert(
        tmp_path / "usage.db",
        *[
            (SESSION, "m", 1, 1, cost, _ms(at))
            for at, cost in (("2026-12-01T12:00:00+00:00", 0.1), *rows)
        ],
    )
    return tracker


def _missed_days(tracker: UsageTracker, tz: Any = UTC) -> list[str]:
    result = tracker.daily_usage(start=date(2026, 11, 29), end=date(2026, 12, 6), tz=tz)
    assert result is not None
    return [day["date"][5:] for day in result["days"] if day["missedCalls"]]


def test_a_day_an_older_version_ran_on_is_not_a_day_without_calls(tmp_path: Path) -> None:
    tracker = _ledger_gap(
        tmp_path,
        # 11-30 and 12-01: before the history, and the day it began on.
        {"2026-11-30": 3.0, "2026-12-01": 2.0, "2026-12-03": 0.4, "2026-12-05": 0.3},
        ("2026-12-05T09:00:00+00:00", 0.1),
        ("2026-12-05T10:00:00+00:00", 0.2),
    )

    assert _missed_days(tracker) == ["12-03"]
    assert tracker.missed_calls() is True
    assert tracker.missed_calls(start_date="2026-12-03", end_date="2026-12-03") is True
    assert tracker.missed_calls(end_date="2026-12-02") is False
    assert tracker.missed_calls(start_date="2026-12-04") is False


def test_a_day_the_older_version_ran_part_of_is_incomplete(tmp_path: Path) -> None:
    tracker = _ledger_gap(tmp_path, {"2026-12-03": 0.5}, ("2026-12-03T20:00:00+00:00", 0.1))
    assert _missed_days(tracker) == ["12-03"]


def test_in_another_zone_only_a_day_without_rows_is_marked(tmp_path: Path) -> None:
    """The ledger has the UTC day alone: 12-03 is part of two days in Jakarta."""
    jakarta = timezone(timedelta(hours=7))
    tracker = _ledger_gap(tmp_path, {"2026-12-03": 0.5})
    assert _missed_days(tracker, jakarta) == ["12-03", "12-04"]
    # Noon UTC on 12-04 is 12-04 there too: that day has figures of its own.
    _insert(tmp_path / "usage.db", (SESSION, "m", 1, 1, 0.1, _ms("2026-12-04T12:00:00+00:00")))
    assert _missed_days(tracker, jakarta) == ["12-03"]


def test_a_call_at_midnight_with_its_row_on_the_next_day_is_not_lost(tmp_path: Path) -> None:
    tracker = _ledger_gap(tmp_path, {"2026-12-03": 0.5}, ("2026-12-04T00:00:00.004+00:00", 0.5))
    assert _missed_days(tracker) == []


def test_calls_that_were_recorded_are_not_lost(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db), ledger_db_path=str(tmp_path / "spend_ledger.db"))
    _insert(db, (SESSION, "m", 1, 1, 0.1, _ago_ms(3)))
    for n in range(1, 40):
        _add(tracker, billed_cost=0.1 / n)
    day = _day_of(tracker)
    assert (day["missedCalls"], day["modelCalls"]) == (False, 39)
    assert tracker.missed_calls() is False


def test_rows_still_waiting_are_not_lost(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db), ledger_db_path=str(tmp_path / "spend_ledger.db"))
    _insert(db, (SESSION, "m", 1, 1, 0.1, _ago_ms(3)))
    writer = tracker._records
    assert writer is not None
    release = threading.Event()
    real_write = writer._write

    def stalled_write(batch: list[tuple[Any, ...]]) -> None:
        release.wait(30)
        real_write(batch)

    writer._write = stalled_write  # type: ignore[method-assign]
    _add(tracker)
    try:
        assert _day_of(tracker)["missedCalls"] is False
        assert tracker.missed_calls() is False
    finally:
        release.set()
    assert tracker.flush_records(timeout=30)
    assert _day_of(tracker)["missedCalls"] is False


def test_an_unreadable_ledger_leaves_the_history_readable(tmp_path: Path) -> None:
    tracker = _ledger_gap(tmp_path, {"2026-12-03": 0.5})
    conn = sqlite3.connect(tmp_path / "spend_ledger.db")
    with conn:
        conn.execute("DROP TABLE spend_ledger")
    conn.close()
    assert _missed_days(tracker) == []
    assert tracker.missed_calls() is False


def test_an_idle_writer_thread_exits_and_the_next_row_restarts_it(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    writer = tracker._records
    assert writer is not None
    writer._IDLE_EXIT_S = 0.01  # type: ignore[misc]

    _add(tracker)
    first = writer._thread
    assert first is not None
    first.join(5)
    assert not first.is_alive() and writer._thread is None

    _add(tracker)
    assert tracker.flush_records()
    assert _count(db) == 2


def test_a_failed_thread_start_is_retried_by_the_next_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    writer = tracker._records
    assert writer is not None
    real_start = threading.Thread.start
    calls = 0

    def start_once_fails(self: threading.Thread) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("can't start new thread")
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", start_once_fails)
    _add(tracker)  # logged, never raised
    assert writer._thread is None
    assert tracker.flush_records(timeout=0.05)  # nothing left waiting
    assert _day_of(tracker)["missedCalls"] is True

    _add(tracker)
    assert tracker.flush_records()
    assert _count(db) == 1


def test_a_full_queue_drops_its_oldest_rows(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    writer = tracker._records
    assert writer is not None
    writer._MAX_QUEUED = 3  # type: ignore[misc]
    release = threading.Event()
    real_write = _UsageRecordWriter._write

    def stalled_write(self: _UsageRecordWriter, batch: list[tuple[Any, ...]]) -> None:
        release.wait(5)
        real_write(self, batch)

    writer._write = stalled_write.__get__(writer)  # type: ignore[method-assign]
    _add(tracker, input_tokens=1)  # taken by the stalled writer
    assert not tracker.flush_records(timeout=0.05)
    for n in range(2, 7):
        _add(tracker, input_tokens=n)
    assert len(writer._rows) == 3 and writer._dropped == 2
    release.set()
    assert tracker.flush_records()

    conn = sqlite3.connect(db)
    kept = [r[0] for r in conn.execute("SELECT input_tokens FROM usage_records ORDER BY id")]
    conn.close()
    assert kept == [1, 4, 5, 6]
    assert _day_of(tracker)["missedCalls"] is True


def test_close_reports_rows_it_could_not_write_in_time(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    writer = tracker._records
    assert writer is not None
    release = threading.Event()
    real_write = _UsageRecordWriter._write

    def stalled_write(self: _UsageRecordWriter, batch: list[tuple[Any, ...]]) -> None:
        release.wait(5)
        real_write(self, batch)

    writer._write = stalled_write.__get__(writer)  # type: ignore[method-assign]
    _add(tracker)
    assert not tracker.flush_records(timeout=0.05)
    _add(tracker)  # queued behind the stalled batch
    assert tracker.close(timeout=0.05) is False
    release.set()
    thread = writer._thread
    if thread is not None:
        thread.join(5)
    # The writer drains what was queued before close, then stops.
    assert _count(db) == 2


def test_the_first_dropped_row_is_logged_outside_the_lock_even_just_after_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agentos.engine.usage as usage_module

    writer = _UsageRecordWriter(str(tmp_path / "usage.db"))
    writer._MAX_QUEUED = 1  # type: ignore[misc]
    writer._thread = threading.current_thread()  # a busy writer: nothing new is started
    # A host up for five seconds: the monotonic clock is still under a minute.
    monkeypatch.setattr(usage_module, "time", SimpleNamespace(monotonic=lambda: 5.0))
    warned: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        usage_module,
        "log",
        SimpleNamespace(warning=lambda event, **kw: warned.append((event, writer._lock.locked()))),
    )

    writer.submit(("a", 0))
    writer.submit(("b", 0))  # drops "a"

    assert list(writer._rows) == [("b", 0)]
    assert warned == [("usage_tracker.usage_record_queue_full", False)]


# The writer thread is meant to die here; pytest reports that as a warning.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_writer_killed_mid_batch_leaves_flush_idle_and_the_next_row_restarts_it(
    tmp_path: Path,
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    writer = tracker._records
    assert writer is not None
    real_write = _UsageRecordWriter._write
    calls = 0

    def dies_once(self: _UsageRecordWriter, batch: list[tuple[Any, ...]]) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise SystemExit  # past ``_write``'s ``except Exception``
        real_write(self, batch)

    writer._write = dies_once.__get__(writer)  # type: ignore[method-assign]
    _add(tracker)
    assert tracker.flush_records(timeout=2)
    assert _day_of(tracker)["missedCalls"] is True
    first = writer._thread
    if first is not None:
        first.join(5)
    assert writer._thread is None

    _add(tracker)
    # This flush includes SQLite setup on the restarted thread.
    assert tracker.flush_records(timeout=30)
    assert _count(db) == 1


def _rows_behind_a_stalled_write(
    tracker: UsageTracker, rows: int, dies: Callable[[str, int], bool]
) -> tuple[_UsageRecordWriter, threading.Thread, list[str]]:
    """One row is being written, *rows* more wait, two to a batch, and the writer goes on.

    ``dies(step, n)`` says whether the writer's n-th ``_write`` or ``_save_missed`` raises
    something past ``Exception``.
    """
    writer = tracker._records
    assert writer is not None
    writer._BATCH = 2  # type: ignore[misc]
    taken, release = threading.Event(), threading.Event()
    steps: list[str] = []

    def wrap(step: str) -> None:
        real = getattr(writer, step)

        def wrapped(*args: Any) -> None:
            steps.append(step)
            taken.set()
            release.wait(30)
            if dies(step, steps.count(step)):
                raise SystemExit
            real(*args)

        setattr(writer, step, wrapped)

    wrap("_write")
    wrap("_save_missed")
    _add(tracker)
    assert taken.wait(30)
    for _ in range(rows):
        _add(tracker)
    thread = writer._thread
    assert thread is not None
    release.set()
    return writer, thread, steps


@pytest.mark.parametrize("ends", ["flush", "close"])
def test_rows_behind_a_killed_write_are_written_without_another_row(
    tmp_path: Path, ends: str
) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    writer, _, _ = _rows_behind_a_stalled_write(
        tracker, 5, lambda step, n: step == "_write" and n == 2
    )
    assert writer.flush(30) if ends == "flush" else writer.close(30)
    assert _count(tmp_path / "usage.db") == 4  # the killed batch of two is lost
    assert _day_of(tracker)["missedCalls"] is True


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_writer_killed_at_every_batch_comes_to_an_end(tmp_path: Path) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    writer, first, steps = _rows_behind_a_stalled_write(tracker, 5, lambda step, n: True)
    assert writer.flush(30)
    first.join(30)
    assert writer._thread is None
    assert steps == ["_write"] * 4
    assert _day_of(tracker)["missedCalls"] is True


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_writer_killed_after_a_write_goes_on_and_starts_again(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    writer, first, _ = _rows_behind_a_stalled_write(
        tracker, 5, lambda step, n: step == "_save_missed" and n in (1, 4)
    )
    assert writer.flush(30)
    assert _count(db) == 6
    first.join(30)
    _add(tracker)
    assert writer.flush(30)
    assert _count(db) == 7


class _BrokenLog:
    """A log whose every line, or only the first, fails (stderr is a closed pipe, say)."""

    def __init__(self, error: type[BaseException], times: int) -> None:
        self._error, self._left = error, times

    def _line(self, *args: Any, **kwargs: Any) -> None:
        if self._left > 0:
            self._left -= 1
            raise self._error

    debug = info = warning = _line


_EVERY_TIME = 1_000


@pytest.mark.parametrize("ends", ["flush", "close"])
@pytest.mark.parametrize("error", [BrokenPipeError, SystemExit])
@pytest.mark.parametrize("times", [1, _EVERY_TIME])
def test_a_log_line_that_fails_holds_up_no_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ends: str,
    error: type[BaseException],
    times: int,
) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    monkeypatch.setattr(usage_module, "log", _BrokenLog(error, times))
    writer, _, _ = _rows_behind_a_stalled_write(
        tracker, 5, lambda step, n: step == "_write" and n == 2
    )
    assert writer.flush(30) if ends == "flush" else writer.close(30)
    assert _count(tmp_path / "usage.db") == 4  # the killed batch of two is lost


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_log_that_fails_with_every_write_leaves_a_writer_that_starts_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    monkeypatch.setattr(usage_module, "log", _BrokenLog(BrokenPipeError, _EVERY_TIME))
    writes = _fail_writes(monkeypatch)
    writer, first, steps = _rows_behind_a_stalled_write(tracker, 5, lambda step, n: False)
    assert writer.flush(30)
    first.join(30)
    assert (writer._thread, steps.count("_write")) == (None, 4)
    writes["down"] = False
    _add(tracker)
    assert writer.flush(30)
    assert _count(db) == 1


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_prune_whose_log_line_fails_holds_up_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db), retention_days=30)
    _insert(db, (SESSION, "m", 1, 1, 0.0, _ago_ms(60)))
    monkeypatch.setattr(usage_module, "log", _BrokenLog(BrokenPipeError, _EVERY_TIME))
    writer, _, _ = _rows_behind_a_stalled_write(tracker, 5, lambda step, n: False)
    assert writer.flush(30)
    assert _count(db) == 6  # the old one is gone
    _add(tracker)
    assert writer.flush(30)
    assert _count(db) == 7


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_writer_that_ends_with_rows_waiting_all_the_same_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))

    def no_memory(*args: Any) -> None:
        raise MemoryError

    with monkeypatch.context() as patch:
        patch.setattr(usage_module, "suppress", no_memory)
        writer, first, _ = _rows_behind_a_stalled_write(
            tracker, 5, lambda step, n: step == "_write" and n == 1
        )
        first.join(30)
        assert not first.is_alive()
    assert writer._thread is None
    assert not writer.flush(0.05)
    _add(tracker)
    assert writer.flush(30)
    assert _count(tmp_path / "usage.db") == 6


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_row_that_comes_as_the_writer_ends_is_written(tmp_path: Path) -> None:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    writer = tracker._records
    assert writer is not None
    real_lock, real_write = writer._lock, writer._write
    killed, queued = threading.Event(), threading.Event()

    class Lock:
        """Queues a row as soon as the writer lets go of it after its write was killed."""

        def __enter__(self) -> None:
            real_lock.acquire()

        def __exit__(self, *exc: object) -> None:
            real_lock.release()
            if killed.is_set() and threading.current_thread() is first:
                killed.clear()
                _add(tracker)
                queued.set()

    first: threading.Thread | None = None

    def dies(batch: list[tuple[Any, ...]]) -> None:
        nonlocal first
        first = threading.current_thread()
        writer._write = real_write  # type: ignore[method-assign]
        killed.set()
        raise SystemExit

    writer._write = dies  # type: ignore[method-assign]
    writer._lock = Lock()  # type: ignore[assignment]
    _add(tracker)
    assert queued.wait(30)
    assert writer.flush(30)
    assert _count(tmp_path / "usage.db") == 1
    # The one that ended does not forget the one that the row started.
    assert first is not None
    first.join(30)
    assert writer._thread not in (None, first)


def test_the_file_is_waited_for_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """At the insert, not at the change to WAL too: 5 seconds in all."""
    real_connect = sqlite3.connect
    waits: list[Any] = []

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)
        if threading.current_thread().name == "usage-records-writer":
            waits.append(kwargs.get("timeout"))
            conn.set_trace_callback(waits.append)
        return conn

    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    monkeypatch.setattr(usage_module.sqlite3, "connect", connect)
    _add(tracker)
    assert tracker.flush_records(timeout=30)
    assert waits[0] == 0.0
    steps = ["journal_mode=WAL", "busy_timeout=5000", "INSERT INTO usage_records"]
    found = [step for sql in waits[1:] for step in steps if step in sql]
    assert found == steps


def test_the_first_row_of_a_new_file_waits_for_another_write(tmp_path: Path) -> None:
    """SQLite does not wait to put a file in WAL mode while another write is under way."""
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    other = sqlite3.connect(db, isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        _add(tracker)
        assert not tracker.flush_records(timeout=0.2)
        other.execute("COMMIT")
        assert tracker.flush_records(timeout=30)
        assert _count(db) == 1
        assert _day_of(tracker)["missedCalls"] is False
        # The next batch puts it in WAL mode.
        _add(tracker)
        assert tracker.flush_records(timeout=30)
        assert other.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    finally:
        other.close()
    assert _count(db) == 2


def test_recorded_since_is_the_first_row_and_raises_on_an_unreadable_file(
    tmp_path: Path,
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    assert tracker.recorded_since() is None
    _insert(db, (SESSION, "m", 1, 1, 0.0, 2_000), (SESSION, "m", 1, 1, 0.0, 1_000))
    assert tracker.recorded_since() == 1_000

    # Unreadable, but not corrupt (that case is moved aside, see
    # test_usage_records_corrupt.py): the table is gone from a good file.
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("DROP TABLE usage_records")
    conn.close()
    with pytest.raises(sqlite3.DatabaseError):
        tracker.recorded_since()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["usage.db"]


def test_a_corrupt_usage_db_is_quarantined_at_init_and_replaced(
    tmp_path: Path,
) -> None:
    """Item 5 of #4163: detect it, move it aside, start fresh, say so once.

    The probe catches the bad header before SQLite can discard the WAL
    sidecars; the shared recovery (#4597) then moves all three files
    aside untouched -- never deleted -- and the fresh file answers
    writes and reads instead of erroring on every batch.
    """
    import structlog.testing

    db = tmp_path / "usage.db"
    garbage = b"not a database" * 100
    db.write_bytes(garbage)
    Path(f"{db}-wal").write_bytes(b"wal-bytes")
    Path(f"{db}-shm").write_bytes(b"shm-bytes")

    with structlog.testing.capture_logs() as logs:
        tracker = UsageTracker(db_path=str(db))

    quarantined = sorted(tmp_path.glob("usage.db.corrupt-*"))
    assert len(quarantined) == 3  # the db plus its -wal and -shm sidecars
    main = [p for p in quarantined if not p.name.endswith(("-wal", "-shm"))]
    assert len(main) == 1
    assert main[0].read_bytes() == garbage
    assert Path(f"{main[0]}-wal").read_bytes() == b"wal-bytes"
    assert Path(f"{main[0]}-shm").read_bytes() == b"shm-bytes"

    said = [entry for entry in logs if entry["event"] == "usage_tracker.corrupt_db_moved_aside"]
    assert len(said) == 1
    assert said[0]["log_level"] == "warning"
    assert said[0]["moved_to"] == str(main[0])

    # The fresh file takes rows and answers the reads that used to fail.
    _add(tracker)
    assert tracker.flush_records()
    assert _count(db) == 1
    assert tracker.recorded_since() is not None
    assert [row["sessionKey"] for row in tracker.query_usage()] == [SESSION]
    today = datetime.now(UTC).date()
    daily = tracker.daily_usage(start=today, end=today, tz=UTC)
    assert daily is not None and daily["totals"]["modelCalls"] == 1

    # A second init over the healthy fresh file quarantines nothing more.
    UsageTracker(db_path=str(db))
    assert sorted(tmp_path.glob("usage.db.corrupt-*")) == quarantined


def test_a_truncated_usage_db_is_quarantined_at_init(tmp_path: Path) -> None:
    """Valid header, damaged interior: the probe, not the header, catches it."""
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    for _ in range(50):
        _add(tracker)
    assert tracker.flush_records()
    assert tracker.close()
    truncated = db.read_bytes()[: db.stat().st_size // 2]
    db.write_bytes(truncated)

    tracker = UsageTracker(db_path=str(db))

    quarantined = list(tmp_path.glob("usage.db.corrupt-*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_bytes() == truncated
    assert tracker.recorded_since() is None  # fresh file, empty history
    _add(tracker)
    assert tracker.flush_records()
    assert _count(db) == 1


def test_an_interior_damaged_usage_db_of_the_same_size_is_quarantined_at_init(
    tmp_path: Path,
) -> None:
    """Same size, valid header, one b-tree page header destroyed.

    Unlike truncation nothing about the file's length or header gives the
    damage away, so this pins the ``quick_check`` half of the probe: the
    damaged bytes are moved aside exactly as they were and a fresh file
    takes over.
    """
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    assert tracker.close()
    _insert(db, *[(SESSION, "m", 1, 1, 0.0, 1_000 + i) for i in range(2_000)])
    original = db.read_bytes()
    page_size = int.from_bytes(original[16:18], "big")
    if page_size == 1:  # the header encodes 65536 as 1
        page_size = 65_536
    # A b-tree page well past the schema page: 0x02/0x05 interior, 0x0a/0x0d leaf.
    damaged_page = next(
        page
        for page in range(3, len(original) // page_size)
        if original[page * page_size] in (0x02, 0x05, 0x0A, 0x0D)
    )
    damaged = bytearray(original)
    damaged[damaged_page * page_size] = 0xFF
    assert len(damaged) == len(original)
    assert damaged[:16] == original[:16] == b"SQLite format 3\x00"
    db.write_bytes(damaged)

    tracker = UsageTracker(db_path=str(db))

    quarantined = list(tmp_path.glob("usage.db.corrupt-*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_bytes() == bytes(damaged)
    assert quarantined[0].stat().st_size == len(original)
    assert tracker.recorded_since() is None  # fresh file, empty history
    _add(tracker)
    assert tracker.flush_records()
    assert _count(db) == 1


@pytest.mark.parametrize(
    "detail",
    [
        "disk I/O error",
        "*** in database main ***\nPage 35: unable to get the page. error code=266",
        "*** in database main ***\nTree 2 page 2: btreeInitPage() returns error code 10",
    ],
)
def test_a_quick_check_io_error_at_init_does_not_move_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    """``quick_check`` reports I/O trouble as a row, not by raising.

    That row is not corruption: the disk may be transiently unreadable
    while the file itself is healthy, so init logs the failure and leaves
    every byte where it was instead of moving a good history aside.
    """
    import structlog.testing

    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _add(tracker)
    assert tracker.flush_records()
    assert tracker.close()
    original = db.read_bytes()

    class _IoErrorConnection:
        def execute(self, sql: str) -> SimpleNamespace:
            assert "quick_check" in sql
            return SimpleNamespace(fetchall=lambda: [(detail,)])

        def close(self) -> None:
            pass

    monkeypatch.setattr(usage_module.sqlite3, "connect", lambda _path: _IoErrorConnection())
    with structlog.testing.capture_logs() as logs:
        tracker = UsageTracker(db_path=str(db))
    monkeypatch.undo()
    tracker.close()

    assert db.read_bytes() == original
    assert _count(db) == 1
    assert list(tmp_path.glob("usage.db.corrupt-*")) == []
    assert [entry["event"] for entry in logs] == ["usage_tracker.db_init_failed"]


def test_quick_check_io_detail_is_told_apart_from_corruption() -> None:
    from agentos.engine.usage import _quick_check_detail_is_io_error

    assert _quick_check_detail_is_io_error("disk I/O error")
    assert _quick_check_detail_is_io_error(
        "*** in database main ***\nPage 35: unable to get the page. error code=266"
    )
    # The same wording with a corruption code is corruption, not I/O.
    assert not _quick_check_detail_is_io_error(
        "*** in database main ***\nPage 35: unable to get the page. error code=11"
    )
    assert not _quick_check_detail_is_io_error(
        "*** in database main ***\nTree 2 page 2: btreeInitPage() returns error code 11"
    )
    assert not _quick_check_detail_is_io_error("database disk image is malformed")
    assert not _quick_check_detail_is_io_error("*** in database main ***\nPage 3: never used")


def _recoverable_snapshot(tmp_path: Path, kind: str) -> Path:
    """A usage.db whose header is torn but whose sidecar can still recover it.

    The snapshot is copied out from under a live connection, the way a
    crash leaves it: for ``wal`` a committed transaction (page 1 included,
    via ``user_version``) sits in the ``-wal``; for ``journal`` an
    uncommitted one sits in a hot ``-journal`` holding the original pages.
    The main file's header is then mangled, which SQLite's own recovery
    undoes on open -- if the probe lets it open the file.
    """
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = source_dir / "usage.db"
    tracker = UsageTracker(db_path=str(source))
    assert tracker.close()
    _insert(source, *[("s" * 200, "original", 1, 1, 0.0, 1_000 + i) for i in range(1_000)])

    target_dir = tmp_path / "target"
    target_dir.mkdir()
    target = target_dir / "usage.db"
    conn = sqlite3.connect(source)
    try:
        if kind == "wal":
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA user_version=42")
            conn.execute("UPDATE usage_records SET model='recovered'")
            conn.commit()
            shutil.copyfile(source, target)
            shutil.copyfile(f"{source}-wal", f"{target}-wal")
        else:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA cache_size=10")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("PRAGMA user_version=42")
            conn.execute("UPDATE usage_records SET model='uncommitted'")
            shutil.copyfile(source, target)
            shutil.copyfile(f"{source}-journal", f"{target}-journal")
            conn.rollback()
    finally:
        conn.close()

    torn = bytearray(target.read_bytes())
    torn[:16] = b"not a database!!"
    target.write_bytes(torn)
    return target


@pytest.mark.parametrize(("kind", "model"), [("wal", "recovered"), ("journal", "original")])
def test_a_recoverable_usage_db_is_not_moved_aside_at_init(
    tmp_path: Path, kind: str, model: str
) -> None:
    """A torn header with a live WAL/hot journal is SQLite's to recover.

    The header probe must not pre-empt that recovery and move a database
    SQLite would have restored -- WAL replay for the committed change,
    journal rollback for the uncommitted one -- header and rows included.
    """
    db = _recoverable_snapshot(tmp_path, kind)

    tracker = UsageTracker(db_path=str(db))

    assert list(db.parent.glob("usage.db.corrupt-*")) == []
    assert db.read_bytes()[:16] == b"SQLite format 3\x00"
    assert _count(db) == 1_000
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT DISTINCT model FROM usage_records").fetchall() == [(model,)]
    finally:
        conn.close()
    assert tracker.recorded_since() == 1_000
    _add(tracker)
    assert tracker.flush_records()
    assert _count(db) == 1_001
    tracker.close()


def test_a_healthy_usage_db_is_left_alone_at_init(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    _add(tracker)
    assert tracker.flush_records()

    UsageTracker(db_path=str(db))

    assert _count(db) == 1
    assert list(tmp_path.glob("usage.db.corrupt-*")) == []


def test_an_unopenable_usage_db_path_is_not_moved_aside(tmp_path: Path) -> None:
    """A directory at the db path is a setup error, not corruption."""
    db = tmp_path / "usage.db"
    db.mkdir()

    UsageTracker(db_path=str(db))  # logged and carried on, never raised

    assert db.is_dir()
    assert list(tmp_path.glob("usage.db.corrupt-*")) == []


def test_only_corruption_class_errors_quarantine() -> None:
    """Locked/busy and unopenable files must never be moved aside."""
    from agentos.engine.usage import _is_corrupt_db_error

    assert _is_corrupt_db_error(sqlite3.DatabaseError("file is not a database"))
    assert _is_corrupt_db_error(sqlite3.DatabaseError("database disk image is malformed"))
    coded = sqlite3.DatabaseError("anything")
    coded.sqlite_errorcode = 11  # SQLITE_CORRUPT
    assert _is_corrupt_db_error(coded)

    assert not _is_corrupt_db_error(sqlite3.OperationalError("database is locked"))
    assert not _is_corrupt_db_error(sqlite3.OperationalError("database table is locked"))
    assert not _is_corrupt_db_error(sqlite3.OperationalError("unable to open database file"))
    assert not _is_corrupt_db_error(sqlite3.OperationalError("no such column: created_at"))


def test_the_probe_error_classifies_as_corruption() -> None:
    """The init probe hands its finding to the shared recovery (#4597).

    ``_CorruptDbRecovery.recover`` only moves a file for corruption-class
    errors, so the probe's own error must classify like SQLite's report;
    that is also what keeps init moves under the same per-process cap.
    """
    from agentos.engine.usage import _CorruptUsageDbError, _is_corrupt_db_error

    assert _is_corrupt_db_error(_CorruptUsageDbError("file is not a database (bad header)"))
    assert _is_corrupt_db_error(_CorruptUsageDbError("*** in database main ***"))
