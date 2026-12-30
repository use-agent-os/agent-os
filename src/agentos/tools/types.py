"""Tool registry type definitions: ToolSpec, ToolContext, registered ToolHandler."""

from __future__ import annotations

import contextvars
from collections.abc import Awaitable, Callable, Hashable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from agentos.channel_pairing import ChannelAdmission

if TYPE_CHECKING:
    from agentos.provider.types import ToolDefinition
    from agentos.tool_boundary import ToolCall


@dataclass
class ClientTools:
    """One request's client-owned functions. Never dispatched on this host."""

    definitions: list[ToolDefinition]
    choice: str
    calls: list[ToolCall] = field(default_factory=list)
    single_call: bool = False


class CallerKind(StrEnum):
    """Entry-point caller type — used in ToolContext for filtering decisions."""

    AGENT = "agent"
    SUBAGENT = "subagent"
    CRON = "cron"
    CHANNEL = "channel"
    CLI = "cli"
    WEB = "web"
    #: A turn the OpenAI-compatible HTTP API started (``gateway.openai_compat``):
    #: never the operator's console, whoever holds the token.
    API = "api"


class InteractionMode(StrEnum):
    """Whether the entry point has a live operator available for tool approvals."""

    INTERACTIVE = "interactive"
    UNATTENDED = "unattended"


@dataclass(frozen=True)
class ToolAuthority:
    """The most a piece of derived work may do: its creator's tool authority.

    Work one context starts on another's behalf -- a subagent, a turn queued
    on another session, an unattended job -- is bounded by the context that
    created it. The ceiling only ever narrows: config policy resolved later for
    the derived turn's own agent cannot widen ``allowed_tools`` past it, revive
    a tool in ``denied_tools``, or raise elevation above ``elevated``.
    ``restricted`` records that the creator's surface was itself narrowed by
    policy, which gates cross-agent delegation (see ``agentos.tools.authority``).

    The creator's confinement is carried the same way, and the stricter side
    wins: ``sandboxed`` (the creator's processes ran under the sandbox
    backend) makes the derived turn's run there too, ``workspace_lockdown``
    locks its writes to its own workspace, and ``write_deny_globs`` are added
    to its own.
    """

    allowed_tools: frozenset[str] | None = None
    denied_tools: frozenset[str] = frozenset()
    elevated: str | None = None
    restricted: bool = False
    caller_kind: str | None = None
    agent_id: str | None = None
    session_key: str | None = None
    sandboxed: bool = False
    workspace_lockdown: bool = False
    write_deny_globs: tuple[str, ...] = ()
    #: Set when the creator was a turn you started yourself (``authority.operator_root``):
    #: a random id the gateway holds in memory, never a claim read on its own.
    root_token: str | None = None
    #: Set when the creator ran under a scheduled job's coding-harness grant
    #: (``agentos.tools.job_grants``): the live run's token, held in memory like
    #: ``root_token``. The one field that is not a bound; it grants nothing unless
    #: the gateway issued it and the run is still live.
    acp_run_grant: str | None = None
    #: Set when the creator ran under a scheduled job you elevated
    #: (``agentos.tools.job_grants.open_job_run``): the live run's token, held in
    #: memory the same way. A subagent under it runs at the job's elevation
    #: (``authority.inherited_elevation``) while the run lasts.
    job_run: str | None = None
    #: Set when the creator was a browser's chat (``gateway.chat_unlock``): the token
    #: the gateway issued for that browser session in that chat, held in memory like
    #: ``root_token``. Not a bound: ``elevated`` is the locked cap, and the token only
    #: says where to look, at each tool call, whether the chat is unlocked now.
    unlock: str | None = None
    #: The most an unlock lifts the cap to (``authority.unlocked_elevation``); only
    #: meaningful with ``unlock``.
    unlock_elevated: str | None = None
    #: Set when the chain began with a browser's chat turn (``gateway.chat_unlock``),
    #: however many hops on: subagents at every depth, goals, wakes, turns sent to
    #: another session (scheduled jobs are held by the cron rules instead). A bound
    #: like ``restricted``, kept in storage
    #: and never cleared: a coding harness such work starts or drives asks unless the
    #: work follows a live unlock (``acp_spawn.harness_mode_cap``).
    browser_origin: bool = False


@dataclass(frozen=True)
class UnlockRef:
    """A browser's own chat turn: the unlock it may follow (``gateway.chat_unlock``).

    Set only by the route of a turn the browser's request started, never carried to
    a turn the runtime derives (queued, woken, goal): those run locked. ``elevated``
    is the mode the browser asked this turn to run at (``None``: the owner's).
    """

    token: str
    elevated: str | None = None


@dataclass(frozen=True)
class OperatorOrigin:
    """Who started this turn, when the gateway can prove it was the operator themself.

    Set once, where a turn is admitted, and never read from a message or a tool
    argument: ``console`` / ``desktop`` / ``cli`` for a connection that proved the
    operator (no agent binding), ``channel_dm`` for a direct message from a listed
    ``setup_approvers`` sender. Turns the runtime derives (queued, wake, subagent,
    cron, goal continuation) never carry one. ``via`` is how the connection proved it.
    """

    surface: str
    via: str | None = None
    channel: str | None = None
    sender_id: str | None = None
    #: A ``channel_dm`` origin: where the gateway's own notice for this turn goes (the chat
    #: the message came from). Used only to send; never to decide anything.
    reply_to: str | None = None
    #: A ``channel_dm`` origin on a platform that authenticates the sender id itself
    #: (Telegram, Slack, Discord), not one whose sender a message can claim (an email
    #: ``From``), whose adapter also proved a one-to-one DM from a person in the bot's
    #: own workspace (``channels.types.DIRECT_1TO1_METADATA_KEY``). Only such a direct
    #: message can be your own (``authority.owner_dm``).
    verified_sender: bool = False


@dataclass(frozen=True, slots=True)
class PeerTurn:
    """The exchange a turn belongs to when another session's message started it.

    Set by the route from the turn's own envelope
    (``agentos.session_messaging.envelope``), never from a tool argument. A
    message sent from this turn continues the exchange one hop deeper.
    """

    conversation_id: str | None
    hop: int
    #: The session this turn answers, when its input was a request: the turn's
    #: final answer goes back there as the reply.
    requester_session_key: str | None = None


@dataclass(frozen=True, slots=True)
class TurnRequester:
    """The one human whose channel message started this turn, as the platform names them.

    Set where a channel turn is admitted and never read from a message or a tool
    argument. A merged batch of several senders and every turn the runtime derives
    (queued, wake, subagent, cron, goal continuation) carry none. A child spawned by the
    turn keeps it, so only that person (or a ``setup_approvers`` sender) may answer the
    child's approval prompts in a group chat (see ``gateway.approval_custody``).
    """

    sender_id: str
    name: str = ""
    is_dm: bool = False


class TurnInputWatch:
    """Whether a turn's input is still the one message that started it.

    One per task in the gateway's task runtime, shared by reference with the
    turn's ``ToolContext`` (and every copy of it). ``superseded`` is set, and
    never cleared, when another message was merged into the turn before it
    started (queue mode ``collect``), when a later message arrives in the
    session behind it, and when the running turn takes a steering message.
    From then on the text that started the turn is no longer all the owner
    said (``permission_judge.owner_request_from_context``).
    """

    __slots__ = ("superseded",)

    def __init__(self) -> None:
        self.superseded = False


@dataclass
class ToolContext:
    """Constructed at the entry point, flows through to tool list building.

    Every entry point (gateway, CLI, cron, channel) must explicitly construct
    a ToolContext. There is no default — omitting it is a TypeError.
    """

    client_tools: ClientTools | None = field(default=None, kw_only=True, repr=False)
    caller_kind: CallerKind = CallerKind.AGENT
    interaction_mode: InteractionMode = InteractionMode.INTERACTIVE
    subagent_depth: int = 0
    agent_id: str = "main"
    workspace_dir: str | None = None
    memory_source_dir: str | None = None
    workspace_strict: bool = False
    scratch_dir: str | None = None
    workspace_lockdown: bool = False
    # ``workspace_dir`` was made for this turn and is deleted after it, and its
    # content is somebody else's: no file checkpoint and no published artifact is
    # taken of it, and a tool call is waited for even when it is cancelled, so that
    # nothing writes there once the turn is over. Set only by the route.
    disposable_workspace: bool = False
    workspace_write_deny_globs: list[str] = field(default_factory=list)
    session_key: str | None = None
    channel_kind: str | None = None
    channel_id: str | None = None
    sender_id: str | None = None
    source_kind: str | None = None
    source_name: str | None = None
    channel_admission: ChannelAdmission | None = None
    channel_admission_validator: Callable[[ChannelAdmission], bool] | None = None
    task_id: str | None = None
    artifact_media_root: str | None = None
    artifact_session_id: str | None = None
    artifact_max_bytes: int | None = None
    artifact_disk_budget_bytes: int | None = None
    published_artifacts: list[dict[str, Any]] = field(default_factory=list)
    # The attachments of the user message this turn runs (refs or inline payloads,
    # as the gateway resolved them): sessions_spawn(runtime='acp') hands them on.
    turn_attachments: list[dict[str, Any]] = field(default_factory=list)
    workspace_file_writes: list[dict[str, Any]] = field(default_factory=list)
    allowed_tools: set[str] | None = None
    denied_tools: set[str] = field(default_factory=set)
    on_memory_source_write: Callable[[str, str], None] | None = None
    on_bootstrap_source_write: Callable[[str, str], None] | None = None
    # Elevated mode: None/"off" = sandboxed, "on" = host exec with approval,
    # "bypass" = skip approval prompts but keep sensitive-path checks,
    # "full" = bypass approval and sensitive-path checks (trusted operators only).
    elevated: str | None = None
    # Additive per-call tool surface overrides (surfaced tools are made visible even
    # when exposed_by_default=False). Does NOT relax allowed_tools strict denylist.
    surfaced_tools: set[str] | None = None
    tool_policy: dict[str, Any] | None = None
    # Creator's authority for derived work (subagent, inter-session send).
    # Re-applied after every policy layer; see agentos.tools.authority.
    authority_ceiling: ToolAuthority | None = None
    # A config/job policy layer narrowed this context's tool surface.
    tool_policy_restricted: bool = False
    # The turn belongs to a scheduled run: the cron turn itself or a subagent
    # anywhere under it. Its children are collected inside its turn and never
    # wake it (``sessions.waits_for_children_inline``).
    scheduled_run: bool = False
    # The token of the coding-harness grant this turn's scheduled run carries
    # (``agentos.tools.job_grants``); read through ``job_grants.context_grant``.
    acp_run_grant: str | None = None
    # The token of the elevated scheduled run this turn belongs to
    # (``agentos.tools.job_grants``); read through ``job_grants.context_job_run``.
    job_run: str | None = None
    # Set only for a turn the operator started themself (see ``OperatorOrigin``).
    operator_origin: OperatorOrigin | None = None
    # A browser's own chat turn (see ``UnlockRef``). Set only by the route.
    unlock: UnlockRef | None = None
    # A console/CLI turn sent over a connection the gateway recognizes as an agent's
    # (agent token, gateway-spawned process, open exec window): never a root of
    # yours (``authority.operator_root``). Set only by the route.
    agent_connection: bool = False
    # Your own direct message, with ``permissions.owner_dm_mode`` not "off": set only
    # by the route (``gateway.routing``); read through ``authority.owner_dm``.
    owner_dm: bool = False
    # The human whose channel message started this turn (see ``TurnRequester``).
    requester: TurnRequester | None = None
    # The exchange this turn belongs to, when another session's message started
    # it (see ``PeerTurn``).
    peer_conversation: PeerTurn | None = None
    # What you typed to start this turn, for a turn you started yourself on a proved
    # surface (``operator_origin``). Set only by the gateway's turn handler, from the
    # turn's own input; read through ``permission_judge.owner_request_from_context``.
    owner_request: str | None = None
    # Set when another message joined or followed this turn's input: the text above
    # then no longer speaks for the owner (see ``TurnInputWatch``).
    owner_request_watch: TurnInputWatch | None = None
    tool_result_budget_policy: Any | None = None
    tool_result_budget_tracker_factory: Callable[[], Any] | None = None
    tool_run_budget_policy: Any | None = None
    tool_run_budget_tracker_factory: Callable[[], Any] | None = None
    tool_run_budget_key: str | None = None
    router_control_config: Any | None = None
    router_control_hold_store: Any | None = None
    router_control_replay_depth: int = 0
    router_control_turn_hold_applied: bool = False


# Request-scoped context — set by build_tool_handler before each dispatch.
current_tool_context: contextvars.ContextVar[ToolContext | None] = contextvars.ContextVar(
    "current_tool_context", default=None
)


# Tool deny-list constants — exact registered tool names

SUBAGENT_TOOL_DENY: frozenset[str] = frozenset(
    {
        "ask_user",
        "cron",
        "gateway",
        "agents_list",
        "subagents",
        "acp",
        "memory_get",
        "memory_search",
        "session_search",
        "message",
        "publish_artifact",
        "propose_setup",
        # The owner's devices: only a turn the owner typed (``builtin.node_tool``).
        "node",
    }
)

# What a subagent keeps in a chain you started yourself
# (``authority.rooted_subagent``): scheduled jobs, its own helpers and its own
# harness sessions. Each tool holds such a caller to its own chain: ``cron`` to
# the jobs it or its chain created and to the grants you could give yourself,
# ``subagents`` to its descendants, ``acp`` to the harness sessions its chain
# started. Every other subagent keeps ``SUBAGENT_TOOL_DENY`` whole.
SUBAGENT_OWNER_ROOTED_ALLOW: frozenset[str] = frozenset({"cron", "agents_list", "subagents", "acp"})

CRON_AGENT_ALLOW: frozenset[str] = frozenset(
    {
        "git_diff",
        "git_log",
        "git_status",
        "glob_search",
        "grep_search",
        "list_dir",
        "pdf",
        "read_file",
        # Read-only like read_file and pdf: CSV/TSV/xlsx as text tables, for
        # data-watcher jobs.
        "read_spreadsheet",
        "session_status",
        "sessions_history",
        "sessions_list",
        # A cron turn gets the same skills block as any other, telling it to call
        # skill_view. Leaving both tools off this allowlist made that block an
        # instruction the agent could not carry out: it could see the names and
        # never open one. Both are read-only.
        "skill_list",
        "skill_view",
        "web_fetch",
        "web_search",
        # Read-only external discovery, same shape as the two above. A cron job
        # watching X is the obvious use for it, and it can only read.
        "x_search",
    }
)

CRON_AGENT_DENY: frozenset[str] = frozenset(
    {
        "cron",
        "agents_list",
        "subagents",
        "acp",
        "message",
        "exec_command",
        "background_process",
        "write_file",
        "edit_file",
        "apply_patch",
        "execute_code",
        "git_commit",
        # Delegation: a global tool profile can otherwise put these on a cron
        # turn's surface, and the work they start runs on another session.
        "sessions_spawn",
        "sessions_send",
        # The owner's devices: nobody is at the console when a job fires.
        "node",
    }
)

# What a cron job gains when it opts in to elevation. Almost every skill body is
# a block of shell, so a cron turn that is shown a skill and denied exec_command
# can read the instructions and never carry them out. These three are what the
# script skills need: run the script, and stage its inputs/outputs.
CRON_ELEVATED_EXTRA_ALLOW: frozenset[str] = frozenset({"exec_command", "write_file", "edit_file"})

CRON_ELEVATED_ALLOW: frozenset[str] = CRON_AGENT_ALLOW | CRON_ELEVATED_EXTRA_ALLOW

# Read this as a *default surface*, not as containment. Once exec_command is on,
# git_commit / apply_patch / execute_code are all a shell command away, so
# keeping them off the list only decides what the agent is offered — the real
# boundaries are shell_policy.check_safe_bin, the sensitive-path block, and
# workspace lockdown, none of which "bypass" elevation turns off.
#
# The pair stays derived from CRON_AGENT_DENY so the two surfaces cannot drift,
# and CRON_ELEVATED_ALLOW stays an explicit allowlist so that `gateway`,
# `sessions_spawn`, `publish_artifact`, `memory_*` — and any tool added later —
# are never granted to an elevated cron turn by omission.
CRON_ELEVATED_DENY: frozenset[str] = CRON_AGENT_DENY - CRON_ELEVATED_EXTRA_ALLOW

# What a cron job gains when its operator opts in to delegation
# (``tool_policy["delegation"] = True``): start subagents and wait for them
# inside the run. ``sessions_send`` stays denied (it reaches sessions the run
# did not start), and so do ``subagents`` and ``acp`` (interactive and operator
# tools). A child never runs with more than the cron turn itself: the spawn
# carries the turn's authority as a ceiling, and reaching another agent still
# needs that agent named in ``subagents.allow_agents``.
CRON_DELEGATION_EXTRA_ALLOW: frozenset[str] = frozenset({"sessions_spawn", "sessions_yield"})

# What a cron job gains when its owner grants it coding harnesses
# (``tool_policy["acp"]``): the same two tools, but without delegation
# ``sessions_spawn`` only takes ``runtime="acp"`` and only a granted harness
# (``tools/builtin/sessions.py``, ``acp_spawn.py``).
CRON_ACP_EXTRA_ALLOW: frozenset[str] = CRON_DELEGATION_EXTRA_ALLOW


# How calls to one tool may overlap with other calls in the same model turn.
#
# ``parallel``  - may run alongside any other non-exclusive call.
# ``keyed``     - like ``parallel``, but calls that share a concurrency key run
#                 one at a time (e.g. two sends to the same session).
# ``exclusive`` - runs alone: every earlier call finishes first and every later
#                 call waits for it. The default, so a tool that declares
#                 nothing keeps the serial behaviour it always had.
ToolConcurrency = Literal["parallel", "keyed", "exclusive"]

# Computes the serialisation key of a ``keyed`` call from the model's arguments
# and the calling session key. Returning ``None`` means no key can be derived,
# and the call then runs ``exclusive``.
ToolConcurrencyKey = Callable[[Mapping[str, Any], str | None], Hashable | None]


# Internal tool spec
@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema properties dict
    required: list[str] = field(default_factory=list)
    exposed_by_default: bool = True
    execution_timeout_seconds: float | None = None
    execution_timeout_argument: str | None = None
    execution_timeout_padding: float = 0.0
    result_budget_class: str | None = None
    # Declared behaviour. Defaults describe an unknown tool conservatively:
    # it may write, it runs alone, and it does not declare an approval step.
    concurrency: ToolConcurrency = "exclusive"
    concurrency_key: ToolConcurrencyKey | None = None
    read_only: bool = False
    # The tool may stop and ask the operator for approval (it then returns an
    # ``approval_required`` envelope). Descriptive only: whether a given call
    # needs approval is still decided inside the tool.
    requires_approval: bool = False
    # Scheduling contract, not a description: the tool raises any approval
    # prompt before it acts and calls
    # ``agentos.tools.batch_slot.wait_for_batch_turn()`` before acting. An
    # ``exclusive`` call of such a tool may then be started while earlier
    # calls of its batch still wait for their approvals, so every prompt of
    # the batch is pending at once while the bodies still run in order.
    early_approval: bool = False
    defer_loading: bool = False  # left out of requests until tool_search loads it


# Registered tool implementation: async fn that accepts keyword args and returns str.
# Agent-level tool-call handlers live in agentos.tool_boundary.
ToolHandler = Callable[..., Awaitable[str]]


@dataclass
class RegisteredTool:
    spec: ToolSpec
    handler: ToolHandler


class ToolError(Exception):
    """Raised for invalid tool inputs."""


class SafeToolUserMessage:
    """Marker for exceptions with a sanitized, user-actionable message.

    Subclasses may carry raw details in ``args`` for tests or logs, but only
    ``user_message`` is safe to expose to the model/user.
    """

    user_message = "The tool could not complete this action."


class SafeToolError(SafeToolUserMessage, ToolError):
    """ToolError variant that may expose a sanitized user-actionable message."""

    def __init__(self, user_message: str | None = None, *raw_details: object) -> None:
        super().__init__(*(raw_details or (user_message or self.user_message,)))
        if user_message is not None and user_message.strip():
            self.user_message = user_message


class InvalidToolArgumentsError(SafeToolUserMessage, ValueError):
    """Raised when provider output did not produce executable tool arguments."""

    user_message = (
        "The tool call arguments were not valid JSON. Reissue the tool call with "
        "valid JSON that matches the tool schema."
    )


class ProjectedToolArgumentsError(SafeToolUserMessage, ValueError):
    """Raised when provider-context argument projections reach dispatch."""

    user_message = (
        "The tool call arguments were compacted for model context and cannot be "
        "executed. Reissue the tool call with the real schema fields."
    )


class UnsupportedSurfaceError(SafeToolError):
    """Raised when a tool needs an interactive surface that is unavailable."""

    user_message = "This tool requires a live approval surface, but the current run is unattended."


class UnsupportedURLSchemeError(SafeToolUserMessage, ValueError):
    """Raised when a URL tool receives a URL without an HTTP(S) scheme."""

    user_message = "The URL must include http:// or https:// before the hostname."


class SSRFBlockedError(SafeToolUserMessage, ValueError):
    """Raised when URL safety checks block a private/internal destination."""

    user_message = (
        "The URL was blocked by the network safety policy. Use a public HTTP(S) URL "
        "from trusted search results instead."
    )


class WorkspaceAccessError(SafeToolError):
    """Raised when a filesystem operation escapes the active workspace."""

    user_message = (
        "Filesystem operations must stay inside the active workspace. Use a relative "
        "path within the workspace or choose an approved workspace file."
    )
