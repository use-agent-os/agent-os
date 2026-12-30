"""Running one command on a connected node: the check, the request, the wait.

:func:`invoke_node` is the only way a node command is run. It is checked at
the moment of the call, against what the gateway knows then, and every part
of the check refuses on its own:

* the node is online, with a paired device's key behind its connection
  (:func:`node_identity`), and the approvals can be checked (vault unlocked);
* the command is in the node's **current declaration**, as it spelled it;
* the **recorded approval** for that device (``gateway.node_approvals``) is
  an approval and holds that command; a permission the node reports for the
  command is granted now and was approved as granted;
* the gateway's own **policy** allows the command (:func:`policy_allows`),
  whatever the node declared and whatever was approved;
* a dangerous command (``node_approvals.is_dangerous``) is asked for by the
  operator on the gateway's own machine.

The request goes to the node as the event :data:`INVOKE_EVENT` on its own
connection and the node answers with the RPC ``node.invoke.result``. The
answer is taken only from the very connection the request went to. What the
node answers is untrusted content: it is bounded, handed back as data and
never read here.

Every invoke that is waiting is in :class:`NodeInvokes`, bounded in all and
per node, and ends exactly once: by the node's answer, the timeout, the
node's connection ending, a decision that takes the command away, or the
gateway stopping.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import structlog

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import agent_binding
from agentos.gateway.contract.methods.nodes import NodeInvokeRequest
from agentos.gateway.devices import get_device_registry
from agentos.gateway.node_approvals import get_node_approvals, is_dangerous
from agentos.gateway.rpc.registry import RpcHandlerError

log = structlog.get_logger(__name__)

#: What a declared name, and so a command, looks like.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")

#: The event that carries an invoke to its node: ``{invokeId, command, params, timeoutMs}``.
INVOKE_EVENT = "node.invoke.request"

DEFAULT_TIMEOUT_MS = 30_000
MAX_TIMEOUT_MS = 120_000
#: The serialized ``params`` of one invoke, and the serialized result of one.
MAX_PARAMS_BYTES = 64 * 1024
MAX_RESULT_BYTES = 4 * 1024 * 1024
#: Invokes waiting for an answer: on the whole gateway, and on one node.
MAX_PENDING = 32
MAX_PENDING_PER_NODE = 4
# Leave a request slot free on the caller's socket for health, abort, etc.
MAX_PENDING_PER_CALLER = 3
_MAX_ERROR_CODE_CHARS = 64
_MAX_ERROR_MESSAGE_CHARS = 2000

# The gateway's policy: the commands it will ever pass on, by exact name.
#
# One table for every platform. The only thing that says which platform a
# node runs on is the ``client`` block the peer wrote about itself, and a
# peer's own word must not widen what it can be asked to run, so the policy
# does not read it. A command that is not here is refused even when the node
# declares it and the operator approved it. Names are compared as written:
# ``System.Run`` is not ``system.run`` and is not allowed.
_ALLOWED_COMMANDS: frozenset[str] = frozenset(
    {"notify", "clipboard.read", "clipboard.write", "screen.capture", "system.run"}
)
#: Families: every name under the prefix, with at least one more character.
_ALLOWED_FAMILIES: tuple[str, ...] = ("camera.",)


def policy_allows(command: str) -> bool:
    """Whether the gateway's policy allows *command*, on any platform."""
    return command in _ALLOWED_COMMANDS or any(
        command.startswith(family) and len(command) > len(family) for family in _ALLOWED_FAMILIES
    )


def online_nodes() -> dict[str, Any]:
    """The live node connections by connection id."""
    from agentos.gateway.websocket import get_registry

    return {
        conn.conn_id: conn
        for conn in get_registry().all()
        if conn.access.surface is ConnectionSurface.NODE
        and conn.authenticated
        and conn.node_declaration is not None
        and not conn._cut_off
        and not conn._closing
    }


def _live(conn: Any) -> bool:
    """Whether *conn* is, now, the connected node that has its connection id."""
    nodes = online_nodes()
    return conn.conn_id in nodes and nodes[conn.conn_id] is conn


def node_identity(conn: Any) -> str | None:
    """The paired device a node's connection proved, or ``None``.

    The one identity a node has that it cannot make up: the device whose own
    key signed this connection's challenge, in a registry whose seal has been
    checked. A device session, an agent's connection and everything the peer
    wrote about itself are not one.
    """
    access = conn.access
    if not access.device_id or not access.device_signed or agent_binding(conn) is not None:
        return None
    if get_device_registry().standing(access.device_id) != "verified":
        return None
    return str(access.device_id)


@dataclass(frozen=True)
class _Outcome:
    """How one invoke ended: the node's answer, or why there is none."""

    ok: bool = False
    result: Any = None
    error: dict[str, str] | None = None
    #: ``(code, message)`` when the gateway ended it and the node did not answer.
    refusal: tuple[str, str] | None = None


@dataclass
class _Pending:
    invoke_id: str
    conn: Any
    device_id: str
    command: str
    future: asyncio.Future[_Outcome]
    caller_id: str | None


def _error_text(value: Any, limit: int) -> str:
    # JSON can carry escaped lone surrogates. Keep the response UTF-8 encodable.
    return str(value)[:limit].encode("utf-8", errors="replace").decode("utf-8")


def _size(value: Any) -> int | None:
    """The bytes *value* takes as JSON, or ``None`` when it is not JSON."""
    try:
        text = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        return len(text.encode("utf-8"))
    except (TypeError, ValueError, RecursionError, UnicodeEncodeError):
        return None


def _approval_refusal(conn: Any, device_id: str, command: str) -> tuple[str, str] | None:
    """Why the approval recorded for *device_id* does not let *command* run now."""
    record = get_node_approvals().get(device_id)
    if record is None:
        return (
            "node.invoke.not_approved",
            "Nothing is approved for this node. Review what it declares and approve it "
            "on the gateway's machine (agentos nodes approve).",
        )
    if record.state != "approved":
        return ("node.invoke.not_approved", "This node was rejected. Approve it first.")
    # ``scope`` is derived from the commands; a record that disagrees with
    # itself approves nothing.
    scoped = command.lower() != "system.run" or record.scope == "admin"
    if command not in record.commands or not scoped:
        hint = " Name it with --dangerous when you approve." if is_dangerous(command) else ""
        return (
            "node.invoke.not_approved",
            f"The approval for this node does not include {command}. Approve the node's "
            f"current declaration first.{hint}",
        )
    # A permission is the node's word about what its own system lets it do.
    # One named as the command, or as a prefix of it (``camera`` for
    # ``camera.snap``), has to be granted now and approved as granted: the
    # same rule ``NodeApproval.covers`` holds a whole declaration to.
    name = command.lower()
    for permission, granted in conn.node_declaration["permissions"].items():
        scope = permission.lower()
        if name != scope and not name.startswith(scope + "."):
            continue
        if not granted:
            return (
                "node.invoke.permission_not_granted",
                f"The node reports that its {permission} permission is not granted. "
                "Grant it on the node's machine, reconnect the node and approve it again.",
            )
        if record.permissions.get(permission) is not True:
            return (
                "node.invoke.permission_not_granted",
                f"The node's {permission} permission was not granted when you approved "
                "it. Approve the node's current declaration first.",
            )
    return None


def _refusal(conn: Any, command: str, *, local_operator: bool) -> tuple[str, str] | None:
    """Why *command* may not run on *conn* now, or ``None``. Asked again at every call."""
    if not _live(conn):
        return ("node.unavailable", "No such connected node.")
    device_id = node_identity(conn)
    if device_id is None:
        return (
            "node.identity_required",
            "This node did not connect with a paired device's key, so nothing can be "
            "approved for it and nothing can be run on it.",
        )
    if not get_node_approvals().verified():
        return (
            "node.pair.locked",
            "Unlock the vault first: node approvals are sealed with its key.",
        )
    if command not in conn.node_declaration["commands"]:
        return (
            "node.invoke.not_declared",
            f"This node does not declare {command}. See what it declares with node.describe.",
        )
    refused = _approval_refusal(conn, device_id, command)
    if refused is not None:
        return refused
    if not policy_allows(command):
        return (
            "node.invoke.not_allowed",
            f"The gateway's policy does not allow {command} on a node, whatever the node "
            "declares and whatever was approved.",
        )
    if is_dangerous(command) and not local_operator:
        return (
            "node.invoke.local_operator_required",
            f"{command} is a dangerous command: run it from the machine that runs the "
            "gateway (the desktop app that started it, or agentos in your own terminal there).",
        )
    return None


class NodeInvokes:
    """The invokes waiting for a node's answer. Event-loop only; nothing here awaits."""

    def __init__(self) -> None:
        self._pending: dict[str, _Pending] = {}

    def __len__(self) -> int:
        return len(self._pending)

    def open(
        self, conn: Any, device_id: str, command: str, *, caller_id: str | None = None
    ) -> _Pending:
        on_node = sum(1 for pending in self._pending.values() if pending.conn is conn)
        on_caller = (
            sum(p.caller_id == caller_id for p in self._pending.values())
            if caller_id is not None
            else 0
        )
        if (
            len(self._pending) >= MAX_PENDING
            or on_node >= MAX_PENDING_PER_NODE
            or on_caller >= MAX_PENDING_PER_CALLER
        ):
            raise RpcHandlerError(
                "node.invoke.capacity",
                "Too many node commands are waiting for an answer. Try again when one ends.",
                retryable=True,
            )
        pending = _Pending(
            invoke_id=secrets.token_urlsafe(24),
            conn=conn,
            device_id=device_id,
            command=command,
            future=asyncio.get_running_loop().create_future(),
            caller_id=caller_id,
        )
        self._pending[pending.invoke_id] = pending
        return pending

    def discard(self, invoke_id: str) -> None:
        self._pending.pop(invoke_id, None)

    def _end(self, pending: _Pending, outcome: _Outcome) -> None:
        """End *pending* with *outcome*: once, whoever gets here first."""
        if self._pending.pop(pending.invoke_id, None) is None:
            return
        if not pending.future.done():
            pending.future.set_result(outcome)

    def _fail(self, chosen: list[_Pending], code: str, message: str) -> int:
        for pending in chosen:
            self._end(pending, _Outcome(refusal=(code, message)))
        return len(chosen)

    def fail_connection(self, conn_id: str) -> int:
        """The node's connection ended: nothing sent to it will be answered."""
        return self._fail(
            [p for p in self._pending.values() if p.conn.conn_id == conn_id],
            "node.invoke.node_unavailable",
            "The node disconnected before it answered. Whether the command ran is not known.",
        )

    def fail_device(self, device_id: str, approved: Collection[str] = ()) -> int:
        """A decision for *device_id* changed: end what *approved* no longer holds."""
        return self._fail(
            [
                p
                for p in self._pending.values()
                if p.device_id == device_id and p.command not in approved
            ],
            "node.invoke.approval_changed",
            "The approval for this command was taken away while it was running. "
            "Whether the command ran is not known; its answer is not accepted.",
        )

    def fail_all(self) -> int:
        """The gateway is stopping."""
        return self._fail(
            list(self._pending.values()),
            "node.invoke.gateway_unavailable",
            "The gateway stopped before the node answered.",
        )

    def deliver(self, conn_id: str, params: Any) -> None:
        """Take a node's answer to an invoke, from the connection it was sent to.

        One refusal for an id that is not waiting (never sent, timed out,
        answered already) and for one that waits on another connection, so
        an answer says nothing about what other nodes were asked.
        """
        from agentos.gateway.websocket import get_registry

        body = params if isinstance(params, dict) else {}
        invoke_id = body.get("invokeId")
        pending = self._pending.get(invoke_id) if isinstance(invoke_id, str) else None
        if (
            pending is None
            or pending.conn.conn_id != conn_id
            or get_registry().get(conn_id) is not pending.conn
        ):
            raise RpcHandlerError("node.invoke.unknown", "No invoke is waiting for this answer.")
        # What allowed the request has to hold for the answer too.
        if node_identity(pending.conn) != pending.device_id or (
            _approval_refusal(pending.conn, pending.device_id, pending.command) is not None
        ):
            gone = (
                "node.invoke.approval_changed",
                "This command is no longer approved for this node; its answer is not accepted.",
            )
            self._end(pending, _Outcome(refusal=gone))
            raise RpcHandlerError(*gone)
        ok, error = body.get("ok"), body.get("error")
        result = body.get("result")
        if not isinstance(ok, bool) or (error is not None and not isinstance(error, dict)):
            refusal = ("node.invoke.result_invalid", "The node's answer was malformed.")
        elif (size := _size(result)) is None or size > MAX_RESULT_BYTES:
            refusal = (
                "node.invoke.result_too_large",
                f"The node's answer was larger than {MAX_RESULT_BYTES} bytes and was dropped.",
            )
        else:
            failed = error or {}
            self._end(
                pending,
                _Outcome(ok=True, result=result)
                if ok
                else _Outcome(
                    error={
                        "code": _error_text(
                            failed.get("code") or "node.error", _MAX_ERROR_CODE_CHARS
                        ),
                        "message": _error_text(
                            failed.get("message") or "", _MAX_ERROR_MESSAGE_CHARS
                        ),
                    }
                ),
            )
            return
        # A bad answer is still the answer: the caller is not left waiting.
        self._end(pending, _Outcome(refusal=refusal))
        raise RpcHandlerError(*refusal)


_invokes = NodeInvokes()


def get_node_invokes() -> NodeInvokes:
    return _invokes


def _timeout_ms(value: Any) -> int:
    if value is None:
        return DEFAULT_TIMEOUT_MS
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_TIMEOUT_MS:
        raise RpcHandlerError(
            "node.invoke.invalid",
            f"timeoutMs must be a whole number from 1 to {MAX_TIMEOUT_MS}.",
        )
    return int(value)


async def invoke_node(
    node_id: Any,
    command: Any,
    params: Any = None,
    *,
    timeout_ms: Any = None,
    local_operator: bool,
    caller_id: str | None = None,
) -> dict[str, Any]:
    """Run *command* on the connected node *node_id* and return what it answered.

    The caller has already decided that whoever asks may run node commands at
    all; *local_operator* says whether that is the operator on the gateway's
    own machine, which a dangerous command takes. Everything else is checked
    here. Raises :class:`RpcHandlerError` when the gateway refuses or the node
    never answers. A command the node ran and reported as failed is not an
    error of this call: it comes back as ``ok: false`` with the node's own
    ``error``, which is the node's word and nothing more.
    """
    started = time.monotonic()
    if not isinstance(command, str) or not NAME.fullmatch(command):
        raise RpcHandlerError("node.invoke.invalid", "command must be a node command name.")
    if params is not None and not isinstance(params, dict):
        raise RpcHandlerError("node.invoke.invalid", "params must be an object.")
    wait_ms = _timeout_ms(timeout_ms)
    size = _size(params)
    if size is None or size > MAX_PARAMS_BYTES:
        raise RpcHandlerError(
            "node.invoke.params_too_large",
            f"params must be JSON of at most {MAX_PARAMS_BYTES} bytes.",
        )
    conn = online_nodes().get(node_id) if isinstance(node_id, str) else None
    if conn is None:
        raise RpcHandlerError("node.unavailable", "No such connected node.")

    device_id = node_identity(conn)

    def done(outcome: str) -> None:
        # Never the params or the answer: they are the operator's and the node's.
        log.info(
            "node.invoke",
            node_id=conn.conn_id,
            device_id=device_id,
            command=command,
            outcome=outcome,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    refused = _refusal(conn, command, local_operator=local_operator)
    if refused is not None or device_id is None:
        refused = refused or ("node.identity_required", "This node has no paired device.")
        done(refused[0])
        raise RpcHandlerError(*refused)
    invokes = get_node_invokes()
    try:
        pending = invokes.open(conn, device_id, command, caller_id=caller_id)
    except RpcHandlerError as exc:
        done(exc.code)
        raise
    try:
        request = NodeInvokeRequest(
            invokeId=pending.invoke_id, command=command, params=params or {}, timeoutMs=wait_ms
        )
        await conn.send_event(INVOKE_EVENT, request.model_dump())
        if not _live(conn):
            # It ended while the request was on its way out.
            invokes.fail_connection(conn.conn_id)
        try:
            async with asyncio.timeout(wait_ms / 1000):
                outcome = await pending.future
        except TimeoutError:
            outcome = _Outcome(
                refusal=(
                    "node.invoke.timeout",
                    f"The node did not answer within {wait_ms} ms. Whether the command "
                    "ran is not known; a later answer is not accepted.",
                )
            )
    except asyncio.CancelledError:
        done("cancelled")
        raise
    except Exception:
        done("failed")
        raise
    finally:
        invokes.discard(pending.invoke_id)
    if outcome.refusal is not None:
        done(outcome.refusal[0])
        raise RpcHandlerError(*outcome.refusal)
    done("ok" if outcome.ok else "node_error")
    answer: dict[str, Any] = {
        "id": conn.conn_id,
        "command": command,
        "ok": outcome.ok,
        "durationMs": int((time.monotonic() - started) * 1000),
    }
    if outcome.ok:
        answer["result"] = outcome.result
    else:
        answer["error"] = outcome.error
    return answer


def invoke_refusal(conn: Any, command: str, *, local_operator: bool) -> tuple[str, str] | None:
    """Why :func:`invoke_node` would refuse *command* on *conn* now, or ``None``.

    The same check, asked without running anything: for a caller that shows
    what a node could be asked (the agent's ``node`` tool). It decides nothing;
    :func:`invoke_node` asks again when the command is run.
    """
    return _refusal(conn, command, local_operator=local_operator)
