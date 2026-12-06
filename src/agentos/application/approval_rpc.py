"""RPC payload helpers for approval queue surfaces."""

from __future__ import annotations

from typing import Any

from agentos.application.approval_denial import clean_deny_reason, denial_record
from agentos.application.approval_events import (
    GATE_SET_PARAMS,
    REQUESTED_VIA_PARAMS_KEY,
    REQUESTED_VIA_RPC,
    approval_display_title,
    approval_needs_a_person,
)
from agentos.application.approval_queue import ApprovalQueue, ApprovalSettings


def approval_settings_rpc_payload(
    settings: ApprovalSettings,
    *,
    node_id: str | None = None,
    inherited: bool | None = None,
) -> dict[str, Any]:
    """Build the RPC wire payload for approval settings."""

    payload: dict[str, Any] = {
        "mode": settings.mode,
        "allowPatterns": list(settings.allow_patterns),
        "denyPatterns": list(settings.deny_patterns),
    }
    if node_id is not None:
        payload["nodeId"] = node_id
    if inherited is not None:
        payload["inherited"] = inherited
    return payload


def approval_status_rpc_payload(
    queue: ApprovalQueue,
    approval_id: str,
    mode: str,
) -> dict[str, Any]:
    """Build the RPC wire payload for one approval status."""

    status = queue.status(approval_id)
    resolved_mode = status["params"].get("approvalMode", mode)
    return {
        "id": status["id"],
        "mode": resolved_mode,
        "approved": status["approved"],
        "resolved": status["resolved"],
        "consumed": status["consumed"],
        "pending": not status["resolved"],
    }


def approval_request_rpc_payload(
    queue: ApprovalQueue,
    *,
    namespace: str,
    params: dict[str, Any],
    node_id: str | None = None,
    from_agent: bool = False,
) -> dict[str, Any]:
    """Create an approval request and return its status payload.

    The row is marked as asked for over RPC (``requestedVia``), so no tool's
    gate takes it as the answer to its own prompt, and the keys only those
    gates write (:data:`GATE_SET_PARAMS`) are dropped from the caller's. A
    request *from_agent* (an agent's own connection), or one whose caller
    named a signing or repository command (read from the caller's params,
    before those keys are dropped), waits for a person even under the queue's
    ``auto-approve`` setting; ``auto-deny`` still denies it.
    """

    settings = queue.get_settings(node_id=node_id)
    request_params = {k: v for k, v in params.items() if k not in GATE_SET_PARAMS}
    request_params["approvalMode"] = settings.mode
    request_params[REQUESTED_VIA_PARAMS_KEY] = REQUESTED_VIA_RPC
    approval_id = queue.request(namespace=namespace, params=request_params)
    if settings.mode == "auto-approve" and not from_agent and not approval_needs_a_person(params):
        queue.resolve(approval_id, True, resolved_by="policy")
    elif settings.mode == "auto-deny":
        queue.resolve(approval_id, False, resolved_by="policy")
    return approval_status_rpc_payload(queue, approval_id, settings.mode)


async def approval_wait_decision_rpc_payload(
    queue: ApprovalQueue,
    approval_id: str,
    *,
    timeout_seconds: Any = None,
) -> dict[str, Any]:
    """Wait for an approval decision and return its status payload."""

    status = queue.status(approval_id)
    if not status["resolved"]:
        await queue.wait(
            approval_id,
            timeout=float(timeout_seconds) if timeout_seconds is not None else None,
        )
    return approval_status_rpc_payload(queue, approval_id, queue.get_settings().mode)


def approval_snapshot_rpc_payload(queue: ApprovalQueue, intent_cache: Any) -> dict[str, Any]:
    """Build the diagnostic snapshot payload for approval state."""

    return {
        "mode": queue.get_settings().mode,
        "intent_cache_size": len(intent_cache._entries),  # noqa: SLF001 - diagnostic
        "intent_cache_entries": [
            {"session": session, "kind": kind, "target": target, "scope": scope}
            for (session, kind, target), (
                _expires,
                scope,
            ) in intent_cache._entries.items()  # noqa: SLF001
        ],
    }


def approval_forget_rpc_payload(intent_cache: Any, target: Any = None) -> dict[str, Any]:
    """Forget cached intent approvals and return the RPC wire payload."""

    if isinstance(target, str) and target.strip():
        stripped = target.strip()
        intent_cache.forget(f"rm {stripped}")
        intent_cache.forget(stripped)
        return {"scope": "target", "target": stripped}
    intent_cache.clear()
    return {"scope": "all"}


def approval_resolve_rpc_payload(
    queue: ApprovalQueue,
    approval_id: str,
    approved: bool,
    *,
    allow_always: bool = False,
    remember_intent: bool = False,
    elevated_mode: str | None = None,
    payload: Any = None,
    reason: Any = None,
) -> dict[str, Any]:
    """Resolve an approval and return its status payload.

    ``payload`` (a dict, optional) is answer data for the waiter -- ACP
    elicitation forms send ``{"content": {...}}`` here. Anything that is not
    a dict is ignored.

    ``reason`` (a denial only) is why the owner denied it: the denied call's
    result says ``Denied by owner: "<reason>"`` (``approval_denial``). A reason
    on an approval is refused. Raises ``ApprovalAnswerConflictError`` when the
    approval was already answered the other way.
    """

    if payload is not None and not isinstance(payload, dict):
        raise ValueError("params.payload must be an object")
    cleaned = clean_deny_reason(reason)
    if approved and cleaned is not None:
        raise ValueError("params.reason is only for a denial")
    queue.resolve(
        approval_id,
        approved,
        allow_always=allow_always,
        remember_intent=remember_intent,
        elevated_mode=elevated_mode,
        payload=payload,
        denial=denial_record("owner", cleaned) if cleaned is not None else None,
    )
    return approval_status_rpc_payload(queue, approval_id, queue.get_settings().mode)


def approval_pending_rpc_payload(
    queue: ApprovalQueue, namespace: str | None = None
) -> dict[str, Any]:
    """List pending approvals (optionally one namespace) with display titles."""

    items = []
    for entry in queue.list_pending(namespace or None):
        params = entry.get("params") or {}
        items.append(
            {
                "id": entry["id"],
                "namespace": entry["namespace"],
                "title": approval_display_title(str(entry["namespace"]), params),
                "sessionKey": params.get("sessionKey") or params.get("session_key") or "",
                "createdAt": entry.get("created_at"),
                "expiresAt": entry.get("expires_at"),
                "audienceSessionKeys": entry.get("audience_session_keys") or [],
                "params": params,
            }
        )
    return {"pending": items, "mode": queue.get_settings().mode}


__all__ = [
    "approval_display_title",
    "approval_forget_rpc_payload",
    "approval_pending_rpc_payload",
    "approval_request_rpc_payload",
    "approval_resolve_rpc_payload",
    "approval_settings_rpc_payload",
    "approval_snapshot_rpc_payload",
    "approval_status_rpc_payload",
    "approval_wait_decision_rpc_payload",
]
