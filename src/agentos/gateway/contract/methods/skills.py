"""Contract of the methods ``agentos.gateway.rpc_skills`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "skills.deps.install",
        "skills.install",
        "skills.list",
        "skills.search",
        "skills.uninstall",
        "skills.update",
    }
)
