"""How the black-box suite treats each method the consoles require.

Every name in the consoles' required-method lists (see
:func:`required_methods`) is in exactly one of three places, and
``test_bb_read_methods.py`` fails when a name is in none:

- :data:`READS`: the handler was read and found to change no state and dial
  no non-loopback host when called with ``{}`` on a fresh gateway (many
  reject bare params before doing any work). The value is the outcome
  observed for ``{}``: ``"ok"``, or the ``error.code`` it answers with. The
  test fails when a read stops answering that way, so a removed, renamed or
  newly failing read is caught.
- :data:`SKIPPED`: read-looking methods kept out, each with the reason.
- :data:`NOT_CALLED`: methods that change state, subscribe, run a turn,
  reach the network or reveal a secret.

The sets are a snapshot made by reading handlers by hand. A method added to
a required list must be classified here before the suite passes.

``models.list`` and ``providers.status`` reach the configured provider; in
this suite that is the loopback stub model and the provider is not a CLI
one, so they stay off the network and spawn nothing. The trading engine and
its sync loop start at boot, not on the first call; with safe mode on, the
first ``trading.status``/``trading.history``/``wallet.*`` call would create
the ledger database and start the sync instead. The net guard fails the test
if any of this ever dials out.
"""

from __future__ import annotations

import re
from pathlib import Path

OK = "ok"
INVALID = "INVALID_REQUEST"

READS: dict[str, str] = {
    # Gateway, auth, config
    "health": OK,
    "status": OK,
    "last-heartbeat": OK,
    "auth.status": OK,
    "config.get": OK,
    "config.schema": OK,
    "config.snapshot": OK,
    "config.parse": INVALID,  # rejects {} before parsing
    "commands.list_for_surface": OK,
    "onboarding.catalog": OK,
    "onboarding.status": OK,
    "env.list": OK,
    "logs.status": OK,
    "logs.tail": OK,
    "updates.status": OK,
    "operator.session.list": "operator.operator_required",  # a token client is not the owner
    "devices.list": "devices.operator_required",
    "setup.approvers.list": "setup.operator_required",
    "setup.proposals.get": INVALID,  # rejects {} before the expiry sweep
    "setup.proposals.code": "setup.operator_required",  # refused before a code is minted
    "learning.preferences.list": "learning.operator_required",  # owner-only review
    "push.web.vapid_public_key": OK,  # boot already created the key; this reads it
    # Sessions and chat
    "sessions.list": OK,
    "sessions.preview": OK,
    "sessions.questions": OK,
    "sessions.resolve": INVALID,
    "sessions.children": INVALID,
    "sessions.diff_notes.get": INVALID,
    "chat.history": OK,
    "chat.entry": INVALID,
    "chat.unlock.status": INVALID,
    "checkpoints.diff": INVALID,  # rejects {} before any git work
    "checkpoints.summary": INVALID,
    "router.hold.get": INVALID,
    "activity.inbox": OK,
    "tasks.active": OK,
    "work.change.diff": INVALID,  # rejects {} before any git work
    "work.change.get": INVALID,
    "work.events": OK,
    "work.status": OK,
    "work.tickets": OK,
    "approval.list": OK,
    "activity.timeline": OK,
    "artifacts.download": INVALID,  # rejects {} before minting a grant
    # Agents, models, tools, skills, channels, integrations
    "agents.list": OK,
    "models.list": OK,  # GET /models on the stub
    "providers.status": OK,
    "providers.probe": INVALID,  # rejects {} before any request
    "tools.search_provider": OK,
    "skills.list": OK,  # may write its snapshot cache (scratch dir)
    "skills.search": INVALID,  # rejects {} before any registry request
    "cron.list": OK,
    "cron.runs": INVALID,
    "cron.runOutput": INVALID,
    "channels.status": OK,
    "channels.pairing.list": OK,  # no channel is configured: no pairing store is read
    "channels.deliveryTargets": OK,  # same: no pairing channel configured
    "acp.sessions": OK,
    "acp.status": INVALID,
    "mcp.status": OK,
    "browser.status": INVALID,  # the browser three reject {} before agent-browser runs
    "browser.history": INVALID,
    "browser.snapshot": INVALID,
    # Memory and workspace
    "memory.curated.get": OK,
    "memory.knowledge_base.list": OK,
    "memory.list": OK,
    "memory.recall.status": OK,
    "memory.search": INVALID,  # rejects {} before any embedding call
    "memory.show": INVALID,
    "workspace.files.list": OK,
    "workspace.files.read": INVALID,  # details.code workspace.not_a_file
    "workspace.files.resolve": OK,
    "workspace.files.download": INVALID,  # details.code workspace.unsupported
    # Usage
    "usage.cost": OK,
    "usage.daily": OK,
    "usage.quota": OK,
    "usage.status": OK,
    # Trading and wallets: ledger/vault reads, or {} refused before the service
    "trading.status": OK,
    "trading.limits": "wallet.not_initialized",
    "trading.history": OK,
    "trading.approvals.list": OK,
    "trading.orders.list": OK,
    "trading.orders.get": INVALID,
    "trading.bracket.get": "trading.bracket.invalid",
    "trading.dca.get": "trading.dca.invalid",
    "trading.trigger.get": "trading.trigger.invalid",
    "trading.markets": "trading.invalid",
    "trading.chart": INVALID,
    "trading.decode": INVALID,
    "trading.quote": INVALID,
    "trading.bridge.quote": INVALID,
    "trading.tokens.search": INVALID,
    "trading.tokens.resolve": INVALID,
    "trading.lp.pool": INVALID,
    "trading.lp.position": INVALID,
    "trading.lp.ranges": INVALID,
    "wallet.list": OK,
    "wallet.status": OK,
}

_FLOWS = "builds the flow service first: creates the flows dir and DB, may fetch a catalog"
_PRICED = "prices each entry through the price service over HTTP"

SKIPPED: dict[str, str] = {
    "chat.suggestNext": "asks the model for a suggestion (a model call, not a read)",
    "doctor.status": (
        "runs every doctor collector (deep memory, sandbox, browser), not all audited; "
        "with channels or a CLI provider configured it also takes the pairing lock "
        "and runs the CLI's --version"
    ),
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

NOT_CALLED: frozenset[str] = frozenset(
    {
        "acp.cancel",
        "acp.close",
        "activity.mark_read",
        "agents.create",
        "agents.delete",
        "agents.files.set",
        "agents.update",
        "auth.xai.login.poll",
        "auth.xai.login.start",
        "auth.xai.logout",
        "browser.navigate",
        "browser.start",
        "browser.tabs.select",
        "channels.pairing.approve",
        "channels.pairing.deny",
        "channels.pairing.revoke",
        "channels.restart",
        "chat.abort",
        "chat.lock",
        "chat.send",
        "chat.thinking",
        "chat.unlock",
        "config.apply",
        "config.patch",
        "config.patch.safe",
        "config.set",
        "cron.add",
        "cron.create",
        "cron.remove",
        "cron.run",
        "cron.subscribe",
        "cron.unsubscribe",
        "cron.update",
        "devices.challenge",
        "devices.enroll.complete",
        "devices.pair.mint",
        "devices.revoke",
        "devices.session.create",
        "env.import",
        "env.reveal",
        "env.set",
        "env.unset",
        "flows.create",
        "flows.delete",
        "flows.import_png",
        "flows.restore",
        "flows.run",
        "flows.save",
        "flows.stop",
        "flows.upload",
        "gateway.restart",
        "learning.preferences.update",
        "mcp.connect",
        "mcp.disconnect",
        "mcp.oauth.clear",
        "mcp.oauth.complete",
        "mcp.oauth.start",
        "memory.curated.add",
        "memory.curated.remove",
        "memory.curated.replace",
        "memory.forget",
        "memory.index",
        "memory.knowledge_base.ingest",
        "memory.knowledge_base.remove",
        "onboarding.audio.configure",
        "onboarding.channel.disable",
        "onboarding.channel.enable",
        "onboarding.channel.probe",
        "onboarding.channel.remove",
        "onboarding.channel.upsert",
        "onboarding.imageGeneration.configure",
        "onboarding.memory_embedding.configure",
        "onboarding.provider.configure",
        "onboarding.router.configure",
        "onboarding.search.configure",
        "onboarding.x_search.configure",
        "operator.session.forget",
        "operator.session.remember",
        "operator.session.revoke",
        "operator.unlock.redeem",
        "push.web.subscribe",
        "push.web.unsubscribe",
        "router.hold.clear",
        "router.hold.set",
        "search.query",
        "sessions.contextCompact",
        "sessions.create",
        "sessions.delete",
        "sessions.diff_notes.set",
        "sessions.messages.subscribe",
        "sessions.messages.unsubscribe",
        "sessions.patch",
        "sessions.pin",
        "sessions.rename",
        "sessions.reset",
        "sessions.subscribe",
        "sessions.unsubscribe",
        "setup.proposals.approve",
        "setup.proposals.deny",
        "setup.proposals.revert",
        "skills.deps.install",
        "skills.install",
        "skills.uninstall",
        "skills.update",
        "trading.allowances.revoke",
        "trading.bracket.approve",
        "trading.bracket.create",
        "trading.bracket.fire",
        "trading.bracket.pause",
        "trading.bracket.reject",
        "trading.bracket.resume",
        "trading.bracket.stop",
        "trading.bridge.create",
        "trading.dca.approve",
        "trading.dca.create",
        "trading.dca.pause",
        "trading.dca.reject",
        "trading.dca.resume",
        "trading.dca.run",
        "trading.dca.stop",
        "trading.dca.update",
        "trading.lp.add",
        "trading.lp.collect",
        "trading.lp.remove",
        "trading.orders.approve",
        "trading.orders.batch",
        "trading.orders.reject",
        "trading.send",
        "trading.swap",
        "trading.sync",
        "trading.tokens.hide",
        "trading.trigger.approve",
        "trading.trigger.create",
        "trading.trigger.fire",
        "trading.trigger.pause",
        "trading.trigger.reject",
        "trading.trigger.resume",
        "trading.trigger.stop",
        "trading.unwrap",
        "updates.apply",
        "updates.verifyData",
        "wallet.changePassword",
        "wallet.create",
        "wallet.createBatch",
        "wallet.export",
        "wallet.exportBatch",
        "wallet.import",
        "wallet.importBatch",
        "wallet.lock",
        "wallet.remove",
        "wallet.removeBatch",
        "wallet.rename",
        "wallet.setPrimary",
        "wallet.setUnlockMode",
        "wallet.setup",
        "wallet.unlock",
        "work.change.approve",
        "work.change.discard",
        "work.change.revise",
        "work.stop",
    }
)

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUIRED_LISTS = {
    "web": (REPO_ROOT / "frontend" / "src" / "lib" / "required-methods.ts", "REQUIRED_METHODS"),
    "desktop": (
        REPO_ROOT / "desktop" / "src" / "renderer" / "src" / "lib" / "required-methods.ts",
        "DESKTOP_REQUIRED_METHODS",
    ),
}
_STRING = re.compile(r"""['"]([^'"\n]+)['"]""")


def required_methods(label: str) -> list[str]:
    """Names in one console's required-method array.

    The same parse as ``tests/test_console_required_methods.py``, which this
    suite cannot import (it imports ``agentos``).
    """
    path, name = REQUIRED_LISTS[label]
    source = path.read_text(encoding="utf-8")
    match = re.search(rf"export const {name}\b[^=]*=\s*\[(?P<body>.*?)\]", source, re.DOTALL)
    assert match, f"{name} array not found in {path.name}"
    return _STRING.findall(re.sub(r"//[^\n]*", "", match.group("body")))


REQUIRED = frozenset(required_methods("web")) | frozenset(required_methods("desktop"))
