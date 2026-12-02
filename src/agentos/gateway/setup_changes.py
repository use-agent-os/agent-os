"""Reading an applied setup proposal's diff: one rule for the gateway and the chat cards."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def created_agent_ids(changes: Iterable[Any]) -> list[str]:
    """Agents the diff added (``agents.<id>`` rows with no *before*), in order.

    Rows that are not such a mapping (a stored diff read back) are skipped.
    """
    created: list[str] = []
    for row in changes:
        if not isinstance(row, dict) or row.get("before") is not None:
            continue
        kind, _, agent = str(row.get("path") or "").partition(".")
        if kind == "agents" and agent and "." not in agent:
            created.append(agent)
    return created
