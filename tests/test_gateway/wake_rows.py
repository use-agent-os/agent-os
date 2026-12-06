"""Reading the wake rows of spawn groups in tests, as ``SubagentWakeOutbox`` sees them."""

from __future__ import annotations

from typing import Any

from agentos.gateway.subagent_wakes import (
    SUBAGENT_WAKE_KIND,
    subagent_wake_delivery_id,
    subagent_wake_from_delivery,
)


async def wake_row(storage: Any, key: str) -> dict[str, Any] | None:
    """The wake row of the group *key* (``group_key(parent, task)``), or ``None``."""

    row = await storage.get_turn_delivery(subagent_wake_delivery_id(key))
    if row is None or row.get("kind") != SUBAGENT_WAKE_KIND:
        return None
    return subagent_wake_from_delivery(row)


async def wake_rows(storage: Any, state: str) -> list[dict[str, Any]]:
    """Every group's wake row in *state*, oldest first."""

    rows = await storage.list_turn_deliveries(SUBAGENT_WAKE_KIND, state)
    return [subagent_wake_from_delivery(row) for row in rows]
