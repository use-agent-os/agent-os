"""Contract of the methods ``agentos.gateway.rpc_updates`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "updates.apply",
        "updates.check",
        "updates.status",
        "updates.verifyData",
    }
)
