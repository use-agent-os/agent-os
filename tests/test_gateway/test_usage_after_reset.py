"""A reset or deleted session does not bring the old conversation's usage back."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from agentos.engine.usage import UsageTracker
from agentos.gateway import rpc_sessions, rpc_usage
from agentos.gateway.rpc.registry import RpcContext
from agentos.session import manager as manager_module
from agentos.session.manager import SessionManager
from agentos.session.models import SessionIntent
from agentos.session.storage import SessionStorage

KEY = "agent:main:webchat:direct:chat"


@pytest_asyncio.fixture
async def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RpcContext]:
    monkeypatch.setattr(manager_module, "_archive_dir", lambda: tmp_path / "archive")
    storage = SessionStorage(":memory:")
    await storage.connect()
    sessions = SessionManager(storage, inject_time_prefix=False)
    yield RpcContext(
        conn_id="test",
        session_manager=sessions,
        usage_tracker=UsageTracker(),
    )
    await storage.close()


async def _one_turn(ctx: RpcContext) -> None:
    await ctx.session_manager.create(KEY)
    await ctx.session_manager.append_message(KEY, role="user", content="hello")
    ctx.usage_tracker.add(KEY, 1000, 200, model_id="some-model", billed_cost=0.5)
    await ctx.session_manager.update(
        KEY, input_tokens=1000, output_tokens=200, total_cost_usd=0.5, billed_cost_usd=0.5
    )


async def _usage(ctx: RpcContext) -> dict[str, Any]:
    return await rpc_usage._handle_usage_status({}, ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("reset", ["archive_only", "destructive"])
async def test_usage_starts_at_zero_after_a_reset(ctx: RpcContext, reset: str) -> None:
    await _one_turn(ctx)
    assert (await _usage(ctx))["totalInputTokens"] == 1000

    if reset == "archive_only":
        result = await rpc_sessions._handle_sessions_reset({"key": KEY}, ctx)
        assert result["reset_mode"] == "archive_only"
    else:
        await ctx.session_manager.apply_intent(KEY, SessionIntent.RESET_SAME_KEY)

    usage = await _usage(ctx)
    assert (usage["totalInputTokens"], usage["totalOutputTokens"]) == (0, 0)
    assert usage["totalCostUsd"] == 0.0
    # The next turn counts alone, also in the totals a finished turn reports.
    ctx.usage_tracker.add(KEY, 10, 2, model_id="some-model", billed_cost=0.1)
    assert ctx.usage_tracker.session_snapshot(KEY).input_tokens == 10


@pytest.mark.asyncio
async def test_a_deleted_session_is_no_longer_listed(ctx: RpcContext) -> None:
    await _one_turn(ctx)

    await rpc_sessions._handle_sessions_delete({"key": KEY}, ctx)

    usage = await _usage(ctx)
    assert usage["sessions"] == []
    assert usage["activeSessions"] == 0


@pytest.mark.asyncio
async def test_a_reset_does_not_refill_the_session_ceiling(ctx: RpcContext) -> None:
    await _one_turn(ctx)

    await rpc_sessions._handle_sessions_reset({"key": KEY}, ctx)

    assert ctx.usage_tracker.get_effective_session_cost(KEY) == pytest.approx(0.5)
    exceeded, _reason = ctx.usage_tracker.check_budget_limits(
        KEY, SimpleNamespace(session_limit=0.4)
    )
    assert exceeded is True
