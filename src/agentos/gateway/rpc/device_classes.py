"""What a paired device's connection may call, method by method.

Every RPC method is in exactly one class per kind of device connection:

* ``session``: the device's proof at connect is enough.
* ``signed``: each request must carry the device's signature over the request
  itself (``gateway.signed_requests``); the dispatcher checks it before the
  handler runs.
* ``refused``: never, from this kind of connection.

The tables name every method. There are no wildcards and no defaults: a
method in no table is refused to a device connection, so a new RPC cannot
reach a paired device by being forgotten here. ``validate_device_classes``
(run where the registry is validated, and in the tests) fails when the
registry and a table disagree.

``device`` is a desktop app or a CLI that signed the handshake with its own
key (``operator_via == "device"``). It stands where the gateway token from
another machine stood before devices were required, so it may call what
that connection could: everything that existed then is ``session``. The
methods that change who the paired devices are came with devices, and are
``signed`` or ``refused``.

``device_session`` is a browser holding a passkey session. Its session alone
reads, chats and moves in the safe direction; everything that spends,
reveals or reconfigures is ``signed`` (see ``_BROWSER_SESSION`` and
``_BROWSER_SIGNED``). A turn it starts unsigned (a chat message, a goal) is
not the operator's own either, so the agent cannot be asked to do what the
session must sign for: every method here that puts a turn on a session takes
its ceiling from ``rpc_sessions.rpc_turn_authority``, and a test walks the
handlers of ``_BROWSER_SESSION`` to hold a new one to it. That ceiling also
caps the turn at Ask: it asks before every edit and command until the chat
is unlocked with a signed ``chat.unlock`` (``gateway.chat_unlock``).

The table is by method name only, never by params: ``config.set`` is one
entry whatever key it writes.
"""

from __future__ import annotations

from typing import Literal

type MethodClass = Literal["session", "signed", "refused"]

#: Every method a ``device`` connection may call with its connect proof alone.
_DEVICE_SESSION: frozenset[str] = frozenset(
    {
        "acp.agents",
        "acp.cancel",
        "acp.close",
        "acp.doctor",
        "acp.sessions",
        "acp.status",
        "activity.inbox",
        "activity.mark_read",
        "activity.timeline",
        "agent",
        "agent.identity.get",
        "agent.wait",
        "agents.bindings.add",
        "agents.bindings.list",
        "agents.bindings.remove",
        "agents.create",
        "agents.delete",
        "agents.files.get",
        "agents.files.list",
        "agents.files.set",
        "agents.list",
        "agents.update",
        "approval.list",
        "artifacts.download",
        "auth.status",
        "auth.xai.login.poll",
        "auth.xai.login.start",
        "auth.xai.logout",
        "browser.history",
        "browser.navigate",
        "browser.snapshot",
        "browser.start",
        "browser.status",
        "browser.tabs.select",
        "channels.deliveryTargets",
        "channels.logout",
        "channels.pairing.approve",
        "channels.pairing.clearPending",
        "channels.pairing.deny",
        "channels.pairing.list",
        "channels.pairing.revoke",
        "channels.restart",
        "channels.start",
        "channels.status",
        "chat.abort",
        "chat.entry",
        "chat.history",
        "chat.inject",
        # No cap to lift on a device's connection: these answer ``applies: false``.
        "chat.lock",
        "chat.send",
        "chat.suggestNext",
        "chat.thinking",
        "chat.unlock",
        "chat.unlock.status",
        "checkpoints.diff",
        "checkpoints.rollback",
        "checkpoints.summary",
        "commands.list_for_surface",
        "config.apply",
        "config.get",
        "config.parse",
        "config.patch",
        "config.patch.safe",
        "config.reload",
        "config.schema",
        "config.schema.lookup",
        "config.set",
        "config.snapshot",
        "cron.add",
        "cron.create",
        "cron.list",
        "cron.remove",
        "cron.run",
        "cron.runOutput",
        "cron.runs",
        "cron.status",
        "cron.subscribe",
        "cron.unsubscribe",
        "cron.update",
        "devices.challenge",
        "node.describe",
        # A dangerous command is refused in the handler unless the operator
        # is on the gateway's own machine, which a paired device is not.
        "node.invoke",
        # A node's answer on its own connection; the Node surface only.
        "node.invoke.result",
        "node.list",
        "node.pair.list",
        "node.pair.reject",
        "node.pair.remove",
        "devices.list",
        "devices.revoke",
        "devices.session.create",
        "devices.session.revoke",
        "diagnostics.set",
        "diagnostics.status",
        "doctor.memory.status",
        "doctor.status",
        "plugins.list",
        "env.import",
        "env.list",
        "env.reveal",
        "env.set",
        "env.unset",
        "exec.approval.forget",
        "exec.approval.request",
        "exec.approval.resolve",
        "exec.approval.snapshot",
        "exec.approval.waitDecision",
        "exec.approvals.get",
        "exec.approvals.node.get",
        "exec.approvals.node.set",
        "exec.approvals.set",
        "flows.create",
        "flows.delete",
        "flows.estimate",
        "flows.get",
        "flows.import_png",
        "flows.list",
        "flows.media",
        "flows.models",
        "flows.nodes",
        "flows.restore",
        "flows.revisions",
        "flows.run",
        "flows.run.get",
        "flows.runs",
        "flows.save",
        "flows.stop",
        "flows.upload",
        "flows.validate",
        "gateway.identity.get",
        "gateway.restart",
        "gateway.status",
        "goal.command",
        "goal.get",
        "health",
        "last-heartbeat",
        # Reads the owner's learned preferences; deciding one is signed.
        "learning.preferences.list",
        "logs.status",
        "logs.tail",
        "logs.trace",
        "mcp.connect",
        "mcp.disconnect",
        "mcp.oauth.clear",
        "mcp.oauth.complete",
        "mcp.oauth.start",
        "mcp.status",
        "memory.curated.add",
        "memory.curated.batch",
        "memory.curated.get",
        "memory.curated.remove",
        "memory.curated.replace",
        "memory.forget",
        "memory.index",
        "memory.knowledge_base.ingest",
        "memory.knowledge_base.list",
        "memory.knowledge_base.remove",
        "memory.list",
        "memory.raw_fallbacks.list",
        "memory.raw_fallbacks.show",
        "memory.recall.set",
        "memory.recall.status",
        "memory.search",
        "memory.show",
        "models.list",
        "onboarding.audio.configure",
        "onboarding.catalog",
        "onboarding.channel.disable",
        "onboarding.channel.enable",
        "onboarding.channel.probe",
        "onboarding.channel.remove",
        "onboarding.channel.upsert",
        "onboarding.imageGeneration.configure",
        "onboarding.memory_embedding.configure",
        "onboarding.provider.configure",
        "onboarding.router.catalog",
        "onboarding.router.configure",
        "onboarding.search.configure",
        "onboarding.status",
        "onboarding.x_search.configure",
        "operator.session.forget",
        "operator.session.list",
        "operator.session.remember",
        "operator.session.revoke",
        "operator.session.revoke_all",
        "operator.unlock.mint",
        "operator.unlock.redeem",
        "permissions.chat",
        "plugin.approval.request",
        "plugin.approval.resolve",
        "plugin.approval.waitDecision",
        "providers.probe",
        "providers.status",
        "push.web.subscribe",
        "push.web.unsubscribe",
        "push.web.vapid_public_key",
        "router.hold.clear",
        "router.hold.get",
        "router.hold.set",
        "search.query",
        "search.status",
        "secrets.reload",
        "secrets.resolve",
        "send",
        "sessions.abort",
        "sessions.children",
        "sessions.compact",
        "sessions.contextCompact",
        "sessions.create",
        "sessions.delete",
        "sessions.diff_notes.get",
        "sessions.diff_notes.set",
        "sessions.get",
        "sessions.list",
        "sessions.messages.subscribe",
        "sessions.messages.unsubscribe",
        "sessions.patch",
        "sessions.pin",
        "sessions.preview",
        "sessions.questions",
        "sessions.rename",
        "sessions.reset",
        "sessions.resolve",
        "sessions.send",
        "sessions.subscribe",
        "sessions.truncate",
        "sessions.unsubscribe",
        "set-heartbeats",
        "setup.approvers.list",
        "setup.proposals.approve",
        "setup.proposals.code",
        "setup.proposals.deny",
        "setup.proposals.get",
        "setup.proposals.list",
        "setup.proposals.revert",
        "skills.bins",
        "skills.deps.install",
        "skills.get",
        "skills.install",
        "skills.list",
        "skills.search",
        "skills.status",
        "skills.uninstall",
        "skills.update",
        "status",
        "system-event",
        "system-presence",
        "tasks.active",
        "tools.catalog",
        "tools.effective",
        "tools.search_provider",
        "trading.allowances.list",
        "trading.allowances.revoke",
        "trading.approvals.list",
        "trading.bracket.create",
        "trading.bracket.fire",
        "trading.bracket.get",
        "trading.bracket.list",
        "trading.bracket.pause",
        "trading.bracket.reject",
        "trading.bracket.stop",
        "trading.bridge.create",
        "trading.bridge.quote",
        "trading.bridge.routes",
        "trading.bridge.status",
        "trading.chart",
        "trading.dca.create",
        "trading.dca.get",
        "trading.dca.list",
        "trading.dca.pause",
        "trading.dca.reject",
        "trading.dca.run",
        "trading.dca.stop",
        "trading.decode",
        "trading.history",
        "trading.limits",
        "trading.lot.setCost",
        "trading.lp.add",
        "trading.lp.book",
        "trading.lp.collect",
        "trading.lp.pool",
        "trading.lp.position",
        "trading.lp.positions",
        "trading.lp.ranges",
        "trading.lp.remove",
        "trading.markets",
        "trading.network",
        "trading.orders.batch",
        "trading.orders.get",
        "trading.orders.list",
        "trading.orders.reject",
        "trading.orders.wait",
        "trading.portfolio",
        "trading.probe",
        "trading.quote",
        "trading.send",
        "trading.status",
        "trading.swap",
        "trading.sync",
        "trading.tokens.hide",
        "trading.tokens.resolve",
        "trading.tokens.search",
        "trading.trigger.create",
        "trading.trigger.fire",
        "trading.trigger.get",
        "trading.trigger.list",
        "trading.trigger.pause",
        "trading.trigger.reject",
        "trading.trigger.stop",
        "trading.unwrap",
        "updates.apply",
        "updates.check",
        "updates.status",
        "updates.verifyData",
        "usage.cost",
        "usage.daily",
        "usage.quota",
        "usage.status",
        "wake",
        "wallet.balances",
        "wallet.changePassword",
        "wallet.create",
        "wallet.createBatch",
        "wallet.import",
        "wallet.importBatch",
        "wallet.list",
        "wallet.lock",
        "wallet.remove",
        "wallet.removeBatch",
        "wallet.rename",
        "wallet.setPrimary",
        "wallet.setUnlockMode",
        "wallet.setup",
        "wallet.status",
        "wallet.unlock",
        "work.change.diff",
        "work.change.discard",
        "work.change.get",
        "work.change.revise",
        "work.events",
        "work.status",
        "work.stop",
        "work.tickets",
        "workspace.files.download",
        "workspace.files.list",
        "workspace.files.read",
        "workspace.files.resolve",
    }
)

#: Each request must carry the device's signature (``gateway.signed_requests``).
#: These are the commands that release money or a key, or widen who may ask:
#: approving a parked order or a proposed standing order, resuming or
#: re-terming one that is running, exporting a private key, and pairing
#: another device. The safe direction never needs a signature: reject,
#: pause, stop, ``wallet.lock`` and revoking a device are ``session``, so a
#: connection someone else got hold of can only interrupt.
#:
#: Orders typed at the desk (``trading.swap`` and the like) are ``session``
#: here: the connection was proved by a key the window cannot reach.
_DEVICE_SIGNED: frozenset[str] = frozenset(
    {
        "devices.pair.mint",
        # Turns on learning, or changes what reaches the owner's system context.
        "learning.preferences.update",
        "trading.bracket.approve",
        "trading.bracket.resume",
        "trading.dca.approve",
        "trading.dca.resume",
        "trading.dca.update",
        "trading.orders.approve",
        "trading.trigger.approve",
        "trading.trigger.resume",
        "wallet.export",
        "wallet.exportBatch",
        # Publishes an agent's change of the code under the owner's yes.
        "work.change.approve",
    }
)

#: Pairing requests come from unpaired clients and only the host decides them.
#: Approving what a node may be asked to run (``node.pair.approve``) is decided on the gateway's own
#: machine for now; rejecting and removing only take away, and are ``session``.
#: Enabled plugin handlers run with gateway authority and are local-owner only.
_DEVICE_REFUSED: frozenset[str] = frozenset(
    {
        "devices.enroll.complete",
        "devices.pair.approve",
        "devices.pair.list",
        "devices.pair.reject",
        "devices.pair.request",
        "devices.token.revoke",
        "devices.token.rotate",
        "node.pair.approve",
        "plugins.call",
    }
)

#: What a browser's passkey session may call with the session alone
#: (``operator_via == "device_session"``). A browser is a weaker place than a
#: desktop app: its session is a cookie, and a page that got a script into
#: the console would ride it. So the session by itself reads (never a secret),
#: chats, works in the operator's own workspace (sessions, memory,
#: flows), and moves in the safe direction: reject, pause, stop, lock, revoke,
#: disconnect.
_BROWSER_SESSION: frozenset[str] = frozenset(
    {
        "acp.agents",
        "acp.cancel",
        "acp.close",
        "acp.doctor",
        "acp.sessions",
        "acp.status",
        "activity.inbox",
        "activity.mark_read",
        "activity.timeline",
        "agent",
        "agent.identity.get",
        "agent.wait",
        "agents.bindings.list",
        "agents.files.get",
        "agents.files.list",
        "agents.list",
        "approval.list",
        "artifacts.download",
        "auth.status",
        # Polls a login that ``auth.xai.login.start`` began, and that one is
        # signed. A poll every few seconds must not put a signing sheet in
        # front of the user each time: a sheet nobody asked for teaches
        # tapping Confirm.
        "auth.xai.login.poll",
        "auth.xai.logout",
        "browser.history",
        "browser.navigate",
        "browser.snapshot",
        "browser.start",
        "browser.status",
        "browser.tabs.select",
        "channels.deliveryTargets",
        "channels.logout",
        "channels.pairing.clearPending",
        "channels.pairing.deny",
        "channels.pairing.list",
        "channels.pairing.revoke",
        "channels.status",
        "chat.abort",
        "chat.entry",
        "chat.history",
        # Locking a chat is the safe direction (``gateway.chat_unlock``).
        "chat.lock",
        "chat.send",
        "chat.suggestNext",
        "chat.thinking",
        "chat.unlock.status",
        "checkpoints.diff",
        "checkpoints.summary",
        "commands.list_for_surface",
        "config.get",
        "config.parse",
        "config.patch.safe",
        "config.schema",
        "config.schema.lookup",
        "config.snapshot",
        "cron.list",
        "cron.remove",
        "cron.runOutput",
        "cron.runs",
        "cron.status",
        "cron.subscribe",
        "cron.unsubscribe",
        "devices.challenge",
        "node.describe",
        "node.list",
        "node.pair.list",
        "node.pair.reject",
        "node.pair.remove",
        "devices.list",
        "devices.session.create",
        "devices.session.revoke",
        "diagnostics.status",
        "doctor.memory.status",
        "doctor.status",
        "plugins.list",
        "env.list",
        "exec.approval.forget",
        "exec.approval.request",
        "exec.approval.snapshot",
        "exec.approval.waitDecision",
        "exec.approvals.get",
        "exec.approvals.node.get",
        "flows.create",
        "flows.delete",
        "flows.estimate",
        "flows.get",
        "flows.import_png",
        "flows.list",
        "flows.media",
        "flows.models",
        "flows.nodes",
        "flows.restore",
        "flows.revisions",
        "flows.run",
        "flows.run.get",
        "flows.runs",
        "flows.save",
        "flows.stop",
        "flows.upload",
        "flows.validate",
        "gateway.identity.get",
        "gateway.status",
        "goal.command",
        "goal.get",
        "health",
        "last-heartbeat",
        "learning.preferences.list",
        "logs.status",
        "logs.tail",
        "logs.trace",
        "mcp.disconnect",
        "mcp.status",
        "memory.curated.add",
        "memory.curated.batch",
        "memory.curated.get",
        "memory.curated.remove",
        "memory.curated.replace",
        "memory.forget",
        "memory.index",
        "memory.knowledge_base.ingest",
        "memory.knowledge_base.list",
        "memory.knowledge_base.remove",
        "memory.list",
        "memory.raw_fallbacks.list",
        "memory.raw_fallbacks.show",
        "memory.recall.set",
        "memory.recall.status",
        "memory.search",
        "memory.show",
        "models.list",
        "onboarding.catalog",
        "onboarding.router.catalog",
        "onboarding.status",
        "operator.session.forget",
        "operator.session.list",
        "operator.session.revoke",
        "operator.session.revoke_all",
        "plugin.approval.request",
        "plugin.approval.waitDecision",
        "providers.probe",
        "providers.status",
        "push.web.subscribe",
        "push.web.unsubscribe",
        "push.web.vapid_public_key",
        "router.hold.clear",
        "router.hold.get",
        "router.hold.set",
        "search.query",
        "search.status",
        "send",
        "sessions.abort",
        "sessions.children",
        "sessions.compact",
        "sessions.contextCompact",
        "sessions.create",
        "sessions.delete",
        "sessions.diff_notes.get",
        "sessions.get",
        "sessions.list",
        "sessions.messages.subscribe",
        "sessions.messages.unsubscribe",
        "sessions.pin",
        "sessions.preview",
        "sessions.questions",
        "sessions.rename",
        "sessions.reset",
        "sessions.resolve",
        "sessions.send",
        "sessions.subscribe",
        "sessions.truncate",
        "sessions.unsubscribe",
        "setup.approvers.list",
        "setup.proposals.code",
        "setup.proposals.deny",
        "setup.proposals.get",
        "setup.proposals.list",
        "skills.bins",
        "skills.get",
        "skills.list",
        "skills.search",
        "skills.status",
        "status",
        "system-event",
        "system-presence",
        "tasks.active",
        "tools.catalog",
        "tools.effective",
        "tools.search_provider",
        "trading.allowances.list",
        "trading.approvals.list",
        "trading.bracket.get",
        "trading.bracket.list",
        "trading.bracket.pause",
        "trading.bracket.reject",
        "trading.bracket.stop",
        "trading.bridge.quote",
        "trading.bridge.routes",
        "trading.bridge.status",
        "trading.chart",
        "trading.dca.get",
        "trading.dca.list",
        "trading.dca.pause",
        "trading.dca.reject",
        "trading.dca.stop",
        "trading.decode",
        "trading.history",
        "trading.limits",
        "trading.lp.book",
        "trading.lp.pool",
        "trading.lp.position",
        "trading.lp.positions",
        "trading.lp.ranges",
        "trading.markets",
        "trading.network",
        "trading.orders.batch",
        "trading.orders.get",
        "trading.orders.list",
        "trading.orders.reject",
        "trading.orders.wait",
        "trading.portfolio",
        "trading.quote",
        "trading.status",
        "trading.tokens.resolve",
        "trading.tokens.search",
        "trading.trigger.get",
        "trading.trigger.list",
        "trading.trigger.pause",
        "trading.trigger.reject",
        "trading.trigger.stop",
        "updates.check",
        "updates.status",
        "updates.verifyData",
        "usage.cost",
        "usage.daily",
        "usage.quota",
        "usage.status",
        "wake",
        "wallet.balances",
        "wallet.list",
        "wallet.lock",
        "wallet.status",
        "work.change.diff",
        # Discarding a change is the safe direction: nothing more of it is published.
        "work.change.discard",
        "work.change.get",
        "work.events",
        "work.status",
        "work.stop",
        "work.tickets",
        "workspace.files.download",
        "workspace.files.list",
        "workspace.files.read",
        "workspace.files.resolve",
    }
)

#: Everything else a browser may do needs the passkey for that one request:
#: every trading write and ``wallet.unlock``, vault administration, reads that
#: return a secret, configuration, credentials, agents, skills, schedules,
#: and each approval of something an agent asked for. Unsigned, these answer
#: ``device.signature_required`` to a browser; signed with the passkey, they
#: are verified in ``signed_requests.py``.
_BROWSER_SIGNED: frozenset[str] = frozenset(
    {
        "agents.bindings.add",
        "agents.bindings.remove",
        "agents.create",
        "agents.delete",
        "agents.files.set",
        "agents.update",
        "auth.xai.login.start",
        "channels.pairing.approve",
        "channels.restart",
        "channels.start",
        # Writes a row of any role into a session's transcript, which the
        # operator's next turn reads as its own history.
        "chat.inject",
        # Line notes on a session's changes: "Send notes" puts them in the
        # session as the operator's own message, as chat.inject would.
        "sessions.diff_notes.set",
        # Lets the chat's turns run at the owner's mode instead of Ask, for a while
        # (``gateway.chat_unlock``).
        "chat.unlock",
        "checkpoints.rollback",
        "config.apply",
        "config.patch",
        "config.reload",
        "config.set",
        "cron.add",
        "cron.create",
        "cron.run",
        "cron.update",
        "devices.pair.mint",
        "diagnostics.set",
        "env.import",
        "env.reveal",
        "env.set",
        "env.unset",
        "exec.approval.resolve",
        "exec.approvals.node.set",
        "exec.approvals.set",
        "gateway.restart",
        # Consent to learning, and what an accepted preference adds to the
        # owner's system context.
        "learning.preferences.update",
        "mcp.connect",
        "mcp.oauth.clear",
        "mcp.oauth.complete",
        "mcp.oauth.start",
        # Runs a command on another machine, with what the node was approved for.
        "node.invoke",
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
        "operator.session.remember",
        "operator.unlock.mint",
        "operator.unlock.redeem",
        "permissions.chat",
        "plugin.approval.resolve",
        "secrets.reload",
        "secrets.resolve",
        "sessions.patch",
        "set-heartbeats",
        "setup.proposals.approve",
        "setup.proposals.revert",
        "skills.deps.install",
        "skills.install",
        "skills.uninstall",
        "skills.update",
        "trading.allowances.revoke",
        "trading.bracket.approve",
        "trading.bracket.create",
        "trading.bracket.fire",
        "trading.bracket.resume",
        "trading.bridge.create",
        "trading.dca.approve",
        "trading.dca.create",
        "trading.dca.resume",
        "trading.dca.run",
        "trading.dca.update",
        "trading.lot.setCost",
        "trading.lp.add",
        "trading.lp.collect",
        "trading.lp.remove",
        "trading.orders.approve",
        "trading.probe",
        "trading.send",
        "trading.swap",
        "trading.sync",
        "trading.tokens.hide",
        "trading.trigger.approve",
        "trading.trigger.create",
        "trading.trigger.fire",
        "trading.trigger.resume",
        "trading.unwrap",
        "updates.apply",
        "wallet.changePassword",
        "wallet.create",
        "wallet.createBatch",
        "wallet.export",
        "wallet.exportBatch",
        "wallet.import",
        "wallet.importBatch",
        "wallet.remove",
        "wallet.removeBatch",
        "wallet.rename",
        "wallet.setPrimary",
        "wallet.setUnlockMode",
        "wallet.setup",
        "wallet.unlock",
        # Publishes an agent's change, and starts a run on the text it carries.
        "work.change.approve",
        "work.change.revise",
    }
)

#: Never from a browser session: it is paired already, and a node is approved
#: on the gateway's own machine (see ``_DEVICE_REFUSED``). A node answers an
#: invoke on a connection its device's key signed, which a session is not.
_BROWSER_REFUSED: frozenset[str] = frozenset(
    {
        "devices.enroll.complete",
        "devices.pair.approve",
        "devices.pair.list",
        "devices.revoke",
        "devices.pair.reject",
        "devices.pair.request",
        "devices.token.revoke",
        "devices.token.rotate",
        "node.invoke.result",
        "node.pair.approve",
        "plugins.call",
    }
)

DEVICE_METHOD_CLASSES: dict[str, dict[str, MethodClass]] = {
    "device": {
        **dict.fromkeys(sorted(_DEVICE_SESSION), "session"),
        **dict.fromkeys(sorted(_DEVICE_SIGNED), "signed"),
        **dict.fromkeys(sorted(_DEVICE_REFUSED), "refused"),
    },
    "device_session": {
        **dict.fromkeys(sorted(_BROWSER_SESSION), "session"),
        **dict.fromkeys(sorted(_BROWSER_SIGNED), "signed"),
        **dict.fromkeys(sorted(_BROWSER_REFUSED), "refused"),
    },
}

#: ``operator_via`` values that are a paired device's.
DEVICE_VIAS: frozenset[str] = frozenset({"device", "device_session"})


def device_method_class(method: str, operator_via: str | None) -> MethodClass | None:
    """The class of *method* for a paired device's connection.

    ``None`` when the method is in no table for that kind of connection,
    which the dispatcher treats as refused. Meaningless (and ``None``) for a
    connection that is not a device's.
    """
    if operator_via not in DEVICE_VIAS:
        return None
    return DEVICE_METHOD_CLASSES.get(operator_via, {}).get(method)


def device_refusal(method: str, operator_via: str | None) -> str | None:
    """Why *method* is refused to this connection, or ``None`` when it is not.

    Connections that are not a paired device's are never refused here. A
    ``signed`` method is not refused either: the dispatcher asks for the
    signature.
    """
    if operator_via not in DEVICE_VIAS:
        return None
    method_class = device_method_class(method, operator_via)
    if method_class in ("session", "signed"):
        return None
    if method_class == "refused":
        return f"Method {method} is not available to a paired device"
    return f"Method {method} is not classified for paired devices"


#: How a browser's passkey session meets each HTTP route under ``/api``.
#:
#: Most routes hand their work to an RPC method, and the dispatcher classes
#: that method like any other call (``rpc``). The ones that do the work
#: themselves never reach the dispatcher, so they are classed here, by the
#: same rule as the method tables: ``session`` reads, chats or works in the
#: operator's own workspace; ``signed`` is what a session alone must not do.
#: No HTTP route takes a signed request yet, so a ``signed`` route is refused
#: to a browser session outright. ``pairing`` is how a session comes to exist.
#: ``own`` routes (webhooks, download tickets) are admitted on a credential of their own and
#: never on a device session (``middleware``: the self-authenticated prefixes).
#:
#: A route under ``/api`` that is missing here fails
#: ``tests/test_gateway/test_webauthn_devices.py``: a new route is classed
#: before it ships, as a new RPC method is.
HttpRouteClass = Literal["rpc", "session", "signed", "pairing", "own"]

HTTP_ROUTE_CLASSES: dict[str, HttpRouteClass] = {
    "/api/agents": "rpc",
    "/api/approvals": "rpc",
    "/api/approvals/resolve": "rpc",
    "/api/approvals/settings": "rpc",
    "/api/audio/transcribe": "session",
    "/api/channels/logout": "rpc",
    "/api/channels/status": "rpc",
    "/api/chat": "rpc",
    "/api/chat/history": "rpc",
    "/api/config": "rpc",
    "/api/cron": "rpc",
    # Raising a session's permission mode turns its approvals off: the same
    # decision as approving each of them (``exec.approval.resolve``, signed).
    # Lowering it is the safe direction and is not refused.
    "/api/elevated-mode": "signed",
    "/api/sessions": "rpc",
    "/api/system/status": "session",
    "/api/usage": "rpc",
    "/api/v1/artifacts/download/{conn_id}/{ticket}": "own",
    "/api/v1/artifacts/{artifact_id}": "session",
    "/api/v1/attachments/{sha256}": "session",
    "/api/v1/devices/enroll/complete": "pairing",
    "/api/v1/devices/session/begin": "pairing",
    "/api/v1/devices/session/complete": "pairing",
    "/api/v1/devices/session/end": "pairing",
    "/api/v1/files/upload": "session",
    "/api/v1/hooks/agent": "own",
    "/api/v1/hooks/wake": "own",
    "/api/v1/hooks/{name}": "own",
    "/api/v1/plugins/{plugin}/{path:path}": "signed",
    "/api/v1/rpc": "rpc",
    # Runs a tool outside any turn, with the operator's reach.
    "/api/v1/tools/invoke": "signed",
}


def http_route_refusal(route: str, operator_via: str | None) -> str | None:
    """Why a browser session may not use the HTTP route *route*, or ``None``.

    Only a passkey session (``device_session``) is refused here; *route* is
    the route's path as registered. An unclassified route is refused, for the
    routes that ask here: the ones that do their own work instead of going
    through the dispatcher. A new route nobody classified is caught by the
    drift test (``tests/test_gateway/test_webauthn_devices.py``), not at run
    time.
    """
    if operator_via != "device_session":
        return None
    route_class = HTTP_ROUTE_CLASSES.get(route)
    if route_class is None:
        return f"{route} is not classified for a browser session"
    if route_class == "signed":
        return (
            "A browser session cannot do this by itself: it takes a request signed by "
            "the passkey, which this route does not accept. Use the desktop app, or "
            "`agentos` on a paired machine."
        )
    return None


class DeviceClassDriftError(RuntimeError):
    """A method table and the RPC registry disagree."""


def validate_device_classes(methods: list[str]) -> None:
    """Fail when a table misses a registered method or names one that is gone."""
    registered = set(methods)
    for via, table in DEVICE_METHOD_CLASSES.items():
        missing = sorted(registered - set(table))
        stale = sorted(set(table) - registered)
        if missing:
            raise DeviceClassDriftError(
                f"methods not classified for {via!r} connections: {', '.join(missing)}"
            )
        if stale:
            raise DeviceClassDriftError(
                f"{via!r} table names methods that are not registered: {', '.join(stale)}"
            )


__all__ = [
    "DEVICE_METHOD_CLASSES",
    "DEVICE_VIAS",
    "DeviceClassDriftError",
    "HTTP_ROUTE_CLASSES",
    "HttpRouteClass",
    "MethodClass",
    "device_method_class",
    "device_refusal",
    "http_route_refusal",
    "validate_device_classes",
]
