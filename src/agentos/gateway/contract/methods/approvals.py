"""Contract of the methods ``agentos.gateway.rpc_approvals`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "approval.list",
    }
)
