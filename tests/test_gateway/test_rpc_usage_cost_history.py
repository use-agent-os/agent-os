"""``usage.cost`` over the per-call history: empty filters, agent scope, dates."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli.main import app
from agentos.engine.usage import UsageTracker
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.rpc import RpcHandlerError
from agentos.gateway.rpc_usage import _handle_usage_cost

YESTERDAY_MS = int((datetime.now(UTC) - timedelta(days=1)).timestamp() * 1000)
TODAY = datetime.now(UTC).date().isoformat()


class _Sessions:
    """A session store whose lifetime totals must never leak into a recorded answer."""

    async def list_sessions(self, **kwargs: Any) -> list[dict[str, Any]]:
        if kwargs.get("offset"):
            return []
        return [
            {"session_key": "agent:main:webchat:a", "agent_id": "main", "input_tokens": 9999},
            {"session_key": "agent:other:webchat:b", "agent_id": "other", "input_tokens": 9999},
        ]


def _tracker(tmp_path: Path, *rows: tuple[str, str]) -> UsageTracker:
    """Rows of (session_key, agent_id), all recorded yesterday."""
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    conn = sqlite3.connect(db)
    with conn:
        conn.executemany(
            "INSERT INTO usage_records (session_key, agent_id, model, provider, input_tokens,"
            " output_tokens, cost_usd, created_at) VALUES (?, ?, 'm', 'p', 10, 1, 0.5, ?)",
            [(key, agent, YESTERDAY_MS) for key, agent in rows],
        )
    conn.close()
    return tracker


def _ctx(tracker: Any, agent: AgentBinding | None = None) -> Any:
    return SimpleNamespace(
        usage_tracker=tracker, session_manager=_Sessions(), access=SimpleNamespace(agent=agent)
    )


def _keys(result: dict[str, Any]) -> list[str]:
    return [row["sessionKey"] for row in result["breakdown"]]


async def test_a_date_range_with_no_rows_is_an_empty_answer(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    result = await _handle_usage_cost({"startDate": TODAY, "endDate": TODAY}, _ctx(tracker))
    assert result == {
        "breakdown": [],
        "totalCostUsd": 0.0,
        "source": "records",
        "recordedSince": YESTERDAY_MS,
        "missedCalls": False,
        "truncated": False,
        "limit": 500,
    }


async def test_an_agent_with_no_rows_never_gets_lifetime_totals(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    result = await _handle_usage_cost({"agentId": "other"}, _ctx(tracker))
    assert result["breakdown"] == [] and result["source"] == "records"


async def test_an_empty_history_still_falls_back_to_the_session_totals(tmp_path: Path) -> None:
    result = await _handle_usage_cost({}, _ctx(_tracker(tmp_path)))
    assert sorted(_keys(result)) == ["agent:main:webchat:a", "agent:other:webchat:b"]
    assert result["source"] == "session_totals" and result["recordedSince"] is None


async def test_an_unreadable_history_is_an_error_not_the_lifetime_totals(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    # Unreadable, but not corrupt: the table is gone from a good file.
    conn = sqlite3.connect(tmp_path / "usage.db")
    with conn:
        conn.execute("DROP TABLE usage_records")
    conn.close()
    with pytest.raises(RpcHandlerError) as caught:
        await _handle_usage_cost({"agentId": "other"}, _ctx(tracker))
    assert caught.value.code == "usage.history_unavailable"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["usage.db"]


async def test_a_corrupt_history_is_moved_aside_and_answers_like_a_new_install(
    tmp_path: Path,
) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    garbage = b"not a database" * 100
    (tmp_path / "usage.db").write_bytes(garbage)

    result = await _handle_usage_cost({}, _ctx(tracker))
    again = await _handle_usage_cost({}, _ctx(tracker))
    tracker.close()

    # The same answer as before the first recorded call, not an error.
    assert result["source"] == "session_totals" and result["recordedSince"] is None
    assert sorted(_keys(result)) == ["agent:main:webchat:a", "agent:other:webchat:b"]
    assert again == result
    (moved,) = [p for p in tmp_path.iterdir() if p.name.startswith("usage.db.corrupt-")]
    assert moved.read_bytes() == garbage


async def test_a_recognized_agent_reads_its_own_agents_usage_only(tmp_path: Path) -> None:
    tracker = _tracker(
        tmp_path, ("agent:main:webchat:a", "main"), ("agent:other:webchat:b", "other")
    )
    agent = AgentBinding(via="token", session_key="agent:other:webchat:b", agent_id="other")
    result = await _handle_usage_cost({}, _ctx(tracker, agent))
    assert _keys(result) == ["agent:other:webchat:b"]


async def test_an_agent_token_reads_its_own_session_totals_before_any_row(
    tmp_path: Path,
) -> None:
    agent = AgentBinding(via="token", session_key="agent:other:webchat:b", agent_id="other")
    result = await _handle_usage_cost({}, _ctx(_tracker(tmp_path), agent))
    assert _keys(result) == ["agent:other:webchat:b"]


@pytest.mark.parametrize(
    "agent",
    [
        # The user's own CLI while an agent's shell command runs.
        AgentBinding(via="window", session_key="agent:other:webchat:b"),
        AgentBinding(via="process", session_key="agent:other:webchat:b"),
        # A cron run's key names no agent; it must not be read as ``main``.
        AgentBinding(via="process", session_key="cron:nightly:run:1"),
        AgentBinding(via="token"),  # a token this gateway never minted
    ],
)
async def test_an_agent_binding_without_a_token_is_refused_not_narrowed(
    tmp_path: Path, agent: AgentBinding
) -> None:
    tracker = _tracker(
        tmp_path, ("agent:main:webchat:a", "main"), ("agent:other:webchat:b", "other")
    )
    with pytest.raises(RpcHandlerError) as caught:
        await _handle_usage_cost({}, _ctx(tracker, agent))
    assert caught.value.code == "usage.operator_required"


async def test_an_open_agent_shell_tells_the_user_how_to_get_the_report(tmp_path: Path) -> None:
    agent = AgentBinding(via="window", session_key="agent:other:webchat:b")
    with pytest.raises(RpcHandlerError) as caught:
        await _handle_usage_cost({}, _ctx(_tracker(tmp_path), agent))
    assert "shell command is running" in caught.value.message
    assert "Run it again once the command ends" in caught.value.message
    # The desktop app has no Usage page to send the user to.
    assert "desktop" not in caught.value.message


@pytest.mark.parametrize("name", ["key", "sessionKey", "session_key"])
async def test_an_agent_token_asking_for_another_agents_session_is_refused(
    tmp_path: Path, name: str
) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    agent = AgentBinding(via="token", agent_id="other")
    with pytest.raises(RpcHandlerError) as caught:
        await _handle_usage_cost({name: "agent:main:webchat:a"}, _ctx(tracker, agent))
    assert caught.value.code == "usage.operator_required"


async def test_an_agent_token_reads_its_own_session_by_key(tmp_path: Path) -> None:
    tracker = _tracker(
        tmp_path, ("agent:main:webchat:a", "main"), ("agent:other:webchat:b", "other")
    )
    agent = AgentBinding(via="token", agent_id="other")
    result = await _handle_usage_cost({"key": "agent:other:webchat:b"}, _ctx(tracker, agent))
    assert _keys(result) == ["agent:other:webchat:b"]


async def test_a_recognized_agent_asking_for_another_agent_is_refused(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    agent = AgentBinding(via="token", agent_id="other")
    with pytest.raises(RpcHandlerError) as caught:
        await _handle_usage_cost({"agentId": "main"}, _ctx(tracker, agent))
    assert caught.value.code == "usage.operator_required"


async def test_the_users_unbound_console_reads_every_agent(tmp_path: Path) -> None:
    tracker = _tracker(
        tmp_path, ("agent:main:webchat:a", "main"), ("agent:other:webchat:b", "other")
    )
    result = await _handle_usage_cost({}, _ctx(tracker, AgentBinding(via="unbound")))
    assert sorted(_keys(result)) == ["agent:main:webchat:a", "agent:other:webchat:b"]


@pytest.mark.parametrize(
    "params",
    [
        {"startDate": "0001-01-01"},
        {"endDate": "9999-12-31"},
        {"startDate": "20261202"},
        {"endDate": "2026-W49-3"},
        {"endDate": "yesterday"},
        {"endDate": "2026-12-02\n"},
        {"startDate": "\u0662\u0660\u0662\u0666-12-02"},  # Arabic-Indic digits
        {"startDate": ""},
        {"startDate": 0},
        {"endDate": False},
        {"endDate": []},
    ],
)
async def test_malformed_or_extreme_dates_are_invalid_input(
    tmp_path: Path, params: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        await _handle_usage_cost(params, _ctx(_tracker(tmp_path, ("agent:main:x", "main"))))


@pytest.mark.parametrize("day", ["1970-01-01", "9998-12-31"])
async def test_the_first_and_last_allowed_dates_are_accepted(tmp_path: Path, day: str) -> None:
    tracker = _tracker(tmp_path, ("agent:main:x", "main"))
    result = await _handle_usage_cost({"startDate": day, "endDate": day}, _ctx(tracker))
    assert result["breakdown"] == []


def _cli_against(tracker: UsageTracker, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def _run(fn: Any, **kwargs: Any) -> dict[str, Any]:
        import asyncio

        class _Client:
            async def usage_cost(self, params: dict[str, Any]) -> dict[str, Any]:
                sent.append(params)
                return await _handle_usage_cost(params, _ctx(tracker))

        return asyncio.run(fn(_Client()))

    monkeypatch.setattr("agentos.cli.cost_cmd.run_gateway_sync", _run)
    return sent


def test_agentos_cost_says_since_when_calls_are_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_against(_tracker(tmp_path, ("agent:main:webchat:a", "main")), monkeypatch)
    result = CliRunner().invoke(app, ["cost"])
    assert result.exit_code == 0, result.output
    first = datetime.fromtimestamp(YESTERDAY_MS / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")
    assert f"Recorded per model call since {first}" in " ".join(result.output.split())


def test_agentos_cost_says_when_it_shows_lifetime_session_totals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_against(_tracker(tmp_path), monkeypatch)
    result = CliRunner().invoke(app, ["cost"])
    assert result.exit_code == 0, result.output
    assert "Lifetime session totals" in result.output


def test_agentos_cost_for_today_before_any_call_today_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = _cli_against(_tracker(tmp_path, ("agent:main:webchat:a", "main")), monkeypatch)
    result = CliRunner().invoke(app, ["cost", "--start-date", TODAY, "--json"])

    assert result.exit_code == 0, result.output
    assert sent == [{"startDate": TODAY}]
    assert json.loads(result.output)["breakdown"] == []


async def test_cost_prefers_billing_per_call_within_a_model_group(tmp_path: Path) -> None:
    session = ("agent:main:webchat:a", "main")
    tracker = _tracker(tmp_path, session, session)
    conn = sqlite3.connect(tmp_path / "usage.db")
    try:
        with conn:
            conn.execute(
                "UPDATE usage_records SET billed_cost_usd = 0.2 "
                "WHERE rowid = (SELECT MIN(rowid) FROM usage_records)"
            )
    finally:
        conn.close()

    result = await _handle_usage_cost({}, _ctx(tracker))
    (row,) = result["breakdown"]
    assert result["totalCostUsd"] == row["costUsd"] == 0.7
    assert row["billedCostUsd"] == 0.2
    assert row["estimatedCostUsd"] == 1.0


async def test_the_session_totals_fallback_is_capped_too(tmp_path: Path) -> None:
    result = await _handle_usage_cost({"limit": 1}, _ctx(_tracker(tmp_path)))
    assert len(result["breakdown"]) == 1
    assert result["truncated"] is True
    assert result["source"] == "session_totals"


def _tracker_many(tmp_path: Path, count: int) -> UsageTracker:
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    conn = sqlite3.connect(tmp_path / "usage.db")
    with conn:
        conn.executemany(
            "INSERT INTO usage_records (session_key, agent_id, model, provider, input_tokens,"
            " output_tokens, cost_usd, created_at) VALUES (?, 'main', 'm', 'p', 10, 1, 0.5, ?)",
            [(f"agent:main:webchat:s{index}", YESTERDAY_MS + index) for index in range(count)],
        )
    conn.close()
    return tracker


async def test_usage_cost_limit_caps_rows_but_not_the_total(tmp_path: Path) -> None:
    tracker = _tracker_many(tmp_path, 3)
    result = await _handle_usage_cost({"limit": 2}, _ctx(tracker))
    # Most recent groups first; the total still covers every matching group,
    # so capping the breakdown never silently shrinks the reported spend.
    assert _keys(result) == ["agent:main:webchat:s2", "agent:main:webchat:s1"]
    assert result["truncated"] is True
    assert result["limit"] == 2
    assert result["totalCostUsd"] == 1.5

    whole = await _handle_usage_cost({"limit": 3}, _ctx(tracker))
    assert len(whole["breakdown"]) == 3
    assert whole["truncated"] is False
    assert whole["totalCostUsd"] == 1.5


async def test_usage_cost_defaults_to_a_bounded_breakdown(tmp_path: Path) -> None:
    result = await _handle_usage_cost({}, _ctx(_tracker_many(tmp_path, 501)))
    assert len(result["breakdown"]) == 500
    assert result["truncated"] is True
    assert result["limit"] == 500
    assert result["totalCostUsd"] == 250.5


@pytest.mark.parametrize("limit", [0, -1, 5001, "2", True, 1.5])
async def test_usage_cost_rejects_an_invalid_limit(tmp_path: Path, limit: Any) -> None:
    with pytest.raises(ValueError, match="params.limit"):
        await _handle_usage_cost({"limit": limit}, _ctx(_tracker_many(tmp_path, 1)))


def test_query_usage_page_reports_truncation_and_full_total(tmp_path: Path) -> None:
    tracker = _tracker_many(tmp_path, 3)
    page = tracker.query_usage_page(limit=1)
    assert [row["sessionKey"] for row in page.rows] == ["agent:main:webchat:s2"]
    assert page.truncated is True
    assert page.total_cost_usd == 1.5
    # The list-returning query keeps its shape for existing callers.
    assert len(tracker.query_usage(limit=2)) == 2
    assert len(tracker.query_usage()) == 3


def test_agentos_cost_says_when_the_breakdown_is_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = _cli_against(_tracker_many(tmp_path, 3), monkeypatch)
    result = CliRunner().invoke(app, ["cost", "--limit", "2"])
    assert result.exit_code == 0, result.output
    assert sent == [{"limit": 2}]
    flat = " ".join(result.output.split())
    assert "truncated" in flat.lower()
    assert "--limit" in flat
    # The printed total is the full matching total, not the shown rows' sum.
    assert "total: $1.500000" in flat


def test_agentos_cost_by_model_json_carries_the_truncated_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_against(_tracker_many(tmp_path, 3), monkeypatch)
    result = CliRunner().invoke(app, ["cost", "--by-model", "--json", "--limit", "2"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["truncated"] is True
    assert payload["limit"] == 2
    assert payload["totalCostUsd"] == 1.5


def test_agentos_cost_csv_warns_off_stdout_when_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_against(_tracker_many(tmp_path, 3), monkeypatch)
    result = CliRunner().invoke(app, ["cost", "--csv", "--limit", "2"])
    assert result.exit_code == 0, result.output
    # Stdout stays parseable CSV; the truncation warning goes to stderr.
    assert result.stdout.splitlines()[0].startswith("Session,Model,")
    assert len(result.stdout.strip().splitlines()) == 3
    assert "truncated" in result.stderr.lower()


def _miss_a_call(tracker: UsageTracker, *, saved: bool) -> None:
    """Lose the row of a call made yesterday; ``saved`` once the file knows of it."""
    writer = tracker._records
    assert writer is not None
    with writer._lock:
        writer._note_missed([(YESTERDAY_MS,)])
    if saved:
        writer._save_missed()
        assert not writer.missed_slots()


@pytest.mark.parametrize("saved", [False, True])
async def test_usage_cost_says_when_calls_of_the_range_were_lost(
    tmp_path: Path, saved: bool
) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    ctx = _ctx(tracker)
    assert (await _handle_usage_cost({}, ctx))["missedCalls"] is False
    _miss_a_call(tracker, saved=saved)
    yesterday = datetime.fromtimestamp(YESTERDAY_MS / 1000, UTC).date().isoformat()

    async def missed(**params: str) -> bool:
        return (await _handle_usage_cost(params, ctx))["missedCalls"]

    assert await missed() is True
    assert await missed(startDate=yesterday, endDate=yesterday) is True
    # Whose call it was is not known, so a filter cannot rule it out.
    assert await missed(agentId="main") is True
    assert await missed(startDate=TODAY) is False
    assert await missed(endDate="2020-01-01") is False


async def test_lifetime_session_totals_miss_no_calls(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path)
    _miss_a_call(tracker, saved=True)
    result = await _handle_usage_cost({}, _ctx(tracker))
    assert (result["source"], result["missedCalls"]) == ("session_totals", False)


def test_agentos_cost_says_when_calls_were_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    _cli_against(tracker, monkeypatch)

    def run(*args: str) -> Any:
        result = CliRunner().invoke(app, ["cost", *args])
        assert result.exit_code == 0, result.output
        return result

    note = "Incomplete: some calls in this range could not be recorded"
    plain = " ".join(run().output.split())
    csv_before = run("--csv").stdout
    assert note not in plain and "total: $0.500000" in plain
    _miss_a_call(tracker, saved=True)

    plain = " ".join(run().output.split())
    assert note in plain and "total: at least $0.500000" in plain
    assert note in " ".join(run("--by-model").output.split())
    assert json.loads(run("--json").stdout)["missedCalls"] is True
    assert json.loads(run("--by-model", "--json").stdout)["missedCalls"] is True
    as_csv = run("--csv")
    assert as_csv.stdout == csv_before
    assert note in as_csv.stderr
    assert note in run("--export", str(tmp_path / "cost.csv")).stderr
