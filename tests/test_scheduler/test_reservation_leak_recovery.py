"""A cancelled manual run must not leave a job locked forever (#4202).

``run_job_now`` awaited the handler inline and ``execute_with_timeout`` lets
``CancelledError`` through, so a caller that went away mid-run skipped both the
run record and the reservation release. Every later tick then failed to reserve
the job as ``busy``. A later ``update``/``pause``/``resume`` keeps the
reservation columns, so the row could also end up ``pending`` with the token
still on it, which the startup recovery (``running`` rows only) never cleared.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from agentos.scheduler.engine import MANUAL_RUN_CANCELLED_ERROR, SchedulerEngine
from agentos.scheduler.persistence import JobStore
from agentos.scheduler.timer import SchedulerTimer
from agentos.scheduler.types import (
    CronJob,
    JobStatus,
    ManualRunStatus,
    ReservationRejectionReason,
    ScheduleKind,
    SessionTarget,
)

_JOB_ID = "job-leak"


def _cron_job(status: JobStatus = JobStatus.PENDING) -> CronJob:
    return CronJob(
        id=_JOB_ID,
        name=_JOB_ID,
        cron_expr="7 8-22/2 * * *",
        handler_key="agent_run",
        payload={"kind": "agent_turn", "task": "heartbeat", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        schedule_kind=ScheduleKind.CRON,
        next_run_at=datetime.now(UTC) + timedelta(hours=1),
        status=status,
    )


@pytest.mark.asyncio
async def test_cancelled_manual_run_records_the_run_and_releases_the_job() -> None:
    async with JobStore(":memory:") as store:
        await store.save(_cron_job())
        engine = SchedulerEngine(store)
        started = asyncio.Event()

        async def handler(_job: CronJob) -> str:
            started.set()
            await asyncio.Event().wait()
            return "never"

        engine._timer._handlers["agent_run"] = handler

        # A manual run belongs to the scheduler, not its caller (#4204), so it
        # is cancelled by stopping the scheduler (gateway shutdown).
        accepted = await engine.run_job_now(_JOB_ID, wait=False)
        assert accepted.status is ManualRunStatus.ACCEPTED
        await started.wait()
        held = await store.get(_JOB_ID)
        assert held is not None and held.reservation_token

        await engine.stop()

        job = await store.get(_JOB_ID)
        assert job is not None
        assert job.reservation_token == ""
        assert job.status is JobStatus.PENDING
        assert job.consecutive_errors == 0

        runs = await store.list_executions(_JOB_ID)
        assert len(runs) == 1
        assert runs[0].success is False
        assert runs[0].error == MANUAL_RUN_CANCELLED_ERROR

        async def quick(_job: CronJob) -> str:
            return "ok"

        engine._timer._handlers["agent_run"] = quick
        again = await engine.run_job_now(_JOB_ID)
        assert again.status is ManualRunStatus.ACCEPTED


async def _leak_token(store: JobStore, status: JobStatus) -> None:
    """Reproduce the stuck row: reserved, then saved without the reservation."""
    await store.save(_cron_job())
    reservation = await store.reserve_manual_job(
        _JOB_ID, datetime.now(UTC), source="manual", owner="scheduler-manual"
    )
    assert not hasattr(reservation, "reason")
    job = await store.get(_JOB_ID)
    assert job is not None
    job.status = status
    await store.save(job, write_reservation=False)


@pytest.mark.asyncio
async def test_pending_row_with_a_leftover_token_is_busy_until_startup_clears_it() -> None:
    async with JobStore(":memory:") as store:
        await _leak_token(store, JobStatus.PENDING)

        rejected = await store.reserve_manual_job(
            _JOB_ID, datetime.now(UTC), source="manual", owner="scheduler-manual"
        )
        assert getattr(rejected, "reason", None) is ReservationRejectionReason.BUSY

        timer = SchedulerTimer(store, handlers={})
        await timer.startup_catchup()

        job = await store.get(_JOB_ID)
        assert job is not None
        assert job.reservation_token == ""
        assert job.status is JobStatus.PENDING
        reserved = await store.reserve_manual_job(
            _JOB_ID, datetime.now(UTC), source="manual", owner="scheduler-manual"
        )
        assert not hasattr(reserved, "reason")
        await timer.stop()


@pytest.mark.asyncio
async def test_startup_clears_a_leftover_token_without_resuming_a_paused_job() -> None:
    async with JobStore(":memory:") as store:
        await _leak_token(store, JobStatus.PAUSED)

        timer = SchedulerTimer(store, handlers={})
        await timer.startup_catchup()

        job = await store.get(_JOB_ID)
        assert job is not None
        assert job.reservation_token == ""
        assert job.status is JobStatus.PAUSED
        await timer.stop()
