"""A signal that the "needs you" inbox (``activity.inbox``) may have changed.

Whatever adds or clears an inbox item calls :func:`notify_activity_changed`
with a fixed reason word (``approval``, ``child``, ``cron``, ``pairing``,
``read``); the
gateway registers a listener that pushes one ``activity.changed`` frame to
Control connections, so clients re-read the inbox instead of polling. The
frame carries the reason only, never an item's text.
"""

from __future__ import annotations

from collections.abc import Callable

import structlog

log = structlog.get_logger(__name__)

ACTIVITY_CHANGED = "activity.changed"

ActivityListener = Callable[[str], None]

_listeners: list[ActivityListener] = []


def add_activity_listener(listener: ActivityListener) -> Callable[[], None]:
    """Call *listener(reason)* on every change; returns its remover."""
    _listeners.append(listener)

    def _remove() -> None:
        try:
            _listeners.remove(listener)
        except ValueError:
            pass

    return _remove


def notify_activity_changed(reason: str) -> None:
    """Tell the listeners; a failing listener is logged, never raised."""
    for listener in list(_listeners):
        try:
            listener(reason)
        except Exception:
            log.debug("activity_events.listener_failed", reason=reason, exc_info=True)


__all__ = [
    "ACTIVITY_CHANGED",
    "add_activity_listener",
    "notify_activity_changed",
]
