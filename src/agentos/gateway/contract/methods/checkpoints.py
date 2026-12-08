"""Contract of the methods ``agentos.gateway.rpc_checkpoints`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "checkpoints.diff",
        "checkpoints.summary",
    }
)
