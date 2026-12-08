"""Contract of the methods ``agentos.gateway.rpc_env`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "env.import",
        "env.list",
        "env.reveal",
        "env.set",
        "env.unset",
    }
)
