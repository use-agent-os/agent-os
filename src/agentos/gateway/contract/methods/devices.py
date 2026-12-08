"""Contract of the methods ``agentos.gateway.rpc_devices`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "devices.challenge",
        "devices.enroll.complete",
        "devices.list",
        "devices.pair.mint",
        "devices.revoke",
        "devices.session.create",
    }
)
