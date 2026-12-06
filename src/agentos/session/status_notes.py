"""Status notes of child sessions (``set_status``): constants and display helpers.

The tool itself lives in ``tools.builtin.status_note``; this module is what
the routing, the RPC payloads and the tool share, free of the tool registry.
A note is agent-written text: it is only ever shown as data (cleaned to one
line of plain text here, escaped by the UIs), never put into a transcript.
"""

from __future__ import annotations

import unicodedata
from typing import Any

SET_STATUS_TOOL = "set_status"
#: ``origin`` key of a session's status note.
STATUS_NOTE_ORIGIN_KEY = "status_note"
PHASES = ("working", "blocked", "in_review", "done")
MAX_NOTE_CHARS = 280


def clean_note(text: str) -> str:
    """One line of plain text: control and format characters dropped, spaces collapsed."""
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if category in ("Cc", "Cf", "Zl", "Zp"):
            kept.append(" " if char in "\t\n\r\u2028\u2029" else "")
        else:
            kept.append(char)
    return " ".join("".join(kept).split())


def status_note_of(origin: Any) -> dict[str, Any] | None:
    """The status note stored in a session row's *origin*, cleaned for display."""
    if not isinstance(origin, dict):
        return None
    raw = origin.get(STATUS_NOTE_ORIGIN_KEY)
    if not isinstance(raw, dict):
        return None
    phase = raw.get("phase")
    note = raw.get("note")
    if phase not in PHASES or not isinstance(note, str):
        return None
    updated_at = raw.get("updated_at")
    return {
        "phase": phase,
        "note": clean_note(note)[:MAX_NOTE_CHARS],
        "updated_at": updated_at if isinstance(updated_at, int) else None,
    }
