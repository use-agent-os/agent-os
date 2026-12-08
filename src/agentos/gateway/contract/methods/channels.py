"""Contract of the methods ``agentos.gateway.rpc_channels`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "channels.deliveryTargets",
        "channels.pairing.approve",
        "channels.pairing.deny",
        "channels.pairing.list",
        "channels.pairing.revoke",
        "channels.restart",
        "channels.status",
    }
)
