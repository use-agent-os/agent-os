"""A denial's reason, and the one wording a worker reads it in.

Whoever denies a prompt (the owner from the console, the desktop app or the
RPC; a team coordinator with ``team_approvals``) may say why. The reason is
stored on the approval row (``params["denial"]``; only the answer writes it, a
request that names it has it dropped) and reaches the worker only
inside the denied call's own result, as ``Denied by <role>: "<reason>"``:
never as a message in any transcript. It is cleaned to one line of plain text
and capped first, and the role is one of :data:`DENIERS`, never caller text.
The reason is quoted (as a JSON string) so it reads as one value, and a reason
that says "denied by" is refused: it cannot name a role of its own.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping
from typing import Any, Literal

#: Who may say why: the gateway owner, or a coordinator of the asking specialist's team.
DENIERS: tuple[str, ...] = ("owner", "coordinator")
Denier = Literal["owner", "coordinator"]
DENY_REASON_MAX_CHARS = 300
#: ``params`` key of a denial record (``{"by": <role>, "reason": <text>}``).
DENIAL_PARAMS_KEY = "denial"
#: ``params`` key set (``True``) on a prompt that a turn the owner started
#: raised, typed into any session (a team specialist's included): only the
#: owner answers it, never a team coordinator. Never taken from a caller of
#: ``exec.approval.request``.
OWNER_TURN_PARAMS_KEY = "ownerTurn"


def _one_line(text: str) -> str:
    """Control and format characters (bidi included) dropped, whitespace collapsed."""
    kept = []
    for char in text:
        if unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp"):
            kept.append(" " if char in "\t\n\r\u2028\u2029" else "")
        else:
            kept.append(char)
    return " ".join("".join(kept).split())


def clean_deny_reason(raw: Any) -> str | None:
    """*raw* as one line of plain text, at most :data:`DENY_REASON_MAX_CHARS` long.

    ``None`` when it is empty.

    Raises ``ValueError`` for a reason that is not text, or that says
    "denied by" (in any case or spacing): the wording names who denied, never
    the reason.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("reason must be a string")
    cleaned = _one_line(raw)[:DENY_REASON_MAX_CHARS].strip()
    # Spaces left out too: a dropped zero-width character leaves "deniedby".
    if "deniedby" in "".join(cleaned.split()).casefold():
        raise ValueError('reason must not say "denied by": the result already names who denied')
    return cleaned or None


def denial_record(by: Denier, reason: Any) -> dict[str, str]:
    """The record a denial stores on its row (the reason cleaned; may be empty)."""
    if by not in DENIERS:
        raise ValueError(f"unknown denier: {by!r}")
    return {"by": by, "reason": clean_deny_reason(reason) or ""}


def denial_message(params: Mapping[str, Any] | None, default: str) -> str:
    """What the denied call's result says: ``Denied by <role>: "<reason>"``, else *default*."""
    record = params.get(DENIAL_PARAMS_KEY) if isinstance(params, Mapping) else None
    if not isinstance(record, Mapping):
        return default
    by = record.get("by")
    if by not in DENIERS:
        return default
    # Cleaned again on the way out: the row is a file other processes can write.
    try:
        reason = clean_deny_reason(record.get("reason"))
    except ValueError:
        reason = None
    if reason is None:
        return f"Denied by {by}."
    return f"Denied by {by}: {json.dumps(reason, ensure_ascii=False)}"


__all__ = [
    "DENIAL_PARAMS_KEY",
    "DENIERS",
    "DENY_REASON_MAX_CHARS",
    "OWNER_TURN_PARAMS_KEY",
    "Denier",
    "clean_deny_reason",
    "denial_message",
    "denial_record",
]
