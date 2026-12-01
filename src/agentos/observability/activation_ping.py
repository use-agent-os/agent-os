"""Anonymous, opt-in activation ping.

Off by default. When the user turns it on (``[observability] activation_ping =
true`` or ``AGENTOS_OBSERVABILITY_ACTIVATION_PING=1``) the app sends at most two
kinds of event to ``https://useagentos.dev/api/ping``:

* ``first_job_delivered``: once per install, the first time a scheduled job
  delivers its result to a chat channel (not webchat).
* ``active_week``: at most once per ISO week, when that week had such a delivery.

The payload has exactly three keys: ``event``, ``os`` and ``v``. There is no
install id, wallet, job name or content, channel name or chat id. ``DO_NOT_TRACK``
always wins. Every failure is swallowed: this module must never break a job run.
See ``docs/telemetry.md``.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)

PING_URL = "https://useagentos.dev/api/ping"
PING_TIMEOUT_S = 3.0
EVENT_FIRST_JOB = "first_job_delivered"
EVENT_ACTIVE_WEEK = "active_week"
_MARKER_NAME = "activation_ping.json"


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() not in {"", "0", "false", "no", "off"}


def ping_enabled(config_flag: bool) -> bool:
    """True only when the user opted in and ``DO_NOT_TRACK`` is not set."""
    if _truthy(os.environ.get("DO_NOT_TRACK")):
        return False
    return bool(config_flag)


def os_name() -> str:
    if sys.platform == "darwin":
        return "mac"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


def _version() -> str:
    from agentos import __version__

    return str(__version__)[:32]


def _marker_path() -> Path:
    from agentos.paths import state_dir

    return state_dir(_MARKER_NAME)


def _iso_week(today: _dt.date) -> str:
    year, week, _ = today.isocalendar()
    return f"{year}-W{week:02d}"


def pending_events(marker: dict[str, Any], today: _dt.date) -> list[str]:
    """Events still owed for this delivery, given the on-disk marker."""
    events: list[str] = []
    if not marker.get("first_sent"):
        events.append(EVENT_FIRST_JOB)
    if marker.get("last_week") != _iso_week(today):
        events.append(EVENT_ACTIVE_WEEK)
    return events


def build_payload(event: str) -> dict[str, str]:
    return {"event": event, "os": os_name(), "v": _version()}


def _read_marker(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_marker(path: Path, marker: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(marker), encoding="utf-8")
    os.replace(tmp, path)


_lock = asyncio.Lock()


def _mark(marker: dict[str, Any], event: str, day: _dt.date) -> None:
    if event == EVENT_FIRST_JOB:
        marker["first_sent"] = True
    else:
        marker["last_week"] = _iso_week(day)


async def _post(payload: dict[str, str]) -> bool:
    import httpx

    async with httpx.AsyncClient(timeout=PING_TIMEOUT_S) as client:
        resp = await client.post(PING_URL, json=payload)
    return 200 <= resp.status_code < 300


async def record_chat_delivery(
    *,
    enabled: bool,
    today: _dt.date | None = None,
    marker_path: Path | None = None,
    post: Callable[[dict[str, str]], Any] | None = None,
) -> list[str]:
    """Send whichever events are owed after a chat delivery. Never raises.

    Returns the events that were sent (for tests). The marker is only updated
    for an event once its request completed, so a network failure retries on the
    next delivery rather than losing the event.
    """
    if not enabled:
        return []
    sent: list[str] = []
    try:
        async with _lock:
            path = marker_path or _marker_path()
            day = today or _dt.datetime.now(_dt.UTC).date()
            marker = _read_marker(path)
            for event in pending_events(marker, day):
                ok = await (post or _post)(build_payload(event))
                if not ok:
                    break
                sent.append(event)
                _mark(marker, event, day)
                _write_marker(path, marker)  # after each event, so none is sent twice
    except Exception as exc:  # noqa: BLE001 - telemetry must never break a run
        log.debug("activation_ping.failed", error_type=type(exc).__name__)
    return sent
