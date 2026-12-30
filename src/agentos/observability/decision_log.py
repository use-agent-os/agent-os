"""Per-turn structured decision log.

A :class:`DecisionEntry` is one row appended to
``~/.agentos/logs/decisions-YYYYMMDD.jsonl`` at the end of every completed turn.
Writes are best-effort and never block turn execution (see
``engine/runtime.py``).

Raw prompt bytes are **never** written to the default log — only hashes.
When ``AGENTOS_DEBUG_LOG=1``, a mirror of the structured entry is written
under ``~/.agentos/logs/debug/`` for operator debugging.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import structlog

from agentos.bootstrap_types import BootstrapFileReport
from agentos.paths import default_agentos_home
from agentos.redact import mask_url_userinfo

log = structlog.get_logger(__name__)

SCHEMA_VERSION = 16
_INTENT_SUMMARY_MAX_CHARS = 500
#: Group 1 is an address. The second alternative takes a run of the same
#: characters that is none, in one piece: a run without an ``@`` was tried again
#: from every word in it, and one message of 100 KB held the gateway for half a
#: minute.
_EMAIL_RE = re.compile(
    r"(\b[A-Z0-9._%+-]++@[A-Z0-9.-]+\.[A-Z]{2,}\b)|\b[A-Z0-9._%+-]++", re.IGNORECASE
)
_URL_RE = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)
_SECRET_ASSIGN_RE = re.compile(
    r"\b(api[_-]?key|token|secret|password|authorization)\s*[:=]\s*([^\s,;]+)",
    re.IGNORECASE,
)
_LONG_SECRET_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|[A-Za-z0-9_/-]{32,})\b")
_ABS_PATH_RE = re.compile(r"(?<!\w)(?:/home/[^/\s]+|/Users/[^/\s]+|/root)(?:/[^\s]+)*")
#: Windows user-profile paths (``C:\Users\<name>\...``, or the forward-slash
#: spelling some shells accept). ``_ABS_PATH_RE`` only covers POSIX; without
#: this, a Windows user's pasted file path -- machine-local, carrying their
#: username -- passed through this function completely unredacted.
_WIN_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/]Users[\\/][^\\/\s]+(?:[\\/][^\s]+)*",
    re.IGNORECASE,
)

RoutingSource = Literal[
    "llm_judge",
    "judge_unavailable",
    "pilot_v1",
    "pilot_unavailable",
    "jev",
    "jev_unavailable",
    "cache",
    "image_route",
    "fts",
    "substring",
    "none",
]


@dataclass
class SavingsTelemetry:
    """Per-turn savings telemetry."""

    # Pilot Router (local ML + heuristic)
    routed_model: str | None = None
    baseline_model: str | None = None
    routing_confidence: float | None = None
    routing_savings_pct: float | None = None
    routing_savings_usd_estimated_vs_baseline: float | None = None

    # Tool-result projection
    tool_projection_applied: bool = False
    tool_projection_calls: int = 0
    tool_projection_tokens_before: int = 0
    tool_projection_tokens_after: int = 0
    tool_projection_tokens_saved: int = 0
    tool_result_store_writes: int = 0
    tool_result_store_skips: int = 0

    # Thinking mode
    thinking_mode: str | None = None

    # Short-reply prompt enforcement
    short_reply_active: bool = False
    short_reply_savings_tokens_estimated: int = 0
    short_reply_savings_usd_estimated_vs_baseline: float | None = None

    # Cache Hit (5th mechanism)
    cache_hit_active: bool = False
    cache_hit_tokens_saved: int = 0
    cache_hit_usd_estimated_vs_baseline: float | None = None

    # Billed cost from provider telemetry. Not used by the popup savings score.
    billed_cost_usd: float | None = None
    cost_usd: float | None = None
    cost_source: str | None = None

    # Comprehensive per-turn popup score from token counts and model prices.
    # Cache-hit and billed-cost effects remain separate telemetry.
    total_savings_pct: float | None = None
    total_savings_usd: float | None = None


@dataclass
class PipelineStepRecord:
    """One row per pipeline step, populated by ``run_pipeline``.

    A record is emitted on the success, fail-open (exception), and
    skipped-by-gate (early-return) paths.
    """

    step_name: str
    applied: bool
    routed_tier: str | None = None
    filtered_skill_ids: list[str] | None = None
    routing_source: RoutingSource = "none"
    confidence: float | None = None
    fallback_reason: str | None = None


@dataclass
class DecisionEntry:
    """Canonical per-turn decision-log row."""

    turn_id: str
    session_key: str
    prompt_hash: str
    system_prompt_hash: str
    tool_list_hash: str
    tool_choice: str
    tokens_input: int
    tokens_output: int
    model: str
    provider: str
    latency_ms: int
    ts: str
    session_id: str | None = None
    session_intent: str | None = None
    intent_summary: str | None = None
    trace_id: str | None = None
    tool_profile: str | None = None
    system_chars: int = 0
    tool_count: int = 0
    tools_schema_chars: int = 0
    skill_count: int = 0
    skills_prompt_chars: int = 0
    #: How the skills block was rendered — see injector.RENDER_MODE_*.
    skills_render_mode: str | None = None
    #: The cap descriptions were shortened to, when they were.
    skills_description_max_chars: int | None = None
    memory_md_present: bool = False
    daily_notes_omitted: bool = False
    daily_notes_count_before_omit: int = 0
    daily_notes_policy_reason: str | None = None
    injected_workspace_files_count: int = 0
    bootstrap_files: list[BootstrapFileReport] = field(default_factory=list)
    memory_mode_fingerprint: dict[str, str] = field(default_factory=dict)
    retrieval_mode: str | None = None
    cache_mode: str | None = None
    cache_base_hash: str | None = None
    cache_dynamic_hash: str | None = None
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    resolved_model: str | None = None
    alias_resolution_chain: list[str] = field(default_factory=list)
    provider_after_rewrite: str | None = None
    cache_legacy_hash: str | None = None
    cache_shadow_final_hash: str | None = None
    cache_key_collision: bool = False
    reasoning_hint_resolved: str | None = None
    cache_base_chars: int = 0
    cache_dynamic_chars: int = 0
    runtime_context_hash: str | None = None
    runtime_context_chars: int = 0
    skills_invoked: list[str] = field(default_factory=list)
    pipeline_steps: list[PipelineStepRecord] = field(default_factory=list)
    savings: SavingsTelemetry = field(default_factory=SavingsTelemetry)
    # Normalized stop reason of the turn's last provider call (``end_turn``,
    # ``max_tokens``, ``refusal``...). ``refusal_category`` is the provider's
    # safety category when the model declined. Added in schema 15.
    stop_reason: str | None = None
    refusal_category: str | None = None
    # Wall-clock breakdown of the turn (engine/turn_timing.py
    # ``TurnTiming.summary()``): totals in integer ms, per-stage durations,
    # per provider call and per tool batch detail. Empty for rows written
    # before schema 16. Added in schema 16.
    timing: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION


def _hash16(text: str) -> str:
    """Return the first 16 hex chars of the sha256 digest."""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def build_intent_summary(message: str, max_chars: int = _INTENT_SUMMARY_MAX_CHARS) -> str:
    """Return a bounded, redacted intent hint for history aggregation.

    Default decision logs still avoid raw prompt storage. This derived summary
    preserves enough task shape for history mining while removing common
    secrets, emails, URLs, and machine-local absolute paths.
    """

    text = " ".join(str(message or "").split())
    if not text:
        return ""
    text = _URL_RE.sub("[url]", text)
    # Before _EMAIL_RE, and shared with redact.py rather than spelled again
    # here: a password in URL userinfo is a credential whatever the scheme,
    # and none of the four patterns in this function reached one. A DSN went
    # into the log verbatim unless its host was shaped like a mail domain, in
    # which case _EMAIL_RE swallowed `user:password@host` as an address --
    # coverage that held only by accident and not at all for an IP, a bare
    # service name or a port, which is what a container setup produces.
    text = mask_url_userinfo(text, mask="[secret]")
    text = _EMAIL_RE.sub(lambda m: "[email]" if m.group(1) else m.group(0), text)
    text = _SECRET_ASSIGN_RE.sub(lambda m: f"{m.group(1)}=[secret]", text)
    # Path redaction runs before the generic long-secret catch-all: a
    # realistic path (most are 32+ chars once a couple of directories deep)
    # otherwise matches _LONG_SECRET_RE's bare alnum/slash/hyphen run first,
    # producing a stray unredacted prefix/suffix around "[secret]" instead
    # of this function's own, more informative "[path:basename]".
    #
    # _WIN_PATH_RE runs before _ABS_PATH_RE: a forward-slash Windows path
    # (`C:/Users/...`, a spelling some shells accept) also satisfies
    # _ABS_PATH_RE's own `/Users/...` alternative -- the ":" right before it
    # isn't a word character, so _ABS_PATH_RE's negative lookbehind doesn't
    # block it either. Left to run first, _ABS_PATH_RE would consume just
    # the "/Users/..." tail and strand the "C:" drive letter unredacted
    # ahead of it. Matching the drive-letter form whole, first, avoids that.
    text = _WIN_PATH_RE.sub(_redact_path_keep_basename, text)
    text = _ABS_PATH_RE.sub(_redact_path_keep_basename, text)
    text = _LONG_SECRET_RE.sub("[secret]", text)
    if len(text) > max_chars:
        text = text[: max(0, max_chars - 1)].rstrip() + "…"
    return text


def _redact_path_keep_basename(match: re.Match[str]) -> str:
    # Separator-aware: shared by _ABS_PATH_RE (POSIX, "/") and _WIN_PATH_RE
    # (Windows, "\" or "/"). A "/"-only split left a Windows match's basename
    # as the entire matched string -- including the username -- since a pure
    # backslash path has no "/" to split on at all.
    stripped = match.group(0).rstrip("/\\")
    basename = re.split(r"[\\/]", stripped)[-1]
    return f"[path:{basename}]" if basename else "[path]"


def _default_log_dir() -> Path:
    """Resolve the decision-log directory.

    Honours the ``AGENTOS_LOG_DIR`` env override; defaults to the user-level
    ``~/.agentos/logs`` directory.
    """

    return Path(os.environ.get("AGENTOS_LOG_DIR", str(default_agentos_home() / "logs")))


def compute_hashes(
    prompt: str,
    system_prompt: str,
    tool_list: list[str],
) -> tuple[str, str, str]:
    """Compute the three canonical hashes for a turn.

    Tool-list hash sorts the names first so equivalent tool sets produce
    identical hashes regardless of enumeration order.
    """

    return (
        _hash16(prompt),
        _hash16(system_prompt),
        _hash16("\n".join(sorted(tool_list))),
    )


def write_decision_entry(
    entry: DecisionEntry,
    log_dir: Path | None = None,
) -> Path:
    """Append ``entry`` as one JSON line; return the file path written to."""

    log_dir = log_dir or _default_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    day = datetime.now(UTC).strftime("%Y%m%d")
    path = log_dir / f"decisions-{day}.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")

    # Debug mirror: opt-in via AGENTOS_DEBUG_LOG=1. Mirrors the *structured*
    # entry, never raw prompt bytes. Reuses `day` so primary and debug files
    # cannot drift across a UTC midnight rollover between writes.
    if os.environ.get("AGENTOS_DEBUG_LOG") == "1":
        debug_dir = log_dir / "debug"
        debug_dir.mkdir(parents=True, exist_ok=True)
        debug_path = debug_dir / f"decisions-{day}-raw.jsonl"
        with debug_path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {"turn_id": entry.turn_id, "entry": asdict(entry)},
                    ensure_ascii=False,
                )
                + "\n"
            )

    return path


def load_entries(path: Path) -> list[DecisionEntry]:
    """Read a decisions JSONL file and return hydrated DecisionEntry records.

    Unknown fields are ignored so readers tolerate a future schema bump that
    adds attributes (additive-only policy; see SCHEMA_VERSION). Malformed or
    partial lines are skipped so an interrupted write (SIGKILL mid-turn,
    disk-full, etc.) does not poison every reader of that day's log.
    """

    if not path.is_file():
        return []

    entries: list[DecisionEntry] = []
    skipped = 0
    for line_no, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
            payload = _coerce_decision_payload(payload)
            steps_payload = payload.pop("pipeline_steps", [])
            steps = [
                PipelineStepRecord(**_filter_payload(PipelineStepRecord, s))
                for s in steps_payload
                if isinstance(s, dict)
            ]
            bootstrap_payload = payload.pop("bootstrap_files", [])
            bootstrap_files = [
                BootstrapFileReport(**_filter_payload(BootstrapFileReport, item))
                for item in bootstrap_payload
                if isinstance(item, dict)
            ]
            savings_payload = payload.pop("savings", {})
            savings = SavingsTelemetry(
                **_filter_payload(SavingsTelemetry, savings_payload)
            )
            entries.append(
                DecisionEntry(
                    pipeline_steps=steps,
                    bootstrap_files=bootstrap_files,
                    savings=savings,
                    **_filter_payload(DecisionEntry, payload),
                )
            )
        except (json.JSONDecodeError, ValueError, TypeError, AttributeError) as exc:
            # A bad line (truncated write, wrong shape) must not crash every
            # reader of this log. Mirror the tolerance of
            # ``decision_log_aggregate.parse_log_line`` so the two readers
            # of the same append-only file agree on what is fatal.
            skipped += 1
            log.debug(
                "decision_log.skipped_malformed_line",
                path=str(path),
                line_no=line_no,
                error=type(exc).__name__,
                error_message=str(exc),
            )
    if skipped:
        log.warning(
            "decision_log.skipped_malformed_lines",
            path=str(path),
            skipped=skipped,
            loaded=len(entries),
        )
    return entries


def _filter_payload(cls: type, payload: dict) -> dict:
    """Drop fields unknown to ``cls`` so readers tolerate future log schemas."""

    allowed = {f.name for f in fields(cls)}
    return {k: v for k, v in payload.items() if k in allowed}


def _coerce_decision_payload(payload: dict) -> dict:
    """Normalize legacy decision-log rows into the current identity shape."""

    normalized = dict(payload)
    if "session_key" not in normalized:
        legacy_session = normalized.get("session_id", "")
        normalized["session_key"] = legacy_session if isinstance(legacy_session, str) else ""
        normalized["session_id"] = None
    if "trace_id" not in normalized:
        turn_id = normalized.get("turn_id")
        normalized["trace_id"] = turn_id if isinstance(turn_id, str) else None
    if not isinstance(normalized.get("timing", {}), dict):
        normalized["timing"] = {}
    return normalized
