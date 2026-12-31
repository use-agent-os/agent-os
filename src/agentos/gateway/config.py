"""GatewayConfig — Pydantic Settings for the gateway."""

from __future__ import annotations

import os
import re
import threading
import warnings
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SerializeAsAny,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from agentos import __version__, model_registry
from agentos.checkpoints.store import CheckpointPolicy
from agentos.cli_provider_models import CLI_TIER_MODELS
from agentos.engine.usage import DEFAULT_TURN_RESERVATION_USD
from agentos.gateway.config_migration import (
    backup_and_write_migrated_config,
    migrate_config_payload,
)
from agentos.paths import default_agentos_home
from agentos.router_tiers import (
    DEFAULT_ROUTER_STRATEGY,
    DEFAULT_TEXT_TIER,
    TEXT_TIERS,
    normalize_text_tier,
    normalize_tier_mapping,
)
from agentos.sandbox.config import SandboxSettings
from agentos.session.keys import normalize_agent_id
from agentos.skills.injector import DEFAULT_MAX_SKILLS_PROMPT_CHARS
from agentos.skills.outline import DEFAULT_MAX_SKILL_VIEW_CHARS
from agentos.work.config import WorkChangeConfig, WorkConfig


class ContextOverflowPolicy(StrEnum):
    """What to do when a turn's effective input size exceeds the budget.

    The default is :attr:`AUTO_SUMMARIZE` so that
    existing deployments degrade gracefully — older history is summarised
    and the turn retried once. ``HARD_TRUNCATE`` drops oldest turns until
    the payload fits. ``REFUSE`` short-circuits the turn with a stable
    error envelope for operators who want explicit backpressure.
    """

    AUTO_SUMMARIZE = "auto_summarize"
    HARD_TRUNCATE = "hard_truncate"
    REFUSE = "refuse"


# The auth modes the gateway actually implements. Every entry here has an
# enforcement branch in ``AuthMiddleware.dispatch``; anything else — the
# never-implemented ``"password"``, or a typo like ``"tokenn"`` — is rejected at
# validation time so a mode can never silently no-op into an unauthenticated
# gateway (#352). Enforced end-to-end is a stricter bar still: see
# ``_mode_protects_public_bind``, which admits ``token`` and ``trusted-proxy``
# on a public bind.
SUPPORTED_AUTH_MODES: tuple[str, ...] = ("none", "token", "trusted-proxy")


class AuthRateLimitConfig(BaseSettings):
    """``[auth.rate_limit]``: failed-credential throttling (``gateway.auth_rate_limit``).

    ``max_failures`` wrong credentials inside ``window_seconds`` from one
    client address lock it out for ``lockout_seconds``, whatever ``Origin``
    the attempts carry. A missing credential never counts. With
    ``exempt_loopback`` a loopback address is never locked out (its
    failures are answered after a delay growing from 250 ms to 5 s), except
    its browser attempts, which share a second, lockable budget.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_AUTH_RATE_LIMIT_", validate_assignment=True
    )

    enabled: bool = True
    max_failures: int = Field(default=10, ge=1)
    window_seconds: float = Field(default=60.0, gt=0)
    lockout_seconds: float = Field(default=300.0, ge=0)
    exempt_loopback: bool = True


class DevicesConfig(BaseModel):
    """``[auth.devices]``: whether a connection from another machine must prove a paired device.

    ``off`` (the default) changes nothing. ``required``: the gateway token
    alone no longer makes a remote connection the operator's, on the
    WebSocket or over HTTP; it also has to prove a device key the gateway
    paired (``gateway.devices``). Connections from this machine are not
    affected.

    A browser's chat then runs at Ask until the passkey unlocks it
    (``gateway.chat_unlock``): ``unlock_idle_minutes`` is how long an unlocked
    chat stays unlocked with no turn from that browser (``0``: no unlocking,
    every change from a browser chat asks), ``unlock_max_hours`` how long it
    stays unlocked at most.
    """

    mode: Literal["off", "required"] = "off"
    unlock_idle_minutes: int = Field(default=15, ge=0, le=24 * 60)
    unlock_max_hours: int = Field(default=8, ge=1, le=7 * 24)


class AuthConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_AUTH_", validate_assignment=True)

    token: str | None = None
    # Reserved: no auth mode consumes this today. ``auth.mode="password"`` is
    # rejected (see the ``mode`` validator); the field is kept so an existing
    # config that carries the value still loads.
    password: str | None = None
    mode: str = "none"  # none | token | trusted-proxy
    # Comma-separated proxy addresses: IP literals or CIDR blocks.
    trusted_proxy: str | None = None
    rate_limit: AuthRateLimitConfig = Field(default_factory=AuthRateLimitConfig)
    devices: DevicesConfig = Field(default_factory=DevicesConfig)

    @field_validator("mode")
    @classmethod
    def _validate_mode(cls, value: str) -> str:
        """Fail closed on any mode the middleware does not enforce.

        ``"password"`` was advertised and env-bound but never implemented: it
        fell through ``AuthMiddleware.dispatch`` and admitted every non-RPC
        request unauthenticated. Refusing it (and every typo) at load time is
        the only posture that cannot be mistaken for "auth is on".
        """
        normalized = value.strip().lower()
        if normalized in SUPPORTED_AUTH_MODES:
            return normalized
        supported = ", ".join(repr(mode) for mode in SUPPORTED_AUTH_MODES)
        extra = (
            " It was advertised but never implemented: it admitted every request "
            "unauthenticated instead of asking for a credential."
            if normalized == "password"
            else ""
        )
        raise ValueError(
            f"auth.mode={value!r} is not an implemented auth mode; supported modes are "
            f"{supported}.{extra} Fix it in the [auth] section of your agentos.toml "
            "(or in AGENTOS_AUTH_MODE / AGENTOS_GATEWAY_AUTH__MODE if the value comes "
            'from the environment): mode = "token" enforces a credential, mode = "none" '
            "accepts an unauthenticated loopback-only gateway."
        )


class CorsConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_CORS_")

    # Extra origins CORS reflects, on top of the gateway's origin policy
    # (``gateway.origin_policy``): an entry is allowlisted like a
    # ``control_ui.allowed_origins`` one. ``"*"`` -- the old default, still
    # found in written configs -- adds nothing: a wildcard is never reflected
    # with credentials.
    allowed_origins: list[str] = Field(default_factory=list)
    allow_credentials: bool = True
    allowed_methods: list[str] = Field(default_factory=lambda: ["*"])
    allowed_headers: list[str] = Field(default_factory=lambda: ["*"])


class AttachmentsConfig(BaseSettings):
    """Transcript attachment persistence settings."""

    model_config = SettingsConfigDict(env_prefix="AGENTOS_ATTACHMENTS_")

    persist_transcripts: bool = True
    media_root: str | None = None  # default resolved from cache dir at boot
    transcript_disk_budget_bytes: int = 2 * 1024 * 1024 * 1024  # 2 GB
    artifact_max_bytes: int = 30 * 1024 * 1024
    artifact_disk_budget_bytes: int = 512 * 1024 * 1024


class RateLimitConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_RATE_")

    enabled: bool = True
    max_requests: int = 100
    window_seconds: int = 60
    # Dedicated cap for ``GET /api/approvals``, counted in its own per-IP
    # window (same ``window_seconds``). The Control UI polls that endpoint
    # every 1.5s (~40 req/min per open tab, ApprovalMonitor.POLL_MS), so
    # charging it to the shared ``max_requests`` bucket would 429 the operator
    # out of the approval queue with two or three tabs open. It is bounded
    # rather than exempt: the handler serializes every pending command/argv
    # and takes a SQLite read on each poll, so an unlimited endpoint is an
    # enumeration + lock-contention lever for anyone who reaches the gateway.
    approvals_max_requests: int = Field(default=300, ge=1)


class ControlUiConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_CONTROL_UI_",
        validate_assignment=True,
    )

    enabled: bool = True
    base_path: str = "/control"
    allowed_origins: list[str] = Field(default_factory=list)
    # Stream model reasoning to the WebUI and expose it in chat history.
    # WebUI-only: channel adapters never receive thinking, regardless of this flag.
    show_thinking: bool = True

    @field_validator("base_path")
    @classmethod
    def _validate_base_path(cls, value: str) -> str:
        base_path = value.rstrip("/")
        if not base_path:
            raise ValueError("control_ui.base_path cannot be empty or root-mounted")
        if not base_path.startswith("/") or base_path.startswith("//"):
            raise ValueError("control_ui.base_path must start with one '/'")

        segments = base_path.removeprefix("/").split("/")
        if any(
            not segment
            or segment in {".", ".."}
            or re.fullmatch(r"[A-Za-z0-9._~-]+", segment) is None
            for segment in segments
        ):
            raise ValueError("control_ui.base_path must contain only safe URL path segments")
        if base_path in {"/api", "/ws"} or base_path.startswith(("/api/", "/ws/")):
            raise ValueError("control_ui.base_path cannot overlap gateway API or WebSocket routes")
        return base_path


class SkillInstallPolicyConfig(BaseModel):
    """An operator-owned command that approves or blocks hub skill installs.

    It receives the quarantined bundle as an OpenClaw ``security.installPolicy``
    protocol v1 request on stdin and answers allow / warn / block on stdout.
    Enabled without a usable ``command``, every install is refused.
    """

    enabled: bool = False
    # Absolute path to the executable; never resolved through PATH.
    command: str = ""
    args: list[str] = Field(default_factory=list)
    # The only environment variables the command inherits.
    pass_env: list[str] = Field(default_factory=lambda: ["PATH"])
    timeout_seconds: float = Field(default=300.0, gt=0)
    max_output_bytes: int = Field(default=1024 * 1024, gt=0)


class SkillsConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_SKILLS_")

    workspace_dir: str | None = None
    managed_dir: str | None = None
    allow_bundled: bool = True
    extra_dirs: list[str] = Field(default_factory=list)
    # The bundled set renders ~16k with descriptions; 8000 silently forced
    # every default install into name-only mode, then truncation. Keep enough
    # headroom that installed skills also fit before either fallback kicks in.
    max_skills_prompt_chars: int = DEFAULT_MAX_SKILLS_PROMPT_CHARS
    # Ceiling on one skill_view body. Unlike the prompt block above, a tool
    # result is not cached, so a 56k-character hub skill costs its ~14k tokens
    # again on every re-read. Over this, the opening sections come back with an
    # index of the rest. 0 disables it and restores whole-body reads.
    max_skill_view_chars: int = DEFAULT_MAX_SKILL_VIEW_CHARS
    filter_enabled: bool = False
    filter_top_k: int = 5
    # "system" = full system prompt (default)
    # "user_context" = ephemeral user-role context, after history and before current user
    # "user_message" = legacy compact system-prompt index
    injection_mode: str = "system"

    # Relevance filtering is opt-in. Keep the default path dependency-free.
    filter_strategy: Literal["lexical", "semantic", "hybrid"] = "lexical"
    filter_lexical_top_n: int = 20
    filter_semantic_top_n: int = 20
    filter_rrf_k: int = 60
    filter_embedding_model: str = "BAAI/bge-small-zh-v1.5"

    # Settings that individual skills declare (metadata.agentos.config) and read
    # by key. Free-form because the keys belong to the skills, not to AgentOS —
    # validating them here would mean this file had to know about every skill
    # anyone might install. Credentials do NOT go here: they belong in
    # ~/.agentos/.env, where they can be masked, gated, and audited.
    config: dict[str, Any] = Field(default_factory=dict)

    install_policy: SkillInstallPolicyConfig = Field(default_factory=SkillInstallPolicyConfig)


class ToolsInvokeConfig(BaseModel):
    """``[tools.invoke]`` — the direct HTTP tool endpoint.

    ``allow`` names tools lifted off the endpoint's hard deny list (shell,
    file writes, session spawning, scheduling, gateway control, trading
    writes), one tool per entry. Nothing else widens that list.
    """

    model_config = ConfigDict(extra="forbid")

    allow: list[str] = Field(default_factory=list)


class ToolsNodeConfig(BaseModel):
    """``[tools.node]`` — the agent's ``node`` tool.

    ``enabled`` offers the tool to a turn the owner typed at a console that
    proved the operator, and to no other turn. With it the agent runs the
    commands ``notify`` and ``clipboard.write`` on a connected node the owner approved them for
    (``agentos nodes approve``), under the owner's permission mode. Off by
    default.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False


class ToolsConfig(BaseModel):
    """Top-level runtime tool policy configuration."""

    enabled: bool = True
    # Leave the long tail of tools (``defer_loading`` in their spec) out of
    # every request; the model loads them on demand through ``tool_search``.
    # ``false`` sends every tool on every request, the pre-deferral behaviour.
    defer_loading: bool = True
    # Ask the model for several independent tool calls in one response (sent
    # only to providers known to accept the field). ``false`` sends nothing.
    parallel_calls: bool = True
    # Repeated tool calls that keep returning the same result: "enforce" tells
    # the model, then refuses the repeat and finally ends the turn
    # (``loop_detected``); "observe" only writes the decision to the call log.
    loop_guard: Literal["enforce", "observe"] = "enforce"
    profile: Literal["full", "minimal", "memory_only", "coding", "messaging"] | None = None
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    also_allow: list[str] = Field(default_factory=list)
    workspace_write_deny_globs: list[str] = Field(default_factory=list)
    trusted_fake_ip_cidrs: list[str] = Field(default_factory=list)
    # ``POST /api/v1/tools/invoke`` (``[tools.invoke]``). Read per request.
    invoke: ToolsInvokeConfig = Field(default_factory=ToolsInvokeConfig)
    # The agent's ``node`` tool (``[tools.node]``). Read at every call.
    node: ToolsNodeConfig = Field(default_factory=ToolsNodeConfig)

    @field_validator("trusted_fake_ip_cidrs")
    @classmethod
    def _validate_trusted_fake_ip_cidrs(cls, values: list[str]) -> list[str]:
        from agentos.tools.ssrf import validate_trusted_fake_ip_cidrs

        return validate_trusted_fake_ip_cidrs(values)


class PermissionsConfig(BaseModel):
    """The owner's permission mode.

    ``mode`` is the one setting: ``"ask"`` asks before every file change and
    command, ``"auto"`` runs ordinary work and asks before risky work,
    ``"bypass"`` asks only before moving money (``agentos.permission_modes``).
    Unset, it is ``"auto"``, or whatever an older config's ``default_mode`` translates to.

    The other three keys are kept so existing configs load. ``default_mode`` is read
    only when ``mode`` is unset (``off``/``on`` are Ask, ``bypass`` is Auto, ``full``
    is Bypass; ``off`` also keeps the turn under the sandbox when that is on).
    ``owner_dm_mode`` is unset by default: your own direct message then follows
    ``mode``, never above Auto.

    ``owner_dm_mode`` is the elevation of a turn you start in your own direct message
    (a channel entry's ``setup_approvers`` sender, see ``agentos.tools.authority.owner_dm``):
    ``"on"`` runs host commands and asks with Approve / Deny buttons in the chat for each
    warned one, ``"bypass"`` runs warned commands without asking, ``"off"`` treats that
    direct message like any other sender's (unattended, no elevation).

    ``cron_default_mode`` elevates no scheduled run: the gateway's task-runtime turn
    path never applies it, so an ``agent_turn`` job without its own ``elevated`` gets
    no shell. It stays accepted so existing configs load, and the cron authority
    checks still count such a job as running at this mode.

    ``auto_judge`` is off by default and applies to ``"auto"`` only. Turned on, before a
    command that cannot be undone asks you, a small auxiliary-model call (task
    ``permission_judge``) reads what you typed for this turn and the command, and lets
    it run unasked when it is plainly what you asked for. Anything else, and any
    failure, asks as before. It is never consulted for a forwarded, voice or merged
    message, for a turn another message followed, or for a command with a shell
    expansion, a pipe, a second command or ``sudo`` (``agentos.permission_judge``).
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["ask", "auto", "bypass"] | None = None
    default_mode: Literal["off", "on", "bypass", "full"] = "bypass"
    cron_default_mode: Literal["off", "bypass", "full"] = "bypass"
    owner_dm_mode: Literal["off", "on", "bypass"] | None = None
    auto_judge: bool = False


class SetupConfig(BaseModel):
    """How the operator's own setup requests from chat are decided (``[setup]``).

    ``auto_apply = "operator"`` applies a ``propose_setup`` change at once when the
    operator started the turn themself on a proved surface and the session runs with
    unrestricted authority, except a change that needs the console (it changes an agent's own
    access, or widens session access), which stays a pending card. ``"all"`` also applies
    those from a console, desktop or CLI turn (never from a chat direct message).
    ``"never"`` keeps approval for every change. ``console_remember_days`` is how long a browser the
    operator unlocked stays remembered without being used (sliding); a remembered browser is
    unlocked again at the latest 90 days after it was unlocked.
    """

    model_config = ConfigDict(extra="forbid")

    auto_apply: Literal["operator", "all", "never"] = "operator"
    console_remember_days: int = Field(default=30, ge=1, le=90)


class TaskRuntimeConfig(BaseModel):
    """Server-side task-runtime queue settings."""

    max_concurrency: int = Field(default=4, ge=1)
    # Size of the nested pool: slots only child runs (subagent / ACP) use,
    # outside ``max_concurrency``. A child of a running parent turn takes one
    # first, so a parent waiting on its children cannot starve them; other
    # children when the shared slots open to them are taken. ``None`` = the
    # same as ``max_concurrency``. Running turns never exceed
    # ``max_concurrency + max_nested_concurrency``.
    max_nested_concurrency: int | None = Field(default=None, ge=1)
    max_pending_per_session: int = Field(default=64, ge=1)
    # Per-channel-adapter in-flight semaphore (separate from
    # task_runtime._global_sem). Configured here so AGENTOS_CHANNEL_INFLIGHT_CAP
    # has a stable env name regardless of channel adapter wiring.
    channel_inflight_cap: int = Field(default=8, ge=1)
    # Hard ceiling on how long a single turn may hold the OUTER per-session
    # lock before the dead-turn breaker fires. ``None`` keeps the historical
    # behaviour (no breaker, jam tolerated).
    turn_hard_deadline_s: float | None = Field(default=None, gt=0)
    # Seconds a running turn asked to stop (abort, kill, interrupt) gets to
    # stop on its own -- provider stream closed, tools told -- before its task
    # is cancelled. ``0`` cancels at once.
    turn_cancel_grace_seconds: float = Field(default=5.0, ge=0)
    # Global default policy when ``max_pending_per_session`` is exceeded.
    # ``reject_newest`` preserves legacy reject-on-overflow. ``drop_oldest``
    # evicts the oldest QUEUED pending task on the session and accepts the
    # new turn — useful for noisy realtime channels where the freshest
    # message matters more than the queued backlog.
    pending_overflow_policy: str = Field(default="reject_newest")
    # Per-channel override map. Keys are channel ids (e.g. ``"slack"``),
    # values are policy strings.  Channels not listed fall back to
    # ``pending_overflow_policy``. Empty dict by default — no channel is
    # tuned independently.
    pending_overflow_policy_per_channel: dict[str, str] = Field(default_factory=dict)
    # Stream relay coalescing window. Consecutive text deltas inside a single
    # window are concatenated into one chunk before being yielded to the
    # channel adapter's ``send_streaming``. ``0`` (default) preserves the
    # historical one-chunk-per-delta behaviour. Operators tune this for
    # adapters that incur a per-call cost on ``send_streaming`` updates.
    stream_relay_coalesce_ms: float = Field(default=0.0, ge=0)
    # Hard cap on the size of a coalesced chunk. ``0`` (default) keeps the
    # historical behaviour — used together with
    # ``stream_relay_coalesce_ms`` to enable batching.
    stream_relay_coalesce_chars: int = Field(default=0, ge=0)
    # Run the independent reads before a turn's first model request (provider
    # recall, trading context, deferred-tool hydrate, router context, the
    # first-turn memory index warm) concurrently instead of one after another.
    # The assembled prompt is the same either way; ``false`` restores the
    # serial order.
    concurrent_turn_setup: bool = True
    # Resume a turn that a gateway restart or crash cut short, from what its
    # transcript shows (``gateway/turn_recovery.py``). A turn whose last tool
    # calls have no recorded result resumes with read and status tools only.
    # ``false`` only reports such turns (``/ready``, ``doctor``, a note in the
    # session) and leaves continuing to the user.
    resume_interrupted_turns: bool = True

    @field_validator("pending_overflow_policy")
    @classmethod
    def _validate_overflow_policy(cls, value: str) -> str:
        from agentos.gateway.task_runtime import PendingOverflowPolicy

        try:
            PendingOverflowPolicy(value)
        except ValueError as exc:
            valid = ", ".join(member.value for member in PendingOverflowPolicy)
            raise ValueError(f"pending_overflow_policy must be one of {{{valid}}}") from exc
        return value

    @field_validator("pending_overflow_policy_per_channel")
    @classmethod
    def _validate_per_channel_policy(cls, value: dict[str, str]) -> dict[str, str]:
        from agentos.gateway.task_runtime import PendingOverflowPolicy

        valid = ", ".join(member.value for member in PendingOverflowPolicy)
        for channel, policy in value.items():
            try:
                PendingOverflowPolicy(policy)
            except ValueError as exc:
                raise ValueError(
                    f"pending_overflow_policy_per_channel[{channel!r}] must be one of {{{valid}}}"
                ) from exc
        return value


class LlmCircuitBreakerConfig(BaseModel):
    """Provider health breaker: skip a failing provider instead of retrying it.

    ``failure_threshold`` consecutive provider-health failures (overload,
    transport, rate limit) open the breaker for ``cooldown_seconds``; the
    window doubles per consecutive trip up to ``max_cooldown_seconds``. One
    half-open probe per window re-closes it when the provider recovers.
    """

    enabled: bool = True
    failure_threshold: int = Field(default=3, ge=1)
    cooldown_seconds: float = Field(default=60.0, gt=0)
    max_cooldown_seconds: float = Field(default=600.0, gt=0)


class LlmRepetitionGuardConfig(BaseModel):
    """Stop a streamed response that degenerates into repeated output.

    Checks start once the text (or the reasoning) of one response passes
    ``first_check_chars`` and look only at the last ``tail_chars``. A response
    trips when an exactly repeating unit (anchored on ``window_chars``
    characters) or one repeated line covers ``min_coverage`` of that tail with
    at least ``min_repeats`` copies. The response is cut after the first copy
    and continued once; a second trip ends the turn with
    ``repetition_detected``.
    """

    enabled: bool = True
    first_check_chars: int = Field(default=16_000, ge=1_000)
    tail_chars: int = Field(default=64_000, ge=1_000)
    window_chars: int = Field(default=60, ge=8, le=1_000)
    min_repeats: int = Field(default=5, ge=2)
    min_coverage: float = Field(default=0.5, gt=0, le=1)


class LlmProviderConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_LLM_")

    provider: str = "openrouter"
    model: str = "anthropic/claude-haiku-5.5"
    api_key: str = ""
    api_key_env: str = ""
    base_url: str = "https://openrouter.ai/api/v1"
    proxy: str = ""  # explicit HTTP proxy URL (e.g. http://127.0.0.1:7890)
    max_tokens: int = 0  # 0 = auto-resolve from model catalog; >0 = explicit override
    # Optional global thinking level: off|minimal|low|medium|high|xhigh|adaptive.
    # When unset, agentos_router may suggest thinking for selected tiers.
    thinking: str | None = None
    # Only applies when provider = "openrouter": map model id -> upstream
    # provider name. Mapped models send provider.order=[name] so the provider
    # is preferred without disabling OpenRouter fallback.
    provider_routing: dict[str, str] = Field(default_factory=dict)
    # Health-aware failover: see LlmCircuitBreakerConfig.
    circuit_breaker: LlmCircuitBreakerConfig = Field(default_factory=LlmCircuitBreakerConfig)
    # Degenerate-output guard: see LlmRepetitionGuardConfig.
    repetition_guard: LlmRepetitionGuardConfig = Field(default_factory=LlmRepetitionGuardConfig)

    @model_validator(mode="after")
    def _default_base_url_follows_provider(self) -> LlmProviderConfig:
        """An unset ``base_url`` is the configured provider's own endpoint.

        The field default is OpenRouter's, the default provider's. Kept for
        any other provider, it sent that provider's key to OpenRouter.
        """
        if "base_url" in self.model_fields_set:
            return self
        from agentos.provider.registry import default_base_url_for

        self.base_url = default_base_url_for(self.provider)
        # Still a default, not a choice: a copy validated again follows its
        # provider too.
        self.__pydantic_fields_set__.discard("base_url")
        return self

    @model_validator(mode="after")
    def _normalize_direct_deepseek_model(self) -> LlmProviderConfig:
        if str(self.provider or "").strip().lower() != "deepseek":
            return self
        aliases = {
            "deepseek/deepseek-v4-flash": "deepseek-v4-flash",
            "deepseek/deepseek-v4-pro": "deepseek-v4-pro",
            "openai/gpt-5.6-luna": "gpt-5.6-luna",
            "openai/gpt-6-luna": "gpt-6-luna",
            "anthropic/claude-haiku-5.5": "claude-haiku-5.5",
        }
        model = str(self.model or "").strip()
        if model in aliases:
            self.model = aliases[model]
        return self


# Module-level dedupe state for the legacy ``enabled`` deprecation warning.
# A plain ``bool`` flag guarded by a ``Lock`` makes the check-and-set atomic
# across concurrent constructors; ``threading.Event`` is *not* atomic for
# the test-then-set pattern (two threads can both observe is_set()==False
# before either calls set()), which would emit duplicate warnings.
_LEGACY_ENABLED_WARN_LOCK = threading.Lock()
_LEGACY_ENABLED_WARNED = False

# Pydantic-style truthy/falsy string sets (case-insensitive). Mirrors the
# loose ``bool`` validator semantics so the migrated ``enabled`` key behaves
# the way pydantic-settings v2 would have validated it before the field was
# removed.
_TRUTHY_STRINGS = frozenset({"1", "true", "yes", "on", "y", "t"})
_FALSY_STRINGS = frozenset({"0", "false", "no", "off", "n", "f"})


def _coerce_legacy_enabled(value: Any) -> bool:
    """Strict bool coercion for the deprecated ``enabled`` legacy key.

    Matches pydantic v2 loose-bool semantics for strings (case-insensitive
    accept of ``{1, true, y, yes, on, t}`` / ``{0, false, n, no, off, f}``)
    and ints ``0``/``1``. Any other value raises ``ValueError`` so invalid
    inputs (e.g. ``"maybe"``) surface as a ``ValidationError`` rather than
    being silently mapped to ``mode="off"``.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUTHY_STRINGS:
            return True
        if normalized in _FALSY_STRINGS:
            return False
    elif isinstance(value, int):
        # ``bool`` is a subclass of ``int`` so it was handled above; only the
        # unambiguous 0/1 ints match pydantic loose bool.
        if value == 0:
            return False
        if value == 1:
            return True
    raise ValueError(f"prompt_cache.enabled: cannot coerce {value!r} to bool")


class PromptCacheConfig(BaseSettings):
    # ``env_prefix`` stays so ``AGENTOS_CACHE_MODE`` continues to bind the
    # ``mode`` field. The legacy ``AGENTOS_CACHE_ENABLED`` env var is no
    # longer a field — it is probed explicitly in ``__init__`` below and
    # routed through the legacy migration validator, because pydantic-
    # settings only surfaces env keys that correspond to declared fields
    # to ``model_validator(mode='before')``.
    model_config = SettingsConfigDict(env_prefix="AGENTOS_CACHE_")

    mode: Literal["off", "auto", "on"] = "auto"
    # Lifetime of the cached stable prefix (system prompt and tools) on
    # providers with explicit cache breakpoints (Anthropic). "1h" costs 2x the
    # base input price per cache write instead of 1.25x and pays off when a
    # session pauses longer than 5 minutes between requests.
    # Env: AGENTOS_CACHE_TTL.
    ttl: Literal["5m", "1h"] = "5m"

    def __init__(self, **data: Any) -> None:
        # Surface the legacy ``AGENTOS_CACHE_ENABLED`` env var to the
        # before-validator. Without this probe the env var would be
        # silently dropped after the field was removed from the model.
        if "enabled" not in data:
            legacy_env = os.environ.get("AGENTOS_CACHE_ENABLED")
            if legacy_env is not None and legacy_env != "":
                data["enabled"] = legacy_env
        super().__init__(**data)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_enabled(cls, data: Any) -> Any:
        """Map the deprecated ``enabled`` key onto ``mode`` (one warn/proc)."""
        if not isinstance(data, dict):
            return data
        if "enabled" in data and "mode" not in data:
            legacy = _coerce_legacy_enabled(data.pop("enabled"))
            data["mode"] = "on" if legacy else "off"
            # Atomic check-and-set under the lock so concurrent constructors
            # cannot both win the dedupe race. The actual ``warnings.warn``
            # call is performed *outside* the lock to avoid holding it across
            # user-supplied warning filters/handlers (which could deadlock or
            # be slow).
            global _LEGACY_ENABLED_WARNED
            with _LEGACY_ENABLED_WARN_LOCK:
                should_warn = not _LEGACY_ENABLED_WARNED
                if should_warn:
                    _LEGACY_ENABLED_WARNED = True
            if should_warn:
                warnings.warn(
                    f"prompt_cache.enabled is deprecated; use prompt_cache.mode "
                    f"({{off|auto|on}}). Mapped enabled={legacy!r} -> "
                    f"mode={data['mode']!r}. Removal target: 0.next+2.",
                    DeprecationWarning,
                    stacklevel=2,
                )
        elif "enabled" in data:
            # Explicit ``mode`` wins; drop legacy silently.
            data.pop("enabled")
        return data

    @property
    def effective_mode(self) -> Literal["off", "auto", "on"]:
        """Return the product-facing prompt-cache mode.

        ``mode`` is the single source of truth; legacy ``enabled`` keys
        are migrated by ``_migrate_legacy_enabled`` before they reach
        this property.
        """
        return self.mode


class MemoryNudgeConfig(BaseModel):
    """Periodic memory-review nudge.

    Curated memory only fills up when something asks the agent to write to it.
    Left alone, an agent will happily run for hundreds of turns with an empty
    MEMORY.md, because saving is never the most urgent thing in any single
    turn. The nudge closes that gap: every N user turns, once the reply is
    already on the wire, a short background turn re-reads the conversation and
    saves anything durable it finds.

    It runs after the response so it never competes with the user's task for
    model attention, and it is skipped entirely when the model already wrote
    to memory on its own -- an agent that curates unprompted needs no nudge.

    Adapted from hermes-agent's memory nudge (MIT, © 2025 Nous Research).
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    # User turns between reviews. 0 disables the nudge entirely.
    interval: int = Field(default=10, ge=0)
    # Ceiling on the review turn's own tool loop. The review has one job --
    # read the transcript, decide, maybe call `memory` -- so it should never
    # need a long loop; a low cap bounds the cost of a confused review.
    max_iterations: int = Field(default=6, ge=1)
    # Give up on a review that outlives its usefulness rather than letting it
    # trail the session.
    timeout_seconds: float = Field(default=90.0, gt=0)
    # Turn kinds that must never trigger a review. Cron/heartbeat/subagent
    # turns are machine traffic: their transcripts say nothing durable about
    # the user, and reviewing them would write the harness into memory.
    excluded_run_kinds: list[str] = Field(
        default_factory=lambda: ["memory_nudge", "cron", "heartbeat", "subagent", "recall"]
    )
    # Also run the review once right before a compaction summarises a private
    # conversation (proactive and manual compactions; a compaction forced by
    # a full context has no room for it). Bounded by ``timeout_seconds``;
    # compaction never waits longer and never depends on what it saved.
    before_compaction: bool = True


class LearningCuratorConfig(BaseModel):
    """Skill curator: archive local skills nobody has used for a while."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    # A skill unused for this many days is archived (moved, never deleted).
    stale_days: int = Field(default=30, ge=1)
    # Hours between curator passes. A pass only runs while no turn is in flight.
    interval_hours: float = Field(default=24.0, gt=0)


class LearningConfig(BaseSettings):
    """Background learning review and skill curator.

    Every ``review_interval_turns`` user turns, or ``review_interval_tool_iterations``
    tool calls since the last review, a background auxiliary-model call reads a
    bounded digest of the conversation next to the current curated memory and
    skill index and proposes memory saves and skill changes as strict JSON.

    ``mode`` decides what happens to a proposal: ``off`` never reviews,
    ``propose`` (default) stores it as a draft for ``agentos skills learned``
    to apply or reject, ``auto`` applies it at once. Every applied change keeps
    the previous version so it can be undone.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_LEARNING_",
        env_nested_delimiter="__",
        extra="forbid",
    )

    mode: Literal["off", "propose", "auto"] = "propose"
    review_interval_turns: int = Field(default=10, ge=0)
    review_interval_tool_iterations: int = Field(default=15, ge=0)
    # Ceiling on the transcript digest handed to the reviewer.
    max_digest_chars: int = Field(default=12_000, ge=1_000)
    max_proposals_per_review: int = Field(default=5, ge=1, le=20)
    # Drafts kept awaiting a decision; the oldest are dropped past this.
    max_pending: int = Field(default=50, ge=1)
    timeout_seconds: float = Field(default=90.0, gt=0)
    excluded_run_kinds: list[str] = Field(
        default_factory=lambda: ["memory_nudge", "cron", "heartbeat", "subagent", "recall"]
    )
    curator: LearningCuratorConfig = Field(default_factory=LearningCuratorConfig)


class SafetyConfig(BaseModel):
    """Prompt-ingress safety controls."""

    wrap_untrusted_workspace: bool = True
    injection_scan_mode: Literal["off", "report", "enforce"] = "report"


class PromptConfig(BaseModel):
    """Prompt-layer feature flags."""

    platform_hint_enabled: bool = True
    env_probe_enabled: bool = True


MemoryEmbeddingProvider = Literal[
    "auto",
    "none",
    "local",
    "openai",
    "openai-compatible",
    "ollama",
]


class MemoryEmbeddingLocalConfig(BaseModel):
    """Local memory embedding settings."""

    model: str | None = None
    onnx_dir: str | None = None


class MemoryEmbeddingRemoteConfig(BaseModel):
    """OpenAI-compatible remote memory embedding settings."""

    api_key: str | None = None
    api_key_env: str | None = None
    base_url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    model: str | None = None
    dimensions: int | None = Field(default=None, ge=1)


class MemoryEmbeddingOllamaConfig(BaseModel):
    """Ollama memory embedding settings."""

    base_url: str | None = None
    model: str | None = None


class MemoryEmbeddingConfig(BaseModel):
    """Embedding provider selection for the stable memory search index.

    ``provider`` is the canonical field. ``mode`` and the flat
    ``api_key``/``base_url``/``model`` fields remain for older configs.
    Concrete ``provider`` values win over legacy ``mode``. The default
    ``provider="auto"`` still honors legacy ``mode`` so old configs keep
    round-tripping safely.
    """

    provider: MemoryEmbeddingProvider = "auto"
    mode: MemoryEmbeddingProvider | None = None
    model: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    local: MemoryEmbeddingLocalConfig = Field(default_factory=MemoryEmbeddingLocalConfig)
    remote: MemoryEmbeddingRemoteConfig = Field(default_factory=MemoryEmbeddingRemoteConfig)
    ollama: MemoryEmbeddingOllamaConfig = Field(default_factory=MemoryEmbeddingOllamaConfig)

    @property
    def requested_provider(self) -> MemoryEmbeddingProvider:
        if self.provider == "auto" and self.mode:
            return self.mode
        return self.provider


class MemoryCostConfig(BaseModel):
    """Stable memory implementation cost knobs."""

    model_config = ConfigDict(extra="forbid")

    query_embedding_cache: Literal["off", "shadow", "on"] = "on"


class Mem0ProviderSettings(BaseModel):
    """Settings for the mem0 external memory provider (Plan B).

    Defaults target a fully local stack (Ollama LLM + embedder) so the
    provider works offline without API keys. ``vector_store_path`` defaults to
    ``None`` — the provider resolves ``<agent state dir>/mem0`` at boot.
    """

    model_config = ConfigDict(extra="forbid")

    llm_provider: str = "ollama"
    llm_model: str = "qwen3:4b"
    llm_base_url: str = "http://localhost:11434"
    embedder_provider: str = "ollama"
    embedder_model: str = "embeddinggemma"
    embedder_base_url: str = "http://localhost:11434"
    vector_store_path: str | None = None


class MemoryProviderSettings(BaseModel):
    """External memory-provider selection (Plan B).

    ``name`` is ``None`` (disabled) by default — the provider layer adds zero
    overhead unless a provider is explicitly selected. Set ``name="mem0"`` to
    activate the mem0 provider (requires the ``mem0`` extra).
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = None  # None/"" = disabled (default)
    mem0: Mem0ProviderSettings = Field(default_factory=Mem0ProviderSettings)


class MemoryRecallConfig(BaseModel):
    """Proactive memory recall before each eligible user turn.

    Two lanes run before the model sees the turn:

    * **trigger** -- a cheap lexical search of the built-in memory index with
      the user's message; a strong match is injected as a fenced, bounded
      ``## Recalled Memory`` block. Bounded by ``[memory]
      recall_timeout_seconds``.
    * **deep** -- only when the message asks about the past and the trigger
      lane had no strong match (``mode="escalate"``), or on every eligible
      turn (``mode="always"``): a wider search plus one small-model call that
      summarizes what is relevant or answers NONE. Bounded by
      ``deep_timeout_seconds``. ``mode="off"`` keeps only the trigger lane.

    Only interactive, user-facing, private sessions run it: heartbeat, cron,
    sub-agent, inter-session and other internal turns are skipped.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    mode: Literal["escalate", "always", "off"] = "escalate"
    # Trigger lane: minimum match score (0-1) for a hit to be injected, and
    # how many hits may be injected.
    trigger_min_score: float = Field(default=0.65, ge=0.0, le=1.0)
    trigger_max_hits: int = Field(default=3, ge=1, le=10)
    # Hard cap on the characters one recall block may add to the prompt.
    max_injected_chars: int = Field(default=1800, ge=200, le=8000)
    # Deep lane: hard deadline, summary cap, and optional model override
    # (otherwise the [auxiliary] / [llm] model resolution applies).
    deep_timeout_seconds: float = Field(default=8.0, gt=0, le=120)
    deep_max_summary_chars: int = Field(default=400, ge=40, le=2000)
    deep_max_results: int = Field(default=6, ge=1, le=20)
    provider: str = ""
    model: str = ""


class MemoryConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_MEMORY_",
        env_nested_delimiter="__",
        extra="forbid",
    )

    cost: MemoryCostConfig = Field(default_factory=MemoryCostConfig)

    # Markdown memory source location: "state" keeps internal state layout;
    # "workspace" stores MEMORY.md and memory/*.md under the active agent workspace.
    source: Literal["state", "workspace"] = "workspace"
    retrieval_mode: Literal["hybrid", "fts_only"] = "hybrid"
    embedding: MemoryEmbeddingConfig = Field(default_factory=MemoryEmbeddingConfig)
    sync_interval_minutes: float = Field(default=0.0, ge=0.0)
    session_source_enabled: bool = False

    # Passive injection
    # 6400 gives headroom for the default curated budgets (4000 memory +
    # 2000 user = 6000 chars of entry content) plus header/separator
    # overhead (304 chars at full budgets), so a full memory block + full
    # user block both fit at defaults and the block-boundary truncation
    # (drop-whole-block) path is unreachable unless a store is configured
    # with a larger limit.
    inject_limit: int = 6400  # max chars for passive memory injection into system prompt

    # Size limits (0 = disabled)
    max_file_size_kb: int = 1024  # 1 MB per file
    max_total_size_kb: int = 102400  # 100 MB total
    max_files: int = 500  # max number of memory files

    # TTL (0 = disabled, no auto-prune)
    entry_ttl_days: int = 0
    # Background TTL sweep cadence (minutes). Set to 0 to opt out of
    # background sweep while keeping in-line TTL on memory_save. No-op
    # when entry_ttl_days = 0.
    ttl_sweep_interval_minutes: float = Field(default=60.0, ge=0.0)

    # Per-turn auto capture / recall
    auto_capture_enabled: bool = True
    capture_mode: Literal["turn_pair", "off"] = "turn_pair"
    capture_user: bool = True
    capture_assistant: bool = False
    capture_excluded_run_kinds: list[str] = Field(
        default_factory=lambda: ["recall", "session_recall"]
    )
    capture_excluded_provenance_kinds: list[str] = Field(
        default_factory=lambda: [
            "recall",
            "tool_result",
            "memory_injected",
            "internal_system",
            # Another session's message is not something the user said.
            "inter_session",
        ]
    )
    capture_max_chars: int = 2000
    capture_roll_max_chars: int = Field(default=50_000, ge=0)

    # Retriever tuning
    temporal_decay_enabled: bool = False
    temporal_decay_half_life_days: float = 30.0
    mmr_enabled: bool = False
    mmr_lambda: float = 0.7
    vector_weight: float = 0.7
    text_weight: float = 0.3

    # Periodic memory-review nudge
    nudge: MemoryNudgeConfig = Field(default_factory=MemoryNudgeConfig)

    # Curated memory (hermes-style bounded entry stores). Char budgets for the
    # always-injected MEMORY.md / USER.md files. Chars, not tokens — char
    # counts are model-independent.
    curated_memory_char_limit: int = 4000
    curated_user_char_limit: int = 2000

    # External memory provider (Plan B). Disabled by default (name=None) — the
    # provider layer is never imported unless a provider is explicitly selected.
    provider: MemoryProviderSettings = Field(default_factory=MemoryProviderSettings)
    # Hard deadline for the external provider's per-turn recall. A recall that
    # misses it does not hold the turn: the turn goes on without it and the
    # recall finishes in the background, standing in on the next turn if that
    # one is late too.
    recall_timeout_seconds: float = Field(default=1.5, gt=0)
    # Proactive recall from the built-in index (trigger + deep lanes).
    recall: MemoryRecallConfig = Field(default_factory=MemoryRecallConfig)


def _tier(
    *,
    provider: str,
    model: str,
    description: str,
    thinking_level: str | None = None,
    image_only: bool = False,
) -> dict:
    """Build one router tier entry from a model declared in the registry.

    ``supports_image`` is read from the registry rather than restated here --
    whether a model can see an image is a fact about the model, not a routing
    decision. ``description`` and ``thinking_level`` stay per-profile, because
    the same model is deliberately c2 at ``medium`` and c3 at ``high`` inside
    one profile.

    The one exception is an ``image_only`` tier, which always carries
    ``supports_image``: that is the tier's role, the same invariant onboarding
    enforces on a saved ``image_model``. The registry keeps the flag off for a
    vision-capable model that also serves as a text tier (``gpt-6-luna``), so
    that image turns do not land on the text tier at its text thinking level;
    reading the flag from there would leave the image tier unable to take an
    image.

    Raises on an unknown id, so a tier default cannot ship without a price and
    a context window: that miss used to surface only as a plausible wrong
    number much later (issue #140).
    """
    facts = model_registry.by_id(model)
    if facts is None:
        raise ValueError(
            f"router tier default {model!r} ({provider}) is not declared in "
            "agentos.model_registry -- add it there with its price and windows"
        )
    tier: dict = {
        "provider": provider,
        "model": model,
        "description": description,
        "supports_image": facts.supports_image,
    }
    # Absent keys must stay absent: the dashscope tiers carry no
    # thinking_level, and only image tiers carry image_only.
    if image_only:
        tier["image_only"] = True
        tier["supports_image"] = True
    if thinking_level is not None:
        tier["thinking_level"] = thinking_level
    return tier


def _default_tiers() -> dict:
    """Default model routing config.

    The default tier profile is OpenRouter, so ``_default_tiers`` aliases
    :func:`_openrouter_tiers`. The alias is kept because several call sites and
    tests refer to "the default tier set" by this name.
    """
    return _openrouter_tiers()


def _bankr_tiers() -> dict:
    """Bankr LLM Gateway routing config.

    Model ids are bare (e.g. ``claude-haiku-5.5``) as served by the Bankr
    gateway at ``llm.bankr.bot``. Where a bare id is shared with a direct
    provider contract that allows more output than the gateway does (the older
    ``deepseek-v4-flash``: 393K direct, 128K here), the bankr entry in
    ``_PROVIDER_STATIC_FALLBACK`` (model_catalog) carries the gateway's cap.
    """
    return {
        "c0": _tier(
            provider="bankr",
            model="claude-haiku-5.5",
            description=(
                "fast Claude Haiku 5.5 route for trivial chat, short rewrites, extraction, and "
                "low-risk simple Q&A"
            ),
            thinking_level="low",
        ),
        "c1": _tier(
            provider="bankr",
            model="claude-haiku-5.5",
            description=(
                "default balanced text model for normal agent work, coding assistance, debugging, "
                "and moderate analysis"
            ),
            thinking_level="medium",
        ),
        "c2": _tier(
            provider="bankr",
            model="claude-sonnet-5.6",
            description=(
                "stronger text model for multi-step coding, structured reasoning, larger context "
                "synthesis, and harder analysis"
            ),
            thinking_level="high",
        ),
        "c3": _tier(
            provider="bankr",
            model="claude-opus-5.6",
            description=(
                "Highest-quality text reasoning model for difficult planning, deep review, complex "
                "debugging, and high-stakes synthesis"
            ),
            thinking_level="high",
        ),
        "image_model": _tier(
            provider="bankr",
            model="claude-haiku-5.5",
            description=(
                "Image model: vision-capable route for user-supplied image attachments, "
                "screenshots, diagrams, and visual question answering"
            ),
            thinking_level="medium",
            image_only=True,
        ),
    }


def _opencap_tiers() -> dict:
    """OpenCAP routing config using neutral bare model ids served by its gateway.

    Declared separately from ``_bankr_tiers`` rather than copied from it. The two
    gateways publish overlapping but not identical catalogs, and only OpenCAP
    exposes a public catalog we can check a default against -- so a model that is
    current on one is not automatically current on the other, and cloning the
    table made OpenCAP silently inherit Bankr's release cadence.

    c2 and c3 stay on Claude Sonnet 5.5 and Opus 5.5: the live catalog did not
    list the 5.6 models on 2026-12-22, when the other gateways moved to them.

    Safety-sensitive models such as ``oc-uncensored-1.0`` remain available as
    explicit user overrides, but are never selected by the recommended profile.
    """
    return {
        "c0": _tier(
            provider="opencap",
            model="claude-haiku-5.5",
            description=(
                "fast Claude Haiku 5.5 route for trivial chat, short rewrites, extraction, and "
                "low-risk simple Q&A"
            ),
            thinking_level="low",
        ),
        "c1": _tier(
            provider="opencap",
            model="claude-haiku-5.5",
            description=(
                "default balanced text model for normal agent work, coding assistance, debugging, "
                "and moderate analysis"
            ),
            thinking_level="medium",
        ),
        "c2": _tier(
            provider="opencap",
            model="claude-sonnet-5.5",
            description=(
                "stronger text model for multi-step coding, structured reasoning, larger context "
                "synthesis, and harder analysis"
            ),
            thinking_level="high",
        ),
        "c3": _tier(
            provider="opencap",
            model="claude-opus-5.5",
            description=(
                "Highest-quality text reasoning model for difficult planning, deep review, complex "
                "debugging, and high-stakes synthesis"
            ),
            thinking_level="high",
        ),
        "image_model": _tier(
            provider="opencap",
            model="claude-haiku-5.5",
            description=(
                "Image model: vision-capable route for user-supplied image attachments, "
                "screenshots, diagrams, and visual question answering"
            ),
            thinking_level="medium",
            image_only=True,
        ),
    }


def _surplus_tiers() -> dict:
    """Surplus Intelligence routing config over the bare ids its market serves.

    Surplus is a marketplace: every tier resolves to whichever seller is
    cheapest for that id at request time, so the defaults below pin capability
    tiers rather than a particular vendor's endpoint. Each id was checked
    against the live public catalog.

    ``claude-haiku-5.5`` serves c0, c1 and the image tier. Surplus lists it at
    100K context / 50K output where the other gateways publish 1M / 128K; the
    registry carries that as a Surplus-only window override.
    """
    return {
        "c0": _tier(
            provider="surplus",
            model="claude-haiku-5.5",
            description=(
                "fast Claude Haiku 5.5 route for trivial chat, short rewrites, extraction, and "
                "low-risk simple Q&A"
            ),
            thinking_level="low",
        ),
        "c1": _tier(
            provider="surplus",
            model="claude-haiku-5.5",
            description=(
                "default balanced text model for normal agent work, coding assistance, debugging, "
                "and moderate analysis"
            ),
            thinking_level="medium",
        ),
        "c2": _tier(
            provider="surplus",
            model="claude-sonnet-5.6",
            description=(
                "stronger text model for multi-step coding, structured reasoning, larger context "
                "synthesis, and harder analysis"
            ),
            thinking_level="high",
        ),
        "c3": _tier(
            provider="surplus",
            model="claude-opus-5.6",
            description=(
                "Highest-quality text reasoning model for difficult planning, deep review, complex "
                "debugging, and high-stakes synthesis"
            ),
            thinking_level="high",
        ),
        "image_model": _tier(
            provider="surplus",
            model="claude-haiku-5.5",
            description=(
                "Image model: vision-capable route for user-supplied image attachments, "
                "screenshots, diagrams, and visual question answering"
            ),
            thinking_level="medium",
            image_only=True,
        ),
    }


def _openrouter_tiers() -> dict:
    """Legacy OpenRouter routing config, kept as an explicit tier profile."""
    return {
        "c0": _tier(
            provider="openrouter",
            model="anthropic/claude-haiku-5.5",
            description=(
                "fast Claude Haiku 5.5 route for trivial chat, short rewrites, extraction, and "
                "low-risk simple Q&A"
            ),
            thinking_level="low",
        ),
        "c1": _tier(
            provider="openrouter",
            model="anthropic/claude-haiku-5.5",
            description=(
                "default balanced text model for normal agent work, coding assistance, debugging, "
                "and moderate analysis"
            ),
            thinking_level="medium",
        ),
        "c2": _tier(
            provider="openrouter",
            model="anthropic/claude-sonnet-5.6",
            description=(
                "stronger text model for multi-step coding, structured reasoning, larger context "
                "synthesis, and harder analysis"
            ),
            thinking_level="high",
        ),
        "c3": _tier(
            provider="openrouter",
            model="anthropic/claude-opus-5.6",
            description=(
                "Highest-quality text reasoning model for difficult planning, deep review, complex "
                "debugging, and high-stakes synthesis"
            ),
            thinking_level="high",
        ),
        "image_model": _tier(
            provider="openrouter",
            model="anthropic/claude-haiku-5.5",
            description=(
                "Image model: vision-capable route for user-supplied image attachments, "
                "screenshots, diagrams, and visual question answering"
            ),
            thinking_level="medium",
            image_only=True,
        ),
    }


# tier -> (description, thinking_level) of a subscription CLI profile; the
# model of each tier is ``CLI_TIER_MODELS`` (``agentos.cli_provider_models``).
_CLI_TIER_ROLES: dict[str, dict[str, tuple[str, str]]] = {
    "claude_cli": {
        "c0": ("Claude Code fast route: Haiku for trivial chat and simple Q&A", "low"),
        "c1": ("Claude Code balanced route: Sonnet for normal agent and coding work", "medium"),
        "c2": ("Claude Code strong route: Sonnet with more reasoning for harder tasks", "high"),
        "c3": ("Claude Code highest route: Opus for deep planning, review and debugging", "high"),
        "image_model": (
            "Claude Code image route: Sonnet for attached images and screenshots",
            "medium",
        ),
    },
    "codex_cli": {
        "c0": ("Codex fast route: GPT-6 Luna for trivial chat and simple Q&A", "medium"),
        "c1": ("Codex balanced route: GPT-6.1 Terra for normal agent work", "medium"),
        "c2": ("Codex strong route: GPT-6.2 Sol for complex text and coding tasks", "medium"),
        "c3": ("Codex highest route: GPT-6.3 Astra for the hardest tasks", "medium"),
        "image_model": (
            "Codex image route: GPT-6 Luna for attached images and screenshots",
            "medium",
        ),
    },
}


def _cli_tiers(provider: str) -> dict:
    """A subscription CLI's tier profile (``claude_cli`` / ``codex_cli``).

    Unlike :func:`_tier` this does not consult ``agentos.model_registry``: the
    model is whatever the CLI's own ``--model`` takes (``sonnet`` follows the
    latest Sonnet) and carries no per-token price. Only ``image_model`` takes
    images, as in every other profile: a text tier flagged ``supports_image``
    would be a candidate for every image turn.
    """
    tiers: dict = {}
    for name, (description, thinking_level) in _CLI_TIER_ROLES[provider].items():
        image_only = name == "image_model"
        tier: dict = {
            "provider": provider,
            "model": CLI_TIER_MODELS[provider][name],
            "description": description,
            "supports_image": image_only,
            "thinking_level": thinking_level,
        }
        if image_only:
            tier["image_only"] = True
        tiers[name] = tier
    return tiers


ROUTER_TIER_PROFILE_IDS = frozenset(
    {
        "bankr",
        "claude_cli",
        "codex_cli",
        "opencap",
        "surplus",
        "openrouter",
        "dashscope",
        "deepseek",
        "gemini",
        "volcengine",
        "openai",
        "zhipu",
        "moonshot",
    }
)


def _merge_tier_dicts(defaults: dict, overrides: object) -> dict:
    merged = {name: dict(value) for name, value in defaults.items()}
    if not overrides:
        return merged
    if not isinstance(overrides, dict):
        return merged
    for tier_name, override in overrides.items():
        if isinstance(override, dict) and isinstance(merged.get(tier_name), dict):
            tier = dict(merged[tier_name])
            tier.update(override)
            merged[tier_name] = tier
        else:
            merged[tier_name] = override
    return merged


def _router_tier_profile_defaults(profile: str | None) -> dict:
    normalized = (profile or "openrouter").strip().lower()
    if normalized not in ROUTER_TIER_PROFILE_IDS:
        allowed = ", ".join(sorted(ROUTER_TIER_PROFILE_IDS))
        raise ValueError(
            f"unknown agentos_router.tier_profile {profile!r}; expected one of {allowed}"
        )
    if normalized == "bankr":
        return _bankr_tiers()
    if normalized == "opencap":
        return _opencap_tiers()
    if normalized == "surplus":
        return _surplus_tiers()
    if normalized == "openrouter":
        return _openrouter_tiers()
    if normalized in _CLI_TIER_ROLES:
        return _cli_tiers(normalized)
    profiles = {
        "openai": {
            "c0": _tier(
                provider="openai",
                model="gpt-6-luna",
                description=(
                    "OpenAI fast route: GPT-6 Luna for fast, high-throughput simple work."
                ),
                thinking_level="medium",
            ),
            "c1": _tier(
                provider="openai",
                model="gpt-6.1-terra",
                description="OpenAI balanced route: GPT-6.1 Terra for normal agent work.",
                thinking_level="medium",
            ),
            "c2": _tier(
                provider="openai",
                model="gpt-6.2-sol",
                description="OpenAI strong route: GPT-6.2 Sol for complex text tasks.",
                thinking_level="medium",
            ),
            "c3": _tier(
                provider="openai",
                model="gpt-6.3-astra",
                description=(
                    "OpenAI highest route: GPT-6.3 Astra for the hardest tasks; the Pro "
                    "variants are excluded because they are not streaming-compatible."
                ),
                thinking_level="medium",
            ),
            "image_model": _tier(
                provider="openai",
                model="gpt-6-luna",
                description=(
                    "Image model: GPT-6 Luna for user-supplied image attachments, "
                    "screenshots, diagrams, and visual question answering"
                ),
                thinking_level="medium",
                image_only=True,
            ),
        },
        "dashscope": {
            "c0": _tier(
                provider="dashscope",
                model="qwen3.6-flash",
                description=(
                    "DashScope fast route: Qwen3.6 Flash for simple text tasks; pending live smoke."
                ),
            ),
            "c1": _tier(
                provider="dashscope",
                model="qwen3.7-plus",
                description=(
                    "DashScope balanced route: Qwen3.7 Plus for normal agent and coding work; "
                    "pending live smoke."
                ),
            ),
            "c2": _tier(
                provider="dashscope",
                model="qwen3.7-max",
                description="DashScope strong route: Qwen3.7 Max for complex text tasks.",
            ),
            "c3": _tier(
                provider="dashscope",
                model="qwen3.7-max",
                description=(
                    "DashScope highest route: Qwen3.7 Max; higher-thinking behavior requires "
                    "future payload support."
                ),
            ),
        },
        "deepseek": {
            "c0": _tier(
                provider="deepseek",
                model="deepseek-v4-flash",
                description=(
                    "DeepSeek fast route: V4 Flash with no router-requested thinking; request ID "
                    "pending live smoke."
                ),
                thinking_level="off",
            ),
            "c1": _tier(
                provider="deepseek",
                model="deepseek-v4-flash",
                description=(
                    "DeepSeek balanced route: V4 Flash with thinking enabled; request ID pending "
                    "live smoke."
                ),
                thinking_level="low",
            ),
            "c2": _tier(
                provider="deepseek",
                model="deepseek-v4-pro",
                description=(
                    "DeepSeek strong route: V4 Pro with thinking enabled; request ID pending live "
                    "smoke."
                ),
                thinking_level="medium",
            ),
            "c3": _tier(
                provider="deepseek",
                model="deepseek-v4-pro",
                description=(
                    "DeepSeek highest route: same V4 Pro wire behavior until effort-level support "
                    "is added."
                ),
                thinking_level="high",
            ),
        },
        "gemini": {
            "c0": _tier(
                provider="gemini",
                model="gemini-3.5-flash-lite",
                description="Gemini fast route: 3.5 Flash-Lite for low-latency tasks.",
                thinking_level="low",
            ),
            "c1": _tier(
                provider="gemini",
                model="gemini-3.8-flash",
                description="Gemini balanced route: 3.8 Flash for normal agent work.",
                thinking_level="low",
            ),
            "c2": _tier(
                provider="gemini",
                model="gemini-4-carbon",
                description=(
                    "Gemini strong route: 4 Carbon with medium thinking for complex "
                    "coding and reasoning."
                ),
                thinking_level="medium",
            ),
            "c3": _tier(
                provider="gemini",
                model="gemini-4-carbon",
                description=(
                    "Gemini highest route: 4 Carbon with high thinking for the hardest "
                    "coding and agentic work."
                ),
                thinking_level="high",
            ),
            "image_model": _tier(
                provider="gemini",
                model="gemini-3.5-flash-lite",
                description=(
                    "Image model: Gemini 3.5 Flash-Lite for user-supplied image attachments, "
                    "screenshots, diagrams, and visual question answering"
                ),
                thinking_level="medium",
                image_only=True,
            ),
        },
        "zhipu": {
            "c0": _tier(
                provider="zhipu",
                model="glm-4.7-flashx",
                description=(
                    "Zhipu fast route: GLM-4.7 FlashX for simple text tasks; live smoke may "
                    "require fallback."
                ),
            ),
            "c1": _tier(
                provider="zhipu",
                model="glm-5",
                description="Zhipu balanced route: GLM-5 for normal agent work.",
                thinking_level="low",
            ),
            "c2": _tier(
                provider="zhipu",
                model="glm-5.2",
                description="Zhipu strong route: GLM-5.2 for complex text tasks.",
                thinking_level="medium",
            ),
            "c3": _tier(
                provider="zhipu",
                model="glm-5.2",
                description="Zhipu highest route: GLM-5.2 with high reasoning effort.",
                thinking_level="high",
            ),
        },
        "moonshot": {
            "c0": _tier(
                provider="moonshot",
                model="kimi-k2.5",
                description=(
                    "Moonshot fast route: Kimi K2.5 for cost-efficient agent work with 256K "
                    "context."
                ),
                thinking_level="low",
            ),
            "c1": _tier(
                provider="moonshot",
                model="kimi-k2.5",
                description="Moonshot balanced route: Kimi K2.5 for normal multimodal agent work.",
                thinking_level="medium",
            ),
            "c2": _tier(
                provider="moonshot",
                model="kimi-k2.6",
                description=(
                    "Moonshot strong route: Kimi K2.6 for complex coding, reasoning, and "
                    "multimodal tasks."
                ),
                thinking_level="medium",
            ),
            "c3": _tier(
                provider="moonshot",
                model="kimi-k2.6",
                description=(
                    "Moonshot highest route: Kimi K2.6 for the hardest long-horizon agent work."
                ),
                thinking_level="high",
            ),
        },
        "volcengine": {
            "c0": _tier(
                provider="volcengine",
                model="doubao-seed-2-0-mini-260215",
                description=(
                    "Volcengine fast route: Doubao Seed 2.0 Mini for low-latency, low-cost simple "
                    "text tasks."
                ),
                thinking_level="off",
            ),
            "c1": _tier(
                provider="volcengine",
                model="doubao-seed-2-0-lite-260215",
                description=(
                    "Volcengine balanced route: Doubao Seed 2.0 Lite for daily agent work with "
                    "lower cost than Pro."
                ),
                thinking_level="low",
            ),
            "c2": _tier(
                provider="volcengine",
                model="doubao-seed-2-0-pro-260215",
                description=(
                    "Volcengine strong route: Doubao Seed 2.0 Pro for complex reasoning and "
                    "multimodal-capable text work."
                ),
                thinking_level="medium",
            ),
            "c3": _tier(
                provider="volcengine",
                model="doubao-seed-2-0-code-preview-260215",
                description=(
                    "Volcengine highest route: Doubao Seed 2.0 Code Preview for the hardest coding "
                    "and code-review routes."
                ),
                thinking_level="high",
            ),
        },
    }
    return {name: dict(value) for name, value in profiles[normalized].items()}


class PilotConfig(BaseModel):
    """Pilot router strategy settings (``[agentos_router.pilot]``).

    Only relevant when ``agentos_router.strategy = "pilot-v1"``. The
    strategy's ``t_eff`` coupling (max with ``router.confidence_threshold``)
    lives in ``pilot/postprocess.py``; this model just carries the numbers.
    ``pilot_artifact_dir`` overrides the bundled ``models/pilot_v1/`` root
    (used by the boot/doctor asset probe and the dispatch builder).
    """

    model_config = ConfigDict(extra="ignore")

    safety_net_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    pilot_artifact_dir: str | None = None


class JevConfig(BaseModel):
    """Jev cloud classifier settings (``[agentos_router.jev]``).

    Only relevant when ``agentos_router.strategy = "jev"`` (experimental,
    opt-in). The strategy sends the CURRENT turn text to typesafe.ai's Jev
    "System One" model and maps its calibrated ``choice`` / ``noul`` answers
    onto ``c0``–``c3``. ``api_key`` is redacted on every public surface and is
    never written to ``config.toml`` when it equals ``$<api_key_env>``.
    """

    model_config = ConfigDict(extra="ignore")

    api_key: str | None = None
    api_key_env: str = "TYPESAFE_API_KEY"
    base_url: str = "https://api.typesafe.ai"
    model: str = "jev-latest"
    # Own budget (not judge_input_max_chars): a different service with its own
    # pricing, so tuning the judge must not silently change Jev traffic.
    input_max_chars: int = Field(default=4000, ge=1000)
    # ``high_risk`` noul probability at or above which the turn is floored at
    # c3 (destructive / production-affecting request).
    high_risk_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    # Strategy-internal timeout; None derives it from routing_timeout_seconds,
    # staying strictly below the outer router budget.
    timeout_seconds: float | None = Field(default=None, gt=0.0)
    short_circuit_enabled: bool = True
    # When True, a turn that carries tool definitions is never routed below
    # c1 (LLM-judge parity). Off by default: Jev's calibrated confidence
    # already lets the engine gate handle an unsure R0, and the floor would
    # make c0 unreachable in every tool-bearing chat.
    agentic_floor_enabled: bool = False


class AgentOSRouterConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_ROUTER_",
        extra="ignore",  # tolerate removed legacy router fields in old configs
    )

    enabled: bool = True
    cost_aware: bool = True
    auto_thinking: bool = True
    # Cap the routed tier's thinking level for cheap tiers (c0 -> low,
    # c1 -> medium) when the level came from the tier itself.
    effort_by_tier: bool = True
    rollout_phase: str = "full"  # "observe" | "prompt_only" | "full"
    # "pilot-v1" (default: local ONNX+MiniLM router, English-optimized, no LLM
    # call) | "llm_judge" (routes via a small LLM judge call) | "jev"
    # (experimental: typesafe.ai Jev cloud classifier, see [agentos_router.jev]).
    # The pilot bundle
    # ships in the wheel under agentos_router/models/; a missing bundle degrades
    # to the default tier unless require_router_runtime is set. Valid ids come
    # from the router strategy registry (agentos.router_strategies); a persisted
    # legacy "v4_phase3" is force-migrated to "pilot-v1" on config load.
    strategy: str = DEFAULT_ROUTER_STRATEGY
    tier_profile: str | None = None
    tiers: dict = Field(default_factory=_default_tiers)
    default_tier: str = DEFAULT_TEXT_TIER
    # Bounded to [0.0, 1.0]: judge self-reported confidence is uncalibrated so
    # LLMJudgeStrategy pins confidence=1.0 to keep the deterministic confidence
    # gate inert (spec D3). That inertness holds ONLY while threshold <= 1.0; a
    # value >1.0 would silently downgrade every non-default judged turn to the
    # default tier, disabling the router. le=1.0 enforces the spec-D3 invariant.
    confidence_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    # LLM judge (strategy="llm_judge"). None judge_model = AUTO: resolve the
    # judge from the active tier profile's cheapest text tier (c0 first).
    judge_model: str | None = None
    judge_provider: str | None = None  # only valid when it matches llm.provider
    # Local OpenAI-compatible judge endpoint (Ollama / LM Studio / llama.cpp /
    # vLLM). Only takes effect when judge_model is set; when it is, the judge
    # client is built against this base URL with judge_api_key, bypassing the
    # credential-must-match-llm.provider constraint (a local endpoint needs no
    # cloud credentials). None judge_base_url keeps the normal resolution chain.
    judge_base_url: str | None = None
    judge_api_key: str | None = None  # placeholder used when None; redacted in logs
    judge_input_max_chars: int = Field(default=4000, ge=1000)
    judge_short_circuit_enabled: bool = True  # skip the judge for trivial greetings/acks
    # Extra exact greeting/ack phrases (case-insensitive) that short-circuit the
    # judge; empty = use the built-in default allowlist.
    judge_short_circuit_allowlist: list[str] = Field(default_factory=list)
    # Judge-internal timeout (seconds). None derives it from
    # routing_timeout_seconds, staying strictly below the outer router budget.
    judge_timeout_seconds: float | None = Field(default=None, gt=0.0)
    # When True, a missing/broken router bundle raises at boot instead of
    # degrading to the default tier. Defaults False: the bundle ships in the
    # wheel, but a source checkout without `git lfs pull` still has only pointer
    # stubs, and a strict default would turn that into a hard boot failure.
    # (Removed legacy v4_* fields are tolerated by extra="ignore" above.)
    require_router_runtime: bool = False
    # Pilot router strategy (strategy="pilot-v1"). Local ONNX+MiniLM router
    # (English-optimized). Settings live in the [agentos_router.pilot] sub-table.
    pilot: PilotConfig = Field(default_factory=PilotConfig)
    # Jev cloud classifier (strategy="jev", experimental). Settings live in the
    # [agentos_router.jev] sub-table.
    jev: JevConfig = Field(default_factory=JevConfig)
    routing_timeout_seconds: float = Field(default=10.0, gt=0.0)
    kv_cache_anti_downgrade_enabled: bool = True
    kv_cache_anti_downgrade_window_seconds: int = 600
    complaint_upgrade_enabled: bool = True
    complaint_upgrade_steps: int = 1
    complaint_upgrade_max_chars: int = 160
    # Translation is scored by the router as ordinary work (English, the only
    # language it was trained on, lands on c1), and non-English input drifts a
    # tier or more in either direction because it is out of distribution.
    # Whether translation deserves more than the cheapest tier is an operator
    # policy, so a deterministic detector (14 languages) caps every detected
    # translation here instead. A complaint upgrade wins over the cap, and the
    # large-context floor runs after it.
    translate_ceiling_enabled: bool = True
    translate_ceiling_tier: str = "c0"
    estimated_output_savings_pct: float = 0.03
    upgrade_to_c3_compaction_enabled: bool = True

    @field_validator("translate_ceiling_tier")
    @classmethod
    def _validate_translate_ceiling_tier(cls, value: str) -> str:
        tier = normalize_text_tier(value)
        if tier is None:
            allowed = ", ".join(repr(t) for t in TEXT_TIERS)
            raise ValueError(
                f"agentos_router.translate_ceiling_tier must be one of {allowed}; got {value!r}"
            )
        return tier

    @field_validator("strategy")
    @classmethod
    def _validate_strategy(cls, value: str) -> str:
        from agentos.router_strategies import (
            LEGACY_STRATEGY_ALIASES,
            is_known_strategy,
            known_strategy_ids,
        )

        normalized = str(value or "").strip()
        # Retired ids (e.g. the removed v4_phase3 engine) map through the
        # shared alias table. Config files are rewritten by the load-time
        # migration before validation; this covers values that bypass it
        # (env override, direct construction) so an old selection lands on
        # the same live strategy instead of hard-failing boot.
        normalized = LEGACY_STRATEGY_ALIASES.get(normalized, normalized)
        if not is_known_strategy(normalized):
            allowed = ", ".join(repr(s) for s in sorted(known_strategy_ids()))
            raise ValueError(f"agentos_router.strategy must be one of {allowed}; got {value!r}")
        return normalized

    @model_validator(mode="before")
    @classmethod
    def _resolve_tier_profile_defaults(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        values = dict(values)
        if (
            "upgrade_to_c3_compaction_enabled" not in values
            and "upgrade_to_t3_compaction_enabled" in values
        ):
            values["upgrade_to_c3_compaction_enabled"] = values["upgrade_to_t3_compaction_enabled"]
        if "default_tier" in values:
            values["default_tier"] = normalize_text_tier(values.get("default_tier")) or values.get(
                "default_tier"
            )
        if isinstance(values.get("tiers"), dict):
            values["tiers"] = normalize_tier_mapping(values["tiers"])
        profile = values.get("tier_profile")
        if profile is None:
            return values
        if (
            "tiers" in values
            and values["tiers"] is not None
            and not isinstance(values["tiers"], dict)
        ):
            raise ValueError(
                "agentos_router.tiers must be a mapping when agentos_router.tier_profile is set"
            )
        normalized = str(profile).strip().lower()
        defaults = _router_tier_profile_defaults(normalized)
        merged = _merge_tier_dicts(defaults, values.get("tiers"))
        next_values = dict(values)
        next_values["tier_profile"] = normalized
        next_values["tiers"] = merged
        return next_values


# ``from __future__ import annotations`` turns the ``pilot: PilotConfig`` field
# into a string annotation. Resolving it lazily only happens when the whole tree
# is built via GatewayConfig; a standalone ``AgentOSRouterConfig(...)`` (used by
# tests and mutations) would otherwise raise "not fully defined". Rebuild now so
# the nested PilotConfig is bound at import time.
AgentOSRouterConfig.model_rebuild()


class ProviderRouterProfileConfig(BaseModel):
    """The slice of router settings that belongs to one provider.

    Deliberately NOT the whole :class:`AgentOSRouterConfig`. Most of that model
    is install-wide behaviour — ``strategy``, ``rollout_phase``,
    ``auto_thinking``, ``default_tier``, the Pilot thresholds, the judge
    short-circuit tuning — and snapshotting it per provider means retuning any
    of it while another provider is active is silently reverted on the next
    switch. Only what a provider genuinely owns is stored here.

    ``tiers`` stays empty whenever the tier table is machine-written (the
    shipped profile defaults, or a local pin). Those are re-derived on restore,
    so a release that bumps the shipped model ids still reaches installs that
    have switched providers — mirroring the elision
    :meth:`GatewayConfig.to_toml_dict` already applies to the live router. Only
    operator-authored tiers are stored verbatim.
    """

    enabled: bool = True
    tier_profile: str | None = None
    tiers: dict[str, Any] = Field(default_factory=dict)
    # Judge target only. judge_api_key is a secret and is never snapshotted.
    judge_model: str | None = None
    judge_provider: str | None = None
    judge_base_url: str | None = None


class ProviderProfileConfig(BaseModel):
    """Restorable non-secret LLM and router settings for one provider.

    Literal API credentials deliberately remain outside this snapshot. An
    ``api_key_env`` reference is safe to preserve; direct API keys continue to
    use the active provider configuration and existing secret-handling paths.

    Every field is defaulted on purpose: this is machine-written state living in
    a file operators hand-edit, so a half-written profile must cost a lost
    preference, never a gateway that refuses to start.
    """

    model: str = ""
    api_key_env: str = ""
    base_url: str = ""
    proxy: str = ""
    max_tokens: int = 0
    thinking: str | None = None
    provider_routing: dict[str, str] = Field(default_factory=dict)
    router: ProviderRouterProfileConfig = Field(default_factory=ProviderRouterProfileConfig)


class AgentTokenSavingConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_AGENT_TOKEN_SAVING_")

    # Tokenjuice projection is the default tool-result path.
    tool_result_projection_max_inline_chars: int = Field(default=60_000, ge=1000)
    tool_result_store_max_bytes: int = Field(default=8 * 1024 * 1024, ge=0)
    tool_result_store_disk_budget_bytes: int = Field(default=256 * 1024 * 1024, ge=0)
    tool_result_store_retention_seconds: int = Field(default=7 * 24 * 60 * 60, ge=0)


class CompactionLlmConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_COMPACTION_")

    model: str | None = None  # None = use session model
    timeout_seconds: float = 90.0
    enabled: bool = True
    # When a turn ends, its tool results and tool-call argument fields longer
    # than this are shortened to head/tail + the tool-result-store handle for
    # every later turn (once; earlier turns are never rewritten again).
    # 0 = 2% of the model's context window in chars, clamped to 4k-12k.
    history_tool_result_max_chars: int = Field(default=0, ge=0)
    # Bound on the in-turn compaction summary call (auxiliary model, task
    # ``compaction``). On timeout a deterministic digest is used instead.
    summary_timeout_seconds: float = Field(default=45.0, gt=0.0, le=600.0)
    # Proactive background compaction: after a turn ends, when the session's
    # history is at least ``proactive_ratio`` x the compaction trigger, compact
    # it between turns so the next turn does not wait for the summarizer.
    # ``false`` leaves compaction to the in-turn preflight only.
    proactive: bool = True
    proactive_ratio: float = Field(default=0.70, gt=0.0, le=1.0)
    # Seconds the session must stay idle after a turn before the proactive job
    # calls the summarizer; a turn that starts first cancels it for free. A job
    # cancelled mid-summary doubles the wait for that session (up to 300 s)
    # until one completes. 0 starts at once.
    proactive_idle_seconds: float = Field(default=20.0, ge=0.0, le=300.0)
    # Scale the compaction trigger's request-size estimate by the observed
    # provider_input_tokens / estimate ratio per (provider, model).
    # ``false`` uses the raw chars/4 estimate.
    estimate_calibration: bool = True


class AuxiliaryTaskConfig(BaseModel):
    """Per-task override for a side-task LLM call."""

    provider: str = ""
    model: str = ""


class CliProviderConfig(BaseModel):
    """Settings of one subscription CLI provider (``claude_cli`` / ``codex_cli``)."""

    # Binary to run. Empty: the CLI's usual name (``claude`` / ``codex``) on PATH.
    command: str = ""
    # Extra arguments appended to the command line AgentOS builds.
    extra_args: list[str] = Field(default_factory=list)
    # Seconds without any CLI output, while no tool call is waiting, before
    # the turn fails: for a new native session and for a resumed one.
    fresh_timeout_s: float = Field(default=600.0, ge=1.0)
    resume_timeout_s: float = Field(default=600.0, ge=1.0)
    # Seconds the CLI may wait on a tool call the engine never answers (a
    # cancelled turn) before its process is stopped.
    tool_wait_timeout_s: float = Field(default=1800.0, ge=1.0)
    # Pass ANTHROPIC_API_KEY / OPENAI_API_KEY (and the vendor base-URL
    # variables) through to the CLI. Off: the CLI uses its subscription login.
    allow_api_key_env: bool = False
    # Characters of earlier conversation given to a new native session when
    # the previous one cannot be resumed. 0 sends only the new message.
    reseed_max_chars: int = Field(default=12_000, ge=0)


class CliProvidersConfig(BaseSettings):
    """The ``claude_cli`` and ``codex_cli`` providers.

    They run turns on a vendor CLI the user installed and logged in, so there
    is no API key or base URL here: ``[llm] provider = "claude_cli"`` selects
    one, and this section only tunes how its process is run.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_CLI_PROVIDERS_",
        env_nested_delimiter="__",
    )

    claude_cli: CliProviderConfig = Field(default_factory=CliProviderConfig)
    codex_cli: CliProviderConfig = Field(default_factory=CliProviderConfig)


class AuxiliaryConfig(BaseSettings):
    """Model used for work AgentOS initiates itself, not for the agent's turn.

    Document analysis and image description run here today. Empty values fall
    back to the configured ``[llm]`` section, so an install that never sets
    this keeps working exactly as before.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_AUXILIARY_",
        env_nested_delimiter="__",
    )

    provider: str = ""
    model: str = ""
    timeout_seconds: float = 120.0
    tasks: dict[str, AuxiliaryTaskConfig] = Field(default_factory=dict)


class SessionsConfig(BaseSettings):
    """Behaviour of chat sessions that is not a turn-loop concern."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_SESSIONS_",
        env_nested_delimiter="__",
    )

    #: Name a new session from its first message using the auxiliary model
    #: (task ``session_title``; override the model with
    #: ``[auxiliary.tasks.session_title]`` or ``AGENTOS_SESSION_TITLE_MODEL``).
    auto_title: bool = True
    auto_title_timeout_seconds: float = Field(default=30.0, gt=0)
    #: Offer a suggested next prompt as ghost text once a turn finishes
    #: (``chat.suggestNext``; task ``suggest_next``, override the model with
    #: ``[auxiliary.tasks.suggest_next]`` or ``AGENTOS_SUGGEST_NEXT_MODEL``).
    suggest_next: bool = True
    suggest_next_timeout_seconds: float = Field(default=15.0, gt=0)


class GoalsConfig(BaseSettings):
    """Session goals (``/goal``): the agent keeps working until a judge says done."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_GOALS_",
        env_nested_delimiter="__",
    )

    enabled: bool = True
    #: Turn cap for a goal that does not pass ``--max-turns``.
    default_max_turns: int = Field(default=20, ge=1, le=100)
    #: Keep goals active across a gateway restart. Off: they come back paused
    #: and need ``/goal resume``. Either way nothing is queued at boot.
    resume_after_restart: bool = False
    #: Per judge call (task ``goal_judge``; override the model with
    #: ``[auxiliary.tasks.goal_judge]`` or ``AGENTOS_GOAL_JUDGE_MODEL``).
    judge_timeout_seconds: float = Field(default=45.0, gt=0)


class CheckpointsConfig(BaseSettings):
    """File checkpoints: shadow-git snapshots taken before file-changing tool calls."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_CHECKPOINTS_",
        env_nested_delimiter="__",
    )

    enabled: bool = True
    #: A workspace with more files (after ``.gitignore`` and the built-in
    #: dependency/build excludes) than this is not checkpointed.
    max_files: int = Field(default=20_000, ge=1)
    #: Same, for the combined size of the files that would be snapshotted.
    max_total_mb: int = Field(default=512, ge=1)
    #: A single file larger than this is left out of snapshots.
    max_file_mb: int = Field(default=10, ge=1)
    retention_days: float = Field(default=14.0, gt=0)
    max_per_workspace: int = Field(default=100, ge=1)
    #: Wall-clock budget for one snapshot; past it the call runs unprotected.
    timeout_seconds: float = Field(default=20.0, gt=0)

    def policy(self) -> CheckpointPolicy:
        return CheckpointPolicy(
            enabled=self.enabled,
            max_files=self.max_files,
            max_total_bytes=self.max_total_mb * 1024 * 1024,
            max_file_bytes=self.max_file_mb * 1024 * 1024,
            retention_days=self.retention_days,
            max_per_workspace=self.max_per_workspace,
            timeout_seconds=self.timeout_seconds,
        )


class MCPToolFilterConfig(BaseModel):
    """Which of a server's tools get registered, by ``fnmatch`` glob on the server's name.

    An empty ``include`` admits every tool; ``exclude`` wins over ``include``.
    """

    model_config = ConfigDict(extra="forbid")

    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)


class MCPServerEntry(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_MCP_SERVER_")

    name: str = ""
    # A disabled server keeps its definition but is never connected.
    enabled: bool = True
    transport: Literal["stdio", "sse", "streamable_http"] = "stdio"
    command: str | None = None  # for stdio
    args: list[str] = Field(default_factory=list)  # for stdio
    cwd: str | None = None  # for stdio; the gateway's own when unset
    url: str | None = None  # for HTTP transports
    env: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    oauth: bool = False
    tool_timeout_seconds: float = 30.0
    # Overrides ``mcp.connect_timeout_seconds`` for this server.
    connect_timeout_seconds: float | None = Field(default=None, gt=0)
    tool_filter: MCPToolFilterConfig = Field(default_factory=MCPToolFilterConfig)
    # Keep this server's tool schemas out of requests until ``tool_search``
    # loads them. "auto" defers past the ``[mcp]`` thresholds below.
    defer_loading: Literal["auto"] | bool = "auto"


class MCPConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_MCP_")

    enabled: bool = False
    servers: list[MCPServerEntry] = Field(default_factory=list)
    connect_timeout_seconds: float = 5.0
    # ``defer_loading = "auto"``: a server's tools are deferred when it exposes
    # more than ``defer_tool_threshold`` of them, or when all connected MCP
    # servers together expose more than ``defer_total_tool_threshold``.
    defer_tool_threshold: int = Field(default=8, ge=0)
    defer_total_tool_threshold: int = Field(default=20, ge=0)
    # Budget for the server-authored text (``instructions``) the system
    # prompt's "Connected MCP Servers" section quotes, across all servers.
    # 0 leaves the instructions out and keeps the server list.
    instructions_max_chars: int = Field(default=2000, ge=0)


class HeartbeatConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_HEARTBEAT_",
        extra="ignore",
        populate_by_name=True,
    )

    enabled: bool = False
    interval_ms: int = Field(
        default=60000,
        ge=1,
        validation_alias=AliasChoices("interval_ms", "intervalMs"),
    )
    target: str = "last"
    to: str = ""
    account_id: str = Field(default="", validation_alias=AliasChoices("account_id", "accountId"))
    thread_id: str = Field(default="", validation_alias=AliasChoices("thread_id", "threadId"))
    prompt: str | None = "Reply HEARTBEAT_OK."
    ack_max_chars: int = Field(
        default=500,
        ge=0,
        validation_alias=AliasChoices("ack_max_chars", "ackMaxChars"),
    )
    light_context: bool = Field(
        default=False,
        validation_alias=AliasChoices("light_context", "lightContext"),
    )
    # Path to HEARTBEAT.md for live-reload of cadence + Loop overrides.
    # ``None`` resolves to ``<workspace_dir>/HEARTBEAT.md``
    # at boot. When the file is absent the loop falls back to the bootstrap
    # values above; a malformed frontmatter is fail-open (defaults).
    config_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices("config_path", "configPath"),
    )

    @field_validator("target")
    @classmethod
    def _validate_target(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("target must be a non-empty string")
        return value.strip()


class ImageGenerationOpenAIProviderConfig(BaseModel):
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    api_key_env: str = "OPENAI_API_KEY"


class ImageGenerationOpenRouterProviderConfig(BaseModel):
    base_url: str = "https://openrouter.ai/api/v1"
    api_key: str = ""
    api_key_env: str = "OPENROUTER_API_KEY"


class ImageGenerationSurplusProviderConfig(BaseModel):
    """Surplus Intelligence images (used by Image Flows, not by ``image_generate``)."""

    base_url: str = "https://api.surplusintelligence.ai/v1"
    api_key: str = ""
    api_key_env: str = "SURPLUS_API_KEY"


class ImageGenerationProvidersConfig(BaseModel):
    openai: ImageGenerationOpenAIProviderConfig = Field(
        default_factory=ImageGenerationOpenAIProviderConfig
    )
    openrouter: ImageGenerationOpenRouterProviderConfig = Field(
        default_factory=ImageGenerationOpenRouterProviderConfig
    )
    surplus: ImageGenerationSurplusProviderConfig = Field(
        default_factory=ImageGenerationSurplusProviderConfig
    )


class ImageGenerationConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_IMAGE_GENERATION_",
        env_nested_delimiter="__",
    )

    enabled: bool = False
    primary: str = "openai/gpt-image-1"
    fallbacks: list[str] = Field(default_factory=list)
    size: str = "1024x1024"
    timeout_seconds: float = 180.0
    output_format: Literal["png", "jpeg", "webp"] = "png"
    providers: ImageGenerationProvidersConfig = Field(
        default_factory=ImageGenerationProvidersConfig
    )


class FlowsConfig(BaseSettings):
    """Image Flows: the node-graph image engine (``[flows]``).

    Provider keys and base URLs are not repeated here: flows reuse
    ``[image_generation.providers.*]``. ``[image_generation].enabled`` gates
    only the ``image_generate`` agent tool, not flows.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_FLOWS_",
        env_nested_delimiter="__",
    )

    enabled: bool = True
    #: Runs executing at once; further runs wait in a FIFO queue.
    max_concurrent_runs: int = Field(default=1, ge=1, le=8)
    #: An agent's ``flow_run`` above this estimate (or with an unknown one) needs approval.
    agent_cost_limit_usd: float = Field(default=0.50, ge=0)
    #: Size of the node cache (LRU by bytes).
    cache_max_mb: int = Field(default=500, ge=0)


class AudioElevenLabsProviderConfig(BaseModel):
    base_url: str = "https://api.elevenlabs.io"
    api_key: str = ""
    api_key_env: str = "ELEVENLABS_API_KEY"
    speech_to_text_model: str = "scribe_v2"
    voice_conversion_model: str = "eleven_multilingual_sts_v2"
    music_model: str = "music_v1"
    music_output_format: str = "mp3_44100_128"


class AudioProvidersConfig(BaseModel):
    elevenlabs: AudioElevenLabsProviderConfig = Field(default_factory=AudioElevenLabsProviderConfig)


class AudioTTSConfig(BaseModel):
    model: str = "eleven_multilingual_v2"
    voice: str = "21m00Tcm4TlvDq8ikWAM"
    language_code: str = ""
    output_format: str = "mp3_44100_128"
    timeout_seconds: float = 120.0
    stability: float | None = None
    similarity_boost: float | None = None
    style: float | None = None
    use_speaker_boost: bool | None = None
    speed: float = 1.0


class AudioConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_AUDIO_",
        env_nested_delimiter="__",
    )

    enabled: bool = False
    tts: AudioTTSConfig = Field(default_factory=AudioTTSConfig)
    providers: AudioProvidersConfig = Field(default_factory=AudioProvidersConfig)


class XSearchConfig(BaseSettings):
    """xAI-backed X (Twitter) search.

    ``enabled`` only says the operator wants the tool; it still needs an xAI
    credential before the model is shown its schema. ``timeout_seconds`` bounds
    one attempt and ``total_timeout_seconds`` bounds the whole call including
    retries — the tool declares a static execution ceiling above the latter so
    the engine's own tool timeout never cuts a live attempt.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_X_SEARCH_",
        env_nested_delimiter="__",
    )

    enabled: bool = True
    model: str = "grok-4.5"
    base_url: str = "https://api.x.ai/v1"
    api_key: str = ""
    api_key_env: str = "XAI_API_KEY"
    reasoning_effort: Literal["", "low", "medium", "high", "xhigh"] = ""
    timeout_seconds: float = Field(default=180.0, ge=30.0, le=300.0)
    total_timeout_seconds: float = Field(default=300.0, ge=30.0, le=600.0)
    retries: int = Field(default=2, ge=0, le=5)


class BrowserConfig(BaseSettings):
    """Browser automation via the ``agent-browser`` CLI engine.

    The tool stays hidden from the model until the ``agent-browser`` binary
    resolves (``enabled`` only says the operator wants it). Managed headless is
    the default; ``cdp_port`` opts into attaching to the operator's own Chrome
    (localhost only — a URL is never accepted). Attach mode additionally requires
    ``attach_confirmed = true`` because it can drive signed-in sessions.
    See docs/features/browser.md.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_BROWSER_",
        env_nested_delimiter="__",
    )

    enabled: bool = True
    headless: bool = True
    binary_path: str = ""
    #: 0 = managed mode. >0 = attach to a Chrome started with
    #: --remote-debugging-port=<port>. Localhost only; URLs are not accepted.
    cdp_port: int = Field(default=0, ge=0, le=65535)
    attach_confirmed: bool = False
    #: Mark the tab the agent is working in (title prefix and a frame), in a
    #: browser the operator can see: attach mode, or ``headless = false``.
    tab_indicator: bool = True
    allowed_domains: list[str] = Field(default_factory=list)
    persist_profile: bool = False
    session_ttl_minutes: int = Field(default=15, ge=1, le=1440)
    max_sessions: int = Field(default=3, ge=1, le=20)
    snapshot_max_chars: int = Field(default=24000, ge=1000, le=500000)
    dialog_policy: Literal["must_respond", "auto_dismiss", "auto_accept"] = "must_respond"
    dialog_timeout_s: float = Field(default=300.0, ge=1.0, le=3600.0)
    restrict_evaluate: bool = False
    allow_unsafe_evaluate: bool = False


# ---------------------------------------------------------------------------
# Channel config (BaseModel — no env-var binding, validated at TOML load)
# Names use *Entry suffix to avoid shadowing adapter-level *ChannelConfig.
# ---------------------------------------------------------------------------


class ConfiguredChannelEntry(BaseModel):
    """Common fields shared by gateway-managed channel entries."""

    name: str
    type: str
    enabled: bool = True
    agent_id: str = "main"
    debounce_window_s: float = 0.0
    status_reactions_enabled: bool = False
    #: Platform user ids that may approve or deny a setup proposal from this
    #: channel, in a direct message. Empty (the default) turns channel approval
    #: off for the entry. Operator-only: an agent's config write cannot change it
    #: (``config_roots.OPERATOR_ONLY_ENTRY_FIELDS``).
    setup_approvers: list[str] = Field(default_factory=list)

    @field_validator("debounce_window_s")
    @classmethod
    def _validate_debounce_window(cls, value: float) -> float:
        if value != 0.0 and not 0.1 <= value <= 30.0:
            raise ValueError("debounce_window_s must be 0 or in [0.1, 30.0]")
        return value

    @field_validator("setup_approvers", mode="before")
    @classmethod
    def _normalize_setup_approvers(cls, value: Any, info: ValidationInfo) -> list[str]:
        values = value.split(",") if isinstance(value, str) else (value or [])
        # An email address is case-insensitive and Slack ids are upper-case; the other
        # platform ids are digits and compared exactly.
        kind = info.data.get("type")
        normalized = (str(item).strip() for item in values)
        folded = (
            item.lower() if kind == "email" else item.upper() if kind == "slack" else item
            for item in normalized
            if item
        )
        return list(dict.fromkeys(folded))


class SenderAdmissionEntry(ConfiguredChannelEntry):
    """Channel entry whose inbound senders must be admitted by the operator.

    ``allowed_user_ids`` lists platform user ids that are always admitted;
    ``pairing_enabled`` turns on the Telegram-style pairing flow (an unknown DM
    sender gets a one-time code the operator approves with ``agentos channels
    pairing approve``). With neither set the channel fails closed and refuses
    every inbound message, slash command and approval button; ``agentos
    doctor`` reports it as ``channel.<name>.admission_closed``.
    """

    allowed_user_ids: list[str] = Field(default_factory=list)
    pairing_enabled: bool = False

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _normalize_allowed_user_ids(cls, value: Any) -> list[str]:
        from agentos.channel_pairing import normalize_user_ids

        return normalize_user_ids(value)


class SlackChannelEntry(SenderAdmissionEntry):
    """Gateway config entry for a Slack channel."""

    type: Literal["slack"] = "slack"
    token: str
    slack_channel_id: str = ""
    signing_secret: str | None = None
    # Empty selects /slack/events for one webhook account, otherwise an account-named path.
    webhook_path: str = ""
    reply_in_thread: bool = False
    # ``socket`` uses Slack Socket Mode (an outbound websocket long-connection)
    # and needs no public Request URL; ``webhook`` keeps the Events API
    # webhook. Socket Mode additionally requires ``app_token``.
    connection_mode: Literal["webhook", "socket"] = "webhook"
    app_token: str = ""
    # Optional App Manifest API sync. ``manifest_token`` is a short-lived Slack
    # app configuration access token, not the Socket Mode ``app_token``.
    app_id: str = ""
    manifest_token: str = ""
    command_request_url: str = ""

    @model_validator(mode="after")
    def _validate_socket_app_token(self) -> SlackChannelEntry:
        if self.connection_mode == "socket" and not self.app_token.strip():
            raise ValueError("slack socket channels require app_token")
        return self


class DiscordChannelEntry(SenderAdmissionEntry):
    """Gateway config entry for a Discord channel."""

    type: Literal["discord"] = "discord"
    token: str
    application_id: str = ""
    default_channel_id: str = ""
    gateway_url: str = "wss://gateway.discord.gg/?v=10&encoding=json"
    # GUILDS | GUILD_MESSAGES | GUILD_MESSAGE_REACTIONS | DIRECT_MESSAGES |
    # MESSAGE_CONTENT, the same as the adapter's ``GATEWAY_INTENTS``. Without
    # DIRECT_MESSAGES Discord never delivers DMs, so pairing cannot start.
    intents: int = 38401
    stream_replies: bool = False


class MSTeamsChannelEntry(SenderAdmissionEntry):
    """Gateway config entry for an MS Teams channel."""

    type: Literal["msteams"] = "msteams"
    app_id: str
    app_password: str
    webhook_path: str = "/msteams/messages"


class EmailChannelEntry(ConfiguredChannelEntry):
    """Gateway config entry for an IMAP/SMTP email channel."""

    type: Literal["email"] = "email"
    imap_host: str
    imap_port: int = Field(default=993, ge=1, le=65535)
    imap_ssl: bool = True
    imap_username: str
    imap_password: str = ""
    imap_folder: str = "INBOX"
    smtp_host: str
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_ssl: bool = False
    smtp_starttls: bool = True
    smtp_username: str = ""
    smtp_password: str = ""
    from_address: str
    from_name: str = ""
    allowed_senders: list[str] = Field(default_factory=list)
    poll_interval_s: float = Field(default=30.0, ge=1.0, le=3600.0)
    max_messages_per_poll: int = Field(default=10, ge=1, le=200)
    max_message_bytes: int = Field(default=25 * 1024 * 1024, ge=1024)
    mark_seen: bool = True
    connect_timeout_s: float = Field(default=30.0, ge=1.0, le=300.0)

    @field_validator("allowed_senders", mode="before")
    @classmethod
    def _normalize_allowed_senders(cls, value: Any) -> list[str]:
        values = value.split(",") if isinstance(value, str) else (value or [])
        normalized = (str(item).strip().lower() for item in values)
        return list(dict.fromkeys(item for item in normalized if item))

    @model_validator(mode="after")
    def _validate_email_entry(self) -> EmailChannelEntry:
        # Fail closed: an inbox with no allowlist would let any stranger who
        # can send mail drive the agent.
        if not self.allowed_senders:
            raise ValueError("email channels require at least one allowed_senders entry")
        if "@" not in self.from_address:
            raise ValueError("email from_address must be a full address")
        return self


class TelegramChannelEntry(ConfiguredChannelEntry):
    """Gateway config entry for a Telegram Bot API channel."""

    type: Literal["telegram"] = "telegram"
    token: str
    default_chat_id: str = ""
    api_base: str = "https://api.telegram.org"
    transport_name: Literal["polling", "webhook"] = "polling"
    webhook_path: str = "/telegram/events"
    webhook_url: str = ""
    webhook_secret_token: str = ""
    drop_pending_updates: bool = False
    poll_timeout_s: int = 30
    poll_limit: int = 100
    poll_idle_sleep_s: float = 0.1
    groups_enabled: bool = False
    group_chat_ids: list[str] = Field(default_factory=list)
    group_mention_required: bool = True
    transcribe_voice: bool = False
    max_voice_duration_s: int = Field(default=120, gt=0)
    stream_replies: bool = False

    @field_validator("group_chat_ids", mode="before")
    @classmethod
    def _normalize_group_chat_ids(cls, value: Any) -> list[str]:
        values = value.split(",") if isinstance(value, str) else (value or [])
        normalized = (str(item).strip() for item in values)
        return list(dict.fromkeys(item for item in normalized if item))

    @model_validator(mode="after")
    def _validate_webhook_auth(self) -> TelegramChannelEntry:
        if self.groups_enabled and not self.group_chat_ids:
            raise ValueError("telegram groups_enabled requires at least one group_chat_id")
        if self.transport_name == "webhook":
            if not self.webhook_url:
                raise ValueError("webhook_url is required for telegram webhook mode")
            if not self.webhook_secret_token:
                raise ValueError("webhook_secret_token is required for telegram webhook mode")
        return self


ChannelConfigEntry = ConfiguredChannelEntry


class ChannelsConfig(BaseModel):
    """Container for all channel entries."""

    channels: list[SerializeAsAny[ChannelConfigEntry]] = Field(default_factory=list)

    @field_validator("channels", mode="before")
    @classmethod
    def _resolve_channel_entries(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, tuple):
            value = list(value)
        if not isinstance(value, list):
            return value

        from agentos.channels.registry import parse_channel_entry

        return [parse_channel_entry(item) for item in value]


class AgentSubagentDefaults(BaseModel):
    """Per-agent subagent governance defaults.

    All fields are optional. ``None`` means "unset"; downstream code falls
    back to ``GatewayConfig.agents_defaults.subagents`` and then to "preserve
    current behavior". Only ``cascade_on_parent_kill`` has a non-None default
    because killing children is the safer behavior when in doubt.
    """

    model: str | None = None
    """Default LLM model for subagents spawned under this agent. ``None`` →
    fall back to caller's model (current behavior)."""

    max_children_per_session: int | None = None
    """Max active children one parent session can hold. ``None`` → no
    enforcement (current behavior)."""

    allow_agents: list[str] | None = None
    """Cross-agent spawn allowlist. ``None`` = unset (current behavior); ``[]``
    = self only; ``["*"]`` = any. Other values are exact agent_id matches."""

    cascade_on_parent_kill: bool = True
    """When ``True``, killing a parent session also cancels its descendants."""

    max_concurrent_children: int | None = Field(default=None, ge=1)
    """How many children of one parent session run at the same time. More
    spawns wait, in spawn order, instead of being rejected. ``None`` → the
    gateway-level ``subagents.max_concurrent_children``."""

    delegation_mode: Literal["prefer", "suggest", "off"] | None = None
    """System-prompt guidance on handing work to the agents ``allow_agents``
    names: ``prefer`` tells the agent to delegate suitable work, ``suggest`` to
    consider it, ``off`` switches a global default off. Prompt text only: it
    never changes which tools or agents the agent may use. ``None`` → no
    guidance (current behavior)."""


class AgentEntryConfig(BaseModel):
    """Gateway config entry for a durable, user-managed agent."""

    id: str
    name: str | None = None
    description: str | None = None
    model: str | None = None
    provider: str | None = None
    workspace: str | None = None
    agent_dir: str | None = None
    tools: dict[str, Any] | list[str] | str | None = None
    enabled: bool = True
    system_prompt: str | None = None
    subagents: AgentSubagentDefaults | None = None
    skills: list[str] | None = None
    """Skills this agent is offered, by name. ``None`` = every installed skill
    (current behavior); ``[]`` = none. Applies to the injected skills section
    and to ``skill_list`` / ``skill_view`` for this agent only."""
    created_via: Literal["operator", "template", "agent_proposal"] | None = None
    """How the entry came to be: typed by the operator, written by a bundled
    template, or applied from an agent's setup proposal the operator approved.
    ``None`` for entries that predate the field."""
    created_by: str | None = None
    """Name of the template that wrote the entry (``team``, or the role name), or
    for ``agent_proposal`` the id of the agent that filed the approved proposal."""

    @field_validator("provider")
    @classmethod
    def _provider_id(cls, value: str | None) -> str | None:
        from agentos.provider.registry import get_provider_spec

        provider = (value or "").strip().lower()
        if not provider:
            return None
        if not get_provider_spec(provider).runtime_supported:
            raise ValueError(f"Unsupported agent provider: {provider}")
        return provider

    @model_validator(mode="after")
    def _check_provider_model(self) -> AgentEntryConfig:
        if self.provider:
            from agentos.cli_provider_models import cli_model_for
            from agentos.provider.registry import is_cli_provider

            model = (self.model or "").strip()
            if not model:
                raise ValueError("An agent with a provider requires a model")
            if is_cli_provider(self.provider) and not cli_model_for(self.provider, model):
                raise ValueError(f"Model {model!r} cannot run on {self.provider}")
            self.model = model
        return self

    @model_validator(mode="after")
    def _template_entries_name_their_template(self) -> AgentEntryConfig:
        if self.created_via == "template" and not (self.created_by or "").strip():
            raise ValueError("created_by is required when created_via is 'template'")
        return self

    @field_validator("id")
    @classmethod
    def _normalize_id(cls, value: str) -> str:
        raw = str(value or "").strip()
        if not raw:
            raise ValueError("agent id must be non-empty")
        from agentos.session.keys import normalize_agent_id

        return normalize_agent_id(raw)

    @field_validator("skills")
    @classmethod
    def _normalize_skills(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        names: list[str] = []
        for item in value:
            name = str(item or "").strip()
            if name and name not in names:
                names.append(name)
        return names


SessionVisibility = Literal["all", "agent", "tree", "self"]
SessionControl = Literal["tree", "pairs", "none"]


class SessionAccessConfig(BaseModel):
    """Which sessions an agent's session tools may reach (``[session_access]``).

    Read by ``sessions_send``, ``sessions_list`` and ``sessions_history`` for
    agent, channel, cron and subagent callers; the operator's CLI and web
    console are exempt. A requester's own session and the sessions it spawned
    stay reachable under ``tree``, ``agent`` and ``all``. The defaults
    reproduce the behavior from before this section existed.
    """

    visibility: SessionVisibility = "all"
    """``all``: any session; ``agent``: sessions of the caller's agent;
    ``tree``: the caller's session and its descendants; ``self``: the
    caller's session only (a child's cut-off answer can still be paged)."""

    agent_to_agent: bool = True
    """``False`` refuses every cross-agent spawn, send and read outside the
    caller's own tree."""

    allow_pairs: list[list[str]] = Field(default_factory=list)
    """``[from, to]`` agent pairs allowed to reach each other, ``*`` matches
    any agent. Empty = every pair (when ``agent_to_agent`` is on). Checked
    together with ``subagents.allow_agents``: both must allow."""

    max_exchange_hops: int = Field(default=8, ge=1, le=64)
    """How deep an exchange between sessions may go. A message a session sends
    from a turn another session's message started is one hop deeper than that
    message; a send past this depth is refused. Applies to every caller of
    ``sessions_send``, the console included."""

    max_exchange_messages: int = Field(default=32, ge=1, le=1000)
    """How many messages one exchange may hold in all (every ``sessions_send``
    made in it, to any session). Stops a fan-out the depth limit does not."""

    control: SessionControl = "tree"
    """Which sessions an agent may drive: steer a running turn
    (``sessions_send(mode="steer")``, ``subagents steer``), stop it for a
    message of its own (``mode="preempt"``) or just stop it
    (``sessions_cancel``). ``tree``: the sessions it spawned; ``pairs``: those
    and the agents ``control_pairs`` names; ``none``: none. Asked on top of
    being allowed to send. The operator's own turn is never driven by a
    session, whatever this says."""

    control_pairs: list[list[str]] = Field(default_factory=list)
    """``[from, to]`` agent pairs for ``control = "pairs"``: sessions of agent
    ``from`` may drive sessions of agent ``to``. ``*`` matches any agent. One
    way: ``[a, b]`` does not let ``b`` drive ``a``."""

    @field_validator("allow_pairs", "control_pairs")
    @classmethod
    def _normalize_pairs(cls, value: list[list[str]], info: ValidationInfo) -> list[list[str]]:
        from agentos.session.keys import normalize_agent_id

        pairs: list[list[str]] = []
        for pair in value:
            if len(pair) != 2:
                raise ValueError(f"each {info.field_name} entry must be [from_agent, to_agent]")
            normalized = [
                "*" if str(item).strip() == "*" else normalize_agent_id(str(item)) for item in pair
            ]
            if normalized not in pairs:
                pairs.append(normalized)
        return pairs


class AgentDefaults(BaseModel):
    """Global fallback defaults applied when an agent does not override."""

    subagents: AgentSubagentDefaults | None = None


def _optional_match_value(value: Any) -> str | None:
    """Blank or ``"*"`` means "any"; numbers (a Telegram chat id) become text."""
    if value is None:
        return None
    text = str(value).strip()
    return None if text in {"", "*"} else text


class BindingMatch(BaseModel):
    """What an inbound channel message must carry for a binding to apply.

    Every field that is set must match; an unset field matches anything.
    ``channel`` is the channel entry's ``type``; ``account`` its ``name`` (unset
    = any account of that type). ``peer_id`` is the chat or channel id of a
    group and the sender id of a direct message, and needs ``peer_kind``;
    ``peer_kind`` alone matches every peer of that kind. Slack ``peer_id`` and
    ``team_id`` are stored upper-case.
    """

    channel: str
    account: str | None = None
    peer_kind: Literal["direct", "group"] | None = None
    peer_id: str | None = None
    guild_id: str | None = None
    team_id: str | None = None

    @field_validator("channel", mode="before")
    @classmethod
    def _normalize_channel(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        if not text:
            raise ValueError("binding match.channel must be non-empty")
        return text

    @field_validator("account", "peer_id", "guild_id", "team_id", mode="before")
    @classmethod
    def _normalize_optional(cls, value: Any) -> str | None:
        return _optional_match_value(value)

    @field_validator("peer_kind", mode="before")
    @classmethod
    def _normalize_peer_kind(cls, value: Any) -> Any:
        if value is None:
            return None
        text = str(value).strip().lower()
        return text or None

    @model_validator(mode="after")
    def _peer_id_needs_kind(self) -> BindingMatch:
        if self.peer_id is not None and self.peer_kind is None:
            raise ValueError("binding match.peer_id requires match.peer_kind (direct or group)")
        if self.channel == "slack":
            # Slack ids (T…, C…, U…) are upper-case on the wire; ``t012`` would
            # otherwise never match.
            if self.peer_id is not None:
                self.peer_id = self.peer_id.upper()
            if self.team_id is not None:
                self.team_id = self.team_id.upper()
        return self


class AgentBinding(BaseModel):
    """Route inbound channel messages that match ``match`` to ``agent_id``.

    Read once when the gateway starts its channels: a change needs a restart.
    """

    agent_id: str
    match: BindingMatch
    comment: str | None = None

    @field_validator("agent_id")
    @classmethod
    def _normalize_agent_id(cls, value: str) -> str:
        raw = str(value or "").strip()
        if not raw:
            raise ValueError("binding agent_id must be non-empty")
        from agentos.session.keys import normalize_agent_id

        return normalize_agent_id(raw)


class SubagentsGatewayConfig(BaseModel):
    """Gateway-level subagent governance knobs."""

    enforce_disabled_agents: bool = False
    """When True, ``sessions_spawn`` rejects requests targeting an agent whose
    ``enabled=False``. Default off so existing deployments are unaffected."""

    subagent_reserved_slots: int = Field(default=2, ge=0)
    """Number of slots in ``task_runtime.max_concurrency`` child runs never
    take (clamped to ``max_concurrency - 1``), so a user's own turn does not
    wait behind subagent or harness children."""

    max_concurrent_children: int = Field(default=2, ge=0)
    """Default per-parent lane: at most this many children of one parent
    session run at once; further spawns wait in spawn order. ``0`` = no
    per-parent limit (children are still bounded by ``task_runtime``'s
    ``max_concurrency`` and ``max_nested_concurrency``). An agent's
    ``subagents.max_concurrent_children`` wins."""

    prompt_compact: bool = False
    """When enabled, subagent bootstrap prompts keep only AGENTS.md and TOOLS.md."""

    max_retries: int = Field(default=3, ge=0, le=20)
    """Retries of one delegated task: ``sessions_spawn(retry_of=...)`` starts
    the next attempt of a child until the chain has had this many retries,
    then is refused with ``RETRY_LIMIT_REACHED``. ``0`` = no retries."""


class AcpAgentOverride(BaseModel):
    """Per-harness launch override (``[acp.agents.<id>]``)."""

    command: str | None = None
    """Executable; when set, replaces the registry argv (with ``args``)."""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    """Extra environment for this harness only (merged last)."""


AcpPermissionMode = Literal["ask", "auto", "approve-all", "approve-reads", "deny-all"]


class AcpConfig(BaseModel):
    """ACP coding-harness consumer (``[acp]``). AgentOS drives Claude Code,
    Codex, Gemini CLI, Cursor, ... as ACP agents over stdio."""

    enabled: bool = True
    default_agent: str = "claude"
    allowed_agents: list[str] = Field(default_factory=lambda: ["*"])
    """Harness ids ``sessions_spawn(runtime="acp")`` may launch; ``*`` = any."""
    permission_mode: AcpPermissionMode = "ask"
    """``ask`` routes harness permission prompts to the operator approval
    queue; the other values answer them without a human, except ``auto``, which
    still asks about a command that cannot be taken back (the ones a turn's own
    shell asks about in Auto) and answers the rest."""
    agent_permission_modes: dict[str, AcpPermissionMode] = Field(default_factory=dict)
    """Per AgentOS agent id: the ``permission_mode`` of the harnesses that
    agent spawns, in place of ``permission_mode``. Owner-held like it. An agent
    at ``approve-all`` or ``auto`` must spawn with ``worktree = true`` or into an
    ``allowed_cwds`` directory."""
    owner_worktree_mode: AcpPermissionMode | None = None
    """The mode of a harness that works in a managed git worktree
    (``worktree = true``) for a chain you started yourself, at the console or in
    your own direct message, when the agent has no ``agent_permission_modes``
    entry. Owner-held. Unset (the default, never written by a config save) it
    follows that turn's ``permissions.mode``, and so does such a chain's harness
    in an ``allowed_cwds`` directory: ``auto`` under Auto, ``approve-all`` under
    Bypass, ``permission_mode`` under Ask
    (``agentos.acp.policy.derived_worktree_mode``). A value here always wins for
    managed worktrees (``ask`` brings back a prompt per edit and command,
    ``approve-all`` never asks whatever the turn's mode) and puts ``allowed_cwds``
    directories back on ``permission_mode``. The live workspace always uses
    ``permission_mode``."""
    non_interactive_permissions: Literal["fail", "deny"] = "fail"
    """What ``ask`` does when no operator surface can answer (unattended run)."""
    approval_timeout_s: int = Field(default=900, ge=1)
    turn_timeout_s: int = Field(default=0, ge=0)
    """0 = no wall-clock limit on a harness turn."""
    max_concurrent: int = Field(default=8, ge=1, le=64)
    persistent_idle_s: int = Field(default=1800, ge=0)
    """Seconds a ``persistent`` harness process may sit idle before it is
    stopped; the session stays and its next turn reloads the harness
    conversation (``session/load``). Only for a harness that advertises
    ``loadSession``, and never with a turn queued or running, a permission
    prompt open or a child still running. 0 keeps idle processes forever."""
    state_dir: str | None = None
    """Override for ``<state>/acp`` (session records, leases, isolated homes)."""
    isolate_codex_home: bool = True
    """Give the Codex harness its own ``CODEX_HOME`` with a generated trust entry."""
    install_missing_adapters: bool = True
    """Allow ``npx -y`` / ``uvx`` adapter downloads on first use."""
    stream_delivery: Literal["final_only", "live"] = "live"
    """``live`` streams the harness's text into the child session as it
    arrives; ``final_only`` sends it once when the turn ends."""
    allowed_cwds: list[str] = Field(default_factory=list)
    """Directories (and their subtrees) a spawned harness may use as ``cwd``
    besides the agent workspace, e.g. your project checkouts."""
    agents: dict[str, AcpAgentOverride] = Field(default_factory=dict)

    @field_validator("agent_permission_modes")
    @classmethod
    def _normalize_agent_ids(cls, value: dict[str, Any]) -> dict[str, Any]:
        from agentos.session.keys import normalize_agent_id

        return {normalize_agent_id(str(agent)): mode for agent, mode in value.items()}


class ObservabilityConfig(BaseSettings):
    """Observability, Prometheus metrics, OTLP trace export, and log retention configuration."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_OBSERVABILITY_",
        extra="forbid",
    )

    metrics_enabled: bool = True
    metrics_path: str = "/metrics"

    otlp_enabled: bool = False
    otlp_endpoint: str = ""
    otlp_headers: dict[str, str] = Field(default_factory=dict)
    otlp_service_name: str = "agentos"

    # Anonymous activation ping (docs/telemetry.md). Off by default; DO_NOT_TRACK wins.
    activation_ping: bool = False

    log_retention_days: int = Field(default=14, ge=0)
    log_retention_max_total_mb: int = Field(default=500, ge=0)
    log_retention_sweep_interval_s: float = Field(default=3600.0, gt=0)

    @field_validator("metrics_path")
    @classmethod
    def _validate_metrics_path(cls, value: str) -> str:
        path = value.strip()
        if not path:
            return "/metrics"
        if not path.startswith("/"):
            path = "/" + path
        return path


class UpdatesConfig(BaseModel):
    """Update-notice preferences.

    ``notify`` gates the passive, gh-style "a new release is available" line
    the CLI prints (at most once per 24h, on gateway-connected commands only).
    Set to ``false`` to silence it entirely; the CLI also suppresses it on
    non-TTY / CI runs regardless of this flag.
    """

    model_config = ConfigDict(extra="forbid")

    notify: bool = True


class GatewayControlConfig(BaseModel):
    """Who may restart the gateway from a chat surface (``[gateway_control]``).

    ``chat_restart`` gates the ``/restart`` slash command on paired channels
    and the agent's ``gateway`` tool. Control-surface callers (the web UI,
    the desktop app, the CLI) can always restart the gateway: they already
    hold ``updates.apply`` and ``config.patch``, which are strictly more
    powerful. Off by default so a paired chat sender cannot bounce the
    gateway until the operator opts in.
    """

    model_config = ConfigDict(extra="forbid")

    chat_restart: bool = False


class SchedulerConfig(BaseModel):
    """Cron scheduler behaviour that is not per-job (``[scheduler]``).

    ``startup_agent_delay_seconds`` holds back the agent jobs a boot finds
    overdue (missed while the gateway was down or the machine slept), so
    they do not compete with channel start-up for the model budget. Jobs
    that do not run a model turn are caught up at once, as before.
    """

    model_config = ConfigDict(extra="forbid")

    startup_agent_delay_seconds: float = Field(default=120.0, ge=0)


class UsageConfig(BaseModel):
    """Usage history and subscription quota windows (``[usage]``).

    ``retention_days``: how long the per-call usage history (``usage.db``) is
    kept. ``0``, the default, keeps it for good. Budgets have their own ledger
    and are not affected. Read once, at start.

    ``quota_defer_pct``: a scheduled run that would use a Claude Code or Codex
    subscription (an agent on ``claude_cli`` / ``codex_cli``, or a job whose
    harness grant names ``claude`` / ``codex``) waits for the window to reset
    while that harness's latest fresh reading of its 5-hour or weekly window
    is at or over this share used. ``0`` turns deferral off.
    """

    model_config = ConfigDict(extra="forbid")

    quota_defer_pct: int = Field(default=90, ge=0, le=100)
    retention_days: int = Field(default=0, ge=0, le=36_500)


GatewayBindMode = Literal["loopback", "lan", "tailnet", "custom"]
GATEWAY_BIND_MODES: tuple[str, ...] = ("loopback", "lan", "tailnet", "custom")


class GatewayApiKeyConfig(BaseModel):
    """One API key (``[[gateway.http.api_keys]]``): a name to know it by, and its hash.

    ``agentos gateway api-key <name>`` makes a key and prints the entry.
    ``agents`` limits the key to those agent ids; unset allows every agent. An
    id no enabled agent has opens nothing. ``rate_limit_per_minute`` caps the
    completion requests made with the key; unset, only the limits every client
    has apply. ``own_sessions`` keeps the key to the sessions it created itself.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    key_hash: str
    agents: list[str] | None = None
    rate_limit_per_minute: int | None = Field(default=None, ge=1)
    # ``None``, not ``False``: an unset field is left out of a written config, so
    # the release before it still loads the file.
    own_sessions: bool | None = None

    @field_validator("agents")
    @classmethod
    def _validate_agents(cls, value: list[str] | None) -> list[str] | None:
        from agentos.gateway.api_keys import AGENT_ID_RE

        if value is None:
            return None
        if not value:
            raise ValueError("must name at least one agent; leave it out to allow every agent")
        if not all(AGENT_ID_RE.fullmatch(agent) for agent in value):
            raise ValueError(
                "must be agent ids: 1 to 64 lowercase letters, digits, '-' and '_' "
                "(helper, not agentos/helper)"
            )
        # ``default`` is another name for ``main``, as in a request's ``model``.
        return list(dict.fromkeys("main" if agent == "default" else agent for agent in value))

    @field_validator("key_hash")
    @classmethod
    def _validate_key_hash(cls, value: str) -> str:
        from agentos.gateway.api_keys import KEY_HASH_RE

        if not KEY_HASH_RE.fullmatch(value):
            raise ValueError(
                "must be the key's hash, sha256:<64 hex digits>, never the key itself "
                "(agentos gateway api-key <name> prints it)"
            )
        return value


class GatewayHttpConfig(BaseModel):
    """OpenAI-compatible HTTP endpoints (``[gateway.http]``).

    ``chat_completions`` registers ``GET /v1/models`` and ``POST
    /v1/chat/completions`` at startup (off by default; ``gateway.openai_compat``).
    The gateway token then drives every agent through them, and so does each of
    ``api_keys``, which is good for nothing else, unless the key's ``agents``
    names the ones it may use. ``max_body_bytes``
    caps a request body, declared or chunked; ``read_timeout_s`` is how long
    the body may take to arrive (not how long the turn may run);
    ``max_concurrent_completions`` is how many completion requests may be in
    flight at once, gateway-wide, and how many bodies may be uploading at
    once (one more of either is ``429``).
    """

    model_config = ConfigDict(extra="forbid")

    chat_completions: bool = False
    # Unset allows any provider-listed id. An explicit [] disables header overrides.
    model_override_allowlist: list[str] | None = None
    max_body_bytes: int = Field(default=4 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    read_timeout_s: float = Field(default=60.0, gt=0, le=600)
    max_concurrent_completions: int = Field(default=8, ge=1, le=256)
    api_keys: list[GatewayApiKeyConfig] = Field(default_factory=list, max_length=64)

    @field_validator("api_keys", mode="before")
    @classmethod
    def _hide_misplaced_keys(cls, value: Any) -> Any:
        from agentos.gateway.api_keys import hide_misplaced_keys

        return hide_misplaced_keys(value)

    @field_validator("api_keys")
    @classmethod
    def _validate_api_keys(cls, value: list[GatewayApiKeyConfig]) -> list[GatewayApiKeyConfig]:
        if len({entry.name for entry in value}) != len(value):
            raise ValueError("two api_keys have the same name")
        if len({entry.key_hash for entry in value}) != len(value):
            raise ValueError("two api_keys have the same key_hash")
        return value


class GatewayServeConfig(BaseModel):
    """Listener posture and config-file watching (``[gateway]``).

    ``bind`` picks the listener: ``loopback`` (127.0.0.1), ``lan`` (every
    interface, auth required), ``tailnet`` (the Tailscale IPv4 plus
    127.0.0.1, never a wildcard) or ``custom`` (the top-level ``host``).
    Unset keeps the pre-existing behaviour: ``host`` decides, and it defaults
    to loopback. ``--listen``/``--bind`` still win and count as ``custom``.

    ``public_origin`` is the browser origin a public deployment is opened at
    (``https://agent.example.com``); it joins the origin allowlist.
    ``config_reload`` watches the active config file and applies edits.
    ``http`` holds the OpenAI-compatible endpoints (:class:`GatewayHttpConfig`).
    """

    model_config = ConfigDict(extra="forbid")

    bind: GatewayBindMode | None = None
    public_origin: str = ""
    config_reload: bool = True
    http: GatewayHttpConfig = Field(default_factory=GatewayHttpConfig)

    @field_validator("public_origin")
    @classmethod
    def _validate_public_origin(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned:
            return ""
        from urllib.parse import urlsplit

        try:
            parts = urlsplit(cleaned)
            host = parts.hostname
            parts.port  # noqa: B018 - raises on a malformed port
        except ValueError as exc:
            raise ValueError(f"gateway.public_origin is not a valid origin: {exc}") from exc
        if parts.scheme not in {"http", "https"} or not host or parts.path or parts.query:
            raise ValueError(
                "gateway.public_origin must be a full origin, scheme://host[:port], "
                "e.g. https://agent.example.com"
            )
        return cleaned


class ArtifactsConfig(BaseModel):
    """Download URLs for artifacts and attachments (``[artifacts]``).

    ``legacy_session_key_urls`` keeps the pre-ticket
    ``/api/v1/artifacts/{id}?sessionKey=`` and
    ``/api/v1/attachments/{sha256}?sessionKey=`` routes answering for one
    release, each use logged as deprecated. Clients mint a ticketed URL with
    the ``artifacts.download`` RPC instead.
    """

    model_config = ConfigDict(extra="forbid")

    legacy_session_key_urls: bool = True


class PushConfig(BaseModel):
    """Web Push for approval prompts (``[push]``)."""

    model_config = ConfigDict(extra="forbid")

    web_enabled: bool = True
    # The VAPID ``sub`` claim push services may use to reach the sender.
    vapid_subject: str = "https://useagentos.dev"

    @field_validator("vapid_subject")
    @classmethod
    def _validate_vapid_subject(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.startswith(("mailto:", "https://")):
            raise ValueError("push.vapid_subject must be a mailto: or https:// URL")
        return cleaned


class PluginsConfig(BaseModel):
    """Installed plugins the gateway loads at boot (``[plugins]``).

    Empty by default: an installed plugin is only listed. Naming one here
    imports its code into the gateway process with the gateway's authority.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: list[str] = Field(default_factory=list)

    @field_validator("enabled")
    @classmethod
    def _validate_enabled(cls, value: list[str]) -> list[str]:
        from agentos.gateway.plugin_discovery import PLUGIN_NAME

        for name in value:
            if not PLUGIN_NAME.fullmatch(name):
                raise ValueError(
                    "plugins.enabled takes plugin names: a lowercase letter, then "
                    "lowercase letters, digits, underscores or hyphens (64 at most)"
                )
        return list(dict.fromkeys(value))


class HookRouteConfig(BaseModel):
    """One named inbound webhook, ``[hooks.routes.<name>]``."""

    model_config = ConfigDict(extra="forbid")

    agent: str = "main"
    # Empty: ``agent:<agent>:hook:<name>``. Set it to deliver into an
    # existing conversation; only the operator can point a hook there.
    session_key: str = ""
    # ``{{ payload.path.to.value }}`` placeholders, filled from the JSON body.
    # Empty: the body's ``message`` field, else the JSON body itself.
    template: str = ""


class LifecycleHooksConfig(BaseModel):
    """Shell commands run on gateway lifecycle events (``[hooks.lifecycle]``).

    File-only: config RPC writes cannot add or change them.
    """

    model_config = ConfigDict(extra="forbid")

    startup: list[str] = Field(default_factory=list)
    shutdown: list[str] = Field(default_factory=list)
    pre_restart: list[str] = Field(default_factory=list)


class HooksConfig(BaseModel):
    """Inbound webhooks and lifecycle hooks (``[hooks]``).

    ``token`` is the bearer the ``/api/v1/hooks/*`` routes accept -- never
    the gateway token, which those routes refuse. Unset disables them.
    """

    model_config = ConfigDict(extra="forbid")

    token: str = ""
    rate_limit_per_minute: int = Field(default=60, ge=1)
    max_sessions_per_hook: int = Field(default=1, ge=1)
    routes: dict[str, HookRouteConfig] = Field(default_factory=dict)
    lifecycle: LifecycleHooksConfig = Field(default_factory=LifecycleHooksConfig)

    @field_validator("routes")
    @classmethod
    def _validate_route_names(cls, value: dict[str, HookRouteConfig]) -> dict[str, HookRouteConfig]:
        for name in value:
            if name in {"agent", "wake"} or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name):
                raise ValueError(
                    f"hooks.routes.{name}: a route name is 1-64 of a-z 0-9 _ - "
                    "and cannot be 'agent' or 'wake'"
                )
        return value


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class TradingConfig(BaseSettings):
    """Wallet + swap trading settings (``[trading]``).

    The wallet vault, ledger and swap execution live in the engine
    (``agentos.trading``); the desktop app and the ``wallet-trading`` skill
    are clients of the same RPC surface. Swaps go through the AgentOS DEX,
    which needs no API key. Money limits are US dollars and apply to
    agent-initiated swaps only.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_TRADING_",
        validate_assignment=True,
    )

    enabled: bool = True
    # Where the aggregator (the AgentOS DEX: the swap route and the bridge) is
    # served. Only change this to point at another deployment of the same API.
    aggregator_base_url: str = "https://agg.useagentos.dev"
    # Extra contracts an aggregator quote may name as the approval spender
    # (and send the swap or the bridge call to), on top of the built-in pins:
    # the AgentOS Router, 0x's AllowanceHolder and the AgentOS bridge
    # contract. For when the gateway moves to a new contract
    # before this build knows it. Each must be an address you have verified;
    # one the wallet approves can move up to the approved amount.
    aggregator_trusted_spenders: list[str] = Field(default_factory=list)
    # Unused since the bridge moved behind the AgentOS DEX (it is asked at
    # aggregator_base_url and calls Relay or Across itself). Still accepted,
    # so a config file that sets it keeps loading.
    relay_base_url: str = "https://api.relay.link"
    # Chain id (as a string, TOML keys are strings) -> JSON-RPC URL override.
    # RPC_BASE_URL / RPC_ROBINHOOD_URL win over an entry here; the public
    # default is used when a chain has neither.
    rpc_urls: dict[str, str] = Field(default_factory=dict)
    approval_threshold_usd: float = Field(default=100.0, ge=0)
    # 0 switches agent swaps off entirely; there is no "unlimited" value.
    daily_cap_usd: float = Field(default=1000.0, ge=0)
    approval_ttl_seconds: int = Field(default=900, ge=30)
    # Agent orders above this price impact wait for approval even under the
    # USD threshold; an agent asking for more slippage than this is refused.
    agent_max_price_impact_pct: float = Field(default=5.0, ge=0, le=100)
    # Agent orders worth at most this many USD skip the price-impact ceiling:
    # too small to move a pool, their "impact" is the route's fee and the
    # price feed's lag. 0 applies the ceiling to every order.
    agent_price_impact_floor_usd: float = Field(default=1.0, ge=0)
    agent_max_slippage_pct: float = Field(default=5.0, ge=0, le=50)
    # None = the AgentOS DEX default (0.5%).
    default_slippage_pct: float | None = Field(default=None, ge=0, le=50)
    unlock_mode: Literal["auto", "manual"] = "auto"
    sync_interval_seconds: int = Field(default=60, ge=5)
    price_ttl_seconds: int = Field(default=20, ge=1)

    @field_validator("aggregator_base_url", "relay_base_url")
    @classmethod
    def _calldata_url_must_be_https(cls, value: str, info: ValidationInfo) -> str:
        """The aggregator hands back calldata the wallet signs: it must be
        fetched over TLS. Plain ``http`` is allowed only for a loopback
        host (a local mock or a dev deployment on this machine)."""
        from urllib.parse import urlsplit

        key = f"trading.{info.field_name}"
        text = (value or "").strip()
        parsed = urlsplit(text)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError(f"{key} must be an absolute http(s) URL")
        scheme = parsed.scheme.lower()
        if scheme == "https":
            return text
        host = (parsed.hostname or "").lower()
        if scheme == "http" and host in _LOOPBACK_HOSTS:
            return text
        raise ValueError(
            f"{key} must use https (http is allowed only for 127.0.0.1, localhost or ::1)"
        )

    @field_validator("aggregator_trusted_spenders")
    @classmethod
    def _spenders_must_be_contract_addresses(cls, value: list[str]) -> list[str]:
        """Lower-cased, de-duplicated 0x addresses; a mixed-case one must pass
        its EIP-55 checksum, so a mistyped letter is caught here rather than
        trusted as some other contract. The zero / native address is refused."""
        from agentos.trading.chains import is_native, normalize_address

        out: list[str] = []
        for raw in value or []:
            text = str(raw or "").strip()
            if is_native(text):
                raise ValueError(
                    f"trading.aggregator_trusted_spenders: {text!r} is not a contract address"
                )
            try:
                address = normalize_address(text)
            except ValueError as exc:
                raise ValueError(f"trading.aggregator_trusted_spenders: {exc}") from exc
            if address not in out:
                out.append(address)
        return out


class BudgetsConfig(BaseModel):
    """Money spend ceilings — hard stop plus warn thresholds.

    Every ceiling is US dollars of estimated (or provider-billed, when the
    provider reports one) model spend. ``None`` means "no ceiling for this
    scope", which is the default for all of them: a fresh install enforces
    nothing until an operator sets a number.

    Session ceilings are measured against the session's own accumulated cost.
    The ``*_daily_*`` ceilings are measured against a persisted per-UTC-day
    ledger, so they survive a gateway restart — the point of the feature is
    that a runaway overnight loop cannot be reset by a crash-and-respawn.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    """Master switch. Left on so setting a ceiling is enough to enforce it;
    set ``false`` to suspend every ceiling without deleting the numbers."""

    session_limit: float | None = Field(default=None, ge=0.0)
    """Hard stop once one session's accumulated cost reaches this."""

    session_warn: float | None = Field(default=None, ge=0.0)
    """Warn (once per session) at this session cost. Must not exceed
    ``session_limit`` when both are set."""

    daily_limit: float | None = Field(default=None, ge=0.0)
    """Hard stop once gateway-wide spend for the current UTC day reaches this."""

    daily_warn: float | None = Field(default=None, ge=0.0)
    """Warn (once per day) at this gateway-wide daily spend."""

    agent_daily_limit: dict[str, float] = Field(default_factory=dict)
    """Per-agent daily hard stops, keyed by agent id."""

    agent_daily_warn: dict[str, float] = Field(default_factory=dict)
    """Per-agent daily warn thresholds, keyed by agent id."""

    channel_daily_limit: dict[str, float] = Field(default_factory=dict)
    """Per-channel daily hard stops, keyed by channel name (``telegram``,
    ``slack``, ``webchat``, ``system``, ...)."""

    channel_daily_warn: dict[str, float] = Field(default_factory=dict)
    """Per-channel daily warn thresholds, keyed by channel name."""

    turn_reservation: float = Field(default=DEFAULT_TURN_RESERVATION_USD, ge=0.0)
    """Dollars of headroom held for a turn from the moment it is admitted
    until it finishes, so concurrently-started turns (a subagent fan-out)
    cannot all clear the same ceiling against a snapshot that predates every
    one of them. It only ever bites within this much of a limit, and a
    reservation is released the moment its turn ends, so it never shrinks the
    ceiling for turns that run one after another. Set ``0`` to reserve
    nothing — ceilings then bound serial turns only."""

    @staticmethod
    def _normalized_keys(value: Any, normalize: Any) -> Any:
        """Rewrite scope keys to their canonical form, refusing collisions.

        Two spellings of one scope (``default`` and ``main``, ``Telegram`` and
        ``telegram``) would otherwise collapse into a single entry and one of
        the operator's two numbers would vanish with no error.
        """
        if not isinstance(value, dict):
            return value
        normalized: dict[str, Any] = {}
        seen: dict[str, str] = {}
        for key, amount in value.items():
            canonical = normalize(str(key))
            if canonical in seen:
                raise ValueError(
                    f"budget keys '{seen[canonical]}' and '{key}' both refer to "
                    f"'{canonical}' — keep only one"
                )
            seen[canonical] = str(key)
            normalized[canonical] = amount
        return normalized

    @field_validator("agent_daily_limit", "agent_daily_warn", mode="before")
    @classmethod
    def _normalize_agent_keys(cls, value: Any) -> Any:
        return cls._normalized_keys(value, normalize_agent_id)

    @field_validator("channel_daily_limit", "channel_daily_warn", mode="before")
    @classmethod
    def _normalize_channel_keys(cls, value: Any) -> Any:
        return cls._normalized_keys(value, lambda key: key.strip().lower())

    @field_validator(
        "agent_daily_limit",
        "agent_daily_warn",
        "channel_daily_limit",
        "channel_daily_warn",
    )
    @classmethod
    def _reject_negative_ceilings(cls, value: dict[str, float]) -> dict[str, float]:
        for key, amount in value.items():
            if amount < 0:
                raise ValueError(f"budget ceiling for '{key}' must be >= 0 (got {amount})")
        return value

    @model_validator(mode="after")
    def _warn_below_limit(self) -> BudgetsConfig:
        """A warn threshold above its hard stop can never fire — reject it.

        Silently accepting it would leave the operator believing they have an
        early-warning signal that the hard stop always pre-empts.
        """
        pairs: list[tuple[str, float | None, float | None]] = [
            ("session", self.session_warn, self.session_limit),
            ("daily", self.daily_warn, self.daily_limit),
        ]
        for scope, warn, limit in pairs:
            if warn is not None and limit is not None and warn > limit:
                raise ValueError(
                    f"budgets.{scope}_warn ({warn}) must not exceed budgets.{scope}_limit ({limit})"
                )
        scoped = [
            ("agent_daily", self.agent_daily_warn, self.agent_daily_limit),
            ("channel_daily", self.channel_daily_warn, self.channel_daily_limit),
        ]
        for scope, warns, limits in scoped:
            for key, warn_amount in warns.items():
                limit_amount = limits.get(key)
                if limit_amount is not None and warn_amount > limit_amount:
                    raise ValueError(
                        f"budgets.{scope}_warn['{key}'] ({warn_amount}) must not exceed "
                        f"budgets.{scope}_limit['{key}'] ({limit_amount})"
                    )
        return self


class TlsConfig(BaseSettings):
    """Optional TLS termination at the gateway itself.

    When ``keyfile`` and ``certfile`` are set, ``run_gateway`` passes
    ``ssl_keyfile`` / ``ssl_certfile`` to uvicorn so the gateway speaks
    HTTPS / WSS on its bound port. Disabled by default — gateways
    behind a reverse proxy (nginx + LetsEncrypt) keep using plain HTTP.

    Self-signed certs are fine for IP-based access (browser prints a
    one-time "not trusted" warning); for a real CA-signed cert wire
    via the same fields.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_TLS_",
        extra="forbid",
    )
    keyfile: str = ""
    certfile: str = ""


class GatewayConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTOS_GATEWAY_",
        env_nested_delimiter="__",
    )

    tls: TlsConfig = Field(default_factory=TlsConfig)

    # bind defaults to 127.0.0.1 (loopback only).
    # AGENTOS_LISTEN is recognised as a short-name env alias for ``host``
    # alongside the canonical AGENTOS_GATEWAY_HOST; resolution is performed
    # by ``resolve_listen_address`` below at the CLI boundary so the
    # precedence order (explicit kwarg/flag > AGENTOS_LISTEN > AGENTOS_GATEWAY_HOST
    # > default) is testable without the pydantic-settings env cache.
    host: str = "127.0.0.1"
    port: int = 18791
    # Resolved from installed distribution metadata (agentos.__version__),
    # not operator config. UI/RPC surfaces read __version__ directly, so any
    # stale value persisted in config.toml has no display effect.
    version: str = __version__
    debug: bool = False
    log_file_enabled: bool = True
    log_level: str = "DEBUG"
    log_file_max_bytes: int = Field(default=5_000_000, ge=0)
    log_file_backup_count: int = Field(default=3, ge=0)
    workspace_dir: str | None = Field(
        default_factory=lambda: str(default_agentos_home() / "workspace")
    )
    workspace_strict: bool | None = None
    bootstrap_max_chars: int = Field(default=20_000, ge=1)
    bootstrap_total_max_chars: int = Field(default=50_000, ge=1)

    auth: AuthConfig = Field(default_factory=AuthConfig)
    cors: CorsConfig = Field(default_factory=CorsConfig)
    attachments: AttachmentsConfig = Field(default_factory=AttachmentsConfig)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    permissions: PermissionsConfig = Field(default_factory=PermissionsConfig)
    setup: SetupConfig = Field(default_factory=SetupConfig)
    task_runtime: TaskRuntimeConfig = Field(default_factory=TaskRuntimeConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    llm: LlmProviderConfig = Field(default_factory=LlmProviderConfig)
    prompt_cache: PromptCacheConfig = Field(default_factory=PromptCacheConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    prompt: PromptConfig = Field(default_factory=PromptConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    agentos_router: AgentOSRouterConfig = Field(default_factory=AgentOSRouterConfig)
    provider_profiles: dict[str, ProviderProfileConfig] = Field(default_factory=dict)
    agent_token_saving: AgentTokenSavingConfig = Field(default_factory=AgentTokenSavingConfig)
    compaction: CompactionLlmConfig = Field(default_factory=CompactionLlmConfig)
    auxiliary: AuxiliaryConfig = Field(default_factory=AuxiliaryConfig)
    learning: LearningConfig = Field(default_factory=LearningConfig)
    cli_providers: CliProvidersConfig = Field(default_factory=CliProvidersConfig)
    sessions: SessionsConfig = Field(default_factory=SessionsConfig)
    goals: GoalsConfig = Field(default_factory=GoalsConfig)
    checkpoints: CheckpointsConfig = Field(default_factory=CheckpointsConfig)
    mcp: MCPConfig = Field(default_factory=MCPConfig)
    heartbeat: HeartbeatConfig = Field(default_factory=HeartbeatConfig)
    image_generation: ImageGenerationConfig = Field(default_factory=ImageGenerationConfig)
    flows: FlowsConfig = Field(default_factory=FlowsConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    x_search: XSearchConfig = Field(default_factory=XSearchConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    channels: ChannelsConfig = Field(default_factory=ChannelsConfig)
    agents: list[AgentEntryConfig] = Field(default_factory=list)
    agents_defaults: AgentDefaults = Field(default_factory=AgentDefaults)
    # Route inbound channel messages to agents; most specific match wins and
    # the channel entry's ``agent_id`` stays the fallback (gateway/bindings.py).
    bindings: list[AgentBinding] = Field(default_factory=list)
    subagents: SubagentsGatewayConfig = Field(default_factory=SubagentsGatewayConfig)
    session_access: SessionAccessConfig = Field(default_factory=SessionAccessConfig)
    acp: AcpConfig = Field(default_factory=AcpConfig)
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)
    budgets: BudgetsConfig = Field(default_factory=BudgetsConfig)

    updates: UpdatesConfig = Field(default_factory=UpdatesConfig)
    gateway_control: GatewayControlConfig = Field(default_factory=GatewayControlConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    usage: UsageConfig = Field(default_factory=UsageConfig)
    trading: TradingConfig = Field(default_factory=TradingConfig)
    gateway: GatewayServeConfig = Field(default_factory=GatewayServeConfig)
    artifacts: ArtifactsConfig = Field(default_factory=ArtifactsConfig)
    push: PushConfig = Field(default_factory=PushConfig)
    hooks: HooksConfig = Field(default_factory=HooksConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    work: WorkConfig = Field(default_factory=WorkConfig)

    # Component enable flags
    control_ui: ControlUiConfig = Field(default_factory=ControlUiConfig)
    diagnostics_enabled: bool = False

    @field_validator("provider_profiles", mode="before")
    @classmethod
    def _drop_unparseable_provider_profiles(cls, value: Any) -> Any:
        """Skip malformed saved profiles instead of refusing to start.

        ``provider_profiles`` is machine-written restore state that lives in a
        file operators edit by hand. A profile that no longer parses costs the
        operator a remembered preference; it must never cost them a gateway that
        boots. Anything unusable is dropped and re-created on the next switch.
        """
        if not isinstance(value, dict):
            return value
        kept: dict[str, Any] = {}
        for provider, payload in value.items():
            key = str(provider or "").strip().lower()
            if not key:
                continue
            if isinstance(payload, ProviderProfileConfig):
                kept[key] = payload
                continue
            if not isinstance(payload, dict):
                continue
            try:
                kept[key] = ProviderProfileConfig(**payload)
            except ValidationError:
                continue
        return kept

    @model_validator(mode="after")
    def _default_agentos_router_profile_for_direct_provider(self) -> GatewayConfig:
        router = self.agentos_router
        if not router or not getattr(router, "enabled", False):
            return self
        if getattr(router, "tier_profile", None):
            return self
        provider = str(getattr(self.llm, "provider", "") or "").strip().lower()
        if provider == "openrouter" or provider not in ROUTER_TIER_PROFILE_IDS:
            return self
        fields_set = set(getattr(router, "model_fields_set", set()))
        # Treat the default tier set (openrouter) and the bankr gateway tier set
        # as "not custom" so configs carrying either set of baked-in defaults are
        # migrated to the matching direct provider profile. Exact-match only: a
        # single overridden tier field counts as custom and is left as-is.
        router_tiers = getattr(router, "tiers", {})
        has_custom_tiers = "tiers" in fields_set and router_tiers not in (
            _openrouter_tiers(),
            _bankr_tiers(),
            _opencap_tiers(),
            _surplus_tiers(),
        )
        if "tier_profile" in fields_set or has_custom_tiers:
            return self
        payload = router.model_dump(mode="python")
        payload["tier_profile"] = provider
        payload.pop("tiers", None)
        self.agentos_router = AgentOSRouterConfig(**payload)
        return self

    @model_validator(mode="after")
    def _validate_agentos_router_tier_profile_provider(self) -> GatewayConfig:
        profile = getattr(self.agentos_router, "tier_profile", None)
        if not profile:
            return self
        provider = str(getattr(self.llm, "provider", "") or "").strip().lower()
        normalized_profile = str(profile).strip().lower()
        if provider != normalized_profile:
            raise ValueError(
                "agentos_router.tier_profile requires llm.provider to match "
                f"({normalized_profile!r} != {provider!r})"
            )
        return self

    @model_validator(mode="after")
    def _reset_cross_provider_router_judge(self) -> GatewayConfig:
        """Reset a stale cross-provider judge_provider to AUTO at config load.

        Tier entries carry no credentials, so ``LLMJudgeStrategy._credentials_for``
        returns empty creds when ``judge_provider != llm.provider`` and every turn
        degrades to ``judge_unavailable``. Onboarding rejects an explicit
        cross-provider judge, but a hand-edited TOML is a standalone
        ``AgentOSRouterConfig`` that cannot see ``llm.provider``. Mirror the
        onboarding "preserved-but-stale" branch here: reset to AUTO with a log
        warning rather than failing config load.
        """
        router = self.agentos_router
        if router is None:
            return self
        judge_model = getattr(router, "judge_model", None)
        judge_provider = str(getattr(router, "judge_provider", None) or "").strip()
        # A local-endpoint judge carries its own credentials via judge_base_url /
        # judge_api_key and deliberately bypasses the provider-match constraint —
        # never reset it as "cross-provider".
        judge_base_url = str(getattr(router, "judge_base_url", None) or "").strip()
        if judge_base_url:
            return self
        if not judge_model or not judge_provider:
            return self
        provider = str(getattr(self.llm, "provider", "") or "").strip().lower()
        if judge_provider.lower() == provider:
            return self
        import logging

        logging.getLogger(__name__).warning(
            "agentos_router.judge_provider_cross_provider_reset judge_provider=%s llm_provider=%s",
            judge_provider,
            provider,
        )
        payload = router.model_dump(mode="python")
        payload["judge_model"] = None
        payload["judge_provider"] = None
        self.agentos_router = AgentOSRouterConfig(**payload)
        return self

    @model_validator(mode="after")
    def _validate_observability_metrics_path(self) -> GatewayConfig:
        observability = getattr(self, "observability", None)
        control_ui = getattr(self, "control_ui", None)
        if observability is not None and control_ui is not None:
            ui_base = control_ui.base_path.rstrip("/")
            metrics_path = observability.metrics_path.rstrip("/")
            if metrics_path == ui_base or metrics_path.startswith(f"{ui_base}/"):
                raise ValueError(
                    f"observability.metrics_path ({observability.metrics_path}) cannot overlap "
                    f"or be located under control_ui.base_path ({control_ui.base_path})"
                )
        return self

    # --- Context overflow policy -----------------------------------------
    # Budget and policy consulted in gateway/rpc_chat.py before dispatching
    # a turn. ``context_budget_tokens`` is a soft cap: when an estimated
    # turn payload exceeds this, the policy branch fires.
    context_budget_tokens: int = 100_000
    context_overflow_policy: ContextOverflowPolicy = ContextOverflowPolicy.AUTO_SUMMARIZE
    preflight_compact_ratio: float = Field(default=0.85, gt=0.0, le=1.0)

    # Agent runtime timeout (whole turn lifecycle). ``None`` means use the
    # long built-in runtime default; ``0`` disables the runtime budget.
    agent_runtime_timeout_seconds: float | None = None
    # Per-iteration timeout: one LLM call + its tool executions. ``None``
    # means use the AgentConfig default.
    agent_iteration_timeout_seconds: float | None = None
    # Per-tool execution timeout. ``None`` means use the AgentConfig default.
    agent_tool_timeout_seconds: float | None = None
    # Per-turn override for the single LLM HTTP/streaming request timeout.
    # ``None`` defers to ``llm_request_timeout_seconds`` so existing
    # deployments keep their tuned value.
    agent_request_timeout_seconds: float | None = None
    # Maximum provider-level retries for transient errors. ``None`` means
    # use the AgentConfig default.
    agent_max_provider_retries: int | None = None
    # Wall-clock seconds same-model retries of one provider call may spend
    # (rate limits, overloads, transport blips). ``None`` = AgentConfig
    # default (90); ``0`` = only ``agent_max_provider_retries`` bounds them.
    agent_retry_budget_seconds: float | None = Field(default=None, ge=0)
    # After a provider timeout has been retried, compact the context once and
    # retry before failing. ``None`` = AgentConfig default (on).
    agent_timeout_context_recovery: bool | None = None
    # Agent model/tool loop budget for a single turn. 0 disables this cap.
    agent_max_iterations: int = Field(default=0, ge=0)
    # Provider request timeout (single LLM HTTP/streaming request).
    llm_request_timeout_seconds: float = 120.0
    # Agent stream liveness events. The heartbeat interval only affects
    # non-persistent UI/CLI feedback while a turn is still active; the idle
    # timeout remains the real upstream stall detector.
    agent_stream_heartbeat_interval_seconds: float = 15.0
    agent_stream_idle_timeout_seconds: float = 600.0
    # Browser-side fallback grace. Keep this above the gateway stream idle
    # timeout so server terminal errors arrive before the WebUI local fallback.
    webui_stream_idle_grace_seconds: float = 630.0
    # Maximum time the WebUI WebSocket may sit silent before the gateway
    # closes it with code 1011 and emits ``gateway.client_ws_keepalive_timeout``.
    # ``0`` disables the keepalive deadline entirely (legacy behaviour).
    # Sleeping browsers commonly stop sending pings; without this knob the
    # server retains half-open connections after suspend.
    client_ws_keepalive_timeout_s: float = 120.0
    # WebSocket per-connection outbound writer queue. When enabled, every connection gets a
    # bounded asyncio.Queue + dedicated writer task; producers enqueue and
    # return immediately. Slow clients trigger a fast 1011 close instead of
    # back-pressuring the turn pipeline. Kill switch is read at connection
    # registration time only — affects new connections only; existing
    # connections retain their startup-time behavior.
    ws_writer_queue_enabled: bool = True
    # Per-connection outbox depth. 512 is ~17s of buffered text_delta at
    # 30 Hz, comfortably within the SessionStreamRegistry replay window
    # (max_events_per_session=500). Minimum 16 to avoid pathological
    # configurations that can never enqueue.
    ws_writer_queue_maxsize: int = Field(default=512, ge=16)
    # Legacy alias for the old runtime timeout setting. Kept so existing
    # configs that set llm_timeout_seconds still affect the agent runtime
    # budget until operators move to agent_runtime_timeout_seconds.
    llm_timeout_seconds: float | None = None

    # Search
    search_provider: str = "duckduckgo"
    search_api_key: str = ""
    search_api_key_env: str = ""
    search_max_results: int = 5
    search_proxy: str = ""
    search_use_env_proxy: bool = False
    search_fallback_policy: Literal["off", "network"] = "off"
    search_diagnostics: bool = False

    # Bounded registries — ceilings for the per-session dicts a long-lived
    # gateway keeps in memory. See agentos.util.bounded_registry.
    registry_session_max_entries: int = Field(default=512, ge=1)
    registry_cache_max_entries: int = Field(default=512, ge=1)
    registry_cache_ttl_seconds: float = Field(default=900.0, gt=0)

    # State/config paths
    state_dir: str | None = Field(default_factory=lambda: str(default_agentos_home() / "state"))
    config_path: str | None = None

    def model_post_init(self, __context: Any) -> None:
        self._apply_concurrency_env_overrides()

    def _apply_concurrency_env_overrides(self) -> None:
        """Apply task/channel concurrency environment overrides.

        Invalid (non-integer) values fall back to the config default with a warning log.
        """
        import logging

        _log = logging.getLogger(__name__)

        task_env = os.environ.get("AGENTOS_TASK_MAX_CONCURRENCY")
        if task_env is not None:
            try:
                task_val = int(task_env)
            except (ValueError, TypeError):
                _log.warning(
                    "AGENTOS_TASK_MAX_CONCURRENCY=%r is not a valid integer; "
                    "falling back to default max_concurrency=%d",
                    task_env,
                    self.task_runtime.max_concurrency,
                )
            else:
                if task_val < 1:
                    _log.warning(
                        "AGENTOS_TASK_MAX_CONCURRENCY=%r is below minimum 1; "
                        "falling back to default max_concurrency=%d",
                        task_env,
                        self.task_runtime.max_concurrency,
                    )
                else:
                    self.task_runtime.max_concurrency = task_val

        channel_env = os.environ.get("AGENTOS_CHANNEL_INFLIGHT_CAP")
        if channel_env is not None:
            try:
                channel_val = int(channel_env)
            except (ValueError, TypeError):
                _log.warning(
                    "AGENTOS_CHANNEL_INFLIGHT_CAP=%r is not a valid integer; "
                    "falling back to default channel_inflight_cap=%d",
                    channel_env,
                    self.task_runtime.channel_inflight_cap,
                )
            else:
                if channel_val < 1:
                    _log.warning(
                        "AGENTOS_CHANNEL_INFLIGHT_CAP=%r is below minimum 1; "
                        "falling back to default channel_inflight_cap=%d",
                        channel_env,
                        self.task_runtime.channel_inflight_cap,
                    )
                else:
                    self.task_runtime.channel_inflight_cap = channel_val

        ws_enabled_env = os.environ.get("AGENTOS_WS_WRITER_QUEUE_ENABLED")
        if ws_enabled_env is not None:
            normalized = ws_enabled_env.strip().lower()
            if normalized in ("true", "1", "yes"):
                self.ws_writer_queue_enabled = True
            elif normalized in ("false", "0", "no"):
                self.ws_writer_queue_enabled = False
            else:
                _log.warning(
                    "AGENTOS_WS_WRITER_QUEUE_ENABLED=%r is not a valid bool; "
                    "falling back to default ws_writer_queue_enabled=%s",
                    ws_enabled_env,
                    self.ws_writer_queue_enabled,
                )

        ws_maxsize_env = os.environ.get("AGENTOS_WS_WRITER_QUEUE_MAXSIZE")
        if ws_maxsize_env is not None:
            try:
                ws_maxsize_val = int(ws_maxsize_env)
            except (ValueError, TypeError):
                _log.warning(
                    "AGENTOS_WS_WRITER_QUEUE_MAXSIZE=%r is not a valid integer; "
                    "falling back to default ws_writer_queue_maxsize=%d",
                    ws_maxsize_env,
                    self.ws_writer_queue_maxsize,
                )
            else:
                if ws_maxsize_val < 16:
                    _log.warning(
                        "AGENTOS_WS_WRITER_QUEUE_MAXSIZE=%r is below minimum 16; "
                        "falling back to default ws_writer_queue_maxsize=%d",
                        ws_maxsize_env,
                        self.ws_writer_queue_maxsize,
                    )
                else:
                    self.ws_writer_queue_maxsize = ws_maxsize_val

    def memory_mode_fingerprint(self) -> dict[str, str]:
        """Return the stable memory knobs used for attribution."""
        capture_effective_enabled = (
            self.memory.auto_capture_enabled and self.memory.capture_mode != "off"
        )
        return {
            "mode": "stable",
            "prompt_cache_mode": self.prompt_cache.effective_mode,
            "query_embedding_cache": self.memory.cost.query_embedding_cache,
            "auto_capture_enabled": str(self.memory.auto_capture_enabled).lower(),
            "capture_effective_enabled": str(capture_effective_enabled).lower(),
            "capture_mode": self.memory.capture_mode,
            "capture_user": str(self.memory.capture_user).lower(),
            "capture_assistant": str(self.memory.capture_assistant).lower(),
            "capture_excluded_run_kinds": ",".join(self.memory.capture_excluded_run_kinds),
            "capture_excluded_provenance_kinds": ",".join(
                self.memory.capture_excluded_provenance_kinds
            ),
            "capture_roll_max_chars": str(self.memory.capture_roll_max_chars),
        }

    _runtime_secret_paths: set[str] = PrivateAttr(default_factory=set)

    def to_toml_dict(self) -> dict[str, Any]:
        """Convert config to a TOML-writable dict."""
        data: dict[str, Any] = self.model_dump(exclude_none=True, exclude_defaults=False)
        if not data.get("agents"):
            data.pop("agents", None)
        if not data.get("bindings"):
            data.pop("bindings", None)
        skills = data.get("skills")
        if isinstance(skills, dict) and not skills.get("config"):
            # Only skills declare keys here, so an install that uses none should
            # write a [skills] section identical to the one it had before this
            # field existed — an empty table would otherwise be rejected by any
            # older AgentOS the operator rolls back to.
            skills.pop("config", None)
        _drop_default_sections(data, self)
        llm = data.get("llm")
        if isinstance(llm, dict):
            if not llm.get("api_key_env"):
                llm.pop("api_key_env", None)
            elif not llm.get("api_key"):
                llm.pop("api_key", None)
        if not data.get("search_api_key_env"):
            data.pop("search_api_key_env", None)
        elif not data.get("search_api_key"):
            data.pop("search_api_key", None)
        _delete_env_sourced_secret(
            data,
            "audio.providers.elevenlabs.api_key",
            "audio.providers.elevenlabs.api_key_env",
            default_env="ELEVENLABS_API_KEY",
            settings_env="AGENTOS_AUDIO_PROVIDERS__ELEVENLABS__API_KEY",
        )
        _delete_env_sourced_secret(
            data,
            "agentos_router.jev.api_key",
            "agentos_router.jev.api_key_env",
            default_env="TYPESAFE_API_KEY",
        )
        router = data.get("agentos_router")
        if isinstance(router, dict) and router.get("tier_profile"):
            try:
                defaults = _router_tier_profile_defaults(str(router["tier_profile"]))
            except ValueError:
                defaults = None
            if defaults is not None and router.get("tiers") == defaults:
                router.pop("tiers", None)
        profiles = data.get("provider_profiles")
        if isinstance(profiles, dict):
            for profile in profiles.values():
                # Empty means "machine-written, re-derive on restore"; writing an
                # empty TOML table would only add noise.
                profile_router = profile.get("router") if isinstance(profile, dict) else None
                if isinstance(profile_router, dict) and not profile_router.get("tiers"):
                    profile_router.pop("tiers", None)
            if not profiles:
                data.pop("provider_profiles", None)
        for path in sorted(self._runtime_secret_paths):
            _delete_path(data, path)
        return data

    def to_public_dict(self) -> dict[str, Any]:
        """Return a redacted config view safe for public control surfaces."""
        return cast(dict[str, Any], redact_public_config(self.model_dump()))

    def mark_runtime_secret(self, path: str) -> None:
        self._runtime_secret_paths.add(path)

    def clear_runtime_secret(self, path: str) -> None:
        self._runtime_secret_paths.discard(path)

    def inherit_runtime_secrets(self, other: GatewayConfig) -> None:
        self._runtime_secret_paths = set(other._runtime_secret_paths)

    def mark_env_sourced_auth_secrets(self, source_payload: dict[str, Any]) -> None:
        """Keep auth credentials supplied only by environment out of TOML.

        The source payload distinguishes an environment value from an
        intentionally persisted/provisioned credential. This is deliberately
        provenance-based: matching a value alone could erase a credential the
        CLI explicitly wrote.
        """
        auth_payload = source_payload.get("auth")
        auth_payload = auth_payload if isinstance(auth_payload, dict) else {}
        env_names = {
            "token": ("AGENTOS_AUTH_TOKEN", "AGENTOS_GATEWAY_AUTH__TOKEN"),
            "password": ("AGENTOS_AUTH_PASSWORD", "AGENTOS_GATEWAY_AUTH__PASSWORD"),
        }
        for field_name, candidates in env_names.items():
            if field_name in auth_payload:
                continue
            if any(name in os.environ for name in candidates):
                self.mark_runtime_secret(f"auth.{field_name}")
        # The webhook ingress token has the same provenance problem: the
        # gateway drops the variable from its environment after boot
        # (gateway.credential_env), so a config write must carry the running
        # value forward instead of persisting it into TOML.
        hooks_payload = source_payload.get("hooks")
        hooks_payload = hooks_payload if isinstance(hooks_payload, dict) else {}
        if "token" not in hooks_payload and "AGENTOS_GATEWAY_HOOKS__TOKEN" in os.environ:
            self.mark_runtime_secret("hooks.token")

    @classmethod
    def load_from_toml(cls, path: str | Path) -> GatewayConfig:
        """Load config from a TOML file."""
        import tomllib

        target = Path(path)
        with open(target, "rb") as f:
            data = tomllib.load(f)
        migration = migrate_config_payload(data)
        cfg = cls(**migration.payload)
        cfg.mark_env_sourced_auth_secrets(migration.payload)
        if migration.changed:
            backup_and_write_migrated_config(target, migration.payload, migration)
        return cfg

    @classmethod
    def load(cls, config_path: str | Path | None = None) -> GatewayConfig:
        """Auto-discover and load config.

        Precedence: explicit path > current-directory config > user config > defaults.
        Environment variables always override TOML values (Pydantic Settings behavior).
        """
        import tomllib

        candidates: list[Path] = []
        if config_path:
            candidates.append(Path(config_path))
        else:
            candidates.append(Path.cwd() / "agentos.toml")
            candidates.append(default_agentos_home() / "config.toml")

        for path in candidates:
            if path.is_file():
                with open(path, "rb") as f:
                    data = tomllib.load(f)
                migration = migrate_config_payload(data)
                cfg = cls(**migration.payload)
                cfg.mark_env_sourced_auth_secrets(migration.payload)
                if migration.changed:
                    backup_and_write_migrated_config(path, migration.payload, migration)
                cfg.config_path = str(path)
                return cfg

        cfg = cls()
        cfg.mark_env_sourced_auth_secrets({})
        return cfg


# --- bind-address resolution ----------------------------------------------

# Wildcard addresses that expose the gateway on every interface. Used by the
# boot banner and the install-script post-install message.
PUBLIC_BIND_ADDRESSES: frozenset[str] = frozenset({"0.0.0.0", "::"})


def is_public_bind(host: str) -> bool:
    """Return True if ``host`` resolves to an IPv4/IPv6 wildcard."""
    return host in PUBLIC_BIND_ADDRESSES


def _mode_protects_public_bind(auth: AuthConfig) -> bool:
    """True if ``auth.mode`` admits a non-loopback peer only on proof.

    * ``token`` — every request and WebSocket handshake must present the
      gateway token (``AuthMiddleware``, ``resolve_auth``).
    * ``trusted-proxy`` — admission requires the *transport* peer to be one
      of ``auth.trusted_proxy`` (``AuthMiddleware`` and ``resolve_auth``
      both check the real peer address, never a header), so only the
      configured proxy can reach the gateway; the proxy authenticates the
      user. With no proxy configured nothing is admitted, which is closed,
      not open — ``doctor`` reports it as ``gateway.trusted_proxy_unset``.
    * ``none`` admits any loopback peer and nothing else, so it never
      protects a public bind; ``password`` and typos are refused by
      ``AuthConfig`` before they get here (#352).
    """
    return auth.mode in ("token", "trusted-proxy")


class GatewayConfigError(ValueError):
    """A startup failure only a configuration change can fix.

    ``agentos gateway run`` exits ``78`` (``EX_CONFIG``) on it instead of
    ``1``, so a supervisor can tell "repair the config, then retry" from
    "this crashed, restarting may help": the refused public bind, a schema
    migration that cannot apply, a config file that does not parse.
    """


def chat_completions_auth_problem(config: GatewayConfig) -> str | None:
    """Why ``[gateway.http] chat_completions`` may not run under this config, or ``None``.

    With ``auth.mode = "none"`` the endpoints are only allowed on a loopback
    bind with no ``[gateway] public_origin``: a tunnel or reverse proxy on the
    same host hands the gateway loopback peers, so a declared public origin
    means the unauthenticated endpoints would be reachable from anywhere.
    """
    from agentos.gateway.access import is_loopback_bind

    if not config.gateway.http.chat_completions or config.auth.mode != "none":
        return None
    if is_loopback_bind(config.host) and not config.gateway.public_origin:
        return None
    return (
        "Refusing to serve: [gateway.http] chat_completions is on while auth.mode='none' "
        f"and the gateway is reachable beyond this machine (host {config.host!r}, "
        f"public_origin {config.gateway.public_origin or 'unset'!r}). Anyone reaching "
        "/v1/chat/completions would drive your agents with your provider credentials. "
        'Fix one of these: (1) set auth.mode="token" in agentos.toml; '
        "(2) turn the endpoints off with [gateway.http] chat_completions = false; "
        "(3) bind loopback with no [gateway] public_origin."
    )


def enforce_public_bind_auth_guard(config: GatewayConfig) -> None:
    """Refuse every unauthenticated non-loopback listener.

    Also refuses the OpenAI-compatible endpoints without auth anywhere but a
    private loopback gateway (:func:`chat_completions_auth_problem`), so a
    config write that would leave them open is refused like a public bind.
    """

    from agentos.gateway.access import is_loopback_bind

    problem = chat_completions_auth_problem(config)
    if problem is not None:
        raise GatewayConfigError(problem)
    if _mode_protects_public_bind(config.auth):
        return
    if is_loopback_bind(config.host):
        return
    raise GatewayConfigError(
        f"Refusing to serve: auth.mode={config.auth.mode!r} does not enforce "
        f"credentials on a non-loopback bind {config.host!r}. "
        "Anyone who can reach this port would get full access to chat, sessions, "
        "and config with your provider credentials. Fix one of these: "
        '(1) enable enforced auth — set auth.mode="token" in agentos.toml '
        "(a token is auto-generated at startup when unset), or "
        'auth.mode="trusted-proxy" with auth.trusted_proxy naming your reverse proxy; '
        '(2) bind loopback — remove the --listen/--bind flag or set host = "127.0.0.1".'
    )


def resolve_listen_address(
    flag_value: str | None,
    env: dict[str, str] | None = None,
    default: str = "127.0.0.1",
) -> str:
    """Resolve the gateway bind address with an explicit precedence order.

    Precedence (highest first):
      1. ``flag_value`` (e.g. ``agentos gateway run --listen 0.0.0.0``)
      2. ``AGENTOS_LISTEN`` env var
      3. ``AGENTOS_GATEWAY_HOST`` env var (legacy canonical)
      4. ``default`` (127.0.0.1)

    ``env`` defaults to ``os.environ`` for dependency injection in tests.
    """
    if flag_value:
        return flag_value
    env = env if env is not None else dict(os.environ)
    for key in ("AGENTOS_LISTEN", "AGENTOS_GATEWAY_HOST"):
        value = env.get(key)
        if value:
            return value
    return default


# --- Public config redaction (pilot) --------------------------------------

_PUBLIC_SECRET_EXACT_KEYS = frozenset(
    {
        "token",
        "password",
        "api_key",
        "authorization",
        "signing_secret",
        "app_secret",
        "verification_token",
        "key_hash",
    }
)
_PUBLIC_SECRET_SUFFIXES = ("_token", "_secret", "_password", "_api_key")
_REDACTED = "[redacted]"
# Keys whose values are URLs that carry a provider key in the path or query
# (dRPC, Alchemy, Infura, QuickNode all do). The host survives, the rest is cut.
_PUBLIC_KEYED_URL_MAPS = frozenset({"rpc_urls"})


def is_sensitive_config_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return normalized in _PUBLIC_SECRET_EXACT_KEYS or normalized.endswith(_PUBLIC_SECRET_SUFFIXES)


def _redact_keyed_urls(value: Any) -> Any:
    from agentos.trading.chains import redact_rpc_url

    if isinstance(value, dict):
        return {k: (redact_rpc_url(v) if isinstance(v, str) else v) for k, v in value.items()}
    if isinstance(value, str):
        return redact_rpc_url(value)
    return value


def redact_public_config(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            if is_sensitive_config_key(key) and item:
                redacted[key] = _REDACTED
            elif key.lower().replace("-", "_") in _PUBLIC_KEYED_URL_MAPS:
                redacted[key] = _redact_keyed_urls(item)
            else:
                redacted[key] = redact_public_config(item)
        return redacted
    if isinstance(value, list):
        return [redact_public_config(item) for item in value]
    return value


#: Sections added after configs were already in the field. Persisted only when
#: they differ from their defaults, so a file this release writes for an
#: install that never touched them still loads on the release before it.
_OMIT_WHEN_DEFAULT_SECTIONS: tuple[tuple[str, type[BaseModel]], ...] = (
    ("gateway", GatewayServeConfig),
    ("artifacts", ArtifactsConfig),
    ("push", PushConfig),
    ("hooks", HooksConfig),
    ("flows", FlowsConfig),
    ("session_access", SessionAccessConfig),
)


def _drop_default_sections(data: dict[str, Any], config: GatewayConfig) -> None:
    for name, model in _OMIT_WHEN_DEFAULT_SECTIONS:
        if getattr(config, name, None) == model():
            data.pop(name, None)
    tools = data.get("tools")
    if isinstance(tools, dict) and config.tools.invoke == ToolsInvokeConfig():
        tools.pop("invoke", None)
    if isinstance(tools, dict) and config.tools.node == ToolsNodeConfig():
        tools.pop("node", None)
    gateway = data.get("gateway")
    if isinstance(gateway, dict) and config.gateway.http == GatewayHttpConfig():
        gateway.pop("http", None)
    elif isinstance(gateway, dict) and not config.gateway.http.api_keys:
        # An empty list would keep the release before the field from loading the file.
        http = gateway.get("http")
        if isinstance(http, dict):
            http.pop("api_keys", None)
    work = data.get("work")
    if isinstance(work, dict) and config.work.change == WorkChangeConfig():
        work.pop("change", None)


def _delete_path(obj: dict[str, Any], path: str) -> None:
    parts = path.split(".")
    current = obj
    for part in parts[:-1]:
        next_value = current.get(part)
        if not isinstance(next_value, dict):
            return
        current = next_value
    current.pop(parts[-1], None)


def _get_path(obj: dict[str, Any], path: str) -> Any:
    current: Any = obj
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _delete_env_sourced_secret(
    obj: dict[str, Any],
    secret_path: str,
    env_path: str,
    *,
    default_env: str,
    settings_env: str | None = None,
) -> None:
    value = str(_get_path(obj, secret_path) or "").strip()
    if not value:
        _delete_path(obj, secret_path)
        return
    env_name = str(_get_path(obj, env_path) or default_env).strip() or default_env
    if os.environ.get(env_name) == value or (
        settings_env is not None and os.environ.get(settings_env) == value
    ):
        _delete_path(obj, secret_path)
