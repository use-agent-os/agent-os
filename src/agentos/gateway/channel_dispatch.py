"""Channel-to-agent bridge: receive-dispatch-respond loop with helpers.

The main ``run_channel_dispatch`` function is a thin orchestrator (~25 lines)
that delegates to private helpers for each concern:

- ``_record_delivery_context`` — persist routing fields on session (Gap 1)
- ``_should_skip_unmentioned`` — mention gating for groups (Gap 2)
- ``_start_typing_keepalive`` — background typing indicator (Gap 3)
- ``_run_turn_with_streaming`` — streaming or batch reply (Gap 4)
- ``_emit_events`` — broadcast session events to WS subscribers (Gap 5)
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import re
import time
import uuid
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, cast
from weakref import WeakValueDictionary

import structlog

from agentos import run_kinds
from agentos.agents.scope import resolve_agent_model
from agentos.artifacts import artifact_payload
from agentos.ask_user import format_questions_as_text, questions_from_tool_result
from agentos.channels._util import ChannelAccessPolicy, evaluate_policy
from agentos.channels.artifact_delivery import (
    artifact_delivery_key as _artifact_delivery_key,
)
from agentos.channels.artifact_delivery import (
    artifact_fallback_lines as _artifact_fallback_lines,
)
from agentos.channels.artifact_delivery import (
    can_deliver_channel_files as _can_deliver_channel_files,
)
from agentos.channels.artifact_delivery import (
    deliver_artifacts_as_channel_files as _deliver_artifacts_as_channel_files,
)
from agentos.channels.artifact_delivery import (
    strip_artifact_markers_from_channel_text as _strip_artifact_markers_from_channel_text,
)
from agentos.channels.artifact_delivery import (
    strip_delivered_artifact_image_references as _strip_delivered_artifact_image_references,
)
from agentos.channels.stream_policy import resolve_channel_stream_policy
from agentos.channels.types import IncomingMessage, OutgoingMessage
from agentos.chat.display_text import AssistantTextStreamSanitizer, strip_assistant_text
from agentos.compat.inspect_utils import accepts_keyword_arg
from agentos.engine.start_turn import start_turn_via_runtime
from agentos.engine.types import (
    ArtifactEvent,
    ErrorEvent,
    RouterDecisionEvent,
    RunHeartbeatEvent,
    TextDeltaEvent,
    ToolResultEvent,
    ToolUseStartEvent,
)
from agentos.execution_status import normalize_execution_status
from agentos.gateway.approval_chat_text import ApprovalPrompt, approval_prompt
from agentos.gateway.approval_custody import ALLOW_SESSION_ACTION
from agentos.gateway.attachment_ingest import AttachmentIngestResult, ingest_attachments
from agentos.gateway.audio_transcription import MAX_TRANSCRIPTION_BYTES
from agentos.gateway.session_events import build_sessions_changed_payload
from agentos.paths import media_root_from_config
from agentos.permissions import configured_default_elevated, configured_owner_dm_mode
from agentos.session.keys import canonicalize_session_key as _canonicalize_session_key
from agentos.session.terminal_reply import build_terminal_reply
from agentos.util.bounded_registry import BoundedRegistry

if TYPE_CHECKING:
    from agentos.gateway.event_bridge import EventBridge
    from agentos.tools.types import TurnRequester

log = structlog.get_logger(__name__)

#: Sent to a channel sender whose message arrived while a restart was
#: draining (``TaskRuntime.enqueue`` refuses it); the message is not queued.
GATEWAY_RESTARTING_REPLY = "The gateway is restarting; please send that again in a moment."

_DEFAULT_TYPING_KEEPALIVE_INTERVAL_S = 8.0


def _terminal_payload_from_exception(exc: BaseException) -> dict[str, str]:
    is_timeout = isinstance(exc, TimeoutError)
    return {
        "status": "timeout" if is_timeout else "failed",
        "terminal_reason": "timeout" if is_timeout else "error",
        "error_class": exc.__class__.__name__,
        "error_message": str(exc),
    }


def _terminal_payload_from_error_event(event: ErrorEvent) -> dict[str, str | None]:
    code = (event.code or "").lower()
    is_timeout = "timeout" in code or "stream_idle" in code
    return {
        "status": "timeout" if is_timeout else "failed",
        "terminal_reason": "timeout" if is_timeout else "error",
        "error_class": event.code,
        "error_message": event.message,
    }


def _terminal_reply_suffix(message: str) -> str:
    return f"\n\n({message})"


#: ``details.cancellation`` (reason, source) of a turn ``/abort`` or
#: ``/reset`` typed in the chat stopped. ``rpc_sessions`` records the
#: ``channel_*`` sources only when the stop came over the channel surface,
#: so a stop from the Web UI, CLI, or another surface (``sessions_abort``,
#: ``webui_abort``, ``sessions_reset``, ...) is not in here: its
#: "Turn aborted." / "Conversation context reset." never reached the chat.
_ANSWERED_CANCELS = frozenset({("user_abort", "channel_abort"), ("session_reset", "channel_reset")})


def _stop_already_answered(record: Any) -> bool:
    """Whether the chat was already told this turn stopped.

    ``/abort`` answers "Turn aborted." and ``/reset`` "Conversation context
    reset.", so the cancelled turn's own terminal line ("The task was
    cancelled before it finished.") is the same news a second time -- but
    only when the command was typed in the chat. Stopped from another
    surface, or cancelled any other way (preempted, deleted, dropped, ...),
    the turn keeps its line: nothing else tells the chat it ended.
    """
    details = getattr(record, "details", None)
    cancellation = details.get("cancellation") if isinstance(details, dict) else None
    if not isinstance(cancellation, dict):
        return False
    return (cancellation.get("reason"), cancellation.get("source")) in _ANSWERED_CANCELS


def _emit_metric(name: str, value: int = 1, **labels: Any) -> None:
    """Emit a structured log line for a core metric (mirrors task_runtime._emit_metric).

    Format: event=<name> metric=<name> value=<int> [labels...]
    Used here for channel-adapter-level counters (queue_full_errors_total,
    turn_cancellations_total) that originate outside task_runtime.  Kept as a
    local copy to avoid a routing→task_runtime→channel_dispatch import cycle.
    """
    log.info(name, metric=name, value=value, **labels)


def _resolve_channel_overflow_policy(channel: Any, config: Any) -> str | None:
    """Resolve the per-channel overflow policy override (if any).

    Reads ``config.task_runtime.pending_overflow_policy_per_channel`` keyed
    by ``channel.channel_id``. Returns ``None`` when the channel has no
    explicit override so ``runtime.enqueue`` falls back to its constructor
    default (typically the global ``pending_overflow_policy``).
    """
    if config is None:
        return None
    runtime_cfg = getattr(config, "task_runtime", None)
    overrides = getattr(runtime_cfg, "pending_overflow_policy_per_channel", None)
    if not overrides:
        return None
    channel_id = getattr(channel, "channel_id", None)
    if not isinstance(channel_id, str) or not channel_id:
        return None
    value = overrides.get(channel_id)
    if not isinstance(value, str) or not value:
        return None
    return value


class _ChannelInFlightSet:
    """Per-channel in-flight reply task tracker with a configurable cap.

    This is a SEPARATE second-layer semaphore from ``task_runtime._global_sem``.
    ``task_runtime._global_sem`` gates how many turns run concurrently across
    all sessions; this cap gates how many *channel reply deliveries* are
    outstanding on a single channel adapter concurrently.  The two semaphores
    are independent: a turn can be enqueued in task_runtime but its reply
    delivery may still be queued here waiting for an in-flight slot.

    Cap formula: ``min(channel_inflight_cap, max(2 × max_concurrency, 1))``
    This prevents the channel adapter layer from exhausting the global semaphore
    by ensuring the channel cap never exceeds twice the global concurrency budget.

    Env variable: ``AGENTOS_CHANNEL_INFLIGHT_CAP`` (default 8) is
    surfaced through ``config.task_runtime.channel_inflight_cap``.
    """

    def __init__(self, cap: int) -> None:
        self._cap = cap
        # Holds real tasks *and* the bare reservation tokens ``try_acquire``
        # parks here to make the cap check atomic. Anything that treats a
        # member as a task has to filter first.
        self._tasks: set[asyncio.Task[Any] | object] = set()

    @property
    def cap(self) -> int:
        return self._cap

    def full(self) -> bool:
        return len(self._tasks) >= self._cap

    def active_count(self) -> int:
        """Deliveries in flight plus reserved slots (the health sweep's "busy")."""
        return len(self._tasks)

    def add(self, task: asyncio.Task[Any]) -> None:
        self._tasks.add(task)

    def discard(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)

    def try_acquire(self, token: object) -> bool:
        """Atomically check cap and reserve a slot using *token* as the key.

        Returns True and adds *token* to the set if the cap is not yet reached;
        returns False (no mutation) if the set is already full.  Because asyncio
        runs on a single thread, this check-then-add pair is atomic — no await
        occurs between the guard and the mutation.
        """
        if len(self._tasks) >= self._cap:
            return False
        self._tasks.add(token)
        return True

    def release(self, token: object) -> None:
        """Release a reservation previously acquired via try_acquire."""
        self._tasks.discard(token)

    async def cancel_all(self) -> None:
        """Cancel every in-flight task and await completion (for shutdown).

        The set also holds the bare ``object()`` reservation tokens parked by
        ``try_acquire``, which have no ``cancel``. Cancelling them raised
        ``AttributeError`` mid-loop, so the tasks after the token were never
        cancelled and the ``gather`` never ran — a shutdown that left real
        work running. Filter to actual tasks, then clear the whole set so the
        reservations do not leak either.
        """
        tasks = [t for t in self._tasks if isinstance(t, asyncio.Task)]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()


def _make_reply_done_callback(
    in_flight: _ChannelInFlightSet,
    session_key: str,
) -> Callable[[asyncio.Task[Any]], None]:
    """Build the done callback that retires a finished reply delivery task.

    Both terminal outcomes are worth a counter, and they are different
    outcomes: a cancelled reply is a turn that was interrupted, an exception
    is a delivery that broke. They carry distinct ``reason`` labels so an
    operator reading ``turn_cancellations_total`` can tell them apart.
    """

    def _reply_done(t: asyncio.Task[Any]) -> None:
        in_flight.discard(t)
        if t.cancelled():
            # ``t.exception()`` raises CancelledError on a cancelled task, so
            # the guard that avoided that used to skip the metric as well —
            # real cancellations were the one outcome recorded nowhere.
            log.info(
                "channel_dispatch.reply_task_cancelled",
                session_key=session_key,
            )
            _emit_metric(
                "turn_cancellations_total",
                value=1,
                reason="reply_task_cancelled",
                session_key=session_key,
            )
            return
        exc = t.exception()
        if exc is not None:
            log.error(
                "channel_dispatch.reply_task_error",
                session_key=session_key,
                error_type=type(exc).__name__,
                error=str(exc),
                exc_info=exc,
            )
            _emit_metric(
                "turn_cancellations_total",
                value=1,
                reason="reply_task_error",
                session_key=session_key,
            )

    return _reply_done


def _compute_channel_cap(config: Any) -> int:
    """Compute the effective per-channel in-flight cap.

    Formula: ``min(channel_inflight_cap, max(2 × max_concurrency, 1))``

    This avoids the channel adapter layer monopolising the global semaphore
    (``task_runtime._global_sem``) whose size equals ``max_concurrency``.
    """
    task_runtime_cfg = getattr(config, "task_runtime", None) if config is not None else None
    raw_cap: int = getattr(task_runtime_cfg, "channel_inflight_cap", 8)
    max_concurrency: int = getattr(task_runtime_cfg, "max_concurrency", 4)
    formula_cap = max(2 * max_concurrency, 1)
    return min(raw_cap, formula_cap)


_DIRECTIVE_TAG_RE = re.compile(r"\[\[\s*(?:reply_to_current|reply_to\s*:\s*[^\]\n]+)\s*\]\]\s*")
_INTERNAL_COMPACTION_MARKER_RE = re.compile(
    r"(?m)^[ \t]*\["
    r"(?:agentos_compacted:[^\]\r\n]*|"
    r"provider_request_[^\]\r\n]*compacted:[^\]\r\n]*)"
    r"\][ \t]*(?:\r?\n)?"
    r"|\[(?:agentos_compacted:[^\]\r\n]*|"
    r"provider_request_[^\]\r\n]*compacted:[^\]\r\n]*)\]"
)
_INTERNAL_COMPACTION_MARKER_PREFIXES = (
    "[agentos_compacted:",
    "[provider_request_",
)
_DIRECTIVE_TAG_BUFFER_LIMIT = 256
_DEFAULT_STREAM_HEARTBEAT_INTERVAL_SECONDS = 15.0
_DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS = 600.0


def _strip_inline_directive_tags(content: str) -> str:
    return _DIRECTIVE_TAG_RE.sub("", content)


def _strip_internal_compaction_markers(content: str) -> str:
    return _INTERNAL_COMPACTION_MARKER_RE.sub("", content)


def _split_pending_internal_compaction_marker(content: str) -> tuple[str, str]:
    start = content.rfind("[")
    if start == -1:
        return content, ""
    suffix = content[start:]
    if "\n" in suffix or "\r" in suffix or "]" in suffix:
        return content, ""
    if len(suffix) > _DIRECTIVE_TAG_BUFFER_LIMIT:
        return content, ""
    if any(
        prefix.startswith(suffix) or suffix.startswith(prefix)
        for prefix in _INTERNAL_COMPACTION_MARKER_PREFIXES
    ):
        return content[:start], suffix
    return content, ""


def _sanitize_outgoing_message(message: OutgoingMessage) -> OutgoingMessage:
    # The web console's display strip (directives, generated-artifact markers,
    # leaked tool-protocol text), then the channel-only compaction markers.
    cleaned = _strip_internal_compaction_markers(strip_assistant_text(message.content))
    if cleaned == message.content:
        return message
    return message.model_copy(update={"content": cleaned})


class _DirectiveTagStreamSanitizer:
    """Strip inline reply directives even when a tag is split across chunks.

    The output then goes through the shared display strip
    (:class:`agentos.chat.display_text.AssistantTextStreamSanitizer`), so a
    streamed channel reply hides what the console hides.
    """

    def __init__(self) -> None:
        self._pending = ""
        self._display = AssistantTextStreamSanitizer()

    def clean(self, chunk: str) -> str:
        return self._display.feed(self._clean_markers(chunk))

    def flush(self) -> str:
        return self._display.feed(self._flush_markers()) + self._display.flush()

    def _clean_markers(self, chunk: str) -> str:
        text = self._pending + chunk
        self._pending = ""
        cleaned = _strip_internal_compaction_markers(_strip_inline_directive_tags(text))
        start = cleaned.rfind("[[")
        if start == -1:
            cleaned, pending_marker = _split_pending_internal_compaction_marker(cleaned)
            if pending_marker:
                self._pending = pending_marker
            return cleaned
        suffix = cleaned[start:]
        if "]]" not in suffix and "\n" not in suffix and len(suffix) <= _DIRECTIVE_TAG_BUFFER_LIMIT:
            self._pending = suffix
            return cleaned[:start]
        cleaned, pending_marker = _split_pending_internal_compaction_marker(cleaned)
        if pending_marker:
            self._pending = pending_marker
            return cleaned
        return cleaned

    def _flush_markers(self) -> str:
        pending = self._pending
        self._pending = ""
        return _strip_internal_compaction_markers(_strip_inline_directive_tags(pending))


@contextlib.asynccontextmanager
async def _maybe_lock(lock: asyncio.Lock | None) -> AsyncIterator[None]:
    """Yield under ``lock`` if provided; otherwise yield unlocked.

    Defensive helper for paths where ``turn_runner`` may be ``None`` (test
    shims). Mirrors the pattern in ``rpc_sessions._handle_sessions_send``.
    """
    if lock is None:
        yield
        return
    async with lock:
        yield


class ChannelSessionPointers:
    """Per-chat "current session key" pointer for channel ``/new``.

    Channel session keys are a pure function of ``(channel, chat_id)`` that is
    recomputed on every inbound message, so a channel ``/new`` cannot simply
    "switch to a fresh key" the way the WebUI "New Chat" button does — the next
    message would recompute the old key and orphan the new session. This class
    adds the missing indirection: an in-memory map from the *derived* (base)
    session key to the *current* session key for that chat.

    ``/new`` mints a fresh key, stores it here, and subsequent messages for the
    same chat resolve to it via :meth:`resolve`. The old session is left
    untouched (non-destructive), matching the WebUI "New Chat" semantics.

    In-memory by design: a gateway restart clears the pointers, after which each
    chat deterministically falls back to its derived base key. This is the same
    best-effort semantics as the WebUI (whose pointer is ``localStorage``).

    Bounded (#1561/#1131): nothing notifies this map when a chat stops being
    used, so without a ceiling it grows one entry per chat that has ever run
    ``/new``, for the life of the process. An entry belongs to the session it
    points at (the value), not the base key it is filed under: the base
    session is the one the chat has already left, and archiving or deleting it
    must not reroute the chat away from its live ``/new`` conversation. When
    the *current* session ends, or the entry is evicted under the size cap,
    the chat falls back to its deterministic base key on its next message --
    the same graceful degradation the docstring above already describes for
    a full restart.
    """

    def __init__(self) -> None:
        self._map: BoundedRegistry[str, str] = BoundedRegistry(
            name="ChannelSessionPointers._map",
            session_of=lambda _key, value: value,
        )

    @staticmethod
    def _canon(key: str) -> str:
        try:
            return _canonicalize_session_key(key)
        except Exception:  # noqa: BLE001 — canonicalization is best-effort
            return key

    def resolve(self, base_key: str) -> str:
        """Return the current key for ``base_key`` (the pointer if set, else base)."""
        return self._map.get(self._canon(base_key), base_key)

    def set(self, base_key: str, new_key: str) -> None:
        """Point ``base_key`` at ``new_key``."""
        self._map[self._canon(base_key)] = new_key


# ── Main dispatch loop (thin orchestrator) ───────────────────────────────


async def run_channel_dispatch(
    channel: Any,
    turn_runner: Any,
    session_manager: Any,
    session_key_builder: Callable[[Any], str],
    session_prefix: str,
    event_bridge: EventBridge | None = None,
    config: Any = None,
    task_runtime: Any = None,
    rpc_dispatcher: Any = None,
    channel_rpc_context_factory: Callable[[Any], Any] | None = None,
    debounce_coordinator: Any = None,
    debounce_window_s: float = 0.0,
    _in_flight: _ChannelInFlightSet | None = None,
    session_pointers: ChannelSessionPointers | None = None,
) -> None:
    """Receive-dispatch-respond loop for a channel adapter.

    Runs forever, processing one message at a time.  Each concern is
    handled by a private helper to keep this function under ~25 lines.

    Reply delivery is fire-and-forget via ``asyncio.create_task``; the
    per-channel ``_ChannelInFlightSet`` (a SEPARATE second-layer semaphore
    from ``task_runtime._global_sem``) caps concurrent deliveries.
    """
    if _in_flight is None:
        cap = _compute_channel_cap(config)
        _in_flight = _ChannelInFlightSet(cap)
    while True:
        msg = await channel.receive()
        base_session_key = session_key_builder(msg)
        # Resolve any per-chat "current session" pointer set by a prior /new.
        # The derived base key stays the stable pointer-map handle.
        session_key = (
            session_pointers.resolve(base_session_key)
            if session_pointers is not None
            else base_session_key
        )
        raw_content = msg.content
        from agentos.gateway.routing import build_channel_route_envelope

        route_envelope = build_channel_route_envelope(
            msg,
            session_key=session_key,
            session_prefix=session_prefix,
        )

        # A message that mentions ``/approve-setup`` carries a secret, or looks like it does:
        # it is answered here and goes no further, whoever sent it and wherever it was sent,
        # before the mention gate, a slash command, a debounce batch or an agent turn.
        if await _answer_setup_code_command(channel, msg, session_key, route_envelope):
            continue

        # Access/mention policy must run before slash-command interception and
        # debounce. Otherwise an unapproved account could still execute a
        # channel command even though normal chat turns were gated.
        if _should_skip_unmentioned(channel, msg, session_key, route_envelope):
            await _notify_access_denial(channel, msg, session_key)
            continue

        # fmt: off
        if getattr(channel, "supports_slash_commands", False) and rpc_dispatcher is not None and channel_rpc_context_factory is not None:  # noqa: E501
            command_reply = await _dispatch_channel_slash_command(
                route_envelope=route_envelope, msg=msg, session_manager=session_manager, session_key=session_key, session_prefix=session_prefix, rpc_dispatcher=rpc_dispatcher, context_factory=channel_rpc_context_factory, session_pointers=session_pointers, base_session_key=base_session_key  # noqa: E501
            )
            if command_reply is not None:
                emit = log.warning if command_reply.metadata.get("denied") else log.info
                if command_reply.metadata.get("denied"):
                    event = "channel.command_denied"
                elif command_reply.metadata.get("unsupported"):
                    event = "channel.command_unsupported"
                else:
                    event = "channel.command_intercepted"
                emit(event, command=command_reply.metadata.get("command"), method=command_reply.metadata.get("method"), session_key=session_key)  # noqa: E501
                await channel.send(
                    _build_command_reply_message(channel, command_reply, msg)
                )
                continue
        # fmt: on

        # fmt: off
        if task_runtime is not None and debounce_window_s > 0.0 and debounce_coordinator is not None:  # noqa: E501
            async def _on_debounce_fire(
                combined: Any,
                key: str = session_key,
                _ifl: _ChannelInFlightSet = cast(_ChannelInFlightSet, _in_flight),
            ) -> None:
                await _dispatch_combined_message_after_debounce(channel, combined, turn_runner, session_manager, key, session_prefix, task_runtime, config, event_bridge, _ifl, channel_rpc_context_factory=channel_rpc_context_factory)  # noqa: E501

            await debounce_coordinator.schedule(session_key, msg, window_s=debounce_window_s, on_fire=_on_debounce_fire)  # noqa: E501
            continue
        # fmt: on

        # Tier 2 (ADR 008): per-session keyed-async-queue. The same
        # ``turn_runner._get_session_lock(key)`` registry used by
        # ``rpc_sessions.{send,reset}`` gates channel delivery context and
        # transcript append. Remote attachment downloads intentionally run
        # outside this lock; adapter resolvers enforce bounded reads before
        # the locked persistence step.
        _get_lock = getattr(turn_runner, "_get_session_lock", None)
        session_lock = _get_lock(session_key) if callable(_get_lock) else None
        if session_lock is not None and session_lock.locked():
            log.info("channel_dispatch.session_lock_wait", session_key=session_key)

        async with _maybe_lock(session_lock):
            # Gap 1: Record delivery context + ensure session exists
            _session, _created = await _record_delivery_context(
                session_manager,
                session_key,
                msg,
                session_prefix,
                route_envelope=route_envelope,
            )

        ingested = await _ingest_channel_message_attachments(
            channel=channel,
            msg=msg,
            config=config,
            route_envelope=route_envelope,
        )

        async with _maybe_lock(session_lock):
            await _record_delivery_context(
                session_manager,
                session_key,
                msg,
                session_prefix,
                route_envelope=route_envelope,
            )

        status_reactor = _status_reactor(channel)
        await status_reactor.received(msg)

        if task_runtime is not None:
            from agentos.gateway.task_runtime import (
                TaskQueueFullError,
                TaskRuntimeNotAdmittingError,
            )

            # Cap check BEFORE enqueue/append: reject early so no transcript
            # entry is written and no runtime turn is started when the channel
            # adapter is already at capacity (accept-then-drop fix).
            if _in_flight.full():
                _emit_metric(
                    "queue_full_errors_total",
                    value=1,
                    session_key=session_key,
                )
                log.warning(
                    "channel_dispatch.inflight_cap_reached",
                    session_key=session_key,
                    cap=_in_flight.cap,
                )
                await channel.send(
                    _route_envelope_reply_message(
                        "Server busy, please retry",
                        route_envelope,
                    )
                )
                await status_reactor.completed(msg)
                continue

            transcript_watermark = await _transcript_watermark(session_manager, session_key)
            stream_relay = _RuntimeChannelStreamRelay.maybe_start(
                channel,
                msg,
                task_runtime,
                config,
            )
            approval_prompts = _RuntimeApprovalPrompts.maybe_start(
                channel,
                msg,
                session_key,
                task_runtime,
                stream_relay,
                interactive=_route_is_interactive(route_envelope, config),
                session_grant=_route_offers_session_grant(route_envelope, config),
            )
            # Ghost-turn fix: enqueue BEFORE appending to transcript.
            # If enqueue raises TaskQueueFullError the user message is never
            # written, so no orphaned "ghost" turn is left in the transcript.
            # Both enqueue and append run inside the per-session lock so that
            # concurrent senders cannot interleave between the two steps.
            try:
                async with _maybe_lock(session_lock):
                    channel_overflow_policy = _resolve_channel_overflow_policy(channel, config)
                    if channel_overflow_policy is not None:
                        apply_policy = getattr(task_runtime, "apply_overflow_policy", None)
                        if callable(apply_policy):
                            await apply_policy(session_key, policy=channel_overflow_policy)
                    handle = await start_turn_via_runtime(
                        task_runtime,
                        route_envelope,
                        msg.content,
                        attachments=ingested.attachments,
                        mode="followup",
                        run_kind=run_kinds.CHANNEL_TURN,
                        semantic_message=raw_content,
                        stream_event_sink=_RuntimeApprovalPrompts.sink(
                            approval_prompts, stream_relay
                        ),
                    )
                    _persisted, persisted_content = await _append_channel_user_message(
                        session_manager=session_manager,
                        session_key=session_key,
                        text=ingested.text,
                        attachments=ingested.attachments,
                        config=config,
                    )
                    msg.content = persisted_content
            except Exception as exc:
                if stream_relay is not None:
                    await stream_relay.close()

                if isinstance(exc, TaskRuntimeNotAdmittingError):
                    # A restart is draining; the sender is told to resend
                    # rather than being silently dropped.
                    await status_reactor.failed(msg)
                    await channel.send(
                        _route_envelope_reply_message(GATEWAY_RESTARTING_REPLY, route_envelope)
                    )
                    continue
                if not isinstance(exc, TaskQueueFullError):
                    raise
                await status_reactor.failed(msg)
                await channel.send(
                    _route_envelope_reply_message(
                        (
                            "The session task queue is full. "
                            f"Try again after queued work completes. ({exc})"
                        ),
                        route_envelope,
                    )
                )
            else:
                await status_reactor.running(msg)
                _schedule_channel_session_title(
                    session_manager,
                    session_key,
                    raw_content,
                    config=config,
                    event_bridge=event_bridge,
                )

                typing_task = _start_typing_keepalive(
                    channel,
                    msg,
                    stop_signal=stream_relay.first_chunk_sent if stream_relay is not None else None,
                )

                async def _reply_task_body(
                    _channel: Any = channel,
                    _task_runtime: Any = task_runtime,
                    _session_manager: Any = session_manager,
                    _session_key: str = session_key,
                    _task_id: str = handle.task_id,
                    _route_envelope: Any = route_envelope,
                    _inbound: Any = msg,
                    _transcript_watermark: int = transcript_watermark,
                    _stream_relay: Any = stream_relay,
                    _approval_prompts: Any = approval_prompts,
                    _typing_task: Any = typing_task,
                    _event_bridge: Any = event_bridge,
                    _status_reactor: Any = status_reactor,
                ) -> None:
                    try:
                        await _deliver_runtime_channel_reply(
                            channel=_channel,
                            task_runtime=_task_runtime,
                            session_manager=_session_manager,
                            session_key=_session_key,
                            task_id=_task_id,
                            route_envelope=_route_envelope,
                            inbound=_inbound,
                            transcript_watermark=_transcript_watermark,
                            config=config,
                            stream_relay=_stream_relay,
                            approval_prompts=_approval_prompts,
                        )
                    finally:
                        if _typing_task is not None:
                            _typing_task.cancel()
                        if _event_bridge is not None:
                            await _emit_events(
                                _event_bridge,
                                _session_key,
                                "turn_complete",
                            )
                        await _status_reactor.completed(_inbound)

                reply_task = asyncio.create_task(
                    _reply_task_body(),
                    name=f"channel_reply:{session_key}",
                )
                _in_flight.add(reply_task)

                reply_task.add_done_callback(_make_reply_done_callback(_in_flight, session_key))
            continue

        _schedule_channel_session_title(
            session_manager,
            session_key,
            raw_content,
            config=config,
            event_bridge=event_bridge,
        )

        # Gap 3: Start typing indicator (background task). On a streaming
        # adapter it only covers the wait before the first chunk.
        first_chunk_sent = asyncio.Event()
        typing_task = _start_typing_keepalive(channel, msg, stop_signal=first_chunk_sent)
        try:
            # Gap 4: Run agent turn with streaming (or batch fallback)
            await _run_turn_with_streaming(
                channel,
                turn_runner,
                msg,
                session_key,
                event_bridge,
                semantic_message=raw_content,
                config=config,
                route_envelope=route_envelope,
                attachments=ingested.attachments,
                first_chunk_sent=first_chunk_sent,
            )
        finally:
            if typing_task is not None:
                typing_task.cancel()

        # Gap 5: Emit turn-complete event
        if event_bridge is not None:
            await _emit_events(
                event_bridge,
                session_key,
                "turn_complete",
            )


def _slash_command_head(content: str) -> str | None:
    stripped = content.strip()
    if not stripped or not stripped.startswith("/") or stripped in {"/", "//"}:
        return None
    if stripped.startswith("//"):
        return None
    return stripped.split(maxsplit=1)[0]


async def _dispatch_channel_slash_command(
    *,
    route_envelope: Any,
    msg: IncomingMessage,
    session_manager: Any,
    session_key: str,
    session_prefix: str,
    rpc_dispatcher: Any,
    context_factory: Callable[[Any], Any],
    session_pointers: ChannelSessionPointers | None = None,
    base_session_key: str | None = None,
) -> OutgoingMessage | None:
    from agentos.channels.command_registry import DEFAULT_COMMAND_REGISTRY

    match = DEFAULT_COMMAND_REGISTRY.match(route_envelope, msg.content)
    if match is None:
        head = _slash_command_head(msg.content)
        if head is None:
            return None
        return _route_envelope_reply_message(
            f"Unsupported command: {head}. Try /help.",
            route_envelope,
            metadata={"command": head[1:].lower(), "method": None, "unsupported": True},
        )

    name, method, _params_factory = match
    if method == "sessions.reset":
        # The chat starts over: a mode ``/permissions`` set and approvals remembered
        # with "Allow for this session" stay with the conversation they were given in.
        from agentos.gateway.chat_permissions import forget_session

        forget_session(session_key)
    if name == "new" and method == "sessions.reset":
        return await _dispatch_channel_new_command(
            route_envelope=route_envelope,
            msg=msg,
            session_manager=session_manager,
            session_key=session_key,
            session_prefix=session_prefix,
            rpc_dispatcher=rpc_dispatcher,
            context_factory=context_factory,
            session_pointers=session_pointers,
            base_session_key=base_session_key or session_key,
        )

    reply = await DEFAULT_COMMAND_REGISTRY.dispatch(
        envelope=route_envelope,
        message_content=msg.content,
        rpc_dispatcher=rpc_dispatcher,
        context_factory=context_factory,
    )
    if reply is None:
        return None
    return _preserve_route_channel_metadata(reply, route_envelope)


def _mint_fresh_channel_key(base_session_key: str) -> str:
    """Derive a fresh, never-before-used session key for a channel ``/new``.

    The base (derived) key ends with the chat's peer/thread id, so we append a
    unique ``:new:<rand8>`` suffix. This guarantees a brand-new session key that
    cannot collide with the existing session, mirroring the WebUI "New Chat"
    button's client-side random key.
    """
    return f"{base_session_key}:new:{uuid.uuid4().hex[:8]}"


async def _dispatch_channel_new_command(
    *,
    route_envelope: Any,
    msg: IncomingMessage,
    session_manager: Any,
    session_key: str,
    session_prefix: str,
    rpc_dispatcher: Any,
    context_factory: Callable[[Any], Any],
    session_pointers: ChannelSessionPointers | None = None,
    base_session_key: str | None = None,
) -> OutgoingMessage:
    from agentos.channels.command_registry import DEFAULT_COMMAND_REGISTRY
    from agentos.gateway.access import ConnectionSurface

    ctx = context_factory(route_envelope)
    access = getattr(ctx, "access", None)
    if access is None or not access.admitted or access.surface is not ConnectionSurface.CHANNEL:
        return _route_envelope_reply_message(
            "/new denied: paired channel connection required",
            route_envelope,
            metadata={"command": "new", "method": "sessions.reset", "denied": True},
        )

    # True "New Chat" parity: mint a FRESH session key and point this chat at it,
    # leaving the current session untouched (non-destructive — no flush gate, no
    # transcript deletion). The new session is created lazily on the next send,
    # exactly like the WebUI "New Chat" button.
    if session_pointers is not None:
        base = base_session_key or session_key
        fresh_key = _mint_fresh_channel_key(base)
        session_pointers.set(base, fresh_key)
        log.info(
            "channel.new_command.session_pointer_set",
            base_session_key=base,
            new_session_key=fresh_key,
        )
        return _route_envelope_reply_message(
            "Started a new chat session.",
            route_envelope,
            metadata={
                "command": "new",
                "method": "sessions.new",
                "denied": False,
                "session_key": fresh_key,
            },
        )

    # Fallback (no pointer map wired): retain the legacy destructive reset so the
    # command still functions in tests/shims that bypass the pointer.
    await _record_delivery_context(
        session_manager,
        session_key,
        msg,
        session_prefix,
        route_envelope=route_envelope,
    )
    reply = await DEFAULT_COMMAND_REGISTRY.dispatch(
        envelope=route_envelope,
        message_content=msg.content,
        rpc_dispatcher=rpc_dispatcher,
        context_factory=lambda _envelope: ctx,
    )
    if reply is None:
        return _route_envelope_reply_message(
            "/new failed: command unavailable",
            route_envelope,
            metadata={"command": "new", "method": "sessions.reset", "denied": False},
        )
    return _preserve_route_channel_metadata(reply, route_envelope)


async def _reply_debounce_failure(
    channel: Any,
    route_envelope: Any,
    text: str,
    *,
    session_key: str,
    reason: str,
) -> None:
    """Best-effort failure notice for a debounced batch, sent from an ``except``.

    A channel that just failed to carry a turn is exactly the condition where
    the notice itself is likely to fail too, so a raise here must not escape
    the handler it was called from and must not skip the caller's cleanup.
    The send failure is logged instead; the batch is still lost, but the
    operator can see both halves.
    """
    try:
        await channel.send(_route_envelope_reply_message(text, route_envelope))
    except Exception:
        log.warning(
            "channel_dispatch.debounce_error_reply_failed",
            session_key=session_key,
            reason=reason,
        )


# fmt: off
async def _dispatch_combined_message_after_debounce(channel: Any, combined: Any, turn_runner: Any, session_manager: Any, session_key: str, session_prefix: str, task_runtime: Any, config: Any = None, event_bridge: EventBridge | None = None, _in_flight: _ChannelInFlightSet | None = None, channel_rpc_context_factory: Callable[[Any], Any] | None = None) -> None:  # noqa: E501
    from agentos.gateway.routing import build_channel_route_envelope

    msg = combined.message
    route_envelope = build_channel_route_envelope(msg, session_key=session_key, session_prefix=session_prefix)  # noqa: E501
    _get_lock = getattr(turn_runner, "_get_session_lock", None)
    session_lock = _get_lock(session_key) if callable(_get_lock) else None
    async with _maybe_lock(session_lock):
        await _record_delivery_context(session_manager, session_key, msg, session_prefix, route_envelope=route_envelope)  # noqa: E501

        if _should_skip_unmentioned(
            channel,
            msg,
            session_key,
            route_envelope,
            sender_ids=getattr(combined, "sender_ids", None),
        ):
            return

    ingested = await _ingest_channel_message_attachments(
        channel=channel,
        msg=msg,
        config=config,
        route_envelope=route_envelope,
    )

    async with _maybe_lock(session_lock):
        await _record_delivery_context(session_manager, session_key, msg, session_prefix, route_envelope=route_envelope)  # noqa: E501

    status_reactor = _status_reactor(channel)
    await status_reactor.received(msg)
    raw_content = getattr(combined, "raw_content", None) or msg.content
    from agentos.gateway.task_runtime import TaskQueueFullError, TaskRuntimeNotAdmittingError

    # Cap check BEFORE enqueue/append: reject early so no transcript entry is
    # written and no runtime turn is started (accept-then-drop fix).
    # try_acquire atomically checks + reserves a slot so that two concurrent
    # debounce callbacks racing through this path cannot both pass the guard.
    _reservation_token = object()
    if _in_flight is not None:
        if not _in_flight.try_acquire(_reservation_token):
            _emit_metric(
                "queue_full_errors_total",
                value=1,
                session_key=session_key,
            )
            log.warning(
                "channel_dispatch.inflight_cap_reached",
                session_key=session_key,
                cap=_in_flight.cap,
            )
            await channel.send(
                _route_envelope_reply_message(
                    "Server busy, please retry",
                    route_envelope,
                )
            )
            await status_reactor.completed(msg)
            return
    else:
        _reservation_token = None  # type: ignore[assignment]

    transcript_watermark = await _transcript_watermark(session_manager, session_key)
    stream_relay = _RuntimeChannelStreamRelay.maybe_start(channel, msg, task_runtime, config)
    approval_prompts = _RuntimeApprovalPrompts.maybe_start(channel, msg, session_key, task_runtime, stream_relay, interactive=_route_is_interactive(route_envelope, config), session_grant=_route_offers_session_grant(route_envelope, config))  # noqa: E501
    # Ghost-turn fix: enqueue BEFORE appending to transcript (same as
    # run_channel_dispatch). On TaskQueueFullError, transcript is not written.
    # Reservation is released in the finally block below regardless of outcome.
    try:
        async with _maybe_lock(session_lock):
            channel_overflow_policy = _resolve_channel_overflow_policy(channel, config)
            if channel_overflow_policy is not None:
                apply_policy = getattr(task_runtime, "apply_overflow_policy", None)
                if callable(apply_policy):
                    await apply_policy(session_key, policy=channel_overflow_policy)
            handle = await start_turn_via_runtime(task_runtime, route_envelope, msg.content, attachments=ingested.attachments, mode="followup", run_kind=run_kinds.CHANNEL_TURN, semantic_message=raw_content, stream_event_sink=_RuntimeApprovalPrompts.sink(approval_prompts, stream_relay))  # noqa: E501
            _persisted, persisted_content = await _append_channel_user_message(
                session_manager=session_manager,
                session_key=session_key,
                text=ingested.text,
                attachments=ingested.attachments,
                config=config,
            )
            msg.content = persisted_content
    except Exception as exc:
        if _in_flight is not None and _reservation_token is not None:
            _in_flight.release(_reservation_token)
        if stream_relay is not None:
            await stream_relay.close()

        if isinstance(exc, TaskRuntimeNotAdmittingError):
            await status_reactor.failed(msg)
            log.info("channel_dispatch.debounce_enqueue_failed", session_key=session_key, reason="gateway_restarting", coalesced_count=combined.coalesced_count)  # noqa: E501
            await _reply_debounce_failure(channel, route_envelope, GATEWAY_RESTARTING_REPLY, session_key=session_key, reason="gateway_restarting")  # noqa: E501
            return
        if isinstance(exc, TaskQueueFullError):
            await status_reactor.failed(msg)
            log.warning("channel_dispatch.debounce_enqueue_failed", session_key=session_key, reason="queue_full", coalesced_count=combined.coalesced_count)  # noqa: E501
            await _reply_debounce_failure(channel, route_envelope, "Your messages couldn't be processed because the queue is full. Please retry.", session_key=session_key, reason="queue_full")  # noqa: E501
            return
        log.exception("channel_dispatch.debounce_enqueue_failed", session_key=session_key, reason="unexpected", error=str(exc))  # noqa: E501
        await status_reactor.failed(msg)
        await _reply_debounce_failure(channel, route_envelope, "Your messages couldn't be processed because of an unexpected error. Please retry.", session_key=session_key, reason="unexpected")  # noqa: E501
        return

    # Enqueue succeeded — release the placeholder reservation now that the real
    # reply delivery will proceed (it doesn't use _in_flight in this path).
    if _in_flight is not None and _reservation_token is not None:
        _in_flight.release(_reservation_token)

    await status_reactor.running(msg)
    _schedule_channel_session_title(session_manager, session_key, raw_content, config=config, event_bridge=event_bridge)  # noqa: E501
    typing_task = _start_typing_keepalive(channel, msg, stop_signal=stream_relay.first_chunk_sent if stream_relay is not None else None)  # noqa: E501
    try:
        await _deliver_runtime_channel_reply(channel=channel, task_runtime=task_runtime, session_manager=session_manager, session_key=session_key, task_id=handle.task_id, route_envelope=route_envelope, inbound=msg, transcript_watermark=transcript_watermark, config=config, stream_relay=stream_relay, approval_prompts=approval_prompts)  # noqa: E501
    finally:
        if typing_task is not None:
            typing_task.cancel()
    if event_bridge is not None:
        await _emit_events(event_bridge, session_key, "turn_complete")
    await status_reactor.completed(msg)
# fmt: on


def _schedule_channel_session_title(
    session_manager: Any,
    session_key: str,
    message: Any,
    *,
    config: Any,
    event_bridge: EventBridge | None,
) -> None:
    """Name a placeholder-titled channel session from this message, off the turn path.

    ``chat.send`` does this for WebChat and the desktop app; without it a
    Telegram (or Slack, Discord, …) session keeps its short id in the sidebar.
    Titling must never break a channel turn, so any failure is only logged.
    """
    sessions_cfg = getattr(config, "sessions", None)
    if sessions_cfg is not None and not getattr(sessions_cfg, "auto_title", True):
        return
    if not isinstance(message, str):
        return
    try:
        from agentos.gateway.session_titler import fast_model_hint, titler_for

        async def broadcast(key: str, state: dict[str, Any]) -> None:
            if event_bridge is not None:
                await event_bridge.emit(
                    key,
                    "sessions.changed",
                    build_sessions_changed_payload(key, "renamed", **state),
                )

        timeout = float(getattr(sessions_cfg, "auto_title_timeout_seconds", 30.0) or 30.0)
        titler = titler_for(session_manager, timeout=timeout, hint=fast_model_hint(config))
        titler.maybe_schedule(
            session_key,
            message,
            run_kind=run_kinds.CHANNEL_TURN,
            broadcast=broadcast,
            config=config,
        )
    except Exception:
        log.exception("channel_dispatch.session_title_schedule_failed", session_key=session_key)


# ── Gap 1: Delivery context ─────────────────────────────────────────────


async def _record_delivery_context(
    session_manager: Any,
    session_key: str,
    msg: IncomingMessage,
    session_prefix: str,
    route_envelope: Any = None,
) -> tuple[Any, bool]:
    """Ensure session exists and record delivery routing fields.

    On first message (created=True), fields are set at creation time.
    On subsequent messages, fields are updated via session_manager.update().
    Returns (session, created).
    """
    from agentos.gateway.routing import (
        build_channel_route_envelope,
        delivery_fields_from_envelope,
    )

    envelope = route_envelope or build_channel_route_envelope(
        msg,
        session_key=session_key,
        session_prefix=session_prefix,
    )
    delivery_fields = delivery_fields_from_envelope(envelope)

    from agentos.session.keys import build_main_key, parse_agent_id

    agent_id = parse_agent_id(session_key)
    main_session_key = build_main_key(agent_id)

    session, created = await session_manager.get_or_create(
        session_key,
        agent_id=agent_id,
        **delivery_fields,
    )

    if not created:
        await session_manager.update(session_key, **delivery_fields)

    if main_session_key != session_key:
        _main_session, main_created = await session_manager.get_or_create(
            main_session_key,
            agent_id=agent_id,
            **delivery_fields,
        )
        if not main_created:
            await session_manager.update(main_session_key, **delivery_fields)

    return session, created


async def resolve_delivery_target(
    session_manager: Any,
    session_key: str,
) -> dict[str, Any] | None:
    """Read delivery routing from a session for outbound use (e.g. cron).

    Returns ``{"channel": ..., "to": ..., "thread_id": ...}`` or None
    if the session has no delivery context.
    """
    try:
        node = await session_manager.resume(session_key)
    except KeyError:
        return None

    if not node.last_channel:
        return None

    return {
        "channel": node.last_channel,
        "to": node.last_to,
        "account_id": node.last_account_id,
        "thread_id": node.last_thread_id,
        "delivery_context": node.delivery_context,
    }


# ── Gap 2: Mention gating ────────────────────────────────────────────────


_MENTION_GATE_WARNED: dict[int, weakref.ReferenceType[Any] | None] = {}


def _record_access_decision(
    channel: Any,
    msg: IncomingMessage,
    decision: Any,
    route_envelope: Any | None = None,
) -> bool:
    """Record admission proof or forward a denial to the adapter."""

    if bool(getattr(decision, "admit", False)):
        admission = getattr(decision, "admission", None)
        validator = getattr(decision, "admission_validator", None)
        if route_envelope is not None and admission is not None and callable(validator):
            route_envelope.runtime_state.channel_admission = admission
            route_envelope.runtime_state.channel_admission_validator = validator
        return False
    hook = getattr(channel, "record_access_denial", None)
    if callable(hook):
        hook(msg, str(getattr(decision, "reason", "")))
    return True


async def _notify_access_denial(
    channel: Any,
    msg: IncomingMessage,
    session_key: str,
) -> None:
    hook = getattr(channel, "notify_access_denied", None)
    if not callable(hook):
        return
    try:
        result = hook(msg)
        if inspect.isawaitable(result):
            await result
    except Exception as exc:  # noqa: BLE001 - denial notification is best-effort.
        log.warning(
            "channel.access_denial_notification_failed",
            session_key=session_key,
            error_type=type(exc).__name__,
            error=str(exc),
        )


def _warn_missing_mention_hook(channel: Any) -> None:
    """Emit one warning per channel instance for adapters lacking the hook."""
    key = id(channel)
    existing = _MENTION_GATE_WARNED.get(key)
    if existing is None and key in _MENTION_GATE_WARNED:
        return
    if existing is not None:
        existing_channel = existing()
        if existing_channel is channel:
            return
        if existing_channel is None:
            _MENTION_GATE_WARNED.pop(key, None)

    def _forget_warned_channel(_ref: weakref.ReferenceType[Any], key: int = key) -> None:
        _MENTION_GATE_WARNED.pop(key, None)

    try:
        _MENTION_GATE_WARNED[key] = weakref.ref(channel, _forget_warned_channel)
    except TypeError:
        _MENTION_GATE_WARNED[key] = None
    log.warning(
        "channel.mention_gate_default_deny",
        channel_type=type(channel).__name__,
    )


def _is_direct_message(msg: IncomingMessage, session_key: str) -> bool:
    """The adapter calls it no group and the session key is direct.

    Enough for the setup-approver mark, not for your own direct message: that also
    needs the platform's proof (:func:`_is_proven_direct_1to1`).
    """
    from agentos.session.keys import derive_chat_type

    return (msg.metadata or {}).get("is_group") is False and derive_chat_type(
        session_key
    ) == "direct"


def _mark_not_typed(msg: IncomingMessage, route_envelope: Any | None) -> None:
    """Record that *msg*'s text is not what its sender typed (``NOT_TYPED_METADATA_KEY``)."""
    from agentos.channels.types import NOT_TYPED_METADATA_KEY

    msg.metadata[NOT_TYPED_METADATA_KEY] = True
    route_metadata = getattr(route_envelope, "metadata", None)
    if isinstance(route_metadata, dict):
        route_metadata[NOT_TYPED_METADATA_KEY] = True


def _is_proven_direct_1to1(msg: IncomingMessage) -> bool:
    """The adapter proved a one-to-one DM from a person (``DIRECT_1TO1_METADATA_KEY``).

    Absent is unproven: a Slack multi-person DM or another workspace's sender, a
    Telegram edit or non-private chat, a Discord group DM or unknown channel type, and
    every bot or webhook never carry it.
    """
    from agentos.channels.types import DIRECT_1TO1_METADATA_KEY

    return (msg.metadata or {}).get(DIRECT_1TO1_METADATA_KEY) is True


def _mark_operator_dm(
    channel: Any,
    msg: IncomingMessage,
    session_key: str,
    route_envelope: Any,
    sender_ids: frozenset[str] | None = None,
) -> None:
    """Record on an admitted turn that a listed ``setup_approvers`` sender sent it in a DM.

    A debounced batch carries every sender it merged in *sender_ids*; text from more than
    one sender is nobody's own request, so such a batch is never marked. The mark is what
    makes the turn your own direct message (``agentos.tools.authority.owner_dm``) when
    ``permissions.owner_dm_mode`` is not ``"off"``, the platform verifies the sender, and
    the adapter proved a one-to-one DM (:func:`_is_proven_direct_1to1`).
    """
    from agentos.gateway.setup_channels import get_setup_channel_approvals
    from agentos.tools.types import OperatorOrigin

    approvals = get_setup_channel_approvals()
    name = _channel_config_name(channel)
    sender = str(msg.sender_id or "")
    if sender_ids is not None and sender_ids != frozenset({sender}):
        return
    if (
        approvals is None
        or not name
        or not _is_direct_message(msg, session_key)
        or not approvals.is_approver(name, sender)
    ):
        return
    route_envelope.runtime_state.operator_origin = OperatorOrigin(
        surface="channel_dm",
        via="setup_approvers",
        channel=name,
        sender_id=sender,
        reply_to=str(msg.channel_id or "") or None,
        verified_sender=approvals.verifies_sender(name) and _is_proven_direct_1to1(msg),
    )


def _should_skip_unmentioned(
    channel: Any,
    msg: IncomingMessage,
    session_key: str,
    route_envelope: Any | None = None,
    *,
    sender_ids: frozenset[str] | None = None,
) -> bool:
    """Return True when channel policy says to skip this inbound message.

    An admitted direct message from a ``setup_approvers`` sender also marks the route as
    the operator's own (:func:`_mark_operator_dm`), and every admitted message records on
    the route the one human who sent it (:func:`_turn_requester`).
    """
    skip = _channel_policy_skips(channel, msg, session_key, route_envelope)
    if not skip and route_envelope is not None:
        _mark_operator_dm(channel, msg, session_key, route_envelope, sender_ids)
        route_envelope.runtime_state.requester = _turn_requester(msg, session_key, sender_ids)
    return skip


def _channel_policy_skips(
    channel: Any,
    msg: IncomingMessage,
    session_key: str,
    route_envelope: Any | None = None,
) -> bool:
    """The channel's access and mention policy; see :func:`_should_skip_unmentioned`.

    Adapters that declare ``ChannelAccessPolicy`` can choose closed groups,
    open groups, or mention-only groups. Mention-only groups still fail closed
    if the adapter forgot to implement ``is_group_mentioned``.
    """
    from agentos.session.keys import derive_chat_type

    is_group = derive_chat_type(session_key) == "group"
    interaction_type = (msg.metadata or {}).get("interaction_type")
    is_explicit_interaction = interaction_type == "slash_command"
    policy = getattr(channel, "policy", None)
    custom_evaluator = getattr(channel, "evaluate_access", None)
    if route_envelope is not None:
        route_envelope.runtime_state.clear_channel_admission()
    if callable(custom_evaluator):
        mentioned = not is_group or is_explicit_interaction
        if is_group and not is_explicit_interaction:
            hook = getattr(channel, "is_group_mentioned", None)
            if not callable(hook):
                _warn_missing_mention_hook(channel)
                return True
            mentioned = bool(hook(msg))
        decision = custom_evaluator(
            msg,
            is_group=is_group,
            mentioned=mentioned,
        )
        return _record_access_decision(channel, msg, decision, route_envelope)

    if isinstance(policy, ChannelAccessPolicy):
        if not is_group:
            decision = evaluate_policy(
                policy,
                is_group=False,
                mentioned=False,
                sender_id=msg.sender_id,
            )
            return _record_access_decision(channel, msg, decision, route_envelope)
        if not policy.group_allowed:
            decision = evaluate_policy(
                policy,
                is_group=True,
                mentioned=False,
                sender_id=msg.sender_id,
            )
            return _record_access_decision(channel, msg, decision, route_envelope)
        if not policy.mention_required_in_group or is_explicit_interaction:
            decision = evaluate_policy(
                policy,
                is_group=True,
                mentioned=True,
                sender_id=msg.sender_id,
            )
            return _record_access_decision(channel, msg, decision, route_envelope)

    if not is_group or is_explicit_interaction:
        return False

    hook = getattr(channel, "is_group_mentioned", None)
    if not callable(hook):
        _warn_missing_mention_hook(channel)
        return True  # fail-closed: missing mention hook on a group channel

    mentioned = bool(hook(msg))
    if isinstance(policy, ChannelAccessPolicy):
        decision = evaluate_policy(
            policy,
            is_group=True,
            mentioned=mentioned,
            sender_id=msg.sender_id,
        )
        return _record_access_decision(channel, msg, decision, route_envelope)
    return not mentioned


# ── Gap 3: Typing indicator ──────────────────────────────────────────────


def _start_typing_keepalive(
    channel: Any,
    inbound: IncomingMessage | None = None,
    interval: float | None = None,
    stop_signal: asyncio.Event | None = None,
) -> asyncio.Task | None:
    """Start a background task that periodically refreshes the typing status.

    Uses ``asyncio.create_task`` so typing continues even during long tool calls
    where no events are yielded (a timestamp-in-loop approach would fail here).

    On a streaming adapter (``typing_preamble``) the indicator only covers the
    wait before the first chunk: the task refreshes typing until *stop_signal*
    is set, then returns.  That signal is required there — without it the
    indicator would keep flickering back underneath a message that is already
    being edited live, so a preamble with no signal is simply not started.

    Returns None if the adapter has no ``send_typing`` method (e.g. Terminal).
    The caller MUST cancel the returned task in a ``finally`` block.
    """
    policy = resolve_channel_stream_policy(channel)
    preamble = policy.typing_preamble and stop_signal is not None
    if not policy.typing_keepalive and not preamble:
        return None
    send_typing = getattr(channel, "send_typing", None)
    if not callable(send_typing):
        return None

    raw_interval = (
        interval
        if interval is not None
        else getattr(
            channel,
            "typing_keepalive_interval_s",
            _DEFAULT_TYPING_KEEPALIVE_INTERVAL_S,
        )
    )
    try:
        keepalive_interval = float(raw_interval)
    except (TypeError, ValueError):
        keepalive_interval = _DEFAULT_TYPING_KEEPALIVE_INTERVAL_S
    if keepalive_interval <= 0:
        keepalive_interval = _DEFAULT_TYPING_KEEPALIVE_INTERVAL_S

    typing_kwargs: dict[str, Any] = {}
    if inbound is not None:
        if accepts_keyword_arg(send_typing, "channel_id"):
            typing_kwargs["channel_id"] = inbound.channel_id
        if accepts_keyword_arg(send_typing, "thread_id"):
            thread_id = next(
                (
                    inbound.metadata[key]
                    for key in ("native_thread_id", "thread_id", "message_thread_id")
                    if inbound.metadata.get(key) not in (None, "")
                ),
                None,
            )
            if thread_id is not None:
                typing_kwargs["thread_id"] = str(thread_id)

    async def _keepalive() -> None:
        while True:
            try:
                await send_typing(**typing_kwargs)
            except Exception:
                pass  # typing is best-effort, never crash the loop
            if stop_signal is None:
                await asyncio.sleep(keepalive_interval)
                continue
            try:
                await asyncio.wait_for(stop_signal.wait(), timeout=keepalive_interval)
            except TimeoutError:
                continue
            return

    return asyncio.create_task(_keepalive())


# ── Gap 4: Streaming / batch turn execution ──────────────────────────────


def _optional_positive_config_float(config: Any, attr: str, default: float) -> float | None:
    raw = getattr(config, attr, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = default
    return value if value > 0 else None


def _wrap_channel_turn_stream(stream: Any, config: Any) -> Any:
    from agentos.engine.stream_wrappers import wrap_stream

    return wrap_stream(
        stream,
        idle_timeout=_optional_positive_config_float(
            config,
            "agent_stream_idle_timeout_seconds",
            _DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS,
        ),
        heartbeat_interval=_optional_positive_config_float(
            config,
            "agent_stream_heartbeat_interval_seconds",
            _DEFAULT_STREAM_HEARTBEAT_INTERVAL_SECONDS,
        ),
        heartbeat_phase="channel",
        heartbeat_message="Still working",
    )


async def _emit_run_heartbeat(
    event_bridge: EventBridge | None,
    session_key: str,
    event: RunHeartbeatEvent,
) -> None:
    if event_bridge is None:
        return
    await event_bridge.emit(
        session_key,
        "session.event.run_heartbeat",
        {
            "phase": event.phase,
            "elapsed_ms": event.elapsed_ms,
            "idle_ms": event.idle_ms,
            "message": event.message,
        },
    )


async def _run_turn_with_streaming(
    channel: Any,
    turn_runner: Any,
    msg: IncomingMessage,
    session_key: str,
    event_bridge: EventBridge | None = None,
    semantic_message: str | None = None,
    config: Any = None,
    route_envelope: Any = None,
    attachments: list[dict[str, Any]] | None = None,
    first_chunk_sent: asyncio.Event | None = None,
) -> None:
    """Run the agent turn, sending reply via streaming or batch.

    If the adapter has ``send_streaming``, text deltas are fed through
    an async iterator that the adapter consumes (post + throttled edits).
    Otherwise falls back to batch mode (accumulate all text, send once).

    Error recovery: if an ErrorEvent occurs mid-stream, the existing
    message is edited to append "(Error: ...)" rather than leaving partial
    text visible.  Pre-stream errors send a standalone error message.
    """
    from agentos.agents.scope import resolve_agent_workspace_dir
    from agentos.gateway.routing import build_channel_route_envelope, tool_context_from_envelope
    from agentos.session.keys import parse_agent_id

    agent_id = parse_agent_id(session_key)
    workspace_dir = resolve_agent_workspace_dir(agent_id, config)
    workspace_strict = getattr(config, "workspace_strict", None)
    if not isinstance(workspace_strict, bool):
        # Unset: the route decides (the owner reads anywhere, others stay in).
        workspace_strict = None
    envelope = route_envelope or build_channel_route_envelope(
        msg,
        session_key=session_key,
        session_prefix=getattr(channel, "channel_id", None) or "unknown",
        agent_id=agent_id,
    )
    tool_ctx = tool_context_from_envelope(
        envelope,
        workspace_dir=str(workspace_dir),
        workspace_strict=workspace_strict,
        default_elevated=configured_default_elevated(config),
        owner_dm_mode=configured_owner_dm_mode(config),
    )
    use_streaming = resolve_channel_stream_policy(channel).relay_stream

    if use_streaming:
        await _run_turn_streaming_path(
            channel,
            turn_runner,
            msg,
            session_key,
            tool_ctx,
            event_bridge,
            semantic_message,
            config,
            attachments,
            first_chunk_sent=first_chunk_sent,
        )
    else:
        await _run_turn_batch_path(
            channel,
            turn_runner,
            msg,
            session_key,
            tool_ctx,
            event_bridge,
            semantic_message,
            config,
            attachments,
        )


def _build_reply_message(channel: Any, content: str, msg: IncomingMessage) -> OutgoingMessage:
    builder = getattr(channel, "build_reply_message", None)
    if callable(builder):
        reply = builder(content, msg)
        if isinstance(reply, OutgoingMessage):
            return _sanitize_outgoing_message(reply)
    return _sanitize_outgoing_message(OutgoingMessage(content=content))


def _build_command_reply_message(
    channel: Any,
    reply: OutgoingMessage,
    inbound: IncomingMessage,
) -> OutgoingMessage:
    """Preserve command metadata while applying adapter-specific reply routing."""
    builder = getattr(channel, "build_reply_message", None)
    if not callable(builder):
        return _sanitize_outgoing_message(reply)
    routed = builder(reply.content, inbound)
    if not isinstance(routed, OutgoingMessage):
        return _sanitize_outgoing_message(reply)
    metadata = {**routed.metadata, **reply.metadata}
    return _sanitize_outgoing_message(
        reply.model_copy(
            update={
                "metadata": metadata,
                "reply_to": routed.reply_to,
            }
        )
    )


def _route_envelope_reply_message(
    content: str,
    route_envelope: Any,
    *,
    metadata: dict[str, Any] | None = None,
) -> OutgoingMessage:
    """Build a reply that preserves channel id when targeting a thread id."""
    channel_id = getattr(route_envelope, "channel_id", None)
    thread_id = getattr(route_envelope, "thread_id", None)
    merged_metadata = dict(metadata or {})
    if thread_id and channel_id:
        merged_metadata.setdefault("channel", channel_id)
    return _sanitize_outgoing_message(
        OutgoingMessage(
            content=content,
            reply_to=thread_id or channel_id,
            metadata=merged_metadata,
        )
    )


def _preserve_route_channel_metadata(
    reply: OutgoingMessage,
    route_envelope: Any,
) -> OutgoingMessage:
    """Add route channel metadata to thread-targeted replies when needed."""
    channel_id = getattr(route_envelope, "channel_id", None)
    thread_id = getattr(route_envelope, "thread_id", None)
    if not channel_id or not thread_id or reply.reply_to != thread_id:
        return _sanitize_outgoing_message(reply)
    metadata = dict(reply.metadata or {})
    metadata.setdefault("channel", channel_id)
    return _sanitize_outgoing_message(
        OutgoingMessage(
            content=reply.content,
            attachments=list(reply.attachments),
            metadata=metadata,
            reply_to=reply.reply_to,
        )
    )


def _status_reactor(channel: Any) -> Any:
    from agentos.channels._reactions import NULL_STATUS_REACTOR

    return getattr(channel, "status_reactor", NULL_STATUS_REACTOR)


def _streaming_reply_kwargs(channel: Any, msg: IncomingMessage) -> dict[str, Any]:
    builder = getattr(channel, "streaming_reply_kwargs", None)
    if not callable(builder):
        return {}
    return dict(builder(msg))


_STREAM_DONE = object()

# Coalescing window for consecutive text deltas in the relay queue. The
# relay yields a batched chunk once either threshold is reached. Both
# defaults are 0 so the relay preserves its historical one-chunk-per-delta
# behaviour out of the box; tuning either via ``config.task_runtime``
# enables coalescing for adapters that incur a per-call cost on
# ``send_streaming`` updates.
_STREAM_RELAY_DEFAULT_COALESCE_MS = 0.0
_STREAM_RELAY_DEFAULT_COALESCE_CHARS = 0


def _resolve_stream_relay_coalesce(config: Any) -> tuple[float, int]:
    """Return ``(window_seconds, char_threshold)`` for stream relay batching.

    ``None`` config or absent fields fall back to the module defaults so
    legacy call sites (tests, embedded use) keep their historical behaviour.
    """
    window_ms = _STREAM_RELAY_DEFAULT_COALESCE_MS
    char_threshold = _STREAM_RELAY_DEFAULT_COALESCE_CHARS
    runtime_cfg = getattr(config, "task_runtime", None) if config is not None else None
    cfg_window = getattr(runtime_cfg, "stream_relay_coalesce_ms", None)
    if isinstance(cfg_window, int | float) and cfg_window >= 0:
        window_ms = float(cfg_window)
    cfg_chars = getattr(runtime_cfg, "stream_relay_coalesce_chars", None)
    if isinstance(cfg_chars, int) and cfg_chars >= 0:
        char_threshold = cfg_chars
    return window_ms / 1000.0, char_threshold


class _RuntimeApprovalPrompts:
    """Send the approvals a runtime channel turn is waiting on as Approve / Deny prompts.

    The in-process turn paths send a prompt the moment the tool result arrives
    (``_run_turn_batch_path`` / ``_run_turn_streaming_path``). A turn that runs on the
    task runtime reaches the chat only through its stream sink, so this sink (wrapping
    the stream relay's, when there is one) does the same: the engine's tool batch waits
    for the approval inside the turn (``ToolBatchExecutor``), so the prompt is sent as
    soon as its tool result is seen, after the event has gone on to the relay. A prompt
    that could not go out (the chat's send failed, also as plain text) is tried again:
    by a later event for the same approval (the call's retry), once more after
    :attr:`RETRY_DELAY_S` while the approval is still pending, and by :meth:`deliver`
    once the turn has ended. Each approval goes out once; one already resolved
    (answered in the console) is not sent.

    Only an interactive turn (your own direct message) gets prompts: any other channel
    turn runs unattended, so nobody in its chat may answer one. A tool result only
    names the approval: the prompt is built from the approval queue's entry, and only
    for an entry this turn's own session raised, so a tool that returns
    approval-shaped output can neither post a prompt nor record who may press.
    """

    #: Seconds before a prompt that could not be sent is tried once more mid-turn.
    RETRY_DELAY_S = 2.0

    def __init__(
        self,
        channel: Any,
        inbound: IncomingMessage,
        session_key: str,
        inner: Callable[[Any], Awaitable[None]] | None = None,
        *,
        session_grant: bool = False,
    ) -> None:
        self._channel = channel
        self._inbound = inbound
        self._session_key = session_key
        self._inner = inner
        self._session_grant = session_grant
        self._pending: dict[str, dict[str, Any]] = {}
        self._sent: set[str] = set()
        #: approval id -> its one delayed retry (:meth:`_retry_later`).
        self._retries: dict[str, asyncio.Task[None]] = {}
        self._turn_ended = asyncio.Event()

    @classmethod
    def maybe_start(
        cls,
        channel: Any,
        inbound: IncomingMessage,
        session_key: str,
        task_runtime: Any,
        stream_relay: _RuntimeChannelStreamRelay | None,
        *,
        interactive: bool,
        session_grant: bool = False,
    ) -> _RuntimeApprovalPrompts | None:
        if not interactive:
            return None
        enqueue = getattr(task_runtime, "enqueue", None)
        if not callable(enqueue) or not accepts_keyword_arg(enqueue, "stream_event_sink"):
            return None
        return cls(
            channel,
            inbound,
            session_key,
            stream_relay.emit if stream_relay is not None else None,
            session_grant=session_grant,
        )

    @staticmethod
    def sink(
        prompts: _RuntimeApprovalPrompts | None,
        stream_relay: _RuntimeChannelStreamRelay | None,
    ) -> Callable[[Any], Awaitable[None]] | None:
        """The stream sink to hand the runtime: the prompts' (which feeds the relay)."""
        if prompts is not None:
            return prompts.emit
        return stream_relay.emit if stream_relay is not None else None

    async def emit(self, event: Any) -> None:
        approval_id = ""
        if isinstance(event, ToolResultEvent):
            pending = _pending_approval_payload(event.result, event.tool_name)
            if pending is not None:
                approval_id = str(pending["approval_id"])
                self._pending.setdefault(approval_id, pending)
        if self._inner is not None:
            await self._inner(event)
        if approval_id and not await self._send(approval_id):
            self._retry_later(approval_id)

    async def deliver(self) -> None:
        """Send what is still unsent once the turn has ended (after its reply)."""
        self._turn_ended.set()  # a delayed retry goes now instead of sleeping on
        if self._retries:
            await asyncio.gather(*self._retries.values(), return_exceptions=True)
        approval_ids = [key for key in self._pending if key not in self._sent]
        self._pending.clear()
        for approval_id in approval_ids:
            await self._send(approval_id)

    async def _send(self, approval_id: str) -> bool:
        """Send *approval_id*'s prompt unless it went out already; ``False`` if that failed.

        A prompt that could not be sent is dropped from ``_sent``, so the next try
        (a later event, the delayed retry, :meth:`deliver`) sends it.
        """
        if approval_id in self._sent:
            return True
        self._sent.add(approval_id)
        prompt = _own_pending_approval_prompt(approval_id, self._session_key)
        if prompt is None:
            return True
        sent = False
        try:
            sent = await _deliver_channel_approval_prompt(
                self._channel,
                self._inbound,
                prompt,
                self._session_key,
                session_grant=self._session_grant,
            )
        except Exception as exc:  # noqa: BLE001 - the turn goes on; it is tried again
            log.warning("channel_dispatch.runtime_approval_prompt_failed", error=str(exc))
        finally:
            if not sent:
                self._sent.discard(approval_id)
        return sent

    def _retry_later(self, approval_id: str) -> None:
        """Try *approval_id*'s prompt once more after :attr:`RETRY_DELAY_S`, once per turn.

        Without it, a brief send error would leave the turn waiting for the approval
        with no buttons in the chat until the wait runs out.
        """
        if approval_id not in self._retries and not self._turn_ended.is_set():
            self._retries[approval_id] = asyncio.create_task(self._retry(approval_id))

    async def _retry(self, approval_id: str) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._turn_ended.wait(), self.RETRY_DELAY_S)
        await self._send(approval_id)


def _route_is_interactive(route_envelope: Any, config: Any) -> bool:
    from agentos.gateway.routing import route_is_interactive

    try:
        return route_is_interactive(route_envelope, configured_owner_dm_mode(config))
    except (TypeError, ValueError):  # an unreadable route is not interactive: no prompts
        return False


def _route_offers_session_grant(route_envelope: Any, config: Any) -> bool:
    """Whether this turn's prompts may offer "Allow for this session".

    Only your own direct message (``routing.is_owner_dm_route``), and only when the
    press would change something: the console's default lets the session reach
    ``bypass`` (``permissions.default_mode``).
    """
    from agentos.gateway.routing import is_owner_dm_route, owner_dm_elevation

    try:
        if not is_owner_dm_route(route_envelope, configured_owner_dm_mode(config)):
            return False
    except (TypeError, ValueError):  # an unreadable route is nobody's own
        return False
    return owner_dm_elevation("bypass", configured_default_elevated(config)) == "bypass"


def _own_pending_approval_prompt(approval_id: str, session_key: str) -> dict[str, Any] | None:
    """The prompt for *approval_id*, from the queue, when *session_key* raised it.

    ``None`` when the queue has no such entry, it is already resolved (answered in the
    console), or another session raised it: nothing a tool returned is trusted here.
    """
    from agentos.gateway.approval_channel_relay import prompt_fields

    try:
        from agentos.gateway.approval_queue import get_approval_queue

        entry = get_approval_queue().get(approval_id)
    except Exception:  # noqa: BLE001 - no entry on record: no prompt
        return None
    params = entry.params if isinstance(entry.params, dict) else {}
    if entry.resolved or not session_key or params.get("sessionKey") != session_key:
        return None
    return prompt_fields(entry)


class _RuntimeChannelStreamRelay:
    """Bridge one runtime task's stream events into a channel streaming adapter.

    The relay coalesces consecutive text deltas into larger chunks before
    handing them to ``send_streaming`` — adapters that incur a per-call cost
    (rate-limited message edits, network round trips) benefit from batching
    micro-deltas.  When ``send_streaming`` fails mid-stream the relay falls
    back to a single ``channel.send`` carrying the not-yet-delivered text so
    the user still sees the rest of the reply.
    """

    def __init__(self, channel: Any, inbound: IncomingMessage, config: Any = None) -> None:
        self._channel = channel
        self._inbound = inbound
        self._config = config
        self._queue: asyncio.Queue[str | object] = asyncio.Queue()
        self._artifacts: list[dict[str, Any]] = []
        self.delivered_artifact_keys: set[str] = set()
        self._task: asyncio.Task[Any] | None = None
        self._closed = False
        self.text_emitted = False
        self.stream_error: BaseException | None = None
        # Set the moment the first chunk is handed to ``send_streaming``. The
        # typing preamble waits on this: once the adapter has text to show, the
        # indicator has nothing left to say.
        self.first_chunk_sent = asyncio.Event()
        # Buffer of chunks already yielded to ``send_streaming``. If the
        # adapter raises mid-stream the relay falls back to ``channel.send``
        # with the chunks that never made it through.
        self._yielded_chunks: list[str] = []
        self._undelivered_index = 0
        coalesce_window_s, coalesce_chars = _resolve_stream_relay_coalesce(config)
        self._coalesce_window_s = coalesce_window_s
        self._coalesce_chars = coalesce_chars

    @classmethod
    def maybe_start(
        cls,
        channel: Any,
        inbound: IncomingMessage,
        task_runtime: Any,
        config: Any = None,
    ) -> _RuntimeChannelStreamRelay | None:
        if not resolve_channel_stream_policy(channel).relay_stream:
            return None
        enqueue = getattr(task_runtime, "enqueue", None)
        if not callable(enqueue) or not accepts_keyword_arg(enqueue, "stream_event_sink"):
            return None
        relay = cls(channel, inbound, config)
        relay._task = asyncio.create_task(relay._run())
        return relay

    async def _run(self) -> Any:
        try:
            return await self._channel.send_streaming(
                self._chunks(),
                **_streaming_reply_kwargs(self._channel, self._inbound),
            )
        except Exception as exc:  # noqa: BLE001 - streaming is best-effort fallback.
            self.stream_error = exc
            log.warning(
                "channel_dispatch.runtime_streaming_failed",
                channel_type=type(self._channel).__name__,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return None

    async def _coalesce_next_batch(
        self,
        first_text: str,
    ) -> tuple[str, object | None]:
        """Aggregate consecutive text items until window or char threshold.

        Returns ``(batched_text, sentinel_or_none)`` — when the trailing
        sentinel is ``_STREAM_DONE`` the caller flushes and exits.
        """
        if self._coalesce_window_s <= 0 and self._coalesce_chars <= 0:
            return first_text, None
        buffer = [first_text]
        size = len(first_text)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._coalesce_window_s if self._coalesce_window_s > 0 else None
        while True:
            if self._coalesce_chars and size >= self._coalesce_chars:
                return "".join(buffer), None
            remaining = deadline - loop.time() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                return "".join(buffer), None
            try:
                if remaining is None:
                    item = self._queue.get_nowait()
                else:
                    item = await asyncio.wait_for(self._queue.get(), timeout=remaining)
            except (asyncio.QueueEmpty, TimeoutError):
                return "".join(buffer), None
            if item is _STREAM_DONE:
                return "".join(buffer), _STREAM_DONE
            if isinstance(item, str):
                buffer.append(item)
                size += len(item)

    async def _chunks(self) -> AsyncIterator[str]:
        sanitizer = _DirectiveTagStreamSanitizer()
        while True:
            item = await self._queue.get()
            if item is _STREAM_DONE:
                tail = sanitizer.flush()
                if tail:
                    self._yielded_chunks.append(tail)
                    self.first_chunk_sent.set()
                    yield tail
                    # Only advance the delivered watermark when the consumer
                    # accepted the chunk (yield returned). If yield raises,
                    # the consumer failed to process it and the chunk must
                    # be replayed via the close() fallback path.
                    self._undelivered_index = len(self._yielded_chunks)
                return
            if not isinstance(item, str):
                continue
            batched, sentinel = await self._coalesce_next_batch(item)
            chunk = sanitizer.clean(batched)
            if chunk:
                self._yielded_chunks.append(chunk)
                self.first_chunk_sent.set()
                yield chunk
                self._undelivered_index = len(self._yielded_chunks)
            if sentinel is _STREAM_DONE:
                tail = sanitizer.flush()
                if tail:
                    self._yielded_chunks.append(tail)
                    self.first_chunk_sent.set()
                    yield tail
                    self._undelivered_index = len(self._yielded_chunks)
                return

    async def emit(self, event: Any) -> None:
        artifact = _artifact_event_payload(event)
        if artifact is not None:
            self._artifacts.append(artifact)
            return
        ask_text = _ask_user_reply_text(event)
        if ask_text is not None:
            prefix = "\n\n" if self.text_emitted else ""
            self.text_emitted = True
            await self._queue.put(f"{prefix}{ask_text}")
            return
        text = _text_delta_from_event(event)
        if not text:
            return
        text = _strip_artifact_markers_from_channel_text(text)
        if not text:
            return
        self.text_emitted = True
        await self._queue.put(text)

    async def close(self, timeout: float = 10.0) -> None:
        if self._closed:
            return
        self._closed = True
        artifact_lines = (
            []
            if _can_deliver_channel_files(self._channel)
            else _artifact_fallback_lines(self._artifacts)
        )
        if artifact_lines:
            prefix = "\n\n" if self.text_emitted else ""
            artifact_text = "\n".join(artifact_lines)
            await self._queue.put(f"{prefix}{artifact_text}")
            self.text_emitted = True
        await self._queue.put(_STREAM_DONE)
        # A turn that ends without ever emitting text still has to release the
        # typing preamble; nothing else will set the event in that case.
        self.first_chunk_sent.set()
        if self._task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=timeout)
        except TimeoutError as exc:
            self.stream_error = exc
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        except Exception as exc:  # noqa: BLE001 - error already becomes batch fallback.
            self.stream_error = exc

        # Per-event delivery fallback: when send_streaming raised mid-stream,
        # any chunk that was queued but never reached the consumer must
        # still land via channel.send. Drain the relay queue for queued
        # text items, concatenate with chunks already yielded but not
        # delivered, and send as a single batch reply. Successful streams
        # (stream_error is None) skip this branch.
        if self.stream_error is not None:
            queued_remainder: list[str] = []
            while True:
                try:
                    item = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if item is _STREAM_DONE:
                    continue
                if isinstance(item, str):
                    queued_remainder.append(item)
            undelivered_yielded = "".join(self._yielded_chunks[self._undelivered_index :])
            fallback_text = undelivered_yielded + "".join(queued_remainder)
            if fallback_text:
                try:
                    await self._channel.send(
                        _build_reply_message(
                            self._channel,
                            fallback_text,
                            self._inbound,
                        )
                    )
                except Exception as send_exc:  # noqa: BLE001 - log only.
                    log.warning(
                        "channel_dispatch.stream_relay_batch_fallback_failed",
                        channel_type=type(self._channel).__name__,
                        error_type=type(send_exc).__name__,
                        error=str(send_exc),
                    )
                self._undelivered_index = len(self._yielded_chunks)

        if _can_deliver_channel_files(self._channel):
            undelivered = await _deliver_artifacts_as_channel_files(
                self._channel,
                self._inbound,
                self._artifacts,
                self._config,
            )
            undelivered_keys = {
                key for artifact in undelivered if (key := _artifact_delivery_key(artifact))
            }
            self.delivered_artifact_keys.update(
                key
                for artifact in self._artifacts
                if (key := _artifact_delivery_key(artifact)) and key not in undelivered_keys
            )
            fallback_lines = _artifact_fallback_lines(undelivered)
            if fallback_lines:
                await self._channel.send(
                    _build_reply_message(
                        self._channel,
                        "\n".join(fallback_lines),
                        self._inbound,
                    )
                )


def _ask_user_reply_text(event: Any) -> str | None:
    """Render a presented ask_user question for a text-only channel reply.

    Channels have no clickable options; the question is appended to the
    reply as a numbered list and the user answers by typing a number or
    free text as their next message. Duck-typed so both ToolResultEvent
    instances and dict-shaped runtime events work.
    """
    if isinstance(event, dict):
        tool_name = event.get("tool_name")
        content = event.get("result")
        is_error = bool(event.get("is_error"))
    else:
        tool_name = getattr(event, "tool_name", None)
        content = getattr(event, "result", None)
        is_error = bool(getattr(event, "is_error", False))
    if is_error:
        return None
    questions = questions_from_tool_result(tool_name, content)
    if questions is not None:
        return format_questions_as_text(questions)
    return None


def _pending_approval_payload(content: Any, tool_name: str = "") -> dict[str, Any] | None:
    """The pending-approval result a tool returned, named for the prompt (``tool_name``)."""
    payload = None
    if isinstance(content, dict):
        payload = content
    elif isinstance(content, str):
        try:
            payload = json.loads(content)
        except (TypeError, ValueError):
            return None
    if not isinstance(payload, dict):
        return None
    if payload.get("status") not in {"approval_required", "approval_pending"}:
        return None
    approval_id = payload.get("approval_id")
    if not isinstance(approval_id, str) or not approval_id:
        return None
    if tool_name and not payload.get("tool_name"):
        payload = {**payload, "tool_name": tool_name}
    return payload


def _channel_kind(channel: Any) -> str:
    """Resolve the platform an adapter speaks for, e.g. ``telegram``.

    ``transport_name`` is NOT it: on the real adapters it is a property whose
    value is the wire transport (``polling``/``webhook``/``websocket``), and
    Discord does not expose it at all. The platform lives on the capability
    profile; the class name is the fallback for duck-typed adapters.
    """
    profile = getattr(channel, "capability_profile", None)
    channel_type = getattr(profile, "channel_type", None)
    if isinstance(channel_type, str) and channel_type:
        return channel_type.lower()
    return type(channel).__name__.removesuffix("Channel").lower()


def _channel_config_name(channel: Any) -> str:
    name = getattr(channel, "name", None) or getattr(getattr(channel, "config", None), "name", "")
    return str(name or "")


async def _answer_setup_code_command(
    channel: Any, msg: IncomingMessage, session_key: str, route_envelope: Any
) -> bool:
    """Take any message that mentions ``/approve-setup``; ``True`` when it was taken.

    The approver list, the code, the direct-message rule and the proposal checks are the
    gateway's (``gateway.setup_channels``); this decides only whether the message is a
    direct message, and carries the text in and the reply out. A direct message is a
    positive signal, not the absence of a group one: the adapter said ``is_group`` is
    ``False`` and the session key is a direct one. A Slack multi-person DM, or a message
    with no ``is_group`` at all, is not.
    """
    from agentos.gateway.setup_channels import get_setup_channel_approvals, mentions_command

    text = msg.content or ""
    approvals = get_setup_channel_approvals()
    if approvals is None:
        return False
    if not mentions_command(text):
        # A live code typed into any other message is readable by others: void it. The
        # message itself carries on; the code in it is dead.
        approvals.void_leaked_codes(_channel_config_name(channel), text)
        return False
    is_dm = _is_direct_message(msg, session_key)
    name = _channel_config_name(channel)
    sender = str(msg.sender_id or "")
    admitted = False
    if is_dm and approvals.is_approver(name, sender):
        # Only an approver's admission is looked at: a stranger's message is dropped without
        # the denial record or pairing request the mention gate would make.
        admitted = not _should_skip_unmentioned(channel, msg, session_key, route_envelope)
    reply = await approvals.handle_command(
        name,
        sender_id=sender,
        is_dm=is_dm,
        admitted=admitted,
        text=text,
    )
    if reply:
        try:
            await channel.send(_route_envelope_reply_message(reply, route_envelope))
        except Exception as exc:  # noqa: BLE001 - the decision stands; the reply is a courtesy
            log.warning("channel_dispatch.setup_command_reply_failed", error=str(exc))
    return True


@dataclass(frozen=True, slots=True)
class _ApprovalAudience:
    """Who may press Approve / Deny on a prompt: ``note`` says so in the chat, plain text."""

    buttons: bool = True
    note: str = ""
    #: Add "Allow for this session": only on your own direct message's own prompt.
    session_grant: bool = False


def _approval_audience(
    channel: Any, inbound: IncomingMessage, pending: dict[str, Any], session_key: str
) -> _ApprovalAudience:
    """Record who may decide this prompt and what the chat is told about it.

    A direct message is unchanged. In a group, channel or thread only the person whose
    message started the turn or a ``setup_approvers`` sender may press; with neither,
    the buttons are left off. A relayed child prompt (no inbound sender) comes with the
    child's ``session_key``: its requester is the one recorded when it was spawned.
    """
    from agentos.gateway import approval_custody as custody

    name = _channel_config_name(channel)
    if inbound.sender_id:
        requester = _turn_requester(inbound, session_key, getattr(inbound, "sender_ids", None))
    else:
        requester = custody.child_requester(session_key)
        if requester is None and _chat_is_direct(channel, inbound.channel_id):
            # A relayed prompt whose spawn is not on record (a restart since): a chat the
            # platform's own id shape marks as one-to-one is still a direct message.
            return _ApprovalAudience()
    if requester is not None and requester.is_dm:
        return _ApprovalAudience()
    approval_id = str(pending.get("approval_id") or "")
    custody.record_prompt_requester(approval_id, requester)
    has_approvers = custody.has_setup_approvers(name)
    if requester is None or not requester.sender_id:
        if has_approvers:
            return _ApprovalAudience(note="Only a configured setup approver can approve this.")
        return _ApprovalAudience(
            buttons=False,
            note="No one in this chat can approve this. Approve it in the console.",
        )
    return _ApprovalAudience(note=f"Only {custody.display_name(requester)} can approve this.")


def _offer_session_grant(
    channel: Any, inbound: IncomingMessage, pending: dict[str, Any], session_key: str
) -> bool:
    """Record your own direct message's prompt so "Allow for this session" may be pressed.

    Only for a chat the adapter proved one-to-one, sent by the person the prompt goes
    to, a ``setup_approvers`` sender there, and a command prompt *session_key* itself
    raised (``approval_custody.offers_session_grant``).
    """
    from agentos.gateway import approval_custody as custody
    from agentos.gateway.approval_queue import get_approval_queue

    sender = str(inbound.sender_id or "")
    chat_id = str(inbound.channel_id or "")
    name = _channel_config_name(channel)
    approval_id = str(pending.get("approval_id") or "")
    if not (_is_proven_direct_1to1(inbound) and sender and chat_id and name and approval_id):
        return False
    try:
        entry = get_approval_queue().get(approval_id)
    except Exception:  # noqa: BLE001 - no entry on record: no session button
        return False
    params = entry.params if isinstance(entry.params, dict) else {}
    if entry.resolved or not session_key or params.get("sessionKey") != session_key:
        return False
    if not custody.offers_session_grant(entry) or not custody.is_setup_approver(name, sender):
        return False
    custody.record_owner_dm_prompt(
        approval_id,
        channel_name=name,
        chat_id=chat_id,
        sender_id=sender,
        session_key=session_key,
    )
    return True


def _chat_is_direct(channel: Any, chat_id: str) -> bool:
    chat = str(chat_id or "")
    kind = _channel_kind(channel)
    if kind == "telegram":
        return chat.isdigit()  # groups and channels have negative ids
    if kind == "slack":
        return chat.startswith("D")
    return False


def _turn_requester(
    msg: IncomingMessage, session_key: str, sender_ids: frozenset[str] | None = None
) -> TurnRequester | None:
    """The one human whose message started this turn.

    None without a sender, and for a debounced batch that merged several senders
    (*sender_ids*): text from more than one sender is nobody's own request.
    """
    from agentos.tools.types import TurnRequester

    sender = str(msg.sender_id or "")
    if not sender or (sender_ids is not None and sender_ids != frozenset({sender})):
        return None
    return TurnRequester(
        sender_id=sender,
        name=str((msg.metadata or {}).get("sender_display_name") or ""),
        is_dm=_is_direct_message(msg, session_key),
    )


async def _deliver_channel_approval_prompt(
    channel: Any,
    inbound: IncomingMessage,
    pending: dict[str, Any],
    session_key: str = "",
    *,
    session_grant: bool = False,
) -> bool:
    """Send the approval prompt, degrading to plain text if rendering fails.

    The turn loops around this call only catch ``TimeoutError``, so anything
    raised while building the platform's interactive payload would unwind the
    whole turn and leave the user with silence. Returns whether a prompt reached
    the chat (with buttons, or as the plain-text fallback); ``False`` only when
    both sends failed.

    *session_grant* is set only by your own direct message's turn
    (:class:`_RuntimeApprovalPrompts`); the prompt then also offers "Allow for this
    session" when :func:`_offer_session_grant` agrees.
    """
    if _is_proven_direct_1to1(inbound):
        from agentos.gateway.approval_custody import record_direct_1to1_prompt

        record_direct_1to1_prompt(
            str(pending.get("approval_id") or ""),
            channel_name=_channel_config_name(channel),
            chat_id=str(inbound.channel_id or ""),
            sender_id=str(inbound.sender_id or ""),
        )
    try:
        audience = _approval_audience(channel, inbound, pending, session_key)
    except Exception as exc:  # noqa: BLE001 - never lose the prompt over the audience note
        log.warning("channel_dispatch.approval_audience_failed", error=str(exc))
        audience = _ApprovalAudience(buttons=False, note="Approve it in the console.")
    kind = _channel_kind(channel)
    prompt = approval_prompt(pending, kind)
    if (
        session_grant
        and audience.buttons
        and prompt.whole
        and _offer_session_grant(channel, inbound, pending, session_key)
    ):
        audience = replace(audience, session_grant=True)
    # One prompt at a time in a chat, its fallback included, so the parts of two never mix.
    # A topic or thread is not part of the key: some clients show them all as one list.
    key = (kind, _channel_config_name(channel), str(inbound.channel_id or ""))
    lock = _prompt_locks.setdefault(key, asyncio.Lock())
    try:
        async with lock, asyncio.timeout(_PROMPT_SECONDS):
            try:
                await _send_channel_approval_prompt(channel, inbound, pending, audience)
                return True
            except Exception as exc:  # noqa: BLE001 - a dead prompt must not kill the turn
                log.warning(
                    "channel_dispatch.approval_prompt_failed",
                    channel_type=type(channel).__name__,
                    error_type=type(exc).__name__,
                    error=str(exc),
                )
            route = _approval_prompt_route(kind, inbound, _prompt_metadata(channel, inbound))
            await _send_prompt_messages(
                channel, inbound, pending, [(text, route) for text in _noted(prompt, audience)]
            )
    except Exception as exc:  # noqa: BLE001 - nothing left to fall back to
        log.warning(
            "channel_dispatch.approval_prompt_fallback_failed",
            channel_type=type(channel).__name__,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        return False
    return True


#: The lock of each chat a prompt is being sent to; gone once nobody holds or awaits it.
_prompt_locks: WeakValueDictionary[tuple[str, str, str], asyncio.Lock] = WeakValueDictionary()
#: The longest one prompt, its fallback included, may keep the next one waiting. A send
#: that hangs is given up then; cut off before its last message, a prompt has no buttons.
_PROMPT_SECONDS = 60.0
#: The longest wait a rate limit may ask for between two parts, granted once a prompt.
_FLOOD_WAIT_SECONDS = 20.0


def _noted(prompt: ApprovalPrompt, audience: _ApprovalAudience) -> list[str]:
    """The prompt's messages, with who may answer under the last."""
    *parts, last = prompt.messages
    return [*parts, f"{last}\n\n{audience.note}" if audience.note else last]


def _prompt_metadata(channel: Any, inbound: IncomingMessage) -> dict[str, Any]:
    """Where a prompt goes: the chat it came from and, on Slack, the thread."""
    metadata: dict[str, Any] = {"channel": inbound.channel_id}
    if hasattr(channel, "_reply_thread_ts"):
        thread_ts = channel._reply_thread_ts(inbound)
        if thread_ts:
            metadata["thread_ts"] = thread_ts
    return metadata


def _prompt_is_over(approval_id: str) -> bool:
    """Whether the approval was answered or has expired. One that is not on record is not."""
    from agentos.gateway.approval_queue import get_approval_queue

    try:
        queue = get_approval_queue()
        entry = queue.get(approval_id)
        return entry.resolved or queue.lifespan_end(entry) <= time.time()
    except Exception:  # noqa: BLE001 - no entry on record, or no queue to ask
        return False


async def _send_prompt_messages(
    channel: Any,
    inbound: IncomingMessage,
    pending: dict[str, Any],
    messages: list[tuple[str, dict[str, Any]]],
) -> None:
    """Send the ``(text, metadata)`` of one prompt in order; stop once it is answered."""
    approval_id = str(pending.get("approval_id") or "")
    waited = False
    for text, metadata in messages:
        message = OutgoingMessage(content=text, reply_to=inbound.channel_id, metadata=metadata)
        if _prompt_is_over(approval_id):
            return
        try:
            await channel.send(message)
        except Exception as exc:
            wait = getattr(exc, "retry_after", None)
            if waited or not isinstance(wait, int | float) or not 0 <= wait <= _FLOOD_WAIT_SECONDS:
                raise
            waited = True
            await asyncio.sleep(wait)
            if _prompt_is_over(approval_id):
                return
            await channel.send(message)


_ALLOW_SESSION_LABEL = "Allow for this session"


async def _send_channel_approval_prompt(
    channel: Any,
    inbound: IncomingMessage,
    pending: dict[str, Any],
    audience: _ApprovalAudience | None = None,
) -> None:
    audience = audience or _ApprovalAudience()
    approval_id = pending.get("approval_id")
    kind = _channel_kind(channel)
    prompt = approval_prompt(pending, kind)
    *parts, text = _noted(prompt, audience)

    metadata = _prompt_metadata(channel, inbound)
    # The parts of a long command go out before the message with the buttons.
    part_route = _approval_prompt_route(kind, inbound, dict(metadata))

    if not audience.buttons:
        pass
    elif kind == "telegram":
        metadata["reply_markup"] = {
            "inline_keyboard": [
                [
                    *(
                        [{"text": "Approve", "callback_data": f"approve:{approval_id}"}]
                        if prompt.whole
                        else []
                    ),
                    {"text": "Deny", "callback_data": f"deny:{approval_id}"},
                ],
                *(
                    [
                        [
                            {
                                "text": _ALLOW_SESSION_LABEL,
                                "callback_data": f"{ALLOW_SESSION_ACTION}:{approval_id}",
                            }
                        ]
                    ]
                    if audience.session_grant
                    else []
                ),
            ]
        }
    elif kind == "slack":
        metadata["blocks"] = [
            {
                "type": "section",
                # ``verbatim``: Slack does not look for links and names of its own.
                "text": {"type": "mrkdwn", "text": prompt.messages[-1], "verbatim": True},
            },
            *(
                [{"type": "context", "elements": [{"type": "plain_text", "text": audience.note}]}]
                if audience.note
                else []
            ),
            {
                "type": "actions",
                "block_id": "approval_actions",
                "elements": [
                    *(
                        [
                            {
                                "type": "button",
                                "text": {"type": "plain_text", "text": "Approve"},
                                "style": "primary",
                                "value": f"approve:{approval_id}",
                                "action_id": "approve_btn",
                            }
                        ]
                        if prompt.whole
                        else []
                    ),
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Deny"},
                        "style": "danger",
                        "value": f"deny:{approval_id}",
                        "action_id": "deny_btn",
                    },
                    *(
                        [
                            {
                                "type": "button",
                                "text": {"type": "plain_text", "text": _ALLOW_SESSION_LABEL},
                                "value": f"{ALLOW_SESSION_ACTION}:{approval_id}",
                                "action_id": "allow_session_btn",
                            }
                        ]
                        if audience.session_grant
                        else []
                    ),
                ],
            },
        ]
    elif kind == "discord":
        metadata["components"] = [
            {
                "type": 1,
                "components": [
                    *(
                        [
                            {
                                "type": 2,
                                "style": 3,
                                "label": "Approve",
                                "custom_id": f"approve:{approval_id}",
                            }
                        ]
                        if prompt.whole
                        else []
                    ),
                    {
                        "type": 2,
                        "style": 4,
                        "label": "Deny",
                        "custom_id": f"deny:{approval_id}",
                    },
                    *(
                        [
                            {
                                "type": 2,
                                "style": 2,
                                "label": _ALLOW_SESSION_LABEL,
                                "custom_id": f"{ALLOW_SESSION_ACTION}:{approval_id}",
                            }
                        ]
                        if audience.session_grant
                        else []
                    ),
                ],
            }
        ]

    if audience.buttons:
        from agentos.gateway.approval_custody import record_prompt_chat

        record_prompt_chat(
            str(approval_id or ""),
            channel_name=_channel_config_name(channel),
            chat_id=str(inbound.channel_id or ""),
        )
    route = _approval_prompt_route(kind, inbound, metadata)
    await _send_prompt_messages(
        channel, inbound, pending, [*((part, part_route) for part in parts), (text, route)]
    )


def _approval_prompt_route(
    kind: str, inbound: IncomingMessage, metadata: dict[str, Any]
) -> dict[str, Any]:
    """Address an approval prompt to the inbound chat (and its topic, if any).

    Telegram reads ``channel`` together with ``reply_to`` as chat plus forum topic, so
    the prompt went out with the chat id as its ``message_thread_id``; it is addressed
    by ``chat_id`` instead, with the inbound message's own topic.
    """
    if kind != "telegram":
        return metadata
    routed = {key: value for key, value in metadata.items() if key != "channel"}
    routed["chat_id"] = inbound.channel_id
    if (thread_id := (inbound.metadata or {}).get("thread_id")) is not None:
        routed["thread_id"] = thread_id
    return routed


def _text_delta_from_event(event: Any) -> str:
    if isinstance(event, TextDeltaEvent):
        return event.text
    kind = getattr(event, "kind", None)
    if kind == "text_delta":
        text = getattr(event, "text", "")
        return text if isinstance(text, str) else ""
    if isinstance(event, dict) and event.get("kind") == "text_delta":
        text = event.get("text", "")
        return text if isinstance(text, str) else ""
    return ""


def _artifact_event_payload(event: Any) -> dict[str, Any] | None:
    if isinstance(event, ArtifactEvent):
        return artifact_payload(event)
    if isinstance(event, dict) and event.get("kind") == "artifact":
        return artifact_payload(event)
    if getattr(event, "kind", None) == "artifact":
        return artifact_payload(event)
    return None


def _router_decision_payload(event: RouterDecisionEvent) -> dict[str, Any]:
    return {
        "tier": event.tier,
        "tier_index": event.tier_index,
        "model": event.model,
        "baseline_model": event.baseline_model,
        "source": event.source,
        "confidence": event.confidence,
        "probs": list(event.probs),
        "savings_pct": event.savings_pct,
        "fallback": event.fallback,
        "thinking_mode": event.thinking_mode,
        "prompt_policy": event.prompt_policy,
        "routing_applied": event.routing_applied,
        "rollout_phase": event.rollout_phase,
    }


def _tool_use_start_payload(event: ToolUseStartEvent) -> dict[str, Any]:
    return {
        "tool_use_id": event.tool_use_id,
        "tool_name": event.tool_name,
        "name": event.tool_name,
        "synthetic_from_text": event.synthetic_from_text,
    }


def _tool_result_payload(event: ToolResultEvent) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tool_use_id": event.tool_use_id,
        "tool_name": event.tool_name,
        "name": event.tool_name,
        "result": event.result,
        "is_error": event.is_error,
    }
    if event.arguments is not None:
        payload["arguments"] = event.arguments
    if event.execution_status is not None:
        payload["execution_status"] = normalize_execution_status(event.execution_status)
    return payload


async def _read_transcript_rows(session_manager: Any, session_key: str) -> list[Any]:
    read_transcript = getattr(session_manager, "read_transcript", None)
    if not callable(read_transcript):
        return []
    try:
        rows = await read_transcript(session_key)
    except Exception:
        log.warning("channel_dispatch.read_transcript_failed", session_key=session_key)
        return []
    return list(rows or [])


async def _transcript_watermark(session_manager: Any, session_key: str) -> int:
    return len(await _read_transcript_rows(session_manager, session_key))


def _dump_attachment(attachment: Any) -> dict[str, Any] | None:
    if isinstance(attachment, dict):
        return dict(attachment)
    model_dump = getattr(attachment, "model_dump", None)
    if callable(model_dump):
        # Keep Pydantic's Python-mode default so bytes remain bytes for shared ingest.
        dumped = model_dump()
        return dict(dumped) if isinstance(dumped, dict) else None
    return None


async def _materialize_channel_attachments(channel: Any, attachments: list[Any]) -> list[Any]:
    resolver = getattr(channel, "resolve_inbound_attachment", None)
    if not callable(resolver):
        return list(attachments or [])

    materialized: list[Any] = []
    for attachment in attachments or []:
        try:
            resolved = resolver(attachment)
            if inspect.isawaitable(resolved):
                resolved = await resolved
            materialized.append(resolved if resolved is not None else attachment)
        except Exception as exc:  # noqa: BLE001 - failure degrades via shared ingest marker
            item = _dump_attachment(attachment) or {"name": "attachment"}
            item["_ingest_error"] = str(exc)
            materialized.append(item)
    return materialized


async def _ingest_channel_message_attachments(
    *,
    channel: Any,
    msg: IncomingMessage,
    config: Any = None,
    route_envelope: Any = None,
) -> AttachmentIngestResult:
    materialized = await _materialize_channel_attachments(
        channel,
        list(getattr(msg, "attachments", []) or []),
    )

    # Check if voice transcription is enabled on this channel & globally
    transcribe_voice = False
    if hasattr(channel, "config"):
        transcribe_voice = getattr(channel.config, "transcribe_voice", False)

    audio_enabled = False
    if config is not None and getattr(config, "audio", None) is not None:
        audio_enabled = getattr(config.audio, "enabled", False)

    if audio_enabled and transcribe_voice:
        non_audio_materialized = []
        successfully_transcribed_file_ids = set()
        for att in materialized:
            is_audio = False
            # Resolve fields check if att is dict (from failure) or Attachment object
            metadata = getattr(att, "metadata", None) or (
                att.get("metadata", {}) if isinstance(att, dict) else {}
            )
            media_kind = metadata.get("telegram_media_kind")
            mime_type = getattr(att, "mime_type", None) or (
                att.get("mime_type") if isinstance(att, dict) else None
            )

            if media_kind in ("voice", "audio", "video_note"):
                is_audio = True

            if is_audio:
                name = getattr(att, "name", None) or (
                    att.get("name") if isinstance(att, dict) else "audio"
                )
                data = getattr(att, "data", None) or (
                    att.get("data") if isinstance(att, dict) else None
                )

                # Check if there was an ingest/materialization error
                ingest_error = att.get("_ingest_error") if isinstance(att, dict) else None
                if ingest_error:
                    error_msg = (
                        ingest_error
                        if "exceeds" in ingest_error
                        else (
                            "Voice message could not be transcribed "
                            f"(download failed: {ingest_error})."
                        )
                    )
                    if route_envelope is not None:
                        try:
                            await channel.send(
                                _route_envelope_reply_message(error_msg, route_envelope)
                            )
                        except Exception:
                            log.exception("channel.transcribe_reply_failed")
                    non_audio_materialized.append(att)
                    continue

                if not data:
                    non_audio_materialized.append(att)
                    continue

                # Check duration limit
                duration = metadata.get("duration")
                max_duration = getattr(channel.config, "max_voice_duration_s", 120)
                if duration is not None and duration > max_duration:
                    error_msg = (
                        f"Audio clip exceeds the maximum duration of {max_duration} "
                        "seconds and could not be transcribed."
                    )
                    if route_envelope is not None:
                        try:
                            await channel.send(
                                _route_envelope_reply_message(error_msg, route_envelope)
                            )
                        except Exception:
                            log.exception("channel.transcribe_reply_failed")
                    non_audio_materialized.append(att)
                    continue

                # Check size limit
                max_size_bytes = MAX_TRANSCRIPTION_BYTES
                if len(data) > max_size_bytes:
                    error_msg = (
                        "Audio clip exceeds the maximum size of 30 MB and could not be transcribed."
                    )
                    if route_envelope is not None:
                        try:
                            await channel.send(
                                _route_envelope_reply_message(error_msg, route_envelope)
                            )
                        except Exception:
                            log.exception("channel.transcribe_reply_failed")
                    non_audio_materialized.append(att)
                    continue

                # Call STT
                from agentos.gateway.audio_transcription import transcribe_audio_bytes

                try:
                    stt_result = await transcribe_audio_bytes(
                        config=config,
                        payload=data,
                        filename=str(name),
                        mime_type=mime_type or "audio/ogg",
                    )
                    transcript = stt_result.text

                    # Update msg.content
                    media_placeholder = f"[{media_kind or 'voice'}]"
                    if media_placeholder in msg.content:
                        msg.content = msg.content.replace(media_placeholder, transcript, 1)
                    else:
                        if msg.content:
                            msg.content = f"{msg.content}\n\n{transcript}"
                        else:
                            msg.content = transcript

                    # Set metadata
                    msg.metadata["transcribed_from"] = media_kind or "voice"
                    # A transcript is not typed text: on the message and on the
                    # route already built from it (Auto mode's judge reads the route).
                    _mark_not_typed(msg, route_envelope)
                    if duration is not None:
                        msg.metadata["duration"] = duration
                    file_id = metadata.get("telegram_file_id")
                    if file_id:
                        msg.metadata["telegram_file_id"] = file_id
                        successfully_transcribed_file_ids.add(file_id)
                    if stt_result.language_code:
                        msg.metadata["language_code"] = stt_result.language_code

                except Exception as exc:
                    log.warning("channel.transcribe_audio_failed", error=str(exc))
                    error_msg = "Voice message could not be transcribed (provider error)."
                    if route_envelope is not None:
                        try:
                            await channel.send(
                                _route_envelope_reply_message(error_msg, route_envelope)
                            )
                        except Exception:
                            log.exception("channel.transcribe_reply_failed")
                    non_audio_materialized.append(att)
            else:
                non_audio_materialized.append(att)

        if successfully_transcribed_file_ids:
            materialized = non_audio_materialized
            # Clean up matching attachments from msg.attachments
            msg.attachments = [
                att
                for att in msg.attachments
                if getattr(att, "metadata", {}).get("telegram_file_id")
                not in successfully_transcribed_file_ids
            ]

    result = await ingest_attachments(
        msg.content,
        materialized,
        failure_mode="mark",
        mark_bytes_as_staged=True,
    )
    for failure in result.failures:
        log.warning(
            "channel.attachment_ingest_failed",
            channel=getattr(channel, "channel_id", None) or type(channel).__name__,
            attachment_index=failure.index,
            attachment_name=failure.name,
            reason=failure.reason,
            detail=failure.detail,
        )
    return result


async def _append_channel_user_message(
    *,
    session_manager: Any,
    session_key: str,
    text: str,
    attachments: list[dict[str, Any]],
    config: Any,
) -> tuple[Any, str]:
    if attachments:
        from agentos.gateway.transcripts import build_transcript_attachment_envelope

        stamped_text = text
        if hasattr(session_manager, "stamp_user_text"):
            stamped = session_manager.stamp_user_text(text)
            if isinstance(stamped, str):
                stamped_text = stamped

        attachments_cfg = getattr(config, "attachments", None)
        persist_enabled = bool(getattr(attachments_cfg, "persist_transcripts", True))
        media_root = media_root_from_config(config)
        disk_budget = getattr(attachments_cfg, "transcript_disk_budget_bytes", None)
        session_id = session_key.split(":")[-1] or session_key
        envelope, _writes = build_transcript_attachment_envelope(
            text=stamped_text,
            attachments=attachments,
            session_id=session_id,
            media_root=media_root,
            persist_enabled=persist_enabled,
            disk_budget_bytes=disk_budget if isinstance(disk_budget, int) else None,
        )
        persisted = await session_manager.append_message(session_key, role="user", content=envelope)
        return persisted, stamped_text

    persisted = await session_manager.append_message(session_key, role="user", content=text)
    if persisted is not None and isinstance(persisted.content, str):
        return persisted, persisted.content
    return persisted, text


async def _latest_assistant_text_after(
    session_manager: Any,
    session_key: str,
    start_index: int,
) -> str:
    rows = await _read_transcript_rows(session_manager, session_key)
    for row in reversed(rows[start_index:]):
        role = row.get("role") if isinstance(row, dict) else getattr(row, "role", None)
        content = row.get("content") if isinstance(row, dict) else getattr(row, "content", None)
        if role == "assistant" and isinstance(content, str) and content:
            return content
    return ""


def _status_value(value: Any) -> Any:
    return getattr(value, "value", value)


def _build_runtime_reply_message(
    channel: Any,
    content: str,
    inbound: IncomingMessage,
    route_envelope: Any,
) -> OutgoingMessage:
    builder = getattr(channel, "build_reply_message", None)
    if callable(builder):
        reply = builder(content, inbound)
        if isinstance(reply, OutgoingMessage):
            return _sanitize_outgoing_message(reply)

    target = getattr(route_envelope, "reply_target", None)
    if target is not None and getattr(target, "kind", None) == "channel":
        channel_name = getattr(target, "channel_name", None)
        channel_id = getattr(target, "to", None)
        thread_id = getattr(target, "thread_id", None)
        if channel_name == "slack":
            metadata = {"channel": channel_id} if channel_id else {}
            if thread_id:
                return _sanitize_outgoing_message(
                    OutgoingMessage(content=content, reply_to=thread_id, metadata=metadata)
                )
            if channel_id:
                return _sanitize_outgoing_message(
                    OutgoingMessage(
                        content=content,
                        reply_to=None,
                        metadata={**metadata, "thread_ts": None},
                    )
                )
        return _sanitize_outgoing_message(
            OutgoingMessage(content=content, reply_to=thread_id or channel_id)
        )

    return _build_reply_message(channel, content, inbound)


async def _deliver_runtime_channel_reply(
    *,
    channel: Any,
    task_runtime: Any,
    session_manager: Any,
    session_key: str,
    task_id: str,
    route_envelope: Any,
    inbound: IncomingMessage,
    transcript_watermark: int,
    config: Any = None,
    stream_relay: _RuntimeChannelStreamRelay | None = None,
    approval_prompts: _RuntimeApprovalPrompts | None = None,
) -> None:
    """Await a task_runtime result, send the channel reply, then any approval prompts.

    The prompts (:class:`_RuntimeApprovalPrompts`) go out even when sending the reply
    failed: the approval is waiting either way.
    """
    try:
        await _send_runtime_channel_reply(
            channel=channel,
            task_runtime=task_runtime,
            session_manager=session_manager,
            session_key=session_key,
            task_id=task_id,
            route_envelope=route_envelope,
            inbound=inbound,
            transcript_watermark=transcript_watermark,
            config=config,
            stream_relay=stream_relay,
        )
    except Exception:
        if approval_prompts is not None:
            await approval_prompts.deliver()
        raise
    if approval_prompts is not None:
        await approval_prompts.deliver()


async def _send_runtime_channel_reply(
    *,
    channel: Any,
    task_runtime: Any,
    session_manager: Any,
    session_key: str,
    task_id: str,
    route_envelope: Any,
    inbound: IncomingMessage,
    transcript_watermark: int,
    config: Any = None,
    stream_relay: _RuntimeChannelStreamRelay | None = None,
) -> None:
    """Await a task_runtime result and send the channel reply.

    ``stream_relay.close()`` is always called in the ``finally`` block so that
    the streaming task is properly terminated even when this coroutine is
    cancelled or raises an unexpected exception (pitfall d).
    """
    wait = getattr(task_runtime, "wait", None)
    if not callable(wait):
        raise RuntimeError("task runtime does not support wait()")

    record = None
    wait_exc: Exception | None = None
    try:
        record = await wait(task_id)
    except Exception as exc:
        wait_exc = exc
        log.warning("channel_dispatch.runtime_wait_failed", session_key=session_key, exc_info=True)
    finally:
        if stream_relay is not None:
            await stream_relay.close()

    if wait_exc is not None:
        await channel.send(
            _build_runtime_reply_message(
                channel,
                build_terminal_reply(_terminal_payload_from_exception(wait_exc)),
                inbound,
                route_envelope,
            )
        )
        return

    status = _status_value(getattr(record, "status", None))
    if status == "succeeded":
        if (
            stream_relay is not None
            and stream_relay.text_emitted
            and stream_relay.stream_error is None
        ):
            return
        content = await _latest_assistant_text_after(
            session_manager,
            session_key,
            transcript_watermark,
        )
    elif status == "cancelled" and _stop_already_answered(record):
        # /abort or /reset stopped this turn and its reply already said so;
        # do not send the cancelled line next to it.
        return
    else:
        content = build_terminal_reply(record)
        if (
            stream_relay is not None
            and stream_relay.text_emitted
            and stream_relay.stream_error is None
        ):
            content = _terminal_reply_suffix(content)

    if content:
        content, artifacts = _split_assistant_artifact_content(content)
        content = _strip_artifact_markers_from_channel_text(content)
        # Strip inline references for every artifact named in this text, not
        # just the ones still pending delivery below -- one already delivered
        # natively by the stream relay is just as stale a reference as one
        # about to be delivered here, and dropping it from `artifacts` first
        # left its "![name](name)" markdown sitting in the fallback text.
        content = _strip_delivered_artifact_image_references(content, artifacts)
        if stream_relay is not None and stream_relay.delivered_artifact_keys:
            artifacts = [
                artifact
                for artifact in artifacts
                if _artifact_delivery_key(artifact) not in stream_relay.delivered_artifact_keys
            ]
        if _can_deliver_channel_files(channel):
            if content:
                await channel.send(
                    _build_runtime_reply_message(
                        channel,
                        content,
                        inbound,
                        route_envelope,
                    )
                )
            undelivered = await _deliver_artifacts_as_channel_files(
                channel,
                inbound,
                artifacts,
                config,
            )
            fallback_lines = _artifact_fallback_lines(undelivered)
            if fallback_lines:
                await channel.send(
                    _build_runtime_reply_message(
                        channel,
                        "\n".join(fallback_lines),
                        inbound,
                        route_envelope,
                    )
                )
        else:
            fallback_lines = _artifact_fallback_lines(artifacts)
            if fallback_lines:
                content = "\n\n".join(part for part in (content, "\n".join(fallback_lines)) if part)
            if content:
                await channel.send(
                    _build_runtime_reply_message(
                        channel,
                        content,
                        inbound,
                        route_envelope,
                    )
                )


def _split_assistant_artifact_content(content: str) -> tuple[str, list[dict[str, Any]]]:
    try:
        parsed = json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return content, []
    if not isinstance(parsed, dict):
        return content, []
    text = parsed.get("text")
    artifacts_raw = parsed.get("artifacts")
    if not isinstance(text, str) or not isinstance(artifacts_raw, list):
        return content, []
    artifacts: list[dict[str, Any]] = []
    for artifact in artifacts_raw:
        try:
            payload = artifact_payload(artifact)
        except Exception:
            continue
        if payload:
            artifacts.append(payload)
    return text, artifacts


async def _run_turn_batch_path(
    channel: Any,
    turn_runner: Any,
    msg: IncomingMessage,
    session_key: str,
    tool_ctx: Any,
    event_bridge: EventBridge | None,
    semantic_message: str | None,
    config: Any,
    attachments: list[dict[str, Any]] | None = None,
) -> None:
    """Batch mode: accumulate all text, send once at the end."""
    text_parts: list[str] = []
    artifacts: list[dict[str, Any]] = []
    error_occurred = False

    run_kwargs: dict[str, Any] = {
        "tool_context": tool_ctx,
        "agent_id": tool_ctx.agent_id,
    }
    model = resolve_agent_model(tool_ctx.agent_id, config)
    if model is not None and accepts_keyword_arg(turn_runner.run, "model"):
        run_kwargs["model"] = model
    if accepts_keyword_arg(turn_runner.run, "semantic_message"):
        run_kwargs["semantic_message"] = semantic_message
    if attachments and accepts_keyword_arg(turn_runner.run, "attachments"):
        run_kwargs["attachments"] = attachments
    try:
        stream = turn_runner.run(
            msg.content,
            session_key,
            **run_kwargs,
        )
        async for event in _wrap_channel_turn_stream(stream, config):
            if isinstance(event, TextDeltaEvent):
                text_parts.append(event.text)
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.text_delta",
                        {"text": event.text},
                    )
            elif artifact := _artifact_event_payload(event):
                artifacts.append(artifact)
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.artifact",
                        artifact,
                    )
            elif isinstance(event, RunHeartbeatEvent):
                await _emit_run_heartbeat(event_bridge, session_key, event)
            elif isinstance(event, RouterDecisionEvent):
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.router_decision",
                        _router_decision_payload(event),
                    )
            elif isinstance(event, ToolUseStartEvent):
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.tool_use_start",
                        _tool_use_start_payload(event),
                    )
            elif isinstance(event, ToolResultEvent):
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.tool_result",
                        _tool_result_payload(event),
                    )
                pending_approval = _pending_approval_payload(event.result, event.tool_name)
                if pending_approval is not None:
                    await _deliver_channel_approval_prompt(
                        channel, msg, pending_approval, session_key
                    )
                else:
                    ask_text = _ask_user_reply_text(event)
                    if ask_text:
                        text_parts.append(("\n\n" if text_parts else "") + ask_text)
            elif isinstance(event, ErrorEvent):
                log.error(
                    "channel_dispatch.agent_error",
                    session_key=session_key,
                    code=event.code,
                    message=event.message,
                )
                await channel.send(
                    _build_reply_message(
                        channel,
                        build_terminal_reply(_terminal_payload_from_error_event(event)),
                        msg,
                    )
                )
                text_parts.clear()
                error_occurred = True
                break
    except TimeoutError as exc:
        log.error("channel_dispatch.agent_stream_timeout", session_key=session_key)
        await channel.send(
            _build_reply_message(
                channel,
                build_terminal_reply(_terminal_payload_from_exception(exc)),
                msg,
            )
        )
        text_parts.clear()
        error_occurred = True

    if not error_occurred:
        content = "".join(text_parts)
        content = _strip_artifact_markers_from_channel_text(content)
        content = _strip_delivered_artifact_image_references(content, artifacts)
        if _can_deliver_channel_files(channel):
            if content:
                await channel.send(_build_reply_message(channel, content, msg))
            undelivered = await _deliver_artifacts_as_channel_files(channel, msg, artifacts, config)
            artifact_lines = _artifact_fallback_lines(undelivered)
            if artifact_lines:
                await channel.send(_build_reply_message(channel, "\n".join(artifact_lines), msg))
        else:
            artifact_lines = _artifact_fallback_lines(artifacts)
            if artifact_lines:
                content = "\n\n".join(part for part in (content, "\n".join(artifact_lines)) if part)
            if content:
                await channel.send(_build_reply_message(channel, content, msg))


async def _run_turn_streaming_path(
    channel: Any,
    turn_runner: Any,
    msg: IncomingMessage,
    session_key: str,
    tool_ctx: Any,
    event_bridge: EventBridge | None,
    semantic_message: str | None,
    config: Any,
    attachments: list[dict[str, Any]] | None = None,
    first_chunk_sent: asyncio.Event | None = None,
) -> None:
    """Streaming mode: feed text deltas through an async queue to send_streaming.

    Uses a queue + consumer task pattern so the turn runner and the
    channel streamer run concurrently.
    """
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    text_emitted = False
    stream_error: str | None = None
    stream_task_error: BaseException | None = None
    yielded_stream_chunks: list[str] = []
    stream_delivered_index = 0
    artifacts: list[dict[str, Any]] = []
    stream_sanitizer = _DirectiveTagStreamSanitizer()

    def _release_typing_preamble() -> None:
        """Stop the typing indicator: the adapter now has text to show."""
        if first_chunk_sent is not None:
            first_chunk_sent.set()

    async def _chunk_iter() -> AsyncIterator[str]:
        """Async iterator that yields text chunks from the queue."""
        nonlocal stream_delivered_index
        while True:
            chunk = await queue.get()
            if chunk is None:
                tail = stream_sanitizer.flush()
                if tail:
                    yielded_stream_chunks.append(tail)
                    _release_typing_preamble()
                    yield tail
                    stream_delivered_index = len(yielded_stream_chunks)
                _release_typing_preamble()
                return
            cleaned = stream_sanitizer.clean(chunk)
            if cleaned:
                yielded_stream_chunks.append(cleaned)
                _release_typing_preamble()
                yield cleaned
                stream_delivered_index = len(yielded_stream_chunks)

    # Start the streaming consumer as a background task
    stream_task = asyncio.create_task(
        channel.send_streaming(
            _chunk_iter(),
            **_streaming_reply_kwargs(channel, msg),
        ),
    )

    try:
        run_kwargs: dict[str, Any] = {
            "tool_context": tool_ctx,
            "agent_id": tool_ctx.agent_id,
        }
        model = resolve_agent_model(tool_ctx.agent_id, config)
        if model is not None and accepts_keyword_arg(turn_runner.run, "model"):
            run_kwargs["model"] = model
        if accepts_keyword_arg(turn_runner.run, "semantic_message"):
            run_kwargs["semantic_message"] = semantic_message
        if attachments and accepts_keyword_arg(turn_runner.run, "attachments"):
            run_kwargs["attachments"] = attachments
        stream = turn_runner.run(
            msg.content,
            session_key,
            **run_kwargs,
        )
        async for event in _wrap_channel_turn_stream(stream, config):
            if isinstance(event, TextDeltaEvent):
                cleaned = _strip_artifact_markers_from_channel_text(event.text)
                if cleaned:
                    text_emitted = True
                    await queue.put(cleaned)
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.text_delta",
                        {"text": event.text},
                    )
            elif artifact := _artifact_event_payload(event):
                artifacts.append(artifact)
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.artifact",
                        artifact,
                    )
            elif isinstance(event, RunHeartbeatEvent):
                await _emit_run_heartbeat(event_bridge, session_key, event)
            elif isinstance(event, RouterDecisionEvent):
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.router_decision",
                        _router_decision_payload(event),
                    )
            elif isinstance(event, ToolUseStartEvent):
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.tool_use_start",
                        _tool_use_start_payload(event),
                    )
            elif isinstance(event, ToolResultEvent):
                if event_bridge is not None:
                    await event_bridge.emit(
                        session_key,
                        "session.event.tool_result",
                        _tool_result_payload(event),
                    )
                pending_approval = _pending_approval_payload(event.result, event.tool_name)
                if pending_approval is not None:
                    await _deliver_channel_approval_prompt(
                        channel, msg, pending_approval, session_key
                    )
                else:
                    ask_text = _ask_user_reply_text(event)
                    if ask_text:
                        prefix = "\n\n" if text_emitted else ""
                        text_emitted = True
                        await queue.put(f"{prefix}{ask_text}")
            elif isinstance(event, ErrorEvent):
                log.error(
                    "channel_dispatch.agent_error",
                    session_key=session_key,
                    code=event.code,
                    message=event.message,
                )
                stream_error = build_terminal_reply(_terminal_payload_from_error_event(event))
                break
    except TimeoutError as exc:
        log.error("channel_dispatch.agent_stream_timeout", session_key=session_key)
        stream_error = build_terminal_reply(_terminal_payload_from_exception(exc))
    finally:
        # Signal end-of-stream to the consumer
        await queue.put(None)
        # Wait for the streaming task to finish
        try:
            await asyncio.wait_for(stream_task, timeout=10.0)
        except TimeoutError as exc:
            stream_task_error = exc
            log.warning(
                "channel_dispatch.direct_streaming_failed",
                channel_type=type(channel).__name__,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            stream_task.cancel()
        except Exception as exc:  # noqa: BLE001 - streaming adapter fallback below
            stream_task_error = exc
            log.warning(
                "channel_dispatch.direct_streaming_failed",
                channel_type=type(channel).__name__,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            stream_task.cancel()

    if stream_task_error is not None and text_emitted:
        queued_remainder: list[str] = []
        while True:
            try:
                item = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if isinstance(item, str):
                cleaned = stream_sanitizer.clean(item)
                if cleaned:
                    queued_remainder.append(cleaned)
        tail = stream_sanitizer.flush()
        if tail:
            queued_remainder.append(tail)
        undelivered_yielded = "".join(yielded_stream_chunks[stream_delivered_index:])
        fallback_text = undelivered_yielded + "".join(queued_remainder)
        if fallback_text:
            try:
                await channel.send(_build_reply_message(channel, fallback_text, msg))
            except Exception as exc:  # noqa: BLE001 - best-effort fallback
                log.warning(
                    "channel_dispatch.direct_streaming_batch_fallback_failed",
                    channel_type=type(channel).__name__,
                    error_type=type(exc).__name__,
                    error=str(exc),
                )

    # Error recovery
    if stream_error is not None:
        if text_emitted:
            # Mid-stream: edit the existing message to append error
            try:
                await channel.send(
                    _build_reply_message(channel, _terminal_reply_suffix(stream_error), msg),
                )
            except Exception:
                pass  # best-effort error append
        else:
            # Pre-stream: standalone error message
            await channel.send(
                _build_reply_message(channel, stream_error, msg),
            )
    elif artifacts:
        if _can_deliver_channel_files(channel):
            undelivered = await _deliver_artifacts_as_channel_files(channel, msg, artifacts, config)
        else:
            undelivered = artifacts
        fallback_lines = _artifact_fallback_lines(undelivered)
        if fallback_lines:
            await channel.send(
                _build_reply_message(channel, "\n".join(fallback_lines), msg),
            )


# ── Gap 5: Event emission ────────────────────────────────────────────────


async def _emit_events(
    event_bridge: EventBridge,
    session_key: str,
    reason: str,
) -> None:
    """Broadcast session events to WebSocket subscribers.

    Placeholder: emits ``sessions.changed`` with the given reason.
    A richer implementation will follow once the EventBridge is created.
    """
    await event_bridge.emit(
        session_key,
        "sessions.changed",
        build_sessions_changed_payload(session_key, reason),
    )
