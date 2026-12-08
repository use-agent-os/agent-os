"""Contract of the methods ``agentos.gateway.rpc_projects`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "projects.create",
        "projects.delete",
        "projects.list",
        "projects.update",
    }
)
