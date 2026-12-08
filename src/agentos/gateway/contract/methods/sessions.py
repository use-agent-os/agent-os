"""Contract of the methods ``agentos.gateway.rpc_sessions`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "sessions.contextCompact",
        "sessions.create",
        "sessions.delete",
        "sessions.list",
        "sessions.messages.subscribe",
        "sessions.messages.unsubscribe",
        "sessions.patch",
        "sessions.pin",
        "sessions.preview",
        "sessions.questions",
        "sessions.rename",
        "sessions.reset",
        "sessions.resolve",
        "sessions.subscribe",
        "sessions.unsubscribe",
    }
)
