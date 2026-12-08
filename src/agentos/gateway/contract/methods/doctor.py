"""Contract of the methods ``agentos.gateway.rpc_doctor`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "doctor.status",
    }
)
