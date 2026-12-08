"""Contract of the methods ``agentos.gateway.rpc_acp`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "acp.cancel",
        "acp.close",
        "acp.sessions",
        "acp.status",
    }
)
