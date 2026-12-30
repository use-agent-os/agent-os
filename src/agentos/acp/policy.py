"""Spawn policy for ACP harness sessions.

Who may start a harness, with which permission mode, and how many at once.
Semantics follow OpenClaw's ``acp-spawn-policy.ts`` / ``spawn-plan.ts`` (MIT,
see ``THIRD_PARTY_NOTICES.md``): a harness runs on the host with its own file
and shell tools, so a requester that is confined (workspace lockdown) must
not be able to escape through it, and an unattended requester cannot start a
session whose every permission prompt would fail.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from typing import Any, Literal, Protocol, cast

import structlog

from agentos.acp.registry import get_harness, is_strict_mode, normalize_agent_id
from agentos.acp.types import AcpAgentNotAllowedError, AcpError

log = structlog.get_logger(__name__)

PermissionMode = Literal["ask", "auto", "approve-all", "approve-reads", "deny-all"]


class AcpConfig(Protocol):
    """The ``[acp]`` fields this package reads.

    ``agentos.gateway.config.AcpConfig`` satisfies it; typing against this
    shape keeps ``agentos.acp`` free of a ``gateway`` import edge (the
    gateway imports ``acp``, see ``tests/test_ci/test_architecture_import_contracts.py``).
    """

    enabled: bool
    allowed_agents: list[str]
    permission_mode: Literal["ask", "auto", "approve-all", "approve-reads", "deny-all"]
    non_interactive_permissions: Literal["fail", "deny"]
    approval_timeout_s: int
    max_concurrent: int
    agents: Any


PERMISSION_MODES: tuple[PermissionMode, ...] = (
    "approve-all",
    "auto",
    "approve-reads",
    "ask",
    "deny-all",
)

#: Higher = stricter. A per-spawn override may only move up this scale unless
#: the caller is explicitly allowed to loosen it (an operator, not the agent).
#: ``auto`` answers everything ``approve-all`` does except a command that cannot
#: be taken back (``agentos.acp.permissions.auto_asks``), which goes to a person.
_STRICTNESS: dict[str, int] = {
    "approve-all": 0,
    "auto": 1,
    "approve-reads": 2,
    "ask": 3,
    "deny-all": 4,
}

#: Modes under which a harness edits files and runs commands without asking.
UNASKED_WRITE_MODES: frozenset[str] = frozenset({"approve-all", "auto"})


class AcpConcurrencyLimitError(AcpError):
    """``[acp].max_concurrent`` live harness sessions already exist."""

    code = "ACP_MAX_CONCURRENT"


class AcpPermissionModeNotAllowedError(AcpAgentNotAllowedError):
    """A per-spawn permission mode would loosen the configured one."""

    code = "ACP_PERMISSION_MODE_NOT_ALLOWED"


class AcpHarnessModeNotAllowedError(AcpError):
    """A harness session mode that may stop the harness asking, without ``approve-all``."""

    code = "ACP_HARNESS_MODE_NOT_ALLOWED"


def _ctx_attr(ctx: Any, name: str, default: Any = None) -> Any:
    if ctx is None:
        return default
    if isinstance(ctx, dict):
        return ctx.get(name, default)
    return getattr(ctx, name, default)


def is_unattended_ctx(ctx: Any) -> bool:
    """``True`` when ``ctx`` (a ``ToolContext`` or a dict) says no operator is
    present -- the same ``interaction_mode is UNATTENDED`` test
    ``tools/builtin/shell.py`` applies before queueing an exec approval."""
    mode = _ctx_attr(ctx, "interaction_mode")
    return str(getattr(mode, "value", mode) or "").lower() == "unattended"


#: What an ACP harness can do on its own. A requester that may not use these
#: itself must not get them by delegating to a harness.
_HARNESS_HOST_TOOLS: tuple[str, ...] = ("exec_command", "write_file")


def requester_lacks_host_tools(ctx: Any) -> bool:
    """``True`` when ``ctx``'s tool surface withholds a shell or file writes."""
    if ctx is None:
        return False
    allowed = _ctx_attr(ctx, "allowed_tools")
    denied = _ctx_attr(ctx, "denied_tools") or ()
    return any(
        tool in denied or (allowed is not None and tool not in allowed)
        for tool in _HARNESS_HOST_TOOLS
    )


def requester_confined(ctx: Any) -> bool:
    """``True`` when ``ctx``'s writes are confined in a way a harness cannot honour.

    Workspace lockdown or write-deny globs on the turn itself, or a ceiling
    inherited from a turn that ran under the sandbox, workspace lockdown or
    write-deny globs: the harness runs on the host with its own file and shell
    tools, outside all of them. Whether the turn's own commands run under the
    sandbox depends on the gateway's sandbox runtime, which this package does not
    see; the spawn and send tools check that too
    (``agentos.tools.builtin.acp_spawn.acp_drive_refusal``).
    """
    if _ctx_attr(ctx, "workspace_lockdown", False) or _ctx_attr(
        ctx, "workspace_write_deny_globs", ()
    ):
        return True
    ceiling = _ctx_attr(ctx, "authority_ceiling")
    return ceiling is not None and bool(
        getattr(ceiling, "sandboxed", False)
        or getattr(ceiling, "workspace_lockdown", False)
        or getattr(ceiling, "write_deny_globs", ())
    )


def agent_allowed(config: AcpConfig, agent_id: str) -> bool:
    """Whether ``agent_id`` passes ``[acp].allowed_agents`` (``*`` = any)."""
    aid = normalize_agent_id(agent_id)
    allowed = {normalize_agent_id(a) for a in config.allowed_agents if str(a).strip()}
    return "*" in allowed or aid in allowed


def check_spawn_allowed(
    config: AcpConfig,
    agent_id: str,
    *,
    requester_ctx: Any = None,
    permission_mode: str | None = None,
    attended: bool | None = None,
    owner_agent: str | None = None,
    job_grant: bool = False,
) -> str:
    """Raise :class:`AcpAgentNotAllowedError` unless this spawn may proceed.

    Returns the normalized harness id. ``requester_ctx`` is the spawning
    turn's ``ToolContext`` (or a dict with the same field names, or
    ``None`` for an operator-initiated spawn). ``permission_mode`` is the
    mode the session will run under (see :func:`effective_permission_mode`);
    defaults to the configured one. ``attended`` says whether the operator
    can answer the session's prompts (the caller works it out from who started
    the chain); unset, ``requester_ctx``'s interaction mode decides.
    ``owner_agent`` is the AgentOS agent that owns the spawn, named in the
    refusal. ``job_grant``: the requester is a scheduled run the gateway owner
    granted this harness (the caller checked the grant). The grant stands in for
    the run's own shell and file tools, and what the session's fixed mode does
    not approve is rejected rather than asked, so neither the host-tools check
    nor the unattended one applies; confinement still does.
    """
    aid = normalize_agent_id(agent_id)
    if not config.enabled:
        raise AcpAgentNotAllowedError(
            "ACP harness sessions are disabled ([acp].enabled = false).",
            agent_id=aid,
            reason="disabled",
        )
    if not aid:
        raise AcpAgentNotAllowedError("No ACP agent id given.", agent_id=aid, reason="empty")
    if not agent_allowed(config, aid):
        raise AcpAgentNotAllowedError(
            f"ACP agent {aid!r} is not in [acp].allowed_agents.",
            agent_id=aid,
            reason="not_allowed",
            allowed_agents=list(config.allowed_agents),
        )
    if get_harness(aid) is None and aid not in config.agents:
        raise AcpAgentNotAllowedError(
            f"Unknown ACP agent {aid!r}: not a built-in harness and no [acp.agents.{aid}] entry.",
            agent_id=aid,
            reason="unknown",
        )
    if requester_confined(requester_ctx):
        raise AcpAgentNotAllowedError(
            "ACP harness sessions run on the host with their own file and shell tools, so a "
            "workspace-locked run, or one started by a sandboxed or write-restricted turn, "
            "cannot start one.",
            agent_id=aid,
            reason="sandboxed_requester",
        )
    if job_grant:
        return aid
    if requester_lacks_host_tools(requester_ctx):
        raise AcpAgentNotAllowedError(
            "ACP harness sessions run on the host with their own file and shell tools, so a "
            "run whose tool policy withholds exec_command or write_file cannot start one.",
            agent_id=aid,
            reason="restricted_requester",
        )
    mode = permission_mode or config.permission_mode
    unattended = (not attended) if attended is not None else is_unattended_ctx(requester_ctx)
    if unattended and mode in _ASKS_FOR_WRITES and config.non_interactive_permissions == "fail":
        # ``approve-reads`` asks for every edit and command too: the bridge would
        # fail the harness's first write, so refuse now and say what works.
        raise AcpAgentNotAllowedError(
            "Nobody can answer this harness's permission prompts: this run is unattended "
            "(you did not start it yourself at the console or in your own direct message), "
            f"its permission mode is {mode!r} ({_mode_source(config, owner_agent)}) and "
            "[acp].non_interactive_permissions is 'fail', so its first edit or command would "
            "fail. " + unattended_fix_hint(config, owner_agent),
            agent_id=aid,
            reason="unattended_requester",
            permission_mode=mode,
        )
    return aid


#: Modes under which a harness's edits and commands go to a person.
_ASKS_FOR_WRITES: frozenset[str] = frozenset({"ask", "approve-reads"})


def agent_permission_mode(config: AcpConfig, owner_agent: str | None) -> PermissionMode | None:
    """``[acp].agent_permission_modes`` for ``owner_agent``, or ``None`` when unset.

    ``owner_agent`` is a canonical agent id (the config normalizes its keys).
    """
    modes = getattr(config, "agent_permission_modes", None) or {}
    if not owner_agent or not isinstance(modes, dict):
        return None
    value = modes.get(owner_agent)
    return cast(PermissionMode, value) if value in _STRICTNESS else None


def owner_worktree_mode(config: AcpConfig) -> PermissionMode | None:
    """``[acp].owner_worktree_mode``, or ``None`` for a config without the field."""
    value = getattr(config, "owner_worktree_mode", None)
    return cast(PermissionMode, value) if value in _STRICTNESS else None


#: What an unset ``[acp].owner_worktree_mode`` gives a harness of a chain the
#: owner started, in a managed worktree or an ``[acp].allowed_cwds`` directory,
#: per ``permissions.mode`` name (``agentos.permission_modes.PUBLIC_MODES``) of
#: the turn. The same as the turn's own tools: Auto runs everything but a command
#: that cannot be taken back, Bypass asks nothing. ``ask`` is not here: every
#: change asks first there, so the harness is held to ``[acp].permission_mode``.
_TURN_MODE_HARNESS_MODES: dict[str, PermissionMode] = {"auto": "auto", "bypass": "approve-all"}


def follows_turn_mode(config: AcpConfig) -> bool:
    """Whether ``[acp].owner_worktree_mode`` is unset, so the turn's mode decides it.

    Unset is ``None`` on the config model, which a config save never writes
    (``GatewayConfig.to_toml_dict`` drops ``None``). A config object without the
    field at all is not "unset": it keeps the gateway-wide mode, as before.
    """
    return hasattr(config, "owner_worktree_mode") and owner_worktree_mode(config) is None


def derived_worktree_mode(gateway: PermissionMode, turn_mode: str | None) -> PermissionMode:
    """The mode of an owner-started turn's harness when the owner set none.

    For a harness in a managed worktree or an ``[acp].allowed_cwds`` directory.
    A pure function of the gateway-wide mode and the turn's ``permissions.mode``
    name (never stored): ``ask`` keeps *gateway* (``[acp].permission_mode``, so
    the prompts come to the owner); ``auto`` is ``auto`` (only a command that
    cannot be taken back is asked about) and ``bypass`` is ``approve-all``,
    neither ever stricter than *gateway*. A turn without a mode (``None``) is
    ``approve-all``: that is what a session row keeps, so that each turn's own
    mode, read when the turn starts, is what decides.
    """
    if turn_mode is None:
        return "approve-all"
    derived = _TURN_MODE_HARNESS_MODES.get(turn_mode)
    if derived is None:
        return gateway
    return derived if _STRICTNESS[derived] <= _STRICTNESS[gateway] else gateway


def cwd_in_allowed_cwds(config: AcpConfig, cwd: Any) -> bool:
    """Whether *cwd* is one of ``[acp].allowed_cwds`` or a directory under one.

    Read from *config* now, with symlinks resolved on both sides: a directory
    the owner has since taken off the list no longer counts.
    """
    if not isinstance(cwd, (str, os.PathLike)) or not str(cwd).strip():
        return False
    path = os.path.realpath(os.path.expanduser(str(cwd).strip()))
    for raw in getattr(config, "allowed_cwds", None) or []:
        if not raw or not str(raw).strip():
            continue
        root = os.path.realpath(os.path.expanduser(str(raw).strip()))
        try:
            if os.path.commonpath([path, root]) == root:
                return True
        except ValueError:  # different drives
            continue
    return False


def configured_permission_mode(
    config: AcpConfig,
    owner_agent: str | None,
    *,
    owner_worktree: bool = False,
    owner_allowed_cwd: bool = False,
    turn_mode: str | None = None,
) -> PermissionMode:
    """The mode the owner set for ``owner_agent``'s harnesses, read from *config* now.

    Its ``[acp].agent_permission_modes`` entry, else ``[acp].permission_mode``. A
    gateway-wide ``deny-all`` is the stop for every agent: it wins over any entry.
    *owner_worktree*: the harness works in a managed git worktree for a chain the
    gateway owner started themself; without an entry for the agent its mode is
    ``[acp].owner_worktree_mode`` instead of the gateway-wide one. When that key
    is unset it follows *turn_mode*, the ``permissions.mode`` name of the turn
    itself (:func:`derived_worktree_mode`); an explicit value always wins.
    *owner_allowed_cwd*: the same chain's harness works in an
    ``[acp].allowed_cwds`` directory. It follows *turn_mode* the same way while
    ``[acp].owner_worktree_mode`` is unset; a value there is about managed
    worktrees only and leaves such a directory on the gateway-wide mode.
    """
    gateway = config.permission_mode
    if gateway == "deny-all":
        return gateway
    entry = agent_permission_mode(config, owner_agent)
    if entry is None and (owner_worktree or owner_allowed_cwd):
        if follows_turn_mode(config):
            return derived_worktree_mode(gateway, turn_mode)
        if owner_worktree:
            return owner_worktree_mode(config) or gateway
    return entry or gateway


#: Origin key of a harness session a scheduled job's granted run started: a
#: reference to the run's grant (``agentos.tools.job_grants.grant_ref``).
JOB_GRANT_ORIGIN_KEY = "job_grant"

_job_mode_resolver: Callable[[str], str | None] | None = None


def set_job_mode_resolver(resolver: Callable[[str], str | None] | None) -> None:
    """Install the lookup from a row's grant reference to the live job's mode.

    ``agentos.tools.job_grants`` owns the grants (this package imports nothing
    above it) and installs itself here.
    """
    global _job_mode_resolver
    _job_mode_resolver = resolver


#: Origin key of a harness turn whose sender is in a chain the gateway owner
#: started: a reference to that chain's root (``tools.authority.root_ref``).
OWNER_ROOT_ORIGIN_KEY = "owner_root"
#: Origin key of a harness session whose cwd is a managed git worktree.
MANAGED_WORKTREE_ORIGIN_KEY = "managed_worktree"

_owner_root_resolver: Callable[[str], bool] | None = None


def set_owner_root_resolver(resolver: Callable[[str], bool] | None) -> None:
    """Install the check that a row's root reference is still live.

    ``agentos.tools.authority`` holds the roots in memory (this package imports
    nothing above it); ``agentos.tools.job_grants`` installs the check here.
    """
    global _owner_root_resolver
    _owner_root_resolver = resolver


#: What a turn on a harness session carries of its sender
#: (``acp_spawn.harness_binding``). The row holds the spawn's under the same names.
_BINDING_KEYS = (
    "attended",
    "requested_by",
    "sender_agent",
    JOB_GRANT_ORIGIN_KEY,
    OWNER_ROOT_ORIGIN_KEY,
)


def bound_origin(origin: Mapping[str, Any], binding: Mapping[str, Any] | None) -> dict[str, Any]:
    """*origin* as one turn reads it: the session's own keys, and the turn's sender.

    A key *binding* lacks is nobody's, never the row's. Without a binding (a
    turn queued before turns carried one) the row's sender stands in.
    """
    bound = dict(origin)
    if binding is not None:
        bound.update({key: binding.get(key) for key in _BINDING_KEYS})
    return bound


def _row_owner_rooted(origin: Mapping[str, Any]) -> bool:
    """Whether the sender *origin* names is in a live chain the owner started."""
    ref = origin.get(OWNER_ROOT_ORIGIN_KEY)
    if not isinstance(ref, str) or not ref or _owner_root_resolver is None:
        return False
    return _owner_root_resolver(ref) is True


def row_owner_allowed_cwd(config: AcpConfig, origin: Mapping[str, Any] | None) -> bool:
    """The row's side of following the turn's mode in an ``[acp].allowed_cwds`` directory.

    The session's cwd is under a directory *config* lists now, and the sender
    *origin* names is in a chain the gateway owner started, which the gateway
    still holds in memory. Necessary, never enough, exactly as
    :func:`row_owner_worktree`: the caller also requires the turn itself to be
    the owner's.
    """
    if not isinstance(origin, Mapping) or not cwd_in_allowed_cwds(config, origin.get("cwd")):
        return False
    return _row_owner_rooted(origin)


def row_owner_worktree(origin: Mapping[str, Any] | None) -> bool:
    """The row's side of ``[acp].owner_worktree_mode``: necessary, never enough.

    The session's cwd is a managed git worktree and the sender *origin* names
    (the turn's own, else the spawn's: :func:`bound_origin`) is in a chain the
    gateway owner started, which the gateway still holds in memory. ``False``
    for any other row, a follow-up from anyone else, and every row after a
    restart. A turn that carries no root of its own (``sessions.send``, a wake,
    a recovered turn) finds the spawn's here, so the caller also requires the
    turn itself to be the owner's
    (``AcpSessionManager.turn_permission_mode``'s *owner_rooted*).
    """
    if not isinstance(origin, Mapping) or origin.get(MANAGED_WORKTREE_ORIGIN_KEY) is not True:
        return False
    return _row_owner_rooted(origin)


def row_job_mode(origin: Mapping[str, Any] | None) -> str | None:
    """The fixed mode of the live scheduled-job grant a session row runs under.

    ``None`` for any other row, and for a granted row once its run has ended
    (or after a restart): its next turn is then held to the ordinary rules.
    """
    ref = origin.get(JOB_GRANT_ORIGIN_KEY) if isinstance(origin, Mapping) else None
    if not isinstance(ref, str) or not ref or _job_mode_resolver is None:
        return None
    mode = _job_mode_resolver(ref)
    return mode if mode in _STRICTNESS else None


def job_permission_mode(
    config: AcpConfig, job_mode: str, owner_agent: str | None
) -> PermissionMode:
    """The mode a scheduled job's granted harness runs under, read from *config* now.

    The job's own fixed mode (the gateway owner chose it for this job, so the
    gateway-wide default does not apply), made stricter by the owning agent's
    ``[acp].agent_permission_modes`` entry when it has one. A gateway-wide
    ``deny-all`` is the stop for every harness and wins here too.
    """
    if config.permission_mode == "deny-all":
        return "deny-all"
    mode = stricter_mode(job_mode, agent_permission_mode(config, owner_agent))
    return mode if mode is not None else "deny-all"


def stricter_mode(*modes: str | None) -> PermissionMode | None:
    """The strictest of *modes* (``None`` and unknown values skipped)."""
    known = [m for m in modes if m in _STRICTNESS]
    if not known:
        return None
    return cast(PermissionMode, max(known, key=lambda m: _STRICTNESS[str(m)]))


def turn_permission_mode(
    config: AcpConfig,
    *,
    saved: str | None,
    owner_agent: str | None,
    sender_agent: str | None = None,
    job_mode: str | None = None,
    owner_worktree: bool = False,
    owner_allowed_cwd: bool = False,
    turn_mode: str | None = None,
) -> PermissionMode:
    """The mode one harness turn runs under: never looser than the owner allows now.

    The stricter of the mode *saved* on the session row at spawn, the mode the
    live config gives the session's owning agent, and (for a follow-up another
    agent sent) the mode it gives *sender_agent*. Removing an agent's entry or a
    gateway-wide ``deny-all`` reaches a session on its next turn; a row can only
    make it stricter. *job_mode* is set for a turn that runs under a scheduled
    job's live grant (:func:`job_permission_mode` then gives the owner's side).
    *owner_worktree* (:func:`row_owner_worktree`) and *owner_allowed_cwd*
    (:func:`row_owner_allowed_cwd`) read both agents' side as
    :func:`configured_permission_mode` does for them, with *turn_mode* (this very
    turn's ``permissions.mode`` name, never one kept on the row).
    """
    if job_mode:
        owner = job_permission_mode(config, job_mode, owner_agent)
        return stricter_mode(saved, owner) or owner
    owner = configured_permission_mode(
        config,
        owner_agent,
        owner_worktree=owner_worktree,
        owner_allowed_cwd=owner_allowed_cwd,
        turn_mode=turn_mode,
    )
    sender = (
        configured_permission_mode(
            config,
            sender_agent,
            owner_worktree=owner_worktree,
            owner_allowed_cwd=owner_allowed_cwd,
            turn_mode=turn_mode,
        )
        if sender_agent and sender_agent != owner_agent
        else None
    )
    return stricter_mode(saved, owner, sender) or owner


def check_harness_mode(agent_id: str, harness_mode: str | None, permission_mode: str) -> None:
    """Raise :class:`AcpHarnessModeNotAllowedError` unless *harness_mode* may be used.

    A harness's own session mode can stop it asking at all (Claude Code
    ``bypassPermissions``, Codex ``full-access``, Gemini ``yolo``): its edits and
    commands then never reach the AgentOS permission bridge. Only a mode the
    registry lists as keeping the harness's prompts (``strict_modes``) is allowed
    whatever *permission_mode*; any other, unknown ones included, needs
    ``approve-all``, under which nothing asks anyway.
    """
    mode = str(harness_mode or "").strip()
    if not mode or permission_mode == "approve-all" or is_strict_mode(agent_id, mode):
        return
    harness = get_harness(agent_id)
    strict = sorted(harness.strict_modes) if harness is not None else []
    allowed = (
        f" Modes that keep its prompts: {', '.join(strict)}."
        if strict
        else " No mode of this harness is known to keep its prompts."
    )
    raise AcpHarnessModeNotAllowedError(
        f"harness_mode {mode!r} may let harness {normalize_agent_id(agent_id)!r} edit files "
        f"and run commands without asking, and this session's permission mode is "
        f"{permission_mode!r}, not 'approve-all'.{allowed} Leave harness_mode unset to keep "
        "the harness's default.",
        harness_mode=mode,
        permission_mode=permission_mode,
    )


def _mode_source(
    config: AcpConfig,
    owner_agent: str | None,
    *,
    owner_worktree: bool = False,
    owner_allowed_cwd: bool = False,
) -> str:
    if config.permission_mode == "deny-all":
        return "[acp].permission_mode"
    if agent_permission_mode(config, owner_agent) is not None:
        return f"[acp].agent_permission_modes for agent {owner_agent!r}"
    if owner_worktree and owner_worktree_mode(config) is not None:
        return "[acp].owner_worktree_mode"
    if (owner_worktree or owner_allowed_cwd) and follows_turn_mode(config):
        return (
            "this turn's permission mode, which a harness in a managed worktree or an "
            "[acp].allowed_cwds directory follows while [acp].owner_worktree_mode is unset "
            "(Ask keeps [acp].permission_mode, Auto is 'auto', Bypass is 'approve-all')"
        )
    return "[acp].permission_mode"


def _toml_inline_table(values: dict[str, str]) -> str:
    """``{ a = "x", b = "y" }``: what ``agentos config set`` parses (a TOML value)."""
    import json
    import re

    def _key(name: str) -> str:
        return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)

    return "{ " + ", ".join(f"{_key(k)} = {json.dumps(v)}" for k, v in values.items()) + " }"


def unattended_fix_hint(config: AcpConfig, owner_agent: str | None) -> str:
    """What makes a harness work when nobody can answer its prompts.

    Shown by the spawn refusal and by the bridge when a prompt cannot be
    answered. Other agents' entries are not repeated here (the text reaches the
    model and the chat); the hint says to keep them.
    """
    agent = owner_agent or "<agent id>"
    value = _toml_inline_table({agent: "approve-all"})
    return (
        "To make it work, start the work yourself from the console or your own direct "
        "message (the harness's prompts then come to you), or ask the gateway owner to let "
        f"the harnesses of agent {agent!r} work without asking: "
        f"`agentos config set acp.agent_permission_modes '{value}'` (the value replaces the "
        "whole table, so keep any agents already listed; then spawn with worktree=true or a "
        "cwd under [acp].allowed_cwds). That key is held for the gateway "
        "owner: an agent cannot set it, and an edit of the config file applies only after "
        "`agentos config reload`."
    )


def effective_permission_mode(
    config: AcpConfig,
    override: str | None = None,
    *,
    allow_loosen: bool = False,
    owner_agent: str | None = None,
    job_mode: str | None = None,
    owner_worktree: bool = False,
    owner_allowed_cwd: bool = False,
    turn_mode: str | None = None,
) -> PermissionMode:
    """The permission mode a new session runs under.

    The configured mode is :func:`configured_permission_mode` for
    ``owner_agent``. ``override``
    (per-spawn) wins when it is at least as strict as that. Loosening (for
    example ``ask`` -> ``approve-all``) is only honoured with
    ``allow_loosen=True`` -- an operator choice, never one the agent makes for
    itself. With *job_mode* (a scheduled job's granted harness) the configured
    mode is :func:`job_permission_mode`. *owner_worktree*, *owner_allowed_cwd*,
    *turn_mode*: see :func:`configured_permission_mode`.
    """
    base = (
        job_permission_mode(config, job_mode, owner_agent)
        if job_mode
        else configured_permission_mode(
            config,
            owner_agent,
            owner_worktree=owner_worktree,
            owner_allowed_cwd=owner_allowed_cwd,
            turn_mode=turn_mode,
        )
    )
    if override is None or not str(override).strip():
        return base
    value = str(override).strip().lower()
    if value not in _STRICTNESS:
        raise ValueError(
            f"permission_mode must be one of: {', '.join(PERMISSION_MODES)} (got {override!r})"
        )
    if _STRICTNESS[value] < _STRICTNESS[base] and not allow_loosen:
        source = (
            "this scheduled job's coding-harness grant"
            if job_mode
            else _mode_source(
                config,
                owner_agent,
                owner_worktree=owner_worktree,
                owner_allowed_cwd=owner_allowed_cwd,
            )
        )
        raise AcpPermissionModeNotAllowedError(
            f"permission_mode {value!r} is looser than the configured {base!r} "
            f"({source}); only the gateway owner can loosen it.",
            requested=value,
            configured=base,
        )
    return cast(PermissionMode, value)


class AcpAdmission:
    """Counts live harness sessions against ``[acp].max_concurrent``.

    ``acquire(key)`` admits a session (idempotent per key) or raises
    :class:`AcpConcurrencyLimitError`; ``release(key)`` frees the slot
    (idempotent). Thread-safe; the limit is re-read from the config on every
    call so a config reload applies to the next spawn.
    """

    def __init__(self, config: AcpConfig | None = None, *, limit: int | None = None) -> None:
        self._config = config
        self._limit = limit
        self._active: set[str] = set()
        self._lock = threading.Lock()

    @property
    def limit(self) -> int:
        if self._limit is not None:
            return self._limit
        if self._config is not None:
            return int(self._config.max_concurrent)
        return 8

    def acquire(self, key: str) -> None:
        with self._lock:
            if key in self._active:
                return
            if len(self._active) >= self.limit:
                raise AcpConcurrencyLimitError(
                    f"{len(self._active)} ACP harness sessions are already running "
                    f"([acp].max_concurrent = {self.limit}). Close one first.",
                    active=len(self._active),
                    limit=self.limit,
                )
            self._active.add(key)
        log.debug("acp.policy.admitted", key=key, active=len(self._active))

    def release(self, key: str) -> None:
        with self._lock:
            self._active.discard(key)

    def active(self) -> int:
        with self._lock:
            return len(self._active)

    def has_capacity(self) -> bool:
        with self._lock:
            return len(self._active) < self.limit


__all__ = [
    "PERMISSION_MODES",
    "UNASKED_WRITE_MODES",
    "AcpAdmission",
    "AcpConcurrencyLimitError",
    "AcpConfig",
    "AcpHarnessModeNotAllowedError",
    "AcpPermissionModeNotAllowedError",
    "PermissionMode",
    "agent_allowed",
    "agent_permission_mode",
    "bound_origin",
    "check_harness_mode",
    "check_spawn_allowed",
    "configured_permission_mode",
    "cwd_in_allowed_cwds",
    "derived_worktree_mode",
    "effective_permission_mode",
    "follows_turn_mode",
    "is_unattended_ctx",
    "JOB_GRANT_ORIGIN_KEY",
    "MANAGED_WORKTREE_ORIGIN_KEY",
    "OWNER_ROOT_ORIGIN_KEY",
    "job_permission_mode",
    "owner_worktree_mode",
    "row_job_mode",
    "row_owner_allowed_cwd",
    "row_owner_worktree",
    "set_job_mode_resolver",
    "set_owner_root_resolver",
    "stricter_mode",
    "turn_permission_mode",
    "unattended_fix_hint",
]
