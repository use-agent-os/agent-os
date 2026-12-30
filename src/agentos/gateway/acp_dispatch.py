"""Task-runtime dispatch for ACP sessions.

``gateway.boot.dispatch_task_runtime_turn`` routes a ``TaskRun`` here when
the session row's ``origin.kind == "acp"``. :func:`acp_turn_stream` is an
async iterator of ordinary engine events, so the gateway streams it through
the exact path a model turn uses (``_emit_task_runtime_stream_events``):
the desktop, web UI and channels see a running session, an ``error`` event
fails the task, and the subagent terminal listener announces completion to
the parent with a ``Stats:`` line.

Every failed or refused turn also leaves a ``system`` row ``Error: ...`` in
the child transcript (the shape the engine writes for a failed model turn):
the UIs resync history right after the ``error`` event, so an error that only
lived in the event stream disappeared from the screen.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from typing import Any

import structlog

from agentos.acp import projector as _projected
from agentos.acp.attachments import acp_attachments
from agentos.acp.manager import (
    AcpSessionManager,
    agent_display_name,
    get_acp_manager,
    origin_is_closed,
    spec_from_origin,
)
from agentos.acp.policy import bound_origin
from agentos.acp.projector import (
    COST_READING_KEY,
    HARNESS_COST_SOURCE,
    AcpProjector,
    cost_delta,
    error_event,
    format_clock,
    last_turn_record,
    tool_calls_phrase,
    usage_update_fields,
)
from agentos.acp.projector import ErrorEvent as ProjectedError
from agentos.acp.types import (
    AcpError,
    AcpSessionSpec,
    AcpTurnError,
    AcpTurnResult,
    AcpUsage,
)
from agentos.acp.worktree import (
    WORKTREE_REPORT_ORIGIN_KEY,
    record_prep,
    run_setup,
    worktree_report,
)
from agentos.engine import types as engine_types
from agentos.paths import media_root_from_config
from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging import policy as messaging_policy

log = structlog.get_logger("agentos.gateway.acp_dispatch")

_ENGINE_EVENTS: dict[str, type] = {
    "text_delta": engine_types.TextDeltaEvent,
    "tool_use_start": engine_types.ToolUseStartEvent,
    "tool_result": engine_types.ToolResultEvent,
    "done": engine_types.DoneEvent,
    "error": engine_types.ErrorEvent,
}


def to_engine_event(event: _projected.EngineEvent) -> Any:
    """Turn a ``agentos.acp.projector`` record into the real engine event."""
    return _ENGINE_EVENTS[event.kind](**dataclasses.asdict(event))


_END = object()

#: Default ``[acp] stream_delivery`` (child sessions stream text as it arrives).
DEFAULT_STREAM_DELIVERY = "live"
#: Cap on the transcript ``Error:`` row (stderr tails can be long).
_ERROR_ROW_MAX_CHARS = 4000
#: Code of a turn stopped by an operator, the user or the parent agent.
CANCELLED_CODE = "ACP_TURN_CANCELLED"
_CANCELLED_MESSAGE = (
    "Harness turn was cancelled by the gateway owner or the parent agent; do not retry it"
)


def session_origin(session: Any) -> dict[str, Any]:
    origin = (
        session.get("origin") if isinstance(session, Mapping) else getattr(session, "origin", None)
    )
    return dict(origin) if isinstance(origin, Mapping) else {}


def is_acp_session(session: Any) -> bool:
    """The one discriminator: ``origin.kind == "acp"`` on the session row."""
    if session is None:
        return False
    return session_origin(session).get("kind") == "acp"


async def _append(session_manager: Any, session_key: str, **kwargs: Any) -> Any:
    append = getattr(session_manager, "append_message", None)
    if not callable(append):
        return None
    try:
        return await append(session_key, **kwargs)
    except Exception:  # noqa: BLE001 - transcript writes must not fail the turn
        log.warning("acp.dispatch.append_failed", session_key=session_key, exc_info=True)
        return None


async def _persist_error_row(session_manager: Any, session_key: str, message: str) -> None:
    """``system`` transcript row the history renderer shows for a failed turn."""
    text = (message or "ACP turn failed").strip()
    if len(text) > _ERROR_ROW_MAX_CHARS:
        text = text[:_ERROR_ROW_MAX_CHARS] + " [...]"
    await _append(session_manager, session_key, role="system", content=f"Error: {text}")


async def _refuse(
    session_manager: Any,
    session_key: str,
    error: ProjectedError,
    *,
    manager: AcpSessionManager | None = None,
    row_text: str | None = None,
) -> ProjectedError:
    """Log and persist a turn refused before the harness ran; return its event.

    The event keeps the agent-facing detail (``error_message``); the
    transcript row says it for the person reading the chat (``row_text``).
    The refusal becomes the session's ``last_turn`` too, so a completion
    announced for it does not carry the previous turn's ``Stats:``.
    """
    log.info("acp.dispatch.turn_refused", session_key=session_key, code=error.code)
    await _persist_turn(
        session_manager=session_manager,
        session_key=session_key,
        projector=AcpProjector(),
        result=None,
        duration_ms=0,
        manager=manager,
        error=AcpError(error.message, code=error.code),
        row_text=row_text,
    )
    return error


def _closed_message(session_key: str, origin: Mapping[str, Any]) -> str:
    """Agent-facing: what happened and how to continue the conversation."""
    name = agent_display_name(str(origin.get("agent_id") or "")) or "ACP"
    message = (
        f"This {name} session ({session_key}) was closed and takes no more turns; spawn a new one"
    )
    acp_session_id = origin.get("acp_session_id")
    if acp_session_id:
        message += f" (resume_session_id={acp_session_id} continues the harness conversation)"
    return message + "."


def _closed_row_text(origin: Mapping[str, Any]) -> str:
    """User-facing: the transcript row a person sees in the closed child chat."""
    name = agent_display_name(str(origin.get("agent_id") or "")) or "coding harness"
    return f"This {name} session has ended. Start a new chat to continue."


def cancel_note(tool_calls: int, duration_ms: int) -> str:
    """``Cancelled after 21 tool calls (3:05).`` -- the row a stopped turn leaves."""
    return f"Cancelled {tool_calls_phrase(tool_calls, format_clock(duration_ms))}."


def _cancelled_error() -> AcpTurnError:
    return AcpTurnError(_CANCELLED_MESSAGE, code=CANCELLED_CODE)


async def _persist_turn(
    *,
    session_manager: Any,
    session_key: str,
    projector: AcpProjector,
    result: AcpTurnResult | None,
    duration_ms: int,
    manager: AcpSessionManager | None = None,
    error: AcpError | None = None,
    error_row: bool = True,
    row_text: str | None = None,
    note: str | None = None,
    stopped_by: str | None = None,
) -> float | None:
    """:func:`_write_turn` under the manager's row guard (when there is one),
    so an operator ``close`` racing a stopped turn cannot lose its write."""
    kwargs: dict[str, Any] = {
        "session_manager": session_manager,
        "session_key": session_key,
        "projector": projector,
        "result": result,
        "duration_ms": duration_ms,
        "error": error,
        "error_row": error_row,
        "row_text": row_text,
        "note": note,
        "stopped_by": stopped_by,
        "remember": getattr(manager, "remember_row", None),
    }
    guard = getattr(manager, "row_guard", None)
    if not callable(guard):
        return await _write_turn(**kwargs)
    async with guard(session_key):
        return await _write_turn(**kwargs)


async def _write_turn(
    *,
    session_manager: Any,
    session_key: str,
    projector: AcpProjector,
    result: AcpTurnResult | None,
    duration_ms: int,
    error: AcpError | None = None,
    error_row: bool = True,
    row_text: str | None = None,
    note: str | None = None,
    stopped_by: str | None = None,
    remember: Any = None,
) -> float | None:
    """Write transcript rows, usage totals and ``origin.last_turn``.

    The partial (or full) answer goes first; with ``error`` (and
    ``error_row``) an ``Error: ...`` system row follows it (``row_text``
    replaces the error text there), and ``note`` adds a plain system row.
    Rows matter: the UIs resync history right after a turn ends.

    Cost: the harness reports a cumulative reading per ACP session. The
    baseline is keyed by ``acp_session_id``, so a reading on a resumed session
    that carried its total over counts only the increase; a reading below the
    baseline means the total restarted. Returns this turn's harness cost
    increment (``None`` when unknown).
    """
    if session_manager is None:
        return None
    try:
        row = await session_manager.get_session(session_key)
    except Exception:  # noqa: BLE001
        row = None
    if row is None:
        if error is not None and error_row:
            await _persist_error_row(session_manager, session_key, row_text or str(error))
        if note:
            await _append(session_manager, session_key, role="system", content=note)
        return None
    origin = session_origin(row)
    reading = projector.last_cost_usd
    if reading is None and result is not None:
        reading = result.usage.cost_usd
    session_id = str(origin.get("acp_session_id") or "") or None
    turn_cost = cost_delta(reading, origin.get(COST_READING_KEY), session_id=session_id)
    if reading is not None:
        origin[COST_READING_KEY] = {"acp_session_id": session_id, "amount": float(reading)}
    error_code = getattr(error, "code", None) if error is not None else None
    origin["last_turn"] = last_turn_record(
        result,
        duration_ms=duration_ms,
        turn_cost=turn_cost,
        error=str(error) if error is not None else None,
        error_code=error_code,
        tool_calls=projector.tool_calls if result is None else None,
        stop_reason="cancelled" if error_code == CANCELLED_CODE else None,
        stopped_by=stopped_by if error_code == CANCELLED_CODE else None,
    )
    worktree = origin.get("worktree")
    if isinstance(worktree, dict):
        # What the turn left there, for the completion its parent reads.
        with contextlib.suppress(Exception):
            report = await worktree_report(worktree)
            if report is not None:
                origin[WORKTREE_REPORT_ORIGIN_KEY] = report
    fields: dict[str, Any] = {"origin": origin}
    if result is not None:
        fields.update(usage_update_fields(row, result.usage, turn_cost=turn_cost))
    elif turn_cost is not None:
        fields.update(usage_update_fields(row, AcpUsage(), turn_cost=turn_cost))
    try:
        await session_manager.update(session_key, **fields)
    except Exception:  # noqa: BLE001
        log.warning("acp.dispatch.usage_update_failed", session_key=session_key, exc_info=True)
    else:
        if callable(remember):
            remember(session_key, origin, getattr(row, "status", None))

    text = projector.text
    segments = projector.transcript_segments()
    if text or segments:
        usage = result.usage if result is not None else None
        turn_usage = None
        if usage is not None:
            turn_usage = {
                "input_tokens": int(usage.input_tokens or 0),
                "output_tokens": int(usage.output_tokens or 0),
                "reasoning_tokens": int(usage.thought_tokens or 0),
                "cached_tokens": int(usage.cached_read_tokens or 0),
                "cache_write_tokens": int(usage.cached_write_tokens or 0),
                "cost_usd": float(turn_cost or 0.0),
                "cost_source": HARNESS_COST_SOURCE if turn_cost is not None else "none",
                "model": usage.model or f"acp:{origin.get('agent_id') or ''}",
            }
        await _append(
            session_manager,
            session_key,
            role="assistant",
            content=text,
            tool_calls=segments or None,
            turn_usage=turn_usage,
        )
    if error is not None and error_row:
        await _persist_error_row(session_manager, session_key, row_text or str(error))
    if note:
        await _append(session_manager, session_key, role="system", content=note)
    return turn_cost


#: Code of a turn refused because its worktree's setup command did not succeed.
SETUP_FAILED_CODE = "ACP_WORKTREE_SETUP_FAILED"
#: Code of a turn refused because the session row (and so its setup state) could
#: not be read: the setup is not run from an older copy.
SETUP_UNREAD_CODE = "ACP_WORKTREE_SETUP_UNREAD"
_SETUP_ACTIVITY = "Running the worktree setup command"


def _setup_of(origin: Mapping[str, Any]) -> dict[str, Any] | None:
    worktree = origin.get("worktree")
    prep = worktree.get("prep") if isinstance(worktree, Mapping) else None
    setup = prep.get("setup") if isinstance(prep, Mapping) else None
    return dict(setup) if isinstance(setup, Mapping) else None


def _setup_failure(setup: Mapping[str, Any], worktree_path: str) -> ProjectedError:
    status = str(setup.get("status") or "")
    command = str(setup.get("command") or "")
    if status == "timeout":
        what = f"timed out after {setup.get('timeout_s')}s"
    elif status == "interrupted":
        what = "was interrupted (the turn was stopped or the gateway restarted) before it finished"
    else:
        what = f"failed (exit code {setup.get('exit_code')})"
    message = (
        f"The worktree setup command ({command!r}, from .agentos/worktree.toml) {what} in "
        f"{worktree_path}, so the harness was not started. Fix the command or the repository "
        "and spawn a new session."
    )
    tail = str(setup.get("tail") or "").strip()
    if tail:
        message += f"\nLast lines of its output:\n{tail}"
    return ProjectedError(message=message, code=SETUP_FAILED_CODE)


async def _write_setup(
    session_manager: Any,
    session_key: str,
    setup: Mapping[str, Any],
    *,
    manager: AcpSessionManager | None,
) -> None:
    """Store *setup* in the row's ``origin.worktree.prep.setup`` and the worktree metadata."""
    guard = getattr(manager, "row_guard", None)
    lock = guard(session_key) if callable(guard) else contextlib.nullcontext()
    async with lock:
        try:
            row = await session_manager.get_session(session_key)
        except Exception:  # noqa: BLE001
            row = None
        if row is None:
            return
        origin = session_origin(row)
        worktree = dict(origin.get("worktree") or {})
        prep = dict(worktree.get("prep") or {})
        prep["setup"] = dict(setup)
        worktree["prep"] = prep
        origin["worktree"] = worktree
        try:
            await session_manager.update(session_key, origin=origin)
        except Exception:  # noqa: BLE001
            log.warning("acp.dispatch.setup_record_failed", session_key=session_key, exc_info=True)
        remember = getattr(manager, "remember_row", None)
        if callable(remember):
            remember(session_key, origin, getattr(row, "status", None))
        with contextlib.suppress(Exception):
            if worktree.get("path"):
                record_prep(str(worktree["path"]), prep)


def _setup_env() -> dict[str, str]:
    """The environment a setup command runs with: AgentOS's provider
    credentials and any inherited agent token stay out (``build_subprocess_env``),
    and unlike ``exec_command`` no agent token is minted for it. The repository
    wrote this command; it has no business talking to the gateway as the
    requester's agent."""
    from agentos.tools.env_passthrough import build_subprocess_env

    return build_subprocess_env()


#: Children whose setup is being decided or run by this gateway, and the event
#: set when that is over (``run_pending_worktree_setup``).
_SETUPS_IN_PROGRESS: dict[str, asyncio.Event] = {}


async def run_pending_worktree_setup(
    session_manager: Any,
    session_key: str,
    origin: Mapping[str, Any],
    *,
    manager: AcpSessionManager | None = None,
) -> ProjectedError | None:
    """Run the managed worktree's setup command if it has not run yet.

    ``sessions_spawn`` cleared the command with the requester (its own
    approval path) and recorded it ``pending``; it runs once, here, before the
    harness's first turn starts. A command that failed, timed out or was
    interrupted refuses this turn and every later one with the last lines of
    its output; the harness never starts in a half-prepared worktree.

    One turn of a child at a time gets past here while its setup is decided:
    a second turn (a follow-up queued behind the first, with an older copy of
    the row) waits, then reads the row again, so it neither runs the command a
    second time nor takes the running one for a restart's leftover.
    """
    if _setup_of(origin) is None:
        return None
    while (busy := _SETUPS_IN_PROGRESS.get(session_key)) is not None:
        await busy.wait()
    mine = asyncio.Event()
    _SETUPS_IN_PROGRESS[session_key] = mine
    try:
        try:
            row = await session_manager.get_session(session_key)
        except Exception:  # noqa: BLE001
            log.warning("acp.dispatch.worktree_setup_row_unread", session_key=session_key)
            row = None
        if row is None:
            # Never decided from this turn's copy: it may be older than a
            # setup another turn already ran, or failed.
            return ProjectedError(
                message=(
                    "The worktree setup state of this session could not be read, so its "
                    "setup command was not run and the harness was not started. Try the "
                    "turn again."
                ),
                code=SETUP_UNREAD_CODE,
            )
        return await _run_pending_setup(
            session_manager, session_key, session_origin(row), manager=manager
        )
    finally:
        _SETUPS_IN_PROGRESS.pop(session_key, None)
        mine.set()


async def _run_pending_setup(
    session_manager: Any,
    session_key: str,
    origin: Mapping[str, Any],
    *,
    manager: AcpSessionManager | None,
) -> ProjectedError | None:
    setup = _setup_of(origin)
    if setup is None:
        return None
    worktree = origin.get("worktree")
    path = str(worktree.get("path") or "") if isinstance(worktree, Mapping) else ""
    status = setup.get("status")
    if status == "ok":
        return None
    if status == "running":
        # Nothing runs it in this gateway (this turn holds the claim): a
        # restart cut it off.
        setup["status"] = "interrupted"
        await _write_setup(session_manager, session_key, setup, manager=manager)
    if setup.get("status") != "pending":
        return _setup_failure(setup, path)
    command = str(setup.get("command") or "")
    if not command or not path:
        setup.update(status="failed", tail="no setup command or worktree path recorded")
        await _write_setup(session_manager, session_key, setup, manager=manager)
        return _setup_failure(setup, path)
    setup["status"] = "running"
    await _write_setup(session_manager, session_key, setup, manager=manager)
    set_activity = getattr(manager, "set_activity", None)
    if callable(set_activity):
        set_activity(session_key, _SETUP_ACTIVITY)
    try:
        timeout_s = float(setup.get("timeout_s") or 0) or 600.0
    except (TypeError, ValueError):
        timeout_s = 600.0
    log.info("acp.dispatch.worktree_setup_start", session_key=session_key, path=path)
    try:
        # No agent connection window either: a connection it opens is an
        # unauthenticated local one, not the requester's agent.
        result = await run_setup(command, path, timeout_s=timeout_s, env=_setup_env())
    except BaseException:
        setup["status"] = "interrupted"
        with contextlib.suppress(Exception):
            await asyncio.shield(_write_setup(session_manager, session_key, setup, manager=manager))
        raise
    from agentos.redact import redact_terminal_output

    result["tail"] = redact_terminal_output(str(result.get("tail") or ""), command)
    setup.update(result)
    await _write_setup(session_manager, session_key, setup, manager=manager)
    log.info(
        "acp.dispatch.worktree_setup_done",
        session_key=session_key,
        status=setup.get("status"),
        exit_code=setup.get("exit_code"),
        duration_s=setup.get("duration_s"),
    )
    if setup.get("status") != "ok":
        return _setup_failure(setup, path)
    return None


def _admit_turn(
    session: Any,
    origin: Mapping[str, Any],
    *,
    session_key: str,
    acp_config: Any,
    manager: AcpSessionManager | None,
) -> AcpSessionSpec | ProjectedError:
    """The harness spec for this turn, or why the turn is refused."""
    if acp_config is not None and getattr(acp_config, "enabled", True) is False:
        return ProjectedError(
            message="ACP is disabled ([acp] enabled = false)", code="ACP_DISABLED"
        )
    if manager is None or not manager.available:
        reason = manager.unavailable_reason if manager is not None else "not configured"
        return ProjectedError(message=f"ACP unavailable: {reason}", code="ACP_UNAVAILABLE")
    try:
        spec = spec_from_origin(origin, acp_config or manager.config, session_key=session_key)
    except AcpError as exc:
        return error_event(exc)
    # Only an operator close (acp.close / subagents kill) refuses a turn; a
    # finished oneshot is idle and resumes its harness session.
    status = (
        session.get("status") if isinstance(session, Mapping) else getattr(session, "status", None)
    )
    if origin_is_closed(origin, session_status=status):
        return ProjectedError(
            message=_closed_message(session_key, origin), code="ACP_SESSION_CLOSED"
        )
    # A retry replaced it and works in the same worktree: no turn starts here
    # (a message, a requeue, the operator's chat), also while its row is
    # still open (the close failed, or a restart came before it).
    replaced = messaging_policy.superseded_denial(session_key, {"origin": dict(origin)})
    if replaced is not None:
        return ProjectedError(message=replaced, code="ACP_SESSION_CLOSED")
    return spec


async def acp_turn_stream(
    run: Any,
    *,
    session: Any,
    config: Any,
    session_manager: Any,
    manager: AcpSessionManager | None = None,
    owner_rooted: bool = False,
    turn_mode: str | None = None,
    mode_cap: str | None = None,
    binding: Mapping[str, Any] | None = None,
) -> AsyncIterator[Any]:
    """Run one harness turn for ``run`` and yield engine events.

    *owner_rooted*: this turn's own context is in a chain you started
    (``boot.dispatch_task_runtime_turn`` reads it from the turn's route); the
    row alone never says so (``AcpSessionManager.turn_permission_mode``).
    *turn_mode*: that turn's ``permissions.mode`` name, read the same way.
    *mode_cap*: the loosest mode that turn allows (``acp_spawn.harness_mode_cap``).
    *binding*: who sent that turn (``acp_spawn.turn_binding``); without one the
    row's sender, the spawn's, stands in.
    """
    stream = _projected_turn_stream(
        run,
        session=session,
        config=config,
        session_manager=session_manager,
        manager=manager,
        owner_rooted=owner_rooted,
        turn_mode=turn_mode,
        mode_cap=mode_cap,
        binding=binding,
    )
    try:
        async for event in stream:
            yield to_engine_event(event)
    finally:
        await stream.aclose()


def _turn_attachments(run: Any, config: Any, session: Any) -> list[dict[str, Any]] | None:
    """The run's attachments as ACP prompt items (material refs read from disk).

    Named copies are made under *session*'s own directory, which
    ``sessions.delete`` removes with it.
    """
    raw = list(getattr(run, "attachments", None) or [])
    if not raw:
        return None
    return (
        acp_attachments(
            raw,
            media_root=media_root_from_config(config),
            session_id=getattr(session, "session_id", None),
        )
        or None
    )


async def _projected_turn_stream(
    run: Any,
    *,
    session: Any,
    config: Any,
    session_manager: Any,
    manager: AcpSessionManager | None = None,
    owner_rooted: bool = False,
    turn_mode: str | None = None,
    mode_cap: str | None = None,
    binding: Mapping[str, Any] | None = None,
) -> AsyncGenerator[_projected.EngineEvent, None]:
    session_key = run.session_key
    acp_config = getattr(config, "acp", None)
    manager = manager or get_acp_manager()
    origin = session_origin(session)

    admitted = _admit_turn(
        session, origin, session_key=session_key, acp_config=acp_config, manager=manager
    )
    if manager is not None and not isinstance(admitted, ProjectedError):
        # Before the first await: status must not show the previous turn's step.
        manager.prepare_turn(session_key, admitted.agent_id)

    # A follow-up that did not come through sessions.send (which persists the
    # user row itself) still belongs in the child transcript -- also when the
    # turn is refused below, so the error row answers a visible message.
    # A message another session sent keeps who sent it on its row, and the
    # harness reads it inside the frame that says so.
    provenance = getattr(run, "input_provenance", None)
    peer = peer_envelope.for_framing(provenance)
    if not getattr(run, "persisted_user_message_id", None):
        row: dict[str, Any] = {"role": "user", "content": run.message}
        if peer is not None and isinstance(provenance, dict):
            row["provenance"] = dict(provenance)
        await _append(session_manager, session_key, **row)

    if isinstance(admitted, ProjectedError):
        row_text = _closed_row_text(origin) if admitted.code == "ACP_SESSION_CLOSED" else None
        yield await _refuse(
            session_manager, session_key, admitted, manager=manager, row_text=row_text
        )
        return
    spec = admitted
    assert manager is not None  # _admit_turn refuses without a usable manager
    turn_origin = bound_origin(origin, binding)
    refused = manager.harness_mode_refusal(
        session_key,
        turn_origin,
        acp_config,
        owner_rooted=owner_rooted,
        turn_mode=turn_mode,
        mode_cap=mode_cap,
    )
    if refused is not None:
        yield await _refuse(
            session_manager,
            session_key,
            ProjectedError(
                message=f"{refused} Close this session and spawn a new one.", code=refused.code
            ),
            manager=manager,
        )
        return
    # Who answers this turn's permission prompts, and in which mode: from the
    # sender the turn carries, the row and the live config (never looser than the
    # owner allows now), since the bridge's own binding ends with every turn and
    # with a restart. Whether the turn is yours comes from its own route.
    manager.bind_permissions_from_origin(
        session_key,
        turn_origin,
        acp_config=acp_config,
        owner_rooted=owner_rooted,
        turn_mode=turn_mode,
        mode_cap=mode_cap,
    )

    setup_failed = await run_pending_worktree_setup(
        session_manager, session_key, origin, manager=manager
    )
    if setup_failed is not None:
        yield await _refuse(session_manager, session_key, setup_failed, manager=manager)
        return

    delivery = (
        getattr(acp_config, "stream_delivery", DEFAULT_STREAM_DELIVERY)
        if acp_config
        else DEFAULT_STREAM_DELIVERY
    )
    projector = AcpProjector(stream_delivery="final_only" if delivery == "final_only" else "live")
    queue: asyncio.Queue[Any] = asyncio.Queue()

    def _on_event(event: Any) -> None:
        for projected in projector.feed(event):
            queue.put_nowait(projected)

    started = time.monotonic()
    # Reading and copying the files is blocking IO: never on the event loop.
    turn_attachments = await asyncio.to_thread(_turn_attachments, run, config, session)
    task = asyncio.create_task(
        manager.run_turn(
            session_key,
            peer_envelope.render_for_model(peer, run.message) if peer is not None else run.message,
            spec=spec,
            attachments=turn_attachments,
            on_event=_on_event,
        )
    )
    task.add_done_callback(lambda _t: queue.put_nowait(_END))
    stopped_by_caller = False
    try:
        while True:
            item = await queue.get()
            if item is _END:
                break
            yield item
    except BaseException:
        # The task runtime cancelled this turn (Stop, acp.cancel, steer,
        # shutdown) or the consumer went away.
        stopped_by_caller = True
        raise
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if stopped_by_caller:
            # Keep what the harness did (tool calls, partial text), the cost
            # reading for the next turn's delta and a short note: without it
            # the child transcript held only the task.
            duration_ms = int((time.monotonic() - started) * 1000)
            log.info(
                "acp.dispatch.turn_cancelled",
                session_key=session_key,
                tool_calls=projector.tool_calls,
            )
            with contextlib.suppress(Exception):
                await asyncio.shield(
                    _persist_turn(
                        session_manager=session_manager,
                        session_key=session_key,
                        projector=projector,
                        result=None,
                        duration_ms=duration_ms,
                        manager=manager,
                        error=_cancelled_error(),
                        error_row=False,
                        note=cancel_note(projector.tool_calls, duration_ms),
                        stopped_by=manager.take_stop_note(session_key) or "user",
                    )
                )

    duration_ms = int((time.monotonic() - started) * 1000)
    try:
        result = task.result()
    except AcpError as exc:
        await _persist_turn(
            session_manager=session_manager,
            session_key=session_key,
            projector=projector,
            result=None,
            duration_ms=duration_ms,
            manager=manager,
            error=exc,
        )
        log.info("acp.dispatch.turn_failed", session_key=session_key, code=exc.code)
        yield error_event(exc)
        return
    except Exception as exc:  # noqa: BLE001 - surface as a turn error, not a crash
        wrapped = AcpTurnError(str(exc) or type(exc).__name__)
        await _persist_turn(
            session_manager=session_manager,
            session_key=session_key,
            projector=projector,
            result=None,
            duration_ms=duration_ms,
            manager=manager,
            error=wrapped,
        )
        log.info("acp.dispatch.turn_failed", session_key=session_key, code=wrapped.code)
        yield error_event(wrapped)
        return

    if result.stop_reason == "cancelled":
        cancelled = _cancelled_error()
        await _persist_turn(
            session_manager=session_manager,
            session_key=session_key,
            projector=projector,
            result=result,
            duration_ms=duration_ms,
            manager=manager,
            error=cancelled,
            # A stop the user (or parent) asked for is not a failure to report.
            error_row=False,
            note=cancel_note(projector.tool_calls, duration_ms),
            stopped_by=manager.take_stop_note(session_key) or "user",
        )
        yield error_event(cancelled)
        return

    turn_cost = await _persist_turn(
        session_manager=session_manager,
        session_key=session_key,
        projector=projector,
        result=result,
        duration_ms=duration_ms,
        manager=manager,
    )
    for event in projector.final_events(result, model=f"acp:{spec.agent_id}", turn_cost=turn_cost):
        yield event
