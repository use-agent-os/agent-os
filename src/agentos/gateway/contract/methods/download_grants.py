"""Contract of the methods ``agentos.gateway.download_grants`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "artifacts.download",
    }
)
