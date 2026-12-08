"""Contract of the methods ``agentos.gateway.rpc_flows`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "flows.create",
        "flows.delete",
        "flows.estimate",
        "flows.get",
        "flows.import_png",
        "flows.list",
        "flows.media",
        "flows.models",
        "flows.nodes",
        "flows.restore",
        "flows.revisions",
        "flows.run",
        "flows.run.get",
        "flows.runs",
        "flows.save",
        "flows.stop",
        "flows.upload",
        "flows.validate",
    }
)
