"""Contract of the methods ``agentos.gateway.rpc_browser`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "browser.history",
        "browser.navigate",
        "browser.snapshot",
        "browser.start",
        "browser.status",
        "browser.tabs.select",
    }
)
