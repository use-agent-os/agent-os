"""Contract of the methods ``agentos.gateway.rpc_workspace`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "workspace.files.download",
        "workspace.files.list",
        "workspace.files.read",
        "workspace.files.resolve",
    }
)
