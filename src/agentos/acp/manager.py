"""``AcpSessionManager``: one per gateway, owns every live harness session.

Responsibilities (OpenClaw ``src/acp/control-plane/manager.core.ts`` and
friends, MIT, rewritten for asyncio; see ``THIRD_PARTY_NOTICES.md``):

- an actor per AgentOS session key (an ``asyncio.Lock`` plus an epoch that
  is bumped on close) so turns on one session never interleave;
- a handle cache so a ``persistent`` session keeps its harness process
  across turns, and resumes from the session row ``origin`` when it does not;
  a ``oneshot`` session closes its process after every turn but stays
  resumable (``origin.idle``): a follow-up spawns the harness again with the
  recorded ``acp_session_id``. Only an operator close (``acp.close``,
  ``subagents kill``) refuses further turns;
- admission: at most ``AcpConfig.max_concurrent`` live harness processes;
  when the cap is reached the least recently used *idle* session is closed
  (it stays resumable) and otherwise the turn waits for a slot;
- the turn wall clock (``turn_timeout_s``; silence alone is never a failure),
  cancel (from the task runtime or an operator), close, mode / config option
  changes and an orderly ``shutdown`` at gateway stop.

The runtime is injected (:class:`agentos.acp.types.AcpRuntime`); this module
never imports the concrete implementation.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import structlog

from agentos.acp.labels import (
    MAX_LABEL_CHARS,
    TOOL_KINDS,
    harness_tool_name,
    tool_label,
)
from agentos.acp.registry import get_harness, normalize_agent_id
from agentos.acp.types import (
    AcpError,
    AcpEvent,
    AcpRuntime,
    AcpSessionHandle,
    AcpSessionSpec,
    AcpTurn,
    AcpTurnError,
    AcpTurnResult,
    AcpTurnTimeoutError,
    SessionMode,
)

log = structlog.get_logger("agentos.acp.manager")

EventCallback = Callable[[AcpEvent], Awaitable[None] | None]

#: Logical option name -> ACP config option ids / categories, first match wins.
OPTION_ALIASES: dict[str, tuple[str, ...]] = {
    "model": ("model",),
    "thinking": ("thinking", "effort", "reasoning_effort", "thought_level"),
    "permissions": ("approval_policy", "permission_profile", "permissions", "permission_mode"),
}

_CANCEL_GRACE_S = 5.0
_CLOSE_GRACE_S = 10.0
#: Idle (process-less) session states kept in memory for ``status`` / activity.
_MAX_IDLE_STATES = 256
#: How long ``status`` waits for a fresh row read before it answers from the
#: last row it saw (end-of-turn writes can queue reads for seconds).
_STATUS_READ_BUDGET_S = 0.25
#: Bounds of the idle sweep interval (a quarter of ``[acp] persistent_idle_s``).
_IDLE_SWEEP_MIN_S = 5.0
_IDLE_SWEEP_MAX_S = 60.0

#: Longest ``activity`` label (one line, ``$HOME`` shortened to ``~``).
ACTIVITY_MAX_CHARS = MAX_LABEL_CHARS
#: ``activity_kind`` while the harness streams its answer.
TEXT_ACTIVITY_KIND = "text"
TEXT_ACTIVITY_LABEL = "Writing the answer"
#: ``activity`` between steps: no tool running, no text yet (kind ``think``).
THINKING_ACTIVITY_LABEL = "Thinking…"


class AcpUnavailableError(AcpError):
    code = "ACP_UNAVAILABLE"


class AcpSessionClosedError(AcpError):
    code = "ACP_SESSION_CLOSED"


class AcpOptionUnsupportedError(AcpError):
    code = "ACP_OPTION_UNSUPPORTED"


@dataclass(slots=True)
class _SessionState:
    session_key: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    epoch: int = 0
    handle: AcpSessionHandle | None = None
    spec: AcpSessionSpec | None = None
    active_turn: AcpTurn | None = None
    turn_started_at: float | None = None
    turns: int = 0
    last_used: float = field(default_factory=time.monotonic)
    last_stop_reason: str | None = None
    last_error: str | None = None
    closed: bool = False
    #: Refusing turns, harness stopped, but not closed (:meth:`suspend`).
    suspended: bool = False
    #: A ``oneshot`` session between turns: no process, resumable.
    idle: bool = False
    holds_slot: bool = False
    process_key: str = ""
    #: ``run_turn`` calls holding or waiting for ``lock`` (never pruned while > 0).
    in_use: int = 0
    activity: str | None = None
    activity_kind: str | None = None
    #: Last known row ``origin`` and ``status`` (for a ``status`` that cannot wait).
    row_origin: dict[str, Any] | None = None
    row_status: Any = None
    #: Who asked to stop the running turn ("user" / "agent"), if anyone said.
    stop_by: str | None = None
    #: Tool calls of this turn that have not completed or failed yet, in the
    #: order they started (a dict used as an ordered set).
    open_tools: dict[str, None] = field(default_factory=dict)
    #: This turn's harness tool calls: id -> (title, kind, raw_input, tool name).
    turn_tools: dict[str, tuple[str | None, str | None, dict[str, Any] | None, str | None]] = field(
        default_factory=dict
    )


def _cfg(config: Any, name: str, default: Any) -> Any:
    value = getattr(config, name, None) if config is not None else None
    return default if value is None else value


def agent_display_name(agent_id: str | None) -> str:
    """Registry display name (``claude`` -> ``Claude Code``); the id otherwise."""
    aid = str(agent_id or "")
    harness = get_harness(aid) if aid else None
    return harness.name if harness is not None else aid


def origin_is_closed(origin: Mapping[str, Any] | None, *, session_status: Any = None) -> bool:
    """True when an operator closed the session (``acp.close`` / ``subagents kill``).

    A ``oneshot`` session that merely finished its turn is idle, not closed.
    Rows written before that distinction existed carry ``closed`` without a
    ``closed_reason`` for both cases; for a ``oneshot`` row that was not
    killed, that legacy flag means "finished" and the session stays resumable.
    """
    if not isinstance(origin, Mapping) or not origin.get("closed"):
        return False
    if origin.get("closed_reason"):
        return True
    if origin.get("mode") != "oneshot":
        return True
    return str(getattr(session_status, "value", session_status) or "") == "killed"


def starting_label(agent_id: str | None) -> str:
    """``activity`` while the harness process starts ("Starting Claude Code…")."""
    return f"Starting {agent_display_name(agent_id) or 'the harness'}…"


def waiting_label(agent_id: str | None) -> str:
    """``activity`` once the prompt is with the harness and nothing came back
    yet ("Waiting for Claude Code…"): the process is up, the model is slow."""
    return f"Waiting for {agent_display_name(agent_id) or 'the harness'}…"


def resume_notice(agent_id: str | None) -> str:
    """Text a turn starts with when the harness could not resume its session."""
    name = agent_display_name(agent_id) or "harness"
    return f"Started a new {name} session; the previous context could not be resumed."


def spec_from_origin(
    origin: Mapping[str, Any] | None,
    config: Any = None,
    *,
    session_key: str = "",
) -> AcpSessionSpec:
    """Rebuild the harness spec from an ACP session row ``origin``."""
    data = dict(origin or {})
    agent_id = normalize_agent_id(str(data.get("agent_id") or _cfg(config, "default_agent", "")))
    cwd = str(data.get("cwd") or "")
    if not agent_id or not cwd:
        raise AcpError(
            f"ACP session {session_key or '?'} has no harness agent/cwd in its origin",
            code="ACP_SESSION_INVALID",
        )
    mode: SessionMode = "oneshot" if data.get("mode") == "oneshot" else "persistent"
    resume = data.get("acp_session_id") or data.get("resume_session_id")
    try:
        turn_timeout = float(data.get("turn_timeout_s") or 0.0)
    except (TypeError, ValueError):
        turn_timeout = 0.0
    extra: dict[str, Any] = {"session_key": session_key}
    if data.get("record_id"):
        extra["record_id"] = data["record_id"]
    return AcpSessionSpec(
        agent_id=agent_id,
        cwd=cwd,
        mode=mode,
        resume_session_id=str(resume) if resume else None,
        model=data.get("model") or None,
        harness_mode=data.get("harness_mode") or None,
        label=str(data.get("label") or ""),
        turn_timeout_s=turn_timeout,
        extra=extra,
    )


def owner_agent_of(session_key: str) -> str | None:
    """The AgentOS agent that owns ``agent:<agent>:acp:<id>``."""
    parts = str(session_key or "").split(":")
    return parts[1] if len(parts) >= 3 and parts[0] == "agent" and parts[1] else None


def _is_mode_option(handle: AcpSessionHandle, key: str, option_id: str) -> bool:
    """Whether config option ``option_id`` sets the harness's mode or permissions."""
    if key in ("mode", "permissions") or option_id in OPTION_ALIASES["permissions"]:
        return True
    for option in handle.config_options or []:
        if isinstance(option, Mapping) and str(option.get("id") or "") == option_id:
            return str(option.get("category") or "") in ("mode", "permissions")
    return option_id == "mode"


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class AcpSessionManager:
    """Drives harness sessions for AgentOS session keys."""

    def __init__(
        self,
        runtime: AcpRuntime | None,
        *,
        config: Any = None,
        session_manager: Any = None,
        unavailable_reason: str | None = None,
        cancel_grace_s: float = _CANCEL_GRACE_S,
    ) -> None:
        self._runtime = runtime
        self._config = config
        self._session_manager = session_manager
        self._unavailable_reason = unavailable_reason
        self._cancel_grace_s = cancel_grace_s
        self._states: dict[str, _SessionState] = {}
        self._live = 0
        self._slot_cond: asyncio.Condition | None = None
        self._shutting_down = False
        #: session key -> [lock, holders]: serializes writes to one session row.
        self._row_locks: dict[str, list[Any]] = {}
        self._row_reads: set[asyncio.Task[Any]] = set()
        #: Set by the gateway wiring; ``None`` when the bridges are not built.
        self.permission_bridge: Any = None
        self.elicitation_bridge: Any = None
        #: Set by the gateway wiring: why an idle ``persistent`` session must keep
        #: its process (a queued turn, an open prompt, a running child), or ``None``.
        self.idle_blocker: Callable[[str], Awaitable[str | None]] | None = None
        self._idle_timer: asyncio.TimerHandle | None = None
        self._idle_sweeper: asyncio.Task[None] | None = None

    # ------------------------------------------------------- bridge binding

    def bind_permissions(
        self,
        session_key: str,
        *,
        permission_mode: str | None = None,
        requester_ctx: Any = None,
        interactive: bool | None = None,
        requested_by: tuple[str, str] | None = None,
        reject_unanswered: bool = False,
        mode_switch: bool = True,
    ) -> None:
        """Tell the permission bridge which mode and operator surface this
        session has (spawn-time ``ToolContext`` decides unattended vs not),
        and, for a subagent's harness, which agent and session asked for it.
        ``reject_unanswered``: a scheduled job's harness, whose prompts nobody
        can answer, has them rejected instead of failing its turn.
        ``mode_switch=False``: this turn's mode is held down by more than the
        config (a locked browser chat's cap), so an answer to one of its
        prompts cannot switch it to ``auto``."""
        bind = getattr(self.permission_bridge, "bind_session", None)
        if callable(bind):
            extra: dict[str, Any] = {}
            if requested_by is not None:
                extra["requested_by"] = requested_by
            if reject_unanswered:
                extra["reject_unanswered"] = True
            if not mode_switch:
                extra["mode_switch"] = False
            bind(
                session_key,
                permission_mode=permission_mode,
                requester_ctx=requester_ctx,
                interactive=interactive,
                **extra,
            )

    def turn_permission_mode(
        self,
        session_key: str,
        origin: Mapping[str, Any],
        acp_config: Any = None,
        *,
        owner_rooted: bool = False,
        turn_mode: str | None = None,
        mode_cap: str | None = None,
    ) -> str | None:
        """The mode a turn of ``session_key`` runs under (``policy.turn_permission_mode``).

        The stricter of the row's saved mode and what *acp_config* (the live
        ``[acp]``; the manager's own when omitted) gives the session's owning
        agent and the agent that sent the follow-up. ``None`` without a config.
        A row a scheduled job's run started is held to that job's fixed mode
        while the run is live (``policy.row_job_mode``). *owner_rooted*: this
        very turn is in a chain you started (``authority.operator_root`` of the
        turn's own context, never read from the row); only then does a
        managed-worktree row read the config as ``policy.row_owner_worktree``
        says, and a row whose cwd is under ``[acp].allowed_cwds`` as
        ``policy.row_owner_allowed_cwd`` says. A turn anyone else queued on the
        row, by whatever route, is held to the ordinary rules. *turn_mode*: this
        very turn's ``permissions.mode``
        name (``ask`` / ``auto`` / ``bypass``, ``None`` without one), which an
        unset ``[acp].owner_worktree_mode`` follows; read only for a turn that is
        yours, and never kept on the row. *mode_cap*: the loosest mode this very
        turn allows (``acp_spawn.harness_mode_cap``: ``ask`` for a locked browser
        chat's turn); the result is never looser.
        """
        from agentos.acp.policy import (
            row_job_mode,
            row_owner_allowed_cwd,
            row_owner_worktree,
            stricter_mode,
            turn_permission_mode,
        )

        config = acp_config if acp_config is not None else self._config
        if config is None or not hasattr(config, "permission_mode"):
            saved = origin.get("permission_mode")
            kept = saved if isinstance(saved, str) and saved else None
            return stricter_mode(kept, mode_cap) if kept is not None else None
        saved = origin.get("permission_mode")
        sender = origin.get("sender_agent")
        mode = turn_permission_mode(
            config,
            saved=saved if isinstance(saved, str) and saved else None,
            owner_agent=owner_agent_of(session_key),
            sender_agent=sender if isinstance(sender, str) and sender else None,
            job_mode=row_job_mode(origin),
            owner_worktree=owner_rooted and row_owner_worktree(origin),
            owner_allowed_cwd=owner_rooted and row_owner_allowed_cwd(config, origin),
            turn_mode=turn_mode if owner_rooted else None,
        )
        return stricter_mode(mode, mode_cap) or mode

    def harness_mode_refusal(
        self,
        session_key: str,
        origin: Mapping[str, Any],
        acp_config: Any = None,
        *,
        owner_rooted: bool = False,
        turn_mode: str | None = None,
        mode_cap: str | None = None,
    ) -> AcpError | None:
        """Why the row's ``harness_mode`` may not run this turn, or ``None``.

        A mode that may stop the harness asking needs the turn to run under
        ``approve-all`` (:meth:`turn_permission_mode`): an owner who revoked it,
        a follow-up from an agent whose own mode asks, or a row written before
        this rule stops the turn instead of running a harness nobody is asked about.
        """
        from agentos.acp.policy import check_harness_mode

        harness_mode = origin.get("harness_mode")
        if not harness_mode:
            return None
        mode = (
            self.turn_permission_mode(
                session_key,
                origin,
                acp_config,
                owner_rooted=owner_rooted,
                turn_mode=turn_mode,
                mode_cap=mode_cap,
            )
            or "ask"
        )
        try:
            check_harness_mode(str(origin.get("agent_id") or ""), str(harness_mode), mode)
        except AcpError as exc:
            return exc
        return None

    def bind_permissions_from_origin(
        self,
        session_key: str,
        origin: dict[str, Any],
        *,
        acp_config: Any = None,
        owner_rooted: bool = False,
        turn_mode: str | None = None,
        mode_cap: str | None = None,
    ) -> None:
        """Bind ``session_key`` from *origin*, the row as this turn reads it
        (``policy.bound_origin``: the row's ``permission_mode``, the turn's own
        ``attended`` and ``requested_by``), and the live config
        (:meth:`turn_permission_mode`; *owner_rooted* is the turn's own, as there).

        Called at the start of every harness turn: the bridge's in-memory
        binding ends with each turn (``SessionManager.finish`` drops a session's
        registry entries) and with a restart. A row without these keys leaves
        the bridge's defaults.
        """
        from agentos.acp.policy import row_job_mode

        mode = self.turn_permission_mode(
            session_key,
            origin,
            acp_config,
            owner_rooted=owner_rooted,
            turn_mode=turn_mode,
            mode_cap=mode_cap,
        )
        attended = origin.get("attended")
        requested = origin.get("requested_by")
        requested_by: tuple[str, str] | None = None
        if isinstance(requested, (list, tuple)) and len(requested) == 2:
            requested_by = (str(requested[0]), str(requested[1]))
        self.bind_permissions(
            session_key,
            permission_mode=mode if isinstance(mode, str) and mode else None,
            interactive=attended if isinstance(attended, bool) else None,
            requested_by=requested_by,
            reject_unanswered=row_job_mode(origin) is not None,
            # A cap is this turn's own ceiling (a locked browser chat): only
            # what lifts the cap loosens it, never an answer to a prompt.
            mode_switch=mode_cap is None,
        )

    def _forget_permissions(self, session_key: str) -> None:
        forget = getattr(self.permission_bridge, "forget_session", None)
        if callable(forget):
            forget(session_key)

    # ------------------------------------------------------------ properties

    @property
    def available(self) -> bool:
        return self._runtime is not None and not self._shutting_down

    @property
    def unavailable_reason(self) -> str | None:
        if self._runtime is None:
            return self._unavailable_reason or "ACP runtime is not installed"
        if self._shutting_down:
            return "gateway is shutting down"
        return None

    @property
    def runtime(self) -> AcpRuntime | None:
        return self._runtime

    @property
    def config(self) -> Any:
        return self._config

    @property
    def session_manager(self) -> Any:
        return self._session_manager

    @property
    def max_concurrent(self) -> int:
        try:
            return max(1, int(_cfg(self._config, "max_concurrent", 8)))
        except (TypeError, ValueError):
            return 8

    def _require_runtime(self) -> AcpRuntime:
        if self._runtime is None or self._shutting_down:
            raise AcpUnavailableError(f"ACP unavailable: {self.unavailable_reason}")
        return self._runtime

    def _state_for(self, session_key: str) -> _SessionState:
        state = self._states.get(session_key)
        if state is None:
            state = _SessionState(session_key=session_key)
            self._states[session_key] = state
        return state

    # ------------------------------------------------------------- admission

    def _cond(self) -> asyncio.Condition:
        if self._slot_cond is None:
            self._slot_cond = asyncio.Condition()
        return self._slot_cond

    def _idle_victim(self, exclude: _SessionState) -> _SessionState | None:
        candidates = [
            s
            for s in self._states.values()
            if s is not exclude
            and s.holds_slot
            and s.handle is not None
            and s.active_turn is None
            and not s.lock.locked()
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda s: s.last_used)

    async def _acquire_slot(self, state: _SessionState) -> None:
        if state.holds_slot:
            return
        cond = self._cond()
        while True:
            victim: _SessionState | None = None
            async with cond:
                if self._live < self.max_concurrent:
                    self._live += 1
                    state.holds_slot = True
                    return
                victim = self._idle_victim(state)
                if victim is None:
                    log.info(
                        "acp.manager.admission_wait",
                        session_key=state.session_key,
                        live=self._live,
                        max_concurrent=self.max_concurrent,
                    )
                    await cond.wait()
                    continue
            log.info(
                "acp.manager.evict_idle",
                session_key=victim.session_key,
                for_session_key=state.session_key,
            )
            await self._close_handle(victim, discard=False, reason="evicted_for_capacity")

    async def _release_slot(self, state: _SessionState) -> None:
        if not state.holds_slot:
            return
        cond = self._cond()
        async with cond:
            state.holds_slot = False
            self._live = max(0, self._live - 1)
            cond.notify_all()

    # --------------------------------------------------------------- origin

    async def _get_session_row(self, session_key: str) -> Any:
        sm = self._session_manager
        if sm is None:
            return None
        try:
            return await sm.get_session(session_key)
        except Exception:  # noqa: BLE001 - row lookup is best effort here
            log.debug("acp.manager.session_lookup_failed", session_key=session_key, exc_info=True)
            return None

    @contextlib.asynccontextmanager
    async def row_guard(self, session_key: str) -> AsyncIterator[None]:
        """Hold while reading and rewriting this session's row.

        ``SessionManager.update`` / ``append_message`` rewrite the whole row,
        so two writers that interleave lose one write: a turn's bookkeeping
        racing ``close`` dropped ``closed``. Every ACP writer of the row (this
        manager's origin updates, the dispatcher's end-of-turn writes) goes
        through this guard. Not reentrant.
        """
        entry = self._row_locks.get(session_key)
        if entry is None:
            entry = [asyncio.Lock(), 0]
            self._row_locks[session_key] = entry
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if entry[1] == 0 and self._row_locks.get(session_key) is entry:
                del self._row_locks[session_key]

    async def update_origin(self, session_key: str, **changes: Any) -> dict[str, Any] | None:
        """Merge ``changes`` into the session row ``origin`` (best effort)."""
        sm = self._session_manager
        if sm is None:
            return None
        async with self.row_guard(session_key):
            row = await self._get_session_row(session_key)
            if row is None:
                return None
            origin = dict(getattr(row, "origin", None) or {})
            origin.update(changes)
            try:
                await sm.update(session_key, origin=origin)
            except Exception:  # noqa: BLE001 - never fail a turn on bookkeeping
                log.warning(
                    "acp.manager.origin_update_failed", session_key=session_key, exc_info=True
                )
                return None
            self.remember_row(session_key, origin, getattr(row, "status", None))
        return origin

    def remember_row(self, session_key: str, origin: Mapping[str, Any], status: Any = None) -> None:
        """Keep the latest row ``origin`` of a session this manager tracks, so
        ``status`` can answer without waiting for the database."""
        state = self._states.get(session_key)
        if state is None or not isinstance(origin, Mapping):
            return
        state.row_origin = dict(origin)
        if status is not None:
            state.row_status = status

    async def _row_for_status(self, session_key: str) -> tuple[Mapping[str, Any] | None, Any]:
        """``(origin, status)`` for :meth:`status`: a fresh read when it comes
        quickly, else the last row this manager saw (the read still finishes
        and refreshes it). Never takes the row guard."""
        state = self._states.get(session_key)
        read = asyncio.ensure_future(self._get_session_row(session_key))

        def _keep(task: asyncio.Task[Any]) -> None:
            self._row_reads.discard(task)
            if task.cancelled() or task.exception() is not None:
                return
            row = task.result()
            origin = getattr(row, "origin", None) if row is not None else None
            if isinstance(origin, Mapping) and origin.get("kind") == "acp":
                self.remember_row(session_key, origin, getattr(row, "status", None))

        read.add_done_callback(_keep)
        self._row_reads.add(read)
        if state is not None and state.row_origin is not None:
            done, _pending = await asyncio.wait({read}, timeout=_STATUS_READ_BUDGET_S)
            if read not in done:
                return state.row_origin, state.row_status
        row = await asyncio.shield(read)
        origin = getattr(row, "origin", None) if row is not None else None
        return (origin if isinstance(origin, Mapping) else None), (
            getattr(row, "status", None) if row is not None else None
        )

    async def _spec_from_row(self, session_key: str) -> AcpSessionSpec:
        row = await self._get_session_row(session_key)
        origin = getattr(row, "origin", None) if row is not None else None
        if not isinstance(origin, Mapping) or origin.get("kind") != "acp":
            raise AcpError(
                f"Session {session_key} is not an ACP session", code="ACP_SESSION_INVALID"
            )
        if origin_is_closed(origin, session_status=getattr(row, "status", None)):
            raise AcpSessionClosedError(f"ACP session {session_key} was closed")
        return spec_from_origin(origin, self._config, session_key=session_key)

    # ---------------------------------------------------------------- turns

    async def _ensure_handle(
        self, state: _SessionState, spec: AcpSessionSpec
    ) -> tuple[AcpSessionHandle, bool]:
        """The live handle for ``spec`` and whether a requested resume was lost.

        ``resume_lost`` is True when a new harness process was started for a
        ``resume_session_id`` but came up with a different ACP session (the
        harness cannot ``session/load``, the record no longer matches, or the
        load failed): the runtime then falls back to a fresh session.
        """
        runtime = self._require_runtime()
        handle = state.handle
        if (
            handle is not None
            and handle.status not in ("closed", "unhealthy")
            and normalize_agent_id(handle.agent_id) == normalize_agent_id(spec.agent_id)
            and handle.cwd == spec.cwd
        ):
            return handle, False
        if handle is not None:
            await self._close_handle(state, discard=False, reason="stale_handle")
        await self._acquire_slot(state)
        try:
            handle = await runtime.ensure_session(spec, session_key=state.session_key)
        except BaseException:
            await self._release_slot(state)
            raise
        state.handle = handle
        state.spec = spec
        state.process_key = f"{handle.record_id}:{handle.pid or ''}:{handle.acp_session_id or ''}"
        resume_lost = bool(spec.resume_session_id) and (
            handle.acp_session_id != spec.resume_session_id
        )
        log.info(
            "acp.manager.session_ready",
            session_key=state.session_key,
            agent_id=handle.agent_id,
            record_id=handle.record_id,
            resumed=bool(spec.resume_session_id) and not resume_lost,
        )
        if resume_lost:
            log.warning(
                "acp.manager.resume_lost",
                session_key=state.session_key,
                agent_id=handle.agent_id,
                requested=spec.resume_session_id,
                started=handle.acp_session_id,
            )
        # Persist the identity as soon as it exists so a gateway crash in the
        # middle of the first turn still leaves a resumable session row. A
        # oneshot session is no longer idle once its harness is back; a legacy
        # ``closed`` flag from an earlier oneshot finish is cleared too (an
        # operator-closed row never gets this far).
        # A persistent session stopped while idle (``persistent_idle_s``) is not
        # idle any more either.
        changes: dict[str, Any] = {
            "record_id": handle.record_id,
            "acp_session_id": handle.acp_session_id,
            "idle": False,
        }
        if spec.mode == "oneshot":
            changes.update(closed=False)
        await self.update_origin(state.session_key, **changes)
        return handle, resume_lost

    async def _cancel_turn(self, state: _SessionState, turn: AcpTurn, *, reason: str) -> None:
        log.info("acp.manager.cancel_turn", session_key=state.session_key, reason=reason)
        try:
            await asyncio.wait_for(turn.cancel(), timeout=self._cancel_grace_s)
        except Exception:  # noqa: BLE001 - cancel is best effort, the runtime escalates
            log.warning("acp.manager.cancel_failed", session_key=state.session_key, exc_info=True)

    async def run_turn(
        self,
        session_key: str,
        text: str,
        *,
        spec: AcpSessionSpec | None = None,
        attachments: list[dict[str, Any]] | None = None,
        on_event: EventCallback | None = None,
    ) -> AcpTurnResult:
        state = self._state_for(session_key)
        state.in_use += 1
        try:
            return await self._run_turn(
                session_key, text, spec=spec, attachments=attachments, on_event=on_event
            )
        finally:
            state.in_use -= 1
            self._prune_idle_states()
            # The session just went idle (or away): a turn waiting for a
            # harness slot may now evict it.
            await self._notify_slot_waiters()
            if state.handle is not None:
                self._ensure_idle_sweeper()

    def _prune_idle_states(self) -> None:
        """Bound the process-less states kept for ``status`` (oldest go first)."""
        idle = [
            s
            for s in self._states.values()
            if s.handle is None
            and s.active_turn is None
            and s.in_use == 0
            and not s.lock.locked()
            and not s.holds_slot
            and not s.suspended
        ]
        overflow = len(idle) - _MAX_IDLE_STATES
        if overflow <= 0:
            return
        for state in sorted(idle, key=lambda s: s.last_used)[:overflow]:
            if self._states.get(state.session_key) is state:
                del self._states[state.session_key]

    def prepare_turn(self, session_key: str, agent_id: str | None = None) -> None:
        """A turn for this session was admitted: drop the previous turn's step
        at once, so ``status`` never shows it while the new turn gets going.

        Synchronous on purpose (the dispatcher calls it before its first
        await). A turn that is still running keeps its activity.
        """
        state = self._state_for(session_key)
        if state.active_turn is not None or state.lock.locked():
            return
        self._reset_activity(state)
        state.idle = False
        state.stop_by = None
        if state.handle is None:
            state.activity = starting_label(
                agent_id or (state.spec.agent_id if state.spec is not None else None)
            )

    def set_activity(self, session_key: str, label: str, kind: str = "other") -> None:
        """Show *label* as what this session is doing before its harness turn
        starts (the dispatcher's worktree setup command)."""
        state = self._state_for(session_key)
        if state.active_turn is not None:
            return
        state.activity = label[:ACTIVITY_MAX_CHARS]
        state.activity_kind = kind

    def note_stop(self, session_key: str, by: str) -> None:
        """Record who is stopping this session's turn ("user", "agent", or
        "session" for another session's ``sessions_cancel`` / preempting
        message) just before the cancel, so the turn's ``last_turn`` can say so."""
        self._state_for(session_key).stop_by = by

    def take_stop_note(self, session_key: str) -> str | None:
        state = self._states.get(session_key)
        if state is None:
            return None
        by, state.stop_by = state.stop_by, None
        return by

    @staticmethod
    def _reset_activity(state: _SessionState) -> None:
        state.activity = None
        state.activity_kind = None
        state.turn_tools = {}
        state.open_tools = {}

    @staticmethod
    def _track_activity(state: _SessionState, event: AcpEvent) -> None:
        """Keep ``activity`` / ``activity_kind`` / tool count current for status."""
        kind = event.kind
        if kind in ("tool_call", "tool_call_update"):
            tool_id = event.tool_call_id or f"acp-tool-{len(state.turn_tools) + 1}"
            title, tool_kind, raw_input, tool_name = state.turn_tools.get(
                tool_id, (None, None, None, None)
            )
            title = event.title or title
            tool_kind = event.tool_kind or tool_kind
            if isinstance(event.raw_input, dict) and event.raw_input:
                raw_input = dict(event.raw_input)
            tool_name = tool_name or harness_tool_name(event.raw) or None
            state.turn_tools[tool_id] = (title, tool_kind, raw_input, tool_name)
            if event.title or event.tool_kind or event.raw_input or kind == "tool_call":
                normalized = tool_kind if tool_kind in TOOL_KINDS else "other"
                state.activity = tool_label(title, normalized, raw_input, tool_name=tool_name)
                state.activity_kind = normalized
            if event.status in ("completed", "failed"):
                state.open_tools.pop(tool_id, None)
                if state.open_tools:
                    # Another call still runs: that is what is happening now.
                    running = next(reversed(state.open_tools))
                    r_title, r_kind, r_input, r_name = state.turn_tools[running]
                    r_kind = r_kind if r_kind in TOOL_KINDS else "other"
                    state.activity = tool_label(r_title, r_kind, r_input, tool_name=r_name)
                    state.activity_kind = r_kind
                else:
                    # The step is over and nothing else runs: the harness is
                    # working out what to do next (or composing a long answer
                    # it sends late), not still running the last command.
                    state.activity = THINKING_ACTIVITY_LABEL
                    state.activity_kind = "think"
            else:
                state.open_tools[tool_id] = None
        elif kind == "text_delta" and event.text:
            state.activity = TEXT_ACTIVITY_LABEL
            state.activity_kind = TEXT_ACTIVITY_KIND
        elif kind == "thought_delta" and event.text:
            state.activity = THINKING_ACTIVITY_LABEL
            state.activity_kind = "think"

    async def _notify_slot_waiters(self) -> None:
        if self._slot_cond is None:
            return
        async with self._slot_cond:
            self._slot_cond.notify_all()

    async def _run_turn(
        self,
        session_key: str,
        text: str,
        *,
        spec: AcpSessionSpec | None = None,
        attachments: list[dict[str, Any]] | None = None,
        on_event: EventCallback | None = None,
    ) -> AcpTurnResult:
        """Run one harness turn and return its result.

        Events are delivered to ``on_event`` as they arrive. Raises
        :class:`AcpError` subclasses on failure (``AcpTurnTimeoutError`` on
        the wall clock, ``AcpTurnError`` when the harness reports an error).
        ``asyncio.CancelledError`` cancels the harness turn before it
        propagates.
        """
        runtime = self._require_runtime()
        state = self._state_for(session_key)
        epoch = state.epoch
        async with state.lock:
            if state.closed or state.suspended or state.epoch != epoch:
                raise AcpSessionClosedError(f"ACP session {session_key} was closed")
            if spec is None:
                spec = await self._spec_from_row(session_key)
            state.spec = spec
            state.idle = False
            self._reset_activity(state)
            # The turn's clock (``turn_elapsed_s``) includes the harness start.
            state.turn_started_at = time.monotonic()
            state.last_used = state.turn_started_at
            if state.handle is None:
                state.activity = starting_label(spec.agent_id)
            try:
                handle, resume_lost = await self._ensure_handle(state, spec)
            except BaseException:
                state.turn_started_at = None
                if spec.mode == "oneshot" and state.handle is None:
                    # Still a resumable idle session; this turn never started.
                    state.idle = True
                raise
            timeout_s = float(spec.turn_timeout_s or 0) or float(
                _cfg(self._config, "turn_timeout_s", 0) or 0
            )
            if resume_lost and on_event is not None:
                # Part of this turn's text (live stream, transcript and the
                # parent's completion): the harness starts without the context
                # the caller expects it to have.
                notice = AcpEvent(
                    kind="text_delta",
                    tag="agentos_notice",
                    text=resume_notice(spec.agent_id) + "\n\n",
                )
                try:
                    await _maybe_await(on_event(notice))
                except Exception:  # noqa: BLE001 - a sink failure must not kill the turn
                    log.warning("acp.manager.event_sink_failed", session_key=session_key)
            try:
                turn = await runtime.start_turn(
                    handle, text=text, attachments=attachments, session_key=session_key
                )
            except BaseException:
                state.turn_started_at = None
                if spec.mode == "oneshot":
                    await asyncio.shield(self._finish_oneshot(state))
                raise
            state.active_turn = turn
            if state.activity_kind is None:
                # Harness up and prompt sent; "Starting..." until the first
                # event read as a hang when the model took a minute to answer.
                state.activity = waiting_label(spec.agent_id)
            log.info(
                "acp.manager.turn_start",
                session_key=session_key,
                agent_id=handle.agent_id,
                mode=spec.mode,
                timeout_s=timeout_s or None,
            )
            try:
                result = await self._drive_turn(state, turn, on_event, timeout_s, spec)
            except asyncio.CancelledError:
                await asyncio.shield(self._cancel_turn(state, turn, reason="task_cancelled"))
                state.last_stop_reason = "cancelled"
                raise
            except AcpError as exc:
                state.last_error = str(exc)
                state.last_stop_reason = "error"
                raise
            except Exception as exc:
                state.last_error = str(exc)
                state.last_stop_reason = "error"
                raise AcpTurnError(str(exc) or type(exc).__name__) from exc
            finally:
                state.active_turn = None
                state.turn_started_at = None
                state.last_used = time.monotonic()
                with contextlib.suppress(Exception):
                    await turn.close_stream()
                if spec.mode == "oneshot":
                    await asyncio.shield(self._finish_oneshot(state))
            state.turns += 1
            state.last_stop_reason = result.stop_reason
            state.last_error = result.error
            log.info(
                "acp.manager.turn_done",
                session_key=session_key,
                stop_reason=result.stop_reason,
                duration_ms=result.duration_ms,
                tool_calls=result.tool_calls,
            )
            await self.update_origin(
                session_key,
                record_id=handle.record_id,
                acp_session_id=handle.acp_session_id,
                last_stop_reason=result.stop_reason,
            )
            if result.stop_reason == "error":
                raise AcpTurnError(result.error or "harness turn failed")
            return result

    async def _drive_turn(
        self,
        state: _SessionState,
        turn: AcpTurn,
        on_event: EventCallback | None,
        timeout_s: float,
        spec: AcpSessionSpec,
    ) -> AcpTurnResult:
        async def _drain() -> AcpTurnResult:
            async for event in turn.events:
                self._track_activity(state, event)
                if on_event is None:
                    continue
                try:
                    await _maybe_await(on_event(event))
                except Exception:  # noqa: BLE001 - a sink failure must not kill the turn
                    log.warning(
                        "acp.manager.event_sink_failed",
                        session_key=state.session_key,
                        event_kind=event.kind,
                        exc_info=True,
                    )
            return await turn.result

        if timeout_s <= 0:
            return await _drain()
        try:
            async with asyncio.timeout(timeout_s):
                return await _drain()
        except TimeoutError as exc:
            await self._cancel_turn(state, turn, reason="turn_timeout")
            raise AcpTurnTimeoutError(
                f"ACP turn timed out after {int(timeout_s)}s", timeout_s=timeout_s
            ) from exc

    async def _finish_oneshot(self, state: _SessionState) -> None:
        """Close the harness process after a oneshot turn; the session stays
        resumable (``origin.idle``) so a follow-up turn spawns it again with
        the recorded ``acp_session_id``."""
        await self._close_handle(state, discard=False, reason="oneshot_done")
        if state.closed:
            return  # an operator close raced this turn; it owns the row now
        state.idle = True
        await self.update_origin(state.session_key, idle=True)

    # ------------------------------------------------------ idle hibernation

    @property
    def persistent_idle_s(self) -> float:
        """``[acp] persistent_idle_s``; 0 keeps idle persistent processes."""
        try:
            return max(0.0, float(_cfg(self._config, "persistent_idle_s", 0) or 0))
        except (TypeError, ValueError):
            return 0.0

    def _ensure_idle_sweeper(self) -> None:
        """Arm the timer that stops idle ``persistent`` harness processes.

        A loop timer, not a sleeping task: it re-arms itself while a process is
        left to watch and lapses when none is (the next turn arms it again).
        """
        idle_s = self.persistent_idle_s
        if idle_s <= 0 or self._shutting_down or self._runtime is None:
            return
        if self._idle_timer is not None or (
            self._idle_sweeper is not None and not self._idle_sweeper.done()
        ):
            return
        interval = min(_IDLE_SWEEP_MAX_S, max(_IDLE_SWEEP_MIN_S, idle_s / 4))
        self._idle_timer = asyncio.get_running_loop().call_later(interval, self._idle_timer_fired)

    def _idle_timer_fired(self) -> None:
        self._idle_timer = None
        if self._shutting_down:
            return
        self._idle_sweeper = asyncio.ensure_future(self._idle_sweep())

    async def _idle_sweep(self) -> None:
        try:
            await self.hibernate_idle()
        except Exception:  # noqa: BLE001 - bookkeeping must never fail anything
            log.warning("acp.manager.idle_sweep_failed", exc_info=True)
        finally:
            self._idle_sweeper = None
        if any(s.handle is not None for s in self._states.values()):
            self._ensure_idle_sweeper()

    def _hibernation_candidate(
        self, state: _SessionState, now: float, idle_s: float, *, holding_lock: bool = False
    ) -> bool:
        handle, spec = state.handle, state.spec
        if handle is None or spec is None or spec.mode != "persistent":
            return False
        if state.closed or state.active_turn is not None or state.in_use > 0:
            return False
        if (state.lock.locked() and not holding_lock) or state.turn_started_at is not None:
            return False
        if now - state.last_used < idle_s:
            return False
        # Only a harness that can reload the conversation: otherwise the next
        # turn would start from nothing.
        return bool((handle.agent_capabilities or {}).get("loadSession"))

    async def hibernate_idle(self, *, now: float | None = None) -> list[str]:
        """Stop the process of every ``persistent`` session idle past
        ``[acp] persistent_idle_s``; return their session keys.

        The session and its harness record stay: the next turn starts the
        harness again and reloads the conversation (``session/load``), as after
        an idle session was evicted for capacity. A session with a turn queued
        or running, an open permission prompt or a running child keeps its
        process (:attr:`idle_blocker`), and so does a harness that does not
        advertise ``loadSession``.
        """
        idle_s = self.persistent_idle_s
        if idle_s <= 0 or self._runtime is None or self._shutting_down:
            return []
        clock = time.monotonic() if now is None else now
        stopped: list[str] = []
        for state in list(self._states.values()):
            if not self._hibernation_candidate(state, clock, idle_s):
                continue
            blocker = self.idle_blocker
            if blocker is not None:
                try:
                    reason = await blocker(state.session_key)
                except Exception:  # noqa: BLE001 - unknown means keep it
                    log.debug("acp.manager.idle_blocker_failed", exc_info=True)
                    reason = "unknown"
                if reason:
                    log.debug(
                        "acp.manager.hibernate_skipped",
                        session_key=state.session_key,
                        reason=reason,
                    )
                    continue
            # Re-checked after the await: a turn may have come in meanwhile.
            if not self._hibernation_candidate(state, clock, idle_s):
                continue
            epoch = state.epoch
            async with state.lock:
                if state.epoch != epoch or not self._hibernation_candidate(
                    state, clock, idle_s, holding_lock=True
                ):
                    continue
                await self._close_handle(state, discard=False, reason="idle_hibernate")
                if state.closed:
                    continue
                state.idle = True
                await self.update_origin(state.session_key, idle=True)
            log.info(
                "acp.manager.hibernated",
                session_key=state.session_key,
                idle_s=round(clock - state.last_used, 1),
            )
            stopped.append(state.session_key)
        if stopped:
            await self._notify_slot_waiters()
        return stopped

    def _forget(self, state: _SessionState) -> None:
        """Drop a closed session's in-memory state; the row origin remembers
        ``closed`` so a later turn is still refused."""
        if self._states.get(state.session_key) is state and state.handle is None:
            del self._states[state.session_key]

    async def _close_handle(self, state: _SessionState, *, discard: bool, reason: str) -> None:
        handle = state.handle
        state.handle = None
        try:
            if handle is not None and self._runtime is not None:
                await asyncio.wait_for(
                    self._runtime.close(handle, discard=discard), timeout=_CLOSE_GRACE_S
                )
                log.info(
                    "acp.manager.session_closed",
                    session_key=state.session_key,
                    record_id=handle.record_id,
                    reason=reason,
                    discard=discard,
                )
        except Exception:  # noqa: BLE001 - the runtime / reaper own the process
            log.warning(
                "acp.manager.close_failed",
                session_key=state.session_key,
                reason=reason,
                exc_info=True,
            )
        finally:
            await self._release_slot(state)

    # ------------------------------------------------------------- controls

    def process_key(self, session_key: str) -> str:
        """Identity of the harness process that served the last turn; cost
        readings are cumulative per process, so baselines key off this."""
        state = self._states.get(session_key)
        return state.process_key if state is not None else ""

    def is_turn_active(self, session_key: str) -> bool:
        state = self._states.get(session_key)
        return bool(state is not None and state.active_turn is not None)

    async def cancel(self, session_key: str, *, reason: str = "operator_cancel") -> bool:
        """Cancel the running turn, if any. Returns True when one was running."""
        state = self._states.get(session_key)
        if state is None:
            return False
        turn = state.active_turn
        if turn is not None:
            await self._cancel_turn(state, turn, reason=reason)
            return True
        if state.handle is not None and self._runtime is not None:
            with contextlib.suppress(Exception):
                await self._runtime.cancel(state.handle, reason=reason)
        return False

    async def close(
        self, session_key: str, *, discard: bool = False, reason: str = "operator_close"
    ) -> bool:
        """Cancel any turn, close the harness and mark the session closed.

        Unlike a finished ``oneshot`` turn (idle, resumable), a closed session
        refuses every later turn; ``closed_reason`` records who closed it. The
        row's ``lifecycle`` turns ``closed`` with it: for a harness session
        this is the only thing that closes it (a killed turn does not).
        """
        state = self._state_for(session_key)
        state.closed = True
        state.idle = False
        state.epoch += 1
        had_handle = state.handle is not None
        turn = state.active_turn
        if turn is not None:
            await self._cancel_turn(state, turn, reason=reason)
        try:
            async with asyncio.timeout(_CLOSE_GRACE_S + self._cancel_grace_s):
                async with state.lock:
                    await self._close_handle(state, discard=discard, reason=reason)
        except TimeoutError:
            log.warning("acp.manager.close_lock_timeout", session_key=session_key)
            await self._close_handle(state, discard=discard, reason=reason)
        await self.update_origin(
            session_key, closed=True, closed_reason=reason or "operator_close", idle=False
        )
        await self._close_lifecycle(session_key)
        self._forget(state)
        self._forget_permissions(session_key)
        return had_handle

    async def suspend(self, session_key: str, *, reason: str) -> bool:
        """Stop the session's turn and harness, and refuse turns until :meth:`resume`.

        Unlike :meth:`close`, nothing is written as closed: the row stays
        open and resumable, so :meth:`resume` (or a restart) restores it. A
        retry suspends the attempt it replaces before its own harness starts
        in the same worktree. Returns whether a harness process was running.
        """
        state = self._state_for(session_key)
        state.suspended = True
        state.epoch += 1
        had_handle = state.handle is not None
        turn = state.active_turn
        if turn is not None:
            await self._cancel_turn(state, turn, reason=reason)
        try:
            async with asyncio.timeout(_CLOSE_GRACE_S + self._cancel_grace_s):
                async with state.lock:
                    await self._close_handle(state, discard=False, reason=reason)
        except TimeoutError:
            log.warning("acp.manager.suspend_lock_timeout", session_key=session_key)
            await self._close_handle(state, discard=False, reason=reason)
        if had_handle and not state.closed:
            state.idle = True
            await self.update_origin(session_key, idle=True)
        return had_handle

    def resume(self, session_key: str) -> None:
        """Take turns again after :meth:`suspend` (its harness starts on the next one)."""
        state = self._states.get(session_key)
        if state is not None:
            state.suspended = False

    async def _close_lifecycle(self, session_key: str) -> None:
        """Record on the session row that it takes no further message (best effort)."""
        set_lifecycle = getattr(self._session_manager, "set_lifecycle", None)
        if not callable(set_lifecycle):
            return
        try:
            await set_lifecycle(session_key, "closed")
        except KeyError:
            return  # the row is gone
        except Exception:  # noqa: BLE001 - origin.closed already refuses every turn
            log.warning(
                "acp.manager.lifecycle_close_failed", session_key=session_key, exc_info=True
            )

    async def _live_handle(self, session_key: str) -> AcpSessionHandle:
        state = self._state_for(session_key)
        if state.handle is not None and state.handle.status not in ("closed", "unhealthy"):
            return state.handle
        if state.closed or state.suspended:
            raise AcpSessionClosedError(f"ACP session {session_key} was closed")
        async with state.lock:
            spec = await self._spec_from_row(session_key)
            handle, _resume_lost = await self._ensure_handle(state, spec)
            return handle

    async def _check_mode_change(
        self,
        session_key: str,
        mode_id: str,
        *,
        acp_config: Any,
        binding: Mapping[str, Any] | None,
        owner_rooted: bool = False,
        turn_mode: str | None = None,
        mode_cap: str | None = None,
    ) -> None:
        """Refuse a harness mode that may stop it asking, unless this session's
        turns run under ``approve-all`` (``policy.check_harness_mode``).

        *binding* is the caller's (``acp_spawn.harness_binding``), as a turn it
        queued would carry it."""
        from agentos.acp.policy import bound_origin, check_harness_mode

        row = await self._get_session_row(session_key)
        origin = dict(getattr(row, "origin", None) or {}) if row is not None else {}
        mode = (
            self.turn_permission_mode(
                session_key,
                bound_origin(origin, binding),
                acp_config,
                owner_rooted=owner_rooted,
                turn_mode=turn_mode,
                mode_cap=mode_cap,
            )
            or "ask"
        )
        check_harness_mode(str(origin.get("agent_id") or ""), mode_id, mode)

    async def set_mode(
        self,
        session_key: str,
        mode_id: str,
        *,
        acp_config: Any = None,
        binding: Mapping[str, Any] | None = None,
        owner_rooted: bool = False,
        turn_mode: str | None = None,
        mode_cap: str | None = None,
    ) -> dict[str, Any]:
        await self._check_mode_change(
            session_key,
            mode_id,
            acp_config=acp_config,
            binding=binding,
            owner_rooted=owner_rooted,
            turn_mode=turn_mode,
            mode_cap=mode_cap,
        )
        runtime = self._require_runtime()
        handle = await self._live_handle(session_key)
        await runtime.set_mode(handle, mode_id)
        handle.current_mode_id = mode_id
        await self.update_origin(session_key, harness_mode=mode_id)
        return {"session_key": session_key, "mode": mode_id}

    @staticmethod
    def resolve_option_id(handle: AcpSessionHandle, key: str) -> str | None:
        """Map a logical option (``model`` / ``thinking`` / ``permissions``)
        or a raw option id to the id the harness advertised."""
        options = [o for o in handle.config_options or [] if isinstance(o, Mapping)]
        candidates = OPTION_ALIASES.get(key, (key,))
        for candidate in candidates:
            for option in options:
                if str(option.get("id") or "") == candidate:
                    return candidate
        for candidate in candidates:
            for option in options:
                if str(option.get("category") or "") == candidate and option.get("id"):
                    return str(option["id"])
        return None

    async def set_option(
        self,
        session_key: str,
        key: str,
        value: Any,
        *,
        acp_config: Any = None,
        binding: Mapping[str, Any] | None = None,
        owner_rooted: bool = False,
        turn_mode: str | None = None,
        mode_cap: str | None = None,
    ) -> dict[str, Any]:
        runtime = self._require_runtime()
        handle = await self._live_handle(session_key)
        option_id = self.resolve_option_id(handle, key)
        if option_id is not None and _is_mode_option(handle, key, option_id):
            # A mode or permissions option is a mode change: the same rule as set_mode.
            await self._check_mode_change(
                session_key,
                str(value),
                acp_config=acp_config,
                binding=binding,
                owner_rooted=owner_rooted,
                turn_mode=turn_mode,
                mode_cap=mode_cap,
            )
        if option_id is None:
            advertised = sorted(
                str(o.get("id"))
                for o in handle.config_options or []
                if isinstance(o, Mapping) and o.get("id")
            )
            raise AcpOptionUnsupportedError(
                f"Harness '{handle.agent_id}' does not advertise a '{key}' option"
                + (f" (advertised: {', '.join(advertised)})" if advertised else ""),
                advertised=advertised,
            )
        await runtime.set_config_option(handle, option_id, value)
        row = await self._get_session_row(session_key)
        origin = getattr(row, "origin", None) if row is not None else None
        options = dict((origin or {}).get("config_options") or {})
        options[option_id] = value
        changes: dict[str, Any] = {"config_options": options}
        if key == "model":
            changes["model"] = value
        await self.update_origin(session_key, **changes)
        return {"session_key": session_key, "option": option_id, "value": value}

    async def set_model(self, session_key: str, model: str) -> dict[str, Any]:
        return await self.set_option(session_key, "model", model)

    # --------------------------------------------------------------- status

    def _describe(self, state: _SessionState) -> dict[str, Any]:
        handle = state.handle
        now = time.monotonic()
        info: dict[str, Any] = {
            "session_key": state.session_key,
            "live": handle is not None,
            "active_turn": state.active_turn is not None,
            "turns": state.turns,
            "closed": state.closed,
            "idle": bool(state.idle and handle is None and state.active_turn is None),
            "epoch": state.epoch,
            "last_stop_reason": state.last_stop_reason,
            "last_error": state.last_error,
            "idle_s": round(now - state.last_used, 1),
            "activity": state.activity,
            "activity_kind": state.activity_kind,
            "turn_tool_calls": len(state.turn_tools),
        }
        if state.turn_started_at is not None:
            info["turn_elapsed_s"] = round(now - state.turn_started_at, 1)
        spec = state.spec
        if spec is not None:
            info.update(
                {
                    "agent_id": spec.agent_id,
                    "cwd": spec.cwd,
                    "mode": spec.mode,
                    "harness_mode": spec.harness_mode,
                }
            )
        if handle is not None:
            info.update(
                {
                    "agent_id": handle.agent_id,
                    "cwd": handle.cwd,
                    "record_id": handle.record_id,
                    "acp_session_id": handle.acp_session_id,
                    "pid": handle.pid,
                    "status": handle.status,
                    "current_mode_id": handle.current_mode_id,
                    "available_modes": [
                        m.get("id") for m in handle.available_modes if isinstance(m, Mapping)
                    ],
                    "config_options": [
                        o.get("id") for o in handle.config_options if isinstance(o, Mapping)
                    ],
                }
            )
        info["agent_name"] = agent_display_name(info.get("agent_id")) or None
        return info

    async def status(self, session_key: str, *, require_acp: bool = False) -> dict[str, Any]:
        """Everything known about one ACP session: live state, plus the row
        ``origin`` for sessions without a process (idle oneshot, closed,
        not yet resumed after a restart).

        ``require_acp`` raises ``ACP_SESSION_INVALID`` when the key is not an
        ACP session row (the ``acp.status`` RPC contract).
        """
        origin, session_status = await self._row_for_status(session_key)
        is_acp = isinstance(origin, Mapping) and origin.get("kind") == "acp"
        if require_acp and not is_acp:
            raise AcpError(
                f"Session {session_key} is not an ACP session", code="ACP_SESSION_INVALID"
            )
        state = self._states.get(session_key)
        if state is not None and state.handle is not None and self._runtime is not None:
            try:
                state.handle = await self._runtime.status(state.handle)
            except Exception:  # noqa: BLE001 - status is informational
                log.debug("acp.manager.status_failed", session_key=session_key, exc_info=True)
        if state is not None:
            info = self._describe(state)
        else:
            info = {
                "session_key": session_key,
                "live": False,
                "active_turn": False,
                "closed": False,
                "idle": False,
                "activity": None,
                "activity_kind": None,
                "turn_tool_calls": 0,
            }
        if is_acp:
            assert isinstance(origin, Mapping)
            for key in ("agent_id", "cwd", "mode", "record_id", "acp_session_id"):
                if info.get(key) is None:
                    info[key] = origin.get(key)
            if info.get("harness_mode") is None:
                info["harness_mode"] = origin.get("harness_mode")
            closed = bool(info.get("closed")) or origin_is_closed(
                origin, session_status=session_status
            )
            info["closed"] = closed
            busy = bool(info.get("live") or info.get("active_turn") or "turn_elapsed_s" in info)
            if state is not None:
                idle = bool(info.get("idle"))
            else:
                # After a restart only the row knows; a legacy finished oneshot
                # row says ``closed`` without a reason (see origin_is_closed).
                idle = bool(origin.get("idle")) or (
                    origin.get("mode") == "oneshot" and bool(origin.get("closed"))
                )
            info["idle"] = idle and not closed and not busy
            last_turn = origin.get("last_turn")
            info["last_turn"] = last_turn if isinstance(last_turn, Mapping) else None
            if (
                state is None
                and isinstance(last_turn, Mapping)
                and isinstance(last_turn.get("tool_calls"), int)
            ):
                # The in-memory tally is gone (restart, pruned): the last turn's
                # count is the best answer for "how many tool calls".
                info["turn_tool_calls"] = last_turn["tool_calls"]
            if origin.get("worktree"):
                info["worktree"] = origin.get("worktree")
            info["session_status"] = getattr(session_status, "value", session_status)
        # UIs key off these: always present, even when unknown.
        info["session_key"] = session_key
        info.setdefault("agent_id", None)
        for key in ("cwd", "mode", "harness_mode", "last_turn"):
            info.setdefault(key, None)
        info["agent_name"] = agent_display_name(info.get("agent_id")) or None
        info["available"] = self.available
        return info

    def list_sessions(self) -> list[dict[str, Any]]:
        """Sessions with a harness process or a turn in progress (including a
        harness that is still starting)."""
        return [
            self._describe(state)
            for state in self._states.values()
            if state.handle is not None
            or state.active_turn is not None
            or state.turn_started_at is not None
        ]

    @property
    def live_count(self) -> int:
        return self._live

    # ------------------------------------------------------------- shutdown

    async def shutdown(self) -> None:
        """Cancel running turns and close every live harness (resumable)."""
        self._shutting_down = True
        timer, self._idle_timer = self._idle_timer, None
        if timer is not None:
            timer.cancel()
        sweeper, self._idle_sweeper = self._idle_sweeper, None
        if sweeper is not None and not sweeper.done():
            sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sweeper
        states = list(self._states.values())
        for state in states:
            turn = state.active_turn
            if turn is not None:
                await self._cancel_turn(state, turn, reason="gateway_shutdown")
        await asyncio.gather(
            *(
                self._close_handle(state, discard=False, reason="gateway_shutdown")
                for state in states
                if state.handle is not None
            ),
            return_exceptions=True,
        )
        log.info("acp.manager.shutdown", sessions=len(states))


def is_superseded_task(origin: Mapping[str, Any] | None, task_id: str | None) -> bool:
    """True when ``task_id`` was replaced by a steer (its announce is skipped)."""
    if not task_id or not isinstance(origin, Mapping):
        return False
    return task_id in (origin.get("superseded_task_ids") or [])


# --------------------------------------------------------------------------
# Process-wide accessor (gateway boot sets it; tools and dispatch read it)
# --------------------------------------------------------------------------

_manager: AcpSessionManager | None = None


def set_acp_manager(manager: AcpSessionManager | None) -> None:
    global _manager
    _manager = manager


def get_acp_manager() -> AcpSessionManager | None:
    return _manager
