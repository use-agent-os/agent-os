"""Canonical route envelopes for gateway, CLI, scheduler, and subagent turns."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

import structlog

from agentos.channel_pairing import ChannelAdmission
from agentos.channels.types import IncomingMessage
from agentos.permissions import (
    CRON_ELEVATED_MODES,
    OWNER_DM_ELEVATED_MODES,
    cron_tool_policy_delegation,
    cron_tool_policy_elevated,
    cron_tool_policy_owner_dm,
    owner_dm_acp_modes,
    owner_dm_cron_elevation,
)
from agentos.session.attempts import ATTEMPT_METADATA_KEY
from agentos.session.keys import normalize_agent_id, parse_agent_id
from agentos.session.status_notes import SET_STATUS_TOOL
from agentos.session_messaging import envelope as peer_envelope
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    apply_authority_ceiling,
    authority_from_metadata,
    authority_to_metadata,
    inherited_elevation,
    queued_browser_elevation,
    rooted_subagent,
    wake_unlock,
)
from agentos.tools.job_grants import ACP_RUN_GRANT_KEY, JOB_RUN_KEY, live_grant, live_job_run
from agentos.tools.policy import apply_tool_policy_layer
from agentos.tools.types import (
    CRON_ACP_EXTRA_ALLOW,
    CRON_AGENT_ALLOW,
    CRON_AGENT_DENY,
    CRON_DELEGATION_EXTRA_ALLOW,
    CRON_ELEVATED_ALLOW,
    CRON_ELEVATED_DENY,
    SUBAGENT_OWNER_ROOTED_ALLOW,
    SUBAGENT_TOOL_DENY,
    CallerKind,
    InteractionMode,
    OperatorOrigin,
    PeerTurn,
    ToolAuthority,
    ToolContext,
    TurnRequester,
    UnlockRef,
)
from agentos.work.model import CHANGE_TOOLS, TICKET_TOOLS

log = structlog.get_logger(__name__)


class SourceKind(StrEnum):
    """Top-level inbound runtime source."""

    WEB = "web"
    CLI = "cli"
    CHANNEL = "channel"
    CRON = "cron"
    SUBAGENT = "subagent"
    SYSTEM = "system"
    #: The OpenAI-compatible HTTP API (:func:`build_api_route_envelope`).
    API = "api"


@dataclass(frozen=True)
class ReplyTarget:
    """External or subscriber target that can receive a reply/announce."""

    kind: str
    channel_name: str | None = None
    channel_type: str | None = None
    to: str | None = None
    account_id: str | None = None
    thread_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RouteRuntimeState:
    """In-process route state that must never enter persisted metadata."""

    channel_admission: ChannelAdmission | None = None
    channel_admission_validator: Callable[[ChannelAdmission], bool] | None = None
    #: Set where the gateway admits a turn the operator started themself
    #: (``rpc_sessions`` for a proved connection, ``channel_dispatch`` for an approver's
    #: direct message). Never persisted and never carried to a derived turn: see
    #: :func:`without_operator_origin`.
    operator_origin: OperatorOrigin | None = None
    #: The one human whose channel message started this turn, set where a channel turn
    #: is admitted; like ``operator_origin`` never persisted nor carried to a derived turn.
    requester: TurnRequester | None = None
    #: Set by ``rpc_sessions`` for a ``sessions.send`` / ``chat.send`` over a
    #: connection the gateway recognizes as an agent's: its turn is no chain of yours
    #: (``authority.operator_root``). Like ``operator_origin``, never persisted.
    agent_connection: bool = False
    #: Set by ``rpc_sessions`` for a turn a browser's passkey session started in its
    #: chat, and by the task runtime for the wake its children send back
    #: (``authority.wake_unlock``): that chat's unlock may lift it
    #: (``authority.unlocked_elevation``). Like ``operator_origin``, never persisted
    #: nor carried to a derived turn.
    unlock: UnlockRef | None = None
    #: The folder a turn that writes a change works in (:func:`build_work_route_envelope`):
    #: its workspace instead of the agent's, and the reason it has the tools that write.
    #: Like ``operator_origin``, never persisted nor carried to a derived turn, which
    #: only reads and does so in the agent's own workspace.
    work_tree: Path | None = None

    def clear_channel_admission(self) -> None:
        self.channel_admission = None
        self.channel_admission_validator = None
        self.operator_origin = None
        self.requester = None
        self.unlock = None
        self.work_tree = None


@dataclass(frozen=True)
class RouteEnvelope:
    """Canonical routing data for one inbound turn request."""

    source_kind: SourceKind
    source_name: str
    agent_id: str
    session_key: str
    session_id: str | None = None
    sender_id: str | None = None
    account_id: str | None = None
    channel_type: str | None = None
    channel_name: str | None = None
    channel_id: str | None = None
    thread_id: str | None = None
    reply_target: ReplyTarget | None = None
    input_provenance: dict[str, Any] = field(default_factory=dict)
    delivery_context: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    interaction_mode: InteractionMode = InteractionMode.INTERACTIVE
    runtime_state: RouteRuntimeState = field(
        default_factory=RouteRuntimeState,
        compare=False,
        repr=False,
    )

    def delivery_fields(self) -> dict[str, Any]:
        """Return session routing fields derived from the reply target."""
        return delivery_fields_from_envelope(self)

    def tool_context(
        self,
        *,
        workspace_dir: str | None = None,
        workspace_strict: bool = False,
        default_elevated: str | None = None,
    ) -> ToolContext:
        """Build the ToolContext for this route."""
        return tool_context_from_envelope(
            self,
            workspace_dir=workspace_dir,
            workspace_strict=workspace_strict,
            default_elevated=default_elevated,
        )


def without_operator_origin(envelope: RouteEnvelope) -> RouteEnvelope:
    """*envelope* for a turn the runtime derives: same route, no operator origin.

    A wake, a goal continuation, a ``sessions_send`` and any other turn queued on a
    session reuse that session's cached envelope; none of them is the operator's own
    turn, whoever started the session, nor any one sender's (no ``requester``), nor
    a browser's own chat turn (no ``unlock``: it runs locked), nor the run that
    writes a change (no ``work_tree``).
    """
    state = envelope.runtime_state
    own = (state.operator_origin, state.requester, state.unlock, state.work_tree)
    if all(value is None for value in own):
        return envelope
    return replace(
        envelope,
        runtime_state=RouteRuntimeState(
            channel_admission=state.channel_admission,
            channel_admission_validator=state.channel_admission_validator,
        ),
    )


def _agent_id(agent_id: str | None, session_key: str) -> str:
    return normalize_agent_id(agent_id) if agent_id else parse_agent_id(session_key)


def _thread_id(metadata: dict[str, Any]) -> str | None:
    thread = metadata.get("thread_ts") or metadata.get("thread_id")
    return thread if isinstance(thread, str) and thread else None


def build_channel_route_envelope(
    msg: IncomingMessage,
    *,
    session_key: str,
    session_prefix: str,
    agent_id: str | None = None,
    channel_type: str | None = None,
) -> RouteEnvelope:
    """Build a route for a normalized inbound channel message."""
    metadata = dict(msg.metadata or {})
    resolved_agent_id = _agent_id(agent_id, session_key)
    resolved_channel_type = channel_type or session_prefix
    account_id = metadata.get("account_id")
    if not isinstance(account_id, str) or not account_id:
        account_id = None
    thread_id = _thread_id(metadata)
    delivery_context = {
        "sender_id": msg.sender_id,
        "channel_id": msg.channel_id,
        **metadata,
    }
    return RouteEnvelope(
        source_kind=SourceKind.CHANNEL,
        source_name=session_prefix,
        agent_id=resolved_agent_id,
        session_key=session_key,
        sender_id=msg.sender_id,
        account_id=account_id,
        channel_type=resolved_channel_type,
        channel_name=session_prefix,
        channel_id=msg.channel_id,
        thread_id=thread_id,
        reply_target=ReplyTarget(
            kind="channel",
            channel_name=session_prefix,
            channel_type=resolved_channel_type,
            to=msg.channel_id,
            account_id=account_id,
            thread_id=thread_id,
            metadata=metadata,
        ),
        input_provenance={
            "kind": "channel_message",
            "source": session_prefix,
        },
        delivery_context=delivery_context,
        metadata=metadata,
        interaction_mode=InteractionMode.UNATTENDED,
    )


def build_cli_route_envelope(
    *,
    session_key: str,
    agent_id: str | None = None,
    source_name: str = "run",
    channel_id: str = "cli:agent",
    sender_id: str | None = None,
    session_id: str | None = None,
    interaction_mode: InteractionMode | str = InteractionMode.INTERACTIVE,
    elevated: str | None = None,
) -> RouteEnvelope:
    """Build a route for local CLI input."""
    resolved_interaction_mode = _interaction_mode(interaction_mode)
    metadata: dict[str, Any] = {}
    if elevated in ("on", "bypass", "full"):
        metadata["elevated"] = elevated
    return RouteEnvelope(
        source_kind=SourceKind.CLI,
        source_name=source_name,
        agent_id=_agent_id(agent_id, session_key),
        session_key=session_key,
        session_id=session_id,
        sender_id=sender_id,
        channel_type="cli",
        channel_name="cli",
        channel_id=channel_id,
        input_provenance={"kind": "cli_message", "source": source_name},
        metadata=metadata,
        interaction_mode=resolved_interaction_mode,
    )


def build_web_route_envelope(
    *,
    session_key: str,
    agent_id: str | None = None,
    source_name: str = "web",
    conn_id: str | None = None,
    sender_id: str | None = None,
    channel_id: str | None = None,
    session_id: str | None = None,
    tool_source_kind: str | None = None,
) -> RouteEnvelope:
    """Build a route for Web/RPC-originated input."""
    resolved_channel_id = channel_id or (f"web:{conn_id}" if conn_id else "web")
    channel_name = "webchat" if resolved_channel_id.startswith("webchat:") else "web"
    metadata: dict[str, Any] = {"conn_id": conn_id}
    if tool_source_kind:
        metadata["tool_source_kind"] = tool_source_kind
    return RouteEnvelope(
        source_kind=SourceKind.WEB,
        source_name=source_name,
        agent_id=_agent_id(agent_id, session_key),
        session_key=session_key,
        session_id=session_id,
        sender_id=sender_id,
        channel_type="web",
        channel_name=channel_name,
        channel_id=resolved_channel_id,
        reply_target=ReplyTarget(
            kind="web",
            channel_name=channel_name,
            channel_type="web",
            to=conn_id,
        ),
        input_provenance={"kind": "web_message", "source": source_name},
        delivery_context={"sender_id": sender_id, "channel_id": resolved_channel_id},
        metadata=metadata,
        interaction_mode=InteractionMode.INTERACTIVE,
    )


def build_api_route_envelope(
    *,
    session_key: str,
    agent_id: str | None = None,
    source_name: str = "OpenAI API",
    session_id: str | None = None,
) -> RouteEnvelope:
    """Build a route for a turn the OpenAI-compatible HTTP API started.

    Its own source kind, so no check that trusts the console's (``WEB``) kind
    applies to it. Unattended: the HTTP client cannot answer an approval, so
    an approval-gated tool refuses at once instead of holding the request.
    No reply target: the answer goes back in the HTTP response only.
    """
    channel_id = f"openai:{_agent_id(agent_id, session_key)}"
    return RouteEnvelope(
        source_kind=SourceKind.API,
        source_name=source_name,
        agent_id=_agent_id(agent_id, session_key),
        session_key=session_key,
        session_id=session_id,
        sender_id="openai",
        channel_type="api",
        channel_name="openai",
        channel_id=channel_id,
        input_provenance={"kind": "api_message", "source": source_name},
        delivery_context={"sender_id": "openai", "channel_id": channel_id},
        interaction_mode=InteractionMode.UNATTENDED,
    )


def build_cron_route_envelope(
    job: Any,
    *,
    session_key: str,
    agent_id: str | None = None,
    delivery: Any | None = None,
) -> RouteEnvelope:
    """Build a route for scheduler-originated agent work or delivery."""
    resolved_delivery = delivery if delivery is not None else getattr(job, "delivery", None)
    job_id = str(getattr(job, "id", "unknown"))
    job_name = str(getattr(job, "name", ""))
    sender_id = f"cron-job-{job_id}"
    metadata: dict[str, Any] = {"job_id": job_id, "job_name": job_name}
    handler_key = getattr(job, "handler_key", None)
    if handler_key:
        metadata["handler_key"] = str(handler_key)
    tool_policy = getattr(job, "tool_policy", None)
    if isinstance(tool_policy, dict) and tool_policy:
        metadata["tool_policy"] = dict(tool_policy)
    reply_target = None
    delivery_context = {
        "sender_id": sender_id,
        "channel_id": "",
        "job_id": job_id,
        "job_name": job_name,
    }
    if (
        resolved_delivery is not None
        and getattr(resolved_delivery, "mode", None) != "none"
        and getattr(resolved_delivery, "channel_name", "")
    ):
        channel_name = getattr(resolved_delivery, "channel_name", "")
        channel_id = getattr(resolved_delivery, "channel_id", "")
        account_id = getattr(resolved_delivery, "account_id", "")
        thread_id = getattr(resolved_delivery, "thread_id", "")
        reply_target = ReplyTarget(
            kind="channel",
            channel_name=channel_name,
            channel_type=channel_name,
            to=channel_id,
            account_id=account_id or None,
            thread_id=thread_id or None,
        )
        delivery_context["channel_id"] = channel_id
    return RouteEnvelope(
        source_kind=SourceKind.CRON,
        source_name="cron",
        agent_id=_agent_id(agent_id, session_key),
        session_key=session_key,
        sender_id=sender_id,
        channel_type="cron",
        channel_name="cron",
        channel_id=f"cron:{job_id}",
        reply_target=reply_target,
        input_provenance={"kind": "cron_job", "job_id": job_id},
        delivery_context=delivery_context,
        metadata=metadata,
        interaction_mode=InteractionMode.UNATTENDED,
    )


def build_work_route_envelope(
    *,
    ticket_id: str,
    session_key: str,
    agent_id: str,
    source_name: str = "github",
    work_tree: Path | None = None,
) -> RouteEnvelope:
    """Build a route for one run of a ticket (``agentos.work``).

    The text it runs on came from outside, so the turn is nobody's at the
    console: it takes the scheduled surface, unattended and unelevated, and
    carries a ceiling of :data:`~agentos.work.model.TICKET_TOOLS`. The ceiling
    is applied when the context is built and again after every config policy
    layer, so no tool policy widens it.

    With *work_tree* the run writes a change: that folder is its workspace, and the
    ceiling is :data:`~agentos.work.model.CHANGE_TOOLS`.
    """
    ceiling = ToolAuthority(
        allowed_tools=TICKET_TOOLS if work_tree is None else CHANGE_TOOLS,
        restricted=True,
        caller_kind=CallerKind.CRON.value,
        agent_id=normalize_agent_id(agent_id),
        session_key=session_key,
        workspace_lockdown=True,
    )
    return RouteEnvelope(
        source_kind=SourceKind.CRON,
        source_name=source_name,
        agent_id=_agent_id(agent_id, session_key),
        session_key=session_key,
        sender_id=f"work-ticket-{ticket_id}",
        channel_type="work",
        channel_name="work",
        channel_id=f"work:{ticket_id}",
        input_provenance={"kind": "github_event", "ticket_id": ticket_id},
        metadata={
            "ticket_id": ticket_id,
            AUTHORITY_METADATA_KEY: authority_to_metadata(ceiling),
        },
        interaction_mode=InteractionMode.UNATTENDED,
        runtime_state=RouteRuntimeState(work_tree=work_tree),
    )


#: Route metadata of a child whose parent collects its result inline.
PARENT_COLLECTS_METADATA_KEY = "parent_collects"


def build_subagent_route_envelope(
    *,
    session_key: str,
    parent_session_key: str,
    agent_id: str | None = None,
    run_id: str | None = None,
    parent_task_id: str | None = None,
    spawn_depth: int = 0,
    origin: str = "sessions_spawn",
    authority: ToolAuthority | None = None,
    parent_collects: bool = False,
    attempt_id: str | None = None,
    peer_exchange: PeerTurn | None = None,
) -> RouteEnvelope:
    """Build a route for a child subagent run.

    *peer_exchange* is the exchange the spawning turn belongs to, when another
    session's message started it (``ToolContext.peer_conversation``): the
    child is in it at the same depth, so a message the child sends counts
    against that exchange's limits rather than starting a new one.

    *authority* is the parent's tool authority; the child's surface is
    clipped to it (see :mod:`agentos.tools.authority`).

    *parent_collects* marks a child whose parent takes its result inside its
    own turn (a scheduled run): the completion is recorded, but the parent's
    session is never woken for it, not even after a restart.

    *attempt_id* is the child's attempt (``session.attempts``): its completion
    is taken only while that attempt is the child's current one.
    """
    metadata: dict[str, Any] = {
        "parent_session_key": parent_session_key,
        "run_id": run_id,
        "parent_task_id": parent_task_id,
        "spawn_depth": spawn_depth,
        "origin": origin,
    }
    if attempt_id:
        metadata[ATTEMPT_METADATA_KEY] = attempt_id
    if parent_collects:
        metadata[PARENT_COLLECTS_METADATA_KEY] = True
    if authority is not None:
        metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(authority)
    if peer_exchange is not None:
        metadata[peer_envelope.EXCHANGE_METADATA_KEY] = peer_envelope.exchange_metadata(
            peer_exchange.conversation_id, peer_exchange.hop
        )
    return RouteEnvelope(
        source_kind=SourceKind.SUBAGENT,
        source_name="subagent",
        agent_id=_agent_id(agent_id, session_key),
        session_key=session_key,
        channel_type="subagent",
        channel_name="subagent",
        channel_id=run_id,
        input_provenance={
            "kind": "subagent_task",
            "parent_session_key": parent_session_key,
            "run_id": run_id,
            "parent_task_id": parent_task_id,
        },
        metadata=metadata,
        interaction_mode=InteractionMode.UNATTENDED,
    )


def route_wake_unlock(envelope: RouteEnvelope) -> UnlockRef | None:
    """The unlock the completion wake of a turn on *envelope* follows (``authority.wake_unlock``).

    Read from the route exactly as :func:`tool_context_from_envelope` reads it: the
    caller its source makes, the unlock ref only a ``WEB`` or ``AGENT`` route carries,
    and the ceiling in its metadata. ``None`` when the wake stays locked.
    """
    caller_kind = _caller_kind(envelope.source_kind)
    ref = (
        envelope.runtime_state.unlock if caller_kind in {CallerKind.WEB, CallerKind.AGENT} else None
    )
    return wake_unlock(caller_kind, ref, authority_from_metadata(envelope.metadata))


def delivery_fields_from_envelope(envelope: RouteEnvelope) -> dict[str, Any]:
    """Translate a channel-capable route into SessionNode delivery fields."""
    target = envelope.reply_target
    if target is None or target.kind != "channel":
        return {}
    return {
        "last_channel": target.channel_name,
        "last_to": target.to,
        "last_account_id": target.account_id,
        "last_thread_id": target.thread_id,
        "delivery_context": dict(envelope.delivery_context),
    }


def _peer_turn(provenance: Any, metadata: Any = None) -> PeerTurn | None:
    """The exchange a turn belongs to; ``None`` when it is in none.

    A turn another session's message started is in that message's exchange,
    and answers its sender when the message was a request. A turn such a turn
    caused (its subagent, a wake of it) is in the same exchange at the same
    depth, from its route, and answers nobody.
    """
    sent = peer_envelope.from_provenance(provenance)
    if sent is None:
        derived = peer_envelope.exchange_of(None, metadata)
        if derived is None:
            return None
        return PeerTurn(conversation_id=derived[0], hop=derived[1])
    requester = (
        sent.reply_to.session_key
        if sent.message_kind == peer_envelope.REQUEST and sent.reply_to is not None
        else None
    )
    return PeerTurn(
        conversation_id=sent.conversation_id, hop=sent.hop, requester_session_key=requester
    )


def tool_context_from_envelope(
    envelope: RouteEnvelope,
    *,
    workspace_dir: str | None = None,
    workspace_strict: bool | None = False,
    default_elevated: str | None = None,
    cron_default_elevated: str | None = None,
    owner_dm_mode: str | None = None,
) -> ToolContext:
    """Build the runtime ToolContext from the canonical route envelope.

    *workspace_strict* confines file reads to the workspace. ``None`` (the config
    leaves it unset) means the default: a turn under the owner's permission mode
    reads anywhere on the machine, and every other turn stays in the workspace.

    *owner_dm_mode* is ``permissions.owner_dm_mode`` (``configured_owner_dm_mode``):
    a channel turn that is your own direct message (:func:`_is_owner_dm_route`) runs
    interactive with that elevation (capped at *default_elevated*, the console's), so a
    warned command asks with buttons in the chat.
    ``None`` (off, or a caller that does not pass it) leaves every channel turn as it was.
    It also caps a cron job your direct message created (``owner_dm_cron_elevation``):
    ``None`` there runs that job unelevated, so it fails closed.
    """
    caller_kind = _caller_kind(envelope.source_kind)
    allowed_tools: set[str] | None = None
    denied_tools: set[str] = set()
    interaction_mode = _interaction_mode(envelope.interaction_mode)
    owner_dm = caller_kind is CallerKind.CHANNEL and _is_owner_dm_route(envelope, owner_dm_mode)
    if owner_dm:
        interaction_mode = InteractionMode.INTERACTIVE
    cron_elevated: str | None = None
    acp_run_grant: str | None = None
    job_run: str | None = None
    cron_baseline_allow = CRON_AGENT_ALLOW
    cron_baseline_deny = CRON_AGENT_DENY
    if caller_kind is CallerKind.CRON:
        tool_policy = envelope.metadata.get("tool_policy")
        handler_key = envelope.metadata.get("handler_key")
        has_explicit = isinstance(tool_policy, dict) and "elevated" in tool_policy
        if has_explicit:
            cron_elevated = cron_tool_policy_elevated(tool_policy)
            cron_source = "job"
        elif handler_key == "agent_run":
            cron_elevated = cron_default_elevated
            cron_source = "config"
        else:
            cron_elevated = None
            cron_source = None
        if cron_elevated is not None and cron_tool_policy_owner_dm(tool_policy):
            # Created from your own direct message: never above what it may do
            # unattended now, whatever the policy stored when the job was made.
            capped = owner_dm_cron_elevation(owner_dm_mode, default_elevated)
            if capped is not None and _ELEVATION_RANK.get(cron_elevated, 0) < _ELEVATION_RANK.get(
                capped, 0
            ):
                # A cap only lowers: a job you set to Ask stays at Ask.
                capped = cron_elevated
            if capped != cron_elevated:
                log.info(
                    "cron_owner_dm_elevation_capped",
                    job_id=envelope.metadata.get("job_id"),
                    requested=cron_elevated,
                    capped=capped,
                )
                cron_elevated = capped

        if cron_elevated in CRON_ELEVATED_MODES:
            cron_baseline_allow = CRON_ELEVATED_ALLOW
            cron_baseline_deny = CRON_ELEVATED_DENY
            # An unattended turn is about to get a real shell. Logged here
            # rather than in the scheduler because both the task-runtime and
            # the legacy turn-runner path funnel through this one function.
            log.warning(
                "cron_elevated_tool_surface",
                job_id=envelope.metadata.get("job_id"),
                job_name=envelope.metadata.get("job_name"),
                agent_id=envelope.agent_id,
                mode=cron_elevated,
                source=cron_source,
            )
            # The subagents this elevated turn starts run at its elevation while
            # the run is live (``authority.inherited_elevation``).
            run_token = envelope.metadata.get(JOB_RUN_KEY)
            if live_job_run(run_token) is not None:
                job_run = str(run_token)
        if cron_tool_policy_delegation(tool_policy):
            # The operator let this job hand work to subagents. Each child is
            # clipped to this turn's surface (the spawn carries it as a
            # ceiling), and another agent still has to be named in
            # ``subagents.allow_agents``; see ``CRON_DELEGATION_EXTRA_ALLOW``.
            cron_baseline_allow = cron_baseline_allow | CRON_DELEGATION_EXTRA_ALLOW
            cron_baseline_deny = cron_baseline_deny - CRON_DELEGATION_EXTRA_ALLOW
            log.info(
                "cron_delegation_tool_surface",
                job_id=envelope.metadata.get("job_id"),
                job_name=envelope.metadata.get("job_name"),
                agent_id=envelope.agent_id,
            )
        acp_run_grant = _cron_run_grant(envelope, tool_policy, owner_dm_mode, default_elevated)
        if acp_run_grant is not None:
            # You let this job drive coding harnesses, and its run is live. It
            # starts one with ``sessions_spawn(runtime="acp")`` and collects the
            # result with ``sessions_yield``; without delegation that is all
            # ``sessions_spawn`` does here (``CRON_ACP_EXTRA_ALLOW``).
            cron_baseline_allow = cron_baseline_allow | CRON_ACP_EXTRA_ALLOW
            cron_baseline_deny = cron_baseline_deny - CRON_ACP_EXTRA_ALLOW
            log.info(
                "cron_acp_grant_tool_surface",
                job_id=envelope.metadata.get("job_id"),
                job_name=envelope.metadata.get("job_name"),
                agent_id=envelope.agent_id,
            )
        if envelope.runtime_state.work_tree is not None:
            # A run that writes a change, in a folder made for it. Not the elevated
            # surface, which has a shell. The ceiling holds it to the same tools.
            cron_baseline_allow = CHANGE_TOOLS
            cron_baseline_deny = CRON_AGENT_DENY - CHANGE_TOOLS
        allowed_tools = set(cron_baseline_allow)
        denied_tools = set(cron_baseline_deny)
    elif caller_kind is CallerKind.SUBAGENT:
        denied_tools = set(SUBAGENT_TOOL_DENY)
        # A subagent under a granted run carries the run's token in its ceiling.
        ceiling = authority_from_metadata(envelope.metadata)
        if ceiling is not None and live_grant(ceiling.acp_run_grant) is not None:
            acp_run_grant = ceiling.acp_run_grant
        if ceiling is not None and live_job_run(ceiling.job_run) is not None:
            job_run = ceiling.job_run
    source_kind = envelope.metadata.get("tool_source_kind") or envelope.source_kind.value
    source_name = envelope.metadata.get("tool_source_name") or envelope.source_name
    channel_admission = envelope.runtime_state.channel_admission
    channel_admission_validator = envelope.runtime_state.channel_admission_validator
    if not isinstance(channel_admission, ChannelAdmission):
        channel_admission = None
        channel_admission_validator = None
    if not callable(channel_admission_validator):
        channel_admission_validator = None
    elevated = envelope.metadata.get("elevated") or default_elevated
    if caller_kind is CallerKind.CRON:
        elevated = cron_elevated if cron_elevated in CRON_ELEVATED_MODES else None
    elif owner_dm:
        # Only the configured mode, or the one ``/permissions`` set on this session in
        # this chat (``chat_permissions``), never a value from the message's own
        # metadata, and never above the console's own default: with the sandbox on
        # (``default_mode`` "off") your direct message runs sandboxed like the console.
        from agentos.gateway.chat_permissions import session_mode

        elevated = owner_dm_elevation(
            session_mode(envelope.session_key) or owner_dm_mode, default_elevated
        )
    elif (
        elevated not in ("on", "bypass", "full")
        or caller_kind not in {CallerKind.CLI, CallerKind.WEB}
        or interaction_mode is not InteractionMode.INTERACTIVE
        # A connection the gateway knows is an agent's is not the owner at the
        # console: its turn gets no permission mode.
        or envelope.runtime_state.agent_connection
    ):
        elevated = None
    if elevated is None and caller_kind is CallerKind.AGENT:
        # A turn the runtime queued on a bare system route (a wake that found
        # its session idle, a turn sent to an idle session) under a browser
        # chat's ceiling runs at that chat's Ask, never as nobody's turn.
        elevated = queued_browser_elevation(authority_from_metadata(envelope.metadata))
    ctx = ToolContext(
        caller_kind=caller_kind,
        interaction_mode=interaction_mode,
        subagent_depth=int(envelope.metadata.get("spawn_depth") or 0),
        agent_id=envelope.agent_id,
        workspace_dir=workspace_dir,
        workspace_strict=bool(workspace_strict),
        disposable_workspace=envelope.runtime_state.work_tree is not None,
        session_key=envelope.session_key,
        channel_kind=envelope.channel_name or envelope.channel_type,
        channel_id=envelope.channel_id,
        sender_id=envelope.sender_id,
        source_kind=source_kind,
        source_name=source_name,
        channel_admission=channel_admission,
        channel_admission_validator=channel_admission_validator,
        allowed_tools=allowed_tools,
        denied_tools=denied_tools,
        elevated=elevated,
        tool_policy=envelope.metadata.get("tool_policy"),
        # Work another context started (subagent, sessions_send) never runs
        # with more than that context had. Applied here and again after the
        # config policy layers in resolve_runtime_tool_surface.
        authority_ceiling=authority_from_metadata(envelope.metadata),
        operator_origin=(
            envelope.runtime_state.operator_origin
            if caller_kind in {CallerKind.WEB, CallerKind.CLI, CallerKind.CHANNEL}
            else None
        ),
        requester=(envelope.runtime_state.requester if caller_kind is CallerKind.CHANNEL else None),
        peer_conversation=_peer_turn(envelope.input_provenance, envelope.metadata),
        agent_connection=(
            envelope.runtime_state.agent_connection
            if caller_kind in {CallerKind.WEB, CallerKind.CLI}
            else False
        ),
        owner_dm=owner_dm,
        # The browser's own turn, and a wake the task runtime queued on a bare
        # route (``authority.wake_unlock``): nothing else sets it on a route.
        unlock=(
            envelope.runtime_state.unlock
            if caller_kind in {CallerKind.WEB, CallerKind.AGENT}
            else None
        ),
        # A child of a scheduled run carries the marker on its route, and
        # passes it on to its own children, however deep.
        scheduled_run=(
            caller_kind is CallerKind.CRON
            or envelope.metadata.get(PARENT_COLLECTS_METADATA_KEY) is True
        ),
        acp_run_grant=acp_run_grant,
        job_run=job_run,
    )
    if caller_kind is CallerKind.SUBAGENT:
        # A subagent has no elevation of its own: it runs at its chain's, when you
        # started the chain or elevated the scheduled job it runs under.
        ctx.elevated = inherited_elevation(ctx)
        # Its progress note for the session tree (never a message to anyone).
        ctx.surfaced_tools = {*(ctx.surfaced_tools or ()), SET_STATUS_TOOL}
    if rooted_subagent(ctx) is not None:
        # A chain you started yourself: its subagents keep scheduled jobs, their
        # own helpers and their own harness sessions. The ceiling below takes
        # back whatever the turn that spawned this one did not have.
        ctx.denied_tools = set(ctx.denied_tools) - SUBAGENT_OWNER_ROOTED_ALLOW
    ctx = apply_authority_ceiling(ctx)
    if workspace_strict is None:
        # After the ceiling: work a lower-authority turn queued has no mode left.
        ctx.workspace_strict = bool(workspace_dir) and ctx.elevated not in _ELEVATION_RANK
    if caller_kind is CallerKind.CRON:
        ctx = apply_tool_policy_layer(
            ctx,
            envelope.metadata.get("tool_policy"),
            available_tools=cron_baseline_allow | cron_baseline_deny,
            hard_denied=cron_baseline_deny,
        )
    return ctx


def _cron_run_grant(
    envelope: RouteEnvelope,
    tool_policy: Any,
    owner_dm_mode: str | None,
    default_elevated: str | None,
) -> str | None:
    """The token of the live coding-harness grant a cron turn runs under, or ``None``.

    The scheduler opens the grant for the run and puts its token on the route
    (``scheduler.handlers``); a token it did not issue, or one whose run has
    ended, counts for nothing. A job your own direct message created keeps its
    grant only while that direct message could still do the same unattended
    (:func:`agentos.permissions.owner_dm_acp_modes`).
    """
    token = envelope.metadata.get(ACP_RUN_GRANT_KEY)
    grant = live_grant(token)
    if grant is None:
        return None
    if cron_tool_policy_owner_dm(tool_policy) and grant.permission_mode not in owner_dm_acp_modes(
        owner_dm_mode, default_elevated
    ):
        log.info(
            "cron_owner_dm_acp_grant_dropped",
            job_id=envelope.metadata.get("job_id"),
            permission_mode=grant.permission_mode,
        )
        return None
    return str(token)


_ELEVATION_RANK = {"on": 1, "bypass": 2, "full": 3}


def _lower_elevation(first: str | None, second: str | None) -> str | None:
    """The lower of two elevations; ``None`` when either is none."""
    a, b = _ELEVATION_RANK.get(first or "", 0), _ELEVATION_RANK.get(second or "", 0)
    if not a or not b:
        return None
    return first if a <= b else second


def owner_dm_elevation(mode: str | None, default_elevated: str | None) -> str | None:
    """Your own direct message's elevation: *mode* (``on`` / ``bypass`` only), capped
    at the console's *default_elevated*. ``None`` runs sandboxed."""
    if mode not in OWNER_DM_ELEVATED_MODES:
        return None
    return _lower_elevation(mode, default_elevated)


def is_owner_dm_route(envelope: RouteEnvelope, owner_dm_mode: str | None) -> bool:
    """Whether a turn on this route is your own direct message (see :func:`_is_owner_dm_route`)."""
    return _caller_kind(envelope.source_kind) is CallerKind.CHANNEL and _is_owner_dm_route(
        envelope, owner_dm_mode
    )


def _is_owner_dm_route(envelope: RouteEnvelope, owner_dm_mode: str | None) -> bool:
    """Whether this channel route is your own direct message, with the mode on.

    The origin is set only where the gateway admits a single-sender direct message
    from a listed ``setup_approvers`` sender (``channel_dispatch._mark_operator_dm``)
    and is never carried to a derived turn (:func:`without_operator_origin`). A route
    with an inherited ceiling is work someone else started, so it never qualifies.
    """
    if owner_dm_mode not in OWNER_DM_ELEVATED_MODES:
        return False
    if AUTHORITY_METADATA_KEY in envelope.metadata:
        return False
    origin = envelope.runtime_state.operator_origin
    return (
        origin is not None
        and origin.surface == "channel_dm"
        and origin.verified_sender
        and bool(origin.sender_id)
        and origin.sender_id == envelope.sender_id
    )


def route_is_interactive(envelope: RouteEnvelope, owner_dm_mode: str | None) -> bool:
    """Whether a turn on this route runs interactive (a human there may answer it).

    The same rule :func:`tool_context_from_envelope` applies: the envelope's own mode,
    or a channel route that is your own direct message (:func:`_is_owner_dm_route`).
    """
    if _interaction_mode(envelope.interaction_mode) is InteractionMode.INTERACTIVE:
        return True
    return is_owner_dm_route(envelope, owner_dm_mode)


def _interaction_mode(value: InteractionMode | str) -> InteractionMode:
    if isinstance(value, InteractionMode):
        return value
    return InteractionMode(str(value))


def _caller_kind(source_kind: SourceKind) -> CallerKind:
    match source_kind:
        case SourceKind.WEB:
            return CallerKind.WEB
        case SourceKind.CLI:
            return CallerKind.CLI
        case SourceKind.CHANNEL:
            return CallerKind.CHANNEL
        case SourceKind.CRON:
            return CallerKind.CRON
        case SourceKind.SUBAGENT:
            return CallerKind.SUBAGENT
        case SourceKind.SYSTEM:
            return CallerKind.AGENT
        case SourceKind.API:
            return CallerKind.API
