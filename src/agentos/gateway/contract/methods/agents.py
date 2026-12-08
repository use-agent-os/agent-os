"""Contract of the methods ``agentos.gateway.rpc_agents`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "agents.create",
        "agents.delete",
        "agents.files.set",
        "agents.list",
        "agents.update",
    }
)
