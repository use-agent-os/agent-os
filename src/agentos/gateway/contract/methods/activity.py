"""Contract of the methods ``agentos.gateway.rpc_activity`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "activity.inbox",
        "activity.mark_read",
        "sessions.diff_notes.get",
        "sessions.diff_notes.set",
    }
)
