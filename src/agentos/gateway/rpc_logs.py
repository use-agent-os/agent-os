"""Logs domain RPC handlers."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agentos.gateway.diagnostics import diagnostics_status_payload
from agentos.gateway.rpc.registry import RpcContext, get_dispatcher
from agentos.observability.trace import load_trace_events
from agentos.observability.turn_call_log import (
    LOG_DIR_ENV,
    TURN_CALL_LOG_DIR_ENV,
    TURN_CALL_LOG_ENABLED_VALUES,
    TURN_CALL_LOG_ENV,
    is_turn_call_log_enabled,
    resolve_turn_call_log_dir_with_source,
)
from agentos.paths import default_agentos_home

_d = get_dispatcher()


def _non_empty_env(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return None
    return value


def _find_log_file() -> Path | None:
    """Find the structlog output file."""
    env_log_dir = _non_empty_env(LOG_DIR_ENV)
    if env_log_dir:
        candidates = [Path(env_log_dir) / "debug.log"]
    else:
        # Check common locations
        candidates = [
            default_agentos_home() / "logs" / "debug.log",
            Path("data") / "debug.log",
            Path("debug.log"),
        ]
    for p in candidates:
        if p.exists():
            return p
    return None


def _env_status(name: str, *, truthy_values: frozenset[str] | None = None) -> dict[str, Any]:
    value = os.environ.get(name)
    stripped = value.strip() if value is not None else ""
    result: dict[str, Any] = {
        "name": name,
        "set": value is not None,
        "empty": value is not None and stripped == "",
    }
    if truthy_values is not None:
        result["truthy"] = stripped.lower() in truthy_values
    return result


def _configured_debug_log_path() -> tuple[Path, str]:
    log_dir = _non_empty_env(LOG_DIR_ENV)
    if log_dir is not None:
        return Path(log_dir) / "debug.log", LOG_DIR_ENV
    return default_agentos_home() / "logs" / "debug.log", "default"


def _configured_trace_log_dir() -> tuple[Path, str]:
    log_dir = _non_empty_env(LOG_DIR_ENV)
    if log_dir is not None:
        return Path(log_dir), LOG_DIR_ENV
    return default_agentos_home() / "logs", "default"


def _config_value(ctx: RpcContext, name: str, default: Any) -> Any:
    config = getattr(ctx, "config", None)
    if config is None:
        return default
    return getattr(config, name, default)


def _build_logs_status(ctx: RpcContext) -> dict[str, Any]:
    raw_dir, raw_dir_source = resolve_turn_call_log_dir_with_source()
    configured_debug_log, configured_debug_log_source = _configured_debug_log_path()
    trace_dir, trace_dir_source = _configured_trace_log_dir()
    trace_files = sorted(trace_dir.glob("traces-*.jsonl")) if trace_dir.is_dir() else []
    active_tail_path = _find_log_file()

    diagnostics_status = diagnostics_status_payload(
        getattr(ctx, "diagnostics_state", None),
        getattr(ctx, "config", None),
    )

    return {
        "raw_turn_call_log": {
            "enabled": is_turn_call_log_enabled(getattr(ctx, "diagnostics_state", None)),
            "source": diagnostics_status["raw_turn_call"]["source"],
            "enable_env": _env_status(
                TURN_CALL_LOG_ENV,
                truthy_values=TURN_CALL_LOG_ENABLED_VALUES,
            ),
            "enabled_values": sorted(TURN_CALL_LOG_ENABLED_VALUES),
            "directory": {
                "path": str(raw_dir),
                "source": raw_dir_source,
                "exists": raw_dir.exists(),
            },
        },
        "gateway_file_log": {
            "enabled": bool(_config_value(ctx, "log_file_enabled", True)),
            "level": str(_config_value(ctx, "log_level", "DEBUG")),
            "path": str(configured_debug_log),
            "path_source": configured_debug_log_source,
            "exists": configured_debug_log.exists(),
            "active_tail_path": str(active_tail_path) if active_tail_path is not None else None,
            "active_tail_path_exists": active_tail_path.exists() if active_tail_path else False,
        },
        "trace_log": {
            "directory": {
                "path": str(trace_dir),
                "source": trace_dir_source,
                "exists": trace_dir.exists(),
            },
            "file_count": len(trace_files),
            "latest_path": str(trace_files[-1]) if trace_files else None,
        },
        "diagnostics_enabled": {
            "configured": bool(_config_value(ctx, "diagnostics_enabled", False)),
            "effective": diagnostics_status["enabled"],
            "detail": diagnostics_status["detail"],
            "controls_raw_turn_call": diagnostics_status["raw_turn_call"]["source"] == "runtime",
            "raw_source": diagnostics_status["raw_turn_call"]["source"],
        },
        "diagnostics": diagnostics_status,
        "env": {
            TURN_CALL_LOG_ENV: _env_status(
                TURN_CALL_LOG_ENV,
                truthy_values=TURN_CALL_LOG_ENABLED_VALUES,
            ),
            TURN_CALL_LOG_DIR_ENV: _env_status(TURN_CALL_LOG_DIR_ENV),
            LOG_DIR_ENV: _env_status(LOG_DIR_ENV),
        },
    }


@_d.method("logs.status")
async def _handle_logs_status(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Report log-related runtime switches without mutating filesystem state."""

    return _build_logs_status(ctx)


@_d.method("logs.trace")
async def _handle_logs_trace(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Return safe trace events for one trace id."""

    p = params or {}
    trace_id = str(p.get("trace_id") or "").strip()
    try:
        limit = max(1, min(int(p.get("limit", 1000)), 5000))
    except (TypeError, ValueError):
        limit = 1000
    if not trace_id:
        return {"trace_id": "", "events": [], "count": 0, "total": 0}

    events = load_trace_events(trace_id)
    limited = events[-limit:]
    return {
        "trace_id": trace_id,
        "events": [event.to_dict() for event in limited],
        "count": len(limited),
        "total": len(events),
    }


@_d.method("logs.tail")
async def _handle_logs_tail(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Tail log file with cursor-based pagination and level filter.

    A call with no cursor (``0``) is the first poll and behaves like ``tail``:
    it returns the newest ``limit`` matching lines and a cursor at the end of
    the file, so a console opened on a large log shows what is happening now.

    A call with a cursor resumes from it and returns the *oldest* unread
    matching lines, advancing the cursor only past what it consumed. Jumping
    the cursor to end-of-file after returning only the newest ``limit`` lines
    discarded the rest of a burst for good, even though ``has_more`` told the
    caller there was more to fetch.

    Either way the cursor never moves past a line that is still being written:
    a trailing line with no newline yet is left for the next poll, rather than
    split into two halves across two responses.
    """
    p = params or {}
    try:
        limit = max(1, min(int(p.get("limit", 100)), 1000))
    except (TypeError, ValueError):
        limit = 100
    level_filter = (p.get("level", "") or "").upper()
    cursor = p.get("cursor", 0) or 0

    log_file = _find_log_file()
    if log_file is None or not log_file.exists():
        return {"lines": [], "cursor": 0, "has_more": False}

    file_size = log_file.stat().st_size
    if cursor >= file_size:
        return {"lines": [], "cursor": file_size, "has_more": False}

    def matches(text: str) -> bool:
        return not level_filter or level_filter in text.upper()

    if cursor <= 0:
        return _tail_newest(log_file, limit, matches)
    return _resume_from(log_file, cursor, limit, matches)


def _tail_newest(log_file: Path, limit: int, matches: Callable[[str], bool]) -> dict[str, Any]:
    """First poll: the newest ``limit`` matching lines, cursor at end of file."""
    kept: list[str] = []
    total = 0
    end = 0
    with open(log_file, "rb") as f:
        for raw in f:
            if not raw.endswith(b"\n"):
                break  # still being written; the next poll reads it whole
            end += len(raw)
            text = raw.decode("utf-8", errors="replace").rstrip()
            if matches(text):
                total += 1
                kept.append(text)
                if len(kept) > limit:
                    kept.pop(0)
    return {"lines": kept, "cursor": end, "has_more": total > limit}


def _resume_from(
    log_file: Path, cursor: int, limit: int, matches: Callable[[str], bool]
) -> dict[str, Any]:
    """Later polls: the oldest unread matching lines, cursor just past them.

    Reads only as far as it needs to -- ``limit`` matches plus one more to
    answer ``has_more`` -- instead of the whole unread remainder each poll.
    """
    lines: list[str] = []
    position = cursor
    consumed = cursor
    has_more = False
    with open(log_file, "rb") as f:
        f.seek(cursor)
        for raw in f:
            if not raw.endswith(b"\n"):
                break  # still being written; the next poll reads it whole
            position += len(raw)
            text = raw.decode("utf-8", errors="replace").rstrip()
            if not matches(text):
                if len(lines) < limit:
                    consumed = position  # skipped, never to be returned
                continue
            if len(lines) == limit:
                has_more = True
                break
            lines.append(text)
            consumed = position
    return {"lines": lines, "cursor": consumed, "has_more": has_more}
