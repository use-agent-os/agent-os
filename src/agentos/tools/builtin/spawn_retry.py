"""``sessions_spawn(retry_of=...)``: the next attempt of a child run.

A retry starts a new child session for the same work, in the previous
attempt's managed worktree when it had one (an ACP harness), and marks the
previous attempt superseded, so a late completion from it is ignored
(``session.attempts.stale_attempt``); one that arrives while the retry is
still starting is held until its spawn's outcome, and reported when the
spawn fails (``attempts.hold_completion``). Once the retry has started, the previous
attempt's session is closed (``lifecycle``), so no message restarts it; a
retry whose spawn fails leaves it open and current. A mark left with no
successor row -- the release's clearing write failed, or a restart came
between the claim and the spawn's outcome -- is treated as released: at
boot (:func:`release_stranded_superseded_marks`), in the message refusal
and in the retry claim. Only the parent session
that spawned the child may retry it, from a turn of the same requester (a
turn with no human sender of its own -- a wake, a queued turn -- is the
parent's own), and only the latest attempt of a chain. ``[subagents] max_retries`` (default 3) caps
the retries of one chain.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import structlog

from agentos.session import attempts
from agentos.session.keys import canonicalize_session_key, is_acp_key
from agentos.tools.types import ToolContext, ToolError

log = structlog.get_logger(__name__)

_retry_locks: dict[str, asyncio.Lock] = {}


@dataclass
class RetryPlan:
    """A claimed retry of *previous_key*: the attempt record of the new child."""

    previous_key: str
    previous_origin: dict[str, Any]
    #: The session that spawned the previous attempt (and spawns this one).
    parent_key: str
    attempt: dict[str, Any]
    runtime: str
    previous_record: dict[str, Any] = field(default_factory=dict)
    previous_requester: Any = None
    worktree: dict[str, Any] | None = None
    #: The parent's turn that asked for the retry.
    turn_id: str | None = None

    @property
    def previous_task(self) -> str:
        task = self.previous_origin.get("task")
        return task if isinstance(task, str) else ""


def max_retries(gateway_config: Any) -> int:
    """``[subagents] max_retries`` (default :data:`attempts.DEFAULT_MAX_RETRIES`)."""
    value = getattr(getattr(gateway_config, "subagents", None), "max_retries", None)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return attempts.DEFAULT_MAX_RETRIES


def _field(row: Any, name: str) -> Any:
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def _refused(message: str) -> ToolError:
    return ToolError(f"{attempts.RETRY_REFUSED}: {message}")


def _same_or_refused(previous_key: str, name: str, previous: Any, asked: str | None) -> None:
    asked = (asked or "").strip()
    if not asked:
        return
    was = previous.strip() if isinstance(previous, str) else ""
    if asked.lower() != was.lower():
        raise _refused(
            f"{previous_key} ran with {name}={was or None!r}; a retry keeps it. "
            f"Drop {name}, or spawn a new child without retry_of"
        )


async def write_origin_key(mgr: Any, session_key: str, key: str, value: Any) -> None:
    """Write one ``origin`` key of *session_key* without rewriting the rest of the row."""
    from agentos.gateway.session_services import get_session_storage

    storage = get_session_storage(mgr)
    write = getattr(storage, "set_session_origin_key", None)
    if callable(write):
        if is_acp_key(session_key):
            # The ACP manager rewrites this row's origin under its guard.
            from agentos.acp.manager import get_acp_manager

            manager = get_acp_manager()
            guard = getattr(manager, "row_guard", None)
            if callable(guard):
                async with guard(session_key):
                    await write(session_key, key, value)
                return
        await write(session_key, key, value)
        return
    row = await mgr.get_session(session_key)
    if row is None:
        return
    origin = dict(_field(row, "origin") or {})
    if value is None:
        origin.pop(key, None)
    else:
        origin[key] = value
    await mgr.update(session_key, origin=origin)


async def write_attempt(mgr: Any, session_key: str, record: dict[str, Any]) -> None:
    """Write *record* as the attempt of *session_key*."""
    await write_origin_key(mgr, session_key, attempts.ATTEMPT_ORIGIN_KEY, record)


async def claim_retry(
    mgr: Any,
    ctx: ToolContext | None,
    retry_of: str,
    *,
    parent_session_key: str,
    runtime: str | None,
    gateway_config: Any,
    agent_id: str | None = None,
    acp_agent: str | None = None,
) -> RetryPlan:
    """Check that the caller may retry *retry_of*, and mark it superseded.

    Raises a ``RETRY_REFUSED`` / ``RETRY_LIMIT_REACHED`` tool error. The mark
    is taken under a per-parent lock, so two retries of one attempt cannot
    both start; :func:`release_retry` takes it back when the spawn fails.
    """
    previous_key = canonicalize_session_key(retry_of.strip())
    parent = canonicalize_session_key(parent_session_key)
    turn_id = ctx.task_id if ctx is not None else None
    lock = _retry_locks.setdefault(parent, asyncio.Lock())
    async with lock:
        row = await mgr.get_session(previous_key) if previous_key else None
        if row is None:
            raise _refused(f"no child session {retry_of!r} to retry")
        spawned_by = _field(row, "spawned_by") or _field(row, "parent_session_key")
        if not isinstance(spawned_by, str) or canonicalize_session_key(spawned_by) != parent:
            raise _refused(
                f"{previous_key} was not spawned by this session; only the session that "
                "spawned a child may retry it"
            )
        origin = dict(_field(row, "origin") or {})
        kind = origin.get("kind")
        previous_runtime = "acp" if kind == "acp" or is_acp_key(previous_key) else "subagent"
        if kind not in ("subagent", "acp"):
            raise _refused(f"{previous_key} is not a spawned subagent or harness session")
        if runtime and runtime != previous_runtime:
            raise _refused(f"{previous_key} ran with runtime={previous_runtime!r}, not {runtime!r}")
        # The next attempt of the same work, by the same agent and harness: a
        # different one is a new spawn, not attempt N+1.
        _same_or_refused(previous_key, "agent_id", _field(row, "agent_id"), agent_id)
        previous_harness = origin.get("agent_id") if previous_runtime == "acp" else None
        _same_or_refused(previous_key, "acp_agent", previous_harness, acp_agent)
        from agentos.gateway.approval_custody import child_requester

        previous_requester = child_requester(previous_key)
        record = attempts.attempt_of(origin)
        recorded = record.get("requester") if record is not None else None
        current = ctx.requester.sender_id if ctx is not None and ctx.requester else None
        if current and recorded and current != recorded:
            raise _refused(
                "this child was started for another person in this chat; only their own "
                "turn (or the agent's own follow-up) may retry it"
            )
        from agentos.gateway.session_services import get_session_storage

        # The mark can be lost (a whole-row write, a restart): the retry's row
        # says it. And a mark can outlive its retry (the release's clearing
        # write failed, or a restart came between the claim and the spawn's
        # outcome): with no successor row and no spawn still starting in this
        # process, that mark is stranded and the attempt is current again.
        later = await attempts.retried_by(get_session_storage(mgr), previous_key, spawned_by)
        previous_id = str((record or {}).get("id") or "")
        starting = attempts.retry_starting_here(previous_id)
        stranded = (
            record is not None
            and later is None
            and not starting
            and attempts.unfinished_mark(record) is not None
        )
        if later or (record is not None and attempts.stale_attempt(origin, None) and not stranded):
            later = later or (record or {}).get("superseded_by_session")
            raise _refused(
                f"{previous_key} was already retried"
                + (f"; retry the latest attempt, {later}" if later else "")
                + ("; its retry is still starting" if starting and not later else "")
            )
        cap = max_retries(gateway_config)
        number = attempts.attempt_number(origin)
        if number - 1 >= cap:
            raise ToolError(
                f"{attempts.RETRY_LIMIT_REACHED}: {previous_key} is attempt {number}; "
                f"[subagents] max_retries ({cap}) allows no further retry of this task. "
                "Report the failure to the user instead of trying again."
            )
        if stranded:
            # The new claim's mark overwrites the stranded one below.
            log.info("subagent.retry.stranded_mark_released", previous=previous_key)
        attempt = attempts.next_attempt(previous_key, origin, requester=current or recorded)
        # A child spawned before attempts were recorded gets its record now.
        previous_record = dict(record) if record is not None else attempts.first_attempt()
        previous_record["superseded_by"] = attempt["id"]
        previous_id = str(previous_record["id"])
        attempts.note_superseded(previous_id)
        # Until the spawn's outcome, a completion of the previous attempt is held.
        attempts.retry_pending(previous_id)
        try:
            await write_attempt(mgr, previous_key, previous_record)
        except BaseException:
            # No plan is returned, so no release follows. The write can have landed
            # all the same (a cancel does not take it back): the mark is cleared here.
            attempts.forget_superseded(previous_id)
            held = attempts.retry_released(previous_id)
            clear = asyncio.get_running_loop().create_task(
                _clear_mark(mgr, previous_key, previous_record)
            )
            _releases.add(clear)
            clear.add_done_callback(_releases.discard)
            try:
                await asyncio.shield(clear)
            finally:
                _recheck_group(
                    mgr, parent, origin, turn_id, after=_deliver_held(held, previous_key)
                )
            raise
    worktree = origin.get("worktree") if previous_runtime == "acp" else None
    log.info(
        "subagent.retry.claimed",
        previous=previous_key,
        attempt=attempt["number"],
        runtime=previous_runtime,
    )
    return RetryPlan(
        previous_key=previous_key,
        previous_origin=origin,
        parent_key=parent,
        attempt=attempt,
        runtime=previous_runtime,
        previous_record=previous_record,
        previous_requester=previous_requester,
        worktree=dict(worktree) if isinstance(worktree, dict) else None,
        turn_id=turn_id,
    )


async def _clear_mark(mgr: Any, previous_key: str, marked: dict[str, Any]) -> None:
    """Take back the mark of a claim that did not finish; never raises.

    When the row write fails, the message refusal is told instead
    (``note_released_mark``): no retry was started, so none stands behind the mark.
    """
    record = {k: v for k, v in marked.items() if k != "superseded_by"}
    try:
        await write_attempt(mgr, previous_key, record)
    except Exception:  # noqa: BLE001 - the claim's own error is what the caller sees
        log.warning("subagent.retry.release_failed", previous=previous_key, exc_info=True)
        from agentos.session_messaging.policy import note_released_mark

        note_released_mark(str(marked["id"]), str(marked["superseded_by"]))


async def release_retry(mgr: Any, plan: RetryPlan) -> None:
    """The retry's spawn failed: the previous attempt is current again.

    A spawn can fail after its child already started (any error late in the
    spawn). That child is fenced (its completion is ignored, as a superseded
    attempt's is) and stopped, so only one attempt of the chain stays live.

    What is in this process goes first, with no ``await`` in between: the
    fence moves to the failed attempt, and the completions held meanwhile are
    taken back. The row writes and the stop run on their own (shielded): a
    second cancel of the caller (stop pressed twice) does not leave them half
    done, and the held completions are delivered whatever ends the call.
    """
    attempts.forget_superseded(str(plan.previous_record.get("id") or ""))
    attempts.note_superseded(str(plan.attempt.get("id") or ""))
    held = attempts.retry_released(str(plan.previous_record.get("id") or ""))
    release = asyncio.get_running_loop().create_task(_release_rows(mgr, plan))
    _releases.add(release)
    release.add_done_callback(_releases.discard)
    try:
        await asyncio.shield(release)
    finally:
        # The previous attempt is current again: what it reported meanwhile is
        # delivered (a delivery that reads the row before its write lands sees
        # the released retry: ``attempts.RELEASED``).
        delivered = _deliver_held(held, plan.previous_key)
        _recheck_group(mgr, plan.parent_key, plan.previous_origin, plan.turn_id, after=delivered)


#: Row writes of released retries still running (a strong reference each).
_releases: set[asyncio.Task[None]] = set()


async def _release_rows(mgr: Any, plan: RetryPlan) -> None:
    """The previous attempt's row is current again; the failed spawn's child is stopped.

    Each write stands alone: a failed clearing write must not skip fencing
    the child the failed spawn left, and a failed fence write must not skip
    stopping it. When the clearing write fails and no successor is left
    standing, the persisted mark is stranded -- this process knows it was
    released, so the message refusal is told (``note_released_mark``) and
    the attempt is not refused for good by a mark with no successor.
    """
    record = dict(plan.previous_record)
    record.pop("superseded_by", None)
    left = None
    successor_known = False
    try:
        cleared = True
        try:
            await write_attempt(mgr, plan.previous_key, record)
        except Exception:  # noqa: BLE001 - the spawn's own error is what the caller sees
            cleared = False
            log.warning("subagent.retry.release_failed", previous=plan.previous_key, exc_info=True)
        try:
            # A row the failed spawn left behind names the previous attempt as
            # retried (``attempts.retried_by``): it no longer does.
            from agentos.gateway.session_services import get_session_storage

            left = await attempts.retried_by(
                get_session_storage(mgr), plan.previous_key, plan.parent_key
            )
            successor_known = True
            if left is not None:
                row = await mgr.get_session(left)
                mine = attempts.attempt_of(_field(row, "origin") if row is not None else None)
                if mine is not None and mine.get("id") == plan.attempt["id"]:
                    try:
                        await write_attempt(
                            mgr,
                            left,
                            {**mine, "released": True, "superseded_by": attempts.RELEASED_MARK},
                        )
                    except Exception:  # noqa: BLE001 - it is still stopped and closed below
                        log.warning(
                            "subagent.retry.release_failed",
                            previous=plan.previous_key,
                            exc_info=True,
                        )
                else:
                    # Another attempt's row: not this release's to fence, and
                    # a successor stands, so the mark is not stranded.
                    left = None
                    successor_known = False
        except Exception:  # noqa: BLE001 - the spawn's own error is what the caller sees
            left = None
            successor_known = False
            log.warning("subagent.retry.release_failed", previous=plan.previous_key, exc_info=True)
        if left is not None:
            await _stop_attempt(mgr, left, event="subagent.retry.stopped_released")
            # Closed as a replaced attempt is: a message would otherwise start it
            # again next to the previous attempt, in a harness's worktree.
            await _close_attempt(mgr, left, plan.runtime)
        if not cleared and successor_known:
            from agentos.session_messaging.policy import note_released_mark

            note_released_mark(
                str(plan.previous_record.get("id") or ""), str(plan.attempt.get("id") or "")
            )
            log.info("subagent.retry.stranded_mark_released", previous=plan.previous_key)
    finally:
        # Its harness may run in the worktree again (a retry suspended it).
        _resume_attempt(plan)


#: Deliveries of held completions and group rechecks still running (a strong reference each).
_deliveries: set[asyncio.Task[None]] = set()


def _deliver_held(held: list[Any], previous_key: str) -> list[asyncio.Task[None]]:
    """Deliver the completions held while a retry of *previous_key* was starting.

    Each goes through the completion announce as if it arrived now, so its
    report to the parent is claimed once like any other. It runs on its own,
    as a child's report does, not inside the parent's failed tool call.
    """
    tasks = []
    for item in held:
        log.info("subagent.retry.held_completion_delivered", previous=previous_key)
        task = asyncio.get_running_loop().create_task(_run_held(item.deliver, previous_key))
        _deliveries.add(task)
        task.add_done_callback(_deliveries.discard)
        tasks.append(task)
    return tasks


def _recheck_group(
    mgr: Any,
    parent_key: str,
    previous_origin: dict[str, Any],
    turn_id: str | None,
    *,
    after: list[asyncio.Task[None]] | None = None,
) -> None:
    """A retry started or did not: look again at the group of the attempt it retried.

    The group waited for that outcome. This look runs on its own, once the
    completions handed back (*after*) were announced: it can wait for the end
    of the turn this very call belongs to (``wake_group_after_retry``).
    """
    group = previous_origin.get("parent_task_id")
    if not isinstance(group, str) or not group:
        return

    async def _look() -> None:
        from agentos.gateway.subagent_announce import wake_group_after_retry
        from agentos.tools.builtin.sessions import _get_task_runtime

        if after:
            await asyncio.wait(after)
        try:
            await wake_group_after_retry(
                parent_key,
                group,
                retry_task_id=turn_id,
                session_manager=mgr,
                task_runtime=_get_task_runtime(),
            )
        except Exception:  # noqa: BLE001 - the boot reconcile still finds an awaiting group
            log.warning("subagent.retry.group_recheck_failed", parent=parent_key, exc_info=True)

    task = asyncio.get_running_loop().create_task(_look())
    _deliveries.add(task)
    task.add_done_callback(_deliveries.discard)


async def _run_held(step: Any, previous_key: str) -> None:
    try:
        await step()
    except Exception:  # noqa: BLE001 - logged; nothing else waits on it
        log.warning("subagent.retry.held_completion_failed", previous=previous_key, exc_info=True)


async def suspend_attempt(mgr: Any, plan: RetryPlan) -> None:
    """Before a harness retry starts in the previous attempt's worktree: stop that one.

    Its running turn is stopped and its harness process closed, and it
    refuses turns until the retry's outcome (``AcpSessionManager.suspend``):
    a started retry closes it for good (:func:`finish_retry`), a failed one
    lets it take turns again (:func:`release_retry`). Raises when the
    harness could not be stopped: the retry does not start next to it.
    """
    if plan.worktree is None:
        return
    await _stop_attempt(mgr, plan.previous_key, event="subagent.retry.stopped_before_spawn")
    from agentos.acp.manager import get_acp_manager

    manager = get_acp_manager()
    if manager is None:
        return
    try:
        await manager.suspend(plan.previous_key, reason=SUPERSEDED_CLOSE_REASON)
    except Exception as exc:
        log.warning("subagent.retry.suspend_failed", previous=plan.previous_key, exc_info=True)
        raise ToolError(
            f"{plan.previous_key} could not be stopped before its retry starts in the "
            "same worktree; try again"
        ) from exc
    log.info("subagent.retry.suspended_previous", previous=plan.previous_key)


def _resume_attempt(plan: RetryPlan) -> None:
    if plan.worktree is None:
        return
    from agentos.acp.manager import get_acp_manager

    manager = get_acp_manager()
    resume = getattr(manager, "resume", None) if manager is not None else None
    if callable(resume):
        resume(plan.previous_key)


async def _stop_attempt(mgr: Any, session_key: str, *, event: str) -> None:
    """Stop what still runs in the child *session_key* (its late end is fenced either way)."""
    from agentos.tools.builtin.sessions import _get_task_runtime

    try:
        runtime = _get_task_runtime()
    except Exception:  # noqa: BLE001 - no runtime, nothing running to stop
        return
    from agentos.gateway.run_abort import stop_child_sessions

    try:
        stopped = await stop_child_sessions(runtime, mgr, [session_key])
    except Exception:  # noqa: BLE001 - its late end is fenced either way
        log.warning("subagent.retry.stop_failed", session=session_key, exc_info=True)
        return
    if stopped:
        log.info(event, session=session_key, stopped=stopped)


#: ``closed_reason`` / close source of an attempt a retry replaced.
SUPERSEDED_CLOSE_REASON = "superseded_by_retry"


async def _close_attempt(mgr: Any, key: str, runtime: str) -> None:
    """Close the attempt session *key* a retry replaced, or a failed retry left.

    It takes no further message: one (a peer's ``sessions_send``) would
    otherwise start a turn there again, for a harness in the worktree the
    current attempt works in. A harness session is closed by the harness
    manager (process, ``origin.closed``, ``lifecycle``), any other through the
    session manager.
    """
    try:
        if runtime == "acp" or is_acp_key(key):
            from agentos.acp.manager import get_acp_manager

            manager = get_acp_manager()
            if manager is None:
                # No harness runtime: nothing runs there; the row is closed directly.
                await _close_harness_row(mgr, key)
                return
            try:
                await manager.close(key, reason=SUPERSEDED_CLOSE_REASON)
            except KeyError:
                raise
            except Exception:  # noqa: BLE001 - the row is closed below instead
                # Left open, a message would start its harness again in the
                # worktree the retry works in: close the row and its queue.
                log.warning("subagent.retry.close_failed", previous=key, exc_info=True)
                await _close_harness_row(mgr, key, cancel=True)
                log.info("subagent.retry.closed_previous_row", previous=key)
                return
            log.info("subagent.retry.closed_previous", previous=key)
            return
        close = getattr(mgr, "close_session", None)
        if callable(close):
            await close(key, source=SUPERSEDED_CLOSE_REASON)
    except KeyError:
        return  # the row is gone
    except Exception:  # noqa: BLE001 - the retry runs either way; its fence still holds
        log.warning("subagent.retry.close_failed", previous=key, exc_info=True)
        return
    log.info("subagent.retry.closed_previous", previous=key)


async def _close_harness_row(mgr: Any, key: str, *, cancel: bool = False) -> None:
    """Close the harness session *key* on its row: every turn path refuses it.

    With *cancel*, its queued and running turns are cancelled next (the
    session manager's close does that; it leaves a harness row's
    ``lifecycle`` to this).
    """
    await write_origin_key(mgr, key, "closed", True)
    await write_origin_key(mgr, key, "closed_reason", SUPERSEDED_CLOSE_REASON)
    set_lifecycle = getattr(mgr, "set_lifecycle", None)
    if callable(set_lifecycle):
        await set_lifecycle(key, "closed")
    close = getattr(mgr, "close_session", None)
    if cancel and callable(close):
        await close(key, source=SUPERSEDED_CLOSE_REASON)


async def finish_retry(mgr: Any, plan: RetryPlan, new_session_key: str) -> None:
    """The new attempt runs: name it on the previous one, stop and close that one.

    It runs on its own (shielded), as the release path does: a cancel of the
    parent's call after the retry has started does not leave the attempt it
    replaced neither stopped nor closed beside the new one.
    """
    finish = asyncio.get_running_loop().create_task(_finish_rows(mgr, plan, new_session_key))
    _finishes.add(finish)
    finish.add_done_callback(_finishes.discard)
    await asyncio.shield(finish)


#: Row writes of finished retries still running (a strong reference each).
_finishes: set[asyncio.Task[None]] = set()


async def _finish_rows(mgr: Any, plan: RetryPlan, new_session_key: str) -> None:
    """The previous attempt names its successor, and is stopped and closed."""
    for item in attempts.retry_started(str(plan.previous_record.get("id") or "")):
        # The retry runs: a completion of the previous attempt held meanwhile is stale.
        log.info("subagent.retry.held_completion_dropped", previous=plan.previous_key)
        await _run_held(item.drop, plan.previous_key)
    _recheck_group(mgr, plan.parent_key, plan.previous_origin, plan.turn_id)
    previous_record = dict(plan.previous_record)
    previous_record["superseded_by_session"] = new_session_key
    try:
        await write_attempt(mgr, plan.previous_key, previous_record)
    except Exception:  # noqa: BLE001 - the in-process mark still fences it
        log.warning("subagent.retry.mark_failed", previous=plan.previous_key, exc_info=True)
    await _stop_attempt(mgr, plan.previous_key, event="subagent.retry.stopped_previous")
    await _close_attempt(mgr, plan.previous_key, plan.runtime)


async def release_stranded_superseded_marks(mgr: Any) -> int:
    """Boot sweep: a ``superseded_by`` mark with no successor row is released.

    A restart between claiming a retry and its spawn's outcome -- or a
    release whose clearing row write failed before the restart -- leaves the
    previous attempt marked replaced with no successor: it would refuse
    every message, refuse a fresh retry, and lose its result. Each
    unfinished mark (``attempts.unfinished_mark``) is settled under the
    parent's claim lock, so a retry claimed by this process is never
    cleared under it, and one still starting is skipped. A mark whose
    successor row exists is a finish whose row write failed: the successor
    session is named on the row, as the finish would have. Returns how many
    stranded marks were released. Never raises: boot carries on, and a mark
    whose clearing write fails again is noted as released for the message
    refusal (``note_released_mark``) instead of stranding the attempt.
    """
    from agentos.gateway.session_services import get_session_storage

    storage = get_session_storage(mgr)
    list_unfinished = getattr(storage, "list_unfinished_superseded_sessions", None)
    if not callable(list_unfinished):
        return 0
    try:
        rows = await list_unfinished()
    except Exception:  # noqa: BLE001 - boot carries on without the sweep
        log.warning("subagent.retry.stranded_sweep_failed", exc_info=True)
        return 0
    released = 0
    for row in rows or []:
        key = _field(row, "session_key")
        if not isinstance(key, str) or not key:
            continue
        parent = _field(row, "spawned_by") or _field(row, "parent_session_key")
        if not isinstance(parent, str) or not parent:
            continue  # no parent to look the successor up under: leave the mark
        lock = _retry_locks.setdefault(canonicalize_session_key(parent), asyncio.Lock())
        try:
            async with lock:
                released += await _settle_unfinished_mark(mgr, storage, key, parent)
        except Exception:  # noqa: BLE001 - one row must not stop the sweep
            log.warning("subagent.retry.stranded_sweep_failed", previous=key, exc_info=True)
    if released:
        log.info("subagent.retry.stranded_marks_released", count=released)
    return released


async def _settle_unfinished_mark(mgr: Any, storage: Any, key: str, parent: Any) -> int:
    """Settle one unfinished mark; ``1`` when a stranded mark was released."""
    row = await mgr.get_session(key)
    record = attempts.attempt_of(_field(row, "origin") if row is not None else None)
    mark = attempts.unfinished_mark(record)
    if record is None or mark is None:
        return 0
    if attempts.retry_starting_here(str(record["id"])):
        return 0  # claimed by this process: its successor row may not exist yet
    later = await attempts.retried_by(storage, key, parent)
    if later is not None:
        # The retry started; only the finish's row write was lost.
        try:
            await write_attempt(mgr, key, {**record, "superseded_by_session": later})
        except Exception:  # noqa: BLE001 - the mark still fences it either way
            log.warning("subagent.retry.mark_failed", previous=key, exc_info=True)
        return 0
    cleared = {k: v for k, v in record.items() if k != "superseded_by"}
    try:
        await write_attempt(mgr, key, cleared)
    except Exception:  # noqa: BLE001 - noted as released below instead
        log.warning("subagent.retry.release_failed", previous=key, exc_info=True)
        from agentos.session_messaging.policy import note_released_mark

        note_released_mark(str(record["id"]), mark)
    attempts.forget_superseded(str(record["id"]))
    log.info("subagent.retry.stranded_mark_released", previous=key)
    return 1
