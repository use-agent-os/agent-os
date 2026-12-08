"""Contract of the methods ``agentos.gateway.rpc_config`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "config.apply",
        "config.parse",
        "config.patch",
        "config.patch.safe",
        "config.schema",
        "config.set",
        "config.snapshot",
    }
)
