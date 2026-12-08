"""Contract of the methods ``agentos.gateway.rpc_cron`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "cron.add",
        "cron.create",
        "cron.list",
        "cron.remove",
        "cron.run",
        "cron.runOutput",
        "cron.runs",
        "cron.subscribe",
        "cron.unsubscribe",
        "cron.update",
    }
)
