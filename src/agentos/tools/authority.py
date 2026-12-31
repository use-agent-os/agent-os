"""Caller authority: derived work never exceeds the context that created it.

A turn can start work that runs somewhere else: ``sessions_spawn`` queues a
child on its own session, ``sessions_send`` queues a turn on another session,
and the ``cron`` tool schedules an unattended job. That work is resolved
later, for its own agent and session, so without a ceiling it would get the
*target's* tool surface and elevation -- a tool-restricted channel turn could
reach a shell by asking another session to run it.

The creator's effective authority is captured as a :class:`ToolAuthority`,
carried in the derived turn's route metadata under
:data:`AUTHORITY_METADATA_KEY`, and re-applied after every policy layer
(``resolve_runtime_tool_surface``), so config policy for the derived turn can
only narrow it further. Elevation is capped the same way, including the
per-session ``/elevated`` mode the shell tool falls back to.

The creator's confinement rides along, and for each the stricter side wins:
a creator whose processes ran under the sandbox makes the derived turn's run
there too (refused when the sandbox is off), workspace lockdown applies if
either side had it, and the write-deny globs are the union of both.

The ceiling is monotone: it can remove tools, lower elevation and add
confinement, never the reverse. That makes it safe to read from route
metadata even where that metadata is partly caller-supplied, and a malformed
entry fails closed. A ceiling stored before the confinement fields existed
reads as carrying none (no sandbox requirement, no lockdown, no globs), which
is what it enforced when it was written: those rows keep their tool and
elevation bounds and are not refused for the missing fields.

Three fields are not bounds but claims, and none is believed on its own:
``root_token`` (the chain started with you), ``acp_run_grant`` (the chain
runs under a scheduled job's coding-harness grant,
:mod:`agentos.tools.job_grants`) and ``job_run`` (the chain runs under a
scheduled job you elevated). Each is a random id the gateway issued and
holds in memory, so a value nobody issued, one read back from storage, or one
whose run has ended counts for nothing.

``unlock`` is the fourth such id: a browser chat's (``gateway.chat_unlock``).
Its ceiling caps elevation at Ask; the token only says where to look, at each
tool call, whether that chat is unlocked now (:func:`unlocked_elevation`).
Storage never keeps it, so work read back later runs at the cap. The chain's
browser origin is a bound instead (``browser_origin``): kept in storage, never
cleared at any depth (:func:`browser_chain`), so a coding harness any work of
that chain starts asks unless the work follows a live unlock.

A subagent has no elevation of its own. In a chain you started yourself, or
under a scheduled job you elevated, it runs at the elevation its ceiling
carries (:func:`inherited_elevation`): what the turn that started the chain
had, never ``full``. Every other subagent stays unelevated.
"""

from __future__ import annotations

import contextlib
import hashlib
import secrets
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

import structlog

from agentos.tools.types import CallerKind, InteractionMode, ToolAuthority, ToolContext, UnlockRef

log = structlog.get_logger(__name__)

AUTHORITY_METADATA_KEY = "caller_authority"

#: The ceiling field (and the cron route-metadata key) of a scheduled run's
#: harness grant token (``agentos.tools.job_grants.ACP_RUN_GRANT_KEY``).
ACP_RUN_GRANT_FIELD = "acp_run_grant"
#: The ceiling field (and the cron route-metadata key) of an elevated scheduled
#: run's token (``agentos.tools.job_grants.JOB_RUN_KEY``).
JOB_RUN_FIELD = "job_run"
#: The ceiling fields of a browser chat's unlock (``gateway.chat_unlock``).
UNLOCK_FIELDS = ("unlock", "unlock_elevated")
#: Ceiling fields the task ledger and the goal store never keep or give back.
_MEMORY_ONLY_FIELDS = ("root_token", "root_ref", ACP_RUN_GRANT_FIELD, JOB_RUN_FIELD, *UNLOCK_FIELDS)

_ELEVATION_RANK: dict[str, int] = {"on": 1, "bypass": 2, "full": 3}
_OPERATOR_CALLERS: frozenset[CallerKind] = frozenset({CallerKind.CLI, CallerKind.WEB})
#: The requester kind an unsigned turn from a browser's passkey session records
#: (``gateway.rpc_sessions.BROWSER_SESSION_TURN_AUTHORITY``): not the operator's.
BROWSER_SESSION_REQUESTER = "device_session"
#: The requester kind recorded for work your own direct message starts
#: (:func:`owner_dm`): it counts as the operator's, like a CLI/Web one.
OWNER_DM_REQUESTER = "owner_dm"

#: Denied to every API turn and to work derived from it (wakes/subagents).
#: Keep this in the tools layer so authority restore can enforce current API
#: restrictions without importing from gateway.
#: The skill tools change what every agent's later turns are told to do (one
#: skills directory serves all agents) or install packages on the host.
API_DENIED_TOOLS = frozenset(
    {
        "cron",
        "acp",
        "gateway",
        "node",
        "skill_create",
        "skill_edit",
        "skill_delete",
        "skill_install_community",
        "install_skill_deps",
    }
)
_OPERATOR_CALLER_VALUES: frozenset[str] = frozenset(
    {*(kind.value for kind in _OPERATOR_CALLERS), OWNER_DM_REQUESTER}
)
_DENY_ALL = ToolAuthority(
    allowed_tools=frozenset(),
    restricted=True,
    sandboxed=True,
    workspace_lockdown=True,
)


def elevation_rank(mode: str | None) -> int:
    """How far *mode* elevates: 0 for none, then ``on`` < ``bypass`` < ``full``."""
    return _ELEVATION_RANK.get(mode or "", 0)


_rank = elevation_rank


def cap_elevated(mode: str | None, ceiling: ToolAuthority | None) -> str | None:
    """Return *mode* lowered to the ceiling's elevation, if it is above it."""
    if ceiling is None:
        return mode
    if ceiling.sandboxed:
        # Host exec is what elevation buys; a sandboxed creator had none.
        return None
    if _rank(mode) <= _rank(ceiling.elevated):
        return mode
    return ceiling.elevated if _rank(ceiling.elevated) > 0 else None


def _lower(first: str | None, second: str | None) -> str | None:
    """The lower of two elevations; ``None`` when either is none."""
    if _rank(first) == 0 or _rank(second) == 0:
        return None
    return first if _rank(first) <= _rank(second) else second


def _browser_ceiling(ceiling: ToolAuthority) -> bool:
    """Whether *ceiling* was captured in a browser chat's chain, at any depth.

    The browser's own turn records :data:`BROWSER_SESSION_REQUESTER`; work it
    starts records its own kind (``subagent`` from the second hop on) and keeps
    the chain's ``browser_origin``, so both are read. Without the second, a
    subagent's own subagent lost the chain's Ask and ran as nobody's turn.
    """
    return ceiling.caller_kind == BROWSER_SESSION_REQUESTER or ceiling.browser_origin


def _unlock_scope(ctx: ToolContext) -> tuple[str, str | None] | None:
    """The unlock *ctx* may follow and the most it lifts to, or ``None``.

    Three kinds of turn follow a browser chat's unlock, while they run in memory,
    as in a chain you started at the desktop: the turn that browser's own request
    started in that chat (``ctx.unlock``, set by the route and never carried to a
    derived turn), its subagents at every depth, and the wake their completion
    sends back to the turn that spawned them (``ctx.unlock`` again, set by the
    task runtime on that wake alone: :func:`wake_unlock`), and so on down the
    chain. A turn queued or resumed on the chat, a turn sent to another session,
    a goal and a scheduled job run locked, and so do their subagents and their
    wakes: the token is never handed on from them (:func:`authority_from_context`).
    A subagent or a wake gets ``bypass`` at most, as in a chain you started yourself.
    """
    ceiling = ctx.authority_ceiling
    if ceiling is None or not ceiling.unlock or not _browser_ceiling(ceiling):
        return None
    if ctx.caller_kind is CallerKind.SUBAGENT:
        bound = ceiling.unlock_elevated
        return ceiling.unlock, "bypass" if bound == "full" else bound
    ref = ctx.unlock
    if ctx.caller_kind in _UNLOCK_REF_CALLERS and ref is not None and ref.token == ceiling.unlock:
        return ceiling.unlock, _lower(ref.elevated or "full", ceiling.unlock_elevated)
    return None


#: The callers whose route may carry an unlock ref: the browser's own turn (``WEB``)
#: and a wake the task runtime queued on a bare route (``AGENT``, :func:`wake_unlock`).
_UNLOCK_REF_CALLERS: frozenset[CallerKind] = frozenset({CallerKind.WEB, CallerKind.AGENT})


def wake_unlock(
    caller_kind: CallerKind, ref: UnlockRef | None, ceiling: ToolAuthority | None
) -> UnlockRef | None:
    """The unlock the completion wake of a turn on this route follows, or ``None``.

    *caller_kind*, *ref* and *ceiling* are the turn's route as the task runtime
    queued it. A turn that follows a browser chat's unlock itself
    (:func:`_unlock_scope`: the browser's own turn, a subagent of it, a wake that
    follows) has the wake its children send back follow it too, held to
    ``bypass`` like a subagent: the task runtime puts the returned ref on that
    wake's route and the token back in its ceiling, which the task ledger never
    keeps. Like the rest of the chain it is looked up at each tool call: a lock,
    an expiry or a revocation bites at once, and a wake never slides the unlock's
    idle time (only a turn from the browser does). ``None`` for every other turn,
    so a wake of work that left or outlived the browser's turn stays locked.
    """
    scope = _unlock_scope(
        ToolContext(caller_kind=caller_kind, authority_ceiling=ceiling, unlock=ref)
    )
    if scope is None:
        return None
    token, bound = scope
    bound = "bypass" if bound == "full" else bound
    if _rank(bound) <= _rank("on"):
        return None
    return UnlockRef(token=token, elevated=bound)


def browser_chain(ctx: ToolContext | None) -> bool:
    """Whether *ctx* is a browser's chat turn or any work derived from one.

    Sticky like :data:`API_REQUESTER`: a subagent at any depth, a goal, a wake or a
    turn sent to another session keeps it (``ToolAuthority.browser_origin``, kept in
    storage), so the mark survives where the requester kind becomes ``subagent`` and
    the unlock token is dropped. A scheduled job does not carry it: the cron rules
    hold it (no harness without the owner's grant).
    """
    ceiling = ctx.authority_ceiling if ctx is not None else None
    if ceiling is None:
        return False
    return (
        ceiling.browser_origin
        or ceiling.caller_kind == BROWSER_SESSION_REQUESTER
        or bool(ceiling.unlock)
    )


def follows_live_unlock(ctx: ToolContext | None) -> bool:
    """Whether *ctx* runs above Ask now because its browser chat is unlocked.

    True only for the turns :func:`_unlock_scope` lets follow an unlock (the
    browser's own turn and its subagents, in memory) while the unlock lifts them.
    Work that outlives or leaves the turn (a goal, a wake, a queued or sent turn, a
    scheduled job) never follows one, whatever the chat's state.
    """
    if ctx is None or _unlock_scope(ctx) is None:
        return False
    return _rank(context_elevated(ctx)) > _rank("on")


def unlocked_elevation(ctx: ToolContext | None, mode: str | None) -> str | None:
    """*mode* lifted by the unlock of the browser chat *ctx* runs in, if it is unlocked now.

    Asked at every tool call (``context_elevated`` and the shell tool), never
    stored: a lock, an idle or absolute expiry, or a revoked device or ended
    device session takes effect at the next call (``gateway.chat_unlock``). The
    lift is to the owner's configured mode at most, and never above what the
    turn asked for or its ceiling allows (``ToolAuthority.unlock_elevated``). A
    turn with no elevation at all (sandboxed, or not the owner's) gets none.
    """
    if ctx is None or mode is None:
        return mode
    scope = _unlock_scope(ctx)
    if scope is None:
        return mode
    token, bound = scope
    from agentos.gateway.chat_unlock import get_chat_unlocks

    lifted = _lower(bound, get_chat_unlocks().elevation(token))
    return lifted if _rank(lifted) > _rank(mode) else mode


def _static_context_elevated(ctx: ToolContext) -> str | None:
    """:func:`context_elevated` without a chat unlock's lift: what a ceiling records."""
    mode = ctx.elevated if ctx.elevated in _ELEVATION_RANK else None
    if mode is None and ctx.session_key and not ctx.owner_dm:
        with contextlib.suppress(Exception):
            from agentos.gateway.approval_queue import get_approval_queue

            candidate = get_approval_queue().get_elevated_mode(ctx.session_key)
            if candidate in _ELEVATION_RANK:
                mode = candidate
    return cap_elevated(mode, ctx.authority_ceiling)


def context_elevated(ctx: ToolContext) -> str | None:
    """The elevation exec calls in *ctx* run with, after the ceiling.

    Mirrors the shell tool: ``ctx.elevated`` first, then the session's
    ``/elevated`` mode held by the approval queue. Your own direct message
    runs at exactly what the route set (``permissions.owner_dm_mode``, capped
    at the console's default), so a session mode left in the queue never
    lifts it. A browser chat's unlock lifts it while it lasts
    (:func:`unlocked_elevation`).
    """
    return unlocked_elevation(ctx, _static_context_elevated(ctx))


def owner_dm(ctx: ToolContext | None) -> bool:
    """Whether *ctx* is a turn you started in your own direct message.

    All of these hold: the route marked it (``permissions.owner_dm_mode`` is not
    ``"off"``), it is a channel turn, the gateway admitted it as a direct message
    from one sender listed in that channel entry's ``setup_approvers``
    (``OperatorOrigin(surface="channel_dm")``, never set for a merged batch of
    several senders), on a platform that authenticates the sender id, and it
    inherited no authority ceiling. The origin is never carried to a queued,
    woken or spawned turn, so none of those is an owner DM.
    """
    if ctx is None or not ctx.owner_dm or ctx.caller_kind is not CallerKind.CHANNEL:
        return False
    origin = ctx.operator_origin
    return (
        origin is not None
        and origin.surface == "channel_dm"
        and origin.verified_sender
        and bool(origin.sender_id)
        and ctx.sender_id == origin.sender_id
        and ctx.authority_ceiling is None
    )


def operator_caller(ctx: ToolContext | None) -> bool:
    """Whether *ctx* speaks for the operator: their own CLI/Web session or direct message.

    The envelope kind alone is not enough: a turn ``sessions_send`` queues on
    a web console session runs in that session's WEB envelope, but carries
    the ceiling of whoever sent it. It is the operator's only when it has no
    ceiling, or the ceiling was itself captured from a CLI/Web caller or your
    own direct message. A ceiling without a recorded caller kind is not the
    operator's. Your own direct message (:func:`owner_dm`) is too.
    """
    if ctx is None or ctx.agent_connection:
        return False
    if owner_dm(ctx):
        return True
    if ctx.caller_kind not in _OPERATOR_CALLERS:
        return False
    ceiling = ctx.authority_ceiling
    return ceiling is None or ceiling.caller_kind in _OPERATOR_CALLER_VALUES


#: The requester kind recorded for work an OpenAI-compatible API turn starts.
API_REQUESTER = CallerKind.API.value


def api_restricted(ctx: ToolContext | None) -> bool:
    """Whether *ctx* is an OpenAI-compatible API turn, or work one started.

    True for the API turn itself (``CallerKind.API``) and for any turn that
    inherited a ceiling captured from one: its subagents, their children, and
    a wake the runtime queues on the API session after the request ended.
    Those are held to the API turn's limits (own session tree, approvals
    refused rather than parked). A caller without such a ceiling -- the
    operator, a channel, cron, an ordinary agent wake -- is never affected.
    """
    if ctx is None:
        return False
    if ctx.caller_kind is CallerKind.API:
        return True
    ceiling = ctx.authority_ceiling
    return ceiling is not None and ceiling.caller_kind == API_REQUESTER


def api_ceiling(ctx: ToolContext | None) -> ToolAuthority | None:
    """The ceiling a process *ctx* starts takes back to the gateway, or ``None``.

    Only for :func:`api_restricted` work: a message its shell sends with the
    CLI starts a turn the API turn led to, held to the same limits. Every other
    turn's shell keeps the rules of an agent's connection alone.
    """
    return authority_from_context(ctx) if api_restricted(ctx) else None


def _requester_kind(ctx: ToolContext) -> str | None:
    """The caller kind to record for work *ctx* starts.

    A turn running in an operator envelope on someone else's behalf keeps
    the original requester's kind, so a second hop cannot launder it. Your
    own direct message records :data:`OWNER_DM_REQUESTER`, so the work it
    starts is yours the way console work is, and that kind sticks: a console
    turn your direct message queued records it again, however many hops on,
    so a gate that holds your direct message to the chat rules (cron) still
    sees it. :data:`API_REQUESTER` sticks the same way: a subagent's child or
    a wake several hops from an API turn still records it (:func:`api_restricted`).
    """
    if api_restricted(ctx):
        return API_REQUESTER
    # Even a console ceiling cannot turn an agent connection into an operator
    # on a later hop. An unknown requester keeps the derived work restricted.
    if ctx.agent_connection:
        return None
    if owner_dm(ctx):
        return OWNER_DM_REQUESTER
    if ctx.caller_kind in _OPERATOR_CALLERS:
        ceiling = ctx.authority_ceiling
        if not operator_caller(ctx):
            return ceiling.caller_kind if ceiling is not None else None
        if ceiling is not None and ceiling.caller_kind == OWNER_DM_REQUESTER:
            return OWNER_DM_REQUESTER
    return str(ctx.caller_kind.value)


def authority_restricted(ctx: ToolContext | None) -> bool:
    """Whether *ctx*'s tool surface was narrowed below the operator's.

    The operator's own interactive CLI/Web session is never restricted. Any
    other caller is when policy narrowed it (an agent/channel/sender tool
    policy, a cron allowlist) or when it inherited a restricted
    ceiling. A restricted caller may not delegate to another agent unless that
    agent's ``subagents.allow_agents`` names it.
    """
    if ctx is None:
        return False
    ceiling = ctx.authority_ceiling
    if ceiling is not None and ceiling.restricted:
        return True
    if ctx.caller_kind in _OPERATOR_CALLERS:
        return False
    return ctx.tool_policy_restricted or ctx.allowed_tools is not None


#: The exec tool whose availability, with host elevation, makes a session unrestricted.
_EXEC_TOOL = "exec_command"


def unrestricted_authority(ctx: ToolContext | None, *, sandbox_enabled: bool) -> str | None:
    """Why *ctx* is not unrestricted, or ``None`` when it is.

    Unrestricted means the session runs with the operator's own breadth: host exec with
    no approval prompt (elevation ``bypass`` or ``full`` after the ceiling), no sandbox, no
    allowlist and no tool policy narrowing it, the exec tool not denied, no workspace
    lockdown or write-deny globs, and no restricting ceiling. Anything this cannot
    establish counts as restricted: unknown is not unrestricted.

    ``bypass`` qualifies on purpose (it is the console default), but it is not ``full``:
    it keeps the sensitive-path floor, which a shell under ``bypass`` cannot write through.
    An automatic apply writes the gateway's config through the registry, so it grants
    something a ``bypass`` shell cannot do. This check is a gate on who may ask, not a claim
    that the shell could do the same.
    """
    if ctx is None:
        return "no tool context"
    ceiling = ctx.authority_ceiling
    if ceiling is not None and (
        ceiling.restricted
        or ceiling.allowed_tools is not None
        or ceiling.denied_tools
        or ceiling.sandboxed
        or ceiling.workspace_lockdown
        or ceiling.write_deny_globs
    ):
        return "a restricting authority ceiling"
    if sandbox_enabled:
        return "the sandbox is on"
    if ctx.tool_policy_restricted or ctx.allowed_tools is not None:
        return "a tool policy narrows the session"
    if _EXEC_TOOL in ctx.denied_tools:
        return "exec is denied"
    if ctx.workspace_lockdown:
        return "the workspace is locked down"
    if ctx.workspace_write_deny_globs:
        return "a write-deny policy narrows the session"
    if context_elevated(ctx) not in ("bypass", "full"):
        return "exec is not unrestricted (elevation is not bypass or full)"
    return None


def _sandbox_on() -> bool:
    """Whether the gateway's sandbox runtime is configured and enabled."""
    try:
        from agentos.sandbox.integration import get_runtime

        runtime = get_runtime()
    except Exception:
        return False
    return runtime is not None and bool(getattr(runtime.effective, "sandbox_enabled", False))


def turn_sandboxed(ctx: ToolContext | None) -> bool:
    """Whether *ctx*'s own commands run under the sandbox backend.

    The shell tool's test: the sandbox runtime is on and the turn's effective
    elevation (after its ceiling) is none.
    """
    return ctx is not None and context_elevated(ctx) is None and _sandbox_on()


def sandbox_required(ctx: ToolContext | None) -> bool:
    """Whether *ctx* inherited a ceiling that requires the sandbox."""
    ceiling = ctx.authority_ceiling if ctx is not None else None
    return ceiling is not None and ceiling.sandboxed


def sandbox_requirement_unmet(ctx: ToolContext | None) -> str | None:
    """Why *ctx* may not run a process or write a file, or ``None`` when it may.

    Work a sandboxed turn started has to run under the sandbox too. When the
    sandbox is off (turned off since the work was queued, say), that work is
    refused rather than run on the host.
    """
    if not sandbox_required(ctx) or _sandbox_on():
        return None
    return (
        "This run was started by a sandboxed turn, so it may only run commands and write "
        "files under the sandbox, and the sandbox is off."
    )


def _union_globs(*groups: Iterable[object]) -> tuple[str, ...]:
    merged: dict[str, None] = {}
    for group in groups:
        for pattern in group:
            text = str(pattern).strip()
            if text:
                merged.setdefault(text, None)
    return tuple(merged)


def _unlock_bound(ceiling: ToolAuthority) -> str | None:
    """The most the chat unlock *ceiling* follows could ever lift it to."""
    return None if ceiling.sandboxed else ceiling.unlock_elevated


def narrow_authority(first: ToolAuthority, second: ToolAuthority | None) -> ToolAuthority:
    """The intersection of two ceilings (provenance kept from *first*)."""
    if second is None:
        return first
    if first.allowed_tools is None:
        allowed = second.allowed_tools
    elif second.allowed_tools is None:
        allowed = first.allowed_tools
    else:
        allowed = first.allowed_tools & second.allowed_tools
    # A browser chat's unlock is kept only when both sides follow the same one, its
    # lift bounded by both; anything else leaves the work locked.
    unlock = first.unlock if first.unlock and first.unlock == second.unlock else None
    unlock_elevated = (
        _lower(_unlock_bound(first), _unlock_bound(second)) if unlock is not None else None
    )
    return replace(
        first,
        allowed_tools=allowed,
        denied_tools=first.denied_tools | second.denied_tools,
        elevated=cap_elevated(first.elevated, second),
        unlock=unlock,
        unlock_elevated=unlock_elevated,
        browser_origin=first.browser_origin or second.browser_origin,
        restricted=first.restricted or second.restricted,
        sandboxed=first.sandboxed or second.sandboxed,
        workspace_lockdown=first.workspace_lockdown or second.workspace_lockdown,
        write_deny_globs=_union_globs(first.write_deny_globs, second.write_deny_globs),
    )


#: How :func:`authority_covers` reads each field of a ceiling. Every field of
#: ``ToolAuthority`` is in exactly one set (a test holds that).
#: A bound: what the work may do. Compared.
BOUND_FIELDS = frozenset(
    {
        "allowed_tools",
        "denied_tools",
        "elevated",
        "restricted",
        "sandboxed",
        "workspace_lockdown",
        "write_deny_globs",
        "browser_origin",
    }
)
#: Who created the ceiling. Two sessions never share these; not compared.
IDENTITY_FIELDS = frozenset({"caller_kind", "agent_id", "session_key"})
#: A token the gateway issued: a root of yours, a scheduled job's run or
#: harness grant, a browser chat's unlock. It gives the work something its
#: bounds do not show, so a turn holding one is covered only by a sender
#: holding the same one.
CLAIM_FIELDS = frozenset({"root_token", "acp_run_grant", "job_run", "unlock", "unlock_elevated"})


def authority_covers(sender: ToolAuthority | None, running: ToolAuthority | None) -> bool:
    """Whether text from *sender* may be read under *running*'s authority.

    A steering message joins a running turn and is acted on with that turn's
    authority, whoever wrote it. That is safe only when the turn can do
    nothing its sender could not: narrowing the turn's ceiling by the
    sender's changes none of its bounds (:data:`BOUND_FIELDS`), and every
    claim the turn holds (:data:`CLAIM_FIELDS`) the sender holds too. Who
    created either ceiling does not matter.

    A turn with no ceiling has the authority of whoever started it directly
    (you, a channel, a job): never covered. A sender with no ceiling is a
    sender nothing is known of (every tool call has one,
    :func:`authority_from_context`): it covers nothing.

    This is the rule for a message from *another session*. Messages of one
    sender merged or steered into its own turn keep the stricter equality of
    ``task_runtime.same_standing``.
    """
    if running is None or sender is None:
        return False
    for name in CLAIM_FIELDS:
        held = getattr(running, name)
        if held is not None and getattr(sender, name) != held:
            return False
    narrowed = narrow_authority(running, sender)
    return all(getattr(narrowed, name) == getattr(running, name) for name in BOUND_FIELDS)


#: A chain you started yourself (:func:`operator_root`): at the console (Web, desktop or
#: CLI), or in your own direct message.
CONSOLE_ROOT = "console"
OWNER_DM_ROOT = "owner_dm"

_ROOT_TOKENS_MAX = 16384


@dataclass(frozen=True, slots=True)
class _RootEntry:
    root: str
    ref: str
    turn: tuple[str, str]


#: root token -> the root of the turn whose ceiling carries it. The map is in memory
#: and a token only ever travels inside in-memory route metadata: what the task ledger
#: and the goal store keep is :func:`root_ref` (a hash), which the route reader
#: ignores, so a value read from storage counts for nothing there. A token nobody
#: issued matches nothing, and after a restart no derived work has a root.
_ROOT_TOKENS: OrderedDict[str, _RootEntry] = OrderedDict()
#: root_ref(token) -> token, for a stored ceiling read back by the gateway itself.
_ROOT_REFS: dict[str, str] = {}
#: (root, session) -> its token: one token per session and root, so two sends from
#: the same chain carry equal ceilings (queued sends still merge).
_TURN_TOKENS: dict[tuple[str, str], str] = {}
_ROOT_TOKENS_LOCK = threading.Lock()


def root_ref(token: str) -> str:
    """The stored stand-in for root *token*: a hash, never usable as a token."""
    return hashlib.sha256(token.encode()).hexdigest()


def _root_of(token: str | None) -> str | None:
    if not token:
        return None
    with _ROOT_TOKENS_LOCK:
        entry = _ROOT_TOKENS.get(token)
        if entry is None:
            return None
        _ROOT_TOKENS.move_to_end(token)
        return entry.root


def ceiling_root(ceiling: ToolAuthority | None) -> str | None:
    """The root a ceiling's ``root_token`` stands for while this gateway holds it.

    :data:`CONSOLE_ROOT` or :data:`OWNER_DM_ROOT` for a ceiling captured in a
    chain you started yourself, ``None`` for every other ceiling.
    """
    return _root_of(ceiling.root_token) if ceiling is not None else None


def mark_owner_turn(params: dict[str, Any], ctx: ToolContext | None) -> None:
    """Mark an approval prompt that a turn the owner started raised.

    Only the owner answers such a prompt: a team coordinator's
    ``team_approvals`` neither lists nor denies it, even in its specialist's
    session (``permission_judge.owner_turn``: the operator proved behind this
    very turn, no inherited ceiling).
    """
    from agentos.gateway.approval_queue import OWNER_TURN_PARAMS_KEY
    from agentos.permission_judge import owner_turn

    if owner_turn(ctx):
        params[OWNER_TURN_PARAMS_KEY] = True


def mode_switch_lifts(ctx: ToolContext | None) -> bool:
    """Whether switching *ctx*'s session to Auto would let its later calls run at Auto.

    No when the turn's ceiling caps elevation below Auto, or it must run
    under the sandbox: the session's mode is read through the same cap
    (``shell._context_elevated_mode``). A browser chat's unlock lifts the cap,
    but only ``chat.unlock`` does that, never the mode switch.
    """
    if ctx is None:
        return True
    if sandbox_required(ctx):
        return False
    return _rank(cap_elevated("bypass", ctx.authority_ceiling)) >= _rank("bypass")


def mark_answer_offers(params: dict[str, Any], ctx: ToolContext | None, *, remembers: bool) -> None:
    """Mark the answers a prompt should not offer because they would change nothing.

    *remembers*: whether the asking tool reads an "Always allow" back before
    it asks again. The console leaves out what a prompt is marked with
    (``canAlwaysAllow`` / ``canBypass``) rather than offer a button that is
    taken and then ignored.
    """
    from agentos.gateway.approval_queue import NO_ALWAYS_ALLOW_KEY, NO_MODE_SWITCH_KEY

    if not remembers:
        params[NO_ALWAYS_ALLOW_KEY] = True
    if not mode_switch_lifts(ctx):
        params[NO_MODE_SWITCH_KEY] = True


def operator_root(ctx: ToolContext | None) -> str | None:
    """How *ctx*'s chain started, when you started it yourself; ``None`` otherwise.

    :data:`CONSOLE_ROOT` for an interactive console, desktop or CLI turn with no
    ceiling, the same turn whose own harness prompts already go to the approval
    queue. The browser console on loopback is ``unbound`` and has no
    ``operator_origin``, yet it is yours (``rpc_approvals.require_human``). A
    connection the gateway recognizes as an agent's (agent token, gateway-spawned
    process, open exec window: ``ToolContext.agent_connection``) is not.
    :data:`OWNER_DM_ROOT` for your own direct message (:func:`owner_dm`). Work such a
    turn starts (a subagent, its wakes, its own children, a ``sessions_send``)
    inherits the root through the ceiling's ``root_token``, captured from that very
    turn: a turn a cron job, a channel, an API request, an agent's connection or any
    other caller queued on a subagent or a console session carries that caller's
    ceiling, and no root. Nothing a model writes is read.
    """
    if ctx is None or api_restricted(ctx) or ctx.scheduled_run:
        return None
    if owner_dm(ctx):
        return OWNER_DM_ROOT
    ceiling = ctx.authority_ceiling
    if ctx.caller_kind in _OPERATOR_CALLERS:
        if ctx.interaction_mode is not InteractionMode.INTERACTIVE or ctx.agent_connection:
            return None
        if ceiling is None:
            return CONSOLE_ROOT
        return _root_of(ceiling.root_token)
    if ctx.caller_kind is CallerKind.SUBAGENT and ceiling is not None:
        return _root_of(ceiling.root_token)
    return None


def rooted_subagent(ctx: ToolContext | None) -> str | None:
    """:func:`operator_root` for a subagent turn; ``None`` for every other turn.

    Such a subagent keeps ``cron``, ``subagents``, ``agents_list`` and ``acp``
    (``types.SUBAGENT_OWNER_ROOTED_ALLOW``), each held to its own chain. A turn
    anyone else queued on the subagent's session carries that caller's ceiling
    and is not one.
    """
    if ctx is None or ctx.caller_kind is not CallerKind.SUBAGENT:
        return None
    return operator_root(ctx)


def inherited_elevation(ctx: ToolContext | None) -> str | None:
    """The elevation a subagent turn runs with: its chain's, or ``None``.

    A subagent in a chain you started yourself (:func:`rooted_subagent`), or
    under a live run of a scheduled job you elevated
    (``job_grants.context_job_run``), runs at the elevation its ceiling carries:
    what the turn that started the chain had, lowered by every turn in between.
    ``full`` is passed on as ``bypass``, so the sensitive-path block always
    applies to a subagent, and a ceiling from a sandboxed turn gives none
    (:func:`cap_elevated`). Workspace lockdown and write-deny globs are separate
    and unchanged. A subagent of a browser's chat turn runs at that turn's cap
    the same way, at any depth: Ask, so it asks (and, with nobody to answer it,
    is refused) before an edit or a command, unless the chat is unlocked
    (:func:`unlocked_elevation`). Every other
    subagent (a channel's, an API turn's, an agent connection's, an unelevated
    or ended scheduled run's, anything after a restart) gets ``None``, as before.
    """
    if ctx is None or ctx.caller_kind is not CallerKind.SUBAGENT:
        return None
    ceiling = ctx.authority_ceiling
    if ceiling is None:
        return None
    if rooted_subagent(ctx) is None and not _browser_ceiling(ceiling):
        from agentos.tools.job_grants import context_job_run

        if context_job_run(ctx) is None:
            return None
    mode = "bypass" if ceiling.elevated == "full" else ceiling.elevated
    return cap_elevated(mode if mode in _ELEVATION_RANK else None, ceiling)


def queued_browser_elevation(ceiling: ToolAuthority | None) -> str | None:
    """The elevation of a turn the runtime queues on a bare system route under *ceiling*.

    Such a turn (a wake that finds its session idle, so its cached route is gone;
    a turn sent to an idle session) has no elevation of its own: routing gives
    a ``SYSTEM`` route none. Under a browser chat's ceiling (:func:`_browser_ceiling`)
    that made it nobody's turn, where commands run unasked, edits outside the
    workspace are refused and reads stay in the workspace. Work a browser chat
    started runs at the chat's cap instead: Ask, and none when the ceiling is
    sandboxed or gives none (:func:`cap_elevated`). ``None`` for every other ceiling.
    """
    if ceiling is None or not _browser_ceiling(ceiling):
        return None
    return cap_elevated("on", ceiling)


def approval_reaches_owner(ctx: ToolContext | None) -> bool:
    """Whether an action unattended *ctx* must ask about is asked of you, not refused.

    True for work that runs under your permission mode while you are around to
    answer: a subagent in a chain you started yourself, and a browser chat's
    subagent while that chat is unlocked. The request goes to the approval
    queue, which shows it at the console, pushes it to your browser and relays
    it to the chat the chain started in, where only you may answer.

    False for every other unattended turn, and what it would have to ask about
    is refused at once with a result that tells the model to take another way.
    That includes a scheduled job's run and every subagent under it, at any
    depth, whatever mode you gave the job: nobody is watching when a job fires,
    so a prompt there only stalls the run until it times out. The job's mode
    still decides what runs unasked.
    """
    if ctx is None or context_elevated(ctx) not in _ELEVATION_RANK:
        return False
    if rooted_subagent(ctx) is not None:
        return True
    # A browser chat's subagent while the chat is unlocked: its prompts go to
    # the queue, where the browser answers them, as the desktop does.
    return ctx.caller_kind is CallerKind.SUBAGENT and follows_live_unlock(ctx)


def unrooted_subagent(ctx: ToolContext | None) -> bool:
    """Whether *ctx* is a subagent turn in a chain you did not start."""
    return ctx is not None and ctx.caller_kind is CallerKind.SUBAGENT and operator_root(ctx) is None


def root_session(ctx: ToolContext | None) -> str | None:
    """The session of the turn that started *ctx*'s chain, when you started it.

    The turn's own session for the root itself, else the session the ceiling's
    token was issued for. ``None`` without a root.
    """
    if ctx is None or operator_root(ctx) is None:
        return None
    ceiling = ctx.authority_ceiling
    if ceiling is None or not ceiling.root_token:
        return ctx.session_key or None
    with _ROOT_TOKENS_LOCK:
        entry = _ROOT_TOKENS.get(ceiling.root_token)
    return (entry.turn[1] or None) if entry is not None else None


def _root_token_for(ctx: ToolContext) -> str | None:
    """The token standing for *ctx*'s root, or ``None`` when it has none.

    Work under a ceiling passes the ceiling's own token on; a turn that is the root
    itself gets one token per session (:data:`_TURN_TOKENS`).
    """
    root = operator_root(ctx)
    if root is None:
        return None
    ceiling = ctx.authority_ceiling
    if ceiling is not None and ceiling.root_token:
        return ceiling.root_token
    turn = (root, ctx.session_key or "")
    with _ROOT_TOKENS_LOCK:
        token = _TURN_TOKENS.get(turn)
        if token is not None and token in _ROOT_TOKENS:
            _ROOT_TOKENS.move_to_end(token)
            return token
        token = secrets.token_hex(16)
        entry = _RootEntry(root=root, ref=root_ref(token), turn=turn)
        _ROOT_TOKENS[token] = entry
        _ROOT_REFS[entry.ref] = token
        _TURN_TOKENS[turn] = token
        while len(_ROOT_TOKENS) > _ROOT_TOKENS_MAX:
            old_token, old = _ROOT_TOKENS.popitem(last=False)
            _ROOT_REFS.pop(old.ref, None)
            if _TURN_TOKENS.get(old.turn) == old_token:
                del _TURN_TOKENS[old.turn]
    return token


def context_root_ref(ctx: ToolContext | None) -> str | None:
    """:func:`root_ref` of the root *ctx*'s chain started from, or ``None`` without one.

    What a harness session row keeps to say its turn was sent from a chain you
    started (:func:`live_root_ref` reads it back).
    """
    if ctx is None:
        return None
    token = _root_token_for(ctx)
    return root_ref(token) if token else None


def live_root_ref(ref: object) -> bool:
    """Whether *ref* stands for a root this gateway issued and still holds."""
    if not isinstance(ref, str) or not ref:
        return False
    with _ROOT_TOKENS_LOCK:
        token = _ROOT_REFS.get(ref)
        return token is not None and token in _ROOT_TOKENS


def _run_grant_for(ctx: ToolContext) -> str | None:
    """The token of the scheduled-run harness grant *ctx* holds, for work it starts."""
    from agentos.tools.job_grants import context_grant

    return ctx.acp_run_grant if context_grant(ctx) is not None else None


def _job_run_for(ctx: ToolContext) -> str | None:
    """The token of the elevated scheduled run *ctx* belongs to, for work it starts."""
    from agentos.tools.job_grants import context_job_run

    return ctx.job_run if context_job_run(ctx) is not None else None


def authority_from_context(ctx: ToolContext | None) -> ToolAuthority | None:
    """Capture *ctx*'s effective authority as a ceiling for work it starts."""
    if ctx is None:
        return None
    # The elevation as the ceiling allows it, never as an unlock lifts it now: the
    # derived work carries the unlock's token instead, when it may follow it.
    scope = _unlock_scope(ctx)
    captured = ToolAuthority(
        allowed_tools=frozenset(ctx.allowed_tools) if ctx.allowed_tools is not None else None,
        denied_tools=frozenset(ctx.denied_tools),
        elevated=_static_context_elevated(ctx),
        unlock=scope[0] if scope is not None else None,
        unlock_elevated=scope[1] if scope is not None else None,
        restricted=authority_restricted(ctx),
        caller_kind=_requester_kind(ctx),
        agent_id=ctx.agent_id,
        session_key=ctx.session_key,
        sandboxed=turn_sandboxed(ctx),
        root_token=_root_token_for(ctx),
        acp_run_grant=_run_grant_for(ctx),
        job_run=_job_run_for(ctx),
        workspace_lockdown=ctx.workspace_lockdown,
        write_deny_globs=_union_globs(ctx.workspace_write_deny_globs),
    )
    # A context that skipped surface resolution has not applied its own
    # inherited ceiling yet; carry it forward regardless.
    # A turn that runs locked itself (queued, woken, another session) carries no
    # token in ``captured``, so it hands no unlock on.
    return narrow_authority(captured, ctx.authority_ceiling)


def authority_to_metadata(authority: ToolAuthority) -> dict[str, Any]:
    """JSON form stored in route metadata (survives the task ledger)."""
    return {
        "allowed_tools": (
            sorted(authority.allowed_tools) if authority.allowed_tools is not None else None
        ),
        "denied_tools": sorted(authority.denied_tools),
        "elevated": authority.elevated,
        "restricted": authority.restricted,
        "caller_kind": authority.caller_kind,
        "agent_id": authority.agent_id,
        "session_key": authority.session_key,
        "root_token": authority.root_token,
        ACP_RUN_GRANT_FIELD: authority.acp_run_grant,
        JOB_RUN_FIELD: authority.job_run,
        "unlock": authority.unlock,
        "unlock_elevated": authority.unlock_elevated,
        "browser_origin": authority.browser_origin,
        "sandboxed": authority.sandboxed,
        "workspace_lockdown": authority.workspace_lockdown,
        "write_deny_globs": list(authority.write_deny_globs),
    }


def _name_set(value: object) -> frozenset[str] | None:
    if isinstance(value, list | tuple | set | frozenset) and all(
        isinstance(item, str) for item in value
    ):
        return frozenset(value)
    return None


def authority_from_metadata(metadata: object) -> ToolAuthority | None:
    """Read the ceiling out of route metadata; malformed entries deny all."""
    if not isinstance(metadata, Mapping) or AUTHORITY_METADATA_KEY not in metadata:
        return None
    raw = metadata[AUTHORITY_METADATA_KEY]
    if not isinstance(raw, Mapping):
        log.warning("caller_authority.malformed", reason="not_a_mapping")
        return _DENY_ALL
    allowed_raw = raw.get("allowed_tools")
    allowed = None if allowed_raw is None else _name_set(allowed_raw)
    denied = _name_set(raw.get("denied_tools") or [])
    if (allowed_raw is not None and allowed is None) or denied is None:
        log.warning("caller_authority.malformed", reason="tool_sets")
        return _DENY_ALL
    # Confinement fields postdate the ceiling: absent means a ceiling written
    # before them, which carried none (see the module docstring). Present but
    # malformed fails closed.
    globs_raw = raw.get("write_deny_globs", [])
    globs = _name_set(globs_raw) if isinstance(globs_raw, list | tuple) else None
    if globs is None:
        log.warning("caller_authority.malformed", reason="write_deny_globs")
        return _DENY_ALL
    sandboxed = raw.get("sandboxed", False)
    lockdown = raw.get("workspace_lockdown", False)
    elevated = raw.get("elevated")
    restricted = raw.get("restricted", True)
    # Absent: a ceiling written before the field, or not a browser chain's.
    browser = raw.get("browser_origin", False)

    def _opt_str(name: str) -> str | None:
        value = raw.get(name)
        return value if isinstance(value, str) and value else None

    caller_kind = _opt_str("caller_kind")
    unlock = _opt_str("unlock")
    unlock_raw = raw.get("unlock_elevated")
    unlock_elevated = (
        unlock_raw if isinstance(unlock_raw, str) and unlock_raw in _ELEVATION_RANK else None
    )
    if caller_kind == API_REQUESTER:
        denied = frozenset(denied | API_DENIED_TOOLS)
        if allowed is not None:
            allowed = frozenset(allowed - denied)

    return ToolAuthority(
        allowed_tools=allowed,
        denied_tools=denied,
        elevated=elevated if isinstance(elevated, str) and elevated in _ELEVATION_RANK else None,
        restricted=restricted if isinstance(restricted, bool) else True,
        caller_kind=caller_kind,
        agent_id=_opt_str("agent_id"),
        session_key=_opt_str("session_key"),
        root_token=_opt_str("root_token"),
        acp_run_grant=_opt_str(ACP_RUN_GRANT_FIELD),
        job_run=_opt_str(JOB_RUN_FIELD),
        unlock=unlock,
        unlock_elevated=unlock_elevated if unlock is not None else None,
        browser_origin=(browser if isinstance(browser, bool) else True)
        or caller_kind == BROWSER_SESSION_REQUESTER,
        sandboxed=sandboxed if isinstance(sandboxed, bool) else True,
        workspace_lockdown=lockdown if isinstance(lockdown, bool) else True,
        write_deny_globs=_union_globs(globs_raw),
    )


def stored_authority_metadata(authority: ToolAuthority) -> dict[str, Any]:
    """:func:`authority_to_metadata` as storage keeps it: the root token as its
    :func:`root_ref`, never the token itself."""
    data = authority_to_metadata(authority)
    data.pop(ACP_RUN_GRANT_FIELD, None)
    data.pop(JOB_RUN_FIELD, None)
    # Work read back later never follows a chat's unlock: it runs at the cap.
    for name in UNLOCK_FIELDS:
        data.pop(name, None)
    token = data.pop("root_token", None)
    if isinstance(token, str) and token:
        data["root_ref"] = root_ref(token)
    return data


def stored_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Route *metadata* as the task ledger keeps it (:func:`stored_authority_metadata`).

    A ``root_ref`` already in the route metadata is dropped: only a token this
    gateway issued becomes one.
    """
    data = dict(metadata)
    # A run's tokens live only as long as the run does.
    data.pop(ACP_RUN_GRANT_FIELD, None)
    data.pop(JOB_RUN_FIELD, None)
    raw = data.get(AUTHORITY_METADATA_KEY)
    if isinstance(raw, Mapping):
        ceiling = {k: v for k, v in raw.items() if k not in _MEMORY_ONLY_FIELDS}
        token = raw.get("root_token")
        if isinstance(token, str) and token:
            ceiling["root_ref"] = root_ref(token)
        data[AUTHORITY_METADATA_KEY] = ceiling
    return data


def authority_from_stored_metadata(metadata: object) -> ToolAuthority | None:
    """:func:`authority_from_metadata` for a ceiling the gateway stored itself.

    The task ledger and the goal store keep a ``root_ref``: while the token it
    stands for is in memory, the ceiling gets it back; else (a restart, an
    evicted token) it has no root. A raw ``root_token`` in storage counts for
    nothing.
    """
    if not isinstance(metadata, Mapping):
        return authority_from_metadata(metadata)
    raw = metadata.get(AUTHORITY_METADATA_KEY)
    if not isinstance(raw, Mapping):
        return authority_from_metadata(metadata)
    ceiling = {k: v for k, v in raw.items() if k not in _MEMORY_ONLY_FIELDS}
    ref = raw.get("root_ref")
    if isinstance(ref, str) and ref:
        with _ROOT_TOKENS_LOCK:
            token = _ROOT_REFS.get(ref)
        if token is not None:
            ceiling["root_token"] = token
    return authority_from_metadata({**metadata, AUTHORITY_METADATA_KEY: ceiling})


def narrow_stored_authority(current: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """The more restricted of a stored ceiling and a new one, both in stored form
    (:func:`stored_authority_metadata`), provenance kept from *new*: the goal store's
    ceiling when a turn refines the goal or a request resumes it.

    Fails closed: an empty or unreadable *new* counts as a ceiling that allows
    nothing, never as no ceiling. The result is never empty (an empty stored
    ceiling reads as none: ``goal_wiring``)."""
    refined = None
    if isinstance(new, Mapping) and new:
        refined = authority_from_stored_metadata({AUTHORITY_METADATA_KEY: new})
    existing = None
    if current:
        existing = authority_from_stored_metadata({AUTHORITY_METADATA_KEY: current})
    return stored_authority_metadata(narrow_authority(refined or _DENY_ALL, existing))


def apply_authority_ceiling(ctx: ToolContext) -> ToolContext:
    """Clip *ctx*'s tool surface, elevation and confinement to its inherited ceiling.

    The sandbox requirement has no field on the context: the exec and file
    tools read it from the ceiling (:func:`sandbox_requirement_unmet`), and
    :func:`cap_elevated` keeps elevation from routing around it.
    """
    ceiling = ctx.authority_ceiling
    if ceiling is None:
        return ctx
    denied = set(ctx.denied_tools) | ceiling.denied_tools
    allowed = set(ctx.allowed_tools) if ctx.allowed_tools is not None else None
    if ceiling.allowed_tools is not None:
        allowed = set(ceiling.allowed_tools) if allowed is None else allowed & ceiling.allowed_tools
    if allowed is not None:
        allowed -= denied
    return replace(
        ctx,
        allowed_tools=allowed,
        denied_tools=denied,
        elevated=cap_elevated(ctx.elevated, ceiling),
        workspace_lockdown=ctx.workspace_lockdown or ceiling.workspace_lockdown,
        workspace_write_deny_globs=list(
            _union_globs(ctx.workspace_write_deny_globs, ceiling.write_deny_globs)
        ),
    )


__all__ = [
    "API_DENIED_TOOLS",
    "api_ceiling",
    "AUTHORITY_METADATA_KEY",
    "BROWSER_SESSION_REQUESTER",
    "UNLOCK_FIELDS",
    "CONSOLE_ROOT",
    "OWNER_DM_ROOT",
    "OWNER_DM_REQUESTER",
    "BOUND_FIELDS",
    "CLAIM_FIELDS",
    "IDENTITY_FIELDS",
    "apply_authority_ceiling",
    "approval_reaches_owner",
    "authority_covers",
    "authority_from_context",
    "authority_from_stored_metadata",
    "authority_from_metadata",
    "authority_restricted",
    "authority_to_metadata",
    "browser_chain",
    "cap_elevated",
    "ceiling_root",
    "context_elevated",
    "context_root_ref",
    "elevation_rank",
    "follows_live_unlock",
    "inherited_elevation",
    "live_root_ref",
    "narrow_authority",
    "operator_caller",
    "operator_root",
    "root_ref",
    "root_session",
    "rooted_subagent",
    "unrooted_subagent",
    "owner_dm",
    "sandbox_required",
    "stored_authority_metadata",
    "stored_metadata",
    "sandbox_requirement_unmet",
    "turn_sandboxed",
    "unlocked_elevation",
]
