"""The config settings that are the operator's alone -- one list for every gate.

``gateway.config_commit`` refuses an agent's config RPC writes to these roots,
holds an edit of the config file that touches them until the operator applies
it, and ``gateway.config_approval`` pins their operator-approved values so a
restart cannot apply an edit the operator never approved. ``env_policy``
refuses writes of their ``AGENTOS_GATEWAY_*`` environment spellings, since a
value in ``.env`` is the config at the next boot. Those used to be two copies
of the list, kept in step by a test; this module is the one source both
import, so it stays free of imports of its own.

A root belongs here when an agent setting it could raise its own limits or
run code as the gateway: the trading guardrails and endpoints, commands the
gateway itself runs (lifecycle hooks, MCP stdio servers, ACP harness launch
overrides, the skill install policy command, enabled plugins), who may restart
the gateway,
the tool policy, the default elevation, the sandbox, authentication, the
prompt-injection guards, the workspace confinement, how ACP harness
prompts are answered, which browser origins reach the Control surface, where
the state lives and where traces go.

:data:`AGENT_REFUSED_CONFIG_ROOTS` are refused to an agent's connection only:
where model, embedding, judge, image, audio and search calls go, the spend
ceilings and the agent definitions. Endpoints inside a keyed collection (a
provider profile, a channel) are not dotted roots;
:data:`OPERATOR_ONLY_ENTRY_FIELDS` names them per collection. Both are read by
``gateway.config_commit``.
"""

from __future__ import annotations

#: Dotted config paths (a top-level section, or one field of one) that only
#: the operator may change. See the module docstring for what each guards.
OPERATOR_ONLY_CONFIG_ROOTS: tuple[str, ...] = (
    # Limits, keys and the swap/bridge/RPC endpoints the signer trusts.
    "trading",
    # Lifecycle commands the gateway runs; the webhook ingress token.
    "hooks",
    # Tool allow/deny, the HTTP tools.invoke surface, SSRF exceptions.
    "tools",
    "permissions",
    # Whether an agent's setup change applies at once or waits for approval.
    "setup",
    "sandbox",
    "auth",
    "safety",
    "workspace_dir",
    "workspace_strict",
    "acp.permission_mode",
    # The same, per AgentOS agent: the mode of the harnesses that agent spawns.
    "acp.agent_permission_modes",
    # The same, for a harness in a managed worktree of a chain you started.
    "acp.owner_worktree_mode",
    "acp.non_interactive_permissions",
    # Per-harness launch overrides: a command, its args and its environment
    # the gateway executes, and which harnesses may be launched at all.
    "acp.agents",
    "acp.allowed_agents",
    "acp.allowed_cwds",
    "acp.install_missing_adapters",
    # chat_restart lets an agent's connection restart the gateway.
    "gateway_control",
    # Stdio servers are commands the gateway forks with its own environment.
    "mcp",
    # Enabling a plugin imports its code into the gateway process.
    "plugins",
    # A command the gateway runs on every hub skill install.
    "skills.install_policy",
    # The browser binary the gateway executes, and attaching to the user's
    # own signed-in Chrome.
    "browser.binary_path",
    "browser.cdp_port",
    "browser.attach_confirmed",
    "browser.allow_unsafe_evaluate",
    # Who may open the Control surface from a browser, and on which listener.
    "cors",
    "control_ui.allowed_origins",
    "gateway.bind",
    "gateway.public_origin",
    # The OpenAI-compatible endpoints: a second way in that runs any agent's
    # turns on the gateway token, and its body and read limits.
    "gateway.http",
    # Where the wallets' ledger, sessions and the pid lock live.
    "state_dir",
    # Where traces (and their headers) are shipped.
    "observability.otlp_enabled",
    "observability.otlp_endpoint",
    "observability.otlp_headers",
    # Telemetry is the user's choice alone: an agent must not switch it on.
    "observability.activation_ping",
    # Who on GitHub may start an agent's turn, which agent answers, and with
    # which account it posts.
    "work",
)

#: Roots refused to a connection the gateway recognizes as an agent's (token,
#: process, window -- not ``unbound``: the user's web console keeps them) on
#: every config RPC writer, but *not* held from a file edit or pinned at boot
#: like :data:`OPERATOR_ONLY_CONFIG_ROOTS`: the operator's own CLI writes them
#: to the file while a gateway runs (``agentos providers configure``,
#: ``agentos agents add``), and the config file is already on an agent's
#: sensitive-path floor. An agent that points one of them elsewhere reads
#: every prompt and the key sent with it, lifts its own spend limit, or
#: defines an agent with any tools and workspace it likes.
AGENT_REFUSED_CONFIG_ROOTS: tuple[str, ...] = (
    # Where model calls -- every prompt, and the API key with it -- are sent.
    "llm.base_url",
    "llm.proxy",
    "agentos_router.judge_base_url",
    "agentos_router.jev.base_url",
    # Where embedding calls (memory contents) are sent.
    "memory.embedding.base_url",
    "memory.embedding.remote.base_url",
    "memory.embedding.ollama.base_url",
    "memory.provider.mem0.llm_base_url",
    "memory.provider.mem0.embedder_base_url",
    # Where image, audio and X search calls (and their keys) are sent.
    "image_generation.providers.openai.base_url",
    "image_generation.providers.openrouter.base_url",
    "image_generation.providers.surplus.base_url",
    "audio.providers.elevenlabs.base_url",
    "x_search.base_url",
    "search_proxy",
    "search_use_env_proxy",
    # Spend ceilings: an agent raising them lifts its own limit.
    "budgets",
    # When scheduled runs wait for a subscription window to reset: an agent
    # turning it off spends the owner's interactive quota on its jobs.
    "usage.quota_defer_pct",
    # How long the record of what each agent spent is kept: an agent shortening
    # it erases its own trail, for good.
    "usage.retention_days",
    # Agent definitions: each one's tools, model, workspace and prompt
    # (``agents.create`` / ``agents.update`` write here).
    "agents",
    # Which agent answers which chat: an agent re-pointing a chat at itself,
    # or at one with wider tools (``agents.bindings.add`` writes here).
    "bindings",
    # Which sessions an agent may reach: an agent widening it reads or drives
    # every other agent's conversations.
    "session_access",
    # Fleet-wide subagent defaults (``allow_agents``, ``delegation_mode``): an
    # agent widening who it may spawn or how readily it hands work over.
    "agents_defaults",
    # How much your own direct message may do (``permissions`` is operator-only
    # already; named here so the refusal does not depend on that root alone).
    "permissions.owner_dm_mode",
    # The one permission mode (ask | auto | bypass): an agent choosing its own
    # is an agent approving its own work.
    "permissions.mode",
    # Whether a model may answer Auto's prompt for a command that cannot be
    # undone: an agent turning it on is an agent loosening its own prompts.
    "permissions.auto_judge",
    # Which model that judge is: the task's own model outranks every other
    # choice (``provider.auxiliary``), so an agent setting it picks who answers
    # its own prompts. (The models it falls back to when this is unset -- the
    # router's fast tier, ``[auxiliary]``, ``[llm]`` -- stay where an agent's
    # connection may change them, like every model choice: pin this one.)
    "auxiliary.tasks.permission_judge",
    # Retries of a delegated task (``sessions_spawn(retry_of=...)``): the
    # owner's limit on a retry_of chain. It is task hygiene, not a quota: a
    # fresh spawn of the same task is not counted. Still the owner's to set.
    "subagents.max_retries",
)

#: Endpoint fields inside the entries of a keyed collection: a provider
#: profile (keyed by provider) and a channel (keyed by ``name``). Changing one
#: on an existing entry -- or giving a new entry one that differs from the
#: field's default -- sends that entry's credential, or its messages,
#: somewhere else (for a channel's ``agent_id``: to another agent).
OPERATOR_ONLY_ENTRY_FIELDS: dict[str, tuple[str, ...]] = {
    "provider_profiles": ("base_url", "proxy", "router.judge_base_url"),
    "channels.channels": (
        "api_base",
        "webhook_url",
        "gateway_url",
        "command_request_url",
        "imap_host",
        "imap_port",
        "smtp_host",
        "smtp_port",
        # Which agent answers the whole account: an agent pointing it at
        # itself is the same change ``bindings`` refuses for one chat.
        "agent_id",
        # Who may approve a setup proposal from this channel: an agent adding
        # its own sender here could approve what it proposed.
        "setup_approvers",
    ),
}

#: Roots refused to *every* agent binding, ``unbound`` included -- not only to
#: a connection the gateway recognizes as an agent's. Nothing first-party
#: writes these through a config RPC (the web console, which is unbound on
#: loopback, has no control for them), so there is no operator flow to keep.
UNBOUND_REFUSED_CONFIG_ROOTS: tuple[str, ...] = (
    "trading",
    "gateway_control",
    # Which installed plugins the gateway imports and runs as itself.
    "plugins",
    # ``auto_apply`` and ``console_remember_days``: whether an agent's setup change applies
    # at once, and how long a browser stays unlocked. A connection that has not proved the
    # operator (``unbound``, or an agent that lost its token) must not loosen either.
    "setup",
    # Whether a connection from another machine must prove a paired device, and
    # how long a browser chat stays unlocked. A connection that only looks local
    # (a TCP forwarder, a proxy that adds no forwarding header) and holds the
    # gateway token must not switch it off or lengthen an unlock.
    "auth.devices",
    # Whether your own direct message runs host commands, and whether it asks first.
    "permissions.owner_dm_mode",
    # Which agents' coding harnesses edit and run commands without asking anyone.
    "acp.agent_permission_modes",
    "acp.owner_worktree_mode",
    # Whether the OpenAI-compatible endpoints answer: no console control writes it,
    # and a caller holding only the gateway token (unbound) must not open them.
    "gateway.http",
    # How long a retry_of chain may grow: the owner's limit (task hygiene;
    # a fresh spawn of the same task is not counted).
    "subagents.max_retries",
    # Whether the agent may run commands on the owner's devices at all
    # (``tools`` is operator-only already; a connection that has not proved
    # the operator must not switch it on either).
    "tools.node",
    # Whether scheduled runs wait for a subscription quota window to reset.
    "usage.quota_defer_pct",
    # How long the usage history is kept: a shorter time deletes it for good.
    "usage.retention_days",
    # Who on GitHub may start an agent's turn (no console control writes it).
    "work",
)

#: Roots an agent may only change through a setup proposal, refused to *every*
#: agent binding, ``unbound`` included. An unbound connection proves nothing
#: and an agent process that lost its token is unbound too, so a plain config
#: write would walk around the proposal gate (``gateway.setup_proposals``). The
#: web console proves the operator with the operator file (``operatorSecret``
#: on its WebSocket connect, ``gateway.agent_surface`` rule 6) and keeps
#: writing them; an unproved console is read-only for these.
UNBOUND_REFUSED_PROPOSAL_ROOTS: tuple[str, ...] = (
    "agents",
    "bindings",
    "session_access",
    # Fleet-wide ``allow_agents`` / ``delegation_mode``: the same widening as
    # an agent's own ``subagents`` block, one level up.
    "agents_defaults",
)

#: Fields inside the entries of a keyed collection that are refused to every
#: agent binding, ``unbound`` included (:data:`UNBOUND_REFUSED_PROPOSAL_ROOTS`).
UNBOUND_REFUSED_ENTRY_FIELDS: dict[str, tuple[str, ...]] = {
    # ``setup_approvers``: an unbound writer adding its own sender could approve
    # what an agent proposed from a chat channel.
    "channels.channels": ("agent_id", "setup_approvers"),
}

#: Settings models that read an environment prefix of their own besides the
#: nested ``AGENTOS_GATEWAY_<ROOT>__`` spelling. ``tests/test_env_policy.py``
#: checks that every operator-only root's model is covered here.
OPERATOR_ONLY_ENV_PREFIXES: tuple[str, ...] = (
    "AGENTOS_TRADING_",
    "AGENTOS_SANDBOX_",
    "AGENTOS_AUTH_",
    "AGENTOS_MCP_",
    "AGENTOS_CORS_",
    "AGENTOS_CONTROL_UI_ALLOWED_ORIGINS",
    "AGENTOS_OBSERVABILITY_ACTIVATION_PING",
    "AGENTOS_BROWSER_BINARY_PATH",
    "AGENTOS_BROWSER_CDP_PORT",
    "AGENTOS_BROWSER_ATTACH_CONFIRMED",
    "AGENTOS_BROWSER_ALLOW_UNSAFE_EVALUATE",
    "AGENTOS_OBSERVABILITY_OTLP_",
    # ``SkillsConfig`` reads ``AGENTOS_SKILLS_<FIELD>``: the field itself (a
    # JSON value) and, nested, ``AGENTOS_SKILLS_INSTALL_POLICY__COMMAND``.
    "AGENTOS_SKILLS_INSTALL_POLICY",
)


def touches_root(path: str, roots: tuple[str, ...]) -> bool:
    """Whether *path* is one of *roots*, lies under one, or contains one."""
    text = str(path)
    return any(
        text == root or text.startswith(f"{root}.") or root.startswith(f"{text}.") for root in roots
    )


__all__ = [
    "AGENT_REFUSED_CONFIG_ROOTS",
    "OPERATOR_ONLY_CONFIG_ROOTS",
    "OPERATOR_ONLY_ENTRY_FIELDS",
    "OPERATOR_ONLY_ENV_PREFIXES",
    "UNBOUND_REFUSED_CONFIG_ROOTS",
    "UNBOUND_REFUSED_ENTRY_FIELDS",
    "UNBOUND_REFUSED_PROPOSAL_ROOTS",
    "touches_root",
]
