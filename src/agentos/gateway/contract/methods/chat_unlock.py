"""Contract of the methods ``agentos.gateway.rpc_chat_unlock`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "chat.lock",
        "chat.unlock",
        "chat.unlock.status",
    }
)
