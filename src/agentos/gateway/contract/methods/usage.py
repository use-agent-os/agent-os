"""Contract of the methods ``agentos.gateway.rpc_usage`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "usage.cost",
        "usage.daily",
        "usage.quota",
        "usage.status",
    }
)
