"""What a paired device's connection may call, method by method.

Every RPC method is in exactly one class per kind of device connection:

* ``session``: the device's proof at connect is enough.
* ``signed``: each request must carry the device's signature over the request
  itself. Nothing checks one yet, so a ``signed`` method is refused.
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
``signed`` or ``refused``. ``device_session`` (a
browser holding a passkey session) has no table yet, which refuses it every
method.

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
        "chat.send",
        "chat.suggestNext",
        "chat.thinking",
        "checkpoints.diff",
        "checkpoints.rollback",
        "checkpoints.summary",
        "commands.list_for_surface",
        "config.apply",
        "config.get",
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
        "devices.list",
        "devices.session.create",
        "diagnostics.set",
        "diagnostics.status",
        "doctor.memory.status",
        "doctor.status",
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
        "projects.create",
        "projects.delete",
        "projects.get",
        "projects.list",
        "projects.update",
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
        "tools.catalog",
        "tools.effective",
        "tools.search_provider",
        "trading.allowances.list",
        "trading.allowances.revoke",
        "trading.bracket.approve",
        "trading.bracket.create",
        "trading.bracket.fire",
        "trading.bracket.get",
        "trading.bracket.list",
        "trading.bracket.pause",
        "trading.bracket.reject",
        "trading.bracket.resume",
        "trading.bracket.stop",
        "trading.bridge.create",
        "trading.bridge.quote",
        "trading.bridge.routes",
        "trading.bridge.status",
        "trading.chart",
        "trading.dca.approve",
        "trading.dca.create",
        "trading.dca.get",
        "trading.dca.list",
        "trading.dca.pause",
        "trading.dca.reject",
        "trading.dca.resume",
        "trading.dca.run",
        "trading.dca.stop",
        "trading.dca.update",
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
        "trading.orders.approve",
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
        "trading.trigger.approve",
        "trading.trigger.create",
        "trading.trigger.fire",
        "trading.trigger.get",
        "trading.trigger.list",
        "trading.trigger.pause",
        "trading.trigger.reject",
        "trading.trigger.resume",
        "trading.trigger.stop",
        "trading.unwrap",
        "updates.apply",
        "updates.check",
        "updates.status",
        "updates.verifyData",
        "usage.cost",
        "usage.daily",
        "usage.status",
        "wake",
        "wallet.balances",
        "wallet.changePassword",
        "wallet.create",
        "wallet.createBatch",
        "wallet.export",
        "wallet.exportBatch",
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
        "workspace.files.download",
        "workspace.files.list",
        "workspace.files.read",
        "workspace.files.resolve",
    }
)

#: What a ``device`` connection may call only with a signed request: changing
#: who the paired devices are. Until requests can be signed these are refused
#: to a device, and done on the gateway's own machine.
_DEVICE_SIGNED: frozenset[str] = frozenset({"devices.pair.mint", "devices.revoke"})

#: Never from a device: it is paired already.
_DEVICE_REFUSED: frozenset[str] = frozenset({"devices.enroll.complete"})

DEVICE_METHOD_CLASSES: dict[str, dict[str, MethodClass]] = {
    "device": {
        **dict.fromkeys(sorted(_DEVICE_SESSION), "session"),
        **dict.fromkeys(sorted(_DEVICE_SIGNED), "signed"),
        **dict.fromkeys(sorted(_DEVICE_REFUSED), "refused"),
    },
}

#: ``operator_via`` values that are a paired device's.
DEVICE_VIAS: frozenset[str] = frozenset({"device", "device_session"})


def device_refusal(method: str, operator_via: str | None) -> str | None:
    """Why *method* is refused to this connection, or ``None`` when it is not.

    Connections that are not a paired device's are never refused here.
    """
    if operator_via not in DEVICE_VIAS:
        return None
    method_class = DEVICE_METHOD_CLASSES.get(operator_via, {}).get(method)
    if method_class == "session":
        return None
    if method_class == "signed":
        return f"Method {method} needs a signed request, which this gateway cannot check yet"
    if method_class == "refused":
        return f"Method {method} is not available to a paired device"
    return f"Method {method} is not classified for paired devices"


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
    "MethodClass",
    "device_refusal",
    "validate_device_classes",
]
