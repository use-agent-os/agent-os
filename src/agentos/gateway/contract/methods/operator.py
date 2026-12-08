"""Contract of the methods ``agentos.gateway.rpc_operator`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "operator.session.forget",
        "operator.session.list",
        "operator.session.remember",
        "operator.session.revoke",
        "operator.unlock.redeem",
    }
)
