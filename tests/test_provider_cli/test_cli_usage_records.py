"""A turn on a CLI-backed provider lands in the per-call usage history."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from cli_provider_helpers import DIALECTS, FakeHome, plan

from agentos.engine import Agent, AgentConfig
from agentos.engine.usage import UsageTracker
from agentos.provider.cli import CliProvider


@pytest.mark.parametrize("provider_id", DIALECTS)
async def test_a_cli_turn_is_recorded_with_its_tokens(
    provider_id: str,
    make_provider: Callable[..., CliProvider],
    fake_home: FakeHome,
    tmp_path: Path,
) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    agent = Agent(
        provider=make_provider(provider_id),
        config=AgentConfig(retry_base_backoff_ms=0, retry_max_backoff_ms=0),
        session_key="agent:main:webchat:cli-usage",
        usage_tracker=tracker,
    )

    events = [event async for event in agent.run_turn(plan({"say": "hello"}))]

    assert not [event for event in events if event.kind == "error"]
    # The row is written on a thread of its own, which a busy machine right after a whole
    # turn with a process can keep for longer than the 5 s a flush waits by default.
    assert tracker.flush_records(timeout=30)
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT session_key, agent_id, provider, input_tokens + output_tokens FROM usage_records"
    ).fetchall()
    conn.close()
    assert len(rows) == 1
    session_key, agent_id, provider, tokens = rows[0]
    assert (session_key, agent_id) == ("agent:main:webchat:cli-usage", "main")
    assert provider == provider_id
    assert tokens > 0
