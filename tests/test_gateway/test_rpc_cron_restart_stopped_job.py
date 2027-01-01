"""Turning a job back on after errors stopped it puts it back on its schedule.

One auth error disables a job, and five failures in a row stop a recurring one.
Both clear ``next_run_at`` and leave a status the timer skips. ``cron.update``
with ``enabled: true`` only resumed a *paused* job, so for these it answered
without an error while the job never ran again.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc_cron import _handle_cron_add, _handle_cron_update
from agentos.scheduler.engine import SchedulerEngine
from agentos.scheduler.jobs import MAX_CONSECUTIVE_ERRORS, apply_result
from agentos.scheduler.persistence import JobStore
from agentos.scheduler.types import CronJob, JobExecution, JobStatus

AUTH_ERROR = "401 Unauthorized"


@pytest.fixture
async def store() -> AsyncIterator[JobStore]:
    async with JobStore(":memory:") as opened:
        yield opened


@pytest.fixture
def ctx(store: JobStore) -> RpcContext:
    return RpcContext(conn_id="test", cron_scheduler=SchedulerEngine(store))


async def _add(ctx: RpcContext, schedule: dict[str, Any]) -> str:
    job = await _handle_cron_add({"name": "job", "text": "report", "schedule": schedule}, ctx)
    return str(job["id"])


async def _fail(store: JobStore, job_id: str, error: str, times: int = 1) -> CronJob:
    for _ in range(times):
        job = await _stored(store, job_id)
        await apply_result(job, JobExecution(job_id=job_id, success=False, error=error), store)
    return await _stored(store, job_id)


async def _stored(store: JobStore, job_id: str) -> CronJob:
    job = await store.get(job_id)
    assert job is not None
    return job


async def _due_ids(store: JobStore, at: datetime) -> list[str]:
    return [job.id async for job in store.iter_due(at)]


@pytest.mark.parametrize(
    "schedule",
    [{"kind": "cron", "expr": "0 9 * * *"}, {"kind": "every", "every_seconds": 3600}],
    ids=["cron", "every"],
)
@pytest.mark.parametrize(
    ("error", "times", "stopped_as"),
    [
        (AUTH_ERROR, 1, JobStatus.DISABLED),
        ("connection reset", MAX_CONSECUTIVE_ERRORS, JobStatus.FAILED),
    ],
    ids=["auth-error", "five-failures"],
)
async def test_enabling_a_job_that_errors_stopped_schedules_it_again(
    ctx: RpcContext,
    store: JobStore,
    schedule: dict[str, Any],
    error: str,
    times: int,
    stopped_as: JobStatus,
) -> None:
    job_id = await _add(ctx, schedule)
    stopped = await _fail(store, job_id, error, times)
    assert stopped.status == stopped_as
    assert stopped.next_run_at is None

    wire = await _handle_cron_update({"id": job_id, "enabled": True}, ctx)

    assert wire["enabled"] is True
    job = await _stored(store, job_id)
    assert job.status == JobStatus.PENDING
    assert job.next_run_at is not None and job.next_run_at > datetime.now(UTC)
    assert await _due_ids(store, job.next_run_at) == [job_id]


async def test_a_new_schedule_starts_a_failed_job_again(ctx: RpcContext, store: JobStore) -> None:
    """``cron update <id> --every 2h`` showed a next run that never came."""
    job_id = await _add(ctx, {"kind": "cron", "expr": "0 9 * * *"})
    await _fail(store, job_id, "connection reset", MAX_CONSECUTIVE_ERRORS)

    await _handle_cron_update(
        {"id": job_id, "schedule": {"kind": "every", "every_seconds": 7200}}, ctx
    )

    job = await _stored(store, job_id)
    assert job.next_run_at is not None
    assert await _due_ids(store, job.next_run_at) == [job_id]


async def test_a_one_shot_is_turned_on_for_its_time_or_refused(
    ctx: RpcContext, store: JobStore
) -> None:
    later = datetime.now(UTC) + timedelta(days=1)
    job_id = await _add(ctx, {"kind": "at", "at": later.isoformat()})
    await _fail(store, job_id, AUTH_ERROR)

    await _handle_cron_update({"id": job_id, "enabled": True}, ctx)
    job = await _stored(store, job_id)
    assert job.next_run_at == later
    assert await _due_ids(store, later) == [job_id]

    job.cron_expr = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    await store.save(job)
    await _fail(store, job_id, AUTH_ERROR)
    with pytest.raises(ValueError, match="in the past"):
        await _handle_cron_update({"id": job_id, "enabled": True}, ctx)
    assert (await _stored(store, job_id)).enabled is False


@pytest.mark.parametrize(
    "patch",
    [{"name": "renamed"}, {"schedule": {"kind": "cron", "expr": "0 10 * * *"}}],
    ids=["rename", "reschedule"],
)
async def test_other_edits_leave_a_disabled_job_off(
    ctx: RpcContext, store: JobStore, patch: dict[str, Any]
) -> None:
    job_id = await _add(ctx, {"kind": "cron", "expr": "0 9 * * *"})
    await _fail(store, job_id, AUTH_ERROR)

    wire = await _handle_cron_update({"id": job_id, **patch}, ctx)

    assert wire["enabled"] is False
    assert (await _stored(store, job_id)).status == JobStatus.DISABLED
