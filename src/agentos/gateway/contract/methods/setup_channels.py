"""Contract of the methods ``agentos.gateway.rpc_setup_channels`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "setup.approvers.list",
        "setup.proposals.code",
    }
)
