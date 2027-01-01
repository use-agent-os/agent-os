"""RPC handlers for the sessions domain."""

from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any, cast

import structlog

from agentos import run_kinds
from agentos.compat.inspect_utils import accepts_keyword_arg
from agentos.engine.cache_break_monitor import notify_compaction
from agentos.engine.start_turn import start_turn_via_runtime
from agentos.engine.types import ArtifactEvent
from agentos.gateway import attachment_ingest as _attachment_ingest
from agentos.gateway.access import CONTROL_AND_CHANNEL, ConnectionSurface
from agentos.gateway.agent_tasks import get_agent_task_registry
from agentos.gateway.contract.events import fan_out_allowed
from agentos.gateway.idempotency import (
    get_idempotency_cache,
    idempotency_key,
    request_conflict,
    request_fingerprint,
    run_idempotent,
)
from agentos.gateway.input_normalization import (
    infer_normalized_input_from_attachments,
    materialize_generated_text_attachments,
    normalize_incoming_text,
)
from agentos.gateway.protocol import ErrorCode, ErrorDetailCode
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    RpcUnavailableError,
    get_dispatcher,
    require_params_dict,
)
from agentos.gateway.session_events import build_sessions_changed_payload
from agentos.gateway.session_read_access import (
    agent_session_create_fields,
    agent_visible_session_rows,
    agent_visible_sessions,
    authorize_session_access,
    authorize_session_send,
    may_access_session,
    refuse_changed_session,
    subscription_scope,
)
from agentos.gateway.session_services import (
    clear_session_epoch,
    get_session_epoch,
    get_session_lock,
    get_session_storage,
    set_session_epoch,
)
from agentos.gateway.session_streams import get_session_streams
from agentos.gateway.terminal_events import mark_aborted_done
from agentos.goals import get_goal_service
from agentos.paths import media_root_from_config
from agentos.session.compaction import (
    CompactionConfig,
    build_compaction_config_from_provider,
    call_compact_with_optional_config,
    effective_compaction_model,
    resolve_compaction_provider,
)
from agentos.session.compaction_lifecycle import (
    COMPACTION_CHUNK_SUMMARIZED_EVENT,
    COMPACTION_PERSISTED_EVENT,
    COMPACTION_SUMMARY_VERIFIED_EVENT,
    COMPACTION_TRIGGERED_EVENT,
    compaction_effect_payload,
    compaction_lifecycle_payload,
    compaction_result_payload,
    durable_receipt_allows_destructive_compaction,
    new_compaction_id,
)
from agentos.session.keys import (
    canonicalize_session_key,
    names_an_agent,
    normalize_agent_id,
    parse_agent_id,
)
from agentos.session.naming import normalize_session_name
from agentos.session.runtime_state import evict_session_runtime_state
from agentos.session.status_notes import status_note_of
from agentos.session.terminal_reply import build_terminal_reply, sanitize_agent_error
from agentos.session_messaging.envelope import INTER_SESSION_KIND
from agentos.session_messaging.queue_modes import (
    STEER_FALLBACK_OPERATOR_TURN,  # noqa: F401 - kept importable from here
    resolve_runtime_mode,
)
from agentos.session_messaging.queue_modes import (
    steer_fallback_reason as _steer_fallback_reason,
)
from agentos.tools.authority import BROWSER_SESSION_REQUESTER, narrow_authority
from agentos.tools.types import ClientTools, OperatorOrigin, ToolAuthority, UnlockRef

if TYPE_CHECKING:
    pass

_d = get_dispatcher()
log = structlog.get_logger(__name__)
_ELEVATED_MODES = frozenset({"on", "bypass", "full"})

#: The requester kind an unsigned turn from a browser's passkey session records
#: (``tools.authority``): not one the operator checks trust.
BROWSER_SESSION_CALLER_KIND = BROWSER_SESSION_REQUESTER
#: The ceiling an unsigned turn from a browser's passkey session runs under
#: (:func:`_unsigned_browser_session`). Every write, spend and reconfiguration
#: is a signed request from that session (``rpc.device_classes``); asking the
#: agent for one in a chat message is not a way around the signature. The
#: ceiling records a non-operator requester, so the gates that ask whether the
#: operator is speaking (``operator_caller``: scheduled jobs that run a script,
#: raise a tool policy or delegate; ``operator_root``: an owner-rooted chain of
#: subagents, schedules and coding harnesses) say no, for this turn and for
#: every turn it starts, however many hops on. It removes no tool and caps
#: elevation at Ask (``on``): reads and read-only commands run, every edit and
#: every other command asks, whatever ``[permissions] mode`` or a mode left on
#: the session says, and the answer is a signed ``exec.approval.resolve``. The
#: work the turn starts carries the same cap. A chat the browser unlocked
#: (``gateway.chat_unlock``, signed) lifts it to the owner's mode, looked up at
#: each tool call through the ceiling's ``unlock`` token
#: (:func:`rpc_turn_authority`).
BROWSER_SESSION_TURN_AUTHORITY = ToolAuthority(
    caller_kind=BROWSER_SESSION_CALLER_KIND, elevated="on", browser_origin=True
)

_ALLOWED_MEDIA_TYPES = _attachment_ingest.ALLOWED_MEDIA_TYPES
_MAX_ATTACHMENT_BYTES = _attachment_ingest.MAX_ATTACHMENT_BYTES
_MAX_STAGED_PDF_BYTES = _attachment_ingest.MAX_STAGED_PDF_BYTES
_MAX_TEXT_ATTACHMENT_BYTES = _attachment_ingest.TEXT_ATTACHMENT_BYTES
_MAX_TOTAL_ATTACHMENT_BYTES = _attachment_ingest.MAX_TOTAL_ATTACHMENT_BYTES
_MAX_ATTACHMENTS = _attachment_ingest.MAX_ATTACHMENTS


def _clean_cancel_source(value: Any, default: str) -> str:
    text = str(value or "").strip()
    if not text:
        return default
    safe = "".join(ch if ch.isalnum() or ch in {"_", "-", ".", ":"} else "_" for ch in text)
    return (safe.strip("_") or default)[:80]


def _cancel_source_from_params(params: dict | None, default: str) -> str:
    return _clean_cancel_source((params or {}).get("source"), default)


#: Cancel sources reserved for a stop typed in the chat itself (``/abort``,
#: ``/reset`` over the channel surface). ``channel_dispatch`` reads them to
#: skip the cancelled turn's own terminal line, because the command's reply
#: ("Turn aborted." / "Conversation context reset.") already told the chat.
#: A stop from another surface must never record one, or the chat hears
#: nothing at all.
_CHANNEL_ABORT_SOURCE = "channel_abort"
_CHANNEL_RESET_SOURCE = "channel_reset"


def _from_channel(ctx: RpcContext) -> bool:
    return getattr(getattr(ctx, "access", None), "surface", None) is ConnectionSurface.CHANNEL


def _abort_cancel_source(params: dict | None, ctx: RpcContext) -> str:
    if _from_channel(ctx):
        return _CHANNEL_ABORT_SOURCE
    source = _cancel_source_from_params(params, "sessions_abort")
    # Reserved above: a caller-supplied source cannot claim the chat was
    # already answered when the stop came from somewhere else.
    return "sessions_abort" if source == _CHANNEL_ABORT_SOURCE else source


def _reset_cancel_source(ctx: RpcContext) -> str:
    return _CHANNEL_RESET_SOURCE if _from_channel(ctx) else "sessions_reset"


async def _cancel_task_runtime(
    task_runtime: Any,
    *,
    session_key: str,
    source: str,
    reason: str,
) -> int:
    cancel = getattr(task_runtime, "cancel")
    kwargs: dict[str, Any] = {"session_key": session_key}
    if accepts_keyword_arg(cancel, "source"):
        kwargs["source"] = source
    if accepts_keyword_arg(cancel, "reason"):
        kwargs["reason"] = reason
    return int(await cancel(**kwargs))


async def _durable_receipt_allows_covered_destructive_compaction(
    storage: Any,
    session_key: str,
    session_id: str | None,
    entries: list[Any],
) -> bool:
    if not entries:
        return True
    from agentos.memory.checkpoint import (
        checkpoint_coverage_hash,
        checkpoint_turn_id,
    )

    list_receipts = getattr(storage, "list_memory_durable_receipts", None)
    if not callable(list_receipts):
        return False
    receipts = await list_receipts(
        session_key=session_key,
        session_id=session_id,
        scope="checkpoint",
        status="checkpoint_saved",
        coverage_turn_id=checkpoint_turn_id(entries),
        coverage_hash=checkpoint_coverage_hash(entries),
        coverage_entry_count=len(entries),
        limit=1,
    )
    return any(durable_receipt_allows_destructive_compaction(receipt) for receipt in receipts)


def _truncate_removed_entries(transcript: list[Any], max_messages: int) -> list[Any]:
    if max_messages < 0:
        return list(transcript)
    if len(transcript) <= max_messages:
        return []
    if max_messages == 0:
        return list(transcript)
    return list(transcript[:-max_messages])


def _truncate_checkpoint_scope_entries(
    transcript: list[Any],
    max_messages: int,
) -> list[Any]:
    removed_entries = _truncate_removed_entries(transcript, max_messages)
    return removed_entries or list(transcript)


_attachment_media_type = _attachment_ingest.attachment_media_type
_normalize_attachments = _attachment_ingest.normalize_attachments
_sniff_mime_from_bytes = _attachment_ingest.sniff_mime_from_bytes


def _trusted_elevated_hint(ctx: RpcContext, source_hint: dict[str, Any]) -> str | None:
    """Return an elevated hint from an admitted Control connection.

    Never from one the gateway recognizes as an agent's (token, process,
    window): ``chat.send`` with ``_source.elevated = "full"`` from an agent's
    shell would run its own next turn with the sensitive-path floor and
    approvals off -- the same self-elevation ``/api/elevated-mode`` refuses.
    """
    from agentos.gateway.agent_surface import recognized_agent

    value = source_hint.get("elevated")
    public = source_hint.get("permissionMode")
    if isinstance(public, str) and public:
        # The public name (ask | auto | bypass) wins over the elevation token.
        from agentos.permission_modes import elevation_from_public

        try:
            value = elevation_from_public(public)
        except ValueError:
            value = None
    if (
        isinstance(value, str)
        and value in _ELEVATED_MODES
        and ctx.access.admitted
        and ctx.access.surface is ConnectionSurface.CONTROL
    ):
        if ctx.access.operator_via == "device_session" and ctx.signed is None:
            # A browser's passkey session does not raise a turn above the
            # owner's configured mode by asking: that is ``sessions.patch``,
            # which it must sign for. At or below it (Ask on a gateway set to
            # Auto) the choice is its own, and bounds what an unlock of the
            # chat lifts it to; the turn is capped at Ask either way
            # (``BROWSER_SESSION_TURN_AUTHORITY``).
            from agentos.permissions import within_owner_mode

            if not within_owner_mode(value, ctx.config):
                log.warning("sessions.elevated_hint_refused", mode=value, via="device_session")
                return None
        binding = recognized_agent(ctx)
        if binding is not None:
            log.warning(
                "sessions.elevated_hint_refused",
                mode=value,
                via=binding.via,
                session_key=binding.session_key,
            )
            return None
        return value
    return None


def _recognized_agent(ctx: RpcContext) -> bool:
    """Whether the gateway recognizes this connection as an agent's (token, process,
    window; not ``unbound``)."""
    from agentos.gateway.agent_surface import recognized_agent

    return recognized_agent(ctx) is not None


def _unsigned_browser_session(ctx: RpcContext) -> bool:
    """Whether this call comes from a browser's passkey session, unsigned.

    That session alone reads and chats; everything that spends, reveals or
    reconfigures is signed (``rpc.device_classes``), so its unsigned turn is not
    the operator's own (:func:`_operator_origin`) and runs under
    :data:`BROWSER_SESSION_TURN_AUTHORITY`. A ``device`` connection (a desktop app or
    CLI that signed the handshake with its own key) is not one.
    """
    return getattr(ctx.access, "operator_via", None) == "device_session" and ctx.signed is None


def browser_session_of(ctx: RpcContext) -> tuple[str, str] | None:
    """``(device id, device session digest)`` of a browser's passkey session, or ``None``.

    What a chat unlock is keyed by, with the chat (``gateway.chat_unlock``).
    ``None`` for every other connection, and for one whose session is unknown.
    """
    access = ctx.access
    if getattr(access, "operator_via", None) != "device_session":
        return None
    device_id = getattr(access, "device_id", None)
    session = getattr(access, "device_session", None)
    if not device_id or not session:
        return None
    return str(device_id), str(session)


def _agent_api_ceiling(ctx: RpcContext) -> ToolAuthority | None:
    """The ceiling of the API turn whose shell this connection comes from, if one's."""
    from agentos.gateway.agent_surface import recognized_agent

    binding = recognized_agent(ctx)
    return binding.api_ceiling if binding is not None else None


def rpc_turn_authority(
    ctx: RpcContext, authority: ToolAuthority | None = None, *, session_key: str | None = None
) -> ToolAuthority | None:
    """The ceiling a turn this request starts, queues, continues or wakes runs under.

    Every RPC that puts a turn on a session takes its ceiling from here
    (``sessions.send`` and ``chat.send``, ``goal.command``; a test holds every
    method a browser's passkey session may call unsigned to it). For such a
    request (:func:`_unsigned_browser_session`) it is
    :data:`BROWSER_SESSION_TURN_AUTHORITY`, narrowed by *authority*: who asked is
    carried to the work the turn starts (the ceiling's ``caller_kind``), and the
    turn is not the operator's (its origin is withheld too, :func:`_operator_origin`;
    a turn the runtime sends never has one). For a connection from the shell of an
    OpenAI-compatible API turn, or of work one started, it is that turn's own ceiling
    (``AgentBinding.api_ceiling``): the turn reaches what the API turn did, no more.
    Any other request: *authority* as given.

    With *session_key*, the chat a browser's own turn runs in, the ceiling also
    carries the token of that browser session in that chat
    (``ToolAuthority.unlock``): the same for every such turn, unlocked or not. A
    goal is not given one: it is stored, and runs locked.
    """
    api_ceiling = _agent_api_ceiling(ctx)
    if api_ceiling is not None:
        return narrow_authority(api_ceiling, authority)
    if not _unsigned_browser_session(ctx):
        return authority
    ceiling = BROWSER_SESSION_TURN_AUTHORITY
    browser = browser_session_of(ctx)
    if browser is not None and session_key:
        from agentos.gateway.chat_unlock import get_chat_unlocks

        token = get_chat_unlocks().token_for(*browser, session_key)
        ceiling = replace(ceiling, unlock=token, unlock_elevated="full")
    return narrow_authority(ceiling, authority)


def _operator_origin(ctx: RpcContext, source_hint: dict[str, Any]) -> OperatorOrigin | None:
    """The proved operator behind this ``sessions.send``, or ``None``.

    Only an admitted Control connection with no agent binding that the gateway saw
    prove the operator (``AccessContext.operator_via``) is the operator's own. Any
    agent binding, ``unbound`` included, and any connection that proved nothing is not,
    whatever ``_source`` claims. Nor is a browser's passkey session sending
    unsigned (:func:`_unsigned_browser_session`): its proof at connect is enough to
    chat, not to stand for the operator; a signed send is the operator's.
    """
    from agentos.gateway.agent_surface import agent_binding

    access = ctx.access
    via = getattr(access, "operator_via", None)
    if (
        not access.admitted
        or access.surface is not ConnectionSurface.CONTROL
        or agent_binding(ctx) is not None
        or not via
        or _unsigned_browser_session(ctx)
    ):
        return None
    if via == "desktop":
        surface = "desktop"
    elif source_hint.get("caller_kind") == "cli" or source_hint.get("channel_kind") == "cli":
        surface = "cli"
    else:
        surface = "console"
    return OperatorOrigin(surface=surface, via=str(via))


def _normalize_session_send_source_hint(params: dict[str, Any]) -> dict[str, Any]:
    raw_hint = params.get("_source")
    source_hint = dict(raw_hint) if isinstance(raw_hint, dict) else {}
    caller_kind = (
        str(source_hint.get("caller_kind") or source_hint.get("callerKind") or "").strip().lower()
    )
    channel_kind = (
        str(source_hint.get("channel_kind") or source_hint.get("channelKind") or "").strip().lower()
    )
    if caller_kind:
        source_hint.setdefault("caller_kind", caller_kind)
    if channel_kind:
        source_hint.setdefault("channel_kind", channel_kind)
    if caller_kind == "cli" or channel_kind == "cli":
        return source_hint
    source_hint.setdefault("caller_kind", "web")
    source_hint.setdefault("channel_kind", "web")
    return source_hint


_STREAM_IDLE_TIMEOUT_CODE = "stream_idle_timeout"
_STREAM_IDLE_TIMEOUT_MESSAGE = "Session event stream idle before terminal event"
_RESET_RUNTIME_SETTLE_SECONDS = 0.25
_RESET_RUNTIME_CANCEL_DRAIN_SECONDS = 2.0
_ACTIVE_TASK_STATUSES = frozenset({"queued", "running"})


def _task_status_value(status: Any) -> str:
    return str(getattr(status, "value", status) or "")


async def _drain_task_runtime_for_reset(
    task_runtime: Any, session_key: str, *, source: str = "sessions_reset"
) -> None:
    """Cancel live runtime work without racing a just-finished turn.

    The task runtime emits ``session.event.done`` from inside the turn handler,
    then marks the runtime task terminal immediately after the handler returns.
    A client that calls reset on the done event can arrive during that narrow
    post-done/pre-terminal window. Give running tasks a short chance to settle
    before issuing cancellation so reset does not append a false
    ``[interrupted]`` marker into the transcript being flushed.
    """
    await _drain_task_runtime_for_session(
        task_runtime,
        session_key,
        source=source,
        reason="session_reset",
        op="reset",
    )


async def _end_session_team(
    task_runtime: Any,
    session_manager: Any,
    session_key: str,
    *,
    source: str,
    reason: str,
    op: str,
) -> None:
    """Stop what still works for a session that is reset or deleted.

    After its own runs were drained: its subagents (and theirs) are stopped
    like under ``sessions.abort``, so no result of theirs arrives in the
    fresh conversation or for a session that is gone, and a subagent that
    waited for its children is reported to its parent once
    (:func:`agentos.gateway.run_abort.end_session_team`). Best effort, like
    the drain.
    """
    if not hasattr(task_runtime, "terminal_publications"):
        return  # a runtime without run trees to stop (a test double)
    from agentos.gateway.run_abort import end_session_team

    try:
        outcome = await end_session_team(
            task_runtime, session_manager, session_key, source=source, reason=reason
        )
    except Exception:
        log.warning(f"sessions.{op}.team_stop_failed", session_key=session_key, exc_info=True)
        return
    if outcome.still_running:
        log.warning(
            f"sessions.{op}.team_still_running",
            session_key=session_key,
            still_running=outcome.still_running,
        )


async def _drain_task_runtime_for_session(
    task_runtime: Any,
    session_key: str,
    *,
    source: str,
    reason: str,
    op: str,
) -> None:
    """Settle, cancel, and drain the runtime tasks of one session.

    Shared by reset and delete: both need the session to stop producing work
    before they touch its rows. ``op`` only names the log events so the two
    callers stay distinguishable in the gateway log.
    """
    has_runtime_listing = hasattr(task_runtime, "list") and hasattr(task_runtime, "wait")

    if has_runtime_listing:
        try:
            rows = await task_runtime.list(session_key=session_key)
            for row in rows:
                if _task_status_value(getattr(row, "status", None)) != "running":
                    continue
                try:
                    await asyncio.wait_for(
                        task_runtime.wait(row.task_id),
                        timeout=_RESET_RUNTIME_SETTLE_SECONDS,
                    )
                except TimeoutError:
                    pass
        except Exception:
            log.warning(f"sessions.{op}.task_runtime_settle_failed", session_key=session_key)

    await _cancel_task_runtime(
        task_runtime,
        session_key=session_key,
        source=source,
        reason=reason,
    )

    if not has_runtime_listing:
        return

    try:
        rows = await task_runtime.list(session_key=session_key)
        undrained = 0
        for row in rows:
            if _task_status_value(getattr(row, "status", None)) not in _ACTIVE_TASK_STATUSES:
                continue
            try:
                await asyncio.wait_for(
                    task_runtime.wait(row.task_id),
                    timeout=_RESET_RUNTIME_CANCEL_DRAIN_SECONDS,
                )
            except TimeoutError:
                undrained += 1
        if undrained:
            log.warning(
                f"sessions.{op}.task_runtime_drain_timeout",
                session_key=session_key,
                undrained_count=undrained,
            )
    except Exception:
        log.warning(f"sessions.{op}.task_runtime_drain_failed", session_key=session_key)


def _optional_positive_timeout(config: Any, attr: str, default: float) -> float | None:
    raw = getattr(config, attr, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = default
    return value if value > 0 else None


def _optional_stream_seq(params: dict | None) -> int | None:
    if not isinstance(params, dict):
        return None
    raw = params.get("since_stream_seq", params.get("sinceStreamSeq"))
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return max(0, value)


def _buffer_session_event(
    session_key: str,
    event_name: str,
    payload: dict[str, Any] | None,
) -> dict[str, Any]:
    return get_session_streams().record_if_replayable(session_key, event_name, payload)


async def _resolve_attachments(
    validated: list[dict[str, Any]],
    store: Any | None = None,
    *,
    material_root: Any | None = None,
    session_id: str | None = None,
    disk_budget_bytes: int | None = None,
) -> list[dict[str, Any]]:
    resolved, _consumed = await _attachment_ingest.resolve_attachments(
        validated,
        store=store,
        material_root=material_root,
        session_id=session_id,
        disk_budget_bytes=disk_budget_bytes,
    )
    return resolved


def _validate_attachments(raw_attachments: Any) -> list[dict[str, Any]]:
    validated, _failures = _attachment_ingest.validate_attachments(
        raw_attachments,
        logger=log,
    )
    return validated


def _coerce_optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off", ""}:
            return False
    return bool(value)


def _first_dict_value(*values: Any) -> dict[str, Any] | None:
    for value in values:
        if isinstance(value, dict):
            return dict(value)
    return None


def _normalize_memory_capture_controls(params: dict[str, Any]) -> dict[str, Any]:
    """Normalize RPC/chat memory-capture controls onto snake_case fields."""

    source_hint = params.get("_source")
    if not isinstance(source_hint, dict):
        source_hint = {}

    no_memory_capture = _coerce_optional_bool(
        params.get("no_memory_capture", params.get("noMemoryCapture"))
    )
    if no_memory_capture is None:
        no_memory_capture = _coerce_optional_bool(
            source_hint.get("no_memory_capture", source_hint.get("noMemoryCapture"))
        )

    input_provenance = _first_dict_value(
        params.get("input_provenance"),
        params.get("inputProvenance"),
        source_hint.get("input_provenance"),
        source_hint.get("inputProvenance"),
    )
    provenance_kind = (
        params.get("input_provenance_kind")
        or params.get("inputProvenanceKind")
        or params.get("provenance_kind")
        or source_hint.get("input_provenance_kind")
        or source_hint.get("inputProvenanceKind")
        or source_hint.get("provenance_kind")
    )
    if input_provenance is None and provenance_kind:
        input_provenance = {"kind": str(provenance_kind)}
    elif input_provenance is not None and "kind" not in input_provenance and provenance_kind:
        input_provenance["kind"] = str(provenance_kind)
    if input_provenance is not None:
        # Only the sending service says a message is another session's: a
        # client that could would pose as any session, and its text would be
        # shown and weighed as that session's.
        if str(input_provenance.get("kind") or "").strip().lower() == INTER_SESSION_KIND:
            raise ValueError("input provenance kind 'inter_session' cannot be set by a client")
        # ...and none of its provenance is a versioned envelope.
        input_provenance.pop("v", None)

    run_kind = params.get("run_kind", params.get("runKind"))
    if run_kind is None:
        run_kind = source_hint.get("run_kind", source_hint.get("runKind"))

    return {
        "no_memory_capture": bool(no_memory_capture),
        "input_provenance": input_provenance,
        "run_kind": str(run_kind) if run_kind is not None and str(run_kind) else None,
    }


def _require_key(params: dict | None) -> str:
    if not isinstance(params, dict) or "key" not in params:
        raise ValueError("params.key is required")
    key = params["key"]
    if not isinstance(key, str):
        raise ValueError("params.key must be a string")
    return canonicalize_session_key(key)


_MAX_MESSAGES_ERROR = "params.maxMessages must be a non-negative integer"


def _require_max_messages(params: dict | None, default: int = 20) -> int:
    """Validate ``maxMessages`` before anything destructive can run.

    ``bool`` is a subclass of ``int``, so an unguarded read let ``false``
    through as ``0`` — wiping the entire transcript and still answering
    ``ok: true`` — and ``true`` through as "keep only the newest message".
    A non-numeric value instead reached the session manager's own
    ``max_messages < 0`` check and raised ``TypeError``, which the dispatcher's
    catch-all turned into a raw INTERNAL_ERROR carrying the Python error string.

    ``0`` stays valid: it is the intentional wipe, already gated by the
    checkpoint/force safety check in the handler.
    """

    value = (params or {}).get("maxMessages", default)
    if isinstance(value, bool):
        raise ValueError(_MAX_MESSAGES_ERROR)
    if not isinstance(value, int):
        raise ValueError(_MAX_MESSAGES_ERROR)
    if value < 0:
        raise ValueError(_MAX_MESSAGES_ERROR)
    return value


def _effective_agent_id_for_session(session: Any | None, session_key: str) -> str:
    """Prefer the explicit agent encoded in modern session keys.

    Older WebChat paths could accidentally persist ``agent_id='main'`` for a
    key such as ``agent:ops:webchat:...``.  Routing, workspace selection, and
    memory lookup must follow the canonical session key in that case.
    """

    parsed = parse_agent_id(session_key)
    stored = normalize_agent_id(getattr(session, "agent_id", None) or "main")
    if parsed != "main":
        return parsed
    return stored


def _context_window_tokens(params: dict | None, ctx: RpcContext) -> int:
    raw: Any = None
    if isinstance(params, dict):
        raw = params.get("contextWindowTokens", params.get("context_window_tokens"))
    if raw is None:
        raw = getattr(ctx.config, "context_budget_tokens", 100_000)
    if isinstance(raw, bool):
        raise ValueError("contextWindowTokens must be a positive integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("contextWindowTokens must be a positive integer") from exc
    if value <= 0:
        raise ValueError("contextWindowTokens must be a positive integer")
    return value


def _enum_value(value: Any) -> Any:
    return getattr(value, "value", value)


def _model_value(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _agent_registry_model(ctx: RpcContext, agent_id: str) -> str | None:
    registry = getattr(ctx, "agent_registry", None)
    getter = getattr(registry, "get_agent_model", None)
    if not callable(getter):
        return None
    try:
        return _model_value(getter(agent_id))
    except Exception:  # noqa: BLE001 - registry lookup must not break legacy sessions
        log.warning("sessions.agent_model_lookup_failed", agent_id=agent_id)
        return None


async def _agent_registry_has(ctx: RpcContext, agent_id: str) -> bool:
    """Return True iff *agent_id* exists in the registry (built-in main always True).

    Returns ``True`` when no registry is wired so legacy code paths that ran
    without an agent registry continue to work — the validation only kicks in
    when a registry is available to consult.
    """
    if normalize_agent_id(agent_id) == "main":
        return True
    registry = getattr(ctx, "agent_registry", None)
    lister = getattr(registry, "list_agents", None)
    if not callable(lister):
        return True
    try:
        agents = await lister(include_builtin=True)
    except Exception:  # noqa: BLE001 - never block session create on registry hiccups
        log.warning("sessions.agent_registry_list_failed", agent_id=agent_id)
        return True
    target = normalize_agent_id(agent_id)
    for entry in agents:
        if normalize_agent_id(str(entry.get("id", ""))) == target:
            return True
    return False


def _session_turn_model(ctx: RpcContext, session: Any | None, agent_id: str) -> str | None:
    return _model_value(getattr(session, "model", None)) or _agent_registry_model(ctx, agent_id)


def _task_summary(row: Any) -> dict[str, Any]:
    summary = {
        "task_id": getattr(row, "task_id", None),
        "status": _enum_value(getattr(row, "status", None)),
        "queue_mode": _enum_value(getattr(row, "queue_mode", None)),
        "run_kind": getattr(row, "run_kind", None),
        "source_kind": getattr(row, "source_kind", None),
        "created_at": getattr(row, "created_at", None),
        "started_at": getattr(row, "started_at", None),
    }
    finished_at = getattr(row, "finished_at", None)
    if finished_at is not None:
        summary["finished_at"] = finished_at
    terminal_reason = getattr(row, "terminal_reason", None)
    if terminal_reason is not None:
        summary["terminal_reason"] = terminal_reason
    if summary.get("status") in {"failed", "timeout", "abandoned", "cancelled", "blocked"}:
        summary["terminal_message"] = build_terminal_reply(
            {
                "status": summary.get("status"),
                "terminal_reason": terminal_reason,
                "error_class": getattr(row, "error_class", None),
                "error_message": getattr(row, "error_message", None),
            }
        )
    return summary


def _normalize_terminal_event_payload(event_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    if event_name != "session.event.error":
        return payload

    message = payload.get("message")
    error_message = payload.get("error_message")
    raw_message = error_message if isinstance(error_message, str) and error_message else message
    raw_text = raw_message if isinstance(raw_message, str) and raw_message else "Agent error"
    code = payload.get("code")
    code_text = str(code or "").lower()
    is_timeout = "timeout" in code_text or "stream idle" in raw_text.lower()
    terminal_payload = {
        "status": "timeout" if is_timeout else "failed",
        "terminal_reason": payload.get("terminal_reason") or ("timeout" if is_timeout else "error"),
        "error_class": code,
        "error_message": raw_text,
        **payload,
    }
    _, safe_error_message = sanitize_agent_error(
        terminal_payload,
        fallback_error_class=str(code) if code else None,
        fallback_error_message=raw_text,
    )
    terminal_message = build_terminal_reply(terminal_payload)
    return {
        **payload,
        "message": terminal_message,
        "terminal_message": terminal_message,
        "terminal_reason": terminal_payload["terminal_reason"],
        "error_message": safe_error_message,
    }


def _sorted_task_rows(rows: list[Any]) -> list[Any]:
    return sorted(rows, key=lambda row: getattr(row, "created_at", 0) or 0, reverse=True)


def _active_task_summary(rows: list[Any]) -> dict[str, Any] | None:
    active = [
        row for row in rows if _enum_value(getattr(row, "status", None)) in {"queued", "running"}
    ]
    if not active:
        return None
    running = [row for row in active if _enum_value(getattr(row, "status", None)) == "running"]
    if running:
        return _task_summary(_sorted_task_rows(running)[0])
    return _task_summary(_sorted_task_rows(active)[0])


def _last_task_summary(rows: list[Any]) -> dict[str, Any] | None:
    if not rows:
        return None
    return _task_summary(_sorted_task_rows(rows)[0])


def _task_run_status(active_task: dict[str, Any] | None, last_task: dict[str, Any] | None) -> str:
    if active_task is not None:
        status = active_task.get("status")
        return str(status or "running")
    if last_task is None:
        return "idle"
    status = str(last_task.get("status") or "")
    if status == "abandoned":
        return "interrupted"
    if status in {"failed", "timeout", "cancelled", "blocked"}:
        return status
    return "idle"


def _task_state_summary(rows: list[Any]) -> dict[str, Any]:
    active_task = _active_task_summary(rows)
    last_task = _last_task_summary(rows)
    return {
        "tasks": [_task_summary(row) for row in _sorted_task_rows(rows)],
        "active_task": active_task,
        "last_task": last_task,
        "run_status": _task_run_status(active_task, last_task),
    }


async def _list_task_rows(ctx: RpcContext, storage: Any | None, session_key: str) -> list[Any]:
    task_runtime = getattr(ctx, "task_runtime", None)
    if task_runtime is not None:
        runtime_list = getattr(task_runtime, "list", None)
        if callable(runtime_list):
            try:
                return list(await runtime_list(session_key=session_key))
            except Exception:
                log.warning("sessions.task_runtime_state_failed", session_key=session_key)

    if storage is None:
        return []
    storage_list = getattr(storage, "list_agent_tasks", None)
    if not callable(storage_list):
        return []
    try:
        return list(await storage_list(session_key=session_key))
    except Exception:
        log.warning("sessions.agent_task_storage_state_failed", session_key=session_key)
        return []


async def _list_task_rows_by_session(
    ctx: RpcContext,
    storage: Any | None,
    session_keys: list[str],
) -> dict[str, list[Any]]:
    keys = [canonicalize_session_key(key) for key in session_keys]
    if not keys:
        return {}

    if storage is not None:
        storage_batch = getattr(storage, "list_agent_tasks_for_sessions", None)
        if callable(storage_batch):
            try:
                grouped = await storage_batch(keys)
                return {key: list(grouped.get(key, [])) for key in keys}
            except Exception:
                log.warning("sessions.agent_task_storage_batch_state_failed")

    return {key: await _list_task_rows(ctx, storage, key) for key in keys}


def _create_session_key(agent_id: str, kind: object = None) -> str:
    short_id = uuid.uuid4().hex[:8]
    normalized_kind = str(kind or "").strip().lower().replace("_", "-")
    if normalized_kind == "web":
        normalized_kind = "webchat"
    if normalized_kind in {"cli", "webchat"}:
        return f"agent:{agent_id}:{normalized_kind}:{short_id}"
    return f"agent:{agent_id}:{short_id}"


def _is_ephemeral_webchat_session_key(key: str) -> bool:
    parts = key.split(":")
    return len(parts) == 4 and parts[0] == "agent" and parts[2] == "webchat" and bool(parts[3])


def _derive_source_metadata(session: Any) -> dict[str, Any]:
    key = str(getattr(session, "session_key", "") or "")
    origin = getattr(session, "origin", None)
    origin_kind = origin.get("kind") if isinstance(origin, dict) else None
    last_channel = getattr(session, "last_channel", None)
    channel = getattr(session, "channel", None)
    source_kind = origin_kind
    channel_kind = last_channel or channel
    if ":webchat:" in key:
        source_kind = source_kind or "webui"
        channel_kind = channel_kind or "webchat"
    elif ":cli:" in key or ":standalone:" in key:
        source_kind = source_kind or "cli"
        channel_kind = channel_kind or "cli"
    elif ":subagent:" in key:
        source_kind = source_kind or "subagent"
        channel_kind = channel_kind or "subagent"
    elif ":acp:" in key:
        source_kind = source_kind or "acp"
        channel_kind = channel_kind or "acp"
    elif key.startswith("cron:") or ":cron:" in key:
        source_kind = source_kind or "cron"
        channel_kind = channel_kind or "cron"
    elif last_channel:
        source_kind = source_kind or "channel"
    return {
        "source_kind": source_kind,
        "sourceKind": source_kind,
        "channel_kind": channel_kind,
        "channelKind": channel_kind,
        "channel_id": getattr(session, "last_to", None),
        "channelId": getattr(session, "last_to", None),
    }


async def _resolve_session_for(
    ctx: RpcContext, storage: Any, key: str, *, write: bool = False
) -> Any:
    """:func:`_resolve_session_node` for the caller of *ctx*.

    A recognized agent's connection resolves among the sessions it may reach
    only (``session_read_access``), so a short id or a name never matches, nor
    names in an ambiguity error, a session it may not see; a full key it may
    not reach is ``FORBIDDEN``. Anyone else resolves as before.
    """
    visible = await agent_visible_sessions(ctx)
    if visible is None:
        return await _resolve_session_node(storage, key)
    exact = await storage.get_session(key)
    if exact is not None:
        await authorize_session_access(ctx, key, write=write)
        return exact
    candidates = [s for s in [await storage.get_session(k) for k in visible] if s is not None]
    session = await _resolve_session_node(storage, key, candidates=candidates)
    await authorize_session_access(ctx, session.session_key, write=write)
    return session


async def _resolve_session_node(storage: Any, key: str, *, candidates: Any = None) -> Any:
    """The session *key* names: a full key, else a unique session id, name or prefix.

    *candidates* bounds the search (an agent's own sessions); by default the
    newest 500 sessions.
    """
    if candidates is None:
        session = await storage.get_session(key)
        if session is not None:
            return session

    sessions = await storage.list_sessions(limit=500) if candidates is None else list(candidates)
    matches: list[Any] = []
    exact: list[Any] = []
    for candidate in sessions:
        values = [
            str(getattr(candidate, "session_key", "") or ""),
            str(getattr(candidate, "session_id", "") or ""),
            str(getattr(candidate, "display_name", "") or ""),
            str(getattr(candidate, "derived_title", "") or ""),
        ]
        present = [value for value in values if value]
        if any(value == key for value in present):
            exact.append(candidate)
            matches.append(candidate)
        elif any(value.startswith(key) for value in present):
            matches.append(candidate)

    # An exact hit wins over prefix hits. Display names are user-chosen now
    # (``sessions.rename``), so a session named e.g. "agent" would otherwise
    # collide by prefix with every session key and make the lookup ambiguous.
    if len(exact) == 1:
        return exact[0]

    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        candidates = ", ".join(str(getattr(match, "session_key", "")) for match in matches[:5])
        raise ValueError(f"Ambiguous session id {key!r}; matches: {candidates}")
    raise KeyError(f"Session not found: {key}")


def _reject_retired_grouping(params: dict | None) -> None:
    """Do not widen filtered listings or acknowledge a move from a legacy client."""
    if params and ("projectId" in params or "project_id" in params):
        raise ValueError("Session projects are no longer supported")


@_d.method("sessions.list")
async def _handle_sessions_list(params: dict | None, ctx: RpcContext) -> dict:
    """List all sessions."""
    now_ms = int(time.time() * 1000)

    if ctx.session_manager is None:
        return {"sessions": [], "count": 0, "total": 0, "ts": now_ms}

    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        return {"sessions": [], "count": 0, "total": 0, "ts": now_ms}

    limit = (params or {}).get("limit", 50)
    _reject_retired_grouping(params)
    agent_id = _sessions_list_agent_filter(params)
    visible = await agent_visible_session_rows(ctx)
    if visible is not None:
        # A recognized agent's connection lists its own session and the ones
        # it spawned that it may see (``session_read_access``), nothing else.
        sessions = _visible_session_rows(visible, agent_id, limit)
    elif agent_id is None:
        sessions = await storage.list_sessions(limit=limit)
    else:
        # The filter runs in SQL before ``limit``, so the page is the newest
        # ``limit`` rows of that agent, not that agent's share of a wider page.
        sessions = await storage.list_sessions(agent_id=agent_id, limit=limit)
    # Opt-in, so ``limit`` stays an exact ceiling for callers that page or
    # budget on it (the MCP bridge, ``agentos sessions list``).
    if visible is None and (params or {}).get("includePinned") is True:
        sessions = await _with_pinned_sessions(storage, sessions, agent_id)
    task_rows_by_session = await _list_task_rows_by_session(
        ctx,
        storage,
        [s.session_key for s in sessions],
    )

    # Batch transcript counts in one round-trip to avoid N+1 against
    # count_transcript_entries. Storage layers that don't implement the batch
    # method fall back gracefully to the legacy per-row path so old FakeStorage
    # / channel-only test doubles keep working.
    entry_counts: dict[str, int] = {}
    batch_count = getattr(storage, "count_transcript_entries_batch", None)
    if callable(batch_count):
        try:
            entry_counts = await batch_count([s.session_id for s in sessions])
        except Exception:
            log.warning("sessions.list.count_batch_failed", exc_info=True)
            entry_counts = {}

    result = []
    for s in sessions:
        # Fetch entry count for metadata
        entry_count = entry_counts.get(s.session_id, 0)
        if not entry_count and not entry_counts:
            try:
                entry_count = await storage.count_transcript_entries(s.session_id)
            except Exception:
                pass

        row = {
            "key": s.session_key,
            "agent_id": getattr(s, "agent_id", None),
            "agentId": getattr(s, "agent_id", None),
            "status": getattr(s, "status", "unknown"),
            "model": getattr(s, "model", None),
            "created_at": getattr(s, "created_at", None),
            "createdAt": getattr(s, "created_at", None),
            "updated_at": getattr(s, "updated_at", now_ms),
            "updatedAt": getattr(s, "updated_at", now_ms),
            "display_name": getattr(s, "display_name", None),
            "displayName": getattr(s, "display_name", None),
            # The Web UI session filter already scores ``derived_title``;
            # ship it so a renamed session is findable there without the
            # client re-deriving the fallback.
            "derived_title": getattr(s, "derived_title", None),
            "derivedTitle": getattr(s, "derived_title", None),
            "channel": getattr(s, "channel", None),
            "chat_type": getattr(s, "chat_type", None),
            "chatType": getattr(s, "chat_type", None),
            "group_id": getattr(s, "group_id", None),
            "groupId": getattr(s, "group_id", None),
            "subject": getattr(s, "subject", None),
            # open / archived / closed: whether it still takes messages,
            # apart from how its last run ended (``status``).
            "lifecycle": str(getattr(s, "lifecycle", None) or "open"),
            "pinned": getattr(s, "pinned_at", None) is not None,
            "pinned_at": getattr(s, "pinned_at", None),
            "pinnedAt": getattr(s, "pinned_at", None),
            "last_channel": getattr(s, "last_channel", None),
            "lastChannel": getattr(s, "last_channel", None),
            "last_to": getattr(s, "last_to", None),
            "lastTo": getattr(s, "last_to", None),
            "last_account_id": getattr(s, "last_account_id", None),
            "lastAccountId": getattr(s, "last_account_id", None),
            "last_thread_id": getattr(s, "last_thread_id", None),
            "lastThreadId": getattr(s, "last_thread_id", None),
            "delivery_context": getattr(s, "delivery_context", None),
            "deliveryContext": getattr(s, "delivery_context", None),
            "parent_session_key": getattr(s, "parent_session_key", None),
            "parentSessionKey": getattr(s, "parent_session_key", None),
            "spawned_by": getattr(s, "spawned_by", None),
            "spawnedBy": getattr(s, "spawned_by", None),
            "origin": getattr(s, "origin", None),
            # A child's own progress note (``set_status``): display data only.
            "status_note": status_note_of(getattr(s, "origin", None)),
            "message_count": entry_count,
            "entry_count": entry_count,
            "size_bytes": None,
        }
        row.update(_derive_source_metadata(s))
        task_rows = task_rows_by_session.get(canonicalize_session_key(s.session_key), [])
        row.update(_task_state_summary(task_rows))
        result.append(row)

    total = (
        len(result)
        if visible is not None
        else await _sessions_total(storage, limit, len(result), agent_id)
    )
    return {"sessions": result, "count": len(result), "total": total, "ts": now_ms}


def _visible_session_rows(visible: list[Any], agent_id: str | None, limit: Any) -> list[Any]:
    """An agent's own session rows (``agent_visible_session_rows``), newest first, capped."""
    rows = [s for s in visible if getattr(s, "session_id", None)]
    if agent_id is not None:
        rows = [s for s in rows if normalize_agent_id(getattr(s, "agent_id", None)) == agent_id]
    rows.sort(key=lambda s: getattr(s, "updated_at", 0) or 0, reverse=True)
    if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
        rows = rows[:limit]
    return rows


def _sessions_list_agent_filter(params: dict | None) -> str | None:
    """The normalized ``agentId`` / ``agent_id`` filter, or None when absent.

    Both names may be given when they mean the same agent.
    """
    wanted: set[str] = set()
    for name in ("agentId", "agent_id"):
        raw = (params or {}).get(name)
        if raw is None:
            continue
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"{name} must be a non-empty string")
        if not names_an_agent(raw):
            raise ValueError(f"{name} is not a valid agent id")
        wanted.add(normalize_agent_id(raw))
    if len(wanted) > 1:
        raise ValueError("agentId and agent_id name different agents")
    return wanted.pop() if wanted else None


async def _with_pinned_sessions(
    storage: Any, sessions: list[Any], agent_id: str | None = None
) -> list[Any]:
    """Append the pinned sessions the page left out (``includePinned``).

    The page is the newest ``limit`` rows, and a pin is exactly what a user
    puts on a session they want to keep at hand while it goes quiet. Without
    this a pinned session would drop out of every client's Pinned section the
    moment enough newer sessions pushed it past the page.
    """
    list_pinned = getattr(storage, "list_pinned_sessions", None)
    if not callable(list_pinned):
        return sessions
    try:
        pinned = await (list_pinned() if agent_id is None else list_pinned(agent_id=agent_id))
    except Exception:
        log.warning("sessions.list.pinned_failed", exc_info=True)
        return sessions
    if agent_id is not None:
        # A storage double that ignores the filter must not widen the page.
        pinned = [s for s in pinned if normalize_agent_id(getattr(s, "agent_id", None)) == agent_id]
    listed = {s.session_key for s in sessions}
    return [*sessions, *(s for s in pinned if s.session_key not in listed)]


async def _sessions_total(
    storage: Any, limit: Any, listed: int, agent_id: str | None = None
) -> int:
    """How many sessions match, ignoring ``limit``.

    ``count`` is only the size of the returned page; a client that lists the
    newest N must be able to say "newest N of M" instead of presenting the
    page as everything. A short page is the whole set, so the count query only
    runs when the page came back full. A storage without a count method
    reports the page size, which is what clients assumed before.
    """
    if not isinstance(limit, int) or isinstance(limit, bool) or listed < limit:
        return listed
    counter = getattr(storage, "count_sessions", None)
    if not callable(counter):
        return listed
    try:
        counted = await (counter() if agent_id is None else counter(agent_id=agent_id))
    except Exception:
        log.warning("sessions.list.count_failed", exc_info=True)
        return listed
    return max(int(counted), listed)


@_d.method("sessions.create")
async def _handle_sessions_create(params: dict | None, ctx: RpcContext) -> dict:
    """Create a session; a retried ``idempotency_key`` returns the same one."""
    return await run_idempotent(
        "sessions.create", params, lambda: _sessions_create_impl(params, ctx)
    )


def _default_agent_for(ctx: RpcContext) -> str:
    """``main``, or for an agent's connection the agent it acts as."""
    from agentos.gateway.agent_surface import recognized_agent
    from agentos.gateway.session_read_access import binding_agent_id

    binding = recognized_agent(ctx)
    return (binding_agent_id(binding) if binding is not None else None) or "main"


async def _sessions_create_impl(params: dict | None, ctx: RpcContext) -> dict:
    if not isinstance(params, dict):
        params = {}
    # An agent's connection creates sessions of its own agent; with no
    # ``agentId`` that is the one it acts as (``session_read_access``).
    agent_id = normalize_agent_id(params.get("agentId") or _default_agent_for(ctx))
    # Same normalizer ``sessions.rename`` and ``sessions.patch`` use: the name
    # is user-typed (``/new <title>`` pastes arrive here verbatim) and is
    # later rendered on a terminal, so control bytes, newlines and length
    # are cut down before storage rather than on every read (#1618).
    display_name = normalize_session_name(params.get("displayName"))
    message = params.get("message")
    model = _model_value(params.get("model")) or _agent_registry_model(ctx, agent_id)
    kind = params.get("kind") or params.get("sessionKind")
    _reject_retired_grouping(params)
    if message is not None and not isinstance(message, str):
        raise ValueError("params.message must be a string")

    if not await _agent_registry_has(ctx, agent_id):
        raise RpcHandlerError(
            "agent.not_found",
            f"Agent '{agent_id}' does not exist",
            details={"agentId": agent_id},
        )

    if ctx.session_manager is None:
        if message:
            raise RpcUnavailableError("sessions.create(message=...) requires a session manager")
        agent_session_create_fields(ctx, agent_id)
        key = _create_session_key(agent_id, kind)
        return {
            "key": key,
            "sessionId": key.rsplit(":", 1)[-1],
            "note": "session manager not available",
        }

    # A session an agent's connection creates is its own child, so it may
    # send to and read it afterwards (``session_read_access``). The key is made
    # up here, never named by the caller.
    create_fields = agent_session_create_fields(ctx, agent_id)
    new_key = _create_session_key(agent_id, kind)
    session = await ctx.session_manager.create(
        session_key=new_key,
        agent_id=agent_id,
        display_name=display_name,
        model=model,
        **create_fields,
    )
    result = {"key": session.session_key, "sessionId": session.session_id}

    if message:
        _persisted = await ctx.session_manager.append_message(
            session.session_key,
            role="user",
            content=message,
        )
        if _persisted is not None and isinstance(_persisted.content, str):
            message = _persisted.content
        result["seededMessage"] = True

    return result


def _task_still_active(ctx: RpcContext) -> Any:
    """``pinned`` predicate for an idempotent send: its turn is still live."""

    def _pinned(result: dict[str, Any]) -> bool:
        task_runtime = getattr(ctx, "task_runtime", None)
        probe = getattr(task_runtime, "is_task_active", None)
        task_id = result.get("task_id") if isinstance(result, dict) else None
        return bool(callable(probe) and isinstance(task_id, str) and probe(task_id))

    return _pinned


async def persisted_send_answer(
    ctx: RpcContext,
    session_key: str,
    key: str,
    fingerprint: str,
) -> dict[str, Any] | None:
    """The answer a send with this ``idempotency_key`` already got, from its task.

    The in-memory cache does not survive a restart; the key recorded on the
    task the send started does. Same key, different request: a conflict.
    """
    rows = await _list_task_rows(ctx, get_session_storage(ctx.session_manager), session_key)
    for row in _sorted_task_rows(rows)[:_PERSISTED_IDEMPOTENCY_SCAN]:
        details = getattr(row, "details", None)
        if not isinstance(details, dict) or details.get("idempotency_key") != key:
            continue
        recorded = details.get("idempotency_fingerprint")
        if recorded and recorded != fingerprint:
            raise request_conflict(key)
        return {"status": "accepted", "key": session_key, "task_id": getattr(row, "task_id", None)}
    return None


#: Recent tasks of a session searched for a send's recorded idempotency key.
_PERSISTED_IDEMPOTENCY_SCAN = 50


def _recorded_idempotency(params: dict[str, Any], field: str) -> str | None:
    """The idempotency key / fingerprint to record on the turn's task.

    Set by the deduplicating front of ``sessions.send`` / ``chat.send`` (an
    internal ``_idempotency`` param), never read from the caller directly.
    """
    recorded = params.get("_idempotency")
    value = recorded.get(field) if isinstance(recorded, dict) else None
    return value if isinstance(value, str) and value else None


@_d.method("sessions.send")
async def _handle_sessions_send(params: dict | None, ctx: RpcContext) -> dict:
    """Start a turn; ``idempotency_key`` makes a retry return the first answer."""
    key = idempotency_key(params)
    if key is None or not isinstance(params, dict):
        return await _sessions_send_impl(params, ctx)
    fingerprint = request_fingerprint(params)
    session_key = canonicalize_session_key(_require_key(params))

    async def _send() -> dict[str, Any]:
        persisted = await persisted_send_answer(ctx, session_key, key, fingerprint)
        if persisted is not None:
            return persisted
        return await _sessions_send_impl(
            {**params, "_idempotency": {"key": key, "fingerprint": fingerprint}}, ctx
        )

    return await get_idempotency_cache().run(
        "sessions.send", key, fingerprint, _send, pinned=_task_still_active(ctx)
    )


async def _sessions_send_impl(
    params: dict | None,
    ctx: RpcContext,
    *,
    stream_event_sink: Callable[[Any], Awaitable[None]] | None = None,
    authority: ToolAuthority | None = None,
    api_turn: bool = False,
    model_override: str | None = None,
    client_tools: ClientTools | None = None,
) -> dict:
    """Persist the user message and start its turn.

    In-process callers only, never from RPC params: ``stream_event_sink``
    receives the turn's raw engine events (``engine.start_turn``);
    ``authority`` caps the turn's tools and elevation and records who asked
    (``tools.authority``), as for a turn one session queues on another;
    ``api_turn`` runs it in the HTTP API's own route
    (``routing.build_api_route_envelope``), never the console's, as does a
    message from an API turn's own shell (:func:`_agent_api_ceiling`);
    ``model_override`` is the provider model for this turn alone, ahead of
    the session's and the agent's, which the caller has already checked
    (``openai_compat``). It is not written on the session.
    """
    key = _require_key(params)
    if not isinstance(params, dict) or "message" not in params:
        raise ValueError("params.message is required")
    # Refused here, before the send resets a session, stores an attachment or
    # writes a row: a send that poses as another session changes nothing.
    capture_controls = _normalize_memory_capture_controls(params)

    message_text: str = params["message"]
    source_hint = _normalize_session_send_source_hint(params)
    incoming_attachments = params.get("attachments", [])
    normalized_input = normalize_incoming_text(
        message_text,
        source_hint=source_hint,
        attachments=incoming_attachments if isinstance(incoming_attachments, list) else [],
    )
    message_text = normalized_input.message_text
    semantic_message_text = normalized_input.semantic_message
    combined_attachments = [
        *normalized_input.generated_attachments,
        *(incoming_attachments if isinstance(incoming_attachments, list) else []),
    ]
    attachments_cfg = getattr(ctx.config, "attachments", None)
    persist_enabled = bool(getattr(attachments_cfg, "persist_transcripts", True))
    media_root = media_root_from_config(ctx.config)
    from agentos.session.models import SessionIntent

    try:
        session_intent = SessionIntent(params.get("intent", SessionIntent.CONTINUE.value))
    except ValueError as exc:
        raise ValueError(f"Invalid session intent: {params.get('intent')}") from exc

    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")

    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcUnavailableError("No session storage available")

    session = await storage.get_session(key)
    # Before anything is reset, locked, created or written: an agent's
    # connection sends only to an existing session it may change (its own, or
    # one it spawned), and never starts one by naming a key
    # (``session_read_access``).
    await authorize_session_send(ctx, key, exists=session is not None)
    if session is not None and _recognized_agent(ctx):
        # The row it was allowed to change is still the one there: a session
        # deleted and made again under the same key while the check ran is
        # someone else's.
        current = await storage.get_session(key)
        if current is None or getattr(current, "session_id", None) != getattr(
            session, "session_id", None
        ):
            await authorize_session_send(ctx, key, exists=current is not None)
            session = current
    if session is None and session_intent is SessionIntent.CONTINUE:
        raise KeyError(f"Session not found: {key}")

    if session_intent is SessionIntent.RESET_SAME_KEY:
        _lock_chat(key)
    if "apply_intent" in dir(ctx.session_manager):
        # For an agent's connection the session it was allowed to change is
        # handed down, and checked again in the same call that writes: one
        # deleted or made again by now is refused, never reset or created.
        guard: dict[str, Any] = (
            {"expected_session_id": getattr(session, "session_id", None), "create": False}
            if session is not None and _recognized_agent(ctx)
            else {}
        )
        from agentos.session.manager import SessionChangedError

        try:
            session, _intent_applied = await ctx.session_manager.apply_intent(
                key,
                session_intent,
                agent_id=_effective_agent_id_for_session(session, key),
                **guard,
            )
        except SessionChangedError:
            refuse_changed_session(ctx, key)
    elif session_intent is not SessionIntent.CONTINUE:
        raise RuntimeError("Session intent handling requires SessionManager.apply_intent")

    canonical_session_id = getattr(session, "session_id", None)
    session_id = (
        canonical_session_id
        if isinstance(canonical_session_id, str) and canonical_session_id
        else key.split(":")[-1] or key
    )
    disk_budget = getattr(attachments_cfg, "transcript_disk_budget_bytes", None)
    ingested_attachments = await _attachment_ingest.ingest_attachments(
        message_text,
        combined_attachments,
        failure_mode="raise",
        material_root=media_root,
        session_id=session_id,
        disk_budget_bytes=disk_budget if isinstance(disk_budget, int) else None,
    )
    message_text = ingested_attachments.text
    raw_attachments = ingested_attachments.attachments
    inferred_normalized_input = None
    if normalized_input.metadata.get("guard_action") == "none":
        inferred_normalized_input = infer_normalized_input_from_attachments(
            message_text,
            raw_attachments,
        )
        if inferred_normalized_input is not None:
            message_text = inferred_normalized_input.message_text
            semantic_message_text = inferred_normalized_input.semantic_message

    normalization_metadata = (
        normalized_input.metadata
        if normalized_input.metadata.get("guard_action") != "none"
        else (
            inferred_normalized_input.metadata
            if inferred_normalized_input is not None
            and inferred_normalized_input.metadata.get("guard_action") != "none"
            else None
        )
    )
    if normalization_metadata is not None:
        raw_attachments = materialize_generated_text_attachments(
            raw_attachments,
            media_root=media_root,
            session_id=session_id,
            normalization_metadata=normalization_metadata,
            disk_budget_bytes=disk_budget if isinstance(disk_budget, int) else None,
        )
    # Evict consumed uuids only after the turn is accepted.
    _consumed_file_uuids: list[str] = list(ingested_attachments.consumed_file_uuids)
    log.info(
        "sessions.send.params",
        session_key=key,
        message_len=len(message_text),
        attachments_count=len(raw_attachments),
    )

    display_text = params.get("displayText") if source_hint.get("caller_kind") == "web" else None
    if display_text is not None and not isinstance(display_text, str):
        display_text = None

    from agentos.gateway.routing import (
        build_api_route_envelope,
        build_cli_route_envelope,
        build_web_route_envelope,
    )

    agent_id = _effective_agent_id_for_session(session, key)
    if api_turn or _agent_api_ceiling(ctx) is not None:
        route_envelope = build_api_route_envelope(
            session_key=key,
            agent_id=agent_id,
            source_name=source_hint.get("source_name") or "OpenAI API",
            session_id=getattr(session, "session_id", None),
        )
    elif source_hint.get("caller_kind") == "cli" or source_hint.get("channel_kind") == "cli":
        route_envelope = build_cli_route_envelope(
            session_key=key,
            agent_id=agent_id,
            source_name=source_hint.get("source_name") or "rpc",
            channel_id=source_hint.get("channel_id") or "cli:rpc",
            sender_id=source_hint.get("sender_id"),
            session_id=getattr(session, "session_id", None),
        )
    else:
        route_envelope = build_web_route_envelope(
            session_key=key,
            agent_id=agent_id,
            conn_id=ctx.conn_id,
            sender_id=source_hint.get("sender_id"),
            channel_id=source_hint.get("channel_id") or f"web:{ctx.conn_id}",
            source_name=source_hint.get("source_name") or "RPC",
            tool_source_kind=source_hint.get("source_kind"),
            session_id=getattr(session, "session_id", None),
        )
    if not api_turn:
        elevated_hint = _trusted_elevated_hint(ctx, source_hint)
        if elevated_hint is not None:
            route_envelope.metadata["elevated"] = elevated_hint
        route_envelope.runtime_state.operator_origin = _operator_origin(ctx, source_hint)
        # An agent's own connection may still run a console turn, but the chain it
        # starts is not yours (``authority.operator_root``).
        route_envelope.runtime_state.agent_connection = _recognized_agent(ctx)
    authority = rpc_turn_authority(ctx, authority, session_key=None if api_turn else key)
    if authority is not None:
        from agentos.tools.authority import AUTHORITY_METADATA_KEY, authority_to_metadata

        route_envelope.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(authority)
        browser = browser_session_of(ctx)
        if authority.unlock is not None and browser is not None:
            # This browser's own turn in this chat: the chat's unlock may lift it
            # while it lasts, and a turn from the browser keeps the unlock alive.
            from agentos.gateway.chat_unlock import get_chat_unlocks

            route_envelope.runtime_state.unlock = UnlockRef(
                token=authority.unlock,
                elevated=route_envelope.metadata.get("elevated"),
            )
            get_chat_unlocks().touch(*browser, key)

    input_provenance = capture_controls["input_provenance"]
    if input_provenance is not None:
        input_provenance = dict(input_provenance)
    else:
        input_provenance = dict(route_envelope.input_provenance)
    if normalization_metadata is not None:
        input_provenance["input_normalization"] = normalization_metadata
    if input_provenance != route_envelope.input_provenance:
        route_envelope = replace(
            route_envelope,
            input_provenance=input_provenance,
        )
    run_kind = capture_controls["run_kind"] or run_kinds.SESSION_TURN

    task_runtime = getattr(ctx, "task_runtime", None)
    requested_mode = (
        params.get("queueMode")
        or params.get("queue_mode")
        or getattr(session, "queue_mode", None)
        or "followup"
    )
    # Mid-turn steering: a plain message the client explicitly sends with
    # ``queueMode: "steer"`` while the session's turn runs goes to that turn
    # (agentos.engine.steering) instead of interrupting it, and its user row
    # is written where the turn takes it. The session's default queue mode
    # (also ``steer``) keeps its old meaning, interrupt, so a client that does
    # not ask for steering sees no change.
    steer_fallback = _steer_fallback_reason(
        task_runtime,
        key,
        requested_mode=params.get("queueMode") or params.get("queue_mode"),
        has_attachments=bool(raw_attachments),
        sender=route_envelope,
    )
    steer_running_turn = steer_fallback is None

    # 1. Persist user message to transcript (include attachment metadata).
    # Hold the per-session lock used by /reset so a concurrent reset cannot
    # tear the append and leak an orphan user turn into the cleared transcript.
    _persist_lock = get_session_lock(ctx.turn_runner, key)
    persisted_entry: Any = None
    fresh_user_session = False

    def _idempotency_kwargs() -> dict[str, Any]:
        # Record the send's key on the user row itself (#3869) so
        # ``chat.history`` can echo it; managers that predate the
        # parameter (fakes included) simply do not get it.
        send_key = _recorded_idempotency(params, "key")
        if send_key and accepts_keyword_arg(
            ctx.session_manager.append_message, "idempotency_key"
        ):
            return {"idempotency_key": send_key}
        return {}

    async def _persist_user_message() -> None:
        nonlocal message_text, persisted_entry, fresh_user_session
        get_transcript = getattr(ctx.session_manager, "get_transcript", None)
        if callable(get_transcript):
            # Only emptiness is being asked, so one row answers it. Unbounded,
            # this reads and deserialises the session's whole history on every
            # user message -- `SessionStorage.get_transcript` turns `limit=None`
            # into `LIMIT -1` and builds a `TranscriptEntry` per row. A 5k-entry
            # session cost ~135ms against ~4ms for a single row, on the send
            # path rather than a background job.
            #
            # The call is duck-typed, and session managers that predate the
            # `limit` parameter (fakes included) accept the key alone, so the
            # bound is only passed when the callable declares it.
            if accepts_keyword_arg(get_transcript, "limit"):
                fresh_user_session = not bool(await get_transcript(key, limit=1))
            else:
                fresh_user_session = not bool(await get_transcript(key))
        if raw_attachments:
            from agentos.gateway.transcripts import (
                build_transcript_attachment_envelope,
            )

            # Stamp up-front so both the stored envelope and the LLM path agree.
            if hasattr(ctx.session_manager, "stamp_user_text"):
                _stamped = ctx.session_manager.stamp_user_text(message_text)
                if isinstance(_stamped, str):
                    message_text = _stamped

            persist_content, _writes = build_transcript_attachment_envelope(
                text=message_text,
                display_text=display_text,
                attachments=raw_attachments,
                session_id=session_id,
                media_root=media_root,
                persist_enabled=persist_enabled,
                disk_budget_bytes=disk_budget if isinstance(disk_budget, int) else None,
            )
            persisted_entry = await ctx.session_manager.append_message(
                key, role="user", content=persist_content, **_idempotency_kwargs()
            )
        else:
            persisted_entry = await ctx.session_manager.append_message(
                key, role="user", content=message_text, **_idempotency_kwargs()
            )
            if persisted_entry is not None and isinstance(persisted_entry.content, str):
                message_text = persisted_entry.content

    async def _locked_persist_user_message() -> None:
        if _persist_lock is None:
            await _persist_user_message()
        else:
            async with _persist_lock:
                await _persist_user_message()

    async def _deferred_user_message() -> tuple[str, str | None]:
        await _locked_persist_user_message()
        return message_text, getattr(persisted_entry, "message_id", None)

    if not steer_running_turn:
        await _locked_persist_user_message()

    async def _rollback_persisted_user_message(reason: str) -> tuple[str | None, bool]:
        if persisted_entry is None and steer_running_turn:
            return None, True  # a steering message is written only once taken
        message_id = getattr(persisted_entry, "message_id", None)
        if not message_id or not hasattr(ctx.session_manager, "remove_message"):
            return message_id, False
        try:
            removed = await ctx.session_manager.remove_message(key, message_id)
        except Exception as rb_exc:  # noqa: BLE001 — rollback is best-effort
            log.warning(
                "sessions.send.rollback_failed",
                session_key=key,
                message_id=message_id,
                reason=reason,
                error=str(rb_exc),
            )
            return message_id, False
        if removed:
            log.info(
                "sessions.send.rollback_succeeded",
                session_key=key,
                message_id=message_id,
                reason=reason,
            )
        return message_id, bool(removed)

    if task_runtime is not None:
        runtime_mode = resolve_runtime_mode(requested_mode, steer_fallback)
        try:
            handle = await start_turn_via_runtime(
                task_runtime,
                route_envelope,
                message_text,
                attachments=raw_attachments,
                mode=runtime_mode,
                run_kind=run_kind,
                no_memory_capture=bool(capture_controls["no_memory_capture"]),
                semantic_message=semantic_message_text,
                persisted_user_message_id=getattr(persisted_entry, "message_id", None),
                fresh_user_session=fresh_user_session,
                idempotency_key=_recorded_idempotency(params, "key"),
                idempotency_fingerprint=_recorded_idempotency(params, "fingerprint"),
                deferred_input=_deferred_user_message if steer_running_turn else None,
                stream_event_sink=stream_event_sink,
                model_override=model_override,
                client_tools=client_tools,
            )
        except Exception as exc:
            # Ensure the uuid eviction does NOT fire on this
            # path. The locked semantic mandates that any rejection /
            # rollback / queue-full leaves the uuid alive until TTL so
            # the user can retry against the same uuid.
            _consumed_file_uuids = []  # noqa: F841 — explicit no-evict marker
            from agentos.gateway.task_runtime import (
                TaskQueueFullError,
                TaskRuntimeNotAdmittingError,
            )

            if isinstance(exc, TaskRuntimeNotAdmittingError):
                # A restart is draining: the runtime refuses new turns so the
                # drain can end. Same rollback as queue-full so a resend after
                # the restart does not leave a ghost user message behind.
                orphan_id, rollback_ok = await _rollback_persisted_user_message(
                    "gateway_restarting"
                )
                raise RpcHandlerError(
                    "GATEWAY_RESTARTING",
                    "The gateway is restarting; send the message again in a moment.",
                    details={"rollback_message_id": orphan_id, "rollback_ok": rollback_ok},
                    retryable=True,
                ) from exc

            if not isinstance(exc, TaskQueueFullError):
                raise

            # Roll back the just-appended user turn so a retry doesn't leave
            # a ghost message in the transcript. If rollback fails (e.g.
            # storage error under load), surface a non-retryable error and
            # hand the orphan message_id to the client as an idempotency
            # token — clients must dedup before retrying.
            orphan_id, rollback_ok = await _rollback_persisted_user_message("queue_full")

            if rollback_ok:
                raise RpcHandlerError(
                    "QUEUE_FULL",
                    "The session task queue is full. Try again after queued work completes.",
                    details={
                        "session_key": exc.session_key,
                        "max_pending": exc.max_pending,
                        "rollback_message_id": orphan_id,
                    },
                    retryable=True,
                ) from exc
            raise RpcHandlerError(
                "QUEUE_FULL_DIRTY",
                (
                    "The session task queue is full and the just-appended user "
                    "turn could not be rolled back. The transcript now contains "
                    "an orphan message; clients must dedup by orphan_message_id "
                    "before retrying."
                ),
                details={
                    "session_key": exc.session_key,
                    "max_pending": exc.max_pending,
                    "orphan_message_id": orphan_id,
                    "remediation": "client must dedup by message_id before retry",
                },
                retryable=False,
            ) from exc
        # Eviction hook: turn was accepted into the runtime,
        # post-resolution + post-engine-acceptance. Evict consumed uuids
        # so memory does not linger for the full TTL window. Locked
        # semantic mandates this fires ONLY here on the success path.
        if _consumed_file_uuids:
            from agentos.gateway.uploads import get_upload_store

            _store = get_upload_store()
            for _u in _consumed_file_uuids:
                try:
                    await _store.evict(_u)
                except Exception:  # noqa: BLE001 — eviction is best-effort
                    log.warning("uploads.evict_failed_post_turn uuid=%s", _u[:8])
        return {
            "status": "accepted",
            "key": key,
            "task_id": handle.task_id,
            "queue_mode": runtime_mode,
            **({"steer_fallback": steer_fallback} if steer_fallback else {}),
        }

    # 2. Run agent turn in background via TurnRunner
    async def _run() -> None:
        _terminal_emitted = False

        def _current_task() -> asyncio.Task | None:
            task = asyncio.current_task()
            return task if isinstance(task, asyncio.Task) else None

        def _mark_started() -> None:
            task = _current_task()
            if task is not None:
                setattr(task, "_agentos_started", True)

        async def _emit_terminal_once(event_name: str, payload: dict[str, Any]) -> None:
            nonlocal _terminal_emitted
            task = _current_task()
            if _terminal_emitted or (
                task is not None and getattr(task, "_agentos_terminal_emitted", False)
            ):
                return
            _terminal_emitted = True
            if task is not None:
                setattr(task, "_agentos_terminal_emitted", True)
            payload = _normalize_terminal_event_payload(event_name, payload)
            await _emit_to_subscribers(ctx, key, event_name, payload)

        try:
            _mark_started()
            # A new user turn invalidates any "once" intent approvals from the
            # previous turn *of this session*. "always" entries survive per
            # IntentApprovalCache scope semantics, and a concurrent session's
            # in-flight grants are none of this turn's business.
            try:
                from agentos.sandbox.intent_cache import get_intent_cache

                get_intent_cache().clear_scope("once", session_key=key)
            except Exception:  # pragma: no cover — never block turn start
                pass
            if ctx.turn_runner is None:
                log.error("sessions.send.no_turn_runner", session_key=key)
                await ctx.session_manager.append_message(
                    key, role="system", content="Error: No turn runner available"
                )
                await _emit_terminal_once(
                    "session.event.error",
                    {"message": "No turn runner available", "code": "no_turn_runner"},
                )
                return

            from agentos.agents.scope import resolve_agent_workspace_dir
            from agentos.engine.stream_wrappers import wrap_stream
            from agentos.gateway.routing import tool_context_from_envelope
            from agentos.permissions import configured_default_elevated

            workspace_dir = resolve_agent_workspace_dir(agent_id, ctx.config)
            workspace_strict = getattr(ctx.config, "workspace_strict", None)
            if not isinstance(workspace_strict, bool):
                # Unset: the route decides (the owner reads anywhere).
                workspace_strict = None
            tool_ctx = tool_context_from_envelope(
                route_envelope,
                workspace_dir=str(workspace_dir),
                workspace_strict=workspace_strict,
                default_elevated=configured_default_elevated(ctx.config),
            )
            raw_stream = ctx.turn_runner.run(
                message_text,
                key,
                tool_context=tool_ctx,
                agent_id=agent_id,
                model=_model_value(model_override) or _session_turn_model(ctx, session, agent_id),
                attachments=raw_attachments,
                session_intent=session_intent.value,
                input_provenance=route_envelope.input_provenance,
                run_kind=run_kind,
                no_memory_capture=capture_controls["no_memory_capture"],
                semantic_message=semantic_message_text,
                fresh_user_session=fresh_user_session,
            )
            stream_idle_timeout = _optional_positive_timeout(
                ctx.config, "agent_stream_idle_timeout_seconds", 600.0
            )
            heartbeat_interval = _optional_positive_timeout(
                ctx.config, "agent_stream_heartbeat_interval_seconds", 15.0
            )
            control_ui_cfg = getattr(ctx.config, "control_ui", None)
            show_thinking = bool(getattr(control_ui_cfg, "show_thinking", True))
            async for event in wrap_stream(
                raw_stream,
                idle_timeout=stream_idle_timeout,
                heartbeat_interval=heartbeat_interval,
                heartbeat_message="Agent run is still active",
            ):
                event_dict = asdict(event)
                event_kind = event_dict.pop("kind", event.__class__.__name__)
                if isinstance(event, ArtifactEvent):
                    # Built from an artifact ref, it carries the ref's own kind
                    # (``artifact_ref``); clients listen for ``session.event.artifact``.
                    event_kind = "artifact"
                if event_kind == "thinking" and not show_thinking:
                    continue
                if event_kind == "done" and not show_thinking:
                    event_dict.pop("reasoning_content", None)
                if event_kind == "done":
                    mark_aborted_done(event_dict)
                if event_kind in ("done", "error"):
                    await _emit_terminal_once(f"session.event.{event_kind}", event_dict)
                else:
                    await _emit_to_subscribers(ctx, key, f"session.event.{event_kind}", event_dict)

            await _emit_to_subscribers(
                ctx,
                key,
                "sessions.changed",
                build_sessions_changed_payload(key, "turn_complete"),
            )
        except asyncio.CancelledError:
            log.info("sessions.send.aborted", session_key=key)
            try:
                await _emit_terminal_once("session.event.done", {"reason": "aborted"})
            except Exception:
                pass
        except TimeoutError:
            log.warning("sessions.send.stream_idle_timeout", session_key=key)
            timeout_message = build_terminal_reply(
                {
                    "status": "timeout",
                    "terminal_reason": "timeout",
                    "error_class": _STREAM_IDLE_TIMEOUT_CODE,
                    "error_message": _STREAM_IDLE_TIMEOUT_MESSAGE,
                }
            )
            await ctx.session_manager.append_message(key, role="system", content=timeout_message)
            await _emit_terminal_once(
                "session.event.error",
                {"message": _STREAM_IDLE_TIMEOUT_MESSAGE, "code": _STREAM_IDLE_TIMEOUT_CODE},
            )
        except Exception as exc:
            error_code, error_message = sanitize_agent_error(
                {
                    "status": "failed",
                    "terminal_reason": "error",
                    "error_class": type(exc).__name__,
                    "error_message": str(exc),
                },
                fallback_error_class="agent_error",
                fallback_error_message=str(exc) or "Agent error",
            )
            event_code = error_code if error_code == "provider_request_too_large" else "agent_error"
            log.error("sessions.send.agent_failed", session_key=key, error=str(exc), exc_info=True)
            await ctx.session_manager.append_message(
                key,
                role="system",
                content=f"Error: {error_message}",
            )
            await _emit_terminal_once(
                "session.event.error",
                {"message": error_message, "code": event_code},
            )
        finally:
            if not _terminal_emitted:
                try:
                    await _emit_terminal_once(
                        "session.event.error",
                        {"message": "Agent task terminated unexpectedly", "code": "task_cancelled"},
                    )
                except Exception:
                    pass

    task = asyncio.create_task(_run())
    setattr(task, "_agentos_started", False)
    setattr(task, "_agentos_terminal_emitted", False)
    get_agent_task_registry().register(key, task)
    # Same eviction semantic as the task_runtime success path: the turn was
    # accepted into a background TurnRunner task, so consumed uuids can be
    # evicted from the upload store rather than waiting out the TTL window.
    if _consumed_file_uuids:
        from agentos.gateway.uploads import get_upload_store

        _store = get_upload_store()
        for _u in _consumed_file_uuids:
            try:
                await _store.evict(_u)
            except Exception:  # noqa: BLE001 — eviction is best-effort
                log.warning("uploads.evict_failed_post_turn uuid=%s", _u[:8])
    return {"status": "accepted", "key": key}


async def _emit_to_subscribers(
    ctx: RpcContext,
    session_key: str,
    event_name: str,
    payload: dict,
) -> None:
    """Send an event to all connections subscribed to a session's messages."""
    from agentos.gateway.websocket import deliverable_subscribers, get_registry

    # Checked before the replay buffer records it or any subscriber is looked up.
    if not fan_out_allowed(event_name):
        return
    # Inject current epoch into session.event.* and sessions.changed
    # payloads so the frontend _isStaleEpoch guard can filter pre-reset frames.
    # Read from the in-process cache on SessionManager (populated by reset path) to
    # avoid a DB SELECT on every high-frequency event such as text_delta.
    if event_name.startswith("session.event.") or event_name == "sessions.changed":
        session_manager = getattr(ctx, "session_manager", None)
        cached_epoch = get_session_epoch(session_manager, session_key)
        if cached_epoch is not None:
            payload = {**payload, "epoch": cached_epoch}
        else:
            storage = get_session_storage(session_manager)
            if storage is not None and hasattr(storage, "get_epoch"):
                try:
                    epoch = await storage.get_epoch(session_key)
                    # Populate cache for subsequent emits.
                    set_session_epoch(session_manager, session_key, epoch)
                    payload = {**payload, "epoch": epoch}
                except Exception:
                    pass  # best-effort; never block event delivery

    send_payload = _buffer_session_event(session_key, event_name, payload)

    sub_mgr = getattr(ctx, "subscription_manager", None)
    if sub_mgr is None:
        return

    registry = get_registry()
    # Message subscribers, plus the lifecycle subscribers for a ``sessions.*``
    # event; an agent's subscription only for a session it may read.
    conn_ids = await deliverable_subscribers(sub_mgr, session_key, event_name)

    for conn_id in conn_ids:
        conn = registry.get(conn_id)
        if conn is not None:
            try:
                await conn.send_event(event_name, send_payload)
            except Exception:
                log.warning("emit.send_failed", conn_id=conn_id, event_name=event_name)


def _task_id_param(params: dict | None) -> str | None:
    raw = (params or {}).get("taskId", (params or {}).get("task_id"))
    return raw if isinstance(raw, str) and raw else None


async def _withdraw_queued_task(
    ctx: RpcContext, runtime: Any, key: str, task_id: str
) -> dict[str, Any] | None:
    """Withdraw ``task_id`` if it is a queued message; ``None`` when it runs.

    A withdrawn follow-up's user row (written at send time) is removed too:
    the message was taken back before any turn answered it.
    """
    withdraw = getattr(runtime, "withdraw", None)
    if not callable(withdraw):
        return {"aborted": [], "withdrawn": False, "key": key, "task_id": task_id}
    outcome = await withdraw(task_id, session_key=key)
    if outcome.status == "running":
        return None
    answer: dict[str, Any] = {
        "aborted": [],
        "withdrawn": outcome.status == "withdrawn",
        "key": key,
        "task_id": task_id,
    }
    if outcome.status == "delivered":
        # A running turn already took the message; stopping that turn is a
        # plain abort, not a withdrawal.
        answer["delivered"] = True
    message_id = outcome.persisted_user_message_id
    remove_message = getattr(ctx.session_manager, "remove_message", None)
    if answer["withdrawn"] and message_id and callable(remove_message):
        try:
            if await remove_message(key, message_id):
                answer["removed_message_id"] = message_id
        except Exception:  # noqa: BLE001 - the withdrawal itself already happened
            log.warning(
                "sessions.abort.withdrawn_row_remove_failed",
                session_key=key,
                task_id=task_id,
                exc_info=True,
            )
    return answer


@_d.method("sessions.abort", CONTROL_AND_CHANNEL)
async def _handle_sessions_abort(params: dict | None, ctx: RpcContext) -> dict:
    """Stop the session's runs; with ``taskId``, only that one.

    ``taskId`` naming a queued message withdraws it (``withdrawn: true``); a
    running one is stopped like a session abort limited to that run.
    """
    key = _require_key(params)
    await authorize_session_access(ctx, key, write=True)
    task_id = _task_id_param(params)
    # Captured before the first await: what this abort stops is what was
    # running when it was asked, never a turn queued while it waits.
    runtime = getattr(ctx, "task_runtime", None)
    active_ids = getattr(runtime, "active_task_ids", None)
    captured_runs = list(active_ids(key)) if callable(active_ids) else None
    if task_id is not None and captured_runs is not None:
        captured_runs = [run_id for run_id in captured_runs if run_id == task_id]

    if ctx.session_manager is None:
        return {"aborted": False, "key": key}

    if task_id is not None and runtime is not None:
        withdrawn = await _withdraw_queued_task(ctx, runtime, key, task_id)
        if withdrawn is not None:
            return withdrawn

    storage = get_session_storage(ctx.session_manager)
    if storage:
        session = await storage.get_session(key)
        if session is None:
            raise KeyError(f"Session not found: {key}")

    task_runtime = getattr(ctx, "task_runtime", None)
    if task_runtime is not None:
        if not hasattr(task_runtime, "terminal_publications"):
            # A runtime without the terminal reservation (a test double): the
            # plain cancel is all it supports.
            cancelled_count = await _cancel_task_runtime(
                task_runtime,
                session_key=key,
                source=_abort_cancel_source(params, ctx),
                reason="user_abort",
            )
            return {"aborted": cancelled_count > 0, "key": key}
        from agentos.gateway.run_abort import abort_session_runs

        outcome = await abort_session_runs(
            task_runtime,
            key,
            session_manager=ctx.session_manager,
            source=_abort_cancel_source(params, ctx),
            runs=captured_runs,
        )
        if outcome.still_running:
            raise RpcHandlerError(
                ErrorCode.UNAVAILABLE,
                "The run was stopped, but some of its runs are still running.",
                details={
                    "code": ErrorDetailCode.ABORT_INCOMPLETE.value,
                    "key": key,
                    "aborted": outcome.aborted,
                    "children_aborted": outcome.children_aborted,
                    "still_running": outcome.still_running,
                },
                retryable=True,
            )
        # ``aborted`` lists the stopped run ids: truthy exactly when a run was
        # stopped, which is how callers have always read it.
        return {
            "aborted": outcome.aborted,
            "children_aborted": outcome.children_aborted,
            "key": key,
        }

    # Cancel running agent task via registry
    registry = get_agent_task_registry()
    task = registry.get(key)
    cancelled = registry.cancel(key)

    if (
        cancelled
        and task is not None
        and not getattr(task, "_agentos_started", True)
        and not getattr(task, "_agentos_terminal_emitted", False)
    ):
        setattr(task, "_agentos_terminal_emitted", True)
        await _emit_to_subscribers(ctx, key, "session.event.done", {"reason": "aborted"})

    return {"aborted": cancelled, "key": key}


async def _create_unsent_webchat_draft(ctx: RpcContext, key: str) -> Any:
    """Materialize the row for a WebUI draft session, or raise ``KeyError``.

    The WebUI mints a fresh ``agent:<id>:webchat:<suffix>`` key client-side
    (Cmd+Shift+O / ``/new``) and the row only appears on the first
    ``chat.send``. Patching a draft creates the same row as the first send.
    Other key shapes must already exist so a typo never creates a phantom row.
    """
    if not _is_ephemeral_webchat_session_key(key):
        raise KeyError(f"Session not found: {key}")
    # An agent's connection never starts a session by naming its key.
    await authorize_session_send(ctx, key, exists=False)
    get_or_create = getattr(ctx.session_manager, "get_or_create", None)
    if get_or_create is None:
        raise KeyError(f"Session not found: {key}")
    session, _created = await get_or_create(key, agent_id=parse_agent_id(key))
    return session


@_d.method("sessions.patch")
async def _handle_sessions_patch(params: dict | None, ctx: RpcContext) -> dict:
    key = _require_key(params)
    await authorize_session_access(ctx, key, write=True)

    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")

    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcUnavailableError("No session storage available")

    params = require_params_dict(params)
    _reject_retired_grouping(params)
    session = await storage.get_session(key)
    if session is None:
        session = await _create_unsent_webchat_draft(ctx, key)

    update_values: dict[str, Any] = {}
    field_map = {
        "displayName": "display_name",
        "model": "model",
        "thinkingLevel": "thinking_level",
        "metadata": "meta",
    }
    updated_fields: list[str] = []
    for field, attr in field_map.items():
        if field in params and hasattr(session, attr):
            value = params[field]
            # The display name is user-typed on every surface; funnel it
            # through the same normalizer ``sessions.rename`` uses so a
            # patch and a rename can never store different shapes.
            if field == "displayName":
                value = normalize_session_name(value)
            update_values[attr] = value
            updated_fields.append(field)

    if update_values:
        update = getattr(ctx.session_manager, "update", None)
        if update is not None:
            await update(key, **update_values)
        else:
            for attr, value in update_values.items():
                setattr(session, attr, value)
            upsert = getattr(storage, "upsert_session", None)
            if upsert is not None:
                await upsert(session)

    return {"key": key, "updated": updated_fields}


@_d.method("sessions.rename", CONTROL_AND_CHANNEL)
async def _handle_sessions_rename(params: dict | None, ctx: RpcContext) -> dict:
    """Set (or clear) a session's human-readable name.

    Unlike ``sessions.patch``, the key is resolved through
    :func:`_resolve_session_node`, so callers can rename by short session id
    or by the current name — the same targeting ``/resume`` and
    ``sessions show`` already accept. Passing an empty ``name`` clears the
    custom name and lets ``derived_title`` fall back to the short session id.
    """
    key = _require_key(params)
    params = require_params_dict(params)
    if "name" not in params and "displayName" not in params:
        raise ValueError("sessions.rename requires a 'name'")
    name = normalize_session_name(params.get("name", params.get("displayName")))

    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")

    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcUnavailableError("No session storage available")

    session = await storage.get_session(key)
    if session is None and _is_ephemeral_webchat_session_key(key):
        # An unsent WebUI draft (see ``sessions.patch``): the chip offers
        # rename before the first send has created the row.
        await authorize_session_access(ctx, key, write=True)
        session = await _create_unsent_webchat_draft(ctx, key)
    else:
        session = await _resolve_session_for(ctx, storage, key, write=True)
    resolved_key = str(getattr(session, "session_key", "") or key)
    previous = getattr(session, "display_name", None)

    update = getattr(ctx.session_manager, "update", None)
    upsert = getattr(storage, "upsert_session", None)
    if update is not None:
        await update(resolved_key, display_name=name)
    elif upsert is not None:
        session.display_name = name
        await upsert(session)
    else:
        # Neither persistence path exists — report it instead of returning a
        # success the caller's list view will immediately contradict.
        raise RpcHandlerError(
            "sessions.rename_unsupported",
            "Session storage cannot persist a rename",
        )

    # Other open clients (and the sidebar of the one that renamed) learn the
    # new name now instead of on their next list poll.
    await _emit_to_subscribers(
        ctx,
        resolved_key,
        "sessions.changed",
        build_sessions_changed_payload(
            resolved_key, "renamed", display_name=name, displayName=name
        ),
    )

    return {
        "key": resolved_key,
        "name": name,
        "displayName": name,
        "display_name": name,
        "previousName": previous,
        "previous_name": previous,
    }


def _transcript_to_provider_messages(transcript: list[Any]) -> list[dict[str, Any]]:
    """Convert transcript entries to the role/content dicts providers expect.

    Only user/assistant string turns are forwarded; system/tool entries and
    non-string content are dropped. Best-effort — mirrors the shape the
    provider's ``on_session_end`` extraction consumes.
    """
    messages: list[dict[str, Any]] = []
    for entry in transcript:
        role = getattr(entry, "role", None)
        content = getattr(entry, "content", None)
        if role in ("user", "assistant") and isinstance(content, str):
            messages.append({"role": role, "content": content})
    return messages


async def _notify_provider_session_boundary(
    ctx: RpcContext,
    *,
    agent_id: str,
    transcript: list[Any],
    new_session_id: str,
) -> None:
    """Notify the external memory provider of a session end + id rotation.

    Best-effort and fully guarded: no-op when no provider is configured for
    the agent (the common case). Called after the flush + ``apply_intent``
    rotation so the provider sees end-of-session before the switch, matching
    the hermes lifecycle. Failures are logged, never raised — a provider must
    not be able to fail a session reset.
    """
    turn_runner = getattr(ctx, "turn_runner", None)
    resolver = getattr(turn_runner, "_provider_manager_for", None)
    if not callable(resolver):
        return
    provider_manager = resolver(agent_id)
    if provider_manager is None:
        return
    try:
        await provider_manager.on_session_end(_transcript_to_provider_messages(transcript))
    except Exception as exc:  # noqa: BLE001 — provider must not fail reset
        log.warning("sessions.reset.provider_session_end_failed", error=str(exc))
    if new_session_id:
        try:
            await provider_manager.on_session_switch(new_session_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("sessions.reset.provider_session_switch_failed", error=str(exc))


def _lock_chat(key: str) -> None:
    """A chat that is reset or deleted locks for every browser that unlocked it.

    Before the work that resets it, so a turn still running asks at its next
    tool call (``chat_unlock.lock_chat``; the session layer calls it too).
    """
    from agentos.gateway.chat_unlock import lock_chat

    lock_chat(key)


@_d.method("sessions.reset", CONTROL_AND_CHANNEL)
async def _handle_sessions_reset(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Synchronous session reset.

    Sequence:
    1. Drain any in-flight turn task so the per-session lock is free.
    2. Acquire the per-session lock for the whole snapshot → flush → rotate
       window (prevents a late turn write after flush).
    3. Snapshot the transcript, execute the flush, then rotate via
       ``apply_intent(RESET_SAME_KEY)``.

    PR2-pre behavior: no flush, no ``flush_receipt`` field in the response.
    """
    from agentos.session.models import SessionIntent

    key = _require_key(params)
    await authorize_session_access(ctx, key, write=True)
    _lock_chat(key)

    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")

    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcUnavailableError("No session storage available")

    # An agent's connection resets the session the check allowed, nothing else:
    # its id is pinned here and compared again under the lock and in the very
    # call that rotates it (a session deleted and made again under the key in
    # between is someone else's).
    agent_reset = _recognized_agent(ctx)
    checked = await storage.get_session(key) if agent_reset else None
    checked_id = getattr(checked, "session_id", None)

    task_runtime = getattr(ctx, "task_runtime", None)
    # Drain MUST run before any branch that clears session state — including the
    # flush_service=None (kill-switch) path.  Skipping drain here would let a
    # still-running turn write its final message into the transcript *after*
    # apply_intent has rotated the session_id, producing an orphaned transcript
    # entry that is never flushed and never visible to the new session.
    # force=True does not bypass this: the operator wants a clean slate, not a
    # corrupted one.  drain() is idempotent when no task is running.
    if task_runtime is not None:
        await _drain_task_runtime_for_reset(task_runtime, key, source=_reset_cancel_source(ctx))
        # A team still working for the old conversation is stopped with it,
        # as Stop would: its results must not turn up in the new one.
        await _end_session_team(
            task_runtime,
            ctx.session_manager,
            key,
            source=_reset_cancel_source(ctx),
            reason="session_reset",
            op="reset",
        )

    force = bool((params or {}).get("force", False))

    registry = get_agent_task_registry()
    active = registry.get(key)
    if active is not None and not active.done():
        registry.cancel(key)
        try:
            await asyncio.wait_for(active, timeout=2.0)
        except TimeoutError:
            log.warning("sessions.reset.drain_timeout", session_key=key)
        except asyncio.CancelledError:
            log.debug("sessions.reset.drain_cancelled", session_key=key)
        except Exception as exc:  # noqa: BLE001
            log.warning("sessions.reset.drain_failed", session_key=key, error=str(exc))

    # A reset starts a fresh conversation: the goal belongs to the old one.
    goal_service = get_goal_service()
    if goal_service is not None:
        try:
            await goal_service.clear(key)
        except Exception as exc:  # noqa: BLE001
            log.warning("sessions.reset.goal_clear_failed", session_key=key, error=str(exc))

    # So does what a chat granted it: a mode ``/permissions`` set, approvals remembered
    # and "Allow for this session" on prompts still showing, from any surface's reset.
    from agentos.gateway.chat_permissions import forget_session

    forget_session(key)

    turn_runner = ctx.turn_runner
    lock = get_session_lock(turn_runner, key)

    async def _run_locked() -> dict[str, Any]:
        session = await storage.get_session(key)
        if session is None:
            raise KeyError(f"Session not found: {key}")
        if agent_reset:
            if session.session_id != checked_id:
                refuse_changed_session(ctx, key)
            # Again, now under the lock: the row may be another's by now, and a
            # deleted session's token no longer names it.
            await authorize_session_access(ctx, key, write=True)
        previous_session_id = session.session_id
        pinned: dict[str, Any] = {"expected_session_id": previous_session_id} if agent_reset else {}
        agent_id = normalize_agent_id(getattr(session, "agent_id", None) or "main")

        transcript = await ctx.session_manager.get_transcript(key)

        # Flush service unavailable (the default kill-switch path). Rather
        # than hard-fail a plain reset of a non-empty transcript, fall back
        # to a NON-destructive archive-then-rotate: the transcript is dumped
        # to disk and the session_id rotates, but the old rows are left in
        # storage so nothing is lost. This matches the "New Chat" button's
        # safety semantics — the reset always succeeds and data is preserved.
        #
        # A forced reset can destroy old transcript rows only when a durable
        # checkpoint receipt covers them. Without one, force=true still uses
        # the non-destructive archive rotation.
        if transcript and not force:
            checkpoint_safe = await _durable_receipt_allows_covered_destructive_compaction(
                storage,
                key,
                previous_session_id,
                transcript,
            )
            if checkpoint_safe:
                # A durable checkpoint already covers this transcript, so the
                # destructive rotation is safe even without the flush service.
                updated, rotated = await ctx.session_manager.apply_intent(
                    key,
                    SessionIntent.RESET_SAME_KEY,
                    **({**pinned, "create": False} if pinned else {}),
                )
                new_epoch = await _increment_and_emit_epoch(ctx, storage, key)
                await _notify_provider_session_boundary(
                    ctx,
                    agent_id=agent_id,
                    transcript=transcript,
                    new_session_id=updated.session_id,
                )
                return {
                    "key": key,
                    "reset": True,
                    "rotated": rotated,
                    "previous_session_id": previous_session_id,
                    "session_id": updated.session_id,
                    "epoch": new_epoch,
                    "reset_mode": "destructive_checkpoint_covered",
                }

            # No covering checkpoint: archive + rotate without deleting.
            updated = await ctx.session_manager.rotate_session_id_archive_only(key, **pinned)
            new_epoch = await _increment_and_emit_epoch(ctx, storage, key)
            await _notify_provider_session_boundary(
                ctx,
                agent_id=agent_id,
                transcript=transcript,
                new_session_id=updated.session_id,
            )
            return {
                "key": key,
                "reset": True,
                "rotated": True,
                "previous_session_id": previous_session_id,
                "session_id": updated.session_id,
                "epoch": new_epoch,
                "reset_mode": "archive_only",
                "message_count": len(transcript),
            }

        if transcript and force:
            # Still prefer the non-destructive archive rotation unless a
            # durable checkpoint receipt covers the transcript.
            checkpoint_safe = await _durable_receipt_allows_covered_destructive_compaction(
                storage,
                key,
                previous_session_id,
                transcript,
            )
            if not checkpoint_safe:
                updated = await ctx.session_manager.rotate_session_id_archive_only(key, **pinned)
                new_epoch = await _increment_and_emit_epoch(ctx, storage, key)
                await _notify_provider_session_boundary(
                    ctx,
                    agent_id=agent_id,
                    transcript=transcript,
                    new_session_id=updated.session_id,
                )
                return {
                    "key": key,
                    "reset": True,
                    "rotated": True,
                    "previous_session_id": previous_session_id,
                    "session_id": updated.session_id,
                    "epoch": new_epoch,
                    "reset_mode": "archive_only",
                    "message_count": len(transcript),
                }

        updated, rotated = await ctx.session_manager.apply_intent(
            key,
            SessionIntent.RESET_SAME_KEY,
            **({**pinned, "create": False} if pinned else {}),
        )
        new_epoch = await _increment_and_emit_epoch(ctx, storage, key)
        await _notify_provider_session_boundary(
            ctx,
            agent_id=agent_id,
            transcript=transcript,
            new_session_id=updated.session_id,
        )
        return {
            "key": key,
            "reset": True,
            "rotated": rotated,
            "previous_session_id": previous_session_id,
            "session_id": updated.session_id,
            "epoch": new_epoch,
        }

    from agentos.session.manager import SessionChangedError

    try:
        if lock is None:
            return await _run_locked()
        async with lock:
            return await _run_locked()
    except SessionChangedError:
        refuse_changed_session(ctx, key)


async def _increment_and_emit_epoch(
    ctx: RpcContext,
    storage: Any,
    session_key: str,
) -> int:
    """Atomically increment epoch and broadcast session.epoch_changed to WS subscribers.

    increment_epoch commits the UPDATE before returning, so new_epoch
    is durable before we attempt the WS emit.  If the emit fails the epoch is
    still committed — WS delivery is best-effort and the client will re-sync on
    reconnect.
    """
    increment_fn = getattr(storage, "increment_epoch", None)
    if not callable(increment_fn):
        return 0
    try:
        # Durable commit happens inside increment_epoch before it returns.
        new_epoch = int(await increment_fn(session_key))
    except Exception:
        log.warning("sessions.reset.epoch_increment_failed", session_key=session_key)
        return 0
    # Invalidate / update the in-process epoch cache so subsequent _emit_to_subscribers
    # calls read the new epoch without hitting the DB.
    session_manager = getattr(ctx, "session_manager", None)
    set_session_epoch(session_manager, session_key, new_epoch)
    # Emit after the storage commit — failure here is non-fatal; epoch is already
    # persisted and the client will re-sync on next reconnect.
    try:
        await _emit_to_subscribers(
            ctx,
            session_key,
            "session.epoch_changed",
            {"key": session_key, "epoch": new_epoch},
        )
    except Exception:
        log.warning(
            "sessions.reset.epoch_emit_failed",
            session_key=session_key,
            new_epoch=new_epoch,
        )
    return new_epoch


@_d.method("sessions.pin")
async def _handle_sessions_pin(params: dict | None, ctx: RpcContext) -> dict:
    """Pin a session to the top of the session lists, or unpin it.

    ``pinned`` defaults to ``true``; pass ``false`` to unpin. Like
    ``sessions.rename`` the key is resolved through
    :func:`_resolve_session_node`, so a short session id or the session's
    current name works as well as the full key. The pin is stored on the
    session row, so every client shows the same Pinned section.
    """
    key = _require_key(params)
    params = require_params_dict(params)
    pinned = params.get("pinned", True)
    if not isinstance(pinned, bool):
        raise ValueError("params.pinned must be a boolean")

    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")
    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcUnavailableError("No session storage available")

    session = await _resolve_session_for(ctx, storage, key, write=True)
    resolved_key = str(getattr(session, "session_key", "") or key)
    was_pinned = getattr(session, "pinned_at", None) is not None

    set_pinned = getattr(ctx.session_manager, "set_session_pinned", None)
    if set_pinned is None:
        # Report it instead of returning a success the caller's list view
        # will immediately contradict.
        raise RpcHandlerError(
            "sessions.pin_unsupported",
            "Session storage cannot persist a pin",
        )
    node = await set_pinned(resolved_key, pinned)
    pinned_at = getattr(node, "pinned_at", None)

    if was_pinned != pinned:
        await _emit_to_subscribers(
            ctx,
            resolved_key,
            "sessions.changed",
            build_sessions_changed_payload(
                resolved_key, "pinned" if pinned else "unpinned", pinned=pinned
            ),
        )

    return {
        "key": resolved_key,
        "pinned": pinned,
        "pinnedAt": pinned_at,
        "pinned_at": pinned_at,
        "changed": was_pinned != pinned,
    }


@_d.method("sessions.delete")
async def _handle_sessions_delete(params: dict | None, ctx: RpcContext) -> dict:
    """Delete one or more sessions. Accepts {key} for single or {keys} for bulk."""
    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")

    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcUnavailableError("No session storage available")

    # Support both single key and bulk keys
    keys: list[str] = []
    if isinstance(params, dict):
        if "keys" in params:
            keys = params["keys"]
        elif "key" in params:
            keys = [params["key"]]

    if not keys:
        raise ValueError("params.key or params.keys is required")
    # Every key first: one the caller may not delete refuses the whole call.
    for k in keys:
        await authorize_session_access(ctx, canonicalize_session_key(str(k)), write=True)

    task_runtime = getattr(ctx, "task_runtime", None)

    deleted: list[str] = []
    errors: list[str] = []
    for k in keys:
        try:
            # Runtime state and the task runtime are keyed by the canonical
            # form, the same one storage.delete_session normalizes to; evicting
            # the raw request key would miss every entry.
            canonical = canonicalize_session_key(k)
            _lock_chat(canonical)
            # Cancel first: an in-flight turn handler would otherwise keep
            # writing to a session whose rows are about to disappear, and it
            # could repopulate the runtime state evicted on the next line.
            # Best effort — a task runtime that fails to cancel must not turn
            # "Delete Chat" into an error and leave the session in place.
            if task_runtime is not None:
                try:
                    await _drain_task_runtime_for_session(
                        task_runtime,
                        canonical,
                        source="sessions_delete",
                        reason="session_deleted",
                        op="delete",
                    )
                except Exception:
                    log.warning("sessions.delete.task_cancel_failed", session_key=canonical)
                # Before the row goes: a subagent that waited for its children
                # still owes its parent its end, and whatever worked for the
                # session has nobody left to answer to.
                await _end_session_team(
                    task_runtime,
                    ctx.session_manager,
                    canonical,
                    source="sessions_delete",
                    reason="session_deleted",
                    op="delete",
                )
            evict_session_runtime_state(canonical)
            clear_session_epoch(ctx.session_manager, canonical)
            node = await _session_node_or_none(storage, canonical)
            await storage.delete_session(canonical)
            deleted.append(k)
            if node is not None:
                await _remove_session_index_document(ctx, node)
        except Exception as exc:
            errors.append(f"{k}: {exc}")

    return {"deleted": deleted, "errors": errors}


async def _session_node_or_none(storage: Any, session_key: str) -> Any | None:
    """The session row about to be deleted, read for its id and agent; best effort."""
    get_session = getattr(storage, "get_session", None)
    if not callable(get_session):
        return None
    try:
        return await get_session(session_key)
    except Exception:  # noqa: BLE001 - the delete itself must still run
        return None


async def _remove_session_index_document(ctx: RpcContext, node: Any) -> None:
    """Drop a deleted session's derived document from its agent's memory index.

    Only the index row goes: curated entries, notes and their origins stay,
    because deleting a conversation is not a request to unlearn it. Best
    effort -- the session is already deleted, so a failure here is logged and
    the next session-index sync removes the stale document anyway.
    """
    managers = getattr(ctx, "memory_managers", None) or {}
    agent_id = normalize_agent_id(getattr(node, "agent_id", None))
    manager = managers.get(agent_id)
    remove_file = getattr(getattr(manager, "store", None), "remove_file", None)
    if not callable(remove_file):
        return
    from agentos.memory.session_source import session_source_path

    path = session_source_path(node)
    try:
        await remove_file(path)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "sessions.delete.index_document_remove_failed",
            agent_id=agent_id,
            path=path,
            error=str(exc),
        )


async def _review_memory_before_manual_compaction(
    ctx: RpcContext, key: str, context_window_tokens: int
) -> None:
    """Give the session one memory review before a manual compaction.

    Runs before the session lock is taken: the review is a turn of this
    session and runs without that lock, like the periodic review. Bounded by
    the review timeout; whatever it does or fails to do, the compaction that
    follows is the same. Skipped (``nothing_to_compact``) when the compaction
    would summarise nothing, which is decided without a model call.
    """
    review = getattr(ctx.turn_runner, "review_memory_before_compaction", None)
    if not callable(review):
        return
    try:
        storage = get_session_storage(ctx.session_manager)
        session = await storage.get_session(key) if storage is not None else None
        if session is None:
            # Nothing to review; the compaction reports the missing session.
            return
        agent_id = getattr(session, "agent_id", None) or parse_agent_id(key)
        if await _manual_compaction_skip_reason(ctx, key, session, context_window_tokens):
            note = getattr(ctx.turn_runner, "note_compaction_without_review", None)
            if callable(note):
                from agentos.engine.pre_compaction_review import NOTHING_TO_COMPACT

                note(
                    session_key=key,
                    compaction="manual",
                    reason=NOTHING_TO_COMPACT,
                    agent_id=str(agent_id),
                )
            return
        result = review(agent_id=str(agent_id), session_key=key, compaction="manual")
        if inspect.isawaitable(result):
            await result
    except Exception as exc:  # noqa: BLE001 - the review never blocks compaction
        log.warning("sessions.contextCompact.review_failed", session_key=key, error=str(exc))


def _session_compaction_selector(ctx: RpcContext, key: str, session: Any) -> Any:
    """Use the chat agent's selector for both manual and overflow summaries."""
    from agentos.gateway.llm_runtime import agent_llm_runtime

    config = getattr(ctx, "config", None)
    selector = getattr(ctx, "provider_selector", None)
    if config is not None:
        _, selector = agent_llm_runtime(
            config, selector, _effective_agent_id_for_session(session, key)
        )
    return selector


def _session_compaction_config(ctx: RpcContext, key: str, session: Any) -> CompactionConfig:
    selector = _session_compaction_selector(ctx, key, session)
    model = effective_compaction_model(session)
    return build_compaction_config_from_provider(
        resolve_compaction_provider(selector, model),
        model_override=model,
        compaction_config=getattr(getattr(ctx, "config", None), "compaction", None),
    )


async def _manual_compaction_skip_reason(
    ctx: RpcContext, key: str, session: Any, context_window_tokens: int
) -> str | None:
    """The manual compaction's own no-model skip decision, made up front."""
    precheck = getattr(ctx.session_manager, "compaction_skip_reason", None)
    if not callable(precheck):
        return None
    try:
        config = _session_compaction_config(ctx, key, session)
        reason = await precheck(key, context_window_tokens, config)
    except Exception:  # noqa: BLE001 - an unknown outcome still gets its review
        return None
    return str(reason) if reason else None


@_d.method("sessions.contextCompact", CONTROL_AND_CHANNEL)
async def _handle_sessions_context_compact(params: dict | None, ctx: RpcContext) -> dict:
    key = _require_key(params)
    await authorize_session_access(ctx, key, write=True)
    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")

    context_window_tokens = _context_window_tokens(params, ctx)
    custom_instructions = (params or {}).get("instructions")
    if custom_instructions is not None and not isinstance(custom_instructions, str):
        raise RpcHandlerError(
            code="INVALID_PARAMS",
            message="instructions must be a string when provided.",
            details={"field": "instructions"},
        )
    turn_runner = ctx.turn_runner
    lock = get_session_lock(turn_runner, key)

    async def _publish_manual_compaction_event(**payload: Any) -> None:
        status = str(payload.get("status") or "")
        reason = payload.get("reason") or payload.get("skip_reason")
        event_payload = {
            "source": "manual",
            "phase": "manual",
            "context_window_tokens": context_window_tokens,
            **compaction_effect_payload(
                status=status,
                source="manual",
                reason=str(reason) if reason is not None else None,
                user_visible=True,
            ),
            **payload,
        }
        notify_compaction(key, notify_listeners=False, **event_payload)
        await _emit_to_subscribers(
            ctx,
            key,
            "session.event.compaction",
            dict(event_payload),
        )

    async def _run_locked() -> dict[str, Any]:
        # No flush runs any more, so compaction never waits on a receipt.
        flush_receipt_status = "not_required"
        compaction_id = new_compaction_id()
        storage = get_session_storage(ctx.session_manager)
        session = None
        if storage is not None:
            session = await storage.get_session(key)
            if session is None:
                if _is_ephemeral_webchat_session_key(key):
                    await _publish_manual_compaction_event(
                        status="started",
                        **compaction_lifecycle_payload(
                            compaction_id,
                            COMPACTION_TRIGGERED_EVENT,
                        ),
                    )
                    await _publish_manual_compaction_event(
                        status="skipped",
                        reason="empty_ephemeral_webchat_session",
                        **compaction_lifecycle_payload(
                            compaction_id,
                            COMPACTION_TRIGGERED_EVENT,
                        ),
                    )
                    return {
                        "key": key,
                        "compacted": False,
                        "status": "skipped",
                        "reason": "empty_ephemeral_webchat_session",
                        "skip_reason": "empty_ephemeral_webchat_session",
                        "applied": False,
                        "durability": "none",
                        "user_visible": True,
                        "mode": "summary",
                        "summary_len": 0,
                        "summary_source": "none",
                        "context_window_tokens": context_window_tokens,
                        "tokens_before": 0,
                        "tokens_after": 0,
                        "remaining_budget_tokens": context_window_tokens,
                        "removed_count": 0,
                        "kept_count": 0,
                        "chunk_count": 0,
                        "coverage_status": "unknown",
                        "missing_obligation_count": 0,
                        "critical_carry_forward_count": 0,
                        "state_kind": "text",
                    }
                raise KeyError(f"Session not found: {key}")
        await _publish_manual_compaction_event(
            status="started",
            **compaction_lifecycle_payload(compaction_id, COMPACTION_TRIGGERED_EVENT),
        )
        try:
            compaction_config = _session_compaction_config(ctx, key, session)

            chunk_count = 0
            coverage_status = "unknown"
            missing_obligation_count = 0
            critical_carry_forward_count = 0
            state_kind = "text"
            skip_reason = ""
            compact_with_result = getattr(ctx.session_manager, "compact_with_result", None)
            if callable(compact_with_result):
                compact_kwargs: dict[str, Any] = {
                    "custom_instructions": custom_instructions,
                }
                if accepts_keyword_arg(compact_with_result, "flush_receipt_status"):
                    compact_kwargs["flush_receipt_status"] = flush_receipt_status
                result = await compact_with_result(
                    key,
                    context_window_tokens,
                    compaction_config,
                    **compact_kwargs,
                )
                summary = getattr(result, "summary", "") or ""
                removed_count = int(getattr(result, "removed_count", 0) or 0)
                summary_source = getattr(result, "summary_source", "unknown") or "unknown"
                kept_count = len(getattr(result, "kept_entries", []) or [])
                tokens_before = int(getattr(result, "tokens_before", 0) or 0)
                tokens_after = int(getattr(result, "tokens_after", 0) or 0)
                remaining_budget_tokens = int(getattr(result, "remaining_budget_tokens", 0) or 0)
                chunk_count = int(getattr(result, "chunks_processed", 0) or 0)
                coverage_status = str(getattr(result, "coverage_status", "unknown") or "unknown")
                skip_reason = str(getattr(result, "skip_reason", "") or "")
                missing_obligation_count = len(getattr(result, "missing_obligations", None) or [])
                critical_carry_forward_count = len(
                    getattr(result, "critical_carry_forward", None) or []
                )
                state_kind = str(getattr(result, "summary_format", "text") or "text")
                if removed_count > 0 and summary:
                    for event in (
                        COMPACTION_CHUNK_SUMMARIZED_EVENT,
                        COMPACTION_SUMMARY_VERIFIED_EVENT,
                    ):
                        observed_payload = compaction_lifecycle_payload(compaction_id, event)
                        observed_payload.update(compaction_result_payload(result))
                        await _publish_manual_compaction_event(
                            status="observed",
                            **observed_payload,
                        )
            else:
                compact = ctx.session_manager.compact
                summary = await call_compact_with_optional_config(
                    compact,
                    key,
                    context_window_tokens,
                    compaction_config,
                )
                removed_count = 1 if summary else 0
                summary_source = "unknown"
                skip_reason = "" if summary else "empty_summary"
                kept_count = 0
                tokens_before = 0
                tokens_after = 0
                remaining_budget_tokens = 0
        except asyncio.CancelledError:
            await _publish_manual_compaction_event(
                status="cancelled",
                message="Compaction was cancelled.",
                **compaction_lifecycle_payload(compaction_id, COMPACTION_TRIGGERED_EVENT),
            )
            raise
        except Exception as exc:
            await _publish_manual_compaction_event(
                status="failed",
                message=str(exc),
                **compaction_lifecycle_payload(compaction_id, COMPACTION_TRIGGERED_EVENT),
            )
            raise
        payload = {
            "key": key,
            "compacted": removed_count > 0,
            "applied": removed_count > 0,
            "durability": "durable" if removed_count > 0 else "none",
            "user_visible": True,
            "mode": "summary",
            "summary_len": len(summary),
            "summary_source": summary_source,
            "context_window_tokens": context_window_tokens,
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
            "remaining_budget_tokens": remaining_budget_tokens,
            "removed_count": removed_count,
            "kept_count": kept_count,
            "chunk_count": chunk_count,
            "coverage_status": coverage_status,
            "missing_obligation_count": missing_obligation_count,
            "critical_carry_forward_count": critical_carry_forward_count,
            "state_kind": state_kind,
        }
        if not removed_count:
            payload["skip_reason"] = skip_reason or "empty_summary"
            payload["reason"] = payload["skip_reason"]
        final_event = (
            COMPACTION_PERSISTED_EVENT if removed_count > 0 else COMPACTION_TRIGGERED_EVENT
        )
        final_lifecycle_payload = compaction_lifecycle_payload(compaction_id, final_event)
        final_lifecycle_payload.pop("coverage_status", None)
        final_status = "completed" if removed_count > 0 else "skipped"
        final_payload: dict[str, Any] = {}
        if removed_count <= 0:
            final_payload["reason"] = skip_reason or "empty_summary"
        await _publish_manual_compaction_event(
            status=final_status,
            **final_payload,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            remaining_budget_tokens=remaining_budget_tokens,
            removed_count=removed_count,
            kept_count=kept_count,
            chunk_count=chunk_count,
            coverage_status=coverage_status,
            missing_obligation_count=missing_obligation_count,
            critical_carry_forward_count=critical_carry_forward_count,
            state_kind=state_kind,
            summary_len=len(summary),
            summary_source=summary_source,
            flush_receipt_status=flush_receipt_status,
            **final_lifecycle_payload,
        )
        return payload

    await _review_memory_before_manual_compaction(ctx, key, context_window_tokens)
    if lock is None:
        return await _run_locked()
    async with lock:
        return await _run_locked()


@_d.method("sessions.compact")
async def _handle_sessions_compact(params: dict | None, ctx: RpcContext) -> dict:
    return cast(dict, await _handle_sessions_context_compact(params, ctx))


@_d.method("sessions.truncate")
async def _handle_sessions_truncate(params: dict | None, ctx: RpcContext) -> dict:

    key = _require_key(params)
    await authorize_session_access(ctx, key, write=True)
    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")

    max_messages = _require_max_messages(params)
    force = bool((params or {}).get("force", False))

    turn_runner = ctx.turn_runner
    lock = get_session_lock(turn_runner, key)

    async def _run_locked() -> dict[str, Any]:
        storage = get_session_storage(ctx.session_manager)
        session = None
        if storage is not None:
            session = await storage.get_session(key)
        previous_session_id = getattr(session, "session_id", None) if session else None

        # Fail-closed: refuse to truncate a non-empty transcript without
        # an explicit force override. Empty transcripts are safe to truncate.
        transcript = await ctx.session_manager.get_transcript(key)
        if transcript and not force:
            checkpoint_safe = (
                storage is not None
                and await _durable_receipt_allows_covered_destructive_compaction(
                    storage,
                    key,
                    previous_session_id,
                    _truncate_checkpoint_scope_entries(transcript, max_messages),
                )
            )
            if not checkpoint_safe:
                raise RpcHandlerError(
                    code="flush_unavailable",
                    message=(
                        "Truncate aborted: flush service is unavailable and "
                        "the transcript is non-empty. Re-run with force=true "
                        "to truncate without backup."
                    ),
                    details={
                        "key": key,
                        "session_id": previous_session_id,
                        "reason": "flush_service_disabled",
                        "message_count": len(transcript),
                    },
                )
        result = await ctx.session_manager.truncate(key, max_messages=max_messages)
        payload = {
            "key": key,
            "compacted": result["truncated"],
            "mode": "truncate",
            "before_count": result["before_count"],
            "after_count": result["after_count"],
        }
        return payload

    if lock is None:
        return await _run_locked()
    async with lock:
        return await _run_locked()


@_d.method("sessions.subscribe")
async def _handle_sessions_subscribe(params: dict | None, ctx: RpcContext) -> None:
    subscription_mgr = getattr(ctx, "subscription_manager", None)
    if subscription_mgr is not None:
        # A recognized agent's connection gets the lifecycle of the sessions
        # it may read only, checked at delivery (``session_read_access``).
        scope = subscription_scope(ctx)
        if scope is None:
            subscription_mgr.subscribe_sessions(ctx.conn_id)
        else:
            subscription_mgr.subscribe_sessions(ctx.conn_id, scope=scope)
    return None


@_d.method("sessions.unsubscribe")
async def _handle_sessions_unsubscribe(params: dict | None, ctx: RpcContext) -> None:
    subscription_mgr = getattr(ctx, "subscription_manager", None)
    if subscription_mgr is not None:
        subscription_mgr.unsubscribe_sessions(ctx.conn_id)
    return None


@_d.method("sessions.messages.subscribe")
async def _handle_sessions_messages_subscribe(params: dict | None, ctx: RpcContext) -> dict:
    key = _require_key(params)
    # Before anything is registered or replayed.
    await authorize_session_access(ctx, key)
    subscription_mgr = getattr(ctx, "subscription_manager", None)
    if subscription_mgr is not None:
        scope = subscription_scope(ctx)
        if scope is None:
            subscription_mgr.subscribe_messages(ctx.conn_id, key)
        else:
            subscription_mgr.subscribe_messages(ctx.conn_id, key, scope=scope)

    replay = get_session_streams().replay(key, _optional_stream_seq(params))
    replayed_count = 0
    if subscription_mgr is not None and replay.events:
        from agentos.gateway.websocket import get_registry

        conn = get_registry().get(ctx.conn_id)
        if conn is not None:
            for event in replay.events:
                await conn.send_event(
                    event.event_name,
                    event.payload,
                    meta={"replayed": True},
                )
                replayed_count += 1

    storage = get_session_storage(getattr(ctx, "session_manager", None))
    task_rows = await _list_task_rows(ctx, storage, key)
    task_state = _task_state_summary(task_rows)

    return {
        "subscribed": subscription_mgr is not None,
        "key": key,
        "current_stream_seq": replay.current_stream_seq,
        "replay_complete": replay.replay_complete,
        "replay_gap_reason": replay.gap_reason,
        "replayed_count": replayed_count,
        **task_state,
        # Authoritative: ``None`` means nothing runs, so a client drops any
        # live view it reconstructed; an object is what the run said so far.
        "in_flight_run": get_session_streams().in_flight_snapshot(
            key, active_task=task_state.get("active_task")
        ),
    }


async def session_in_flight_run(ctx: RpcContext, session_key: str) -> dict[str, Any] | None:
    """``in_flight_run`` for ``session_key`` (see ``sessions.messages.subscribe``)."""
    storage = get_session_storage(getattr(ctx, "session_manager", None))
    task_state = _task_state_summary(await _list_task_rows(ctx, storage, session_key))
    return get_session_streams().in_flight_snapshot(
        session_key, active_task=task_state.get("active_task")
    )


@_d.method("sessions.messages.unsubscribe")
async def _handle_sessions_messages_unsubscribe(params: dict | None, ctx: RpcContext) -> None:
    key = _require_key(params)
    subscription_mgr = getattr(ctx, "subscription_manager", None)
    if subscription_mgr is not None:
        subscription_mgr.unsubscribe_messages(ctx.conn_id, key)
    return None


# A preview is 120 characters of the last message, so it reads a bounded tail
# instead of deserializing the whole history of every listed session. The
# second window is the fallback for a tail that is all tool traffic.
_PREVIEW_TRANSCRIPT_WINDOWS = (10, 50)


def _preview_snippet(transcript: list[Any]) -> str:
    """Return the last user/assistant message text, truncated for display."""

    for entry in reversed(transcript):
        if entry.role in ("user", "assistant") and entry.content:
            return str(entry.content)[:120]
    return ""


async def _preview_last_message(storage: Any, session_id: str) -> str:
    get_recent = getattr(storage, "get_recent_transcript", None)
    if not callable(get_recent):
        # Storage without a tail query keeps the old full read rather than
        # losing the preview entirely.
        return _preview_snippet(await storage.get_transcript(session_id, limit=-1))
    for window in _PREVIEW_TRANSCRIPT_WINDOWS:
        transcript = await get_recent(session_id, window)
        snippet = _preview_snippet(transcript)
        if snippet or len(transcript) < window:
            return snippet
    return ""


@_d.method("sessions.preview")
async def _handle_sessions_preview(params: dict | None, ctx: RpcContext) -> dict:
    keys = (params or {}).get("keys")
    limit = (params or {}).get("limit", 50)
    now_ms = int(time.time() * 1000)

    if ctx.session_manager is None:
        return {"ts": now_ms, "previews": []}

    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        return {"ts": now_ms, "previews": []}

    visible = await agent_visible_session_rows(ctx)
    if keys:
        sessions = []
        for k in keys:
            # A session a recognized agent may not read is left out, as a
            # missing one is.
            if visible is not None and not await may_access_session(ctx, str(k)):
                continue
            s = await storage.get_session(k)
            if s is not None:
                sessions.append(s)
    elif visible is not None:
        sessions = _visible_session_rows(visible, None, limit)
    else:
        sessions = await storage.list_sessions(limit=limit)

    previews = []
    for s in sessions:
        title = (
            getattr(s, "display_name", None)
            or getattr(s, "derived_title", None)
            or s.session_id[:8]
        )
        last_msg = ""
        try:
            last_msg = await _preview_last_message(storage, s.session_id)
        except Exception:
            pass
        previews.append(
            {
                "key": s.session_key,
                "title": title,
                "lastMessage": last_msg,
                "updatedAt": getattr(s, "updated_at", now_ms),
            }
        )

    return {"ts": now_ms, "previews": previews}


#: Entries read from the end of a session for its unanswered question: the
#: question ends its turn, so it sits in the newest assistant entry.
_QUESTION_TAIL_ENTRIES = 10
_QUESTIONS_DEFAULT_LIMIT = 100
_QUESTIONS_MAX_LIMIT = 500


def _pending_question(transcript: list[Any]) -> dict[str, Any] | None:
    """The ``ask_user`` question a session's transcript ends on, if any.

    ``ask_user`` ends the turn and the answer is the next user message, so a
    question is still open when the newest user/assistant entry is the
    assistant entry that presented it.
    """
    from agentos.ask_user import ASK_USER_TOOL_NAME, questions_from_tool_result

    for entry in reversed(transcript):
        if entry.role == "user":
            return None
        if entry.role != "assistant":
            continue
        for segment in reversed(entry.tool_calls or []):
            if not isinstance(segment, dict) or segment.get("type") != "tool_result":
                continue
            name = segment.get("name") or segment.get("tool_name")
            if name != ASK_USER_TOOL_NAME:
                continue
            questions = questions_from_tool_result(name, segment.get("result"))
            if questions:
                return {
                    "questions": questions,
                    "toolUseId": segment.get("tool_use_id"),
                    # Milliseconds since the epoch, like every transcript time.
                    "askedAt": getattr(entry, "created_at", None),
                }
        return None
    return None


@_d.method("sessions.questions")
async def _handle_sessions_questions(params: dict | None, ctx: RpcContext) -> dict:
    """Unanswered ``ask_user`` questions of the most recently updated sessions.

    A client that connects (or reloads) after a question was asked has seen
    no frame for it; this lets it list them without opening each session.
    ``limit`` bounds how many sessions are read (default 100, at most 500).
    """
    try:
        limit = int((params or {}).get("limit", _QUESTIONS_DEFAULT_LIMIT))
    except (TypeError, ValueError):
        limit = _QUESTIONS_DEFAULT_LIMIT
    limit = max(1, min(limit, _QUESTIONS_MAX_LIMIT))
    storage = get_session_storage(getattr(ctx, "session_manager", None))
    if storage is None:
        return {"questions": []}
    get_recent = getattr(storage, "get_recent_transcript", None)
    if not callable(get_recent):
        return {"questions": []}
    questions: list[dict[str, Any]] = []
    visible = await agent_visible_session_rows(ctx)
    sessions = (
        await storage.list_sessions(limit=limit)
        if visible is None
        else _visible_session_rows(visible, None, limit)
    )
    for session in sessions:
        try:
            tail = await get_recent(session.session_id, _QUESTION_TAIL_ENTRIES)
        except Exception:
            log.warning("sessions.questions_tail_failed", session_key=session.session_key)
            continue
        pending = _pending_question(tail)
        if pending is None:
            continue
        questions.append({"key": session.session_key, **pending})
    return {"questions": questions}


@_d.method("sessions.resolve")
async def _handle_sessions_resolve(params: dict | None, ctx: RpcContext) -> dict:
    key = _require_key(params)

    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")

    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcUnavailableError("No session storage available")

    session = await _resolve_session_for(ctx, storage, key)

    return {
        "session_key": session.session_key,
        "session_id": session.session_id,
        "status": session.status,
        "agent_id": session.agent_id,
        "model": getattr(session, "model", None),
        "display_name": getattr(session, "display_name", None),
        "displayName": getattr(session, "display_name", None),
        "lifecycle": str(getattr(session, "lifecycle", None) or "open"),
        "pinned": getattr(session, "pinned_at", None) is not None,
        "router_hold_tier": _router_hold_tier_for_session(ctx, session.session_key),
        "created_at": session.created_at,
        "updated_at": session.updated_at,
    }


def _router_hold_tier_for_session(ctx: RpcContext, session_key: str) -> str | None:
    """Return the active Pilot Router tier hold for a session, if any.

    Reads the same in-memory ``RouterControlHoldStore`` the
    ``router.hold.set`` / ``router.hold.clear`` RPCs mutate so the CLI
    can render an active tier pin in its bottom toolbar after resuming a
    session. Returns ``None`` when the router is disabled or no hold is
    active (mirrors ``rpc_router._router_state``'s availability rules).
    """
    runner = getattr(ctx, "turn_runner", None)
    store = getattr(runner, "router_control_hold_store", None)
    if store is None:
        return None
    cfg = getattr(runner, "router_control_config", None)
    if cfg is None or not getattr(cfg, "enabled", False):
        return None
    try:
        hold = store.get_valid(session_key)
    except Exception:  # noqa: BLE001 - best-effort sidebar; never block resolve
        return None
    if hold is None:
        return None
    tier = getattr(hold, "tier", None)
    return tier if isinstance(tier, str) and tier else None
