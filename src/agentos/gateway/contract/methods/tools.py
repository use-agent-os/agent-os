"""Contract of the methods ``agentos.gateway.rpc_tools`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "providers.probe",
        "providers.status",
        "search.query",
        "tools.search_provider",
    }
)
