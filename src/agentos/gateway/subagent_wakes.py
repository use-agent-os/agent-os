"""Durable delivery of parent wakes for subagent spawn groups.

When every child of a spawn group has finished, ``subagent_announce`` wakes
the parent session with one message. That wake used to be best-effort: the
"already woken" marker lived in memory, so a restart could repeat or lose it,
and a failed ``TaskRuntime.send`` (for example while the runtime drains)
dropped it.

The outbox makes it durable:

* a parent that closes its spawn group while children still run records it
  (``awaiting``), so a crash before the last child's announce cannot lose the
  wake: the next boot finds the group complete and wakes the parent
  (``subagent_announce.reconcile_awaiting_wakes``);
* every wake is written to the shared outbox of deliveries between sessions
  (:mod:`agentos.session_messaging.outbox`, kind ``subagent_wake``, state
  ``pending``) *before* it is sent and before the announce's other side
  effects, keyed by the spawn group;
* a group whose row is ``delivered`` or ``dropped`` is never woken again, across
  restarts too, which makes delivery idempotent. The one row that comes back
  is a wake only held back while restart recovery resumes the parent's
  interrupted turn (reason ``parent_recovering``): should no resumed turn
  complete, :meth:`SubagentWakeOutbox.reopen` puts it back to ``awaiting``;
  once one does, the row takes the final reason ``parent_resumed``;
* the row turns ``delivered`` only once the task runtime accepted the wake; a
  failure keeps it ``pending`` with a backoff (1 s, 5 s, 30 s, then every 60 s)
  and the :class:`SubagentWakeWorker` retries it, giving up (``dropped``) after
  :data:`MAX_PENDING_AGE_S` from when the wake was written (checked on every
  pass, not only after a failure). A wake being enqueued right then is left to
  its sender (:meth:`SubagentWakeOutbox.begin_send`);
* the wake is enqueued with a key derived from the group
  (:func:`wake_idempotency_key`), so a row whose ``delivered`` write was lost
  does not wake the parent a second time;
* at startup the worker drains whatever a previous process left pending, and
  it prunes finished rows older than :data:`RETENTION_S`.

Sending never waits for the outcome: with the completion manager a wake is
enqueued only once the parent's own task has released, and the sender can be
that very task (a parent closing its spawn group from ``sessions_yield``) or a
child still holding its session's execution lock. The outcome is recorded
whenever it arrives, through the once-only callback from
:meth:`SubagentWakeOutbox.reporter`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from agentos.session_messaging.outbox import Delivery, DurableOutbox

log = structlog.get_logger(__name__)

#: Records one delivery's outcome: ``None`` once the task runtime accepted the
#: wake, the error otherwise.
Report = Callable[[BaseException | None], Awaitable[None]]

#: Seconds between attempts: 1st retry, 2nd, 3rd, then every last value.
BACKOFF_S: tuple[float, ...] = (1.0, 5.0, 30.0, 60.0)
#: A wake still not delivered this long after it was first written is dropped.
MAX_PENDING_AGE_S = 30 * 60
#: How long a freshly claimed wake is left to its first sender before the
#: worker may take it (only matters when the sending process died meanwhile:
#: in-process the in-flight set already keeps the worker off it).
CLAIM_LEASE_S = 5.0
#: A hand-off still without an outcome after this long is taken over by the
#: worker (the sender waits on the parent's task, which may never end).
IN_FLIGHT_STALE_S = 10 * 60
#: Delivered, dropped and awaiting rows older than this are deleted.
RETENTION_S = 7 * 24 * 60 * 60
#: How often the worker prunes.
PRUNE_INTERVAL_S = 60 * 60

AWAITING = "awaiting"
PENDING = "pending"
DELIVERED = "delivered"
DROPPED = "dropped"

#: Told when a pending wake is given up on: ``(parent_session_key,
#: parent_task_id, reason)``.
DropListener = Callable[[str, str | None, str], Awaitable[None]]


#: The ``kind`` of a spawn group's wake among the ``turn_deliveries`` rows.
SUBAGENT_WAKE_KIND = "subagent_wake"


def subagent_wake_delivery_id(group_key: str) -> str:
    """The ``delivery_id`` of a spawn group's wake."""

    return f"{SUBAGENT_WAKE_KIND}:{group_key}"


def subagent_wake_payload(
    *, message: str, provenance: dict[str, Any], payloads: list[dict[str, Any]]
) -> dict[str, Any]:
    """What a wake's delivery row carries: the turn to queue on the parent."""

    return {"message": message, "provenance": provenance, "payloads": payloads}


def subagent_wake_from_delivery(row: dict[str, Any]) -> dict[str, Any]:
    """A ``subagent_wake`` delivery row, in the shape the wakes' own table had.

    ``delivery_id`` and ``staged_at`` come along for the outbox.
    """

    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    assert isinstance(payload, dict)
    provenance = payload.get("provenance")
    payloads = payload.get("payloads")
    delivery_id = str(row["delivery_id"])
    return {
        "group_key": delivery_id.removeprefix(f"{SUBAGENT_WAKE_KIND}:"),
        "parent_session_key": row["dest_session_key"],
        "parent_task_id": row.get("source_task_id"),
        "state": row.get("state"),
        "message": str(payload.get("message") or ""),
        "provenance": provenance if isinstance(provenance, dict) else {},
        "payloads": payloads if isinstance(payloads, list) else [],
        "attempts": row.get("attempts"),
        "next_attempt_at": row.get("next_attempt_at"),
        "reason": row.get("reason"),
        "last_error": row.get("last_error"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "delivery_id": delivery_id,
        "staged_at": row.get("staged_at"),
    }


def group_key(parent_session_key: str, parent_task_id: str | None) -> str:
    return f"{parent_session_key}::{parent_task_id or ''}"


def wake_idempotency_key(parent_session_key: str, parent_task_id: str | None) -> str:
    """The task-ledger idempotency key of a group's wake turn."""

    return f"subagent_wake:{group_key(parent_session_key, parent_task_id)}"


def _delivery_id(parent_session_key: str, parent_task_id: str | None) -> str:
    return subagent_wake_delivery_id(group_key(parent_session_key, parent_task_id))


def _now_ms() -> int:
    return int(time.time() * 1000)


class SubagentWakeOutbox:
    """The wakes of spawn groups, as deliveries of the shared outbox.

    One ``turn_deliveries`` row of kind ``subagent_wake`` per group, owed to
    the parent session; :class:`~agentos.session_messaging.outbox.DurableOutbox`
    makes every state transition. What is the spawn groups' own stays here:
    a group is named by its parent and the turn that spawned it, rows are
    read in the shape the announce flow knows, and which wakes this process
    is sending right now is kept in memory (:meth:`begin`, :meth:`release`,
    :meth:`reporter`), because a wake's outcome may arrive long after it was
    handed off.
    """

    def __init__(
        self,
        storage: Any,
        *,
        clock: Callable[[], int] = _now_ms,
        on_dropped: DropListener | None = None,
    ) -> None:
        self._clock = clock
        self._on_dropped = on_dropped
        # Wakes of different groups do not wait for each other: no ordering.
        self._outbox = DurableOutbox(
            storage,
            SUBAGENT_WAKE_KIND,
            clock=clock,
            on_dropped=self._gave_up,
            backoff_s=BACKOFF_S,
            max_pending_age_s=MAX_PENDING_AGE_S,
            attempt_lease_s=CLAIM_LEASE_S,
            retention_s=RETENTION_S,
            ordered_attempts=0,
        )
        #: Groups a sender in this process is delivering right now: the
        #: attempt's token and when it began (ms).
        self._in_flight: dict[str, tuple[int, int]] = {}
        #: Groups whose wake is being enqueued: from the sender's last look at
        #: the row until its outcome is recorded.
        self._sending: set[str] = set()
        self._tokens = 0

    def set_drop_listener(self, listener: DropListener | None) -> None:
        self._on_dropped = listener

    async def _gave_up(self, row: dict[str, Any], reason: str) -> None:
        if self._on_dropped is None:
            return
        parent = row.get("parent_session_key") or row["dest_session_key"]
        parent_task_id = row.get("parent_task_id") or row.get("source_task_id") or None
        await self._on_dropped(parent, parent_task_id, reason)

    @staticmethod
    def _delivery(
        parent_session_key: str,
        parent_task_id: str | None,
        *,
        message: str = "",
        provenance: dict[str, Any] | None = None,
        payloads: list[dict[str, Any]] | None = None,
    ) -> Delivery:
        return Delivery(
            delivery_id=_delivery_id(parent_session_key, parent_task_id),
            source_session_key=parent_session_key,
            source_task_id=parent_task_id,
            dest_session_key=parent_session_key,
            payload=subagent_wake_payload(
                message=message, provenance=provenance or {}, payloads=payloads or []
            ),
        )

    def _enter(self, key: str) -> None:
        self._tokens += 1
        self._in_flight[key] = (self._tokens, self._clock())

    def _token(self, key: str) -> int | None:
        entry = self._in_flight.get(key)
        return entry[0] if entry is not None else None

    def _leave(self, key: str, token: int | None) -> None:
        """End an attempt; a stale one taken over meanwhile leaves the new one be."""

        entry = self._in_flight.get(key)
        if entry is not None and (token is None or entry[0] == token):
            del self._in_flight[key]

    async def await_group(self, *, parent_session_key: str, parent_task_id: str) -> None:
        """Record that the parent closed this group and waits for its wake.

        A no-op when the group already has a row.
        """

        await self._outbox.expect(self._delivery(parent_session_key, parent_task_id))

    async def row(
        self, *, parent_session_key: str, parent_task_id: str | None
    ) -> dict[str, Any] | None:
        """The group's row, or ``None`` when it has none."""

        row = await self._outbox.get(_delivery_id(parent_session_key, parent_task_id))
        return subagent_wake_from_delivery(row) if row is not None else None

    async def owed(self, parent_session_key: str) -> list[dict[str, Any]]:
        """The parent's groups whose wake is still to come: awaiting or pending."""

        return [
            subagent_wake_from_delivery(row) for row in await self._outbox.owed(parent_session_key)
        ]

    async def awaiting(self, limit: int = 200) -> list[dict[str, Any]]:
        """Groups closed by their parent whose wake has not been written yet."""

        return [subagent_wake_from_delivery(row) for row in await self._outbox.awaiting(limit)]

    async def prune(self, *, retention_s: float = RETENTION_S) -> int:
        """Delete finished rows untouched for *retention_s*; return how many."""

        return await self._outbox.prune(retention_s=retention_s)

    async def claim(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str | None,
        message: str,
        provenance: dict[str, Any],
        payloads: list[dict[str, Any]],
    ) -> bool:
        """Record the group's wake; ``True`` when this caller should send it now.

        ``False`` when the group already has a row: delivered or dropped (do not
        wake twice), or pending (the worker owns the retry).
        """

        created = await self._outbox.stage(
            self._delivery(
                parent_session_key,
                parent_task_id,
                message=message,
                provenance=provenance,
                payloads=payloads,
            )
        )
        if created:
            self._enter(group_key(parent_session_key, parent_task_id))
        return created

    async def drop(
        self, *, parent_session_key: str, parent_task_id: str | None, reason: str
    ) -> None:
        """Record that this group must not wake its parent (e.g. it was aborted)."""

        await self._outbox.drop(self._delivery(parent_session_key, parent_task_id), reason=reason)

    async def dropped(self, *, parent_session_key: str | None, reason: str) -> list[dict[str, Any]]:
        """The parent's groups dropped for *reason*, oldest first (any parent's: ``None``)."""

        rows = await self._outbox.dropped(reason=reason, dest_session_key=parent_session_key)
        return [subagent_wake_from_delivery(row) for row in rows]

    async def redrop(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str | None,
        reason: str,
        new_reason: str,
    ) -> None:
        """Give a group dropped for *reason* the reason *new_reason* instead.

        It stays dropped. A held wake (``parent_recovering``) a resumed turn
        settled becomes final this way: :meth:`reopen` no longer matches it.
        """

        await self._outbox.redrop(
            _delivery_id(parent_session_key, parent_task_id), reason=reason, new_reason=new_reason
        )

    async def reopen(self, *, parent_session_key: str, parent_task_id: str, reason: str) -> None:
        """Put a group dropped for *reason* back to ``awaiting``.

        For a wake that was only held back (``parent_recovering``): the group
        then wakes its parent like any closed group, once. A row dropped for
        another reason, or no longer dropped, is left as it is.
        """

        await self._outbox.reopen(_delivery_id(parent_session_key, parent_task_id), reason=reason)

    def begin(self, parent_session_key: str, parent_task_id: str | None) -> None:
        """Mark a group as being delivered by this process (the worker skips it)."""

        self._enter(group_key(parent_session_key, parent_task_id))

    def release(self, parent_session_key: str, parent_task_id: str | None) -> None:
        """The sender gave up without an outcome (it was cancelled).

        The row stays ``pending``; the worker takes it once its lease ran out.
        """

        self._in_flight.pop(group_key(parent_session_key, parent_task_id), None)

    def begin_send(self, parent_session_key: str, parent_task_id: str) -> None:
        """The wake is about to be enqueued: until its outcome is in, it is not given up on.

        Call it *before* the last look at the row. A give-up that came first
        is then seen by that look, and one that comes later finds this mark.
        However old the wake looks: the clock jumps when the computer slept.
        """

        self._sending.add(group_key(parent_session_key, parent_task_id))

    def end_send(self, parent_session_key: str, parent_task_id: str) -> None:
        """Nothing was enqueued after :meth:`begin_send` (else the outcome ends it)."""

        self._sending.discard(group_key(parent_session_key, parent_task_id))

    def reporter(self, parent_session_key: str, parent_task_id: str | None) -> Report:
        """A once-only callback that records a delivery's outcome.

        ``None`` marks the wake delivered, an error schedules a retry. It may
        be called long after the sender returned (see the module docstring).
        Create it right after :meth:`claim` / :meth:`begin`: it belongs to
        that attempt.
        """

        reported = False
        token = self._token(group_key(parent_session_key, parent_task_id))

        async def report(error: BaseException | None) -> None:
            nonlocal reported
            if reported:
                return
            reported = True
            if error is None:
                await self.delivered(parent_session_key, parent_task_id, token=token)
            else:
                await self.failed(
                    parent_session_key,
                    parent_task_id,
                    f"{type(error).__name__}: {error}",
                    token=token,
                )

        return report

    async def still_pending(self, row: dict[str, Any]) -> bool:
        """Whether *row* (from :meth:`due`) is still waiting to be delivered."""

        current = await self._outbox.get(subagent_wake_delivery_id(row["group_key"]))
        return current is not None and current.get("state") == PENDING

    async def delivered(
        self, parent_session_key: str, parent_task_id: str | None, *, token: int | None = None
    ) -> None:
        key = group_key(parent_session_key, parent_task_id)
        try:
            # A row dropped meanwhile (its parent was aborted) stays dropped.
            await self._outbox.delivered(subagent_wake_delivery_id(key))
        finally:
            # Only once the row is written: until then the worker must not
            # take it for a retry. Should the write fail, the retry finds the
            # wake turn by its idempotency key and does not enqueue another.
            self._sending.discard(key)
            self._leave(key, token)

    async def failed(
        self,
        parent_session_key: str,
        parent_task_id: str | None,
        error: str,
        *,
        token: int | None = None,
    ) -> None:
        """Schedule a retry with backoff, or drop the wake once it is too old."""

        key = group_key(parent_session_key, parent_task_id)
        try:
            await self._outbox.failed(subagent_wake_delivery_id(key), error)
        finally:
            self._sending.discard(key)
            self._leave(key, token)

    async def expire(self, row: dict[str, Any]) -> bool:
        """Drop *row* when it is past :data:`MAX_PENDING_AGE_S`; ``True`` if it was.

        Not while it is being enqueued (:meth:`begin_send`).
        """

        if row["group_key"] in self._sending:
            return False
        dropped = await self._outbox.expire(
            {**row, "delivery_id": subagent_wake_delivery_id(row["group_key"])}
        )
        if dropped:
            self._in_flight.pop(row["group_key"], None)
        return dropped

    async def due(self, limit: int = 50) -> list[dict[str, Any]]:
        """Pending rows to hand off now: due, and not being delivered right now.

        A hand-off in flight for longer than :data:`IN_FLIGHT_STALE_S` no
        longer keeps the worker off its row, unless it is being enqueued.
        """

        now = self._clock()
        stale_ms = int(IN_FLIGHT_STALE_S * 1000)
        due: list[dict[str, Any]] = []
        for delivery in await self._outbox.due(limit):
            row = subagent_wake_from_delivery(delivery)
            if row["group_key"] in self._sending:
                continue
            entry = self._in_flight.get(row["group_key"])
            if entry is not None and now - entry[1] < stale_ms:
                continue
            if entry is not None:
                log.warning(
                    "subagent_wakes.in_flight_stale",
                    parent_session_key=row["parent_session_key"],
                    parent_task_id=row.get("parent_task_id"),
                )
            due.append(row)
        return due


#: Hands one pending row off for delivery and reports the outcome through the
#: callback (maybe after it returned); raises when the hand-off itself failed.
Deliver = Callable[[dict[str, Any], Report], Awaitable[None]]


class SubagentWakeWorker:
    """Retries pending wakes; drains the leftovers of a previous process first."""

    def __init__(
        self,
        outbox: SubagentWakeOutbox,
        deliver: Deliver,
        *,
        interval_s: float = 1.0,
    ) -> None:
        self._outbox = outbox
        self._deliver = deliver
        self._interval_s = interval_s
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    def start(self) -> asyncio.Task[None]:
        if self._task is None or self._task.done():
            self._stopping.clear()
            self._task = asyncio.create_task(self._run(), name="subagent-wake-worker")
        return self._task

    async def stop(self) -> None:
        self._stopping.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def run_once(self) -> int:
        """Hand every due row off once; return how many were handed off."""

        handed_off = 0
        for row in await self._outbox.due():
            if self._stopping.is_set():
                break
            if not await self._outbox.still_pending(row):
                continue  # dropped or delivered since the pass began
            if await self._outbox.expire(row):
                continue
            parent = row["parent_session_key"]
            parent_task_id = row.get("parent_task_id")
            self._outbox.begin(parent, parent_task_id)
            report = self._outbox.reporter(parent, parent_task_id)
            try:
                await self._deliver(row, report)
            except Exception as exc:  # noqa: BLE001 - recorded, retried with backoff
                await report(exc)
                continue
            except BaseException:
                self._outbox.release(parent, parent_task_id)
                raise
            handed_off += 1
        return handed_off

    async def _prune(self) -> None:
        try:
            await self._outbox.prune()
        except Exception:  # noqa: BLE001 - pruning is housekeeping
            log.warning("subagent_wakes.prune_failed", exc_info=True)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        next_prune = loop.time()
        while not self._stopping.is_set():
            if loop.time() >= next_prune:
                next_prune = loop.time() + PRUNE_INTERVAL_S
                await self._prune()
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the worker must keep running
                log.warning("subagent_wakes.worker_pass_failed", exc_info=True)
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._interval_s)
            except TimeoutError:
                continue


_outbox: SubagentWakeOutbox | None = None


def set_wake_outbox(outbox: SubagentWakeOutbox | None) -> None:
    """Install (or clear, with ``None``) the gateway's outbox."""

    global _outbox
    _outbox = outbox


def get_wake_outbox() -> SubagentWakeOutbox | None:
    return _outbox
