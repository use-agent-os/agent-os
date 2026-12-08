"""Contract of the methods ``agentos.gateway.rpc_setup`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "setup.proposals.approve",
        "setup.proposals.deny",
        "setup.proposals.get",
        "setup.proposals.list",
        "setup.proposals.revert",
    }
)
