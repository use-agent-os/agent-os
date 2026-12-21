"""Approvals domain RPC handlers backed by ApprovalQueue."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager
from typing import Any

from agentos.application.approval_events import (
    approval_display_item,
    approval_once_only,
    approval_terms,
)
from agentos.application.approval_queue import ApprovalAnswerConflictError, get_approval_queue
from agentos.application.approval_rpc import (
    approval_forget_rpc_payload,
    approval_pending_rpc_payload,
    approval_request_rpc_payload,
    approval_resolve_rpc_payload,
    approval_settings_rpc_payload,
    approval_snapshot_rpc_payload,
    approval_wait_decision_rpc_payload,
)
from agentos.gateway.agent_surface import recognized_agent
from agentos.gateway.idempotency import run_idempotent
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher
from agentos.gateway.session_read_access import may_access_session

_d = get_dispatcher()


def require_human(ctx: RpcContext, action: str) -> None:
    """Refuse a connection the gateway recognizes as an agent's.

    Approving a prompt, changing how prompts are answered and forgetting
    remembered answers are the user's decisions. A connection that carries an
    agent token, comes from a process the gateway spawned, or opened while an
    agent shell was running is refused, as ``tools.invoke`` refuses it.
    ``unbound`` is not: the user's own web console on loopback is unbound.
    """
    binding = recognized_agent(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "approvals.operator_required",
            f"{action} is the user's decision; an agent cannot make it. "
            "Ask the user to answer it in the app (an agent's shell, or a "
            "console opened while one was running, is refused).",
            details=binding.to_dict(),
        )


@_d.method("exec.approvals.get")
async def _handle_exec_approvals_get(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    queue = get_approval_queue()
    return approval_settings_rpc_payload(queue.get_settings())


@_d.method("exec.approvals.set")
async def _handle_exec_approvals_set(params: dict | None, ctx: RpcContext) -> None:
    require_human(ctx, "Changing the approval mode")
    if not isinstance(params, dict) or "mode" not in params:
        raise ValueError("params.mode is required")
    queue = get_approval_queue()
    queue.set_settings(
        mode=params["mode"],
        allow_patterns=params.get("allowPatterns"),
        deny_patterns=params.get("denyPatterns"),
    )
    return None


@_d.method("exec.approvals.node.get")
async def _handle_exec_approvals_node_get(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict) or "nodeId" not in params:
        raise ValueError("params.nodeId is required")
    queue = get_approval_queue()
    node_id = params["nodeId"]
    return approval_settings_rpc_payload(
        queue.get_settings(node_id=node_id),
        node_id=node_id,
        inherited=not queue.has_node_settings(node_id),
    )


@_d.method("exec.approvals.node.set")
async def _handle_exec_approvals_node_set(params: dict | None, ctx: RpcContext) -> None:
    require_human(ctx, "Changing the approval mode")
    if not isinstance(params, dict) or "nodeId" not in params:
        raise ValueError("params.nodeId is required")
    if "mode" not in params:
        raise ValueError("params.mode is required")
    queue = get_approval_queue()
    queue.set_settings(
        mode=params["mode"],
        allow_patterns=params.get("allowPatterns"),
        deny_patterns=params.get("denyPatterns"),
        node_id=params["nodeId"],
    )
    return None


@_d.method("exec.approval.request")
async def _handle_exec_approval_request(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError("params required: toolName, args, sessionKey")
    for field in ("toolName", "args", "sessionKey"):
        if field not in params:
            raise ValueError(f"params.{field} is required")
    params, from_agent = _agent_request(params, ctx, _AGENT_EXEC_PARAMS)
    return approval_request_rpc_payload(
        get_approval_queue(),
        namespace="exec",
        params=params,
        node_id=params.get("nodeId"),
        from_agent=from_agent,
    )


#: The params an agent's request keeps, per method: what is asked for, never
#: how the card words it. Everything else (``displayTitle``, ``agent``,
#: ``mode``, ``warning``, ``reason``, ...) is the gateway's to say and dropped.
_AGENT_EXEC_PARAMS = frozenset({"toolName", "args", "command", "argv", "cwd", "nodeId"})
_AGENT_PLUGIN_PARAMS = frozenset({"pluginId", "version", "permissions"})
#: The params the card's title is worded from (``<toolName>: <command>``,
#: ``Plugin <pluginId> requests permissions``): from an agent, a plain
#: identifier, never prose.
_AGENT_IDENTIFIER_PARAMS = ("toolName", "pluginId")
_AGENT_IDENTIFIER_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def _agent_request(
    params: dict[str, Any], ctx: RpcContext, allowed: frozenset[str]
) -> tuple[dict[str, Any], bool]:
    """*params* as an approval request may carry them, and whether an agent asks.

    An agent asks for its own chat only: the prompt is shown as that chat's,
    and a switch of another chat to Bypass never sweeps it up. It sets only
    the *allowed* params, and names its tool or plugin with a plain identifier,
    so it cannot word the card's title, warning, harness or mode; its request
    is never approved by the queue's auto-approve setting (see
    ``approval_request_rpc_payload``).
    """
    binding = recognized_agent(ctx)
    if binding is None:
        return params, False
    if not binding.session_key:
        raise RpcHandlerError(
            "approvals.agent_session_required",
            "An agent's connection that is bound to no chat cannot ask for an approval.",
            details=binding.to_dict(),
        )
    kept = {k: v for k, v in params.items() if k in allowed}
    for field in _AGENT_IDENTIFIER_PARAMS:
        value = kept.get(field)
        if field in kept and not (isinstance(value, str) and _AGENT_IDENTIFIER_RE.fullmatch(value)):
            raise RpcHandlerError(
                "approvals.invalid_identifier",
                f"params.{field} must be a plain identifier: 1 to 64 letters, digits, "
                "'_', '.', ':' or '-'.",
            )
    return {**kept, "sessionKey": binding.session_key}, True


@_d.method("exec.approval.waitDecision")
async def _handle_exec_approval_wait_decision(
    params: dict | None, ctx: RpcContext
) -> dict[str, Any]:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")
    queue = get_approval_queue()
    return await approval_wait_decision_rpc_payload(
        queue,
        params["id"],
        timeout_seconds=params.get("timeoutSeconds"),
    )


@_d.method("exec.approval.snapshot")
async def _handle_exec_approval_snapshot(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Return a diagnostic snapshot: current mode + cached intent count."""
    from agentos.application.intent_cache import get_intent_cache

    queue = get_approval_queue()
    cache = get_intent_cache()
    payload = approval_snapshot_rpc_payload(queue, cache)
    if recognized_agent(ctx) is not None:
        # An agent's connection sees what was remembered for its own sessions.
        entries = [
            e
            for e in payload.get("intent_cache_entries", [])
            if await may_access_session(ctx, str(e.get("session") or ""))
        ]
        payload = {**payload, "intent_cache_entries": entries, "intent_cache_size": len(entries)}
    return payload


@_d.method("exec.approval.forget")
async def _handle_exec_approval_forget(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Drop cached intent approvals.

    ``params.target`` (optional) — clear entries matching a single command/path.
    Omit to wipe the whole intent cache.
    """
    from agentos.application.intent_cache import get_intent_cache

    require_human(ctx, "Forgetting remembered approvals")
    cache = get_intent_cache()
    if isinstance(params, dict):
        target = params.get("target")
    else:
        target = None
    return approval_forget_rpc_payload(cache, target)


def require_signed_terms(params: dict | None, ctx: RpcContext) -> None:
    """A signed answer must name the prompt's terms as they are now.

    The signature of a paired browser covers the params, and the params
    carry ``approvalDigest``: the digest of what was asked
    (:func:`approval_terms`). An answer whose digest is not this prompt's was
    signed for something else, or for nothing, and is refused before the
    queue is touched. An answer that is not signed is not checked: it comes
    from a connection the gateway trusts without a signature.
    """
    if ctx.signed is None:
        return
    if not isinstance(params, dict) or not isinstance(params.get("id"), str):
        raise ValueError("params.id is required")
    try:
        entry = get_approval_queue().get(params["id"])
    except KeyError as exc:
        raise RpcHandlerError(
            "approval.not_found", "This request is no longer waiting for an answer."
        ) from exc
    if entry.resolved:
        # Answered already: a second answer changes nothing (the same one is a
        # no-op, the other one ``approval.answer_conflict``), so nothing to check.
        return
    want = approval_terms(entry.approval_id, entry.namespace, entry.params)["digest"]
    got = params.get("approvalDigest")
    if not isinstance(got, str) or got.strip().lower() != want:
        raise RpcHandlerError(
            "approval.terms_changed",
            "What you signed is not what this request asks. Open it again and read it.",
        )


def _prompt_chat(params: dict | None, ctx: RpcContext) -> str | None:
    """The chat to unlock with this answer (``unlock: true``), or ``None`` for none.

    "Allow and unlock this chat": a browser's signed answer, held to the same
    ``approvalDigest`` (:func:`require_signed_terms` refuses before the queue is
    touched, so a digest that is not the prompt's does neither). Only an approval
    unlocks, only for the browser session that signed it, and only the chat the
    prompt was raised in, when that is a chat the browser's own turns run in: a
    prompt raised in a subagent's or a coding harness's session unlocks nothing.
    A plugin's prompt is not a chat's, so it never unlocks (``unlock`` is
    ignored there, and the result has none). Unsigned, or from any
    other connection, ``unlock`` is ignored.
    """
    if not isinstance(params, dict) or params.get("unlock") is not True or ctx.signed is None:
        return None
    if params.get("approved") is not True or not isinstance(params.get("id"), str):
        return None
    from agentos.gateway.rpc_sessions import browser_session_of
    from agentos.session.keys import is_child_session_key

    if browser_session_of(ctx) is None:
        return None
    try:
        entry = get_approval_queue().get(params["id"])
    except KeyError:
        return None
    if entry.namespace != "exec":
        # A plugin's prompt: its params are the plugin's own, and name no chat
        # a turn raised it in.
        return None
    if approval_once_only(entry.namespace, entry.params):
        # Allowed once and nothing more (a row a program asked for over RPC,
        # a repository's command): the answer changes no chat's lock either.
        return None
    session_key = entry.params.get("sessionKey") if isinstance(entry.params, dict) else None
    if not isinstance(session_key, str) or not session_key or is_child_session_key(session_key):
        return None
    return session_key


def _require_unlock_terms(params: dict | None, ctx: RpcContext) -> None:
    """An answer that unlocks names the unlock's terms too, or the prompt is not answered.

    ``unlockMode``, ``unlockIdleMinutes`` and ``unlockMaxHours`` beside
    ``unlock: true`` (``rpc_chat_unlock.require_unlock_terms``).
    """
    chat = _prompt_chat(params, ctx)
    if chat is None:
        return
    from agentos.gateway.rpc_chat_unlock import APPROVAL_UNLOCK_TERMS, require_unlock_terms

    require_unlock_terms(params, ctx, chat, APPROVAL_UNLOCK_TERMS)


async def _unlocking(
    answer: Awaitable[dict[str, Any]], params: dict | None, ctx: RpcContext
) -> dict[str, Any]:
    """*answer*, then the unlock it asked for; the result gains ``unlock`` when it unlocked.

    Only when the answer took effect as an approval: one that lost a race with
    the prompt's expiry unlocks nothing.
    """
    chat = _prompt_chat(params, ctx)
    result = await answer
    if chat is None or result.get("approved") is not True:
        return result
    from agentos.gateway.rpc_chat_unlock import unlock_chat

    # The terms the answer signed for (``_require_unlock_terms``), not the
    # owner's now: they may have been raised while the answer was awaited.
    signed = params if isinstance(params, dict) else {}
    status = unlock_chat(
        ctx,
        chat,
        str(signed.get("unlockMode")),
        idle_minutes=signed.get("unlockIdleMinutes"),
        max_hours=signed.get("unlockMaxHours"),
    )
    if status is not None and status.get("unlocked"):
        return {**result, "unlock": status}
    return result


@_d.method("exec.approval.resolve")
async def _handle_exec_approval_resolve(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    require_human(ctx, "Answering an approval")
    require_signed_terms(params, ctx)
    _require_unlock_terms(params, ctx)
    return await run_idempotent(
        "exec.approval.resolve",
        params,
        lambda: _unlocking(_exec_approval_resolve(params), params, ctx),
    )


async def _exec_approval_resolve(params: dict | None) -> dict[str, Any]:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")
    if "approved" not in params:
        raise ValueError("params.approved is required")
    allow_always = bool(params.get("allowAlways", False))
    remember_intent = bool(params.get("rememberIntent", False))
    elevated_mode = params.get("elevatedMode")
    if elevated_mode not in ("on", "bypass", "full"):
        elevated_mode = None
    if params.get("permissionMode") in ("ask", "auto", "bypass"):
        # The public name of the same thing: the mode the session switches to.
        from agentos.permission_modes import elevation_from_public

        elevated_mode = elevation_from_public(params.get("permissionMode"))
    queue = get_approval_queue()
    with _first_answer_wins():
        return approval_resolve_rpc_payload(
            queue,
            params["id"],
            bool(params["approved"]),
            allow_always=allow_always,
            remember_intent=remember_intent,
            elevated_mode=elevated_mode,
            payload=params.get("payload"),
            reason=params.get("reason"),
        )


@contextmanager
def _first_answer_wins() -> Iterator[None]:
    """An answer that contradicts the one already given is ``approval.answer_conflict``.

    The first answer stands, from wherever it came (console, desktop, a chat
    button, a coordinator's denial); the same answer again is accepted.
    """
    try:
        yield
    except ApprovalAnswerConflictError as exc:
        standing = "approved" if exc.approved else "denied"
        raise RpcHandlerError(
            "approval.answer_conflict",
            f"This request was already {standing}; the first answer stands.",
            details={"reason": "answer_conflict", "decision": standing},
        ) from exc


@_d.method("approval.list")
async def _handle_approval_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Pending approvals across namespaces (exec, plugin, acp, acp_elicitation, flow).

    ``params.namespace`` (optional) narrows the list to one namespace.
    ``params.display: true`` answers exactly as ``GET /api/approvals`` does
    (display items plus the allow/deny patterns), for a console that reaches
    this gateway only over its WebSocket.
    """
    namespace = params.get("namespace") if isinstance(params, dict) else None
    if namespace is not None and not isinstance(namespace, str):
        raise ValueError("params.namespace must be a string")
    queue = get_approval_queue()
    if isinstance(params, dict) and params.get("display") is True:
        settings = approval_settings_rpc_payload(queue.get_settings())
        mode = settings.get("mode", "prompt")
        answer = {
            "pending": [
                approval_display_item(p, mode=mode) for p in queue.list_pending(namespace or None)
            ],
            "mode": mode,
            "allowPatterns": settings.get("allowPatterns", []),
            "denyPatterns": settings.get("denyPatterns", []),
        }
    else:
        answer = approval_pending_rpc_payload(queue, namespace)
    if recognized_agent(ctx) is not None:
        # An agent's connection lists the requests of its own sessions only
        # (``session_read_access``); one naming no session is not its own.
        answer["pending"] = [
            item
            for item in answer.get("pending", [])
            if await may_access_session(ctx, str(item.get("sessionKey") or ""))
        ]
    return answer


@_d.method("plugin.approval.request")
async def _handle_plugin_approval_request(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError("params required: pluginId, version, permissions")
    for field in ("pluginId", "version", "permissions"):
        if field not in params:
            raise ValueError(f"params.{field} is required")
    params, from_agent = _agent_request(params, ctx, _AGENT_PLUGIN_PARAMS)
    return approval_request_rpc_payload(
        get_approval_queue(),
        namespace="plugin",
        params=params,
        from_agent=from_agent,
    )


@_d.method("plugin.approval.waitDecision")
async def _handle_plugin_approval_wait_decision(
    params: dict | None, ctx: RpcContext
) -> dict[str, Any]:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")
    queue = get_approval_queue()
    return await approval_wait_decision_rpc_payload(
        queue,
        params["id"],
        timeout_seconds=params.get("timeoutSeconds"),
    )


@_d.method("plugin.approval.resolve")
async def _handle_plugin_approval_resolve(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    require_human(ctx, "Answering an approval")
    require_signed_terms(params, ctx)
    _require_unlock_terms(params, ctx)
    return await run_idempotent(
        "plugin.approval.resolve",
        params,
        lambda: _unlocking(_plugin_approval_resolve(params), params, ctx),
    )


async def _plugin_approval_resolve(params: dict | None) -> dict[str, Any]:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")
    if "approved" not in params:
        raise ValueError("params.approved is required")
    queue = get_approval_queue()
    with _first_answer_wins():
        return approval_resolve_rpc_payload(queue, params["id"], bool(params["approved"]))
