"""Approval queue change events and the display shape shared by every surface.

The queue calls :func:`notify_approval_event` from its write paths (a row
queued, resolved, or expired); the gateway registers a listener that pushes
the frames to Control connections as ``approval.requested`` /
``approval.resolved``. Listeners are module-level so they keep working across
:func:`agentos.application.approval_queue.reset_approval_queue`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from typing import Any

import structlog

from agentos.application.approval_denial import OWNER_TURN_PARAMS_KEY

log = structlog.get_logger(__name__)

APPROVAL_REQUESTED = "approval.requested"
APPROVAL_RESOLVED = "approval.resolved"

ApprovalListener = Callable[[str, dict[str, Any]], None]

#: ``params["source"]`` of a command the agent did not write: a repository's
#: worktree setup command, asked about on the agent's behalf.
REPOSITORY_COMMAND_SOURCE = "repository"
#: Namespaces answered once at a time: an agent's Image Flow spend.
ONCE_ONLY_NAMESPACES = frozenset({"flow"})


def approval_once_only(namespace: str, params: Any) -> bool:
    """Whether a prompt is only ever allowed once or denied.

    An agent's spend, a repository's command, and a row a program asked for
    over RPC (its card's text is the caller's, not a gate's): "always allow"
    there would let the agent run the same text later without asking, and
    "allow and switch mode" would change the session's mode for a one-off.
    The queue ignores both for such a prompt, and ``onceOnly`` tells the
    clients not to offer them.
    """
    if namespace == "plugin" and isinstance(params, dict) and params.get("source") == "plugin_hook":
        return True
    if namespace in ONCE_ONLY_NAMESPACES or approval_requested_via_rpc(params):
        return True
    return isinstance(params, dict) and params.get("source") == REPOSITORY_COMMAND_SOURCE


#: ``params`` keys a tool's gate sets on a prompt whose "Always allow" it would
#: not read back (``noAlwaysAllow``), or whose "Allow and switch to Auto" a
#: ceiling would cap (``noModeSwitch``: a locked browser chat, a subagent):
#: the clients leave those answers out (``tools.authority.mark_answer_offers``).
NO_ALWAYS_ALLOW_KEY = "noAlwaysAllow"
NO_MODE_SWITCH_KEY = "noModeSwitch"

#: ``params`` key the queue sets on an approved ``acp`` prompt answered with
#: "Allow and switch to Auto" (``ApprovalQueue.resolve``, which alone writes
#: it): the harness session that asked runs under ``auto`` from then on (the
#: ACP permission bridge reads it). Never the elevated mode of the session the
#: prompt is shown in, and never set for a prompt marked ``noModeSwitch``.
MODE_SWITCH_PARAMS_KEY = "modeSwitch"


#: ``params`` key the gateway sets on a row a program asked for over RPC
#: (``exec.approval.request``, ``plugin.approval.request``), never taken
#: from the caller. A tool's own gate refuses such a row as the answer to
#: its prompt: only a row the gate itself queued carries the gate's flags.
REQUESTED_VIA_PARAMS_KEY = "requestedVia"
REQUESTED_VIA_RPC = "rpc"
#: Request-side ``params`` keys only the gateway's own gates write: who must
#: answer (``signing``), where the command came from (``source``), the mode
#: it was asked under, whether the owner's turn raised it, and how it was
#: asked. An RPC request that names them has them dropped.
GATE_SET_PARAMS = frozenset(
    {
        "signing",
        "source",
        "permissionMode",
        "approvalMode",
        OWNER_TURN_PARAMS_KEY,
        REQUESTED_VIA_PARAMS_KEY,
        NO_ALWAYS_ALLOW_KEY,
        NO_MODE_SWITCH_KEY,
    }
)


def approval_requested_via_rpc(params: Any) -> bool:
    """Whether a row was asked for over RPC rather than by a tool's gate."""
    return isinstance(params, dict) and params.get(REQUESTED_VIA_PARAMS_KEY) == REQUESTED_VIA_RPC


def approval_needs_a_person(params: Any) -> bool:
    """Whether only a person answering this one prompt may approve it.

    A command that signs with a skill's key (``signing``) and a repository's
    setup command (``source``): neither the queue's auto-approve setting nor
    a switch of the session to Bypass approves them.
    """
    if not isinstance(params, dict):
        return False
    return params.get("signing") is True or params.get("source") in (
        REPOSITORY_COMMAND_SOURCE,
        "plugin_hook",
    )


def approval_gate_refusal(
    params: Any, *, signing: bool = False, source: bool = False
) -> str | None:
    """Why a row cannot answer a gate's prompt, or ``None`` when it can.

    A row satisfies a gate only when that gate queued it: never one asked
    for over RPC, and, for a command that signs or a repository's command,
    only one carrying the flag the gate set on its own prompt.
    """
    if not isinstance(params, dict) or approval_requested_via_rpc(params):
        return "Approval was not asked for by this tool; request a new approval"
    if signing and params.get("signing") is not True:
        return "Approval was not asked for as a signing command; request a new approval"
    if source and params.get("source") != REPOSITORY_COMMAND_SOURCE:
        return "Approval was not asked for as the repository's command; request a new approval"
    return None


_listeners: list[ApprovalListener] = []


def add_approval_listener(listener: ApprovalListener) -> Callable[[], None]:
    """Call ``listener(event_name, payload)`` on every queue change; returns a remover."""

    _listeners.append(listener)

    def _remove() -> None:
        try:
            _listeners.remove(listener)
        except ValueError:
            pass

    return _remove


def notify_approval_event(event_name: str, payload: dict[str, Any]) -> None:
    """Fan a queue change out to the listeners; a failing listener never fails the write."""

    for listener in list(_listeners):
        try:
            listener(event_name, dict(payload))
        except Exception:
            log.warning("approval_events.listener_failed", event_name=event_name, exc_info=True)


def approval_display_title(namespace: str, params: dict[str, Any] | None) -> str:
    """One readable line describing a pending approval, for any namespace.

    ACP rows carry a precomputed ``displayTitle`` (``"Codex wants to run:
    git push"``); exec and plugin rows are described from their own fields.
    """

    p = params if isinstance(params, dict) else {}
    title = p.get("displayTitle")
    if isinstance(title, str) and title.strip():
        return title.strip()
    if namespace == "plugin":
        plugin = str(p.get("pluginId") or "plugin")
        return f"Plugin {plugin} requests permissions"
    tool = str(p.get("toolName") or p.get("action_kind") or namespace or "tool")
    command = p.get("command")
    if not command and isinstance(p.get("argv"), list):
        command = " ".join(str(part) for part in p["argv"])
    return f"{tool}: {command}" if command else tool


def _command(params: dict[str, Any]) -> str:
    argv = params.get("argv")
    command = params.get("command")
    if not command and isinstance(argv, list):
        command = " ".join(str(part) for part in argv)
    return str(command or "")


#: The most of a command an approval's terms carry whole. A longer one is
#: named by its length and its hash, and read in full on the approval card.
APPROVAL_COMMAND_MAX_CHARS = 4_000
#: A command cut to that also carries this much of its end: what a command
#: does can sit in its last words, and padding must not push them out of sight.
APPROVAL_COMMAND_END_CHARS = 400


def approval_terms(approval_id: str, namespace: str, params: Any) -> dict[str, str]:
    """What answering one prompt agrees to, as text a device can sign: ``digest`` and ``canonical``.

    A paired browser signs its answer (``exec.approval.resolve``,
    ``plugin.approval.resolve``). An id alone says nothing about what was
    asked, so the signed answer names this digest and the signing sheet shows
    the canonical text behind it: the tool, the command, who asked. Every
    param of the request is covered through ``argsDigest``, so two prompts
    that differ anywhere have different digests.

    The text is compact JSON with sorted keys, built only here; a client
    hashes it as received and never rebuilds it.
    """
    p = params if isinstance(params, dict) else {}
    args_text = json.dumps(
        p, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    command = _command(p)
    tool = p.get("toolName", p.get("pluginId", p.get("action_kind", "")))
    session = p.get("sessionKey") or p.get("session_key") or ""
    # A request may name a command and, apart from it, an argument list.
    # Nothing raised inside the gateway does (the shell tool names a command,
    # the sandbox gate a list), but ``exec.approval.request`` takes what its
    # caller sends, and that caller, not the gateway, then runs one of them.
    # So when the two differ the terms carry both, and the sheet shows both.
    argv = p.get("argv")
    listed = " ".join(str(part) for part in argv) if isinstance(argv, list) else ""
    both = bool(p.get("command")) and bool(listed) and listed != command
    canonical = json.dumps(
        {
            **_command_terms(command),
            # Present only when it is not the command above.
            **({"argv": _command_terms(listed)} if both else {}),
            "v": 1,
            "kind": "prompt",
            "id": str(approval_id),
            "namespace": str(namespace),
            "tool": str(tool or ""),
            "agent": str(p.get("agent") or "")[:200],
            "session": str(session)[:200],
            "argsChars": len(args_text),
            "argsDigest": _sha256(args_text),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return {"digest": _sha256(canonical), "canonical": canonical}


def _command_terms(command: str) -> dict[str, Any]:
    cut = len(command) > APPROVAL_COMMAND_MAX_CHARS
    return {
        "command": command[:APPROVAL_COMMAND_MAX_CHARS],
        "commandChars": len(command),
        "commandDigest": _sha256(command) if command else "",
        # Present only for a command that was cut.
        **({"commandEnd": command[-APPROVAL_COMMAND_END_CHARS:]} if cut else {}),
    }


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


#: Namespaces whose prompt text is an ACP harness's own words (a permission
#: request's title, an elicitation's message), not a gate of the gateway's.
CALLER_TEXT_NAMESPACES = frozenset({"acp", "acp_elicitation"})


def approval_warning(namespace: str, params: dict[str, Any]) -> tuple[str, str]:
    """A prompt's warning text and whose it is: ``"gate"``, ``"caller"`` or ``""`` (none).

    Only a tool's own gate writes a warning the clients show as one (where a
    repository's setup command comes from, a write outside the workspace).
    An ACP harness's text is kept, marked ``"caller"``: clients show it as
    data, never in a warning's style. A row a program asked for over RPC
    shows none at all: its ``warning`` and ``reason`` are the caller's.
    """
    if approval_requested_via_rpc(params):
        return "", "caller"
    text = params.get("warning", params.get("reason", ""))
    text = text if isinstance(text, str) else ""
    if not text.strip():
        return "", ""
    return text, "caller" if namespace in CALLER_TEXT_NAMESPACES else "gate"


def approval_display_item(pending: dict[str, Any], *, mode: str) -> dict[str, Any]:
    """A pending row as ``GET /api/approvals`` lists it (and the console renders it)."""

    params = pending.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    argv = params.get("argv")
    warning, warning_source = approval_warning(str(pending["namespace"]), params)
    return {
        "id": pending["id"],
        "namespace": pending["namespace"],
        "created_at": pending.get("created_at"),
        "toolName": params.get(
            "toolName",
            params.get("pluginId", params.get("action_kind", "Unknown")),
        ),
        "sessionKey": params.get("sessionKey", ""),
        # The requesting session and its subagent / coding-agent ancestors:
        # a parent's view matches a child's prompt on this.
        "audienceSessionKeys": list(pending.get("audience_session_keys") or []),
        "agent": params.get("agent", ""),
        "args": params.get("args", params.get("permissions")),
        "command": _command(params),
        # Whose words ``warning`` is (approval_warning): clients style only
        # the gate's as a warning.
        "warning": warning,
        "warningSource": warning_source,
        "actionKind": params.get("action_kind", ""),
        "argv": argv if isinstance(argv, list) else [],
        "mode": params.get("mode", mode),
        # The owner's permission mode the prompt was raised under ("ask",
        # "auto", "bypass"); "" when the owner did not start the turn.
        "permissionMode": str(params.get("permissionMode") or ""),
        # Allow once or deny only (see approval_once_only).
        "onceOnly": approval_once_only(str(pending["namespace"]), params),
        # Answers that would be taken and then ignored (mark_answer_offers).
        "noAlwaysAllow": params.get(NO_ALWAYS_ALLOW_KEY) is True,
        "noModeSwitch": params.get(NO_MODE_SWITCH_KEY) is True,
        "params": params,
        "title": approval_display_title(str(pending["namespace"]), params),
        # What a signed answer names (see approval_terms).
        "approval": approval_terms(str(pending["id"]), str(pending["namespace"]), params),
    }


def approval_requested_payload(
    *,
    approval_id: str,
    namespace: str,
    params: dict[str, Any] | None,
    created_at: float | None,
    expires_at: float | None,
    mode: str,
    audience_session_keys: Sequence[str] = (),
) -> dict[str, Any]:
    """``approval.requested``: summary fields (unknown ones omitted) plus the display item.

    ``audience_session_keys`` lists the sessions whose viewers should see the
    prompt (the requester first, then its ancestors); omitted when empty.
    """

    p = params if isinstance(params, dict) else {}
    payload: dict[str, Any] = {"id": approval_id, "namespace": namespace}
    session_key = p.get("sessionKey") or p.get("session_key")
    if isinstance(session_key, str) and session_key:
        payload["session_key"] = session_key
    audience = [key for key in audience_session_keys if key]
    if audience:
        payload["audience_session_keys"] = audience
    if created_at is not None:
        payload["created_at"] = created_at
    if expires_at is not None:
        payload["expires_at"] = expires_at
    payload["summary"] = approval_display_title(namespace, p)
    tool = p.get("toolName") or p.get("pluginId") or p.get("action_kind")
    if isinstance(tool, str) and tool:
        payload["tool"] = tool
    command = _command(p)
    if command:
        payload["command"] = command
    payload["approval"] = approval_display_item(
        {
            "id": approval_id,
            "namespace": namespace,
            "params": p,
            "created_at": created_at,
            "audience_session_keys": audience,
        },
        mode=mode,
    )
    return payload


def approval_resolved_payload(
    *,
    approval_id: str,
    namespace: str,
    decision: str,
    resolved_by: str | None,
    resolved_at: float | None,
) -> dict[str, Any]:
    """``approval.resolved``: ``decision`` is ``approved``, ``denied``, ``expired`` or
    ``cancelled`` (its run was stopped)."""

    payload: dict[str, Any] = {"id": approval_id, "namespace": namespace, "decision": decision}
    if resolved_by:
        payload["resolved_by"] = resolved_by
    if resolved_at is not None:
        payload["resolved_at"] = resolved_at
    return payload


__all__ = [
    "APPROVAL_REQUESTED",
    "APPROVAL_RESOLVED",
    "GATE_SET_PARAMS",
    "MODE_SWITCH_PARAMS_KEY",
    "NO_ALWAYS_ALLOW_KEY",
    "NO_MODE_SWITCH_KEY",
    "ONCE_ONLY_NAMESPACES",
    "REPOSITORY_COMMAND_SOURCE",
    "REQUESTED_VIA_PARAMS_KEY",
    "REQUESTED_VIA_RPC",
    "ApprovalListener",
    "add_approval_listener",
    "approval_display_item",
    "approval_display_title",
    "approval_gate_refusal",
    "approval_needs_a_person",
    "approval_once_only",
    "approval_requested_payload",
    "approval_requested_via_rpc",
    "approval_resolved_payload",
    "notify_approval_event",
]
