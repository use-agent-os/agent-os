"""Usage domain RPC handlers — wired to session manager."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agentos.engine.usage import (
    DEFAULT_USAGE_COST_LIMIT,
    MAX_DAILY_RANGE_DAYS,
    MAX_USAGE_COST_LIMIT,
)
from agentos.gateway.access import CONTROL_AND_CHANNEL
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher
from agentos.gateway.session_services import get_session_storage
from agentos.provider.model_catalog import ModelCatalog
from agentos.session.cost_rollup import rollup_cost_source
from agentos.session.keys import normalize_agent_id, parse_agent_id
from agentos.session.tokenizer import estimate_tokens

_d = get_dispatcher()
_CONTEXT_WARNING_RATIO = 0.85
_CONTEXT_WINDOW_CATALOG = ModelCatalog()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _field(source: Any, name: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _first_field(source: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        value = _field(source, name)
        if value is not None:
            return value
    return default


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _transcript_entry_tokens(entry: Any) -> int:
    token_count = _positive_int(_field(entry, "token_count"))
    if token_count is not None:
        return token_count
    total = 0
    for name in ("content", "reasoning_content"):
        value = _field(entry, name)
        if value:
            total += estimate_tokens(str(value))
    tool_calls = _field(entry, "tool_calls")
    if tool_calls:
        total += estimate_tokens(str(tool_calls))
    return total


def _resolve_context_window(model: str | None, ctx: RpcContext) -> tuple[int | None, str]:
    config = ctx.config
    for owner in (config, getattr(config, "llm", None)):
        window = _positive_int(getattr(owner, "context_window_tokens", None))
        if window is not None:
            return window, "config"
    if model:
        # The turn runner sizes the window per provider (a direct Anthropic id
        # such as ``claude-opus-5-5`` is only in the provider's table); match it.
        provider = str(getattr(getattr(config, "llm", None), "provider", "") or "")
        catalog = getattr(getattr(ctx, "turn_runner", None), "_model_catalog", None)
        if catalog is not None and hasattr(catalog, "resolve_context_window"):
            window = _positive_int(catalog.resolve_context_window(model, provider))
            if window is not None:
                return window, "runtime_model_catalog"
        window = _positive_int(_CONTEXT_WINDOW_CATALOG.resolve_context_window(model, provider))
        if window is not None:
            return window, "static_model_catalog"
    return None, "unavailable"


async def _context_status(
    source: Any,
    *,
    ctx: RpcContext,
    session_key: str,
    model: str | None,
    allow_transcript_estimate: bool = False,
) -> dict[str, Any] | None:
    persisted_context_tokens = _positive_int(
        _first_field(source, "context_tokens", "current_context_tokens")
    )
    compaction_count = _positive_int(_field(source, "compaction_count")) or 0
    context_tokens = persisted_context_tokens
    token_source = "session_context_tokens" if context_tokens is not None else "unavailable"
    should_estimate_transcript = (
        allow_transcript_estimate
        and ctx.session_manager is not None
        and (context_tokens is None or compaction_count > 0)
    )
    if should_estimate_transcript:
        get_transcript = getattr(ctx.session_manager, "get_transcript", None)
        if callable(get_transcript):
            try:
                transcript = await get_transcript(session_key)
            except (KeyError, AttributeError, NotImplementedError):
                transcript = None
            if transcript is not None:
                context_tokens = sum(_transcript_entry_tokens(entry) for entry in transcript)
                token_source = "transcript_estimate"
    if context_tokens is None:
        return None

    context_window, window_source = _resolve_context_window(model, ctx)
    if context_window is None:
        return None

    threshold = int(context_window * _CONTEXT_WARNING_RATIO)
    pressure = min(1.0, context_tokens / context_window) if context_window > 0 else 0.0
    return {
        "contextTokens": context_tokens,
        "contextWindowTokens": context_window,
        "thresholdTokens": threshold,
        "pressure": round(pressure, 6),
        "warningRatio": _CONTEXT_WARNING_RATIO,
        "compactionCount": compaction_count,
        "tokenSource": token_source,
        "windowSource": window_source,
        "context_tokens": context_tokens,
        "context_window_tokens": context_window,
        "threshold_tokens": threshold,
        "warning_ratio": _CONTEXT_WARNING_RATIO,
        "compaction_count": compaction_count,
        "token_source": token_source,
        "window_source": window_source,
    }


def _resolved_session_cost_fields(
    source: Any,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    ephemeral: bool = False,
) -> dict[str, Any]:
    legacy_total = _field(source, "estimated_cost_usd")
    total_cost = _field(source, "total_cost_usd")

    billed_cost = _field(source, "billed_cost_usd")
    if billed_cost is None:
        billed_cost = _field(source, "billed_cost", 0.0) or 0.0

    estimated_component = _field(source, "estimated_cost_component_usd")
    if estimated_component is None:
        source_name = _field(source, "cost_source")
        estimated_component = (
            float(total_cost or 0.0)
            if source_name in {None, "", "none", "agentos_estimate"} and not billed_cost
            else 0.0
        )

    missing_entries = _field(source, "missing_cost_entries", 0) or 0
    cost_source = _field(source, "cost_source")
    if total_cost is None:
        total_cost = legacy_total
    if (
        legacy_total
        and not billed_cost
        and not estimated_component
        and not missing_entries
        and cost_source in {None, "", "none", "agentos_estimate"}
    ):
        if not total_cost:
            total_cost = legacy_total
        estimated_component = legacy_total
    if total_cost is None:
        total_cost = 0.0

    if not cost_source or cost_source == "none":
        if billed_cost or estimated_component or missing_entries:
            cost_source = rollup_cost_source(
                billed_cost_usd=float(billed_cost or 0.0),
                estimated_cost_component_usd=float(estimated_component or 0.0),
                missing_cost_entries=int(missing_entries or 0),
            )
        elif input_tokens or output_tokens or cache_read_tokens or cache_write_tokens:
            cost_source = "unavailable"
        else:
            cost_source = "none"

    return {
        "cost_usd": float(total_cost or 0.0),
        "billed_cost_usd": float(billed_cost or 0.0),
        "estimated_cost_usd": float(estimated_component or 0.0),
        "cost_source": cost_source,
        "missing_cost_entries": int(missing_entries or 0),
        "cost_ephemeral": bool(ephemeral),
    }


def _usage_row(
    *,
    session_key: str,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
    billed_cost_usd: float = 0.0,
    estimated_cost_usd: float = 0.0,
    cost_source: str = "none",
    missing_cost_entries: int = 0,
    cost_ephemeral: bool = False,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    created_at: int | None = None,
    updated_at: int | None = None,
    started_at: int | None = None,
    ended_at: int | None = None,
    context_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cost = round(cost_usd, 6)
    billed_cost = round(billed_cost_usd, 6)
    estimated_cost = round(estimated_cost_usd, 6)
    return {
        # Canonical keys used by newer RPC consumers.
        "sessionKey": session_key,
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "costUsd": cost,
        "billedCostUsd": billed_cost,
        "estimatedCostUsd": estimated_cost,
        "costSource": cost_source,
        "missingCostEntries": missing_cost_entries,
        "costEphemeral": cost_ephemeral,
        "cacheReadTokens": cache_read_tokens,
        "cacheWriteTokens": cache_write_tokens,
        "createdAt": created_at,
        "updatedAt": updated_at,
        "startedAt": started_at,
        "endedAt": ended_at,
        "model": model,
        "contextStatus": context_status,
        # Compatibility aliases used by the shipped web UI.
        "session": session_key,
        "key": session_key,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost,
        "billed_cost_usd": billed_cost,
        "estimated_cost_usd": estimated_cost,
        "cost_source": cost_source,
        "missing_cost_entries": missing_cost_entries,
        "cost_ephemeral": cost_ephemeral,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "created_at": created_at,
        "updated_at": updated_at,
        "started_at": started_at,
        "ended_at": ended_at,
        "context_status": context_status,
    }


def _tracker_rows(ctx: RpcContext, *, now_ms: int) -> list[dict[str, Any]]:
    if ctx.usage_tracker is None:
        return []
    all_sessions = ctx.usage_tracker.all_sessions()
    if not all_sessions:
        return []

    config_model = getattr(ctx.config, "llm", None) and ctx.config.llm.model or None
    rows = []
    for session_key, usage in all_sessions.items():
        cost_fields = _resolved_session_cost_fields(
            usage,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=getattr(usage, "cache_read_tokens", 0) or 0,
            cache_write_tokens=getattr(usage, "cache_write_tokens", 0) or 0,
            ephemeral=True,
        )
        # Read aggregate billed/cost_source from SessionUsage so the row
        # matches the per-model breakdown items. Without this, a
        # tracker-only row would always show cost_source=agentos_estimate
        # while individual breakdown chips could be provider_billed — a
        # visible self-contradiction in the UI ("row says estimated but
        # every model says actual").
        usage_billed = float(getattr(usage, "billed_cost", 0.0) or 0.0)
        usage_estimate = float(usage.cost or 0.0)
        # ``total_cost`` mixes per-model billed (where available) with
        # estimates (where not), so a "mixed" session row matches the
        # breakdown sum instead of under-reporting the unbilled portion.
        usage_total = float(getattr(usage, "total_cost", usage_estimate) or 0.0)
        usage_cost_source = str(
            getattr(usage, "cost_source", "agentos_estimate") or "agentos_estimate"
        )
        if usage_billed > 0:
            # Real billed available — surface the mixed total (billed +
            # estimate-fallback for any unbilled model) as the row's
            # canonical cost so it matches the breakdown sum exactly.
            cost_fields["cost_usd"] = usage_total
            cost_fields["billed_cost_usd"] = usage_billed
            cost_fields["estimated_cost_usd"] = usage_estimate
            cost_fields["cost_source"] = usage_cost_source  # provider_billed or mixed
        else:
            cost_fields["cost_usd"] = usage_estimate
            cost_fields["estimated_cost_usd"] = usage_estimate
            cost_fields["cost_source"] = "agentos_estimate"
        row = _usage_row(
            session_key=session_key,
            model=usage.model_id or config_model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            **cost_fields,
            cache_read_tokens=getattr(usage, "cache_read_tokens", 0) or 0,
            cache_write_tokens=getattr(usage, "cache_write_tokens", 0) or 0,
            created_at=now_ms,
            updated_at=now_ms,
        )
        row["modelBreakdown"] = getattr(usage, "model_breakdown", [])
        rows.append(row)
    return rows


_BILLED_COST_SOURCES = frozenset({"provider_billed", "mixed"})


def _row_has_usage(row: Mapping[str, Any]) -> bool:
    return any(
        float(row.get(name) or 0.0) > 0.0
        for name in (
            "input_tokens",
            "output_tokens",
            "cost_usd",
            "billed_cost_usd",
            "estimated_cost_usd",
            "cache_read_tokens",
            "cache_write_tokens",
        )
    )


def _row_can_overlay_tracker_totals(row: Mapping[str, Any], tracker_row: Mapping[str, Any]) -> bool:
    """Allow tracker totals to cover the tiny done→persistence status race.

    ``usage.status`` normally prefers persisted rows because they are durable.
    During a just-finished turn, however, the in-memory tracker can already
    contain the final provider-billed totals while the session row is still at
    its zero defaults. In that narrow window, surfacing the tracker row avoids a
    visibly wrong "0 tokens / $0" status without overriding real persisted
    totals once they exist.
    """

    source = str(row.get("cost_source") or row.get("costSource") or "none")
    return (
        source in {"none", "unavailable"}
        and not _row_has_usage(row)
        and _row_has_usage(tracker_row)
    )


def _overlay_tracker_totals(row: dict[str, Any], tracker_row: Mapping[str, Any]) -> None:
    for snake, camel in (
        ("input_tokens", "inputTokens"),
        ("output_tokens", "outputTokens"),
        ("cost_usd", "costUsd"),
        ("billed_cost_usd", "billedCostUsd"),
        ("estimated_cost_usd", "estimatedCostUsd"),
        ("cost_source", "costSource"),
        ("missing_cost_entries", "missingCostEntries"),
        ("cache_read_tokens", "cacheReadTokens"),
        ("cache_write_tokens", "cacheWriteTokens"),
    ):
        value = tracker_row.get(snake, tracker_row.get(camel))
        row[snake] = value
        row[camel] = value
    row["cost_ephemeral"] = True
    row["costEphemeral"] = True
    if not row.get("model"):
        row["model"] = tracker_row.get("model")


def _reconcile_breakdown_to_row(row: dict[str, Any]) -> None:
    """Make per-model breakdown costs sum to the row's displayed total.

    **Fallback path**: when the in-memory tracker has captured real per-call
    ``billed_cost`` per model, the breakdown items already carry provider-billed
    figures and their sum already equals ``row.cost_usd`` by construction
    (since the row's ``billed_cost_usd`` and the per-model billed totals
    are accumulated from the same ``ProviderDoneEvent.billed_cost`` source
    values). In that case this function is a no-op — see
    the early-return guard below.

    The pro-rate path below remains for **disk-loaded sessions**: after a
    gateway restart, the in-memory ``UsageTracker._per_model`` is empty;
    only the aggregate ``billed_cost_usd`` survives on the persisted
    session row. If we still want to render *some* per-model breakdown
    (e.g. via tracker re-population from a future turn), and that
    breakdown happens to come back as estimate-only, the row total
    (billed) and the breakdown items (estimate) will drift due to the
    cache-blind pricing-table estimate (no cache_read pricing field in
    ``engine.pricing.ModelPrice``; see ``pricing.py:175-178``). Pro-rate
    each item's cost so the breakdown sums to the row's billed total
    while preserving the relative share implied by the estimates, and
    mark each item with ``cost_source: provider_billed_prorated`` so the
    UI can disclose that the figure is a computed split, not a per-model
    billing receipt.

    No-op when:
    - breakdown has 0 or 1 items (single-item rows already match by construction
      via the cost rollup path);
    - row is estimate-only (sums equal by construction);
    - row cost is 0 (no billed total to spread);
    - **all items already carry ``provider_billed`` and their sum matches the
      row total within 0.001**.
    """
    breakdown = row.get("modelBreakdown")
    if not isinstance(breakdown, list) or len(breakdown) <= 1:
        return
    cost_source = str(row.get("cost_source") or row.get("costSource") or "none")
    if cost_source not in _BILLED_COST_SOURCES:
        return
    row_cost = float(row.get("cost_usd") or row.get("costUsd") or 0.0)
    if row_cost <= 0.0:
        return

    def _item_cost(item: Mapping[str, Any]) -> float:
        return float(item.get("costUsd") or item.get("cost_usd") or 0.0)

    # Pro-rating exists only to correct drift between row.cost_usd and the
    # breakdown sum. If they already agree within 1/10th of a cent, there is no
    # drift to correct — no matter the per-item source. This covers two cases:
    #   - Pure billed: every item is provider_billed and matches by construction.
    #   - Mixed: some items provider_billed, others agentos_estimate; row
    #     uses SessionUsage.total_cost which sums billed-where-available plus
    #     estimate-where-not, so the breakdown sum matches and rebadging would
    #     be misleading.
    # Without this guard, mixed rows would falsely rebadge every item as
    # ``provider_billed_prorated`` and trigger the "split is estimated"
    # disclosure even though each item's individual source is already the
    # correct truth.
    items_for_check = [item for item in breakdown if isinstance(item, Mapping)]
    if items_for_check:
        items_sum = sum(_item_cost(item) for item in items_for_check)
        # 0.001 ≈ 1/10th of a cent; chosen because cost rollup rounds to 6
        # decimals (1e-6) and accumulating ~hundreds of float operations
        # rarely overshoots 1e-3. Tighter than that risks false-positives
        # under benign rounding; looser would let real drift slip through.
        if abs(items_sum - row_cost) <= 0.001:
            return

    estimated_sum = sum(_item_cost(item) for item in breakdown if isinstance(item, Mapping))
    dict_items = [item for item in breakdown if isinstance(item, dict)]

    def _stamp(item: dict, cost: float, estimate: float | None) -> None:
        item["costUsd"] = cost
        item["cost_usd"] = cost
        item["billedCostUsd"] = cost
        item["billed_cost_usd"] = cost
        if estimate is not None:
            item["estimatedCostUsd"] = round(estimate, 6)
            item["estimated_cost_usd"] = round(estimate, 6)
        item["costSource"] = "provider_billed_prorated"
        item["cost_source"] = "provider_billed_prorated"

    if estimated_sum <= 0.0:
        # All-zero estimates: split row cost equally. Absorb rounding loss
        # into the last item so the breakdown sums exactly to row_cost.
        n = len(dict_items)
        if n == 0:
            return
        equal = round(row_cost / float(n), 6)
        running = 0.0
        for idx, item in enumerate(dict_items):
            share = round(row_cost - running, 6) if idx == n - 1 else equal
            _stamp(item, share, None)
            running += share
        return

    scale = row_cost / estimated_sum
    running = 0.0
    last_idx = len(dict_items) - 1
    for idx, item in enumerate(dict_items):
        original = _item_cost(item)
        if idx == last_idx:
            # Last item absorbs the rounding remainder so sum == row_cost exactly.
            prorated = round(row_cost - running, 6)
        else:
            prorated = round(original * scale, 6)
        _stamp(item, prorated, original)
        running += prorated


def _append_tracker_only_rows(
    rows: list[dict[str, Any]],
    tracker_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge tracker rows into disk-loaded rows.

    Disk persistence (cost-rollup pipeline) records the final per-session model
    but no per-model breakdown. The in-memory tracker accumulates breakdown via
    ``SessionUsage._per_model`` while the session is alive. Without this merge,
    sessions that hit the billing path lose their breakdown on the next status
    fetch — the "auto · N models" UI never surfaces for auto-routed sessions
    even though the data is still in memory.

    Also reconciles per-model cost figures to the row total via
    ``_reconcile_breakdown_to_row`` so the expand-row sum equals the visible
    session cost for billed sessions (otherwise cache-discount blind estimates
    inflate the breakdown).
    """
    tracker_by_key = {tr["session"]: tr for tr in tracker_rows}
    seen = set()
    for row in rows:
        seen.add(row["session"])
        tracker_row = tracker_by_key.get(row["session"])
        if tracker_row and tracker_row.get("modelBreakdown") and not row.get("modelBreakdown"):
            row["modelBreakdown"] = tracker_row["modelBreakdown"]
        if tracker_row and _row_can_overlay_tracker_totals(row, tracker_row):
            _overlay_tracker_totals(row, tracker_row)
        _reconcile_breakdown_to_row(row)
    return rows + [row for row in tracker_rows if row["session"] not in seen]


def _only_sessions(rows: list[Any], allowed: set[str] | None, field: str) -> list[Any]:
    """*rows* whose *field* is one of the *allowed* session keys (all when ``None``)."""
    if allowed is None:
        return rows
    from agentos.session.keys import canonicalize_session_key

    return [r for r in rows if canonicalize_session_key(_field(r, field, "")) in allowed]


def _usage_totals(rows: list[dict[str, Any]]) -> dict[str, int | float]:
    total_in = sum(int(row["input_tokens"] or 0) for row in rows)
    total_out = sum(int(row["output_tokens"] or 0) for row in rows)
    total_cost = sum(float(row["cost_usd"] or 0.0) for row in rows)
    return {
        "input": total_in,
        "output": total_out,
        "cost": total_cost,
        "cache_read": sum(int(row["cache_read_tokens"] or 0) for row in rows),
        "cache_write": sum(int(row["cache_write_tokens"] or 0) for row in rows),
    }


async def _list_all_sessions(
    session_manager: Any,
    *,
    agent_id: str | None = None,
) -> list[Any]:
    """Page through every stored session (``list_sessions`` caps each call).

    Errors from ``list_sessions`` propagate so each handler keeps its own
    error behaviour instead of silently reporting a truncated session set.
    """
    page_size = 100
    offset = 0
    sessions: list[Any] = []
    seen: set[str] = set()
    while True:
        kwargs: dict[str, Any] = {"limit": page_size, "offset": offset}
        if agent_id is not None:
            kwargs["agent_id"] = agent_id
        rows = await session_manager.list_sessions(**kwargs)
        if not rows:
            return sessions
        added = 0
        for row in rows:
            key = _field(row, "session_key")
            if isinstance(key, str):
                if key in seen:
                    continue
                seen.add(key)
            sessions.append(row)
            added += 1
        if len(rows) < page_size or added == 0:
            return sessions
        offset += page_size


@_d.method("usage.status", CONTROL_AND_CHANNEL)
async def _handle_usage_status(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Token and cost totals per session.

    A connection the gateway recognizes as an agent's sees only its own
    session and the ones it spawned that it may read
    (``session_read_access``), and its totals are theirs.
    """
    from agentos.gateway.session_read_access import (
        agent_visible_sessions,
        authorize_session_access,
    )

    now_ms = _now_ms()
    visible = await agent_visible_sessions(ctx)
    allowed = None if visible is None else set(visible)
    tracker_rows = _only_sessions(_tracker_rows(ctx, now_ms=now_ms), allowed, "session")

    if ctx.session_manager is None:
        totals = _usage_totals(tracker_rows)
        return {
            "totalSessions": len(tracker_rows),
            "activeSessions": len(tracker_rows),
            "totalInputTokens": totals["input"],
            "totalOutputTokens": totals["output"],
            "totalTokens": totals["input"] + totals["output"],
            "totalCostUsd": round(float(totals["cost"]), 6),
            "totalCacheReadTokens": totals["cache_read"],
            "totalCacheWriteTokens": totals["cache_write"],
            "sessions": tracker_rows,
        }
    try:
        requested_session_key = None
        if isinstance(params, Mapping):
            requested_session_key = (
                params.get("sessionKey") or params.get("session_key") or params.get("key")
            )
        if requested_session_key and allowed is not None:
            await authorize_session_access(ctx, str(requested_session_key))
        sessions = _only_sessions(
            await _list_all_sessions(ctx.session_manager), allowed, "session_key"
        )
        if requested_session_key and not any(
            _field(s, "session_key", "") == requested_session_key for s in sessions
        ):
            storage = get_session_storage(ctx.session_manager)
            if storage and hasattr(storage, "get_session"):
                try:
                    node = await storage.get_session(requested_session_key)
                    if node is not None:
                        sessions.append(
                            node.model_dump(mode="json") if hasattr(node, "model_dump") else node
                        )
                except Exception:
                    pass
        rows = []
        active = sum(1 for s in sessions if _field(s, "status", "") == "running")
        for s in sessions:
            input_tokens = _first_field(s, "input_tokens", "total_input_tokens", default=0) or 0
            output_tokens = _first_field(s, "output_tokens", "total_output_tokens", default=0) or 0
            cache_read = _field(s, "cache_read", 0) or 0
            cache_write = _field(s, "cache_write", 0) or 0
            cost_fields = _resolved_session_cost_fields(
                s,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read,
                cache_write_tokens=cache_write,
            )

            # Resolve model: session record > model_override > config default
            session_model = _field(s, "model") or _field(s, "model_override")
            if not session_model and ctx.config:
                session_model = getattr(ctx.config.llm, "model", None)
            session_key = _field(s, "session_key", "unknown")
            context_status = await _context_status(
                s,
                ctx=ctx,
                session_key=session_key,
                model=session_model,
                allow_transcript_estimate=requested_session_key == session_key,
            )
            rows.append(
                _usage_row(
                    session_key=session_key,
                    model=session_model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    **cost_fields,
                    cache_read_tokens=cache_read,
                    cache_write_tokens=cache_write,
                    created_at=_field(s, "created_at"),
                    updated_at=_field(s, "updated_at"),
                    started_at=_field(s, "started_at"),
                    ended_at=_field(s, "ended_at"),
                    context_status=context_status,
                )
            )
        rows = _append_tracker_only_rows(rows, tracker_rows)
        totals = _usage_totals(rows)
        tracker_only_count = len(rows) - len(sessions)
        return {
            "totalSessions": len(rows),
            "activeSessions": active + tracker_only_count,
            "totalInputTokens": totals["input"],
            "totalOutputTokens": totals["output"],
            "totalTokens": totals["input"] + totals["output"],
            "totalCostUsd": round(float(totals["cost"]), 6),
            "totalCacheReadTokens": totals["cache_read"],
            "totalCacheWriteTokens": totals["cache_write"],
            "sessions": rows,
        }
    except (AttributeError, NotImplementedError):
        totals = _usage_totals(tracker_rows)
        return {
            "totalSessions": len(tracker_rows),
            "activeSessions": len(tracker_rows),
            "totalInputTokens": totals["input"],
            "totalOutputTokens": totals["output"],
            "totalTokens": totals["input"] + totals["output"],
            "totalCostUsd": round(float(totals["cost"]), 6),
            "totalCacheReadTokens": totals["cache_read"],
            "totalCacheWriteTokens": totals["cache_write"],
            "sessions": tracker_rows,
        }


@_d.method("usage.cost")
async def _handle_usage_cost(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Cost per session and model, from the per-call history once it has a row.

    Before the first recorded call the answer falls back to the session
    store's lifetime totals (which cannot be cut by date, tool or skill).
    Once anything is recorded, a filter that matches nothing is an empty
    answer, never the lifetime totals. ``source`` says which (``records`` or
    ``session_totals``) and ``recordedSince`` is the first recorded call
    (epoch ms, None before it). Dates are UTC days. A caller holding an
    agent token reads its own agent's usage only; any other connection the
    gateway recognizes as an agent's (an open agent shell, an agent process)
    is refused, as in ``usage.daily``.

    At most ``limit`` breakdown rows come back, most recent first (default
    ``DEFAULT_USAGE_COST_LIMIT``, at most ``MAX_USAGE_COST_LIMIT``);
    ``truncated`` says whether more rows matched. ``totalCostUsd`` always
    covers every matching row, truncated or not, so existing readers of the
    total see the same figure as before the cap.

    ``missedCalls`` is true when a call made in the date range could not be
    recorded: the figures are then too low. Whose call it was is not known, so
    the other filters do not narrow it. Lifetime totals do not lose calls this
    way, so with ``session_totals`` it is false.
    """
    from agentos.gateway.agent_surface import recognized_agent

    query_params: dict[str, Any] = {}
    if isinstance(params, Mapping):
        query_params = {
            # Not ``or``: a present but empty or falsy date is invalid, not "no filter".
            "start_date": _first_given(params, "startDate", "start_date"),
            "end_date": _first_given(params, "endDate", "end_date"),
            "agent_id": params.get("agentId") or params.get("agent_id"),
            "channel_type": params.get("channelType")
            or params.get("channel_type")
            or params.get("channel"),
            "tool_name": params.get("toolName") or params.get("tool_name") or params.get("tool"),
            "skill": params.get("skill"),
            "session_key": params.get("sessionKey")
            or params.get("session_key")
            or params.get("key"),
        }

    for field, name in (("start_date", "startDate"), ("end_date", "endDate")):
        parsed = _iso_date(query_params.get(field), name)
        query_params[field] = parsed.isoformat() if parsed is not None else None

    raw_limit = params.get("limit") if isinstance(params, Mapping) else None
    if raw_limit is None:
        limit = DEFAULT_USAGE_COST_LIMIT
    elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        raise ValueError("params.limit is a whole number")
    elif not 1 <= raw_limit <= MAX_USAGE_COST_LIMIT:
        raise ValueError(f"params.limit is between 1 and {MAX_USAGE_COST_LIMIT}")
    else:
        limit = raw_limit

    binding = recognized_agent(ctx)
    if binding is not None:
        # Only a token names its agent; a shell window or process binding
        # holds a session key at most, and the user's own CLI is bound to an
        # open window too, so narrowing those would mislabel the user's report.
        own_agent = binding.agent_id if binding.via == "token" else None
        asked = query_params.get("agent_id")
        key = query_params.get("session_key")
        if (
            not own_agent
            or (asked and normalize_agent_id(asked) != normalize_agent_id(own_agent))
            or (key and _session_agent(key) != normalize_agent_id(own_agent))
        ):
            raise RpcHandlerError(
                "usage.operator_required",
                _COST_REFUSED_WINDOW if binding.via == "window" else _COST_REFUSED,
                details=binding.to_dict(),
            )
        query_params["agent_id"] = normalize_agent_id(own_agent)

    rows = []
    truncated = False
    total_cost: float | None = None
    recorded_since: int | None = None
    missed_calls = False
    tracker = ctx.usage_tracker
    if tracker is not None:
        # A persisted tracker reads SQLite: keep that off the event loop.
        if hasattr(tracker, "query_usage_page"):
            rows, truncated, total_cost = await asyncio.to_thread(
                tracker.query_usage_page, limit=limit, **query_params
            )
        else:
            rows = await asyncio.to_thread(tracker.query_usage, **query_params)
            truncated = len(rows) > limit
            total_cost = sum(float(r["costUsd"] or 0.0) for r in rows)
            rows = rows[:limit]
        if hasattr(tracker, "recorded_since"):
            try:
                recorded_since = await asyncio.to_thread(tracker.recorded_since)
                if recorded_since is not None and hasattr(tracker, "missed_calls"):
                    missed_calls = await asyncio.to_thread(
                        tracker.missed_calls,
                        start_date=query_params["start_date"],
                        end_date=query_params["end_date"],
                    )
            except Exception as exc:
                # Not "no history": lifetime totals would pass for a filtered answer.
                raise RpcHandlerError(
                    "usage.history_unavailable",
                    f"The usage history could not be read ({exc}); try again.",
                    retryable=True,
                ) from exc
    recorded = recorded_since is not None
    source = "records" if rows or recorded else "session_totals"

    if not rows and not recorded and ctx.session_manager is not None:
        if (
            query_params.get("tool_name")
            or query_params.get("skill")
            or query_params.get("start_date")
            or query_params.get("end_date")
        ):
            raise ValueError(
                "The cost ledger returned no records, and the fallback session-level summary "
                "cannot filter by tool name, skill, or date range."
            )
        try:
            target_key = query_params.get("session_key")
            target_agent = query_params.get("agent_id")
            if target_key:
                storage = get_session_storage(ctx.session_manager)
                single_node = None
                if storage and hasattr(storage, "get_session"):
                    single_node = await storage.get_session(target_key)
                if single_node is not None:
                    sessions = [
                        single_node.model_dump(mode="json")
                        if hasattr(single_node, "model_dump")
                        else single_node
                    ]
                else:
                    sessions = await _list_all_sessions(ctx.session_manager)
            elif target_agent:
                sessions = await _list_all_sessions(ctx.session_manager, agent_id=target_agent)
            else:
                sessions = await _list_all_sessions(ctx.session_manager)

            for s in sessions:
                s_key = _field(s, "session_key", "unknown")
                tracker_agent, tracker_channel = (
                    ctx.usage_tracker.get_session_scope(s_key)
                    if ctx.usage_tracker
                    else ("unknown", "unknown")
                )
                agent_id = _field(s, "agent_id") or tracker_agent or "unknown"
                channel = (
                    _field(s, "channel")
                    or _field(s, "last_channel")
                    or tracker_channel
                    or "unknown"
                )

                if query_params.get("session_key") and query_params["session_key"] != s_key:
                    continue
                if query_params.get("agent_id") and query_params["agent_id"] != agent_id:
                    continue
                if query_params.get("channel_type") and query_params["channel_type"] != channel:
                    continue

                input_tokens = _first_field(s, "input_tokens", "total_input_tokens", default=0) or 0
                output_tokens = (
                    _first_field(s, "output_tokens", "total_output_tokens", default=0) or 0
                )
                cache_read = _field(s, "cache_read", 0) or 0
                cache_write = _field(s, "cache_write", 0) or 0
                cost_fields = _resolved_session_cost_fields(
                    s,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cache_read_tokens=cache_read,
                    cache_write_tokens=cache_write,
                )
                rows.append(
                    {
                        "sessionKey": s_key,
                        "model": _field(s, "model", "unknown"),
                        "provider": "unknown",
                        "agentId": agent_id,
                        "channelType": channel,
                        "toolName": None,
                        "skill": None,
                        "inputTokens": input_tokens,
                        "outputTokens": output_tokens,
                        "cacheReadTokens": cache_read,
                        "cacheWriteTokens": cache_write,
                        "costUsd": cost_fields.get("cost_usd", 0.0),
                        "billedCostUsd": cost_fields.get("billed_cost_usd", 0.0),
                        "estimatedCostUsd": cost_fields.get("estimated_cost_usd", 0.0),
                        "costSource": cost_fields.get("cost_source", "spend_ledger"),
                        "missingCostEntries": cost_fields.get("missing_cost_entries", 0),
                        "costEphemeral": cost_fields.get("cost_ephemeral", False),
                        "createdAt": _field(s, "created_at"),
                        "updatedAt": _field(s, "updated_at"),
                        "startedAt": _field(s, "started_at"),
                        "endedAt": _field(s, "ended_at"),
                    }
                )
        except Exception:
            pass
        # The lifetime-totals fallback is capped like the records answer;
        # its total likewise covers every session that matched.
        truncated = len(rows) > limit
        total_cost = sum(float(r["costUsd"] or 0.0) for r in rows)
        rows = rows[:limit]

    if rows or ctx.usage_tracker is not None or ctx.session_manager is not None:
        formatted_rows = []
        for r in rows:
            cost = round(r["costUsd"] or 0.0, 6)
            billed_cost = round(r["billedCostUsd"] or 0.0, 6)
            cost_source = r.get("costSource", "spend_ledger")
            estimated_cost = round(
                r.get("estimatedCostUsd") if r.get("estimatedCostUsd") is not None else cost, 6
            )
            missing_entries = r.get("missingCostEntries", 0)
            cost_ephemeral = r.get("costEphemeral", False)

            row = {
                "sessionKey": r["sessionKey"],
                "inputTokens": r["inputTokens"],
                "outputTokens": r["outputTokens"],
                "costUsd": cost,
                "billedCostUsd": billed_cost,
                "estimatedCostUsd": estimated_cost,
                "costSource": cost_source,
                "missingCostEntries": missing_entries,
                "costEphemeral": cost_ephemeral,
                "cacheReadTokens": r["cacheReadTokens"],
                "cacheWriteTokens": r["cacheWriteTokens"],
                "createdAt": r["createdAt"],
                "updatedAt": r.get("updatedAt", r["createdAt"]),
                "startedAt": r.get("startedAt", r["createdAt"]),
                "endedAt": r.get("endedAt", r["createdAt"]),
                "model": r["model"],
                "provider": r["provider"],
                "agentId": r["agentId"],
                "channelType": r["channelType"],
                "toolName": r["toolName"],
                "skill": r["skill"],
                "contextStatus": None,
                # Compatibility fields
                "session": r["sessionKey"],
                "key": r["sessionKey"],
                "input_tokens": r["inputTokens"],
                "output_tokens": r["outputTokens"],
                "cost_usd": cost,
                "billed_cost_usd": billed_cost,
                "estimated_cost_usd": estimated_cost,
                "cost_source": cost_source,
                "missing_cost_entries": missing_entries,
                "cost_ephemeral": cost_ephemeral,
                "cache_read_tokens": r["cacheReadTokens"],
                "cache_write_tokens": r["cacheWriteTokens"],
                "created_at": r["createdAt"],
                "updated_at": r.get("updatedAt", r["createdAt"]),
                "started_at": r.get("startedAt", r["createdAt"]),
                "ended_at": r.get("endedAt", r["createdAt"]),
                "agent_id": r["agentId"],
                "channel_type": r["channelType"],
                "channel": r["channelType"],
                "tool_name": r["toolName"],
            }
            formatted_rows.append(row)

        if total_cost is None:
            total_cost = sum(float(r["costUsd"] or 0.0) for r in formatted_rows)
        return {
            "breakdown": formatted_rows,
            "totalCostUsd": round(total_cost, 6),
            "source": source,
            "recordedSince": recorded_since,
            "missedCalls": missed_calls,
            "truncated": truncated,
            "limit": limit,
        }

    return {
        "breakdown": [],
        "totalCostUsd": 0.0,
        "source": source,
        "recordedSince": recorded_since,
        "missedCalls": missed_calls,
        "truncated": False,
        "limit": limit,
    }


_COST_REFUSED = (
    "Another agent's usage is the user's; an agent reads its own agent's usage "
    "only, with its agent token."
)
_COST_REFUSED_WINDOW = (
    "An agent's shell command is running, so this connection counts as that agent's "
    "and the user's cost report is refused. Run it again once the command ends."
)


def _first_given(params: Mapping[str, Any], *names: str) -> Any:
    """The first of ``names`` present with a value other than None."""
    for name in names:
        if params.get(name) is not None:
            return params[name]
    return None


def _session_agent(key: Any) -> str | None:
    """The agent an ``agent:<id>:…`` session key belongs to; None for any other key."""
    if not isinstance(key, str):
        return None
    text = key.strip()
    if not (text.startswith("agent:") or text.startswith("subagent:agent:")):
        return None
    return parse_agent_id(text)


_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
# Far enough from date.min/max that a range default or a day's end never overflows.
_MIN_YEAR, _MAX_YEAR = 1970, 9998
_UTC_OFFSET = re.compile(r"^(?:UTC|GMT)?([+-])(\d{1,2})(?::?(\d{2}))?$")


def _offset_zone(minutes: int) -> tuple[tzinfo, str]:
    sign = "-" if minutes < 0 else "+"
    hours, mins = divmod(abs(minutes), 60)
    return timezone(timedelta(minutes=minutes)), f"{sign}{hours:02d}:{mins:02d}"


def _time_zone(raw: Any, fallback_offset: Any = None) -> tuple[tzinfo, str]:
    """An IANA zone (``Europe/Berlin``) or a UTC offset (``+07:00``); UTC when absent.

    ``fallback_offset`` (minutes east of UTC) is used when this host cannot
    resolve the zone name: a browser may name a zone by a legacy alias
    (``Asia/Saigon``) that a slimmed system tz database leaves out. A fixed
    offset is exact except across a DST change inside the range.
    """
    if raw is None or raw == "":
        return UTC, "UTC"
    if not isinstance(raw, str):
        raise ValueError("params.timeZone must be a string")
    text = raw.strip()
    if text.upper() in {"UTC", "GMT", "Z"}:
        return UTC, "UTC"
    match = _UTC_OFFSET.match(text.upper())
    if match:
        sign, hours, minutes = match.group(1), int(match.group(2)), int(match.group(3) or 0)
        if hours > 14 or minutes >= 60:
            raise ValueError(f"params.timeZone {raw!r} is not a valid UTC offset")
        total = hours * 60 + minutes
        return _offset_zone(-total if sign == "-" else total)
    try:
        return ZoneInfo(text), text
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        if (
            isinstance(fallback_offset, int)
            and not isinstance(fallback_offset, bool)
            and abs(fallback_offset) <= 14 * 60
        ):
            return _offset_zone(fallback_offset)
        raise ValueError(
            f"params.timeZone {raw!r} is not an IANA time zone or a UTC offset like +07:00"
        ) from exc


def _iso_date(raw: Any, field: str) -> date | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"params.{field} must be a YYYY-MM-DD string")
    try:
        parsed = date.fromisoformat(raw) if _ISO_DATE.fullmatch(raw) else None
    except ValueError:
        parsed = None
    if parsed is None:
        raise ValueError(f"params.{field} must be a YYYY-MM-DD date")
    if not _MIN_YEAR <= parsed.year <= _MAX_YEAR:
        raise ValueError(f"params.{field} must be a date between {_MIN_YEAR} and {_MAX_YEAR}")
    return parsed


@_d.method("usage.daily")
async def _handle_usage_daily(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Usage per day for a date range, from the per-call ``usage_records`` history.

    ``startDate``/``endDate`` are inclusive local dates in ``timeZone`` (IANA
    name or UTC offset, default UTC; ``utcOffsetMinutes`` stands in for a
    name this host cannot resolve); the range defaults to the last 7 days
    and is capped at ``MAX_DAILY_RANGE_DAYS``. Usage across every agent is the
    operator's, so a connection the gateway recognizes as an agent's is
    refused. ``recording`` is False when the gateway keeps no history (an
    in-memory tracker); the figures are then empty, not invented.

    The result carries ``days``, ``models``, ``agents`` and ``totals`` for the
    same window. ``agents`` holds one row per agent id (``agentId``, token and
    cost sums, ``modelCalls``, ``sessions``), costliest first; usage recorded
    with no agent id is grouped under ``agentId`` ``""``. Coding-agent
    harness turns are not recorded per call yet, so they are in none of these.
    A day whose ``missedCalls`` is true had calls that could not be recorded.
    """
    from agentos.gateway.agent_surface import recognized_agent

    binding = recognized_agent(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "usage.operator_required",
            "Usage across all agents is the user's; an agent reads its own session's "
            "usage with usage.status.",
            details=binding.to_dict(),
        )
    p = params if isinstance(params, Mapping) else {}
    tz, tz_name = _time_zone(p.get("timeZone", p.get("time_zone")), p.get("utcOffsetMinutes"))
    end = _iso_date(p.get("endDate", p.get("end_date")), "endDate")
    start = _iso_date(p.get("startDate", p.get("start_date")), "startDate")
    if end is None:
        end = datetime.now(tz).date()
    if start is None:
        start = end - timedelta(days=6)
    if start > end:
        raise ValueError("params.startDate must not be after params.endDate")
    if (end - start).days + 1 > MAX_DAILY_RANGE_DAYS:
        raise ValueError(f"the date range is limited to {MAX_DAILY_RANGE_DAYS} days")

    tracker = ctx.usage_tracker
    result = None
    if tracker is not None and hasattr(tracker, "daily_usage"):
        result = await asyncio.to_thread(tracker.daily_usage, start=start, end=end, tz=tz)
    head = {"timeZone": tz_name, "startDate": start.isoformat(), "endDate": end.isoformat()}
    if result is None:
        return {
            **head,
            "recording": False,
            "days": [],
            "models": [],
            "agents": [],
            "totals": None,
            "recordedSince": None,
        }
    return {**head, "recording": True, **result}


@_d.method("usage.quota")
async def _handle_usage_quota(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """The Claude Code and Codex subscription windows (5-hour and weekly).

    Each account's ``windows`` hold ``used_pct``, ``resets_at`` (epoch
    seconds), ``observed_at``, ``source`` and ``stale`` (the window has reset
    since the reading, or a reading without a reset time is old). Read from
    what the CLIs reported in runs the gateway performed; nothing is fetched.
    ``deferPct`` is ``[usage] quota_defer_pct`` (0: scheduled runs never wait).
    """
    from agentos.gateway.agent_surface import recognized_agent
    from agentos.subscription_quota import quota_report

    binding = recognized_agent(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "usage.operator_required",
            "Subscription quota windows are the user's accounts' figures.",
            details=binding.to_dict(),
        )
    report = await asyncio.to_thread(quota_report)
    usage_cfg = getattr(getattr(ctx, "config", None), "usage", None)
    report["deferPct"] = int(getattr(usage_cfg, "quota_defer_pct", 90))
    return report
