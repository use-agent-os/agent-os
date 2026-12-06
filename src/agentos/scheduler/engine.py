"""Scheduler engine: thin facade delegating to ops, timer, reaper, and jobs."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .jobs import HandlerFn, apply_reserved_result, execute_with_timeout
from .ops import SchedulerOps
from .parser import CronExpression
from .persistence import JobStore
from .reaper import SessionReaper
from .timer import QuotaGate, RunListener, SchedulerTimer
from .types import (
    ConcurrencyPolicy,
    CronJob,
    CronWakeMode,
    DeliveryConfig,
    JobExecution,
    JobReservation,
    JobReservationRejected,
    ManualRunResult,
    ManualRunStatus,
    ReservationRejectionReason,
    ScheduleKind,
    SessionTarget,
)

logger = logging.getLogger(__name__)

#: ``error`` of the run record a cancelled manual run leaves (#4202).
MANUAL_RUN_CANCELLED_ERROR = "cancelled"

#: Default for ``[scheduler] startup_agent_delay_seconds``.
DEFAULT_STARTUP_AGENT_DELAY_SECONDS = 120.0


def _next_run(expr: CronExpression, after: datetime, jitter: float = 0.0) -> datetime:
    """Find the next datetime >= after+1min that matches the cron expression.

    Kept for backward compatibility with rpc_cron.py. New code should use
    ``jobs._next_run(job, after)`` instead.
    """
    candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(2_102_400):
        if expr.matches(candidate):
            return candidate + timedelta(seconds=jitter)
        candidate += timedelta(minutes=1)
    raise ValueError(f"No valid next run found for expression '{expr.raw}'")


class SchedulerEngine:
    """Facade over the scheduler subsystem.

    Delegates to:
    - SchedulerOps   — CRUD + validation
    - SchedulerTimer — tick loop, burst protection, catchup
    - SessionReaper  — expired session cleanup
    """

    def __init__(
        self,
        store: JobStore,
        session_store=None,
        config: dict | None = None,
        # Legacy kwargs for backward compatibility
        tick_interval: float | None = None,
        max_jitter_seconds: float | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        cfg = config or {}

        # Legacy kwargs override config dict
        if max_jitter_seconds is not None:
            max_jitter = max_jitter_seconds
        else:
            max_jitter = cfg.get("max_jitter", 30.0)

        self._store = store
        self._ops = SchedulerOps(store, max_jitter=max_jitter, clock=clock)

        self._reaper: SessionReaper | None = None
        if session_store is not None:
            self._reaper = SessionReaper(
                session_store,
                retention_seconds=cfg.get("session_retention", 86400),
            )

        self._timer = SchedulerTimer(
            store=store,
            handlers={},
            max_concurrent=cfg.get("max_concurrent_runs", 3),
            max_catchup=cfg.get("max_catchup_jobs", 5),
            reaper=self._reaper,
            # Missed agent jobs wait this long after boot so they do not
            # compete with channel start-up ([scheduler] in config.toml).
            startup_agent_delay_seconds=float(
                cfg.get("startup_agent_delay_seconds", DEFAULT_STARTUP_AGENT_DELAY_SECONDS)
            ),
        )

    # ------------------------------------------------------------------
    # Handler registry — delegates to timer
    # ------------------------------------------------------------------

    def register_handler(self, key: str, fn: HandlerFn) -> None:
        """Register an async callable for a handler key."""
        self._timer.register_handler(key, fn)

    def set_quota_gate(self, gate: QuotaGate | None) -> None:
        """See :meth:`SchedulerTimer.set_quota_gate`."""
        self._timer.set_quota_gate(gate)

    def add_run_listener(self, listener: RunListener) -> None:
        """Call ``listener(job, execution)`` once each run is recorded.

        Timer runs and :meth:`run_job_now` alike; see
        :meth:`SchedulerTimer.add_run_listener`.
        """
        self._timer.add_run_listener(listener)

    def handler(self, key: str) -> Callable[[HandlerFn], HandlerFn]:
        """Decorator: @engine.handler('my_key')"""

        def decorator(fn: HandlerFn) -> HandlerFn:
            self.register_handler(key, fn)
            return fn

        return decorator

    # ------------------------------------------------------------------
    # Job CRUD — delegates to ops + nudges timer
    # ------------------------------------------------------------------

    async def add_job(
        self,
        name: str,
        *,
        schedule_kind: ScheduleKind | str,
        schedule_value: str,
        schedule_tz: str = "",
        handler_key: str = "agent_run",
        payload: dict | None = None,
        session_target: SessionTarget = SessionTarget.ISOLATED,
        session_key: str = "",
        timeout_seconds: float = 600.0,
        wake_mode: CronWakeMode | str = CronWakeMode.NOW,
        max_retries: int = 3,
        origin_session_key: str = "",
        delivery: DeliveryConfig | None = None,
        tool_policy: dict[str, Any] | None = None,
        tz: str = "",
        jitter_seconds: float | None = None,
        creator_session_key: str = "",
        creator_sender_id: str = "",
        concurrency: ConcurrencyPolicy | str = ConcurrencyPolicy.FORBID,
    ) -> CronJob:
        """Create and persist a new job; compute initial next_run_at.

        Schedule contract: ``schedule_kind`` + ``schedule_value`` (and optional
        ``schedule_tz`` for CRON). The value is validated per kind via
        ``parse_cron`` / ``parse_iso_at`` / integer check; no free-form text.
        """
        job = await self._ops.add(
            name=name,
            handler_key=handler_key,
            payload=payload,
            session_target=session_target,
            session_key=session_key,
            timeout_seconds=timeout_seconds,
            wake_mode=wake_mode,
            max_retries=max_retries,
            delivery=delivery,
            origin_session_key=origin_session_key,
            tool_policy=tool_policy,
            tz=tz,
            jitter_seconds=jitter_seconds,
            creator_session_key=creator_session_key,
            creator_sender_id=creator_sender_id,
            schedule_kind=schedule_kind,
            schedule_value=schedule_value,
            schedule_tz=schedule_tz,
            concurrency=concurrency,
        )
        self._timer.nudge()
        return job

    async def update_job(self, job_id: str, **patch) -> CronJob | None:
        """Apply a partial update to an existing job.

        Schedule patch: ``schedule_kind`` + ``schedule_value`` (and optional
        ``schedule_tz``).
        """
        result = await self._ops.update(job_id, **patch)
        if result is not None:
            self._timer.nudge()
        return result

    def nudge(self) -> None:
        """Wake the timer loop now, e.g. after the gateway noticed a thaw."""
        self._timer.nudge()

    async def pause_job(self, job_id: str) -> CronJob | None:
        """Pause a job."""
        return await self._ops.pause(job_id)

    async def resume_job(self, job_id: str) -> CronJob | None:
        """Resume a paused job."""
        result = await self._ops.resume(job_id)
        if result is not None:
            self._timer.nudge()
        return result

    async def delete_job(self, job_id: str) -> bool:
        """Delete a job and cancel it if running."""
        self._timer.cancel_running(job_id)
        result = await self._ops.remove(job_id)
        if result:
            self._timer.nudge()
        return result

    async def remove_job(self, job_id: str) -> bool:
        """Alias for delete_job (used by the Control tool module)."""
        return await self.delete_job(job_id)

    async def run_job_now(self, job_id: str, *, wait: bool = True) -> ManualRunResult:
        """Trigger immediate execution of a job.

        The run executes in a background task the scheduler owns (tracked by
        the timer, so gateway shutdown and job deletion cancel it), never in
        the caller's task: a caller that goes away -- an RPC client that
        disconnects, a cancelled agent turn -- does not stop it. With ``wait``
        (the default) this awaits the run and returns its execution. With
        ``wait=False`` it returns ``ACCEPTED`` as soon as the run is reserved
        and started, without an execution; ``cron.run`` does this so a long
        run does not hold the client's connection (#4204). Rejections (not
        found, busy, disabled, no handler) are returned either way.
        """
        job = await self._ops.get(job_id)
        if job is None:
            return ManualRunResult(
                status=ManualRunStatus.NOT_FOUND,
                reason=ReservationRejectionReason.NOT_FOUND.value,
                error="Cron job not found",
            )
        if self._timer._handlers.get(job.handler_key) is None:
            return ManualRunResult(
                status=ManualRunStatus.NO_HANDLER,
                reason="no_handler",
                error=f"No handler registered for key '{job.handler_key}'",
                current_status=getattr(job.status, "value", str(job.status)),
            )
        reservation = await self._store.reserve_manual_job(
            job_id,
            datetime.now(UTC),
            source="manual",
            owner="scheduler-manual",
        )
        if isinstance(reservation, JobReservationRejected):
            return _manual_result_from_rejection(reservation)
        # Run the row the reservation itself read, not the snapshot taken
        # before it: an update landing between the two reads otherwise
        # executes the payload, prompt or timeout the operator just replaced.
        # ``timer._run_single`` already opens with ``reservation.job``.
        job = reservation.job
        handler = self._timer._handlers.get(job.handler_key)
        if handler is None:
            # The update could also have changed handler_key, so the handler
            # has to be resolved again from the reserved row -- and the
            # reservation released the way the timer path does.
            error = f"No handler registered for key '{job.handler_key}'"
            await self._store.finalize_reserved_missing_handler(
                job.id,
                reservation.token,
                error=error,
            )
            return ManualRunResult(
                status=ManualRunStatus.NO_HANDLER,
                reason="no_handler",
                error=error,
                current_status=getattr(job.status, "value", str(job.status)),
            )
        task = asyncio.create_task(
            self._run_reserved_manual(job, handler, reservation),
            name=f"cron-manual-run:{job.id}",
        )
        self._timer.track_manual_run(job.id, task)
        if not wait:
            return ManualRunResult(
                status=ManualRunStatus.ACCEPTED,
                reserved_at=reservation.reserved_at,
            )
        exe = await asyncio.shield(task)
        return ManualRunResult(status=ManualRunStatus.ACCEPTED, execution=exe)

    async def _run_reserved_manual(
        self,
        job: CronJob,
        handler: HandlerFn,
        reservation: JobReservation,
    ) -> JobExecution:
        """Execute a reserved manual run, record it and release the job."""
        try:
            exe = await execute_with_timeout(job, handler)
        except asyncio.CancelledError:
            # The run was stopped mid-way (gateway shutdown, job deletion).
            # Without this the run is never recorded and the token stays on
            # the row, so every later reservation of the job fails as
            # ``busy`` (#4202).
            await asyncio.shield(self._finalize_cancelled_manual_run(reservation))
            raise
        await self._store.save_execution(exe)
        await apply_reserved_result(job.id, reservation.token, exe, self._store)
        await self._timer.publish_run_recorded(job.id, exe)
        return exe

    async def _finalize_cancelled_manual_run(self, reservation: JobReservation) -> None:
        """Record a cancelled manual run and give its reservation back.

        The job keeps its schedule and is not counted as failed: the run did
        not fail, it was stopped.
        """
        job_id = reservation.job.id
        execution = JobExecution(
            job_id=job_id,
            started_at=reservation.reserved_at,
            finished_at=datetime.now(UTC),
            success=False,
            error=MANUAL_RUN_CANCELLED_ERROR,
        )
        try:
            await self._store.save_execution(execution)
        except Exception:
            logger.exception("manual_run_cancel_record_failed id=%s", job_id)
        try:
            released = await self._store.release_reservation(job_id, reservation.token)
        except Exception:
            logger.exception("manual_run_cancel_release_failed id=%s", job_id)
            return
        logger.info("manual_run_cancelled id=%s released=%s", job_id, released)
        if released:
            await self._timer.publish_run_recorded(job_id, execution)

    # ------------------------------------------------------------------
    # Query — delegates to ops
    # ------------------------------------------------------------------

    async def list_jobs(self) -> list[CronJob]:
        """Return all non-deleted jobs."""
        return await self._ops.list_all()

    async def get_job(self, job_id: str) -> CronJob | None:
        """Retrieve a job by ID."""
        return await self._ops.get(job_id)

    async def get_runs(self, job_id: str, limit: int = 20) -> list[JobExecution]:
        """Return recent execution records for a job."""
        return await self._ops.get_runs(job_id, limit)

    async def get_problem_runs(self, since: datetime, limit: int = 50) -> list[JobExecution]:
        """Failed or held-back (quota) runs of every job since *since*, newest first."""
        return await self._ops.get_problem_runs(since, limit)

    async def get_run(self, job_id: str, run_id: str | None = None) -> JobExecution | None:
        """Return one execution record — the latest when *run_id* is omitted."""
        return await self._ops.get_run(job_id, run_id)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the scheduler: run catchup then begin the tick loop."""
        await self._timer.startup_catchup()
        await self._timer.start()

    async def stop(self) -> None:
        """Stop the scheduler tick loop and cancel all running tasks."""
        await self._timer.stop()

    async def __aenter__(self) -> SchedulerEngine:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()


def _manual_result_from_rejection(rejection: JobReservationRejected) -> ManualRunResult:
    job = rejection.job
    current_status = getattr(job.status, "value", str(job.status)) if job else ""
    reason = rejection.reason.value
    backoff_until = job.backoff_until if job else None
    if rejection.reason == ReservationRejectionReason.NOT_FOUND:
        status = ManualRunStatus.NOT_FOUND
        error = "Cron job not found"
    elif rejection.reason == ReservationRejectionReason.BUSY:
        status = ManualRunStatus.BUSY
        error = "Cron job is already running"
    elif rejection.reason == ReservationRejectionReason.DISABLED:
        status = ManualRunStatus.DISABLED
        error = "Cron job is disabled"
    else:
        status = ManualRunStatus.BLOCKED
        error = f"Cron job cannot run now: {reason}"
    return ManualRunResult(
        status=status,
        reason=reason,
        error=error,
        current_status=current_status,
        backoff_until=backoff_until,
    )
