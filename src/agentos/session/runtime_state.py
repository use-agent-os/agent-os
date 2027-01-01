"""Process-global runtime bookkeeping keyed by session.

Several long-lived stores hang off module globals rather than the session
row: spawn-group state in the gateway, routing history in the engine router,
and the per-parent spawn locks in the sessions builtin. None of them are
reachable from storage, so deleting a session row leaves them behind. On a
gateway that runs for weeks, every deleted or pruned session leaks another
entry — an unbounded leak.

:func:`evict_session_runtime_state` is the single choke point every session
removal path calls. Imports are local so this module stays importable from
``agentos.session`` without pulling in engine/gateway packages (and without
creating an import cycle).
"""

from __future__ import annotations

import structlog

log = structlog.get_logger(__name__)


async def session_awaits_its_end(session_key: str, *, session_manager: object) -> bool:
    """Whether *session_key* is a subagent that no turn of its own will end.

    Usually one waiting for its children's wake:
    ``agentos.gateway.subagent_announce.awaits_its_end``; ``False`` when the
    gateway is not there to ask.
    """
    try:
        from agentos.gateway.subagent_announce import awaits_its_end

        return await awaits_its_end(session_key, session_manager=session_manager)
    except Exception:
        log.debug("session.runtime_state.waiting_check_failed", session_key=session_key)
        return False


async def end_waiting_session(
    session_key: str, *, source: str, session_manager: object, task_runtime: object
) -> None:
    """Report the end of a subagent killed while it waited for its children.

    ``agentos.gateway.subagent_announce.end_waiting_session``. Never raises:
    the kill it belongs to has already happened.
    """
    try:
        from agentos.gateway.subagent_announce import end_waiting_session as _end

        await _end(
            session_key, source=source, session_manager=session_manager, task_runtime=task_runtime
        )
    except Exception:
        log.warning(
            "session.runtime_state.end_waiting_session_failed",
            session_key=session_key,
            exc_info=True,
        )


async def end_session_team(
    session_key: str, *, source: str, session_manager: object, task_runtime: object
) -> None:
    """Stop what still works for a session that is being deleted.

    ``agentos.gateway.run_abort.end_session_team``: its descendants are
    stopped, and a subagent that waited for its children is reported to its
    parent once. Never raises: the delete it belongs to goes on.
    """
    if not hasattr(task_runtime, "terminal_publications"):
        return  # a runtime that cannot stop a run tree (a test double)
    try:
        from agentos.gateway.run_abort import end_session_team as _end

        await _end(task_runtime, session_manager, session_key, source=source, reason=source)
    except Exception:
        log.warning(
            "session.runtime_state.end_session_team_failed",
            session_key=session_key,
            exc_info=True,
        )


def evict_session_runtime_state(session_key: str, *, deleted: bool = True) -> None:
    """Drop in-memory per-session bookkeeping: every ``BoundedRegistry`` that
    knows how to identify a session, plus subagent, routing, and spawn-lock
    state.

    This is the single terminal-event hook the bounded registries rely on: the
    size ceiling is the backstop for a session that never reaches here, not the
    mechanism.

    Idempotent and never raises: it runs on both the terminal path
    (``SessionManager.finish``) and every deletion path, and a missing or
    already-evicted entry is the normal case rather than an error. A store
    that fails to import (partial install, trimmed distribution) must not
    block the deletion it is attached to.

    ``deleted=False`` is the terminal path: the session still exists and may
    run again, so state kept for its lifetime (its stream position and replay
    buffer) stays until it is deleted.
    """
    if deleted:
        start_usage_over(session_key)
    try:
        from agentos.util.bounded_registry import drop_session_state

        drop_session_state(session_key, deleted=deleted)
    except Exception:
        log.debug("session.runtime_state.bounded_registry_evict_failed", session_key=session_key)
    try:
        from agentos.gateway.subagent_announce import _tracker as _spawn_tracker

        _spawn_tracker.evict(session_key)
    except Exception:
        log.debug("session.runtime_state.spawn_tracker_evict_failed", session_key=session_key)
    try:
        from agentos.engine.steps.agentos_router import (
            _history_store as _routing_store,
        )

        _routing_store.evict(session_key)
    except Exception:
        log.debug("session.runtime_state.routing_history_evict_failed", session_key=session_key)
    try:
        from agentos.tools.builtin.sessions import evict_spawn_lock

        evict_spawn_lock(session_key)
    except Exception:
        log.debug("session.runtime_state.spawn_lock_evict_failed", session_key=session_key)
    if deleted:
        end_chat_unlocks(session_key)
        try:
            # A subscription's remembered answer for this key must not outlive
            # the row: the key may be used again by another session.
            from agentos.gateway.session_read_access import forget_session_grants

            forget_session_grants(session_key)
        except Exception:
            log.debug("session.runtime_state.session_grants_forget_failed", session_key=session_key)
        try:
            # Nor may an agent token minted for it: it named the key, and a
            # session made again under that key is someone else's.
            from agentos.gateway.agent_surface import get_agent_surface

            get_agent_surface().revoke_session_tokens(session_key)
        except Exception:
            log.debug("session.runtime_state.agent_tokens_revoke_failed", session_key=session_key)


def start_usage_over(session_key: str) -> None:
    """Count *session_key*'s live usage from zero: it was reset or deleted.

    The session row is zeroed with it; ``usage.status`` would otherwise fill
    the empty row with the old conversation's totals. Never raises.
    """
    try:
        from agentos.engine import usage

        if usage._global_usage_tracker is not None:
            usage._global_usage_tracker.start_session_over(session_key)
    except Exception:
        log.debug("session.runtime_state.usage_start_over_failed", session_key=session_key)


def end_chat_unlocks(session_key: str) -> None:
    """Lock *session_key* for every browser that unlocked it: it was reset or deleted.

    ``agentos.gateway.chat_unlock.lock_chat``. Never raises.
    """
    try:
        from agentos.gateway.chat_unlock import lock_chat

        lock_chat(session_key)
    except Exception:
        log.debug("session.runtime_state.chat_unlock_end_failed", session_key=session_key)
