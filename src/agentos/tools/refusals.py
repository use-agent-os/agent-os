"""Tool calls a subagent was refused, so its report says so.

A child whose every write was refused still ends its turn normally, and its
parent used to read "succeeded" for work that did not happen. The dispatcher
notes each refusal here (a tool the turn's policy denies, an approval nobody
can give, a coding-harness spawn that was refused) under the child's session;
the completion announce takes them (``gateway.subagent_announce``), puts them
in the child's completion and passes them on to the parent's own report.

In memory, bounded, and only for subagent turns: nothing here grants or denies
anything.
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from typing import Any

from agentos.tools.types import CallerKind, ToolContext

#: Refusals kept per session, and sessions kept at all.
MAX_PER_SESSION = 20
_MAX_SESSIONS = 2048
_REASON_MAX_CHARS = 300

#: Envelope ``error_class`` values that mean "refused", whatever the message.
_REFUSED_CLASSES = frozenset({"PolicyDenied", "UnsupportedSurfaceError"})

_refusals: OrderedDict[str, list[dict[str, str]]] = OrderedDict()
_lock = threading.Lock()


def refusal_of(content: Any) -> str | None:
    """The reason in a failed tool result's envelope when it is a refusal, else ``None``.

    A refusal is a policy denial, an approval this run has nobody to ask for,
    or an ``ACP_*`` coding-harness refusal; an ordinary tool error is not.
    """
    if not isinstance(content, str) or not content.startswith("{"):
        return None
    try:
        envelope = json.loads(content)
    except ValueError:
        return None
    if not isinstance(envelope, dict) or envelope.get("status") != "error":
        return None
    message = str(envelope.get("user_message") or "").strip()
    if envelope.get("error_class") in _REFUSED_CLASSES or message.startswith("ACP_"):
        return message or "refused"
    return None


def note_refusal(session_key: str | None, tool: str, reason: str, *, agent: str = "") -> None:
    """Record that *tool* was refused in *session_key* (deduplicated, bounded)."""
    if not session_key or not tool:
        return
    entry = {"tool": tool, "reason": " ".join(str(reason).split())[:_REASON_MAX_CHARS]}
    if agent:
        entry["agent"] = agent
    with _lock:
        entries = _refusals.setdefault(session_key, [])
        _refusals.move_to_end(session_key)
        if entry not in entries and len(entries) < MAX_PER_SESSION:
            entries.append(entry)
        while len(_refusals) > _MAX_SESSIONS:
            _refusals.popitem(last=False)


def note_result(ctx: ToolContext | None, tool: str, result: Any) -> None:
    """Note a settled tool result of a subagent turn when it is a refusal."""
    if ctx is None or ctx.caller_kind is not CallerKind.SUBAGENT:
        return
    if not getattr(result, "is_error", False):
        return
    reason = refusal_of(getattr(result, "content", None))
    if reason is not None:
        note_refusal(ctx.session_key, tool, reason)


def peek_refusals(session_key: str | None) -> list[dict[str, str]]:
    """The refusals noted for *session_key*, left in the record."""
    if not session_key:
        return []
    with _lock:
        return [dict(entry) for entry in _refusals.get(session_key, [])]


def take_refusals(session_key: str | None) -> list[dict[str, str]]:
    """The refusals noted for *session_key*, removed from the record."""
    if not session_key:
        return []
    with _lock:
        return _refusals.pop(session_key, [])


__all__ = [
    "MAX_PER_SESSION",
    "note_refusal",
    "note_result",
    "peek_refusals",
    "refusal_of",
    "take_refusals",
]
