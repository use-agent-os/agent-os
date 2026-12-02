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
    assert result == {"breakdown": [], "totalCostUsd": 0.0}


async def test_an_agent_with_no_rows_never_gets_lifetime_totals(tmp_path: Path) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    result = await _handle_usage_cost({"agentId": "other"}, _ctx(tracker))
    assert result == {"breakdown": [], "totalCostUsd": 0.0}


async def test_an_empty_history_still_falls_back_to_the_session_totals(tmp_path: Path) -> None:
    result = await _handle_usage_cost({}, _ctx(_tracker(tmp_path)))
    assert sorted(_keys(result)) == ["agent:main:webchat:a", "agent:other:webchat:b"]


async def test_a_recognized_agent_reads_its_own_agents_usage_only(tmp_path: Path) -> None:
    tracker = _tracker(
        tmp_path, ("agent:main:webchat:a", "main"), ("agent:other:webchat:b", "other")
    )
    agent = AgentBinding(via="token", session_key="agent:other:webchat:b", agent_id="other")
    result = await _handle_usage_cost({}, _ctx(tracker, agent))
    assert _keys(result) == ["agent:other:webchat:b"]


async def test_a_recognized_agent_reads_its_own_session_totals_before_any_row(
    tmp_path: Path,
) -> None:
    agent = AgentBinding(via="process", session_key="agent:other:webchat:b")
    result = await _handle_usage_cost({}, _ctx(_tracker(tmp_path), agent))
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
    ],
)
async def test_malformed_or_extreme_dates_are_invalid_input(
    tmp_path: Path, params: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        await _handle_usage_cost(params, _ctx(_tracker(tmp_path, ("agent:main:x", "main"))))


def test_agentos_cost_for_today_before_any_call_today_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker(tmp_path, ("agent:main:webchat:a", "main"))
    sent: list[dict[str, Any]] = []

    def _run(fn: Any, **kwargs: Any) -> dict[str, Any]:
        import asyncio

        class _Client:
            async def usage_cost(self, params: dict[str, Any]) -> dict[str, Any]:
                sent.append(params)
                return await _handle_usage_cost(params, _ctx(tracker))

        return asyncio.run(fn(_Client()))

    monkeypatch.setattr("agentos.cli.cost_cmd.run_gateway_sync", _run)
    result = CliRunner().invoke(app, ["cost", "--start-date", TODAY, "--json"])

    assert result.exit_code == 0, result.output
    assert sent == [{"startDate": TODAY}]
    assert json.loads(result.output)["breakdown"] == []
