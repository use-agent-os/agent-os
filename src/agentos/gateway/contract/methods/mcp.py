"""Contract of the methods ``agentos.gateway.rpc_mcp`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "mcp.connect",
        "mcp.disconnect",
        "mcp.oauth.clear",
        "mcp.oauth.complete",
        "mcp.oauth.start",
        "mcp.status",
    }
)
