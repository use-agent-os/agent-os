"""Stop a session's run and every child run it spawned, and wait for the end.

``sessions.abort`` used to flip cancel flags and answer at once. The client
was told "aborted" while the run was still unwinding, the terminal frame was
whatever the cancel happened to leave behind, and coding-harness / subagent
children the run had spawned kept going. This module does the whole job:

1. capture the exact runs (task ids) of the session and of its descendants;
2. hold their terminal publication (:mod:`agentos.gateway.terminal_events`) so
   nothing the stream emits while the cancel lands is published on its own;
3. cancel the session's runs, then the children's (and their harness turns),
   and withdraw the approval prompts they were waiting on;
4. wait, bounded, until each run's terminal status is persisted -- the runtime
   then publishes ``session.event.done {state: "aborted", partial_text}``,
   ``task.cancelled`` and ``sessions.changed``;
5. report what was stopped, and which children are still running if the bound
   ran out.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import structlog

from agentos.session.keys import canonicalize_session_key
from agentos.session.models import SessionStatus

log = structlog.get_logger(__name__)

#: How long an abort waits for every stopped run to reach a persisted terminal.
ABORT_WAIT_TIMEOUT_S = 10.0
#: Cancel source recorded on child runs stopped because their parent was.
PARENT_ABORT_SOURCE = "parent_abort"
#: Cancel source of a child whose parent's turn another session stopped
#: (``TaskRuntime.preempt``): nobody is left to take its answer. Not the
#: user's doing, so it is never shown as theirs.
PARENT_PREEMPTED_SOURCE = "parent_preempted"
_MAX_DESCENDANT_DEPTH = 4
_MAX_DESCENDANTS = 64
_CHILD_PAGE_SIZE = 100


@dataclass
class AbortOutcome:
    """What an abort stopped."""

    #: Run (task) ids of the aborted session itself: the runs stopped, or the
    #: last run of a session ended while it waited for its children.
    aborted: list[str] = field(default_factory=list)
    #: Child session keys whose runs were stopped, or that were ended while
    #: they waited for children of their own.
    children_aborted: list[str] = field(default_factory=list)
    #: Session keys (the aborted one or a child) still running when the wait
    #: bound ran out.
    still_running: list[str] = field(default_factory=list)
    #: Pending approval ids withdrawn because their run was stopped.
    approvals_cancelled: list[str] = field(default_factory=list)


def _cancel_pending_approvals(session_keys: list[str]) -> list[str]:
    """Withdraw the prompts the stopped runs were waiting on.

    Nothing will consume their answer, and with no poll left to notice, the
    prompt would stay on every console until its lifespan ran out.
    """
    try:
        from agentos.application.approval_queue import get_approval_queue

        queue = get_approval_queue()
    except Exception:
        return []
    cancelled: list[str] = []
    for key in session_keys:
        try:
            cancelled.extend(queue.cancel_pending_for_session(key, resolved_by="abort"))
        except Exception:
            log.warning("sessions.abort.approval_cancel_failed", session_key=key, exc_info=True)
    return cancelled


def _acp_manager() -> Any:
    try:
        from agentos.acp.manager import get_acp_manager
    except Exception:  # pragma: no cover - the acp package ships with the engine
        return None
    return get_acp_manager()


def _acp_turn_active(manager: Any, session_key: str) -> bool:
    probe = getattr(manager, "is_turn_active", None)
    if not callable(probe):
        return False
    try:
        return bool(probe(session_key))
    except Exception:
        return False


async def _spawned_children(session_manager: Any, parent_key: str) -> list[str]:
    """Running child session rows recorded as spawned by ``parent_key``."""
    storage = getattr(session_manager, "_storage", None) or session_manager
    list_sessions = getattr(storage, "list_sessions", None)
    if not callable(list_sessions):
        return []
    keys: list[str] = []
    offset = 0
    while len(keys) < _MAX_DESCENDANTS:
        try:
            batch = await list_sessions(
                status=str(SessionStatus.RUNNING),
                spawned_by=parent_key,
                limit=_CHILD_PAGE_SIZE,
                offset=offset,
            )
        except TypeError:
            return keys
        except Exception:
            log.debug("sessions.abort.child_rows_failed", parent=parent_key, exc_info=True)
            return keys
        for row in batch or []:
            key = getattr(row, "session_key", None)
            if isinstance(key, str) and key and key not in keys:
                keys.append(key)
        if not batch or len(batch) < _CHILD_PAGE_SIZE:
            break
        offset += _CHILD_PAGE_SIZE
    return keys


async def _busy_descendants(task_runtime: Any, session_manager: Any, root: str) -> list[str]:
    """Sessions under *root*, at any depth, with a turn queued or running.

    Found from the runtime's side, by following each busy session's
    ``spawned_by`` up to *root*. The walk down from *root* cannot find them
    all: a subagent that reported keeps its finished row while a message sent
    to it later runs a turn, so neither the status filter of
    :func:`_spawned_children` nor the runtime's child runs (that turn is not
    one) sees it, and a session in between that is idle (a child that
    reported, whose own child was sent a message) ends the walk above it.
    """
    busy = getattr(task_runtime, "sessions_with_unfinished_work", None)
    get_session = getattr(session_manager, "get_session", None)
    if not callable(busy) or not callable(get_session):
        return []
    keys: list[str] = []
    for key in busy():
        current = canonicalize_session_key(key)
        if not current or current == root:
            continue
        for _depth in range(_MAX_DESCENDANT_DEPTH):
            try:
                row = await get_session(current)
            except Exception:
                log.debug("sessions.abort.busy_descendant_row_failed", child=key, exc_info=True)
                break
            spawned_by = getattr(row, "spawned_by", None) if row is not None else None
            if not isinstance(spawned_by, str) or not spawned_by:
                break
            current = canonicalize_session_key(spawned_by)
            if current == root:
                keys.append(canonicalize_session_key(key))
                break
    return keys


async def find_live_descendants(
    task_runtime: Any,
    session_manager: Any,
    session_key: str,
) -> list[str]:
    """Child sessions (any depth) of ``session_key`` that have a live run.

    Two sources, because neither sees every child: the runtime knows the
    queued/running child tasks it was handed with a ``parent_session_key``;
    the session rows know children whose current turn the user typed into the
    child directly (an ACP harness session), which carries no parent link.
    """
    live, _waiting = await _walk_descendants(task_runtime, session_manager, session_key)
    return live


async def _awaits_its_end(session_manager: Any, session_key: str) -> bool:
    from agentos.gateway.subagent_announce import awaits_its_end

    try:
        return await awaits_its_end(session_key, session_manager=session_manager)
    except Exception:
        log.debug("sessions.abort.waiting_check_failed", child=session_key, exc_info=True)
        return False


async def _walk_descendants(
    task_runtime: Any,
    session_manager: Any,
    session_key: str,
) -> tuple[list[str], list[str]]:
    """``session_key``'s descendants with a live run, and those waiting for children.

    A waiting one is a team coordinator that yielded to children of its own
    (:func:`agentos.gateway.subagent_announce.awaits_its_end`): usually no
    run of its own, but its children are live. The walk goes on through it,
    so they are stopped, and it is returned so the abort can end it too. One
    can be both: its yielding turn still closing, or a turn someone else put
    on it (``subagents steer``). A subagent left unreported with no run and
    no wake to come (the outbox gave up on its wake) is returned with them.
    """
    acp = _acp_manager()
    found: list[str] = []
    waiting: list[str] = []
    frontier = [canonicalize_session_key(session_key)]
    seen = set(frontier)
    # Busy sessions the walk below may not come to, taken with the root's own.
    busy_below = await _busy_descendants(task_runtime, session_manager, frontier[0])
    for _depth in range(_MAX_DESCENDANT_DEPTH):
        next_frontier: list[str] = []
        for parent in frontier:
            candidates: list[str] = []
            child_keys = getattr(task_runtime, "active_child_session_keys", None)
            if callable(child_keys):
                candidates.extend(child_keys(parent))
            for key in await _spawned_children(session_manager, parent):
                if key not in candidates:
                    candidates.append(key)
            if busy_below:
                candidates.extend(key for key in busy_below if key not in candidates)
                busy_below = []
            for child in candidates:
                child = canonicalize_session_key(child)
                if child in seen:
                    continue
                seen.add(child)
                live = bool(task_runtime.active_task_ids(child)) or _acp_turn_active(acp, child)
                waits = await _awaits_its_end(session_manager, child)
                if waits:
                    waiting.append(child)
                if live:
                    found.append(child)
                if not (live or waits):
                    continue
                next_frontier.append(child)
                if len(found) >= _MAX_DESCENDANTS:
                    return found, waiting
        if not next_frontier:
            break
        frontier = next_frontier
    return found, waiting


async def _close_to_wakes(
    task_runtime: Any,
    waiting: list[str],
    known: dict[str, list[str]],
    *,
    root: str,
    source: str,
    reason: str,
    below_source: str = PARENT_ABORT_SOURCE,
) -> dict[str, list[str]]:
    """Close the waiting sessions a stop will end to their wakes, before it stops the rest.

    Ending them comes last (:func:`_end_waiting_sessions`), once every run
    below is stopped; a wake let in on one meanwhile would run while the stop
    is still busy (:func:`agentos.gateway.subagent_announce.close_to_wakes`).
    *known* are the runs the stop saw on each session. Returns, per session,
    the runs that arrived since and were stopped here.
    """
    from agentos.gateway.subagent_announce import close_to_wakes

    arrived: dict[str, list[str]] = {}
    for key in waiting:
        try:
            runs = await close_to_wakes(
                key,
                task_runtime=task_runtime,
                source=source if key == root else below_source,
                reason=reason if key == root else below_source,
                known_runs=known.get(key, []),
            )
        except Exception:
            log.warning("sessions.abort.close_to_wakes_failed", child=key, exc_info=True)
            continue
        if runs:
            arrived[key] = runs
    return arrived


def _with_arrived(
    ended: list[tuple[str, list[str]]], arrived: dict[str, list[str]]
) -> list[tuple[str, list[str]]]:
    """*ended*, and each session whose arrived wake was stopped and that it lacks.

    Such a wake's end reports its session, so ending it found nothing left
    to do: its runs are the ones stopped.
    """
    seen = {key for key, _runs in ended}
    return [*ended, *((key, runs) for key, runs in arrived.items() if key not in seen)]


async def _end_waiting_sessions(
    task_runtime: Any,
    session_manager: Any,
    waiting: list[str],
    *,
    root: str,
    source: str,
    reason: str,
    below_source: str = PARENT_ABORT_SOURCE,
) -> list[tuple[str, list[str]]]:
    """End the stopped sessions that waited for their children, deepest first.

    Each is reported to its parent as cancelled
    (:func:`agentos.gateway.subagent_announce.end_waiting_session`): by the
    abort's *source* when it is the session you stopped (its parent hears of
    it, as of any child you stop), else as ``parent_abort`` (its parent was
    stopped too, and is not woken). A turn still live on one is stopped as
    well: its wake, enqueued meanwhile, whose end then reports it, or
    somebody else's turn (``subagents steer``), which reports nothing.
    Returns each session ended here with its runs concerned: the run
    reported for it, or the live runs stopped (the caller may wait for
    those). One that a stopped turn of its own had reported already is not
    among them.
    """
    from agentos.gateway.subagent_announce import end_waiting_session

    ended: list[tuple[str, list[str]]] = []
    for key in reversed(waiting):
        own_source = source if key == root else below_source
        try:
            run_id = await end_waiting_session(
                key,
                source=own_source,
                session_manager=session_manager,
                task_runtime=task_runtime,
            )
            # After the end, which waits for a wake being enqueued just now.
            live = list(task_runtime.active_task_ids(key))
            if live:
                await task_runtime.cancel(
                    session_key=key,
                    source=own_source,
                    reason=reason if key == root else below_source,
                )
        except Exception:
            log.warning("sessions.abort.waiting_session_failed", child=key, exc_info=True)
            continue
        if run_id:
            ended.append((key, [run_id]))
        elif live:
            ended.append((key, live))
    return ended


async def _cancel_child_runs(
    task_runtime: Any,
    children: list[str],
    child_runs: dict[str, list[str]],
    acp: Any,
    *,
    source: str = PARENT_ABORT_SOURCE,
    stopped_by: str = "user",
) -> None:
    """Cancel each child's runs and harness turn, in the order given.

    *source* and *stopped_by* say why: your abort of the parent (the
    default), or a session stopping the parent's turn.
    """
    for child in children:
        if acp is not None and _acp_turn_active(acp, child):
            note_stop = getattr(acp, "note_stop", None)
            if callable(note_stop):
                note_stop(child, stopped_by)
        await task_runtime.cancel(session_key=child, source=source, reason=source)
        # A runtime-driven harness turn stops with its task (the dispatch
        # cancels the harness on the way out); only a harness turn with no
        # task behind it needs the manager's own cancel.
        if not child_runs.get(child) and acp is not None and _acp_turn_active(acp, child):
            try:
                await acp.cancel(child, reason=source)
            except Exception:
                log.warning("sessions.abort.acp_cancel_failed", child=child, exc_info=True)


async def stop_descendants(task_runtime: Any, session_manager: Any, session_key: str) -> list[str]:
    """Stop everything under ``session_key``, which has itself just ended.

    For a subagent reported while its team still worked for it (its turn
    failed after it handed the work out): nobody is left to take the team's
    answer. Live runs are cancelled as under an abort, deepest first, and
    sessions waiting for children of their own are ended. Returns the
    session keys stopped. Does not wait.
    """
    session_key = canonicalize_session_key(session_key)
    children, waiting = await _walk_descendants(task_runtime, session_manager, session_key)
    acp = _acp_manager()
    child_runs = {child: list(task_runtime.active_task_ids(child)) for child in children}
    arrived = await _close_to_wakes(
        task_runtime,
        waiting,
        child_runs,
        root=session_key,
        source=PARENT_ABORT_SOURCE,
        reason=PARENT_ABORT_SOURCE,
    )
    stopped: list[str] = []
    for child in reversed(children):
        try:
            await _cancel_child_runs(task_runtime, [child], child_runs, acp)
        except Exception:
            log.warning("run_abort.stop_child_failed", child=child, exc_info=True)
            continue
        stopped.append(child)
    _cancel_pending_approvals(children)
    ended = await _end_waiting_sessions(
        task_runtime,
        session_manager,
        waiting,
        root=session_key,
        source=PARENT_ABORT_SOURCE,
        reason=PARENT_ABORT_SOURCE,
    )
    ended = _with_arrived(ended, arrived)
    return stopped + [key for key, _runs in ended if key not in stopped]


async def _turn_children(
    task_runtime: Any, session_manager: Any, session_key: str, task_id: str
) -> list[str]:
    """The child sessions turn ``task_id`` of ``session_key`` spawned that are not over.

    From the runtime (their live runs name the turn) and from the session rows
    (a child that waits for children of its own has no run, but its row records
    the turn that spawned it).
    """
    keys: list[str] = []
    of_task = getattr(task_runtime, "child_session_keys_of_task", None)
    if callable(of_task):
        keys.extend(canonicalize_session_key(key) for key in of_task(task_id))
    get_session = getattr(session_manager, "get_session", None)
    if not callable(get_session):
        return keys
    for key in await _spawned_children(session_manager, session_key):
        if key in keys:
            continue
        try:
            row = await get_session(key)
        except Exception:
            log.debug("sessions.preempt.child_row_failed", child=key, exc_info=True)
            continue
        origin = getattr(row, "origin", None) if row is not None else None
        if isinstance(origin, dict) and origin.get("parent_task_id") == task_id:
            keys.append(key)
    return keys


async def stop_turn_children(
    task_runtime: Any, session_manager: Any, session_key: str, task_id: str
) -> list[str]:
    """Stop what turn ``task_id`` of ``session_key`` started, and everything under it.

    For a turn that is replaced while it runs (``TaskRuntime.preempt``): the
    subagents and harness children it spawned have nobody left to answer. The
    session's other children -- an earlier turn's, still owed a wake -- are
    left alone. Stopped as under an abort: live runs are cancelled deepest
    first, sessions waiting for children of their own are ended, and none of
    them wakes its parent. They end as ``PARENT_PREEMPTED_SOURCE``, stopped by
    a session: an abort's ``parent_abort`` would show them as stopped by you.
    Returns the session keys stopped. Does not wait.
    """
    session_key = canonicalize_session_key(session_key)
    acp = _acp_manager()
    children: list[str] = []
    waiting: list[str] = []
    for child in await _turn_children(task_runtime, session_manager, session_key, task_id):
        live = bool(task_runtime.active_task_ids(child)) or _acp_turn_active(acp, child)
        waits = await _awaits_its_end(session_manager, child)
        if not (live or waits):
            continue
        if live and child not in children:
            children.append(child)
        if waits and child not in waiting:
            waiting.append(child)
        below, below_waiting = await _walk_descendants(task_runtime, session_manager, child)
        children.extend(key for key in below if key not in children)
        waiting.extend(key for key in below_waiting if key not in waiting)
    if not children and not waiting:
        return []
    child_runs = {child: list(task_runtime.active_task_ids(child)) for child in children}
    arrived = await _close_to_wakes(
        task_runtime,
        waiting,
        child_runs,
        root=session_key,
        source=PARENT_PREEMPTED_SOURCE,
        reason=PARENT_PREEMPTED_SOURCE,
        below_source=PARENT_PREEMPTED_SOURCE,
    )
    stopped: list[str] = []
    for child in reversed(children):
        try:
            await _cancel_child_runs(
                task_runtime,
                [child],
                child_runs,
                acp,
                source=PARENT_PREEMPTED_SOURCE,
                stopped_by="session",
            )
        except Exception:
            log.warning("run_abort.stop_child_failed", child=child, exc_info=True)
            continue
        stopped.append(child)
    _cancel_pending_approvals(children)
    ended = await _end_waiting_sessions(
        task_runtime,
        session_manager,
        waiting,
        root=session_key,
        source=PARENT_PREEMPTED_SOURCE,
        reason=PARENT_PREEMPTED_SOURCE,
        below_source=PARENT_PREEMPTED_SOURCE,
    )
    ended = _with_arrived(ended, arrived)
    return stopped + [key for key, _runs in ended if key not in stopped]


async def stop_child_sessions(
    task_runtime: Any,
    session_manager: Any,
    roots: list[str],
) -> list[str]:
    """Stop *roots* and everything live under them, the way an abort stops children.

    For work a run started that has to end with it (a scheduled run's
    subagents): each root's live descendants first, deepest first, then the
    root; harness turns with no runtime task behind them are cancelled
    through the ACP manager, and the approval prompts they were waiting on
    are withdrawn. One child whose cancel fails is logged and skipped; the
    rest are still stopped. Returns the session keys stopped. Does not wait.
    """
    acp = _acp_manager()
    targets: list[str] = []
    for root in roots:
        root = canonicalize_session_key(root)
        for child in reversed(await find_live_descendants(task_runtime, session_manager, root)):
            if child not in targets:
                targets.append(child)
        live = bool(task_runtime.active_task_ids(root)) or (
            acp is not None and _acp_turn_active(acp, root)
        )
        if live and root not in targets:
            targets.append(root)
    if not targets:
        return []
    child_runs = {child: list(task_runtime.active_task_ids(child)) for child in targets}
    stopped: list[str] = []
    for child in targets:
        try:
            await _cancel_child_runs(task_runtime, [child], child_runs, acp)
        except Exception:
            log.warning("run_abort.stop_child_failed", child=child, exc_info=True)
            continue
        stopped.append(child)
    # Every target's prompts, a child that failed to stop included: nobody
    # is left to answer them once the run is over.
    _cancel_pending_approvals(targets)
    return stopped


async def end_session_team(
    task_runtime: Any,
    session_manager: Any,
    session_key: str,
    *,
    source: str,
    reason: str,
) -> AbortOutcome:
    """Stop what still works for ``session_key``, which is deleted or starts over.

    The caller has stopped the session's own runs and decides about its own
    prompts. Its descendants are stopped the way an abort stops them, and
    nothing of theirs arrives later: the wakes the session is still owed are
    dropped. A subagent that waited for its children is reported to its
    parent once, as cancelled by *source*, before its row goes. So are the
    children stopped here, to this session: their reports are waited for
    (within the abort's bound), so they are made to the conversation that
    is ending and not to the next one, or to a row that is gone.
    """
    from agentos.gateway.subagent_announce import forget_owed_wakes

    outcome = await abort_session_runs(
        task_runtime,
        session_key,
        session_manager=session_manager,
        source=source,
        reason=reason,
        runs=[],
        own_approvals=False,
        await_reports=True,
    )
    await forget_owed_wakes(canonicalize_session_key(session_key))
    return outcome


async def abort_session_runs(
    task_runtime: Any,
    session_key: str,
    *,
    session_manager: Any,
    source: str,
    reason: str = "user_abort",
    wait_timeout_s: float | None = None,
    runs: list[str] | None = None,
    own_approvals: bool = True,
    await_reports: bool = False,
) -> AbortOutcome:
    """Abort ``session_key``'s runs and its descendants' runs; see the module doc.

    ``runs`` are the session's run ids as the caller captured them when the
    abort was asked for; only those are stopped (a turn queued after the abort
    is not), defaulting to whatever is active now. ``own_approvals=False``
    leaves the session's own pending prompts to the caller.

    A stopped child's run is ended before its report to its parent is made.
    ``await_reports`` waits for those reports too, within the same bound:
    for a caller about to remove what they are made to
    (:func:`end_session_team`).
    """
    session_key = canonicalize_session_key(session_key)
    publications = task_runtime.terminal_publications
    outcome = AbortOutcome()

    if runs is None:
        runs = list(task_runtime.active_task_ids(session_key))
    own_runs = [run_id for run_id in runs if task_runtime.is_task_active(run_id)]
    children, waiting = await _walk_descendants(task_runtime, session_manager, session_key)
    if await _awaits_its_end(session_manager, session_key):
        # You stopped a coordinator that waits for its children: it ends with them.
        waiting.insert(0, session_key)
    child_runs: dict[str, list[str]] = {
        child: list(task_runtime.active_task_ids(child)) for child in children
    }
    # Before anything is stopped: the sessions this abort ends last take no
    # wake in the meantime.
    arrived = await _close_to_wakes(
        task_runtime,
        waiting,
        {**child_runs, session_key: runs},
        root=session_key,
        source=source,
        reason=reason,
    )

    for run_id in own_runs:
        publications.hold(run_id, by="abort")
    for runs in child_runs.values():
        for run_id in runs:
            publications.hold(run_id, by="abort")

    for run_id in own_runs:
        await task_runtime.cancel(task_id=run_id, source=source, reason=reason)
    acp = _acp_manager()
    # Deepest first: a child stopped before its own children could otherwise
    # spawn or wake one of them on the way down.
    await _cancel_child_runs(task_runtime, list(reversed(children)), child_runs, acp)
    # After the cancels: a waiter woken by the denial must not get to act on it
    # before its cancellation lands.
    outcome.approvals_cancelled = _cancel_pending_approvals(
        [session_key, *children] if own_approvals else children
    )

    timeout = ABORT_WAIT_TIMEOUT_S if wait_timeout_s is None else max(0.0, wait_timeout_s)
    deadline = time.monotonic() + timeout

    async def _settle(run_id: str) -> bool:
        remaining = deadline - time.monotonic()
        if not task_runtime.is_task_active(run_id):
            return True
        if remaining <= 0:
            return False
        try:
            await task_runtime.wait(run_id, timeout=remaining)
        except TimeoutError:
            return False
        except KeyError:
            return True
        return not task_runtime.is_task_active(run_id)

    stopped_runs: list[tuple[str, str]] = []
    for run_id in own_runs:
        if await _settle(run_id):
            outcome.aborted.append(run_id)
        else:
            log.warning("sessions.abort.run_still_active", session_key=session_key, run=run_id)
            if session_key not in outcome.still_running:
                outcome.still_running.append(session_key)
    for child in children:
        settled = True
        for run_id in child_runs.get(child, []):
            settled = await _settle(run_id) and settled
            stopped_runs.append((child, run_id))
        if settled and acp is not None and _acp_turn_active(acp, child):
            # A harness turn with no runtime task (or one that outlived it).
            remaining = deadline - time.monotonic()
            while remaining > 0 and _acp_turn_active(acp, child):
                await asyncio.sleep(min(0.05, remaining))
                remaining = deadline - time.monotonic()
            settled = not _acp_turn_active(acp, child)
        if settled:
            outcome.children_aborted.append(child)
        else:
            outcome.still_running.append(child)
    # After their children's ends: nothing is left to wake them.
    ended = await _end_waiting_sessions(
        task_runtime, session_manager, waiting, root=session_key, source=source, reason=reason
    )
    for key, run_ids in _with_arrived(ended, arrived):
        settled = True
        for run_id in run_ids:
            # A wake turn that slipped in and was stopped just now.
            settled = await _settle(run_id) and settled
            stopped_runs.append((key, run_id))
        if not settled:
            if key not in outcome.still_running:
                outcome.still_running.append(key)
        elif key == session_key:
            outcome.aborted.extend(r for r in run_ids if r not in outcome.aborted)
        elif key not in outcome.children_aborted:
            outcome.children_aborted.append(key)
    wait_reported = getattr(task_runtime, "wait_reported", None)
    if await_reports and callable(wait_reported):
        for child, run_id in stopped_runs:
            remaining = max(0.0, deadline - time.monotonic())
            if not await wait_reported(run_id, timeout=remaining):
                log.warning("sessions.abort.report_still_pending", child=child, run=run_id)
    return outcome
