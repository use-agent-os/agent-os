"""Cron domain RPC handlers (Tier 2)."""

from __future__ import annotations

import asyncio
import shlex
from dataclasses import asdict
from typing import Any, TypeGuard

from agentos.gateway.agent_surface import agent_binding, recognized_agent
from agentos.gateway.idempotency import run_idempotent
from agentos.gateway.protocol import ErrorCode
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    RpcUnavailableError,
    get_dispatcher,
)
from agentos.gateway.session_read_access import (
    authorize_session_access,
    binding_agent_id,
    may_access_session,
)
from agentos.permission_modes import public_mode_name
from agentos.permissions import (
    CRON_REQUESTER_KEY,
    configured_cron_default_elevated,
    configured_default_elevated,
    cron_acp_grants_more,
    cron_dev_grants,
    cron_missing_grants,
    cron_tool_policy_acp,
    cron_tool_policy_delegation,
    cron_tool_policy_elevated,
    default_cron_elevation,
    normalize_cron_acp,
    normalize_cron_delegation,
    normalize_cron_elevated,
)
from agentos.scheduler.delivery_targets import validate_channel_target
from agentos.scheduler.payloads import (
    AGENT_TURN_KIND,
    REMINDER_KIND,
    SCRIPT_KIND,
    SYSTEM_EVENT_KIND,
    make_agent_turn_payload,
    make_reminder_payload,
    make_script_payload,
    make_system_event_payload,
    payload_agent_id,
    payload_args,
    payload_kind,
    payload_script,
    payload_text,
    payload_workdir,
)
from agentos.scheduler.schedule_normalizer import (
    coerce_schedule,
    coerce_schedule_from_params,
)
from agentos.scheduler.scripts import normalize_script_value, validate_script_path
from agentos.scheduler.types import (
    CRON_SUMMARY_PREVIEW_CHARS,
    DeliveryConfig,
    DeliveryMode,
    FailureDestination,
    ReplyTargetSnapshot,
    ScheduleKind,
    SessionTarget,
    job_health,
    normalize_concurrency,
    preview_summary,
    run_status,
)
from agentos.session.keys import normalize_agent_id
from agentos.tools.policy_config import normalize_tool_profile

_d = get_dispatcher()


def _require_scheduler(ctx: RpcContext) -> Any:
    scheduler = getattr(ctx, "cron_scheduler", None)
    if scheduler is None:
        raise RpcUnavailableError("Cron scheduler is not available")
    return scheduler


def _job_to_wire(j: Any) -> dict[str, Any]:
    """Map internal CronJob (dataclass or dict) to the wire format the Cron UI expects."""
    d = asdict(j) if hasattr(j, "__dataclass_fields__") else dict(j)
    status = d.get("status", "pending")
    # Normalise status enum to string
    status_str = status.value if hasattr(status, "value") else str(status)
    payload = d.get("payload") or {}
    session_target = str(d.get("session_target", "isolated"))
    wake_mode = d.get("wake_mode", "now")
    wake_mode_str = wake_mode.value if hasattr(wake_mode, "value") else str(wake_mode)
    raw_delivery = d.get("delivery")
    # Webhook delivery is permitted for any sessionTarget (including main); only
    # channel/announce modes are suppressed for main because the heartbeat
    # pipeline handles routing there. Suppressing webhook for main caused
    # round-trip data loss on read-back. A job without a route is shown as it
    # is too: it may still have a failure destination, which is valid for main.
    if session_target == "main" and raw_delivery is not None:
        if isinstance(raw_delivery, dict):
            mode_value = raw_delivery.get("mode") or ""
        else:
            mode_attr = getattr(raw_delivery, "mode", None)
            mode_value = getattr(mode_attr, "value", "") or str(mode_attr or "")
        mode_norm = mode_value.strip().lower() if isinstance(mode_value, str) else ""
        delivery = raw_delivery if mode_norm in ("webhook", "none") else None
    else:
        delivery = raw_delivery
    text = payload_text(payload, session_target)
    kind = payload_kind(payload, session_target)
    schedule_kind_value = d.get("schedule_kind", "cron")
    schedule_kind_str = (
        schedule_kind_value.value
        if hasattr(schedule_kind_value, "value")
        else str(schedule_kind_value)
    )
    # What a run gets: only the job's own elevation. The gateway's turn path
    # never applies cron_default_mode, so a job without one runs unelevated.
    effective_elevated = cron_tool_policy_elevated(d.get("tool_policy"))

    return {  # noqa: PIE810 — wire schema favors flat literal dict
        "id": d.get("id"),
        "name": d.get("name", ""),
        # Always serve the normalized expression so the WebUI cron editor can
        # parse it as a 5-field cron. Historical raw text lives in scheduleRaw.
        "expression": d.get("cron_expr", "") or "",
        "prompt": text,
        "message": text,
        "text": text,
        "payloadKind": kind,
        # A script job's file (and an agent turn's optional pre-run collector),
        # emitted for every kind so the UI reads one shape.
        "script": payload_script(payload),
        "workdir": payload_workdir(payload),
        "scriptArgs": payload_args(payload),
        "agentId": payload_agent_id(payload, "main"),
        "status": status_str,
        "enabled": (
            bool(d.get("enabled", True)) and status_str not in ("paused", "disabled", "deleted")
        ),
        "next_run": _iso(d.get("next_run_at")),
        "last_run": _iso(d.get("last_run_at")),
        "lastResult": d.get("last_error"),
        "last_status": (
            "error" if d.get("last_error") else ("ok" if d.get("last_run_at") else None)
        ),
        "lastStatus": (  # same value for camelCase consumers
            "error" if d.get("last_error") else ("ok" if d.get("last_run_at") else None)
        ),
        "run_count": d.get("run_count", 0),
        "error_count": d.get("error_count", 0),
        "created_at": _iso(d.get("created_at")),
        "creatorSessionKey": d.get("creator_session_key", "") or "",
        "createdFrom": d.get("creator_session_key", "") or "",
        "schedule_kind": schedule_kind_str,
        "scheduleKind": schedule_kind_str,
        "schedule_raw": d.get("schedule_raw", ""),
        "scheduleRaw": d.get("schedule_raw", ""),
        "tz": d.get("tz", "") or "",
        "session_target": session_target,
        "sessionTarget": session_target,
        "targetSessionKey": d.get("session_key", ""),
        "originSessionKey": d.get("origin_session_key", ""),
        "timeout_seconds": d.get("timeout_seconds", 600),
        "wakeMode": wake_mode_str,
        "consecutive_errors": d.get("consecutive_errors", 0),
        # Contract shared with the console's schedule view: the failure
        # streak, the last finished run's error, and the degraded flag.
        "health": job_health(d.get("consecutive_errors", 0), d.get("last_error")),
        "concurrency": _concurrency_to_wire(d.get("concurrency")),
        "delivery": _delivery_to_wire(delivery),
        "toolPolicy": _tool_policy_to_wire(d.get("tool_policy")),
        # Elevation lives inside tool_policy on the job, but it is toggled
        # independently of allow/deny, so it gets its own top-level wire field.
        "elevated": cron_tool_policy_elevated(d.get("tool_policy")),
        "effectiveElevated": effective_elevated,
        # The same value under the name every UI shows (ask | auto | bypass);
        # null when the job has no mode of its own.
        "permissionMode": public_mode_name(effective_elevated),
        # Whether the job's turn may start subagents and wait for them.
        "delegation": cron_tool_policy_delegation(d.get("tool_policy")),
        # The coding harnesses the job's run may start, and their fixed
        # permission mode; null when the job has no such grant.
        "acp": cron_tool_policy_acp(d.get("tool_policy")),
        # What an agent_turn job cannot do with the grants it has (it still runs
        # and reports success); empty for the other kinds.
        "missingGrants": cron_missing_grants(d.get("tool_policy"), kind),
    }


def _concurrency_to_wire(value: Any) -> str:
    try:
        return normalize_concurrency(value).value
    except ValueError:
        return "forbid"


def _concurrency_from_params(params: dict[str, Any]) -> str:
    """Validated ``concurrency`` param; a bad value is a clear ValueError."""
    return normalize_concurrency(params.get("concurrency")).value


def _failure_destination_to_wire(fd: Any) -> dict[str, Any] | None:
    if fd is None:
        return None
    if isinstance(fd, dict):
        return {
            "mode": fd.get("mode", "none"),
            "channelName": fd.get("channel_name", ""),
            "channelId": fd.get("channel_id", ""),
            "accountId": fd.get("account_id", ""),
            "webhookUrl": fd.get("webhook_url", "") or "",
        }
    mode = getattr(fd, "mode", None)
    mode_str = getattr(mode, "value", str(mode)) if mode is not None else "none"
    return {
        "mode": mode_str,
        "channelName": getattr(fd, "channel_name", ""),
        "channelId": getattr(fd, "channel_id", ""),
        "accountId": getattr(fd, "account_id", ""),
        "webhookUrl": getattr(fd, "webhook_url", "") or "",
    }


def _delivery_to_wire(delivery: Any) -> dict[str, Any]:
    if delivery is None:
        return {"mode": "none"}
    if isinstance(delivery, dict):
        return {
            "mode": delivery.get("mode", "none"),
            "channelName": delivery.get("channel_name", ""),
            "channelId": delivery.get("channel_id", ""),
            "accountId": delivery.get("account_id", ""),
            "threadId": delivery.get("thread_id", ""),
            "webhookUrl": delivery.get("webhook_url", "") or "",
            "bestEffort": bool(delivery.get("best_effort", False)),
            "failureDestination": _failure_destination_to_wire(delivery.get("failure_destination")),
        }
    return {
        "mode": (
            getattr(delivery.mode, "value", str(delivery.mode))
            if hasattr(delivery, "mode")
            else "none"
        ),
        "channelName": getattr(delivery, "channel_name", ""),
        "channelId": getattr(delivery, "channel_id", ""),
        "accountId": getattr(delivery, "account_id", ""),
        "threadId": getattr(delivery, "thread_id", ""),
        "webhookUrl": getattr(delivery, "webhook_url", "") or "",
        "bestEffort": bool(getattr(delivery, "best_effort", False)),
        "failureDestination": _failure_destination_to_wire(
            getattr(delivery, "failure_destination", None)
        ),
    }


def _as_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple, set, frozenset)):
        return [str(item) for item in value if str(item).strip()]
    raise ValueError("toolPolicy list fields must be strings or arrays")


def _normalize_tool_policy(raw: Any, *, strict: bool = False) -> dict[str, Any]:
    """Shape a tool policy for storage (``strict``) or for display.

    Only the write direction rejects an unknown ``profile``. Rows carrying one
    already exist — that is what this validation was added to stop — and the
    read direction has to render them, or ``cron list`` would die on the bad job
    and leave no way to find the id and delete it.
    """

    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("toolPolicy must be an object")
    result: dict[str, Any] = {}
    if "profile" in raw:
        profile = raw.get("profile")
        if strict:
            result["profile"] = normalize_tool_profile(profile)
        else:
            result["profile"] = None if profile is None else str(profile)
    for key in ("allow", "deny"):
        if key in raw:
            result[key] = _as_string_list(raw.get(key))
    if "alsoAllow" in raw or "also_allow" in raw:
        result["also_allow"] = _as_string_list(raw.get("alsoAllow", raw.get("also_allow")))
    if "elevated" in raw:
        mode = normalize_cron_elevated(raw.get("elevated"))
        if mode is not None:
            result["elevated"] = mode
    if "delegation" in raw:
        delegation = raw.get("delegation")
        # Strict on the way in; a stored row is only ever read as on or off.
        enabled = normalize_cron_delegation(delegation) if strict else delegation is True
        if enabled:
            result["delegation"] = True
    if "acp" in raw:
        grant = normalize_cron_acp(raw.get("acp")) if strict else cron_tool_policy_acp(raw)
        if grant is not None:
            result["acp"] = grant
    return result


def _expand_permission_mode(
    params: dict[str, Any], *, default_elevated: str | None = None, updating: bool = False
) -> dict[str, Any]:
    """*params* with ``permissionMode`` (ask | auto | bypass) turned into ``elevated``.

    ``permissionMode`` is the public name every UI sends; ``elevated`` is the token
    the job stores. ``"default"`` (or empty) names no mode: a new job then gets the
    owner's (``cron.add`` fills it in), and an existing one is set back to it
    (*default_elevated*, the owner's mode capped at Auto).
    """
    if "permissionMode" not in params:
        return params
    expanded = {k: v for k, v in params.items() if k != "permissionMode"}
    raw = params.get("permissionMode")
    if raw in (None, "", "default"):
        if updating:
            expanded["elevated"] = default_elevated or False
    else:
        from agentos.permission_modes import elevation_from_public

        expanded["elevated"] = elevation_from_public(raw)
    return expanded


def _expand_dev(params: dict[str, Any], ctx: RpcContext) -> dict[str, Any]:
    """*params* with ``dev: true`` spelled out as the three grants it stands for.

    ``elevated``, ``delegation`` and ``acp`` (every harness installed here,
    ``approve-all``), each only where the caller did not send that key itself. The
    expanded grants then pass the same owner-only gate as grants sent one by one.
    """
    if "dev" not in params:
        return params
    expanded = {k: v for k, v in params.items() if k != "dev"}
    if params.get("dev") is not True:
        if params.get("dev") in (False, None):
            return expanded
        raise ValueError("dev must be true or false")
    from agentos.tools.job_grants import installed_harnesses

    raw_policy = params.get("toolPolicy", params.get("tool_policy"))
    given = {**(raw_policy if isinstance(raw_policy, dict) else {}), **expanded}
    expanded.update(cron_dev_grants(given, installed_harnesses(ctx.config)))
    return expanded


def _tool_policy_from_params(params: dict[str, Any]) -> dict[str, Any]:
    """Read the policy a caller sent, merging the top-level ``elevated`` field.

    ``elevated`` is offered top-level as well as inside ``toolPolicy`` because
    it is toggled on its own; a ``--elevated`` flag that had to send a whole
    ``toolPolicy`` object would wipe any allow/deny list already on the job.
    The top-level value wins when both are present. ``delegation`` and ``acp``
    (the coding-harness grant) are offered the same two ways, for the same reason.
    """

    policy: dict[str, Any] = {}
    if "toolPolicy" in params or "tool_policy" in params:
        policy = _normalize_tool_policy(
            params.get("toolPolicy", params.get("tool_policy")), strict=True
        )
    if "elevated" in params:
        mode = normalize_cron_elevated(params.get("elevated"))
        if mode is None:
            policy.pop("elevated", None)
        else:
            policy["elevated"] = mode
    if "delegation" in params:
        if normalize_cron_delegation(params.get("delegation")):
            policy["delegation"] = True
        else:
            policy.pop("delegation", None)
    if "acp" in params:
        grant = normalize_cron_acp(params.get("acp"))
        if grant is None:
            policy.pop("acp", None)
        else:
            policy["acp"] = grant
    return policy


def _tool_policy_to_wire(policy: Any) -> dict[str, Any]:
    normalized = _normalize_tool_policy(policy or {})
    wire: dict[str, Any] = {
        "profile": normalized.get("profile"),
        "allow": normalized.get("allow", []),
        "alsoAllow": normalized.get("also_allow", []),
        "deny": normalized.get("deny", []),
    }
    # Emitted only when set, so an unelevated job's policy keeps the exact
    # four-key shape every existing client and test already expects.
    if normalized.get("elevated"):
        wire["elevated"] = normalized["elevated"]
    if normalized.get("delegation"):
        wire["delegation"] = True
    if normalized.get("acp"):
        wire["acp"] = normalized["acp"]
    return wire


def _manual_run_to_wire(result: Any) -> dict[str, Any]:
    status = getattr(result, "status", "")
    status_str = status.value if hasattr(status, "value") else str(status)
    execution = getattr(result, "execution", None)
    if status_str == "accepted" and execution is not None:
        return {
            "success": execution.success,
            "status": status_str,
            "reply": execution.summary,
            "error": execution.error,
            "duration_ms": (
                int((execution.finished_at - execution.started_at).total_seconds() * 1000)
                if execution.finished_at and execution.started_at
                else None
            ),
        }
    if status_str == "accepted":
        # Started without waiting (#4204): the outcome arrives later as
        # ``cron.run.finished`` and in ``cron.runs``.
        return {
            "success": True,
            "status": status_str,
            "started": True,
            "startedAt": _iso(getattr(result, "started_at", None)),
        }

    body = {
        "success": False,
        "status": status_str or "blocked",
        "reason": getattr(result, "reason", "") or status_str,
        "error": getattr(result, "error", None),
    }
    current_status = getattr(result, "current_status", "")
    if current_status:
        body["currentStatus"] = current_status
    backoff_until = getattr(result, "backoff_until", None)
    if backoff_until is not None:
        body["backoffUntil"] = _iso(backoff_until)
    return body


def _iso(dt: object) -> str | None:
    """Convert datetime to ISO string, pass through strings, return None otherwise."""
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    return dt.isoformat() if hasattr(dt, "isoformat") else str(dt)


def _coerce_schedule(raw: Any) -> tuple[ScheduleKind, str, str]:
    if not isinstance(raw, dict):
        raise ValueError(
            "schedule must be an object {kind:'cron'|'every'|'at', ...}; "
            f"got {type(raw).__name__}"
        )
    return coerce_schedule(raw)


def _schedule_from_params(params: dict[str, Any]) -> tuple[ScheduleKind, str, str]:
    """Resolve the structured schedule from RPC params.

    Preferred shape: ``params["schedule"]`` is a discriminated-union object.
    CLI shim: when ``schedule`` is absent and ``expression`` is a non-empty
    string, treat it as ``{kind:'cron', expr, tz}`` so legacy CLI callers
    (cli/cron_cmd.py) keep working without an extra wrapper.
    """
    return coerce_schedule_from_params(params)


def _resolve_session_target(params: dict[str, Any]) -> SessionTarget:
    raw = params.get("sessionTarget")
    if isinstance(raw, str) and raw.strip():
        return SessionTarget(raw)
    payload_kind_param = params.get("payloadKind")
    if payload_kind_param == SYSTEM_EVENT_KIND:
        return SessionTarget.MAIN
    return SessionTarget.ISOLATED


def _resolve_target_session_key(
    params: dict[str, Any],
    session_target: SessionTarget,
) -> str:
    if session_target == SessionTarget.MAIN:
        return (
            params.get("targetSessionKey")
            or params.get("target_session_key")
            or params.get("sessionKey")
            or params.get("session_key")
            or ""
        )
    if session_target in (SessionTarget.CURRENT, SessionTarget.SESSION):
        return (
            params.get("targetSessionKey")
            or params.get("target_session_key")
            or params.get("sessionKey")
            or params.get("session_key")
            or params.get("originSessionKey")
            or ""
        )
    return params.get("targetSessionKey") or params.get("target_session_key") or ""


def _resolve_origin_session_key(params: dict[str, Any], session_target: SessionTarget) -> str:
    if session_target == SessionTarget.MAIN:
        return ""
    return (
        params.get("originSessionKey")
        or params.get("sessionKey")
        or params.get("session_key")
        or ""
    )


def _resolve_wake_mode(params: dict[str, Any], current: Any = "now") -> str:
    raw = params.get("wakeMode", params.get("wake_mode", current))
    value = raw.value if hasattr(raw, "value") else str(raw or "now")
    value = value.strip().lower()
    if value not in {"now", "next-heartbeat"}:
        raise ValueError("wakeMode must be 'now' or 'next-heartbeat'")
    return value


def _is_webhook_delivery(delivery_raw: Any) -> TypeGuard[dict[str, Any]]:
    if not isinstance(delivery_raw, dict):
        return False
    mode = delivery_raw.get("mode")
    return isinstance(mode, str) and mode.strip().lower() == "webhook"


def _build_failure_destination(raw: Any) -> FailureDestination | None:
    """Parse delivery.failureDestination wire payload into a FailureDestination."""
    from agentos.scheduler.delivery import validate_webhook_url

    if not isinstance(raw, dict):
        return None
    mode_str = raw.get("mode", "")
    if not isinstance(mode_str, str):
        return None
    mode_norm = mode_str.strip().lower()
    if mode_norm not in ("channel", "webhook", "announce"):
        return None
    if mode_norm == "announce":
        mode_norm = "channel"
    if mode_norm == "webhook":
        url = raw.get("webhookUrl") or raw.get("to") or ""
        if not url:
            raise ValueError("failureDestination mode='webhook' requires webhookUrl")
        validate_webhook_url(str(url))
        return FailureDestination(
            mode=DeliveryMode.WEBHOOK,
            webhook_url=str(url),
            webhook_token=str(raw.get("webhookToken") or raw.get("token") or ""),
        )
    channel_name = _delivery_channel_name(raw)
    if not channel_name:
        raise ValueError("failureDestination mode='channel' requires channelName")
    return FailureDestination(
        mode=DeliveryMode.CHANNEL,
        channel_name=channel_name,
        channel_id=str(raw.get("channelId") or raw.get("to") or ""),
        account_id=str(raw.get("accountId") or ""),
        thread_id=str(raw.get("threadId") or ""),
    )


def _delivery_without_main_route(current: DeliveryConfig | None) -> DeliveryConfig | None:
    """What an edit that moves or keeps a job on ``sessionTarget="main"`` must write.

    Returns None when the stored delivery can stay as it is. An omitted
    ``delivery`` block means *unchanged*: webhook delivery is valid for main
    (see ``_ensure_delivery_supported``), and a job with no route has nothing
    to clear. Only a channel/origin route cannot stay, because the heartbeat
    pipeline routes main-session results; that route is dropped while the
    failure destination -- also valid for main -- is kept.
    """
    if current is None or current.mode in (DeliveryMode.NONE, DeliveryMode.WEBHOOK):
        return None
    return DeliveryConfig(
        ws_topic=current.ws_topic,
        failure_destination=current.failure_destination,
    )


def _token_was_sent(raw: dict[str, Any]) -> bool:
    return "webhookToken" in raw or "token" in raw


def _keep_unsent_webhook_tokens(
    new: DeliveryConfig, current: DeliveryConfig, delivery_raw: dict[str, Any]
) -> None:
    """Carry a stored webhook token the caller did not send, for the same URL.

    ``_delivery_to_wire`` never returns a token, so a client that reads a job
    and saves it back -- the WebUI edit form does this on every save -- cannot
    echo one, and rebuilding the delivery from the request wiped it. A token
    left out now means unchanged; an explicit ``""`` still clears it. It is
    only carried to the URL it was stored for, never to a new endpoint.
    """
    if (
        new.mode == DeliveryMode.WEBHOOK
        and current.mode == DeliveryMode.WEBHOOK
        and new.webhook_url == current.webhook_url
        and not _token_was_sent(delivery_raw)
    ):
        new.webhook_token = current.webhook_token

    fd_raw = delivery_raw.get("failureDestination")
    new_fd = new.failure_destination
    old_fd = current.failure_destination
    if (
        isinstance(fd_raw, dict)
        and new_fd is not None
        and old_fd is not None
        and new_fd.mode == DeliveryMode.WEBHOOK
        and old_fd.mode == DeliveryMode.WEBHOOK
        and new_fd.webhook_url == old_fd.webhook_url
        and not _token_was_sent(fd_raw)
    ):
        new_fd.webhook_token = old_fd.webhook_token


def _build_webhook_delivery(delivery_raw: dict[str, Any]) -> DeliveryConfig:
    """Construct a webhook DeliveryConfig from an RPC delivery payload."""
    from agentos.scheduler.delivery import validate_webhook_url

    url = delivery_raw.get("webhookUrl") or delivery_raw.get("to") or ""
    token = delivery_raw.get("webhookToken") or delivery_raw.get("token") or ""
    best_effort = _delivery_best_effort(delivery_raw)
    validate_webhook_url(str(url))
    failure_destination = _build_failure_destination(delivery_raw.get("failureDestination"))
    return DeliveryConfig(
        mode=DeliveryMode.WEBHOOK,
        webhook_url=str(url),
        webhook_token=str(token),
        best_effort=best_effort,
        failure_destination=failure_destination,
    )


# A delivery block reaches here from the RPC (camelCase), the CLI (``to`` for
# the recipient, as in the failure-destination block) and tool callers
# (snake_case). Every reader accepts all three spellings so a recipient or
# flag is never dropped by the one path that only knew one of them.
def _delivery_channel_name(delivery_raw: dict[str, Any]) -> str:
    return str(delivery_raw.get("channelName") or delivery_raw.get("channel") or "")


def _delivery_channel_id(delivery_raw: dict[str, Any]) -> str:
    return str(delivery_raw.get("channelId") or delivery_raw.get("to") or "")


def _delivery_best_effort(delivery_raw: dict[str, Any]) -> bool:
    return bool(delivery_raw.get("bestEffort", delivery_raw.get("best_effort", False)))


def _parse_delivery_overrides(delivery_raw: Any) -> dict[str, Any] | None:
    if not isinstance(delivery_raw, dict):
        return None
    channel_name = _delivery_channel_name(delivery_raw)
    if not channel_name:
        return None
    return {
        "channel_name": channel_name,
        "channel_id": _delivery_channel_id(delivery_raw),
        "account_id": str(delivery_raw.get("accountId") or ""),
        "thread_id": str(delivery_raw.get("threadId") or ""),
        "best_effort": _delivery_best_effort(delivery_raw),
    }


def _ensure_delivery_supported(
    *,
    session_target: SessionTarget,
    delivery_raw: Any,
) -> None:
    if _is_webhook_delivery(delivery_raw):
        # Webhook delivery is permitted for any sessionTarget.
        return
    if session_target != SessionTarget.MAIN:
        return
    if isinstance(delivery_raw, dict) and delivery_raw.get("mode") == "none":
        return
    if _parse_delivery_overrides(delivery_raw) is not None:
        raise ValueError(
            'cron channel delivery config is only supported for sessionTarget="isolated"'
        )


#: How long a save waits for a channel adapter to confirm a recipient exists.
#: Generous, because the answer is worth having; bounded, because a slow
#: provider must not hold up the form.
_TARGET_PROBE_TIMEOUT_SECONDS = 10.0


def _delivery_target_pairs(delivery_raw: Any) -> list[tuple[str, str]]:
    """The (channel, recipient) pairs a delivery block asks us to send to.

    Both the primary target and the failure destination, since a typo in the
    failure route is discovered at the worst possible moment otherwise.
    """
    if not isinstance(delivery_raw, dict):
        return []
    pairs: list[tuple[str, str]] = []
    for block in (delivery_raw, delivery_raw.get("failureDestination")):
        if not isinstance(block, dict):
            continue
        channel = str(block.get("channelName") or block.get("channel") or "")
        target = str(block.get("channelId") or block.get("to") or "")
        if target:
            pairs.append((channel, target))
    return pairs


async def _probe_channel_target(ctx: RpcContext, channel_name: str, target: str) -> None:
    """Ask the adapter whether *target* is a chat it can actually reach.

    Only a definite "no" raises. An adapter without the capability, one that is
    offline, one that errors, and one that is simply slow all leave the save
    alone — none of them is evidence that the recipient is wrong.
    """
    manager = getattr(ctx, "channel_manager", None)
    if manager is None or not channel_name:
        return
    try:
        adapter = manager.get(channel_name)
    except Exception:  # noqa: BLE001 - an unknown channel is not a bad recipient
        return
    probe = getattr(adapter, "probe_target", None)
    if not callable(probe):
        return
    try:
        ok, reason = await asyncio.wait_for(probe(target), timeout=_TARGET_PROBE_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - timeout, transport error, offline bot: see docstring
        return
    if not ok:
        raise ValueError(
            f'{channel_name} cannot deliver to "{target}": {reason or "unknown reason"}'
        )


async def _ensure_delivery_targets_valid(ctx: RpcContext, delivery_raw: Any) -> None:
    """Reject a recipient the channel cannot use, before the job is stored."""
    for channel_name, target in _delivery_target_pairs(delivery_raw):
        validate_channel_target(channel_name, target)
        await _probe_channel_target(ctx, channel_name, target)


def _originating_reply_target(ctx: RpcContext) -> ReplyTargetSnapshot | None:
    envelope = getattr(ctx, "originating_envelope", None)
    target = getattr(envelope, "reply_target", None)
    if target is None or getattr(target, "kind", None) != "channel":
        return None
    return ReplyTargetSnapshot(
        channel_name=getattr(target, "channel_name", "") or "",
        channel_type=getattr(target, "channel_type", "") or "",
        to=getattr(target, "to", "") or "",
        account_id=getattr(target, "account_id", "") or "",
        thread_id=getattr(target, "thread_id", "") or "",
        request_id=getattr(envelope, "session_id", None),
    )


def _coerce_script_args(value: Any) -> list[str]:
    """Normalize the wire's script arguments into an argv list.

    A list arrives already split (CLI, tool). A plain string is what a text
    input gives you, so it is split the way a shell would — quotes respected,
    but nothing is ever handed to a shell.
    """
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        try:
            return shlex.split(stripped)
        except ValueError as exc:
            raise ValueError(f"scriptArgs could not be parsed: {exc}") from exc
    if isinstance(value, (list, tuple)):
        return [item if isinstance(item, str) else str(item) for item in value]
    raise ValueError("scriptArgs must be a list of strings or a single string")


def _build_payload(
    params: dict[str, Any],
    session_target: SessionTarget,
    *,
    require_text: bool = True,
) -> tuple[str, dict[str, str]]:
    raw_text = params.get("text")
    if raw_text is None:
        raw_text = params.get("prompt")
    if raw_text is None:
        raw_text = params.get("message")
    text = raw_text if isinstance(raw_text, str) else ""
    kind = params.get("payloadKind")
    if not isinstance(kind, str) or not kind:
        kind = SYSTEM_EVENT_KIND if session_target == SessionTarget.MAIN else REMINDER_KIND
    agent_id = params.get("agentId", "main")

    script_raw = params.get("script")
    script = normalize_script_value(script_raw) if isinstance(script_raw, str) else ""
    workdir_raw = params.get("workdir")
    workdir = workdir_raw.strip() if isinstance(workdir_raw, str) else ""
    script_args = _coerce_script_args(params.get("scriptArgs", params.get("script_args")))

    if kind == SCRIPT_KIND:
        if session_target == SessionTarget.MAIN:
            raise ValueError("payloadKind='script' cannot use sessionTarget='main'")
        # Required even on update: the merge carries the job's current script
        # forward, so an empty one here means the caller is asking for a script
        # job with nothing to run.
        if not script:
            raise ValueError("Cron script is required for payloadKind='script'")
        script_error = validate_script_path(script)
        if script_error:
            raise ValueError(script_error)
        return kind, make_script_payload(script, agent_id, workdir, script_args)

    if script and kind != AGENT_TURN_KIND:
        # Refuse rather than drop it: silently ignoring `script` here would let
        # `cron update --script x` on a reminder report success and change nothing.
        raise ValueError(
            f"script is only used by payloadKind='script' or 'agent_turn', not {kind!r}"
        )

    if require_text and not text.strip():
        raise ValueError("Cron text is required")
    if kind == SYSTEM_EVENT_KIND:
        if session_target != SessionTarget.MAIN:
            raise ValueError("payloadKind='system_event' requires sessionTarget='main'")
        return kind, make_system_event_payload(text, agent_id)
    if kind == REMINDER_KIND:
        if session_target == SessionTarget.MAIN:
            raise ValueError("payloadKind='reminder' cannot use sessionTarget='main'")
        return kind, make_reminder_payload(text, agent_id)
    if session_target == SessionTarget.MAIN:
        raise ValueError("payloadKind='agent_turn' cannot use sessionTarget='main'")
    if script:
        # A pre-run collector on an agent turn: same file, same directory rule.
        script_error = validate_script_path(script)
        if script_error:
            raise ValueError(script_error)
    return kind, make_agent_turn_payload(text, agent_id, script, workdir, script_args)


def _job_grants(tool_policy: Any, payload: Any) -> list[str]:
    """The operator-only grants a job with *tool_policy* and *payload* carries.

    Only what the job states: a job with no ``elevated`` key runs unelevated.
    """
    grants: list[str] = []
    if cron_tool_policy_delegation(tool_policy):
        grants.append("delegation")
    if cron_tool_policy_elevated(tool_policy):
        grants.append("elevated")
    if isinstance(tool_policy, dict) and tool_policy.get("acp"):
        # Whatever is stored there, readable or not: it is the owner's to touch.
        grants.append("acp")
    if payload_script(payload if isinstance(payload, dict) else None):
        grants.append("script")
    return grants


def _update_grants(params: dict[str, Any]) -> list[str]:
    """The operator-only grants a ``cron.update`` sets or changes."""
    grants: list[str] = []
    raw_policy = params.get("toolPolicy", params.get("tool_policy"))
    policy = raw_policy if isinstance(raw_policy, dict) else {}
    if params.get("delegation") is True or policy.get("delegation") is True:
        grants.append("delegation")
    elevated = [params["elevated"]] if "elevated" in params else []
    if "elevated" in policy:
        elevated.append(policy["elevated"])
    if any(cron_tool_policy_elevated({"elevated": value}) for value in elevated):
        grants.append("elevated")
    if params.get("acp") or policy.get("acp"):
        grants.append("acp")
    script = params.get("script")
    if (isinstance(script, str) and script.strip()) or params.get("payloadKind") == SCRIPT_KIND:
        grants.append("script")
    return grants


#: How a grant is named in the refusal, where its key alone would not say what it is.
_GRANT_NAMES = {"acp": "a coding-harness grant (acp)"}


def _refuse_agent_grant(ctx: RpcContext, grants: list[str], action: str) -> None:
    """Refuse an agent's connection, recognized or unbound, a job grant.

    Elevation, delegation, scripts and a coding-harness grant let an unattended
    job act with more than the agent that asked for it, so they are the operator's decision,
    like ``rpc_setup.require_operator``: an agent's shell running
    ``agentos cron add --delegation`` is refused here.
    """
    binding = agent_binding(ctx)
    if binding is None or not grants:
        return
    named = ", ".join(_GRANT_NAMES.get(grant, grant) for grant in sorted(set(grants)))
    raise RpcHandlerError(
        "cron.operator_required",
        f"{action} a cron job with {named} is the user's decision; an agent cannot make it, "
        "and a connection that proves no owner secret cannot make it either. Ask the "
        "user to do it in the app or with `agentos cron` from their own terminal.",
        details={**binding.to_dict(), "grants": sorted(set(grants))},
    )


def _check_acp_harnesses(ctx: RpcContext, tool_policy: dict[str, Any]) -> None:
    """Refuse a coding-harness grant that names a harness this gateway does not know."""
    from agentos.tools.job_grants import unknown_harnesses

    grant = cron_tool_policy_acp(tool_policy)
    if grant is None:
        return
    unknown = unknown_harnesses(getattr(ctx.config, "acp", None), grant["agents"])
    if unknown:
        raise ValueError(
            f"acp: unknown coding harness {', '.join(unknown)}: not a built-in harness and no "
            "[acp.agents.<id>] entry. `agentos acp list` shows the ones this gateway knows."
        )


def _handler_key_for_payload_kind(kind: str) -> str:
    if kind == SYSTEM_EVENT_KIND:
        return "system_event"
    if kind == REMINDER_KIND:
        return "static_message"
    if kind == SCRIPT_KIND:
        return "script_run"
    return "agent_run"


# ── An agent's connection and the sessions a job reaches ──────────────────────
#
# A job bound to a session runs its turns there, and its result is mirrored
# into its origin session: driving one is a write to those sessions, and its
# runs' output is text produced from them. For a connection the gateway
# recognizes as an agent's (``session_read_access``) only its own agent's jobs
# are visible. Of those, a job bound to a session (``session_key``) or
# mirroring into one (``origin_session_key``) is visible when one of those is
# a session it may read, and it may change, run or remove one only when it may
# change both; a job bound to no session is visible and drivable only when its
# creating session (``creator_session_key``) is the agent's own or one it
# spawned. Any other job answers as a missing one. ``agentId`` names its own
# agent, ``sessionTarget: "main"`` is refused and the text is scanned
# (:func:`_agent_job_params`). The in-process cron tool applies the same
# ``[session_access]`` rule to a bound session (``_check_stored_cron_session``).

_SESSION_PARAMS = (
    "sessionKey",
    "session_key",
    "targetSessionKey",
    "target_session_key",
    "originSessionKey",
)


def _job_sessions(job: Any) -> tuple[str, str, str]:
    """``(bound, origin, creator)`` session keys of *job* (``""`` when none)."""
    return (
        str(getattr(job, "session_key", "") or ""),
        str(getattr(job, "origin_session_key", "") or ""),
        str(getattr(job, "creator_session_key", "") or ""),
    )


def _job_agent(job: Any) -> str:
    return normalize_agent_id(payload_agent_id(getattr(job, "payload", None), "main"))


async def _agent_may_see_job(ctx: RpcContext, job: Any) -> bool:
    binding = recognized_agent(ctx)
    if binding is None:
        return True
    # Its own agent's jobs only, as the cron tool lists them.
    if binding_agent_id(binding) != _job_agent(job):
        return False
    bound, origin, creator = _job_sessions(job)
    if not bound and not origin:
        # A job bound to no session (an isolated run): the one its own session,
        # or a session it spawned, created; never the owner's or another
        # chain's (the cron tool's ``_require_chain_job`` for a subagent).
        return bool(creator) and await may_access_session(ctx, creator)
    for key in (bound, origin):
        if key and await may_access_session(ctx, key):
            return True
    return False


async def _agent_may_drive_job(ctx: RpcContext, job: Any) -> bool:
    if recognized_agent(ctx) is None:
        return True
    if not await _agent_may_see_job(ctx, job):
        return False
    bound, origin, creator = _job_sessions(job)
    keys = (bound, origin) if bound or origin else (creator,)
    for key in keys:
        if key and not await may_access_session(ctx, key, write=True):
            return False
    return True


def _agent_job_params(ctx: RpcContext, params: dict[str, Any], *, adding: bool) -> dict[str, Any]:
    """*params* of ``cron.add`` / ``cron.update`` from an agent's connection, checked.

    As the cron tool: a job runs as the agent asking (``agentId`` names it or
    is left out), never at ``sessionTarget: "main"`` (a system event written
    into the agent's main session, which an agent's connection may not
    change), and its text passes the scheduled-prompt scan. The shell of an
    API turn may do neither. Anyone else: *params* unchanged.
    """
    binding = recognized_agent(ctx)
    if binding is None:
        return params
    if binding.api_ceiling is not None:
        # The shell of an OpenAI-compatible API turn: no API turn schedules work
        # (``tools.authority.API_DENIED_TOOLS``), its CLI included.
        raise RpcHandlerError(
            ErrorCode.FORBIDDEN,
            "A turn started over the OpenAI-compatible API may not schedule jobs.",
            details={"code": "cron.agent_scope", "agent": binding.to_dict()},
        )
    mine = binding_agent_id(binding)
    asked = params.get("agentId")
    if mine is None or (asked is not None and normalize_agent_id(str(asked)) != mine):
        raise RpcHandlerError(
            ErrorCode.FORBIDDEN,
            "An agent's connection schedules jobs for its own agent only.",
            details={"code": "cron.agent_scope", "agent": binding.to_dict()},
        )
    target = params.get("sessionTarget")
    if target == SessionTarget.MAIN.value or params.get("payloadKind") == SYSTEM_EVENT_KIND:
        raise RpcHandlerError(
            ErrorCode.FORBIDDEN,
            "An agent's connection may not schedule into the main session "
            "(sessionTarget 'main', system events).",
            details={"code": "cron.agent_scope", "agent": binding.to_dict()},
        )
    from agentos.scheduler.prompt_safety import scan_cron_prompt

    for name in ("text", "prompt", "message"):
        value = params.get(name)
        if isinstance(value, str) and value:
            blocked, reason = scan_cron_prompt(value)
            if blocked:
                raise ValueError(reason)
    if adding or asked is not None:
        # Stored as its own agent's id, normalized ("MAIN", " main " -> main).
        params = {**params, "agentId": mine}
    return params


async def _require_job_for_agent(ctx: RpcContext, job_id: Any, *, drive: bool) -> None:
    """Refuse, as a missing job, one this agent's connection may not see or drive."""
    if recognized_agent(ctx) is None:
        return
    job = await _require_scheduler(ctx).get_job(job_id)
    allowed = job is not None and (
        await _agent_may_drive_job(ctx, job) if drive else await _agent_may_see_job(ctx, job)
    )
    if not allowed:
        raise KeyError(f"Cron job not found: {job_id}")


async def _authorize_job_sessions(ctx: RpcContext, params: dict[str, Any]) -> None:
    """A job an agent's connection names a session for runs its turns there: a write."""
    for name in _SESSION_PARAMS:
        value = params.get(name)
        if isinstance(value, str) and value.strip():
            await authorize_session_access(ctx, value.strip(), write=True)


@_d.method("cron.list")
async def _handle_cron_list(params: dict | None, ctx: RpcContext) -> list[dict]:
    scheduler = getattr(ctx, "cron_scheduler", None)
    if scheduler is None:
        return []
    jobs = await scheduler.list_jobs()
    if recognized_agent(ctx) is not None:
        jobs = [j for j in jobs if await _agent_may_see_job(ctx, j)]
    result = [_job_to_wire(j) for j in jobs]
    agent_id = (params or {}).get("agentId")
    if agent_id:
        result = [j for j in result if j.get("agentId") == agent_id]
    return result


@_d.method("cron.status")
async def _handle_cron_status(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")
    scheduler = _require_scheduler(ctx)
    job = await scheduler.get_job(params["id"])
    if job is None or not await _agent_may_see_job(ctx, job):
        raise KeyError(f"Cron job not found: {params['id']}")
    return _job_to_wire(job)


@_d.method("cron.add")
async def _handle_cron_add(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Add a cron job; a retried ``idempotency_key`` returns the job it added."""
    return await run_idempotent("cron.add", params, lambda: _cron_add(params, ctx))


async def _cron_add(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError("params required: schedule (object) or expression (string)")
    params = _expand_dev(_expand_permission_mode(params), ctx)
    schedule_kind, schedule_value, schedule_tz = _schedule_from_params(params)
    if "concurrency" in params:
        _concurrency_from_params(params)
    session_target = _resolve_session_target(params)
    payload_kind_name, payload = _build_payload(params, session_target, require_text=True)
    add_policy = _tool_policy_from_params(params)
    if (
        payload_kind_name == AGENT_TURN_KIND
        and "elevated" not in add_policy
        and agent_binding(ctx) is None
    ):
        # The owner did not name a mode: the job runs at the one they have now.
        owner_mode = default_cron_elevation(configured_default_elevated(ctx.config))
        if owner_mode is not None:
            # Into params too: the stored policy is read from them again below.
            params = {**params, "elevated": owner_mode}
            add_policy["elevated"] = owner_mode
    _refuse_agent_grant(ctx, _job_grants(add_policy, payload), "Creating")
    _check_acp_harnesses(ctx, add_policy)
    params = _agent_job_params(ctx, params, adding=True)
    if "agentId" in params:
        # Pinned to the agent asking: the payload is built with it.
        payload_kind_name, payload = _build_payload(params, session_target, require_text=True)
    await _authorize_job_sessions(ctx, params)
    # A job an agent's connection makes is filed under its own session, so it
    # can see and manage the job later (an isolated job names no other).
    agent = recognized_agent(ctx)
    creator_session_key = (agent.session_key or "") if agent is not None else ""
    text = payload_text(payload, session_target)
    target_session_key = _resolve_target_session_key(params, session_target)
    origin_session_key = _resolve_origin_session_key(params, session_target)
    delivery_raw = params.get("delivery")
    _ensure_delivery_supported(session_target=session_target, delivery_raw=delivery_raw)
    await _ensure_delivery_targets_valid(ctx, delivery_raw)
    scheduler = _require_scheduler(ctx)

    # Webhook delivery bypasses session-based channel inference entirely.
    if _is_webhook_delivery(delivery_raw):
        webhook_delivery = _build_webhook_delivery(delivery_raw)
        return await _finalize_cron_add(
            scheduler=scheduler,
            params=params,
            text=text,
            payload=payload,
            payload_kind_name=payload_kind_name,
            session_target=session_target,
            target_session_key=target_session_key,
            origin_session_key=origin_session_key,
            delivery=webhook_delivery,
            schedule_kind=schedule_kind,
            schedule_value=schedule_value,
            schedule_tz=schedule_tz,
            creator_session_key=creator_session_key,
        )

    # Infer or parse delivery config
    user_overrides = _parse_delivery_overrides(delivery_raw)

    delivery: DeliveryConfig | None = None
    try:
        from agentos.scheduler.delivery import infer_delivery

        sm = getattr(ctx, "session_manager", None)
        if sm is not None and session_target != SessionTarget.MAIN:
            storage = getattr(sm, "_storage", sm)
            sk = origin_session_key
            delivery = await infer_delivery(
                session_storage=storage,
                session_key=sk,
                user_overrides=user_overrides,
            )
    except Exception:
        pass
    if user_overrides is not None and delivery is None:
        delivery = DeliveryConfig(
            mode=DeliveryMode.CHANNEL,
            channel_name=user_overrides["channel_name"],
            channel_id=user_overrides["channel_id"],
            account_id=user_overrides["account_id"],
            thread_id=user_overrides["thread_id"],
            best_effort=user_overrides["best_effort"],
        )
    elif (
        session_target != SessionTarget.MAIN
        and user_overrides is None
        and (snapshot := _originating_reply_target(ctx)) is not None
    ):
        delivery = delivery or DeliveryConfig()
        delivery.originating_reply_target = snapshot

    if isinstance(delivery_raw, dict) and delivery_raw.get("failureDestination") is not None:
        if delivery is None:
            delivery = DeliveryConfig()
        delivery.failure_destination = _build_failure_destination(
            delivery_raw["failureDestination"]
        )

    # best_effort is a property of the delivery attempt, not of the
    # destination, so it applies to whichever config the branches above
    # settled on — including one inferred from the session when the block
    # names no channel (the CLI's `--best-effort-deliver` alone).
    if (
        isinstance(delivery_raw, dict)
        and delivery is not None
        and _delivery_best_effort(delivery_raw)
    ):
        delivery.best_effort = True

    return await _finalize_cron_add(
        scheduler=scheduler,
        params=params,
        text=text,
        payload=payload,
        payload_kind_name=payload_kind_name,
        session_target=session_target,
        target_session_key=target_session_key,
        origin_session_key=origin_session_key,
        delivery=delivery,
        schedule_kind=schedule_kind,
        schedule_value=schedule_value,
        schedule_tz=schedule_tz,
        creator_session_key=creator_session_key,
    )


async def _finalize_cron_add(
    *,
    scheduler: Any,
    params: dict[str, Any],
    text: str,
    payload: dict[str, Any],
    payload_kind_name: str,
    session_target: SessionTarget,
    target_session_key: str,
    origin_session_key: str,
    delivery: DeliveryConfig | None,
    schedule_kind: ScheduleKind,
    schedule_value: str,
    schedule_tz: str,
    creator_session_key: str = "",
) -> dict[str, Any]:
    tz_value = (
        schedule_tz
        or (params.get("tz") if isinstance(params.get("tz"), str) else "")
        or (params.get("timezone") if isinstance(params.get("timezone"), str) else "")
        or ""
    )
    jitter_seconds: float | None = None
    if "jitterSeconds" in params or "staggerSeconds" in params:
        raw_jitter = params.get("jitterSeconds", params.get("staggerSeconds"))
        if isinstance(raw_jitter, (int, float)) and raw_jitter >= 0:
            jitter_seconds = float(raw_jitter)
    elif params.get("exact") is True:
        jitter_seconds = 0.0
    extra: dict[str, Any] = {}
    if "concurrency" in params:
        extra["concurrency"] = _concurrency_from_params(params)
    if creator_session_key:
        extra["creator_session_key"] = creator_session_key
    job = await scheduler.add_job(
        name=params.get("name") or text,
        handler_key=_handler_key_for_payload_kind(payload_kind_name),
        payload=payload,
        session_target=session_target,
        session_key=target_session_key,
        timeout_seconds=float(params.get("timeout", 600)),
        wake_mode=_resolve_wake_mode(params),
        delivery=delivery,
        origin_session_key=origin_session_key,
        tool_policy=_tool_policy_from_params(params),
        tz=tz_value,
        jitter_seconds=jitter_seconds,
        schedule_kind=schedule_kind,
        schedule_value=schedule_value,
        schedule_tz=tz_value,
        **extra,
    )
    # Populate ws_topic
    if job.delivery and not job.delivery.ws_topic:
        job.delivery.ws_topic = f"cron:{job.id}"
        try:
            await scheduler.update_job(job.id, delivery=job.delivery)
        except Exception:
            pass
    return _job_to_wire(job)


# Alias: cron.js sends cron.create for new jobs
_d.method("cron.create")(_handle_cron_add)


@_d.method("cron.update")
async def _handle_cron_update(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")
    if "permissionMode" in params and params.get("permissionMode") in (None, "", "default"):
        # "No mode of its own" means the owner's mode for an agent turn. The other
        # job kinds run no tools and take no mode, so for them it says nothing.
        target = await _require_scheduler(ctx).get_job(params["id"])
        target_kind = params.get("payloadKind") or (
            payload_kind(target.payload, target.session_target) if target is not None else None
        )
        if (
            target_kind != AGENT_TURN_KIND
            or target is None
            or cron_tool_policy_elevated(target.tool_policy) is None
        ):
            # A job without a mode keeps none: an editor that sends "default"
            # with every save must not hand a job a shell (one a chat made, or
            # one you pinned off). Give such a job a mode by name.
            params = {k: v for k, v in params.items() if k != "permissionMode"}
    params = _expand_dev(
        _expand_permission_mode(
            params,
            default_elevated=default_cron_elevation(configured_default_elevated(ctx.config)),
            updating=True,
        ),
        ctx,
    )
    # Before anything is written (pause/resume below is): an agent may not
    # grant a job elevation, delegation or a script, nor rewrite a job that
    # already has one. Pausing one is still its to do.
    agent_caller = agent_binding(ctx) is not None
    if agent_caller:
        _refuse_agent_grant(ctx, _update_grants(params), "Changing")
    await _require_job_for_agent(ctx, params["id"], drive=True)
    await _authorize_job_sessions(ctx, params)
    params = _agent_job_params(ctx, params, adding=False)
    scheduler = _require_scheduler(ctx)
    if agent_caller and not (set(params) == {"id", "enabled"} and params["enabled"] is False):
        existing = await scheduler.get_job(params["id"])
        if existing is not None:
            _refuse_agent_grant(
                ctx, _job_grants(existing.tool_policy, existing.payload), "Changing"
            )
            _refuse_agent_unpin(ctx, existing.tool_policy, params)

    patch = {}
    if "name" in params:
        patch["name"] = params["name"]
    if "concurrency" in params:
        patch["concurrency"] = _concurrency_from_params(params)

    tz_was_supplied = "tz" in params or "timezone" in params
    if "schedule" in params or "expression" in params:
        sched_kind, sched_value, sched_tz = _schedule_from_params(params)
        patch["schedule_kind"] = sched_kind
        patch["schedule_value"] = sched_value
        schedule_raw = params.get("schedule")
        # ``timezone`` is an alias of ``tz`` inside ``schedule`` too, so an
        # explicit ``"timezone": ""`` is a clear, not an omission.
        schedule_tz_was_supplied = isinstance(schedule_raw, dict) and (
            "tz" in schedule_raw or "timezone" in schedule_raw
        )
        if sched_kind == ScheduleKind.CRON and (
            sched_tz or tz_was_supplied or schedule_tz_was_supplied
        ):
            patch["schedule_tz"] = sched_tz

    if tz_was_supplied:
        tz_value = params.get("tz") if "tz" in params else params.get("timezone")
        patch["tz"] = tz_value if isinstance(tz_value, str) else ""

    # Pause/resume are their own scheduler ops because resuming recomputes
    # next_run_at. They must not end the request, though: the WebUI's save
    # always carries `enabled` alongside every other edited field, so returning
    # here dropped the rest of the patch — silently — for any paused job.
    toggled_job = None
    if "enabled" in params:
        patch["enabled"] = bool(params["enabled"])
        if params["enabled"]:
            job = await scheduler.get_job(params["id"])
            if job and job.status.value == "paused":
                toggled_job = await scheduler.resume_job(params["id"])
        else:
            toggled_job = await scheduler.pause_job(params["id"])

    current_job = toggled_job or await scheduler.get_job(params["id"])
    if current_job is None:
        raise KeyError(f"Cron job not found: {params['id']}")

    if (
        tz_was_supplied
        and "schedule_kind" not in patch
        and current_job.schedule_kind == ScheduleKind.CRON
    ):
        patch["schedule_kind"] = ScheduleKind.CRON
        patch["schedule_value"] = current_job.cron_expr
        patch["schedule_tz"] = patch.get("tz", "")

    payload_related = any(
        key in params
        for key in (
            "text",
            "prompt",
            "message",
            "payloadKind",
            "agentId",
            "script",
            "workdir",
            "scriptArgs",
            "script_args",
            "sessionTarget",
            "targetSessionKey",
            "target_session_key",
            "originSessionKey",
            "sessionKey",
            "session_key",
        )
    )
    if payload_related:
        current_kind = payload_kind(current_job.payload, current_job.session_target)
        merged_kind = params.get("payloadKind", current_kind)
        # A script payload's "text" is its script path (payload_text stands in for
        # display), so it must not be inherited as prompt text when a job is
        # converted away from script.
        current_text = (
            ""
            if current_kind == SCRIPT_KIND
            else payload_text(current_job.payload, current_job.session_target)
        )
        merged_params = {
            "text": params.get(
                "text",
                params.get("prompt", params.get("message", current_text)),
            ),
            "payloadKind": merged_kind,
            "agentId": params.get("agentId", payload_agent_id(current_job.payload)),
            "sessionTarget": params.get(
                "sessionTarget",
                getattr(current_job.session_target, "value", str(current_job.session_target)),
            ),
            "originSessionKey": params.get(
                "originSessionKey",
                params.get(
                    "sessionKey",
                    params.get("session_key", current_job.origin_session_key),
                ),
            ),
        }
        if merged_kind in (SCRIPT_KIND, AGENT_TURN_KIND):
            # Carried across an unrelated patch so editing a job's schedule does
            # not drop the script it runs. Only for the two kinds that can hold
            # one: inheriting it into a reminder would trip the guard in
            # _build_payload when a job is converted away from script.
            merged_params["script"] = params.get("script", payload_script(current_job.payload))
            merged_params["workdir"] = params.get("workdir", payload_workdir(current_job.payload))
            merged_params["scriptArgs"] = params.get(
                "scriptArgs",
                params.get("script_args", payload_args(current_job.payload)),
            )
        elif isinstance(params.get("script"), str) and params["script"].strip():
            merged_params["script"] = params["script"]
        session_target = _resolve_session_target(merged_params)
        if session_target == SessionTarget.MAIN:
            merged_params["targetSessionKey"] = params.get(
                "targetSessionKey",
                params.get(
                    "target_session_key",
                    params.get(
                        "sessionKey",
                        params.get("session_key", current_job.session_key),
                    ),
                ),
            )
        else:
            merged_params["targetSessionKey"] = params.get(
                "targetSessionKey",
                params.get("target_session_key", current_job.session_key),
            )
        payload_kind_name, payload = _build_payload(
            merged_params,
            session_target,
            require_text=False,
        )
        patch["handler_key"] = _handler_key_for_payload_kind(payload_kind_name)
        patch["payload"] = payload
        patch["session_target"] = session_target
        patch["session_key"] = _resolve_target_session_key(merged_params, session_target)
        patch["origin_session_key"] = _resolve_origin_session_key(merged_params, session_target)
        if session_target == SessionTarget.MAIN and "delivery" not in params:
            cleared = _delivery_without_main_route(current_job.delivery)
            if cleared is not None:
                patch["delivery"] = cleared

    if "timeout" in params:
        patch["timeout_seconds"] = float(params["timeout"])

    if "wakeMode" in params or "wake_mode" in params:
        patch["wake_mode"] = _resolve_wake_mode(
            params,
            getattr(current_job, "wake_mode", "now"),
        )

    if "delivery" in params:
        delivery_raw = params.get("delivery")
        effective_target = patch.get("session_target", current_job.session_target)
        _ensure_delivery_supported(session_target=effective_target, delivery_raw=delivery_raw)
        await _ensure_delivery_targets_valid(ctx, delivery_raw)
        # A job hydrated outside the store may carry no delivery at all;
        # patching it must not crash reading the fields to preserve.
        current_delivery = current_job.delivery or DeliveryConfig()
        current_ws_topic = current_delivery.ws_topic
        if isinstance(delivery_raw, dict) and delivery_raw.get("mode") == "none":
            # No route for the result; the block may still name where failures go.
            patch["delivery"] = DeliveryConfig(
                ws_topic=current_ws_topic,
                failure_destination=_build_failure_destination(
                    delivery_raw.get("failureDestination")
                ),
            )
        elif _is_webhook_delivery(delivery_raw):
            new_delivery = _build_webhook_delivery(delivery_raw)
            new_delivery.ws_topic = current_ws_topic
            patch["delivery"] = new_delivery
        elif (
            isinstance(delivery_raw, dict)
            and (overrides := _parse_delivery_overrides(delivery_raw)) is not None
        ):
            patch["delivery"] = DeliveryConfig(
                mode=DeliveryMode.CHANNEL,
                channel_name=overrides["channel_name"],
                channel_id=overrides["channel_id"],
                account_id=overrides["account_id"],
                thread_id=overrides["thread_id"],
                ws_topic=current_ws_topic,
                best_effort=overrides["best_effort"],
                failure_destination=_build_failure_destination(
                    delivery_raw.get("failureDestination")
                ),
            )
        elif isinstance(delivery_raw, dict) and "failureDestination" in delivery_raw:
            # Standalone FD patch: keep the existing primary delivery target,
            # only update the failure_destination side. An explicit null turns
            # the failure destination off.
            existing = current_delivery
            patch["delivery"] = DeliveryConfig(
                mode=existing.mode,
                channel_name=existing.channel_name,
                channel_id=existing.channel_id,
                account_id=existing.account_id,
                thread_id=existing.thread_id,
                ws_topic=existing.ws_topic,
                originating_reply_target=existing.originating_reply_target,
                webhook_url=existing.webhook_url,
                webhook_token=existing.webhook_token,
                best_effort=existing.best_effort,
                failure_destination=_build_failure_destination(delivery_raw["failureDestination"]),
            )

        if isinstance(patch.get("delivery"), DeliveryConfig) and isinstance(delivery_raw, dict):
            _keep_unsent_webhook_tokens(patch["delivery"], current_delivery, delivery_raw)

    new_policy = _updated_tool_policy(current_job.tool_policy, params)
    if new_policy is not None:
        _check_acp_harnesses(ctx, new_policy)
        current_policy = dict(current_job.tool_policy or {})
        if CRON_REQUESTER_KEY in current_policy and (
            agent_caller or not _policy_grants_more(new_policy, current_policy, ctx.config)
        ):
            # The cap a job created from your own direct message carries comes off
            # only when your console raises a grant on it: then it is your
            # console's decision. A replacement policy or a toggle left as it was
            # (a rename, a new schedule) keeps the job yours from your direct
            # message, cap and all, and an agent's connection never lifts it.
            new_policy[CRON_REQUESTER_KEY] = current_policy[CRON_REQUESTER_KEY]
        else:
            new_policy.pop(CRON_REQUESTER_KEY, None)
        patch["tool_policy"] = new_policy

    if patch:
        job = await scheduler.update_job(params["id"], **patch)
    else:
        job = current_job
    if job is None:
        raise KeyError(f"Cron job not found: {params['id']}")
    return _job_to_wire(job)


def _updated_tool_policy(current: Any, params: dict[str, Any]) -> dict[str, Any] | None:
    """The policy a ``cron.update`` leaves on a job, or ``None`` when it leaves it alone.

    ``toolPolicy`` replaces the stored policy. Toggling elevation, delegation or
    the coding-harness grant alone must not drop the allow/deny lists already on
    the job, so it merges into the stored policy instead. A grant sent without a
    mode (``cron update --acp <ids>`` with no ``--acp-mode``) keeps the mode the
    job already has: changing which harnesses a read-only job may start never
    makes it ``approve-all``.
    """
    if "toolPolicy" in params or "tool_policy" in params:
        return _tool_policy_from_params(params)
    if "elevated" not in params and "delegation" not in params and "acp" not in params:
        return None
    merged = dict(current or {})
    if "elevated" in params:
        mode = normalize_cron_elevated(params["elevated"])
        if mode is None:
            merged.pop("elevated", None)
        else:
            merged["elevated"] = mode
    if "delegation" in params:
        if normalize_cron_delegation(params["delegation"]):
            merged["delegation"] = True
        else:
            merged.pop("delegation", None)
    if "acp" in params:
        sent = params["acp"]
        stored = cron_tool_policy_acp(current)
        if (
            stored is not None
            and isinstance(sent, dict)
            and sent
            and sent.get("permission_mode", sent.get("permissionMode")) is None
        ):
            sent = {**sent, "permission_mode": stored["permission_mode"]}
        grant = normalize_cron_acp(sent)
        if grant is None:
            merged.pop("acp", None)
        else:
            merged["acp"] = grant
    return merged


def _policy_grants_more(new: dict[str, Any], current: dict[str, Any], config: Any) -> bool:
    """Whether *new* raises a grant over *current*.

    More elevation, delegation turned on, or a wider coding-harness grant.
    """
    if _elevation_rank(new, config) > _elevation_rank(current, config):
        return True
    if cron_tool_policy_delegation(new) and not cron_tool_policy_delegation(current):
        return True
    return cron_acp_grants_more(cron_tool_policy_acp(new), cron_tool_policy_acp(current))


def _refuse_agent_unpin(ctx: RpcContext, current: Any, params: dict[str, Any]) -> None:
    """Refuse an agent's connection clearing a job's explicit elevation.

    A job pinned to ``elevated: "off"`` runs without elevation whatever the
    configured cron default is; cleared, it runs at that default, which may
    elevate now or after a config change. That is a grant, so it is the
    user's decision, like setting one.
    """
    binding = agent_binding(ctx)
    if binding is None:
        return
    current_policy = current if isinstance(current, dict) else {}
    if "elevated" not in current_policy:
        return
    new_policy = _updated_tool_policy(current_policy, params)
    if new_policy is None or "elevated" in new_policy:
        return
    raise RpcHandlerError(
        "cron.operator_required",
        f"Clearing this cron job's elevated: {current_policy['elevated']!r} lets it run at "
        "the configured cron default instead, which is the user's decision; an agent cannot "
        "make it. Keep elevated as it is, or ask the user to change it in the app or with "
        "`agentos cron` from their own terminal.",
        details={**binding.to_dict(), "grants": ["elevated"]},
    )


_ELEVATION_RANK = {"off": 0, "on": 1, "bypass": 2, "full": 3}


def _elevation_rank(tool_policy: dict[str, Any], config: Any) -> int:
    """How far a job's policy elevates its runs; no explicit mode is ``cron_default_mode``."""
    try:
        mode = normalize_cron_elevated(tool_policy.get("elevated"))
    except ValueError:
        mode = "off"
    if mode is None:
        mode = configured_cron_default_elevated(config) or "off"
    return _ELEVATION_RANK.get(mode, 0)


@_d.method("cron.remove")
async def _handle_cron_remove(params: dict | None, ctx: RpcContext) -> None:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")
    await _require_job_for_agent(ctx, params["id"], drive=True)
    scheduler = _require_scheduler(ctx)
    removed = await scheduler.remove_job(params["id"])
    if not removed:
        raise KeyError(f"Cron job not found: {params['id']}")
    return None


@_d.method("cron.run")
async def _handle_cron_run(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")
    await _require_job_for_agent(ctx, params["id"], drive=True)
    scheduler = _require_scheduler(ctx)
    # Return once the run is reserved and started: awaiting the whole run held
    # this request -- a barrier in the connection's start queue -- open for as
    # long as the job ran, so every later request on the connection timed out
    # (#4204). The scheduler owns the run from here.
    result = await scheduler.run_job_now(params["id"], wait=False)
    wire = _manual_run_to_wire(result)
    if wire.get("started"):
        wire["jobId"] = params["id"]
    return wire


async def _live_session_keys(ctx: RpcContext, keys: list[str]) -> set[str]:
    """Of *keys*, the ones a chat transcript can actually be opened for.

    A run always carries a session key, but that key is only a label unless a
    handler created the session: ``script_run`` never touches the session manager
    at all, and isolated ``agent_run`` sessions are reaped after 24h. Probing here
    is what lets the UI hide a "→ Chat" button that would only lead to an error.
    """
    manager = getattr(ctx, "session_manager", None)
    getter = getattr(manager, "get_session", None)
    if not callable(getter):
        return set()
    live: set[str] = set()
    for key in dict.fromkeys(keys):  # de-dup, order irrelevant
        try:
            if await getter(key) is not None:
                live.add(key)
        except Exception:  # noqa: BLE001 - run history must render regardless
            continue
    return live


@_d.method("cron.runs")
async def _handle_cron_runs(params: dict | None, ctx: RpcContext) -> list[dict]:
    if not isinstance(params, dict):
        raise ValueError("params.id is required")
    job_id = params.get("id") or params.get("job_id")
    if not job_id:
        raise ValueError("params.id is required")
    limit = params.get("limit", 20)
    scheduler = getattr(ctx, "cron_scheduler", None)
    if scheduler is None:
        return []
    await _require_job_for_agent(ctx, job_id, drive=False)
    runs = await scheduler.get_runs(job_id, limit=limit)
    live_keys = await _live_session_keys(ctx, [r.session_key for r in runs if r.session_key])
    return [
        {
            "id": r.id,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "success": r.success,
            "status": run_status(r),
            "duration_ms": (
                int((r.finished_at - r.started_at).total_seconds() * 1000)
                if r.started_at and r.finished_at
                else None
            ),
            "error": r.error,
            # Rows carry a preview only — a script job's stdout can be large and
            # this list is 10-20 rows wide. cron.runOutput fetches the full text
            # for the one run the caller opens.
            "summary": preview_summary(r.summary),
            "summaryTruncated": bool(r.summary and len(r.summary) > CRON_SUMMARY_PREVIEW_CHARS),
            "sessionKey": r.session_key or None,
            # False when the session was never created (script jobs) or has been
            # reaped — the caller should not offer to open a chat that 404s.
            "chatAvailable": bool(r.session_key) and r.session_key in live_keys,
            "deliveryStatus": r.delivery_status or None,
        }
        for r in runs
    ]


@_d.method("cron.runOutput")
async def _handle_cron_run_output(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Full stored output for a single run. Omit ``runId`` for the latest run."""
    if not isinstance(params, dict):
        raise ValueError("params.id is required")
    job_id = params.get("id") or params.get("job_id")
    if not job_id:
        raise ValueError("params.id is required")
    run_id = params.get("runId") or params.get("run_id") or None
    await _require_job_for_agent(ctx, job_id, drive=False)
    scheduler = _require_scheduler(ctx)
    run = await scheduler.get_run(job_id, run_id)
    if run is None:
        raise KeyError(f"Cron run not found: {run_id or 'latest'}")
    return {
        "runId": run.id,
        "jobId": run.job_id,
        "success": run.success,
        "status": run_status(run),
        "error": run.error,
        "output": run.summary or "",
    }


@_d.method("cron.subscribe")
async def _handle_cron_subscribe(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Subscribe this connection to cron events."""
    job_id = (params or {}).get("jobId")
    agent = recognized_agent(ctx)
    if agent is not None:
        # Every job's run frames carry its output and session: an agent's
        # connection follows a job it may see, by id, never all of them.
        if not job_id:
            raise RpcHandlerError(
                ErrorCode.FORBIDDEN,
                "An agent's connection subscribes to one cron job it may see, by jobId.",
                details={"code": "cron.agent_scope", "agent": agent.to_dict()},
            )
        await _require_job_for_agent(ctx, job_id, drive=False)
    sub_mgr = getattr(ctx, "subscription_manager", None)
    if sub_mgr is None:
        return {"ok": False, "error": "subscription_manager not available"}
    conn_id = getattr(ctx, "conn_id", None)
    if not conn_id:
        return {"ok": False, "error": "no connection context"}
    topic = f"cron:{job_id}" if job_id else "cron:*"
    sub_mgr.subscribe_topic(conn_id, topic)
    return {"ok": True, "topic": topic}


@_d.method("cron.unsubscribe")
async def _handle_cron_unsubscribe(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Unsubscribe this connection from cron events."""
    sub_mgr = getattr(ctx, "subscription_manager", None)
    if sub_mgr is None:
        return {"ok": False, "error": "subscription_manager not available"}
    conn_id = getattr(ctx, "conn_id", None)
    if not conn_id:
        return {"ok": False, "error": "no connection context"}
    job_id = (params or {}).get("jobId")
    topic = f"cron:{job_id}" if job_id else "cron:*"
    sub_mgr.unsubscribe_topic(conn_id, topic)
    return {"ok": True, "topic": topic}
