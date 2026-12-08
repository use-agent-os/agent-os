"""Which console-required methods the black-box suite calls as safe reads.

:data:`READS` are methods whose handlers were read and found to change no
state and dial no non-loopback host when called with ``{}`` on a fresh
gateway (many reject bare params before doing any work). :data:`SKIPPED`
are read-looking methods kept out, with the reason. Methods that are plainly
mutations (create, set, delete, run, ...) are in neither set.

``models.list`` and ``providers.status`` reach the configured provider; in
this suite that is the loopback stub model and the provider is not a CLI
one, so they stay off the network and spawn nothing. The net guard fails the
test if that ever changes.
"""

from __future__ import annotations

READS: frozenset[str] = frozenset(
    {
        # Gateway, auth, config
        "health",
        "status",
        "last-heartbeat",
        "auth.status",
        "config.get",
        "config.schema",
        "config.snapshot",
        "config.parse",  # rejects {} before parsing
        "commands.list_for_surface",
        "onboarding.catalog",
        "onboarding.status",
        "env.list",
        "logs.status",
        "logs.tail",
        "updates.status",
        "operator.session.list",
        "devices.list",
        "setup.approvers.list",
        "setup.proposals.get",  # rejects {} before the expiry sweep
        "setup.proposals.code",  # rejects {} before a code is minted
        # Sessions and chat
        "sessions.list",
        "sessions.preview",
        "sessions.questions",
        "sessions.resolve",
        "sessions.children",
        "sessions.diff_notes.get",
        "chat.history",
        "chat.entry",
        "chat.unlock.status",
        "checkpoints.diff",  # rejects {} before any git work
        "checkpoints.summary",
        "router.hold.get",
        "activity.inbox",
        "approval.list",
        "artifacts.download",  # rejects {} before minting a grant
        # Agents, models, tools, skills, integrations
        "agents.list",
        "models.list",
        "providers.status",
        "providers.probe",  # rejects {} before any request
        "tools.search_provider",
        "skills.list",
        "skills.search",  # rejects {} before any registry request
        "projects.list",
        "cron.list",
        "cron.runs",
        "cron.runOutput",
        "channels.status",
        "acp.sessions",
        "acp.status",
        "mcp.status",
        "browser.status",  # the browser three reject {} before agent-browser runs
        "browser.history",
        "browser.snapshot",
        # Memory and workspace
        "memory.curated.get",
        "memory.knowledge_base.list",
        "memory.list",
        "memory.recall.status",
        "memory.search",  # rejects {} before any embedding call
        "memory.show",
        "workspace.files.list",
        "workspace.files.read",
        "workspace.files.resolve",
        "workspace.files.download",
        # Usage
        "usage.cost",
        "usage.daily",
        "usage.quota",
        "usage.status",
        # Trading and wallets: ledger/vault reads, or {} refused before the service
        "trading.status",
        "trading.limits",
        "trading.history",
        "trading.orders.list",
        "trading.orders.get",
        "trading.bracket.get",
        "trading.dca.get",
        "trading.trigger.get",
        "trading.markets",
        "trading.chart",
        "trading.decode",
        "trading.quote",
        "trading.bridge.quote",
        "trading.tokens.search",
        "trading.tokens.resolve",
        "trading.lp.pool",
        "trading.lp.position",
        "trading.lp.ranges",
        "wallet.list",
        "wallet.status",
    }
)

_FLOWS = "builds the flow service first: creates the flows dir and DB, may fetch a catalog"
_PRICED = "prices each entry through the price service over HTTP"

SKIPPED: dict[str, str] = {
    "channels.deliveryTargets": "pairing-store snapshot takes a lock file and rewrites pending",
    "channels.pairing.list": "pairing-store snapshot takes a lock file and rewrites pending",
    "chat.suggestNext": "asks the model for a suggestion (a model call, not a read)",
    "doctor.status": "takes the pairing lock; may spawn a CLI provider's --version",
    "flows.list": _FLOWS,
    "flows.get": _FLOWS,
    "flows.models": _FLOWS,
    "flows.nodes": _FLOWS,
    "flows.revisions": _FLOWS,
    "flows.run.get": _FLOWS,
    "flows.runs": _FLOWS,
    "flows.estimate": _FLOWS,
    "flows.validate": _FLOWS,
    "flows.media": _FLOWS,
    "push.web.vapid_public_key": "first call generates and writes the VAPID key file",
    "setup.proposals.list": "its expiry sweep updates rows and can broadcast",
    "updates.check": "asks PyPI when a check is due and writes the notice state",
    "trading.allowances.list": "scans Approval logs over chain RPC",
    "trading.network": "reads head block and gas over chain RPC",
    "trading.probe": "probes the swap route over HTTP",
    "trading.portfolio": _PRICED,
    "trading.bracket.list": _PRICED,
    "trading.dca.list": _PRICED,
    "trading.trigger.list": "prices triggers and reads balances over HTTP and chain RPC",
    "trading.lp.book": "starts a background chain refresh when the cache is stale",
    "trading.lp.positions": "reads positions over chain RPC",
    "wallet.balances": "prices balances over HTTP and may write the ledger",
}
