"""Contract of the methods ``agentos.gateway.rpc_router`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "router.hold.clear",
        "router.hold.get",
        "router.hold.set",
    }
)
