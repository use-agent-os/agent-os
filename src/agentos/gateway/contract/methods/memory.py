"""Contract of the methods ``agentos.gateway.rpc_memory`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "memory.curated.add",
        "memory.curated.get",
        "memory.curated.remove",
        "memory.curated.replace",
        "memory.forget",
        "memory.index",
        "memory.knowledge_base.ingest",
        "memory.knowledge_base.list",
        "memory.knowledge_base.remove",
        "memory.list",
        "memory.recall.status",
        "memory.search",
        "memory.show",
    }
)
