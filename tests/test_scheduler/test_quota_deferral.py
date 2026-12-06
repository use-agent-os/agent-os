"""A scheduled run on a used-up subscription window waits for its reset,
through the real timer tick, and says so in its run history."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentos import subscription_quota as sq
from agentos.gateway.config import GatewayConfig, LlmProviderConfig, UsageConfig
from agentos.scheduler.ops import SchedulerOps
from agentos.scheduler.persistence import JobStore
from agentos.scheduler.quota_gate import job_harnesses, make_quota_gate
from agentos.scheduler.timer import SchedulerTimer
from agentos.scheduler.types import ScheduleKind, SessionTarget, run_status


@pytest.fixture
def quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    store = sq.configure_quota_store(tmp_path / "usage")
    yield store
    sq.configure_quota_store(None)


def _reading(store: sq.QuotaStore, harness: str, used: float, *, resets_in: float) -> float:
    now = datetime.now(UTC).timestamp()
    store.record(harness, [sq.QuotaWindow("weekly", used, now + resets_in, now, "test")])
    return now + resets_in


async def _due_job(store: JobStore, **kwargs) -> str:
    ops = SchedulerOps(store, max_jitter=0.0)
    job = await ops.add(
        name="nightly",
        schedule_kind=ScheduleKind.EVERY,
        schedule_value="3600",
        handler_key="agent_run",
        payload={"kind": "agent_turn", "task": "noop", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        timeout_seconds=5,
        **kwargs,
    )
    job.next_run_at = datetime.now(UTC) - timedelta(seconds=5)
    await store.save(job, write_reservation=False)
    return job.id


async def _tick(timer: SchedulerTimer) -> None:
    await timer._tick()
    await asyncio.gather(*list(timer._running.values()), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_job_on_a_used_up_harness_window_waits_for_its_reset(
    quota: sq.QuotaStore, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[str] = []

    async def handler(job) -> str:
        ran.append(job.id)
        return "ok"

    reset = _reading(quota, "claude", 93.0, resets_in=7200)
    config = GatewayConfig(usage=UsageConfig(quota_defer_pct=90))
    async with JobStore(":memory:") as store:
        job_id = await _due_job(
            store, tool_policy={"acp": {"agents": ["claude"], "permission_mode": "approve-all"}}
        )
        timer = SchedulerTimer(store=store, handlers={"agent_run": handler})
        timer.set_quota_gate(make_quota_gate(lambda: config))
        recorded: list[str] = []

        async def listener(_job, exe) -> None:
            recorded.append(run_status(exe))

        timer.add_run_listener(listener)
        with caplog.at_level("WARNING"):
            await _tick(timer)

        assert ran == []
        (run,) = await store.list_executions(job_id)
        assert run_status(run) == "deferred" and recorded == ["deferred"]
        assert "deferred: quota (claude weekly window at 93% used)" in (run.summary or "")
        job = await store.get(job_id)
        assert job is not None and job.next_run_at is not None
        assert abs(job.next_run_at.timestamp() - reset) < 1
        assert job.error_count == 0 and not job.last_error
        assert any("quota_deferred" in r.message for r in caplog.records)

        # Ticking again before the reset neither runs nor records it again.
        await _tick(timer)
        assert ran == [] and len(await store.list_executions(job_id)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["stale", "below", "disabled", "unknown", "other-harness"])
async def test_a_job_runs_normally_without_a_fresh_reading_over_the_threshold(
    quota: sq.QuotaStore, case: str
) -> None:
    ran: list[str] = []

    async def handler(job) -> str:
        ran.append(job.id)
        return "ok"

    pct = 0 if case == "disabled" else 90
    if case == "stale":
        _reading(quota, "codex", 99.0, resets_in=-60)
    elif case == "below":
        _reading(quota, "codex", 80.0, resets_in=3600)
    elif case in ("disabled", "other-harness"):
        _reading(quota, "codex" if case == "disabled" else "claude", 99.0, resets_in=3600)
    # The agent's model runs on the codex_cli provider.
    config = GatewayConfig(
        llm=LlmProviderConfig(provider="codex_cli"), usage=UsageConfig(quota_defer_pct=pct)
    )
    async with JobStore(":memory:") as store:
        job_id = await _due_job(store)
        job = await store.get(job_id)
        assert job is not None and job_harnesses(job, config) == {"codex"}
        timer = SchedulerTimer(store=store, handlers={"agent_run": handler})
        timer.set_quota_gate(make_quota_gate(lambda: config))
        await _tick(timer)
        assert ran == [job_id]
        (run,) = await store.list_executions(job_id)
        assert run_status(run) == "ok"
