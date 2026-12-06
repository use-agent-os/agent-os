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


#: Latin look-alikes from other scripts, read as the Latin letter for the
#: wording check only (NFKC folds fullwidth forms, not these).
_LOOKALIKES = str.maketrans(
    {
        "а": "a", "в": "b", "е": "e", "ё": "e", "і": "i", "ј": "j", "к": "k",
        "м": "m", "н": "h", "о": "o", "р": "p", "с": "c", "т": "t", "у": "y",
        "х": "x", "ѕ": "s", "ԁ": "d", "ԛ": "q", "ԝ": "w", "ɑ": "a", "ı": "i",
        "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o",
        "ρ": "p", "τ": "t", "υ": "u", "χ": "x", "ω": "w",
    }
)  # fmt: skip
#: What a reason may not say: where it says it, and the words, as letters only.
_ROLE_WORDING_ANYWHERE = ("deniedby",)
_ROLE_WORDING_AT_START = ("approvedby", "allowedby")


def _letters(text: str) -> str:
    """*text* reduced to the letters a reader sees: compatibility forms
    folded, accents dropped, case folded, look-alikes read as Latin, and
    everything but letters and digits left out."""
    decomposed = unicodedata.normalize("NFKD", text)
    bare = "".join(c for c in decomposed if unicodedata.category(c) not in ("Mn", "Me"))
    folded = unicodedata.normalize("NFKC", bare).casefold().translate(_LOOKALIKES)
    return "".join(c for c in folded if c.isalnum())


def clean_deny_reason(raw: Any) -> str | None:
    """*raw* as one line of plain text, at most :data:`DENY_REASON_MAX_CHARS` long.

    ``None`` when it is empty.

    Raises ``ValueError`` for a reason that is not text, that says "denied
    by", or that starts "approved by" / "allowed by": the wording names who
    decided, never the reason. The check reads the letters as a person would
    (any case, spacing or punctuation, fullwidth forms, accents and Latin
    look-alikes from other scripts).
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("reason must be a string")
    cleaned = _one_line(raw)[:DENY_REASON_MAX_CHARS].strip()
    letters = _letters(cleaned)
    for wording in _ROLE_WORDING_ANYWHERE:
        if wording in letters:
            raise ValueError('reason must not say "denied by": the result already names who denied')
    for wording in _ROLE_WORDING_AT_START:
        if letters.startswith(wording):
            raise ValueError(
                'reason must not start "approved by" or "allowed by": '
                "the result already names who decided"
            )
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
    # ASCII only: a typographic quote or a look-alike letter in the reason
    # shows as an escape, never as the end of the quote or as our wording.
    return f"Denied by {by}: {json.dumps(reason)}"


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
