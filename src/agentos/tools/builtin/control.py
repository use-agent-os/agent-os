"""Cron scheduler and gateway-control tools."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any, Protocol
from urllib.parse import urlsplit

import structlog

from agentos.scheduler.delivery_targets import validate_channel_target
from agentos.scheduler.payloads import (
    AGENT_TURN_KIND,
    REMINDER_KIND,
    SCRIPT_KIND,
    SYSTEM_EVENT_KIND,
    make_agent_turn_payload,
    make_reminder_payload,
    make_script_payload,
    make_system_event_payload,
    payload_agent_id,
    payload_args,
    payload_kind,
    payload_script,
    payload_text,
    payload_workdir,
)
from agentos.scheduler.prompt_safety import scan_cron_prompt as _scan_cron_prompt
from agentos.scheduler.schedule_normalizer import coerce_schedule_from_params
from agentos.scheduler.scripts import (
    ScriptPathError,
    normalize_script_value,
    resolve_script_path,
    validate_script_path,
)
from agentos.scheduler.types import (
    DeliveryConfig,
    DeliveryMode,
    ReplyTargetSnapshot,
    ScheduleKind,
    SessionTarget,
    run_status,
)
from agentos.tools.registry import tool
from agentos.tools.types import SafeToolError, ToolError

log = structlog.get_logger(__name__)

_VALID_CRON_ACTIONS = ("list", "add", "get", "update", "remove", "run", "runs")
_VALID_JOB_KINDS = (REMINDER_KIND, SYSTEM_EVENT_KIND, AGENT_TURN_KIND, SCRIPT_KIND)
_VALID_SESSION_TARGETS = ("main", "isolated", "current", "session")

# Run history is the only record of what a script job printed, and a watcher's
# stdout can be arbitrarily long. These bounds keep "what did it do last night?"
# from spending the context window on one answer.
_CRON_RUNS_DEFAULT_LIMIT = 5
_CRON_RUNS_MAX_LIMIT = 20
_CRON_RUN_OUTPUT_MAX_CHARS = 2000


_VALID_GATEWAY_ACTIONS = ("restart", "config_get", "config_set")


class _SchedulerProtocol(Protocol):
    async def list_jobs(self) -> list[Any]: ...

    async def add_job(
        self,
        name: str,
        *,
        schedule_kind: Any,
        schedule_value: str,
        schedule_tz: str = "",
        handler_key: str = "agent_run",
        payload: dict[Any, Any] | None = None,
        session_target: SessionTarget = SessionTarget.ISOLATED,
        session_key: str = "",
        timeout_seconds: float = 600.0,
        wake_mode: Any = "now",
        max_retries: int = 3,
        origin_session_key: str = "",
        delivery: DeliveryConfig | None = None,
        tool_policy: dict[str, Any] | None = None,
        tz: str = "",
        jitter_seconds: float | None = None,
        creator_session_key: str = "",
        creator_sender_id: str = "",
    ) -> Any: ...

    async def update_job(self, job_id: str, **patch: Any) -> Any: ...

    async def get_job(self, job_id: str) -> Any | None: ...

    async def pause_job(self, job_id: str) -> Any | None: ...

    async def resume_job(self, job_id: str) -> Any | None: ...

    async def remove_job(self, job_id: str) -> bool: ...

    async def run_job_now(self, job_id: str) -> Any: ...

    async def get_runs(self, job_id: str, limit: int = 20) -> list[Any]: ...


# Setter-injected dependencies (gateway boot calls these)
_scheduler: _SchedulerProtocol | None = None
_gateway_config = None
#: Lazy accessor for the ChannelManager. A callable rather than the manager
#: itself because channels are constructed after the tools are wired, the same
#: reason the cron delivery engine takes a ref.
_channel_manager_ref: Any = None


def set_scheduler(engine: _SchedulerProtocol) -> None:
    """Inject the SchedulerEngine (called from gateway boot)."""
    global _scheduler
    _scheduler = engine


def set_channel_manager_ref(ref: Any) -> None:
    """Inject a ``() -> ChannelManager | None`` accessor (from gateway boot)."""
    global _channel_manager_ref
    _channel_manager_ref = ref


def set_gateway_config(config: object) -> None:
    """Inject the GatewayConfig (called from gateway boot)."""
    global _gateway_config
    _gateway_config = config


def scheduler_available() -> bool:
    return _scheduler is not None


def gateway_config_available() -> bool:
    return _gateway_config is not None


# ---------------------------------------------------------------------------
# cron
# ---------------------------------------------------------------------------


def _coerce_tool_schedule(
    schedule: Any,
    *,
    tz: str = "",
) -> tuple[ScheduleKind, str, str]:
    """Validate the structured `schedule` param from the LLM tool call.

    Returns ``(ScheduleKind, schedule_value, schedule_tz)`` ready for
    ``add_job(schedule_kind=..., schedule_value=..., schedule_tz=...)``.

    Raises ``SafeToolError`` whose message names the offending field and shows
    the accepted shape so the model can self-correct on the next turn. The
    message is rendered verbatim, without the secret-redaction pass a plain
    ``ToolError`` message goes through.
    """
    if not isinstance(schedule, dict):
        raise SafeToolError(
            "schedule must be an object with shape "
            "{kind: 'cron'|'every'|'at', ...}; "
            f"got {type(schedule).__name__}"
        )
    try:
        return coerce_schedule_from_params({"schedule": schedule, "tz": tz})
    except ValueError as exc:
        raise SafeToolError(str(exc)) from exc


def _cron_job_agent_id(job: Any) -> str:
    """Return the profile that owns a scheduled job."""
    payload = getattr(job, "payload", None)
    return payload_agent_id(payload if isinstance(payload, dict) else None, "main")


def _operator_caller(ctx: Any) -> bool:
    """True when the call speaks for the operator's own CLI or Web session.

    Scripts, elevated tool policies and delegation hand an unattended job a
    real shell or other sessions, so every path that creates, inherits, or
    edits one is gated on the same answer. The envelope kind is not enough: a
    turn a channel sender queued onto a console session runs in that
    session's WEB envelope with the sender's ceiling, and is not the owner
    (:func:`agentos.tools.authority.operator_caller`).

    Your own direct message is not counted here yet, nor a turn it queued on a
    console session: it asks before each warned command
    (``permissions.owner_dm_mode = "on"``), and a job it scheduled would run
    them later with nobody asked. Its jobs keep the chat rules.
    """
    from agentos.tools.authority import OWNER_DM_REQUESTER, operator_caller, owner_dm

    if not operator_caller(ctx) or owner_dm(ctx):
        return False
    ceiling = getattr(ctx, "authority_ceiling", None)
    return ceiling is None or ceiling.caller_kind != OWNER_DM_REQUESTER


def _owner_dm_caller(ctx: Any) -> bool:
    """True for a turn you started in your own direct message, and only that turn.

    It may give a job delegation and pick the agent it runs as, and may elevate
    it only as far as :func:`agentos.permissions.owner_dm_cron_elevation` allows
    (your direct message's own unattended reach). Work it queued, woke or spawned
    is not this turn (:func:`agentos.tools.authority.owner_dm`) and keeps the chat
    rules, however many hops on.
    """
    from agentos.tools.authority import owner_dm

    return owner_dm(ctx)


def _owner_caller(ctx: Any) -> bool:
    """Your console, or your own direct message: who may run a job as another agent."""
    return _operator_caller(ctx) or _owner_dm_caller(ctx)


def _chain_root(ctx: Any) -> str | None:
    """How a subagent's chain started, when you started it yourself; else ``None``.

    ``"console"`` or ``"owner_dm"`` (:func:`agentos.tools.authority.rooted_subagent`).
    Such a subagent schedules and manages jobs under the rules of that root: the
    grants your console or your direct message could give, on the jobs it or its
    chain created (:func:`_chain_owns_job`). It is neither :func:`_operator_caller`
    nor :func:`_owner_dm_caller`: scripts, another channel as the destination and
    a job bound to a session stay your own turn's to set.
    """
    from agentos.tools.authority import rooted_subagent

    return rooted_subagent(ctx)


def _console_chain(ctx: Any) -> bool:
    from agentos.tools.authority import CONSOLE_ROOT

    return _chain_root(ctx) == CONSOLE_ROOT


def _owner_dm_chain(ctx: Any) -> bool:
    from agentos.tools.authority import OWNER_DM_ROOT

    return _chain_root(ctx) == OWNER_DM_ROOT


def _requested_by_agent(job: Any) -> str:
    """The agent whose subagent created *job*, or ``""`` for any other job."""
    from agentos.session.keys import is_subagent_key, parse_agent_id

    creator = str(getattr(job, "creator_session_key", "") or "")
    return parse_agent_id(creator) if creator and is_subagent_key(creator) else ""


async def _chain_owns_job(ctx: Any, job: Any) -> bool:
    """Whether a subagent's own agent, or a session it started, created *job*.

    The job's creator session is the record (the scheduler writes it, no caller
    does): a subagent session of this turn's agent, or one this turn's session
    spawned, however deep.
    """
    from agentos.session.keys import normalize_agent_id
    from agentos.tools.builtin.sessions import _get_session_manager, _session_in_caller_scope

    requested_by = _requested_by_agent(job)
    if not requested_by:
        return False
    if requested_by == normalize_agent_id(str(getattr(ctx, "agent_id", "") or "")):
        return True
    try:
        mgr = _get_session_manager()
    except ToolError:
        return False
    return await _session_in_caller_scope(
        mgr, ctx, str(job.creator_session_key), legacy_parent=False
    )


def _console_took_over(job: Any) -> str | None:
    """What you set on a subagent-created *job* from the console that no subagent
    could have, or ``None``.

    An elevation above ``bypass``, or a channel or webhook as the destination:
    no chain can give a job either, so a job that has one was changed by you
    since, and is yours alone from then on.
    """
    from agentos.permissions import cron_tool_policy_elevated

    elevation = cron_tool_policy_elevated(getattr(job, "tool_policy", None))
    if elevation and elevation != "bypass":
        return (
            f"this job was elevated to '{elevation}' from the AgentOS console, above what "
            "a subagent may give"
        )
    mode = _enum_value(getattr(getattr(job, "delivery", None), "mode", ""))
    if mode in (DeliveryMode.CHANNEL.value, DeliveryMode.WEBHOOK.value):
        return (
            "this job was pointed at a destination of your choosing from the AgentOS "
            "console, one a subagent may not choose"
        )
    return None


async def _require_chain_job(ctx: Any, job: Any, verb: str) -> None:
    """Refuse a subagent *verb* a job its agent and its chain did not create,
    or one you changed from the console since (:func:`_console_took_over`)."""
    if _chain_root(ctx) is None:
        return
    if not await _chain_owns_job(ctx, job):
        raise SafeToolError(
            f"{verb} this cron job is not this subagent's to do: neither this agent nor an "
            "agent it started created it. A subagent can read every job (list, get) and "
            "change, run or remove the ones it or its chain created; the rest are changed "
            "from the AgentOS console"
        )
    taken_over = _console_took_over(job)
    if taken_over is not None:
        raise SafeToolError(
            f"{verb} this cron job is no longer this subagent's to do: {taken_over}. It "
            "is changed, run and removed from the console"
        )


def _chain_grant_refusal(ctx: Any) -> str | None:
    """Why a subagent may not give a job a shell or a coding harness, or ``None``.

    A job's shell and a harness run on the host, outside any confinement, so a
    subagent that is confined itself, or whose tool policy withholds a shell or
    file writes, cannot schedule one (``acp_spawn.acp_drive_refusal``).
    """
    from agentos.tools.builtin.acp_spawn import acp_drive_refusal

    return acp_drive_refusal(ctx)


def _check_chain_may_drive_grant(ctx: Any, tool_policy: Any, verb: str) -> None:
    """Refuse a subagent *verb* a job with a shell or a harness it could not give.

    Rewriting or firing such a job drives that shell or harness, so a subagent
    that could not schedule one (:func:`_chain_grant_refusal`) may do neither.
    """
    from agentos.permissions import cron_tool_policy_elevated

    if _chain_root(ctx) is None:
        return
    if not cron_tool_policy_elevated(tool_policy) and _policy_acp(tool_policy) is None:
        return
    refusal = _chain_grant_refusal(ctx)
    if refusal is not None:
        raise SafeToolError(
            f"{verb} a cron job with a shell or a coding-harness grant is unavailable to "
            f"this subagent: {refusal}"
        )


async def _check_chain_reaches_agent(ctx: Any, caller_agent_id: str, agent_id: str) -> None:
    """A subagent addresses another agent's jobs only if it may delegate to that agent."""
    from agentos.tools.builtin.sessions import _check_cross_agent, _get_session_manager

    try:
        mgr: Any = _get_session_manager()
    except ToolError:
        mgr = None
    try:
        await _check_cross_agent(
            mgr,
            ctx,
            caller_agent_id=caller_agent_id,
            target_agent_id=agent_id,
            verb="schedule for",
        )
    except ToolError as exc:
        raise SafeToolError(str(exc)) from exc


def _dm_owns_job(ctx: Any, job: Any) -> bool:
    """True when your own direct message is touching a job it created.

    Such a job never runs above what your direct message may do unattended, so
    running, editing or removing it from there is no console decision. A
    subagent in a chain your direct message started counts the same way.
    """
    from agentos.permissions import cron_tool_policy_owner_dm

    return (_owner_dm_caller(ctx) or _owner_dm_chain(ctx)) and cron_tool_policy_owner_dm(
        getattr(job, "tool_policy", None)
    )


def _owner_dm_elevation_cap() -> str | None:
    from agentos.permissions import (
        configured_default_elevated,
        configured_owner_dm_mode,
        owner_dm_cron_elevation,
    )

    return owner_dm_cron_elevation(
        configured_owner_dm_mode(_gateway_config),
        configured_default_elevated(_gateway_config),
    )


def _check_console_turn_elevation(ctx: Any, tool_policy: Any) -> None:
    """Refuse a job mode above the one the console turn asking for it runs at.

    The turn is yours, but the tool call is the model's: a session in Ask must
    not schedule an Auto job, nor one in Auto a Bypass job, and so act through
    the job on what it would have had to ask you about. You give a job a
    higher mode yourself (``agentos cron add --mode``, or the job editor).
    """
    from agentos.permissions import cron_tool_policy_elevated
    from agentos.tools.authority import context_elevated

    if ctx is None:
        return
    requested = cron_tool_policy_elevated(tool_policy)
    if requested is None:
        return
    own = context_elevated(ctx)
    if own is None:
        # The sandboxed posture has no permission mode: a job's mode is then a
        # grant of its own, as it was before the modes.
        return
    if _ELEVATION_RANK.get(requested, 0) > _ELEVATION_RANK.get(own, 0):
        from agentos.permission_modes import public_mode_name

        raise SafeToolError(
            f"a job cannot run at a higher permission mode "
            f"({public_mode_name(requested)}) than this session "
            f"({public_mode_name(own) or 'none'}). Give it that mode yourself: "
            "agentos cron add/update --mode, or the job editor in the console."
        )


def _check_owner_dm_elevation(ctx: Any, tool_policy: Any) -> None:
    """Refuse a requested job elevation the caller may not give.

    Only your own direct message gets past this, and only up to what it may do
    unattended: a scheduled run has nobody to press Approve. A subagent in a
    chain you started gets what that root could give, ``bypass`` at most.
    """
    from agentos.permissions import cron_tool_policy_elevated

    requested = cron_tool_policy_elevated(tool_policy)
    root = _chain_root(ctx)
    if root is not None:
        # A subagent in a chain you started: what its root could give, never
        # 'full', and nothing a confined subagent could not do itself.
        refusal = _chain_grant_refusal(ctx)
        if refusal is not None:
            raise SafeToolError(f"tool_policy.elevated is unavailable to this subagent: {refusal}")
        if requested != "bypass":
            raise SafeToolError(
                f"a job from a subagent can be elevated to 'bypass' at most; "
                f"'{requested}' is set from the AgentOS console"
            )
        if _console_chain(ctx):
            return
    elif not _owner_dm_caller(ctx):
        raise SafeToolError("tool_policy.elevated requires an interactive CLI or Web caller")
    if requested != "bypass":
        raise SafeToolError(
            f"a job from your own direct message can be elevated to 'bypass' at most; "
            f"'{requested}' is set from the AgentOS console"
        )
    if root is None:
        # The chat's own mode right now (``/permissions ask`` in this session),
        # not only what the config would let it have: a turn that asks you
        # before each change must not schedule a job that does not.
        from agentos.tools.authority import context_elevated

        own = context_elevated(ctx) or "off"
        if _ELEVATION_RANK.get(requested, 0) > _ELEVATION_RANK.get(own, 0):
            raise SafeToolError(
                "a job from your own direct message cannot run at a higher permission "
                "mode than this chat has now (it asks you first: /permissions ask). "
                "Type /permissions auto here first, or set the job's mode from the "
                "AgentOS console"
            )
    if _owner_dm_elevation_cap() != "bypass":
        raise SafeToolError(
            "a job from your own direct message cannot be elevated here: your direct "
            "message asks before each warned command (or runs sandboxed), and a scheduled "
            "run has nobody to ask. Leave elevation off (the job gets no shell, and "
            "delegation still works), set it from the AgentOS console, or set "
            "permissions.owner_dm_mode = 'bypass'"
        )


_ACP_GRANT_OWNER_ONLY = (
    "tool_policy.acp (a coding-harness grant) is the gateway owner's decision: set it from "
    "the AgentOS console, with `agentos cron add|update --acp` in your own terminal, or in "
    "your own direct message"
)


def _policy_acp(tool_policy: Any) -> Any:
    """The raw ``acp`` value of a policy when it asks for a grant, else ``None``."""
    value = tool_policy.get("acp") if isinstance(tool_policy, dict) else None
    return value or None


def _check_acp_grant(ctx: Any, tool_policy: Any) -> None:
    """Refuse a requested coding-harness grant the caller may not give, or a bad one.

    Yours alone: your console (never a connection the gateway knows is an
    agent's) or your own direct message, and from there only a mode that
    direct message could run unattended itself (``owner_dm_acp_modes``). A
    subagent in a chain you started gives what that root could, unless it could
    not drive a harness itself (:func:`_chain_grant_refusal`).
    """
    from agentos.permissions import (
        configured_default_elevated,
        configured_owner_dm_mode,
        normalize_cron_acp,
        owner_dm_acp_modes,
    )
    from agentos.tools.job_grants import unknown_harnesses

    if _policy_acp(tool_policy) is None:
        return
    root = _chain_root(ctx)
    if root is not None:
        refusal = _chain_grant_refusal(ctx)
        if refusal is not None:
            raise SafeToolError(f"tool_policy.acp is unavailable to this subagent: {refusal}")
    elif not _owner_caller(ctx) or getattr(ctx, "agent_connection", False):
        raise SafeToolError(_ACP_GRANT_OWNER_ONLY)
    try:
        grant = normalize_cron_acp(tool_policy["acp"])
    except ValueError as exc:
        raise SafeToolError(str(exc)) from exc
    if grant is None:
        return
    unknown = unknown_harnesses(getattr(_gateway_config, "acp", None), grant["agents"])
    if unknown:
        raise SafeToolError(
            f"tool_policy.acp: unknown coding harness {', '.join(unknown)}: not a built-in "
            "harness and no [acp.agents.<id>] entry"
        )
    if _operator_caller(ctx) or _console_chain(ctx):
        return
    allowed = owner_dm_acp_modes(
        configured_owner_dm_mode(_gateway_config), configured_default_elevated(_gateway_config)
    )
    if grant["permission_mode"] not in allowed:
        offered = ", ".join(sorted(allowed)) or "none"
        raise SafeToolError(
            f"a job from your own direct message cannot fix a harness to "
            f"'{grant['permission_mode']}' here: nobody answers a scheduled run, so it gets "
            f"only what your direct message does without asking (available here: {offered}). "
            "Set it from the AgentOS console, or set permissions.owner_dm_mode = 'bypass'"
        )


def _with_dm_acp_default(ctx: Any, tool_policy: Any) -> Any:
    """*tool_policy* with the harness mode a direct message's job gets when it names none.

    A grant without ``permission_mode`` means ``approve-all``. Your direct message
    under ``permissions.owner_dm_mode = "on"`` may not give that (it asks you
    first, and a scheduled run has nobody to ask), so there the unnamed mode is
    ``approve-reads``, as it was: a grant that worked keeps working. A mode the
    caller names is checked as given (:func:`_check_acp_grant`).
    """
    from agentos.permissions import (
        configured_default_elevated,
        configured_owner_dm_mode,
        owner_dm_acp_modes,
    )

    acp = _policy_acp(tool_policy)
    if not isinstance(acp, dict) or "permission_mode" in acp or "permissionMode" in acp:
        return tool_policy
    if _operator_caller(ctx) or _console_chain(ctx):
        return tool_policy
    allowed = owner_dm_acp_modes(
        configured_owner_dm_mode(_gateway_config), configured_default_elevated(_gateway_config)
    )
    if "approve-all" in allowed or "approve-reads" not in allowed:
        return tool_policy
    return {**tool_policy, "acp": {**acp, "permission_mode": "approve-reads"}}


def _resolve_job_agent(ctx: Any, agent_id: str | None, caller_agent_id: str) -> str:
    """The profile a call addresses: the caller's own, or one you named.

    Naming another agent is yours alone (your console or your own direct
    message), and the agent has to be one the gateway config declares. A
    subagent in a chain you started may name one it may delegate to
    (:func:`_check_chain_reaches_agent`, checked by the caller).
    """
    from agentos.session.keys import normalize_agent_id

    requested = str(agent_id or "").strip()
    if not requested or ctx is None:
        return caller_agent_id
    requested = normalize_agent_id(requested)
    if requested == caller_agent_id:
        return caller_agent_id
    if not _owner_caller(ctx) and _chain_root(ctx) is None:
        raise SafeToolError(
            "agent_id is only accepted from your AgentOS console or your own direct "
            "message; a job created here runs as this agent"
        )
    known = {"main"}
    for entry in getattr(_gateway_config, "agents", None) or []:
        if getattr(entry, "enabled", True) and getattr(entry, "id", ""):
            known.add(normalize_agent_id(str(entry.id)))
    if _gateway_config is None or requested not in known:
        raise SafeToolError(
            f"agent_id '{requested}' is not a configured agent; configured agents: "
            + ", ".join(sorted(known))
        )
    return requested


async def _check_cron_target_session(ctx: Any, session_key: str) -> None:
    """A job bound to another session queues turns there, like ``sessions_send``.

    So ``[session_access]`` decides which sessions it may name, with the same
    check and refusal ``sessions_send`` gives.
    """
    from agentos.tools.builtin.sessions import session_access_denial

    denial = await session_access_denial(session_key, ctx=ctx)
    if denial is not None:
        raise SafeToolError(f"cron cannot target session '{session_key}' from here: {denial}")


async def _check_stored_cron_session(ctx: Any, job: Any, job_id: str) -> None:
    """Refuse touching a job whose bound session ``[session_access]`` hides.

    Changing, running, toggling or removing a bound job drives turns on that
    session, so it needs the same reach as naming the session. The refusal is
    the one for a missing job, so it does not confirm the session exists.
    """
    bound = str(getattr(job, "session_key", "") or "")
    if not bound:
        return
    from agentos.tools.builtin.sessions import session_access_denial

    if await session_access_denial(bound, ctx=ctx) is not None:
        raise SafeToolError(f"Job not found: {job_id}")


def _refuse_agent_connection_on_acp_job(ctx: Any, job: Any, verb: str) -> None:
    """Refuse a console turn sent over an agent's connection a harness-granted job.

    Such a turn runs in the console's envelope, but the gateway knows an agent
    (its token, its process, an exec window) sent it. It may not give the
    grant (:func:`_check_acp_grant`), so it may not rewrite, fire or delete a
    job that has it either.
    """
    if not getattr(ctx, "agent_connection", False):
        return
    if _policy_acp(getattr(job, "tool_policy", None)) is None:
        return
    raise SafeToolError(
        f"{verb} a cron job with a coding-harness grant is the gateway owner's to do; this "
        "turn was sent over an agent's connection"
    )


def _check_console_only_job(ctx: Any, job: Any, verb: str) -> None:
    """Refuse running or removing a script, elevated or delegating job off the console.

    Each is the gateway owner's console decision to create or edit; firing one now, or
    deleting it, from a chat (your own direct message included) is the same decision. A
    job your own direct message created is the exception there: it never runs above what
    that direct message may do.
    """
    _refuse_agent_connection_on_acp_job(ctx, job, verb)
    if _operator_caller(ctx):
        return
    from agentos.permissions import cron_tool_policy_delegation, cron_tool_policy_elevated

    payload = getattr(job, "payload", None)
    payload = payload if isinstance(payload, dict) else {}
    tool_policy = getattr(job, "tool_policy", None)
    kind = payload_kind(payload, getattr(job, "session_target", "isolated"))
    if payload_script(payload) or kind == SCRIPT_KIND:
        what = "a scheduled script"
    elif _dm_owns_job(ctx, job) or _console_chain(ctx):
        # A subagent in a chain your console started reaches this only for a
        # job its chain created (the caller checked: _require_chain_job).
        if verb == "running":
            _check_chain_may_drive_grant(ctx, tool_policy, verb)
        return
    elif (
        cron_tool_policy_elevated(tool_policy)
        and kind == AGENT_TURN_KIND
        and _owner_dm_caller(ctx)
        and not cron_tool_policy_delegation(tool_policy)
        and not (isinstance(tool_policy, dict) and tool_policy.get("acp"))
        and not _runs_above_owner_dm(tool_policy)
    ):
        # A console job whose only grant is a permission mode your direct message
        # may run at itself (every new console job has one: the mode you had when
        # you made it, never above Auto): yours to fire or delete from there.
        return
    elif cron_tool_policy_elevated(tool_policy):
        what = "an elevated cron job"
    elif cron_tool_policy_delegation(tool_policy):
        what = "a delegating cron job"
    elif isinstance(tool_policy, dict) and tool_policy.get("acp"):
        what = "a cron job with a coding-harness grant"
    elif (
        verb == "running"
        and kind == AGENT_TURN_KIND
        and _owner_dm_caller(ctx)
        and _runs_above_owner_dm(tool_policy)
    ):
        # A plain console job runs at cron_default_mode; firing it from your
        # direct message would run it above what that direct message may do.
        what = "a cron job elevated by cron_default_mode beyond your direct message's reach"
    else:
        return
    raise SafeToolError(
        f"{verb} {what} requires an interactive CLI or Web caller; do it from the AgentOS console"
    )


_ELEVATION_RANK = {"off": 0, "on": 1, "bypass": 2, "full": 3}


def _runs_above_owner_dm(tool_policy: Any) -> bool:
    """True when an agent_turn job's run would be elevated past your direct message's cap."""
    from agentos.permissions import configured_cron_default_elevated, normalize_cron_elevated

    try:
        mode = normalize_cron_elevated(
            tool_policy.get("elevated") if isinstance(tool_policy, dict) else None
        )
    except ValueError:
        mode = "off"
    if mode is None:
        mode = configured_cron_default_elevated(_gateway_config) or "off"
    cap = _owner_dm_elevation_cap() or "off"
    return _ELEVATION_RANK.get(mode, 0) > _ELEVATION_RANK.get(cap, 0)


def _delegating_caller(ctx: Any) -> bool:
    """True for a known caller that is not the operator's CLI/Web session.

    Work it schedules is bounded by its own authority. ``None`` is an
    embedding that called the tool without a context, not a chat turn.
    """
    return ctx is not None and not _operator_caller(ctx)


#: tool_policy keys that can only take tools away from a cron turn.
_NARROWING_POLICY_KEYS = frozenset(
    {"elevated", "deny", "workspace_write_deny_globs", "workspaceWriteDenyGlobs"}
)


def _policy_only_narrows(tool_policy: Any) -> bool:
    """True for a tool_policy that grants nothing: no profile/allow, no elevation."""
    from agentos.permissions import cron_tool_policy_elevated

    if not tool_policy:
        return True
    if not isinstance(tool_policy, dict):
        return False
    return set(tool_policy) <= _NARROWING_POLICY_KEYS and (
        cron_tool_policy_elevated(tool_policy) is None
    )


def _pinned_off(tool_policy: Any) -> bool:
    """True when a job's policy explicitly opts out of cron default elevation."""
    from agentos.permissions import normalize_cron_elevated

    if not isinstance(tool_policy, dict) or "elevated" not in tool_policy:
        return False
    try:
        return normalize_cron_elevated(tool_policy["elevated"]) == "off"
    except ValueError:
        return False


def _policy_deny(tool_policy: dict[str, Any]) -> set[str]:
    raw = tool_policy.get("deny") or []
    return {str(item) for item in ([raw] if isinstance(raw, str) else raw)}


_GLOB_POLICY_KEYS = ("workspaceWriteDenyGlobs", "workspace_write_deny_globs")


def _policy_globs(tool_policy: dict[str, Any]) -> list[str]:
    """The write-deny globs under either spelling of the key, in order."""
    globs: list[str] = []
    for key in _GLOB_POLICY_KEYS:
        raw = tool_policy.get(key) or []
        globs.extend(str(item) for item in ([raw] if isinstance(raw, str) else raw))
    return list(dict.fromkeys(globs))


def _owner_mode_job_policy(tool_policy: Any, ctx: Any) -> Any:
    """The policy of an agent_turn job you create at the console without naming a mode.

    It runs at the permission mode the session has now, never above Auto
    (``permissions.default_cron_elevation``). A policy that already says
    ``elevated`` (a mode, or ``off``) is left as it is.
    """
    from agentos.permissions import default_cron_elevation
    from agentos.tools.authority import context_elevated

    if isinstance(tool_policy, dict) and "elevated" in tool_policy:
        return tool_policy
    mode = default_cron_elevation(context_elevated(ctx)) if ctx is not None else None
    if mode is None:
        return tool_policy
    policy = dict(tool_policy) if isinstance(tool_policy, dict) else {}
    policy["elevated"] = mode
    return policy


def _creator_authority_policy(tool_policy: Any, ctx: Any) -> dict[str, Any]:
    """The policy an agent_turn job created or edited by a non-operator carries.

    A job runs unattended later. Without its own elevation its run gets no
    shell (the gateway's turn path never applies ``cron_default_mode``), but
    the pin keeps it that way: work a chat (or any non-operator turn)
    schedules must not run with more than that turn had, so elevation is
    pinned off and every tool the creator could not use is denied to the job
    as well.
    """
    from agentos.tools.authority import authority_from_context
    from agentos.tools.types import CRON_ELEVATED_ALLOW

    policy = dict(tool_policy) if isinstance(tool_policy, dict) else {}
    policy["elevated"] = "off"
    # Delegation is the operator's grant too: a job a chat created or edited
    # does not start subagents, whatever the job it was derived from carried.
    policy.pop("delegation", None)
    # And the browser, which can drive pages and the owner's Chrome.
    policy.pop("browser", None)
    # So is a coding-harness grant.
    policy.pop("acp", None)
    deny = _policy_deny(policy)
    authority = authority_from_context(ctx)
    if authority is not None:
        deny |= {
            name
            for name in CRON_ELEVATED_ALLOW
            if name in authority.denied_tools
            or (authority.allowed_tools is not None and name not in authority.allowed_tools)
        }
    if deny:
        policy["deny"] = sorted(deny)
    else:
        policy.pop("deny", None)
    # Nor may it write where the creator could not. One key, so an empty list
    # under the other spelling cannot shadow the stored globs.
    globs = _policy_globs(policy)
    if authority is not None:
        globs = list(dict.fromkeys([*globs, *authority.write_deny_globs]))
    for key in _GLOB_POLICY_KEYS:
        policy.pop(key, None)
    if globs:
        policy["workspace_write_deny_globs"] = globs
    return policy


#: tool_policy keys your own direct message may set beyond the narrowing ones.
#: Never ``requester``: the mark is proof the job was created there, so only
#: :func:`_owner_dm_job_policy` writes it.
_OWNER_DM_GRANT_KEYS = frozenset({"delegation", "elevated", "acp"})


def _owner_dm_policy_only_narrows(tool_policy: Any) -> bool:
    """True for a policy that grants nothing but delegation and (checked) elevation."""
    if not isinstance(tool_policy, dict):
        return _policy_only_narrows(tool_policy)
    return _policy_only_narrows(
        {key: value for key, value in tool_policy.items() if key not in _OWNER_DM_GRANT_KEYS}
    )


def _owner_dm_job_policy(tool_policy: Any, ctx: Any) -> dict[str, Any]:
    """The policy an agent_turn job created or edited from your own direct message carries.

    The chat floor first (:func:`_creator_authority_policy`: elevation off, every
    tool your direct message could not use denied, its write-deny globs kept), then
    what your direct message may give an unattended job: delegation, elevation
    up to :func:`_owner_dm_elevation_cap`, and a coding-harness grant in a mode
    it could run unattended itself. The job is marked as yours from your
    direct message, so every run is capped again by the mode in force then.
    """
    from agentos.permissions import (
        CRON_OWNER_DM_REQUESTER,
        CRON_REQUESTER_KEY,
        configured_default_elevated,
        configured_owner_dm_mode,
        cron_tool_policy_acp,
        cron_tool_policy_delegation,
        cron_tool_policy_elevated,
        owner_dm_acp_modes,
    )

    requested = cron_tool_policy_elevated(tool_policy)
    delegation = cron_tool_policy_delegation(tool_policy)
    acp_grant = cron_tool_policy_acp(tool_policy)
    policy = _creator_authority_policy(tool_policy, ctx)
    if requested is not None and requested == _owner_dm_elevation_cap():
        policy["elevated"] = requested
    if acp_grant is not None and acp_grant["permission_mode"] in owner_dm_acp_modes(
        configured_owner_dm_mode(_gateway_config), configured_default_elevated(_gateway_config)
    ):
        # Checked again at every run against the mode in force then (the route).
        policy["acp"] = acp_grant
    if delegation:
        _keep_delegation(policy, ctx)
    policy[CRON_REQUESTER_KEY] = CRON_OWNER_DM_REQUESTER
    return policy


def _keep_delegation(policy: dict[str, Any], ctx: Any) -> None:
    """Give *policy* delegation, minus the delegation tools the creator lacks."""
    from agentos.tools.authority import authority_from_context
    from agentos.tools.types import CRON_DELEGATION_EXTRA_ALLOW

    policy["delegation"] = True
    authority = authority_from_context(ctx)
    if authority is not None:
        denied = {
            name
            for name in CRON_DELEGATION_EXTRA_ALLOW
            if name in authority.denied_tools
            or (authority.allowed_tools is not None and name not in authority.allowed_tools)
        }
        if denied:
            policy["deny"] = sorted(_policy_deny(policy) | denied)


def _console_chain_job_policy(tool_policy: Any, ctx: Any) -> dict[str, Any]:
    """The policy an agent_turn job carries when a subagent in a chain your console
    started creates or edits it.

    The floor every non-operator job gets (:func:`_creator_authority_policy`:
    every tool the subagent could not use denied, its write-deny globs kept),
    then the grants your console could give: delegation, elevation up to
    ``bypass`` and a coding-harness grant, the last two only for a subagent
    that could drive a harness itself (:func:`_chain_grant_refusal`).
    """
    from agentos.permissions import (
        cron_tool_policy_acp,
        cron_tool_policy_delegation,
        cron_tool_policy_elevated,
    )

    requested = cron_tool_policy_elevated(tool_policy)
    delegation = cron_tool_policy_delegation(tool_policy)
    acp_grant = cron_tool_policy_acp(tool_policy)
    policy = _creator_authority_policy(tool_policy, ctx)
    if _chain_grant_refusal(ctx) is None:
        if requested == "bypass":
            policy["elevated"] = requested
        if acp_grant is not None:
            policy["acp"] = acp_grant
    if delegation:
        _keep_delegation(policy, ctx)
    return policy


def _enum_value(value: Any, default: str = "") -> str:
    return str(getattr(value, "value", value) or default)


def _webhook_origin(url: str) -> str:
    """Scheme + host of a webhook URL, without the secret-bearing path.

    A Slack/Discord/Teams webhook URL *is* the credential — the path is the
    secret. The model only needs to know where a job reports, so it gets the
    host and nothing that would let it re-post there.

    The path is not the only place a secret sits. Splitting on the first
    ``/`` kept everything the authority can carry: basic-auth userinfo
    (``https://key:token@host/x`` → ``https://key:token@host``), and, when the
    URL has no path at all, the query and fragment too
    (``https://host?token=secret`` came back whole). Parse the authority and
    rebuild it from the host and port alone, so nothing else can ride along.
    """
    parts = urlsplit(url if "://" in url else f"//{url}")
    try:
        port = parts.port
    except ValueError:
        # A non-numeric port is not something to raise over from a view
        # builder; treat the authority as unusable and fall through.
        port = None
    host = parts.hostname or ""
    if not host:
        # Unparseable. Return the leading token with every secret-bearing
        # separator cut, rather than handing back the original string.
        head = url.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        return head.rpartition("@")[2]
    if ":" in host:  # IPv6 literal: urlsplit strips the brackets.
        host = f"[{host}]"
    origin = f"{host}:{port}" if port else host
    return f"{parts.scheme}://{origin}" if parts.scheme else origin


def _expand_dev_policy(tool_policy: dict[str, Any]) -> dict[str, Any]:
    """``tool_policy`` with ``dev: true`` spelled out (``permissions.cron_dev_grants``)."""
    from agentos.permissions import cron_dev_grants
    from agentos.tools.job_grants import installed_harnesses

    dev = tool_policy.get("dev")
    policy = {k: v for k, v in tool_policy.items() if k != "dev"}
    if dev is True:
        policy.update(cron_dev_grants(policy, installed_harnesses(_gateway_config)))
    elif dev not in (False, None):
        raise SafeToolError("tool_policy.dev must be true or false")
    return policy


def _cron_delivery_view(delivery: Any) -> dict[str, Any]:
    """Shape a job's delivery routing for the model.

    A webhook's URL and token are credentials: their presence is reported and
    the host is named so a destination is recognisable, but nothing that could
    be replayed is disclosed.
    """
    if delivery is None:
        return {"mode": "none"}
    view: dict[str, Any] = {"mode": _enum_value(getattr(delivery, "mode", ""), "none")}
    for field in ("channel_name", "channel_id", "account_id", "thread_id"):
        value = str(getattr(delivery, field, "") or "")
        if value:
            view[field] = value
    webhook_url = str(getattr(delivery, "webhook_url", "") or "")
    if webhook_url:
        view["webhook_host"] = _webhook_origin(webhook_url)
        view["webhook_url_set"] = True
    if getattr(delivery, "webhook_token", ""):
        view["webhook_token_set"] = True
    if getattr(delivery, "best_effort", False):
        view["best_effort"] = True
    failure = getattr(delivery, "failure_destination", None)
    if failure is not None:
        view["failure_destination"] = _cron_delivery_view(failure)
    return view


def _delivery_targets_caller(delivery: Any, ctx: Any) -> bool:
    """True when a job's destination is one the caller can already write to.

    Inheriting or keeping a destination is a routing grant, not just a setting:
    without this, a channel user could clone an announcement job and have their
    own text delivered to the channel — or through the webhook credential — the
    original reported to. Operators are exempt; everyone else may only author
    content for the chat they are speaking in.
    """
    if delivery is None:
        return True
    if _enum_value(getattr(delivery, "mode", ""), "none") == DeliveryMode.WEBHOOK.value:
        return False
    if getattr(delivery, "webhook_url", "") or getattr(delivery, "webhook_token", ""):
        return False
    failure = getattr(delivery, "failure_destination", None)
    if failure is not None and not _delivery_targets_caller(failure, ctx):
        return False

    caller_channel = str(getattr(ctx, "channel_kind", "") or "") if ctx is not None else ""
    caller_id = str(getattr(ctx, "channel_id", "") or "") if ctx is not None else ""
    targets = [
        (
            str(getattr(delivery, "channel_name", "") or ""),
            str(getattr(delivery, "channel_id", "") or ""),
        )
    ]
    snapshot = getattr(delivery, "originating_reply_target", None)
    if snapshot is not None:
        targets.append(
            (
                str(getattr(snapshot, "channel_name", "") or ""),
                str(getattr(snapshot, "to", "") or ""),
            )
        )
    for channel_name, channel_id in targets:
        if not channel_name and not channel_id:
            continue
        if channel_name != caller_channel or channel_id != caller_id:
            return False
    return True


def _cron_job_view(job: Any) -> dict[str, Any]:
    """Every setting the model needs to describe a job or derive one from it.

    ``action=list`` deliberately stays thin; this is the full record, so a
    "clone it but change the prompt" request can be answered by reading the
    source rather than guessing at defaults.
    """
    from agentos.permissions import (
        cron_missing_grants,
        cron_tool_policy_acp,
        cron_tool_policy_delegation,
        cron_tool_policy_elevated,
        cron_tool_policy_owner_dm,
    )

    payload = job.payload if isinstance(getattr(job, "payload", None), dict) else {}
    session_target = getattr(job, "session_target", "")
    kind = payload_kind(payload, session_target)
    next_run_at = getattr(job, "next_run_at", None)
    last_run_at = getattr(job, "last_run_at", None)
    return {
        "job_id": job.id,
        "name": job.name,
        "status": _enum_value(getattr(job, "status", "")),
        "enabled": bool(getattr(job, "enabled", True)),
        "schedule": {
            "kind": _enum_value(getattr(job, "schedule_kind", "")),
            "value": str(getattr(job, "cron_expr", "") or ""),
        },
        "tz": str(getattr(job, "tz", "") or ""),
        "job_kind": kind,
        "task": "" if kind == SCRIPT_KIND else payload_text(payload, session_target),
        "script": payload_script(payload),
        "script_args": payload_args(payload),
        "workdir": payload_workdir(payload),
        "agent_id": _cron_job_agent_id(job),
        "session_target": _enum_value(session_target),
        "session_key": str(getattr(job, "session_key", "") or ""),
        "delivery": _cron_delivery_view(getattr(job, "delivery", None)),
        "tool_policy": dict(getattr(job, "tool_policy", None) or {}),
        "wake_mode": _enum_value(getattr(job, "wake_mode", ""), "now"),
        "timeout_seconds": float(getattr(job, "timeout_seconds", 600.0) or 600.0),
        "created_from": str(getattr(job, "creator_session_key", "") or ""),
        # The agent whose subagent created it (a chain you started), or "".
        "requested_by_agent": _requested_by_agent(job),
        "next_run_at": next_run_at.isoformat() if next_run_at is not None else "",
        "last_run_at": last_run_at.isoformat() if last_run_at is not None else "",
        # Only the job's own elevation: cron_default_mode never reaches a run.
        "elevated": cron_tool_policy_elevated(getattr(job, "tool_policy", None)) or "",
        "delegation": cron_tool_policy_delegation(getattr(job, "tool_policy", None)),
        # The coding harnesses its run may start and their fixed mode, or null.
        "acp": cron_tool_policy_acp(getattr(job, "tool_policy", None)),
        # Created from your own direct message: capped at what it may do unattended.
        "from_your_dm": cron_tool_policy_owner_dm(getattr(job, "tool_policy", None)),
        # What an agent_turn job cannot do with its grants (it still reports success).
        "missing_grants": cron_missing_grants(getattr(job, "tool_policy", None), kind),
    }


def _validate_kind_and_target(job_kind: str, session_target: str) -> None:
    """Reject the job_kind / session_target combinations the scheduler forbids."""
    if job_kind not in _VALID_JOB_KINDS:
        raise SafeToolError("job_kind must be reminder, system_event, agent_turn, or script")
    if session_target not in _VALID_SESSION_TARGETS:
        raise SafeToolError("session_target must be main, isolated, current, or session")
    if job_kind == SCRIPT_KIND and session_target == "main":
        raise SafeToolError("script jobs cannot use session_target=main")
    if job_kind == SYSTEM_EVENT_KIND and session_target != "main":
        raise SafeToolError("system_event jobs must use session_target=main")
    if job_kind == REMINDER_KIND and session_target == "main":
        raise SafeToolError("reminder jobs cannot use session_target=main")
    if job_kind == AGENT_TURN_KIND and session_target == "main":
        raise SafeToolError("agent_turn jobs cannot use session_target=main")


def _cron_run_item(run: Any) -> dict[str, Any]:
    """Shape one execution record for the model.

    ``summary`` is renamed to ``output`` because for a script job that field
    holds the script's literal stdout, not a description of it — a name that
    invites the model to quote it rather than paraphrase. ``delivery`` is
    included so the model can tell "this ran and told you" from "this ran and
    the output went nowhere", which reads identically from the job alone.
    """
    output = str(getattr(run, "summary", "") or "")
    truncated = len(output) > _CRON_RUN_OUTPUT_MAX_CHARS
    if truncated:
        output = output[:_CRON_RUN_OUTPUT_MAX_CHARS]
    started_at = getattr(run, "started_at", None)
    item: dict[str, Any] = {
        "started_at": started_at.isoformat() if started_at is not None else "",
        "success": bool(getattr(run, "success", False)),
        # ``deferred``: held back for a quota window, nothing ran.
        "status": run_status(run),
        "output": output,
        "delivery": str(getattr(run, "delivery_status", "") or ""),
    }
    if truncated:
        item["output_truncated"] = True
    error = getattr(run, "error", None)
    if error:
        item["error"] = str(error)
    return item


#: Delivery fields the tool accepts, in the snake_case the schema advertises and
#: the camelCase the RPC wire uses — a model that has seen `channelName` in a
#: cron listing should not have its call silently ignored.
_CRON_DELIVERY_ALIASES = {
    "channel_name": ("channel_name", "channelName", "channel"),
    "channel_id": ("channel_id", "channelId", "to"),
    "account_id": ("account_id", "accountId"),
    "thread_id": ("thread_id", "threadId"),
}

_CRON_DELIVERY_MODES = ("origin", "channel", "none")

#: Delivery features the CLI, Web UI, and RPC support that this tool does not.
#: Named explicitly so a model that copies a webhook block out of a cron listing
#: is told the field is unavailable here, rather than having it silently
#: dropped and its job announce somewhere else entirely.
_CRON_DELIVERY_UNSUPPORTED = {
    "webhook_url": "webhook delivery",
    "webhookUrl": "webhook delivery",
    "webhook_token": "webhook delivery",
    "webhookToken": "webhook delivery",
    "failure_destination": "a failure destination",
    "failureDestination": "a failure destination",
}


def _parse_cron_delivery(raw: Any) -> dict[str, Any] | None:
    """Normalize the tool's ``delivery`` argument, or ``None`` when omitted.

    Returns ``{"mode": ..., "channel_name": ..., ..., "best_effort": bool}``.
    Shape errors raise ``SafeToolError`` so the model is told what to fix rather
    than having its stated destination quietly dropped — the whole point of the
    parameter is that saying "post it to the ops group" has an effect.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SafeToolError("'delivery' must be an object")
    if not raw:
        return None

    for key, feature in _CRON_DELIVERY_UNSUPPORTED.items():
        if raw.get(key):
            raise SafeToolError(
                f"delivery.{key} is not available from the cron tool: {feature} "
                "is configured from the CLI, the Web UI, or the cron RPC"
            )

    parsed: dict[str, Any] = {}
    for field, aliases in _CRON_DELIVERY_ALIASES.items():
        value = ""
        for alias in aliases:
            candidate = raw.get(alias)
            if candidate:
                value = str(candidate).strip()
                break
        parsed[field] = value

    mode = str(raw.get("mode") or "").strip().lower()
    if not mode:
        # A model that fills in a recipient without naming a mode means
        # "send it there"; an otherwise empty object means nothing at all.
        mode = "channel" if parsed["channel_name"] else "origin"
    if mode not in _CRON_DELIVERY_MODES:
        raise SafeToolError(
            f"delivery.mode must be {', '.join(_CRON_DELIVERY_MODES)} (got '{mode}')"
        )
    if mode != "channel":
        # A destination that mode does not route to goes nowhere. Left to fall
        # through it would read as "deliver to the caller", quietly discarding
        # the recipient the user actually named — issue #310's own symptom,
        # reachable through the parameter meant to fix it. A bare channel_name
        # was already promoted to mode='channel' above, so the only way to land
        # here is an explicitly contradictory mode: nothing legitimate is lost
        # by refusing it.
        stray = [f for f in ("channel_name", "channel_id", "account_id", "thread_id") if parsed[f]]
        if stray:
            raise SafeToolError(
                f"delivery.{stray[0]} conflicts with delivery.mode='{mode}' — "
                "use mode='channel' to deliver to a named channel, or drop the "
                f"{stray[0]}"
            )
    elif not parsed["channel_name"]:
        raise SafeToolError("delivery.mode='channel' requires delivery.channel_name")

    parsed["mode"] = mode
    parsed["best_effort"] = bool(raw.get("best_effort") or raw.get("bestEffort") or False)
    return parsed


def _validate_cron_delivery_channel(channel_name: str) -> None:
    """Reject a channel that no adapter is registered for.

    ``validate_channel_target`` checks the *recipient*'s shape; nothing checked
    the channel itself, so a plausible-looking typo (``slak``) saved cleanly and
    then failed every single fire with "no adapter is registered". The model is
    the most likely source of that name, so the list of real ones is worth
    spending a few tokens on.

    The name checked is the *configured channel name*, which is usually the
    adapter type (``telegram``) but is whatever the operator called the entry.
    Silent when no manager is reachable — in a CLI process without channels
    this is unknowable, not invalid.
    """
    if _channel_manager_ref is None:
        return
    try:
        manager = _channel_manager_ref()
        if manager is None:
            return
        known = [str(name) for name, _ in manager.items()]
    except Exception:  # noqa: BLE001 - channel manager absent or mid-boot
        return
    if channel_name in known:
        return
    if not known:
        # A live manager with nothing in it is a real answer, not a missing one:
        # no channel delivery can succeed at all.
        raise SafeToolError("no channels are configured, so a cron job cannot deliver to one")
    raise SafeToolError(
        f"no channel named '{channel_name}' is configured; available: {', '.join(sorted(known))}"
    )


def _cron_delivery_summary(config: Any) -> dict[str, Any]:
    """The destination of a saved job, in the same words the tool accepts."""
    if config is None:
        return {"mode": "none"}
    mode = getattr(config, "mode", None)
    summary: dict[str, Any] = {
        "mode": getattr(mode, "value", None) or str(mode or "none"),
    }
    for field in ("channel_name", "channel_id", "account_id", "thread_id"):
        value = str(getattr(config, field, "") or "")
        if value:
            summary[field] = value
    if getattr(config, "best_effort", False):
        summary["best_effort"] = True
    return summary


async def _cron_update_delivery(
    override: dict[str, Any],
    target_job: Any,
    ctx: Any,
    caller_session_key: str,
    session_target: str,
    *,
    origin: DeliveryConfig | None = None,
) -> DeliveryConfig:
    """The delivery config an ``action=update`` repoint should persist.

    *origin* is what ``mode='origin'`` means for a caller whose own session has
    no chat behind it (a subagent: :func:`_chain_delivery`).

    ``ws_topic`` is per-job, not per-destination, so it is carried across the
    move: dropping it would orphan every websocket subscriber already watching
    the job. A failure destination cannot be set from the tool, so whatever the
    job carries survives the edit rather than being silently cleared.
    """
    existing = getattr(target_job, "delivery", None)
    ws_topic = str(getattr(existing, "ws_topic", "") or "") or f"cron:{target_job.id}"
    mode = override["mode"]

    config: DeliveryConfig
    if mode == "none":
        config = DeliveryConfig(mode=DeliveryMode.NONE, ws_topic=ws_topic)
    elif mode == "channel":
        config = DeliveryConfig(
            mode=DeliveryMode.CHANNEL,
            channel_name=override["channel_name"],
            channel_id=override["channel_id"],
            account_id=override["account_id"],
            thread_id=override["thread_id"],
            ws_topic=ws_topic,
        )
    elif origin is not None:
        config = origin
        config.ws_topic = ws_topic
    else:
        # mode='origin' means "report back to the conversation asking for this",
        # which is the calling session — the same inference a bare add makes.
        from agentos.scheduler.delivery import infer_delivery

        config = await infer_delivery(
            session_storage=_session_storage_or_none(),
            session_key=caller_session_key,
            user_overrides=None,
        )
        config.ws_topic = ws_topic
        if (
            config.mode == DeliveryMode.NONE
            and ctx is not None
            and getattr(ctx, "channel_kind", None)
        ):
            # Session storage has no routing target yet (a fresh session before
            # last_channel was written); the live context still knows one.
            config.mode = DeliveryMode.ORIGIN
            config.channel_name = ctx.channel_kind or ""
            config.channel_id = ctx.channel_id or ""
        if (
            config.mode == DeliveryMode.ORIGIN
            and config.channel_name
            and config.originating_reply_target is None
        ):
            config.originating_reply_target = ReplyTargetSnapshot(
                channel_name=config.channel_name,
                channel_type=config.channel_name,
                to=config.channel_id,
                account_id=config.account_id,
                thread_id=config.thread_id,
            )
        if session_target == "main":
            # Persistence forces NONE for main; the snapshot is what pins the
            # reply target, so it is the only part worth keeping.
            config = DeliveryConfig(
                mode=DeliveryMode.NONE,
                ws_topic=ws_topic,
                originating_reply_target=config.originating_reply_target,
            )

    if override["best_effort"]:
        config.best_effort = True
    if existing is not None and getattr(existing, "failure_destination", None) is not None:
        config.failure_destination = existing.failure_destination
    return config


async def _chain_delivery(ctx: Any) -> DeliveryConfig:
    """Where a job a subagent created reports.

    A subagent's own session has no chat behind it. In a chain your direct
    message started, the job reports to that chat, read off that session's own
    row (nothing is inferred from another session); in a chain your console
    started it reports nowhere, and its result stays in the run history.
    """
    from agentos.tools.authority import root_session

    storage = _session_storage_or_none()
    root_key = root_session(ctx)
    if _owner_dm_chain(ctx) and root_key and storage is not None:
        try:
            node = await storage.get_session(root_key)
        except Exception:  # noqa: BLE001 - no row: the job reports nowhere
            node = None
        channel = str(getattr(node, "last_channel", "") or "")
        to = str(getattr(node, "last_to", "") or "")
        if channel and to:
            account_id = str(getattr(node, "last_account_id", "") or "")
            thread_id = str(getattr(node, "last_thread_id", "") or "")
            return DeliveryConfig(
                mode=DeliveryMode.ORIGIN,
                channel_name=channel,
                channel_id=to,
                account_id=account_id,
                thread_id=thread_id,
                originating_reply_target=ReplyTargetSnapshot(
                    channel_name=channel,
                    channel_type=channel,
                    to=to,
                    account_id=account_id,
                    thread_id=thread_id,
                ),
            )
    return DeliveryConfig(mode=DeliveryMode.NONE)


def _session_storage_or_none() -> Any:
    """The session store ``infer_delivery`` reads, or ``None`` when unavailable."""
    try:
        from agentos.tools.builtin.sessions import _get_session_manager

        mgr = _get_session_manager()
    except Exception:  # noqa: BLE001 - no session manager wired: inference is optional
        return None
    return getattr(mgr, "_storage", mgr)


@tool(
    name="cron",
    description=(
        "Create, list, inspect, edit, remove, or trigger scheduled cron jobs. "
        "To change an existing job, use action=update with its job_id — never "
        "remove it and add a replacement, which loses its kind, timezone, tool "
        "policy, and delivery target. To make a second job like an existing one, "
        "use action=add with clone_from=<job_id>: the clone inherits every "
        "setting of the source and overrides only the fields you pass, and the "
        "source keeps running. Read a job's full settings first with action=get; "
        "action=list is a summary only. "
        "Use action=runs to answer any question about what a job actually did — "
        "its recent runs with the output each one produced, whether it succeeded, "
        "and where that output was delivered. For a script job the run output is "
        "the script's stdout, and run history is the only place it is recorded, "
        "so answer from action=runs rather than guessing what a schedule produced. "
        "Use this tool (NOT exec_command or background_process) for any recurring/timed "
        "task scheduling or reminders. Translate any natural language into the "
        "structured schedule shape yourself; the tool will not parse free-form text. "
        "For proactive reminders, including reminders phrased as 'this/current "
        "session', use job_kind=reminder and session_target=isolated so the "
        "scheduled run delivers static text without invoking the agent/model "
        "chain or adding a fake user turn to the visible conversation. Use "
        "job_kind=system_event and session_target=main only for internal "
        "main-session events. "
        "For recurring background agent tasks such as 'every morning summarize "
        "yesterday's emails', use job_kind=agent_turn with session_target=isolated. "
        "Channel users can create reminders and tasks bound to the calling channel. "
        "From your own direct message you can also create a job that delegates to "
        "subagents (tool_policy.delegation) and runs as another configured agent "
        "(agent_id), delivered back to that direct message. "
        "List, remove, and run operate on all jobs in the current profile, regardless "
        "of which connected session created them."
    ),
    params={
        "action": {
            "type": "string",
            "description": "Action: list, add, get, update, remove, run, runs",
        },
        "schedule": {
            "type": "object",
            "description": (
                "Structured schedule. Choose one shape. "
                "Do not pass human language in schedule; translate it before the tool call. "
                "Examples: "
                "for '每5分钟提醒我喝水' call schedule={kind:'cron', expr:'*/5 * * * *'}, "
                "job_kind='reminder', session_target='isolated'; "
                "for '45分钟后提醒我' call "
                "schedule={kind:'at', at:'<now+45min as ISO-8601 with timezone>'}; "
                "for '每30秒打印一次' call schedule={kind:'every', every_seconds:30}; "
                "for 'every weekday at 9 AM Shanghai time' call "
                "schedule={kind:'cron', expr:'0 9 * * 1-5', tz:'Asia/Shanghai'}."
            ),
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["cron", "every", "at"],
                },
                "expr": {
                    "type": "string",
                    "description": "5-field POSIX cron (kind=cron)",
                },
                "tz": {
                    "type": "string",
                    "description": "Optional IANA timezone (kind=cron)",
                },
                "every_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Interval in seconds (kind=every)",
                },
                "at": {
                    "type": "string",
                    "description": "ISO-8601 with timezone (kind=at)",
                },
            },
            "required": ["kind"],
        },
        "task": {
            "type": "string",
            "description": (
                "Message to execute on trigger (required for add; on update it "
                "replaces the job's prompt and leaves every other setting alone)"
            ),
        },
        "name": {
            "type": "string",
            "description": (
                "Display name for the job. Defaults to the task text on add; pass "
                "it to keep a readable name independent of the prompt, or on "
                "update to rename a job without touching what it does."
            ),
        },
        "clone_from": {
            "type": "string",
            "description": (
                "Job ID to copy on add. The new job inherits the source's tz, "
                "job_kind, session_target, delivery target, tool_policy, "
                "wake_mode, script, and schedule; anything you pass alongside "
                "overrides that field. The source job is left untouched."
            ),
        },
        "enabled": {
            "type": "boolean",
            "description": (
                "Enable or disable a job. update only — a new job always starts "
                "enabled, including a clone of a disabled one."
            ),
        },
        "job_kind": {
            "type": "string",
            "description": (
                "Use reminder for static user-facing reminders; it does not call "
                "the model. Use agent_turn only for scheduled background tasks "
                "that need the agent/model to work. Use system_event only for "
                "internal main-session events. Use script to run an existing "
                "script on schedule and deliver its stdout — no LLM, no tokens; "
                "it requires the script parameter and an interactive CLI or Web "
                "caller."
            ),
            "enum": ["reminder", "system_event", "agent_turn", "script"],
        },
        "script": {
            "type": "string",
            "description": (
                "File under ~/.agentos/scripts/ to run. Relative path only; "
                ".sh/.bash run under bash, anything else under python. With "
                "job_kind='script' it IS the job: stdout is delivered verbatim, "
                "empty stdout stays silent, a non-zero exit is a failure. With "
                "job_kind='agent_turn' it is a pre-run collector: its stdout is "
                "given to the agent as context, and no output means the turn is "
                "skipped entirely. Either way it needs an interactive CLI or Web "
                "caller. Subdirectories are allowed, and '{job_id}' anywhere in "
                "the path is replaced with the created job's own id — use it to "
                "give a job its own directory in one call, then write the file "
                "to the 'script_path' the result reports."
            ),
        },
        "script_args": {
            "type": "array",
            "items": {"type": "string"},
            "description": ("Arguments passed to 'script' as argv. Never shell-interpreted."),
        },
        "workdir": {
            "type": "string",
            "description": (
                "Optional working directory for 'script' (defaults to the script's own "
                "directory; a relative path is resolved against it)."
            ),
        },
        "session_target": {
            "type": "string",
            "description": (
                "Target session mode for add and update. Use main for internal system "
                "events, "
                "isolated for proactive reminders that should deliver back to the "
                "caller, current only when the user explicitly wants the scheduled "
                "run to continue the current transcript as a conversation, or session "
                "with target_session_key for a named session."
            ),
            "enum": ["main", "isolated", "current", "session"],
        },
        "target_session_key": {
            "type": "string",
            "description": "Named session key when session_target=session.",
        },
        "job_id": {
            "type": "string",
            "description": "Job ID (required for get, update, remove, run, and runs)",
        },
        "limit": {
            "type": "integer",
            "description": (
                f"How many recent runs to return for action=runs "
                f"(default {_CRON_RUNS_DEFAULT_LIMIT}, max {_CRON_RUNS_MAX_LIMIT})."
            ),
            "minimum": 1,
            "maximum": _CRON_RUNS_MAX_LIMIT,
            "default": _CRON_RUNS_DEFAULT_LIMIT,
        },
        "agent_id": {
            "type": "string",
            "description": (
                "Another configured agent to run the job as, or whose jobs to list, "
                "get, update, remove or run (e.g. a team coordinator such as 'cmo'). "
                "Omit it for the agent you are. Only your AgentOS console or your own "
                "direct message may name another agent; such a job uses "
                "session_target=isolated and still delivers back here."
            ),
        },
        "wake_mode": {
            "type": "string",
            "description": (
                "Main-session heartbeat mode: now runs one "
                "heartbeat immediately; next-heartbeat only queues a wake. "
                "Defaults to now on add; omit it on update to leave the job's "
                "mode alone."
            ),
            "enum": ["now", "next-heartbeat"],
        },
        "tool_policy": {
            "type": "object",
            "description": (
                "Optional per-job cron tool policy with profile, allow, also_allow, and "
                "deny. profile must be one of: coding, full, memory_only, messaging, "
                "minimal — omit it to inherit the caller's tools rather than guessing a "
                "name. May also carry elevated: 'bypass' to let the job run shell-based "
                "skills unattended, and delegation: true to let the job start subagents "
                "(sessions_spawn) and wait for them inside its run; only an interactive CLI "
                "or Web caller may set either, except that your own direct message may set "
                "delegation, and elevated: 'bypass' only when permissions.owner_dm_mode is "
                "'bypass' (a scheduled run has nobody to approve a warned command). "
                "acp: {agents: [harness ids], permission_mode: 'approve-reads' | "
                "'approve-all' | 'deny-all'} lets the job's run start those ACP coding "
                "harnesses (sessions_spawn runtime='acp', in a managed worktree or an "
                "[acp] allowed_cwds directory) with that fixed mode (approve-all when "
                "omitted); it is the gateway owner's grant, set from the console or their "
                "own direct message, never 'ask'. dev: true is the three together "
                "(elevated 'bypass', delegation, acp for every installed harness with "
                "approve-all) for a job that codes: runs tests, edits files, hands work "
                "to subagents or a harness. The add and update results list "
                "missing_grants: what the job cannot do with the grants it has."
            ),
        },
        "tz": {
            "type": "string",
            "description": (
                "Optional IANA timezone (e.g. 'America/Los_Angeles', 'Asia/Shanghai'). "
                "Applies to cron expressions; '0 9 * * *' with tz='America/Los_Angeles' "
                "fires at 09:00 LA wall time. Omitted on add it means UTC; omitted on "
                "update or with clone_from it leaves the existing zone in place, so pass "
                "tz='UTC' to move a job back to UTC."
            ),
        },
        "delivery": {
            "type": "object",
            "description": (
                "Where the job announces its result. Omit it and delivery is "
                "inferred from the calling conversation, which is what a plain "
                "'remind me' wants. Pass it only when the user names a different "
                "destination: mode='channel' with channel_name and channel_id "
                "posts to that chat instead, mode='none' keeps the run silent. "
                "Works on update too, so moving a job's announcement is an edit "
                "— never remove the job and add a replacement to change it. "
                "channel_id is the id the provider uses (a Telegram numeric chat "
                "id, negative for groups, or @username), never an AgentOS session "
                "key; leave it empty to use the channel's configured default chat. "
                "A recipient field without channel_name is an error, not a "
                "fallback, and webhook delivery and failure destinations are not "
                "available here. Choosing a channel requires an interactive CLI "
                "or Web caller and a session_target other than main."
            ),
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["origin", "channel", "none"],
                    "description": (
                        "origin keeps the calling conversation (the default), "
                        "channel posts to channel_name/channel_id, none disables "
                        "delivery."
                    ),
                },
                "channel_name": {
                    "type": "string",
                    "description": (
                        "The configured channel's name when mode=channel — usually "
                        "the adapter type (telegram, slack, discord), but whatever "
                        "the operator named the entry. An unconfigured name is "
                        "rejected and the error lists the real ones."
                    ),
                },
                "channel_id": {
                    "type": "string",
                    "description": (
                        "Provider-side recipient when mode=channel. Empty means the "
                        "channel's configured default chat."
                    ),
                },
                "account_id": {
                    "type": "string",
                    "description": ("Optional account binding for multi-account channels."),
                },
                "thread_id": {
                    "type": "string",
                    "description": (
                        "Optional thread id inside the recipient chat: a Slack "
                        "thread ts, a Telegram forum topic id, or a Discord "
                        "thread id."
                    ),
                },
                "best_effort": {
                    "type": "boolean",
                    "description": (
                        "When true a delivery failure does not fail the run "
                        "(default false). Applies to any mode."
                    ),
                },
            },
        },
    },
    required=["action"],
)
async def cron(
    action: str,
    schedule: dict[str, Any] | None = None,
    task: str | None = None,
    job_kind: str | None = None,
    session_target: str | None = None,
    target_session_key: str | None = None,
    job_id: str | None = None,
    clone_from: str | None = None,
    name: str | None = None,
    enabled: bool | None = None,
    agent_id: str | None = None,
    wake_mode: str | None = None,
    tool_policy: dict[str, Any] | None = None,
    script: str | None = None,
    script_args: list[str] | None = None,
    workdir: str = "",
    tz: str = "",
    delivery: dict[str, Any] | None = None,
    limit: int = _CRON_RUNS_DEFAULT_LIMIT,
) -> str:
    if action not in _VALID_CRON_ACTIONS:
        raise SafeToolError(
            f"Invalid action: {action}. Must be list|add|get|update|remove|run|runs"
        )

    # `job_kind` / `session_target` / `wake_mode` arrive as None when the caller
    # did not name them, so `add` can tell "inherit from clone_from" from "the
    # caller asked for a reminder" and `update` can leave them untouched.
    if action == "add" and schedule is None and not clone_from:
        raise SafeToolError("'schedule' required for add")
    if (
        action == "add"
        and not clone_from
        and (job_kind or REMINDER_KIND) != SCRIPT_KIND
        and not task
    ):
        raise SafeToolError("'task' required for add")
    if action in ("get", "update", "remove", "run", "runs") and not job_id:
        raise SafeToolError(f"'job_id' required for {action}")
    if action != "update" and enabled is not None:
        raise SafeToolError("'enabled' is only accepted by update; a new job always starts enabled")

    # Dispatch to injected scheduler
    if _scheduler is None:
        raise SafeToolError("Scheduler not available")

    sched = _scheduler

    # Scheduled jobs belong to a profile, not to the session that created them.
    # The creator session remains delivery/display metadata only.
    from agentos.permissions import (
        CRON_REQUESTER_KEY,
        cron_missing_grants,
        cron_tool_policy_acp,
        cron_tool_policy_delegation,
        cron_tool_policy_elevated,
    )
    from agentos.tools.types import CallerKind, current_tool_context

    ctx = current_tool_context.get()
    from agentos.tools.authority import unrooted_subagent

    if unrooted_subagent(ctx):
        raise SafeToolError(
            "cron is unavailable to this subagent: its chain was not started by the "
            "gateway owner at the console or in their own direct message"
        )
    # A subagent in a chain you started: your root's grants, its own chain's jobs.
    chain_root = _chain_root(ctx)
    channel_caller = ctx is not None and ctx.caller_kind is CallerKind.CHANNEL
    # The owner_dm mark says your own direct message created the job, which lets it
    # run, edit and grant that job later. AgentOS writes it (_owner_dm_job_policy);
    # a caller never does, or any job could be claimed by stamping it.
    if isinstance(tool_policy, dict) and CRON_REQUESTER_KEY in tool_policy:
        if not _operator_caller(ctx):
            raise SafeToolError(
                f"tool_policy.{CRON_REQUESTER_KEY} is set by AgentOS, not by the caller"
            )
        tool_policy = {k: v for k, v in tool_policy.items() if k != CRON_REQUESTER_KEY}
    if isinstance(tool_policy, dict) and "dev" in tool_policy:
        # A "dev job": the three grants in one key, each still checked below as if
        # it had been given on its own.
        tool_policy = _expand_dev_policy(tool_policy)
    tool_policy = _with_dm_acp_default(ctx, tool_policy)
    # Your own direct message: the one channel caller that may give a job delegation,
    # bounded elevation and another agent. Never a turn derived from it.
    owner_dm_caller = _owner_dm_caller(ctx)
    caller_agent_id = (
        str(ctx.agent_id).strip()
        if ctx is not None and getattr(ctx, "agent_id", None)
        else str(agent_id or "main").strip() or "main"
    )
    current_agent_id = _resolve_job_agent(ctx, agent_id, caller_agent_id)
    # A job for another agent runs in a session of its own: the calling session,
    # or one named by key, belongs to the caller's agent.
    other_agent = current_agent_id != caller_agent_id
    if other_agent and chain_root is not None:
        await _check_chain_reaches_agent(ctx, caller_agent_id, current_agent_id)
    if chain_root is not None and action in ("add", "update"):
        # A subagent's session ends with its task, and any other session is not
        # its to queue turns on: its jobs run in a session of their own.
        if session_target not in (None, "isolated") or target_session_key:
            raise SafeToolError(
                "a job created or changed by a subagent runs in an isolated session; "
                "use session_target=isolated and no target_session_key"
            )
    if other_agent and action in ("add", "update") and session_target not in (None, "isolated"):
        raise SafeToolError(
            "a job for another agent (agent_id) runs in an isolated session; "
            "use session_target=isolated"
        )
    caller_session_key = ctx.session_key if ctx is not None and ctx.session_key else ""
    caller_sender_id = str(getattr(ctx, "sender_id", "") or "") if ctx is not None else ""

    if channel_caller:
        if not caller_session_key:
            raise SafeToolError("cron requires a session context for channel callers")
        if action in ("add", "update"):
            if target_session_key:
                raise SafeToolError(
                    "target_session_key is unavailable from a channel; "
                    "channel reminders stay in the current session"
                )
            if tool_policy and not owner_dm_caller:
                raise SafeToolError("tool_policy is unavailable from a channel")

    # Elevation hands an unattended job a real shell, so it stays an operator
    # decision. Subagents and agent-kind callers already cannot reach `cron` at
    # all — this makes the rule explicit rather than emergent from two denylists.
    # Your own direct message may ask for it only up to what it may do itself
    # with nobody there to approve (_check_owner_dm_elevation).
    # Note: This gate only blocks explicit per-job tool_policy.elevated requests.
    # A job without one runs unelevated; add and update still pin non-operator
    # jobs to elevated=off (_creator_authority_policy) so that stays explicit.
    if cron_tool_policy_elevated(tool_policy):
        if not _operator_caller(ctx):
            _check_owner_dm_elevation(ctx, tool_policy)
        else:
            _check_console_turn_elevation(ctx, tool_policy)
    # Delegation lets an unattended job start work on other sessions, and on
    # other agents the operator listed for it: the same operator decision, which
    # your own direct message may make as well.
    if isinstance(tool_policy, dict) and tool_policy.get("delegation"):
        if not _owner_caller(ctx) and chain_root is None:
            raise SafeToolError("tool_policy.delegation requires an interactive CLI or Web caller")
    # A coding-harness grant puts a harness with its own shell under an
    # unattended job: yours to give too, and never an agent's connection's.
    _check_acp_grant(ctx, tool_policy)
    if (
        action in ("add", "update")
        and _delegating_caller(ctx)
        and not (
            _owner_dm_policy_only_narrows(tool_policy)
            if owner_dm_caller or chain_root is not None
            else _policy_only_narrows(tool_policy)
        )
    ):
        # A non-operator may narrow a job's tools, never widen them.
        raise SafeToolError(
            "tool_policy can only deny tools unless the caller is an interactive CLI or Web session"
        )

    # Any job that runs a script executes a file on this host every tick with
    # nothing in the loop to review it — the same unattended shell that
    # elevation grants, minus the model. Both the script job and the pre-run
    # collector get the same operator gate. `add` re-checks it after clone_from
    # is resolved, because an inherited script is still a script.
    if action == "add" and (job_kind == SCRIPT_KIND or script) and not _operator_caller(ctx):
        raise SafeToolError("scheduling a script requires an interactive CLI or Web caller")

    if action == "list":
        jobs = [
            job for job in await sched.list_jobs() if _cron_job_agent_id(job) == current_agent_id
        ]
        items = [
            {
                "job_id": j.id,
                "name": j.name,
                "cron_expr": j.cron_expr,
                "tz": str(getattr(j, "tz", "") or ""),
                "job_kind": payload_kind(
                    j.payload if isinstance(getattr(j, "payload", None), dict) else {},
                    getattr(j, "session_target", ""),
                ),
                "status": j.status.value if hasattr(j.status, "value") else str(j.status),
                "agent_id": _cron_job_agent_id(j),
                "created_from": getattr(j, "creator_session_key", "") or "",
                "requested_by_agent": _requested_by_agent(j),
                "elevated": cron_tool_policy_elevated(getattr(j, "tool_policy", None)) or "",
                "acp": cron_tool_policy_acp(getattr(j, "tool_policy", None)),
            }
            for j in jobs
        ]
        return json.dumps({"action": "list", "jobs": items})

    if action == "get":
        assert job_id is not None
        target_job = await sched.get_job(job_id)
        if target_job is None:
            raise SafeToolError(f"Job not found: {job_id}")
        if _cron_job_agent_id(target_job) != current_agent_id:
            raise SafeToolError("cron job belongs to a different profile")
        return json.dumps({"action": "get", "job": _cron_job_view(target_job)})

    if action == "runs":
        assert job_id is not None
        target_job = await sched.get_job(job_id)
        if target_job is None:
            raise SafeToolError(f"Job not found: {job_id}")
        if _cron_job_agent_id(target_job) != current_agent_id:
            raise SafeToolError("cron job belongs to a different profile")
        await _require_chain_job(ctx, target_job, "reading the run history of")
        try:
            requested = int(limit)
        except (TypeError, ValueError):
            requested = _CRON_RUNS_DEFAULT_LIMIT
        requested = max(1, min(requested, _CRON_RUNS_MAX_LIMIT))
        runs = await sched.get_runs(job_id, limit=requested)
        return json.dumps(
            {
                "action": "runs",
                "job_id": job_id,
                "name": target_job.name,
                "runs": [_cron_run_item(run) for run in runs],
            }
        )

    if action == "add":
        source_job: Any | None = None
        task_provided = task is not None
        if clone_from:
            source_job = await sched.get_job(clone_from)
            if source_job is None:
                raise SafeToolError(f"Job not found: {clone_from}")
            if _cron_job_agent_id(source_job) != current_agent_id:
                raise SafeToolError("cron job belongs to a different profile")
            # A clone keeps the source's destination and settings.
            await _require_chain_job(ctx, source_job, "cloning")

        # Every field the source defines becomes this job's default; anything the
        # caller passed wins. This is the whole point of clone_from — a job
        # derived from another must not silently fall back to reminder/UTC/no
        # policy/current-chat delivery the way a bare re-create does.
        source_payload: dict[str, Any] = {}
        source_kind = ""
        if source_job is not None:
            if isinstance(getattr(source_job, "payload", None), dict):
                source_payload = source_job.payload
            source_kind = payload_kind(source_payload, source_job.session_target)
            if task is None and source_kind != SCRIPT_KIND:
                task = payload_text(source_payload, source_job.session_target)
            if script is None:
                script = payload_script(source_payload) or None
            if not workdir:
                workdir = payload_workdir(source_payload)
            if script_args is None:
                inherited_args = payload_args(source_payload)
                script_args = inherited_args or None
            if tool_policy is None:
                # Not the owner_dm mark: the clone is marked again only if your
                # direct message makes it (_owner_dm_job_policy).
                inherited_policy = dict(getattr(source_job, "tool_policy", None) or {})
                inherited_policy.pop(CRON_REQUESTER_KEY, None)
                tool_policy = inherited_policy or None
            elif isinstance(tool_policy, dict) and _delegating_caller(ctx):
                # A policy passed with the clone replaces the source's, but it
                # cannot drop what the source denied: deny and write-deny globs
                # only accumulate, as on update.
                source_policy = dict(getattr(source_job, "tool_policy", None) or {})
                tool_policy = dict(tool_policy)
                deny = _policy_deny(source_policy) | _policy_deny(tool_policy)
                if deny:
                    tool_policy["deny"] = sorted(deny)
                globs = list(
                    dict.fromkeys(_policy_globs(source_policy) + _policy_globs(tool_policy))
                )
                tool_policy.pop("workspaceWriteDenyGlobs", None)
                if globs:
                    tool_policy["workspace_write_deny_globs"] = globs
            if not tz:
                tz = str(getattr(source_job, "tz", "") or "")

        job_kind = str(job_kind or source_kind or REMINDER_KIND)
        session_target = str(
            session_target
            or (_enum_value(source_job.session_target) if source_job is not None else "")
            or "isolated"
        )
        wake_mode = (
            str(
                wake_mode
                or (_enum_value(getattr(source_job, "wake_mode", ""), "now") if source_job else "")
                or "now"
            )
            .strip()
            .lower()
        )

        # A clone inherits privilege as well as settings, so the operator gates
        # are re-checked against what the new job will actually carry.
        if source_job is not None:
            if session_target == "session" and not target_session_key and not channel_caller:
                target_session_key = str(getattr(source_job, "session_key", "") or "") or None
            # Your own direct message may clone a job it created, grants and all
            # (re-checked below); any other policy a job carries stays the console's.
            narrows = (
                _owner_dm_policy_only_narrows(tool_policy)
                if _dm_owns_job(ctx, source_job)
                else _policy_only_narrows(tool_policy)
            )
            if channel_caller and (not narrows or script):
                raise SafeToolError(
                    "clone_from is unavailable from a channel for jobs that carry "
                    "a tool policy or a script"
                )
            if channel_caller and not _delivery_targets_caller(
                getattr(source_job, "delivery", None), ctx
            ):
                raise SafeToolError(
                    "that job reports to a destination this chat cannot address, "
                    "so it can only be cloned by an interactive CLI or Web caller"
                )
            if cron_tool_policy_elevated(tool_policy) and not _operator_caller(ctx):
                _check_owner_dm_elevation(ctx, tool_policy)
            elif cron_tool_policy_elevated(tool_policy):
                _check_console_turn_elevation(ctx, tool_policy)
            if (
                cron_tool_policy_delegation(tool_policy)
                and not _owner_caller(ctx)
                and chain_root is None
            ):
                raise SafeToolError(
                    "tool_policy.delegation requires an interactive CLI or Web caller"
                )
            # An inherited grant is still a grant.
            _check_acp_grant(ctx, tool_policy)
            if (job_kind == SCRIPT_KIND or script) and not _operator_caller(ctx):
                raise SafeToolError("scheduling a script requires an interactive CLI or Web caller")

        if job_kind != SCRIPT_KIND and not (task or "").strip():
            raise SafeToolError("'task' required for add")
        if chain_root is not None and (session_target != "isolated" or target_session_key):
            # Also what a clone would inherit.
            raise SafeToolError(
                "a job created or changed by a subagent runs in an isolated session; "
                "use session_target=isolated and no target_session_key"
            )
        if other_agent and session_target != "isolated":
            raise SafeToolError(
                "a job for another agent (agent_id) runs in an isolated session; "
                "use session_target=isolated"
            )

        if schedule is not None:
            schedule_kind, schedule_value, schedule_tz = _coerce_tool_schedule(
                schedule,
                tz=tz,
            )
        else:
            assert source_job is not None
            if source_job.schedule_kind == ScheduleKind.AT:
                raise SafeToolError(
                    "clone_from of a one-shot 'at' job needs an explicit schedule: "
                    "the source's fire time is already spent"
                )
            schedule_kind = source_job.schedule_kind
            schedule_value = str(source_job.cron_expr or "")
            schedule_tz = tz

        # Scan prompt for injection/exfiltration before scheduling
        if task:
            blocked, reason = _scan_cron_prompt(task)
            if blocked:
                raise SafeToolError(reason)

        if job_kind not in _VALID_JOB_KINDS:
            raise SafeToolError("job_kind must be reminder, system_event, agent_turn, or script")
        if job_kind == SCRIPT_KIND:
            if session_target == "main":
                raise SafeToolError("script jobs cannot use session_target=main")
            if not script or not script.strip():
                raise SafeToolError("job_kind='script' requires 'script'")
            # A script job runs the file directly and never starts an agent
            # turn, so there is no tool policy for elevation to apply to. The
            # scheduler refuses this too, but only once the message has been
            # flattened into a bare ValueError several layers down.
            if isinstance(tool_policy, dict) and tool_policy.get("elevated"):
                raise SafeToolError(
                    "job_kind='script' cannot carry tool_policy.elevated: a script "
                    "job runs the file itself and never starts an agent turn for a "
                    "tool policy to apply to. Drop tool_policy, or use "
                    "job_kind='agent_turn' if the schedule needs a model in the loop."
                )
        elif script and job_kind != AGENT_TURN_KIND:
            raise SafeToolError("'script' is only used by job_kind='script' or 'agent_turn'")
        if script:
            script_error = validate_script_path(script)
            if script_error:
                raise SafeToolError(script_error)
        if session_target not in _VALID_SESSION_TARGETS:
            raise SafeToolError("session_target must be main, isolated, current, or session")
        if job_kind == SYSTEM_EVENT_KIND and session_target == "current":
            job_kind = REMINDER_KIND
            session_target = "isolated"
        if job_kind == SYSTEM_EVENT_KIND and session_target != "main":
            raise SafeToolError("system_event jobs must use session_target=main")
        if job_kind == REMINDER_KIND and session_target == "main":
            raise SafeToolError("reminder jobs cannot use session_target=main")
        if job_kind == AGENT_TURN_KIND and session_target == "main":
            raise SafeToolError("agent_turn jobs cannot use session_target=main")
        if session_target == "current" and not caller_session_key:
            raise SafeToolError("session_target=current requires a caller session context")
        if session_target == "session" and not target_session_key:
            raise SafeToolError("target_session_key is required when session_target=session")
        if session_target == "session" and target_session_key:
            await _check_cron_target_session(ctx, target_session_key)
        if wake_mode not in ("now", "next-heartbeat"):
            raise SafeToolError("wake_mode must be now or next-heartbeat")

        # An explicit destination the user named, as opposed to the calling
        # conversation the tool otherwise infers.
        override = _parse_cron_delivery(delivery)
        # mode='origin' is the inferred destination spelled out, so it must take
        # the same path as omitting the argument — including the snapshot
        # fallback below. Only these two modes redirect a job.
        redirected = override is not None and override["mode"] in ("channel", "none")
        if override is not None and override["mode"] == "channel":
            # Redirecting a job away from the conversation it was requested in
            # is an operator decision for the same reason tool_policy is: a chat
            # participant must not be able to aim scheduled output at a room
            # they were never in, nor can a turn they queued on the owner's
            # own session.
            if not _operator_caller(ctx):
                raise SafeToolError(
                    "delivery.mode='channel' requires an interactive CLI or Web caller; "
                    "from a chat the job delivers back to the calling conversation"
                )
            if session_target == "main":
                raise SafeToolError(
                    "delivery.mode='channel' is unavailable for session_target=main; "
                    "use session_target=isolated"
                )
            _validate_cron_delivery_channel(override["channel_name"])
            try:
                validate_channel_target(override["channel_name"], override["channel_id"])
            except ValueError as exc:
                # Caught at save time on purpose: an unusable recipient is
                # otherwise only discovered when the job fires.
                raise SafeToolError(str(exc)) from exc

        # A clone keeps the source's destination. Re-inferring it from the
        # calling session is what made a cloned announcement land in the current
        # chat instead of the channel the original reported to. `ws_topic` is
        # per-job and is re-derived below. An explicit override still wins: the
        # caller naming a destination outranks the one the source happened to
        # carry.
        clone_delivery: DeliveryConfig | None = None
        if source_job is not None and getattr(source_job, "delivery", None) is not None:
            clone_delivery = deepcopy(source_job.delivery)
            clone_delivery.ws_topic = ""

        delivery_config: DeliveryConfig | None = None

        if override is not None and override["mode"] == "none":
            delivery_config = DeliveryConfig(mode=DeliveryMode.NONE)
        elif override is not None and override["mode"] == "channel":
            from agentos.scheduler.delivery import infer_delivery

            delivery_config = await infer_delivery(
                session_storage=_session_storage_or_none(),
                session_key=caller_session_key,
                user_overrides={
                    "channel_name": override["channel_name"],
                    "channel_id": override["channel_id"],
                    "account_id": override["account_id"],
                    "thread_id": override["thread_id"],
                },
            )
        elif source_job is not None:
            delivery_config = clone_delivery
        elif chain_root is not None:
            delivery_config = await _chain_delivery(ctx)
        elif caller_session_key:
            # Auto-detect delivery target from session storage.
            try:
                from agentos.scheduler.delivery import infer_delivery
                from agentos.tools.builtin.sessions import _get_session_manager

                mgr = _get_session_manager()
                storage = getattr(mgr, "_storage", mgr)
                inferred = await infer_delivery(
                    session_storage=storage,
                    session_key=caller_session_key,
                    user_overrides=None,
                )
                if (
                    inferred.mode == DeliveryMode.ORIGIN
                    and inferred.channel_name
                    and inferred.originating_reply_target is None
                ):
                    inferred.originating_reply_target = ReplyTargetSnapshot(
                        channel_name=inferred.channel_name,
                        channel_type=inferred.channel_name,
                        to=inferred.channel_id,
                        account_id=inferred.account_id,
                        thread_id=inferred.thread_id,
                    )
                if session_target == "main":
                    # Main heartbeat ignores the channel mode (persistence forces
                    # NONE for main) but uses the snapshot to pin the reply target.
                    if inferred.originating_reply_target is not None:
                        delivery_config = DeliveryConfig(
                            mode=DeliveryMode.NONE,
                            originating_reply_target=inferred.originating_reply_target,
                        )
                else:
                    delivery_config = inferred
            except Exception:
                pass

        # Snapshot fallback: when session storage did not yield a channel-
        # routable target (fresh session before last_channel was written), build
        # one from the live ToolContext so the first cron call still binds.
        # Skipped when the caller redirected the job — the point of a channel
        # or none override is that the calling chat is not where this lands.
        # Skipped for a clone too: it already carries the source's destination.
        if (
            not redirected
            and source_job is None
            and ctx is not None
            and chain_root is None
            and getattr(ctx, "channel_kind", None)
            and getattr(delivery_config, "originating_reply_target", None) is None
        ):
            snapshot = ReplyTargetSnapshot(
                channel_name=ctx.channel_kind or "",
                channel_type=ctx.channel_kind or "",
                to=ctx.channel_id or "",
            )
            if delivery_config is None:
                if session_target == "main":
                    delivery_mode = DeliveryMode.NONE
                    channel_name = ""
                    channel_id = ""
                else:
                    delivery_mode = DeliveryMode.ORIGIN
                    channel_name = ctx.channel_kind or ""
                    channel_id = ctx.channel_id or ""
                delivery_config = DeliveryConfig(
                    mode=delivery_mode,
                    channel_name=channel_name,
                    channel_id=channel_id,
                    originating_reply_target=snapshot,
                )
            else:
                delivery_config.originating_reply_target = snapshot
                if session_target != "main" and delivery_config.mode == DeliveryMode.NONE:
                    delivery_config.mode = DeliveryMode.ORIGIN
                    delivery_config.channel_name = ctx.channel_kind or ""
                    delivery_config.channel_id = ctx.channel_id or ""

        # best_effort is a property of the delivery attempt, not of the
        # destination, so it applies to whichever config the branches above
        # settled on — including the inferred one.
        if override is not None and override["best_effort"] and delivery_config is not None:
            delivery_config.best_effort = True

        normalized_script = normalize_script_value(script)
        normalized_workdir = (workdir or "").strip()
        normalized_args = [str(arg) for arg in (script_args or [])]
        if job_kind == SCRIPT_KIND:
            payload = make_script_payload(
                normalized_script,
                current_agent_id,
                normalized_workdir,
                normalized_args,
            )
            handler_key = "script_run"
        elif job_kind == SYSTEM_EVENT_KIND:
            assert task is not None
            payload = make_system_event_payload(task, current_agent_id)
            handler_key = "system_event"
        elif job_kind == REMINDER_KIND:
            assert task is not None
            payload = make_reminder_payload(task, current_agent_id)
            handler_key = "static_message"
        else:
            assert task is not None
            payload = make_agent_turn_payload(
                task,
                current_agent_id,
                normalized_script,
                normalized_workdir,
                normalized_args,
            )
            handler_key = "agent_run"
            if owner_dm_caller or _owner_dm_chain(ctx):
                tool_policy = _owner_dm_job_policy(tool_policy, ctx)
            elif _console_chain(ctx):
                tool_policy = _console_chain_job_policy(tool_policy, ctx)
            elif _delegating_caller(ctx):
                tool_policy = _creator_authority_policy(tool_policy, ctx)
            elif _operator_caller(ctx):
                tool_policy = _owner_mode_job_policy(tool_policy, ctx)
        effective_tz = (schedule_tz or tz or "").strip()
        # A clone that was given a new prompt is a different job and gets a name
        # from it; one that was not keeps the source's name so the pair reads as
        # what it is. An explicit `name` always wins.
        job_name = (name or "").strip()
        if not job_name and source_job is not None and not task_provided:
            job_name = str(source_job.name or "")
        if not job_name:
            job_name = task or script or "cron-tool-job"
        extra: dict[str, Any] = {}
        if source_job is not None:
            extra["timeout_seconds"] = float(getattr(source_job, "timeout_seconds", 600.0))
            extra["max_retries"] = int(getattr(source_job, "max_retries", 3))
        try:
            job = await sched.add_job(
                name=job_name,
                handler_key=handler_key,
                payload=payload,
                session_target=SessionTarget(session_target),
                session_key=(
                    caller_session_key
                    if session_target == "current"
                    else (target_session_key or "")
                ),
                wake_mode=wake_mode,
                delivery=delivery_config,
                origin_session_key=caller_session_key,
                tool_policy=tool_policy,
                tz=effective_tz,
                creator_session_key=caller_session_key,
                creator_sender_id=caller_sender_id,
                schedule_kind=schedule_kind,
                schedule_value=schedule_value,
                schedule_tz=effective_tz,
                **extra,
            )
        except ValueError as exc:
            # The scheduler's own validation rejects combinations this tool does
            # not re-check. Its messages are authored literals naming the field,
            # so they are worth the model seeing; the bare ValueError would
            # otherwise be sanitised to "received an invalid argument".
            raise SafeToolError(str(exc)) from exc
        # Populate ws_topic
        if job.delivery and not job.delivery.ws_topic:
            job.delivery.ws_topic = f"cron:{job.id}"
            try:
                await sched.update_job(job.id, delivery=job.delivery)
            except Exception:
                pass  # best-effort
        added: dict[str, Any] = {
            "action": "add",
            "job_id": job.id,
            "name": job_name,
            "schedule_kind": _enum_value(schedule_kind),
            "schedule_value": schedule_value,
            "task": task,
            # Read back off the created job rather than echoed from the
            # argument: a `{job_id}` in the path was resolved by the scheduler
            # against the id this same result reports, and the caller needs the
            # resolved form to know where to write the file.
            "script": payload_script(job.payload),
            "payload_kind": job_kind,
            # Which agent runs it, and whether it may hand work to subagents,
            # so "every morning, as the CMO, with the team" can be confirmed
            # from the reply rather than assumed.
            "agent_id": _cron_job_agent_id(job),
            "delegation": cron_tool_policy_delegation(getattr(job, "tool_policy", None)),
            "acp": cron_tool_policy_acp(getattr(job, "tool_policy", None)),
            # What the job cannot do with the grants it has; it runs and reports
            # success either way, so say it now. tool_policy={"dev": true} gives
            # a shell, subagents and the installed coding harnesses in one key.
            "missing_grants": cron_missing_grants(getattr(job, "tool_policy", None), job_kind),
            "requested_by_agent": _requested_by_agent(job),
            "session_target": session_target,
            "wake_mode": wake_mode,
            "tz": effective_tz,
            # Where this will actually announce. Reported for every add, not
            # just overridden ones, so "post it to the ops group" can be
            # confirmed rather than assumed.
            "delivery": _cron_delivery_summary(job.delivery),
            "status": "scheduled",
        }
        created_script = payload_script(job.payload)
        if created_script:
            # Spelled out in full on purpose: `script` is relative to a
            # directory the caller is not told the location of, and a job whose
            # script does not exist yet is one the caller is about to write.
            # Forward slashes on every platform, for the same reason skill_view
            # reports its linked files that way: the model quotes this straight
            # back as a `write_file` path, where a backslash is a JSON escape.
            # Windows accepts a forward-slash path everywhere this one is used.
            try:
                added["script_path"] = resolve_script_path(created_script).as_posix()
            except ScriptPathError:
                pass
        if source_job is not None:
            added["cloned_from"] = clone_from
        return json.dumps(added)

    if action == "update":
        assert job_id is not None
        # Repointing a live job used to be refused here, which left the model no
        # way to move an announcement except remove + re-create — losing the job
        # id the user named and its whole run history. The CLI, the Web UI and
        # the cron RPC have always been able to do it; the checks below are the
        # same grants ``add`` applies, not a weaker path to the same write.
        delivery_override = _parse_cron_delivery(delivery)
        target_job = await sched.get_job(job_id)
        if target_job is None:
            raise SafeToolError(f"Job not found: {job_id}")
        if _cron_job_agent_id(target_job) != current_agent_id:
            raise SafeToolError("cron job belongs to a different profile")
        await _check_stored_cron_session(ctx, target_job, job_id)
        await _require_chain_job(ctx, target_job, "changing")

        current_payload: dict[str, Any] = (
            target_job.payload if isinstance(getattr(target_job, "payload", None), dict) else {}
        )
        current_kind = payload_kind(current_payload, target_job.session_target)
        new_kind = str(job_kind or current_kind)
        new_target = str(session_target or _enum_value(target_job.session_target, "isolated"))
        _validate_kind_and_target(new_kind, new_target)

        # A stored script or elevated policy survives the edit, so editing the
        # job that carries one is the same operator decision as creating it —
        # otherwise a chat message could repoint an unattended shell.
        carries_script = bool(payload_script(current_payload)) or current_kind == SCRIPT_KIND
        if (carries_script or script or new_kind == SCRIPT_KIND) and not _operator_caller(ctx):
            raise SafeToolError(
                "updating a scheduled script requires an interactive CLI or Web caller"
            )
        # Note: This gate only blocks updates to jobs with explicit per-job elevation requests.
        # Default elevation is handled with the payload edit below.
        # A job your own direct message created is the exception: it never runs
        # above what that direct message may do, so editing it there is no console
        # decision.
        dm_owns_target = _dm_owns_job(ctx, target_job)
        # So is a job a subagent in a chain your console started is changing: it
        # only reaches a job its chain created (_require_chain_job above), and the
        # job leaves the edit with no more than that subagent may give.
        owns_target = dm_owns_target or _console_chain(ctx)
        stored_elevation = cron_tool_policy_elevated(getattr(target_job, "tool_policy", None))
        if stored_elevation:
            if not _operator_caller(ctx) and not owns_target:
                raise SafeToolError(
                    "updating an elevated cron job requires an interactive CLI or Web caller"
                )
        # Same for a job that may start subagents: its prompt decides what
        # they are told to do.
        if cron_tool_policy_delegation(getattr(target_job, "tool_policy", None)):
            if not _operator_caller(ctx) and not owns_target:
                raise SafeToolError(
                    "updating a delegating cron job requires an interactive CLI or Web caller"
                )
        # Same for a job that may start coding harnesses: its prompt decides
        # what they are told to do.
        _refuse_agent_connection_on_acp_job(ctx, target_job, "updating")
        if _policy_acp(getattr(target_job, "tool_policy", None)) is not None:
            if not _operator_caller(ctx) and not owns_target:
                raise SafeToolError(
                    "updating a cron job with a coding-harness grant requires an interactive "
                    "CLI or Web caller"
                )
        # A job from a chain your direct message started keeps its shell and its
        # harness grant through an edit (_owner_dm_job_policy), so a subagent that
        # could give neither does not edit one that keeps either.
        if dm_owns_target:
            stored_policy = dict(getattr(target_job, "tool_policy", None) or {})
            _check_chain_may_drive_grant(ctx, {**stored_policy, **(tool_policy or {})}, "changing")
        # And your direct message gives delegation, elevation or a harness grant
        # only to a job it created: another job's prompt was not written there.
        if (
            (owner_dm_caller or _owner_dm_chain(ctx))
            and not dm_owns_target
            and (
                cron_tool_policy_delegation(tool_policy)
                or cron_tool_policy_elevated(tool_policy)
                or _policy_acp(tool_policy) is not None
            )
        ):
            raise SafeToolError(
                "from your own direct message, delegation, elevation and a coding-harness "
                "grant can only be given to a job created there; change this one from the "
                "AgentOS console"
            )
        # Rewriting what a job says is a routing grant when the job announces
        # somewhere the caller cannot post: the edit is refused rather than
        # quietly authoring content for another channel or a webhook.
        if (task is not None or job_kind is not None) and channel_caller:
            if not _delivery_targets_caller(getattr(target_job, "delivery", None), ctx):
                raise SafeToolError(
                    "that job reports to a destination this chat cannot address, "
                    "so its content can only be edited by an interactive CLI or Web caller"
                )

        # Moving where a job announces is the same grant as rewriting what it
        # says, and is checked before anything is written: `enabled` below
        # pauses/resumes as a side effect, so a rejected destination must not
        # leave a half-applied edit behind.
        new_delivery: DeliveryConfig | None = None
        if delivery_override is not None:
            if delivery_override["mode"] == "channel":
                if not _operator_caller(ctx):
                    raise SafeToolError(
                        "delivery.mode='channel' requires an interactive CLI or Web caller; "
                        "from a chat a job delivers back to the calling conversation"
                    )
                if new_target == "main":
                    raise SafeToolError(
                        "delivery.mode='channel' is unavailable for session_target=main; "
                        "use session_target=isolated"
                    )
                _validate_cron_delivery_channel(delivery_override["channel_name"])
                try:
                    validate_channel_target(
                        delivery_override["channel_name"],
                        delivery_override["channel_id"],
                    )
                except ValueError as exc:
                    # Caught at save time on purpose: an unusable recipient is
                    # otherwise only discovered when the job fires.
                    raise SafeToolError(str(exc)) from exc
            if channel_caller and not _delivery_targets_caller(
                getattr(target_job, "delivery", None), ctx
            ):
                raise SafeToolError(
                    "that job reports to a destination this chat cannot address, "
                    "so its delivery can only be changed by an interactive CLI or Web caller"
                )
            new_delivery = await _cron_update_delivery(
                delivery_override,
                target_job,
                ctx,
                caller_session_key,
                new_target,
                # As on add: 'origin' is the chat of the turn that started the chain.
                origin=await _chain_delivery(ctx) if chain_root is not None else None,
            )

        if task is not None:
            blocked, reason = _scan_cron_prompt(task)
            if blocked:
                raise SafeToolError(reason)
        if script:
            script_error = validate_script_path(script)
            if script_error:
                raise SafeToolError(script_error)

        patch: dict[str, Any] = {}
        if new_delivery is not None:
            patch["delivery"] = new_delivery
        if name is not None and name.strip():
            patch["name"] = name.strip()
        if enabled is not None:
            # `enabled` and `status` are two different gates on firing, so the
            # flag alone would report a paused job as back on while it stayed
            # parked. Pause/resume are separate ops because resuming recomputes
            # next_run_at; the RPC layer pairs them the same way.
            patch["enabled"] = bool(enabled)
            if enabled:
                if _enum_value(getattr(target_job, "status", "")) == "paused":
                    resumed = await sched.resume_job(job_id)
                    if resumed is not None:
                        target_job = resumed
            else:
                paused = await sched.pause_job(job_id)
                if paused is not None:
                    target_job = paused
        if wake_mode is not None:
            normalized_wake = str(wake_mode).strip().lower()
            if normalized_wake not in ("now", "next-heartbeat"):
                raise SafeToolError("wake_mode must be now or next-heartbeat")
            patch["wake_mode"] = normalized_wake
        if tool_policy is not None:
            patch["tool_policy"] = tool_policy

        if schedule is not None:
            patch_kind, patch_value, patch_tz = _coerce_tool_schedule(schedule, tz=tz)
            patch["schedule_kind"] = patch_kind
            patch["schedule_value"] = patch_value
            # Only touch the timezone when one was actually supplied: an empty
            # schedule_tz would clear the job's tz, which is the silent
            # UTC-rewrite this action exists to avoid.
            if patch_tz or tz:
                patch["schedule_tz"] = patch_tz or tz
        elif tz:
            patch["tz"] = tz
            if target_job.schedule_kind == ScheduleKind.CRON:
                # next_run_at is computed in the job's timezone, so a bare tz
                # change has to re-run the schedule to take effect.
                patch["schedule_kind"] = ScheduleKind.CRON
                patch["schedule_value"] = str(target_job.cron_expr or "")
                patch["schedule_tz"] = tz

        payload_touched = (
            task is not None
            or job_kind is not None
            or script is not None
            or script_args is not None
            or bool(workdir)
            or session_target is not None
            or target_session_key is not None
        )
        if (
            (payload_touched or tool_policy is not None)
            and new_kind == AGENT_TURN_KIND
            and _delegating_caller(ctx)
        ):
            # The edited job runs with what this caller may do, on top of
            # whatever it was already denied. A job that still relies on
            # cron_default_mode carries the operator's unattended authority,
            # so its prompt is not a non-operator's to rewrite.
            current_policy = dict(getattr(target_job, "tool_policy", None) or {})
            if (
                payload_touched
                and current_kind == AGENT_TURN_KIND
                and not _pinned_off(current_policy)
                and not owns_target
            ):
                raise SafeToolError(
                    "that agent_turn job runs with the operator's cron elevation, so its "
                    "task can only be edited by an interactive CLI or Web caller"
                )
            merged = {**current_policy, **(tool_policy or {})}
            merged["deny"] = sorted(_policy_deny(current_policy) | _policy_deny(tool_policy or {}))
            # Write-deny globs only accumulate, like deny.
            merged["workspace_write_deny_globs"] = list(
                dict.fromkeys(_policy_globs(current_policy) + _policy_globs(tool_policy or {}))
            )
            merged.pop("workspaceWriteDenyGlobs", None)
            if dm_owns_target:
                patch["tool_policy"] = _owner_dm_job_policy(merged, ctx)
            elif _console_chain(ctx):
                patch["tool_policy"] = _console_chain_job_policy(merged, ctx)
            else:
                patch["tool_policy"] = _creator_authority_policy(merged, ctx)
        if payload_touched:
            payload_agent = payload_agent_id(current_payload, current_agent_id)
            # A script payload's "text" is its path, not a prompt — it must not
            # become the prompt when a job is converted away from script.
            inherited_text = (
                ""
                if current_kind == SCRIPT_KIND
                else payload_text(current_payload, target_job.session_target)
            )
            new_text = task if task is not None else inherited_text
            new_script = normalize_script_value(
                script if script is not None else payload_script(current_payload)
            )
            new_workdir = (workdir or payload_workdir(current_payload)).strip()
            new_args = [
                str(arg)
                for arg in (
                    script_args if script_args is not None else payload_args(current_payload)
                )
            ]
            if new_kind == SCRIPT_KIND:
                if not new_script:
                    raise SafeToolError("job_kind='script' requires 'script'")
                patch["payload"] = make_script_payload(
                    new_script, payload_agent, new_workdir, new_args
                )
            else:
                if not new_text.strip():
                    raise SafeToolError("'task' is required for a non-script job")
                if new_script and new_kind != AGENT_TURN_KIND:
                    raise SafeToolError(
                        "'script' is only used by job_kind='script' or 'agent_turn'"
                    )
                if new_kind == SYSTEM_EVENT_KIND:
                    patch["payload"] = make_system_event_payload(new_text, payload_agent)
                elif new_kind == REMINDER_KIND:
                    patch["payload"] = make_reminder_payload(new_text, payload_agent)
                else:
                    patch["payload"] = make_agent_turn_payload(
                        new_text, payload_agent, new_script, new_workdir, new_args
                    )
            patch["session_target"] = SessionTarget(new_target)
            if new_target == "current":
                bound_key = str(getattr(target_job, "session_key", "") or "") or caller_session_key
                if not bound_key:
                    raise SafeToolError("session_target=current requires a caller session context")
                patch["session_key"] = bound_key
            elif new_target == "session":
                bound_key = target_session_key or str(getattr(target_job, "session_key", "") or "")
                if not bound_key:
                    raise SafeToolError(
                        "target_session_key is required when session_target=session"
                    )
                await _check_cron_target_session(ctx, bound_key)
                patch["session_key"] = bound_key
            else:
                patch["session_key"] = ""

        if not patch:
            raise SafeToolError(
                "update needs at least one field to change (schedule, task, name, "
                "job_kind, session_target, tool_policy, wake_mode, tz, delivery, "
                "or enabled)"
            )
        try:
            updated = await sched.update_job(job_id, **patch)
        except ValueError as exc:
            raise SafeToolError(str(exc)) from exc
        if updated is None:
            raise SafeToolError(f"Job not found: {job_id}")
        return json.dumps({"action": "update", "job": _cron_job_view(updated)})

    if action == "remove":
        assert job_id is not None
        target_job = await sched.get_job(job_id)
        if target_job is None:
            raise SafeToolError(f"Job not found: {job_id}")
        if _cron_job_agent_id(target_job) != current_agent_id:
            raise SafeToolError("cron job belongs to a different profile")
        await _check_stored_cron_session(ctx, target_job, job_id)
        await _require_chain_job(ctx, target_job, "removing")
        _check_console_only_job(ctx, target_job, "removing")
        removed = await sched.remove_job(job_id)
        if not removed:
            raise SafeToolError(f"Job not found: {job_id}")
        return json.dumps({"action": "remove", "job_id": job_id, "status": "removed"})

    # run
    assert job_id is not None
    target_job = await sched.get_job(job_id)
    if target_job is None:
        raise SafeToolError(f"Job not found: {job_id}")
    if _cron_job_agent_id(target_job) != current_agent_id:
        raise SafeToolError("cron job belongs to a different profile")
    await _check_stored_cron_session(ctx, target_job, job_id)
    await _require_chain_job(ctx, target_job, "running")
    _check_console_only_job(ctx, target_job, "running")
    result = await sched.run_job_now(job_id)
    status = getattr(result, "status", "")
    status_str = status.value if hasattr(status, "value") else str(status)
    execution = getattr(result, "execution", None)
    run_payload: dict[str, Any] = {
        "action": "run",
        "job_id": job_id,
        "status": status_str,
    }
    if execution is not None:
        run_payload["success"] = execution.success
        run_payload["summary"] = execution.summary
        run_payload["error"] = execution.error
    else:
        run_payload["success"] = False
        run_payload["reason"] = getattr(result, "reason", "") or status_str
        run_payload["error"] = getattr(result, "error", None)
        current_status = getattr(result, "current_status", "")
        if current_status:
            run_payload["current_status"] = current_status
        backoff_until = getattr(result, "backoff_until", None)
        if backoff_until is not None:
            run_payload["backoff_until"] = backoff_until.isoformat()
    return json.dumps(run_payload)


# ---------------------------------------------------------------------------
# gateway
# ---------------------------------------------------------------------------


def _lookup_config_path(data: Any, parts: list[str]) -> tuple[bool, Any]:
    """Walk a dotted config path, reporting presence separately from value.

    A present key whose value is ``None`` and a missing key are the same thing
    to ``dict.get``, which is how ``config_get`` came to tell the agent that a
    configured-as-null key does not exist.
    """
    current = data
    for part in parts:
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


@tool(
    name="gateway",
    description=(
        "Gateway control: restart and configuration management. 'restart' restarts "
        "the gateway in place once this turn ends (safe mode drains active turns, "
        "force cancels them, including this one) and posts a confirmation to this "
        "chat after boot; it only works when [gateway_control] chat_restart = true."
    ),
    params={
        "action": {
            "type": "string",
            "description": "Action: restart, config_get, config_set",
        },
        "key": {
            "type": "string",
            "description": "Config key path (required for config_get and config_set)",
        },
        "value": {
            "type": "string",
            "description": "Config value as JSON string (required for config_set)",
        },
        "mode": {
            "type": "string",
            "description": (
                "restart only: 'safe' (default, drain active turns for up to 30s) "
                "or 'force' (cancel them now)"
            ),
        },
    },
    required=["action"],
    exposed_by_default=False,
)
async def gateway(
    action: str,
    key: str | None = None,
    value: str | None = None,
    mode: str | None = None,
) -> str:
    if action not in _VALID_GATEWAY_ACTIONS:
        raise ToolError(f"Invalid action: {action}. Must be restart|config_get|config_set")

    if action in ("config_get", "config_set") and not key:
        raise ToolError(f"'key' required for {action}")
    if action == "config_set" and value is None:
        raise ToolError("'value' required for config_set")

    # Parse JSON value for config_set
    parsed_value = None
    if action == "config_set":
        assert value is not None
        try:
            parsed_value = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            raise ToolError("'value' must be valid JSON")

    if _gateway_config is None:
        raise ToolError("Gateway config not available")

    config = _gateway_config

    if action == "restart":
        return _restart_gateway_from_tool(config, mode)

    if action == "config_get":
        assert key is not None
        parts = key.split(".")
        cfg_dict = config.to_toml_dict() if hasattr(config, "to_toml_dict") else {}
        found, val = _lookup_config_path(cfg_dict, parts)
        if not found:
            # ``to_toml_dict()`` is ``model_dump(exclude_none=True)`` plus a
            # few deliberate removals, so a key whose configured value is
            # null is simply absent from it — indistinguishable from a key
            # that does not exist. Ask the model itself, and answer ``null``
            # only when the key is declared there *and* its value really is
            # None. A value the TOML view withheld on purpose (an env-sourced
            # secret) is not None in the model, so it stays "not found"
            # instead of leaking through this path.
            model_dict = config.model_dump() if hasattr(config, "model_dump") else {}
            declared, declared_val = _lookup_config_path(model_dict, parts)
            if declared and declared_val is None:
                found, val = True, None
        if not found:
            raise ToolError(f"Config key not found: {key}")
        return json.dumps({"action": "config_get", "key": key, "value": val})

    # config_set
    # NOTE: no GatewayConfig has a ``patch`` method, so this branch always
    # ends in "Config modification not supported"; left as is (out of scope
    # for the restart work).
    if hasattr(config, "patch"):
        await config.patch({key: parsed_value})
        return json.dumps(
            {
                "action": "config_set",
                "key": key,
                "value": parsed_value,
            }
        )
    raise ToolError("Config modification not supported")


_CHAT_RESTART_DISABLED = (
    "Gateway restart from chat is disabled; an operator must set "
    "[gateway_control] chat_restart = true and restart the gateway once."
)


def _restart_gateway_from_tool(config: Any, mode: str | None) -> str:
    """Schedule an in-place restart on the agent's behalf.

    Same gate as a channel caller of ``gateway.restart``: the model acting
    is never more trusted than a paired chat sender. The restart runs once
    this turn ends (``restart.ACK_GRACE_S`` plus the drain), so the model
    can still finish its reply; the confirmation after boot is posted to
    the chat this turn came from.
    """
    from agentos.gateway.restart import (
        RestartOrigin,
        RestartPendingError,
        RestartUnsupportedError,
        drain_timeout_for,
        get_restarter,
        normalize_mode,
    )
    from agentos.tools.types import current_tool_context

    control = getattr(config, "gateway_control", None)
    if not bool(getattr(control, "chat_restart", False)):
        raise SafeToolError(_CHAT_RESTART_DISABLED)
    try:
        resolved_mode = normalize_mode(mode)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    restarter = get_restarter()
    if restarter is None:
        raise SafeToolError("Gateway restart is unavailable in this runtime.")
    origin = RestartOrigin.from_tool_context(current_tool_context.get())
    try:
        req = restarter.request(reason="agent_tool", mode=resolved_mode, origin=origin)
    except RestartPendingError:
        pending = restarter.pending
        return json.dumps(
            {
                "action": "restart",
                "accepted": False,
                "alreadyPending": True,
                "restartId": pending.restart_id if pending else None,
            }
        )
    except RestartUnsupportedError as exc:
        raise SafeToolError(str(exc)) from exc
    return json.dumps(
        {
            "action": "restart",
            "accepted": True,
            "restartId": req.restart_id,
            "mode": req.mode,
            "drainTimeoutSeconds": drain_timeout_for(req.mode),
            "note": (
                "The gateway restarts once this turn ends"
                + (
                    f" (safe mode waits up to {int(drain_timeout_for(req.mode))}s for active turns)"
                    if req.mode == "safe"
                    else " (force: active turns, including this one, are cancelled)"
                )
                + ". Finish your reply now; a confirmation is posted to this chat after boot."
            ),
        }
    )
