"""Channel-side slash-command dispatcher — adapter over the unified registry.

``DEFAULT_COMMAND_REGISTRY`` is derived from
:data:`agentos.engine.commands.DEFAULT_REGISTRY` rather than holding its
own hard-coded command table. The ``CommandRegistry.match`` and ``dispatch``
API is preserved for existing callers (``gateway/boot.py``,
``gateway/channel_dispatch.py``).

The channel-side slash-intercept-pre-persist invariant
(``channel_dispatch.py``) stays where it lives; this module only
provides the dispatch lookup table.
"""

from __future__ import annotations

from typing import Any

from agentos.channels.command_replies import (
    bound_channel_text,
    format_channel_compact_reply,
    format_channel_success_reply,
)
from agentos.channels.types import OutgoingMessage
from agentos.engine.commands import DEFAULT_REGISTRY, ExecutionKind, ParamsFactory, Surface
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.rpc.registry import RpcContext


class CommandRegistry:
    """Channel-mode dispatcher.

    Matches inbound channel messages against a registered slash-command set
    and forwards the resulting RPC call to the gateway dispatcher. Lookup
    keys are bare command names (without leading slash, lowercased).
    """

    def __init__(self, commands: dict[str, tuple[str, ParamsFactory]]) -> None:
        self._commands = commands

    @property
    def command_names(self) -> set[str]:
        return set(self._commands)

    def match(self, envelope: RouteEnvelope, content: str) -> tuple[str, str, ParamsFactory] | None:
        head = content.strip().split(maxsplit=1)[0] if content.strip() else ""
        if (
            envelope.source_kind is not SourceKind.CHANNEL
            or not head.startswith("/")
            or head == "/"
        ):
            return None
        bare = head[1:].lower()
        command_name, separator, target = bare.partition("@")
        if separator:
            expected_target = str(envelope.metadata.get("bot_username") or "").strip()
            if not target or not expected_target or target.casefold() != expected_target.casefold():
                return None
            bare = command_name
        command = self._commands.get(bare)
        return (bare, *command) if command else None

    async def dispatch(
        self,
        *,
        envelope: RouteEnvelope,
        message_content: str,
        rpc_dispatcher: Any,
        context_factory: Any,
    ) -> OutgoingMessage | None:
        match = self.match(envelope, message_content)
        if match is None:
            return None
        name, method, params_factory = match
        # Everything after the command word. Most factories ignore it; the ones
        # that take an argument (`/use <model-id>`) would otherwise have no way
        # to see what the user typed.
        #
        # Split on any whitespace, exactly as ``match`` found the command word:
        # a literal `" "` disagreed with it for a tab or a newline, so a message
        # the gate had already accepted as a command ran with its argument
        # dropped or cut short -- and an empty argument is a real instruction to
        # `/rename` (clear the name) and to `/plan` (turn plan mode on).
        parts = message_content.strip().split(maxsplit=1)
        args = parts[1] if len(parts) > 1 else ""
        params = params_factory(envelope, args.strip())
        if method == "chat.history":
            params = {**params, "limit": 10}
        res = await rpc_dispatcher.dispatch(
            f"channel-command:{name}",
            method,
            params,
            context_factory(envelope),
        )
        compact_reply = format_channel_compact_reply(
            name=name,
            method=method,
            res=res,
            reply_to=envelope.thread_id or envelope.channel_id,
        )
        if compact_reply is not None:
            return compact_reply
        denied = bool(not res.ok and getattr(res.error, "code", "") == "UNAUTHORIZED")
        reason = "" if res.ok else f": {getattr(res.error, 'message', 'command failed')}"
        state = "completed" if res.ok else ("denied" if denied else "failed")
        content = f"/{name} {state}{reason}"
        if res.ok:
            rendered = format_channel_success_reply(
                name=name,
                method=method,
                payload=res.payload,
            )
            if rendered is not None:
                content = rendered
        return OutgoingMessage(
            content=bound_channel_text(content),
            reply_to=envelope.thread_id or envelope.channel_id,
            metadata={"command": name, "method": method, "denied": denied},
        )


def build_channel_rpc_context(
    envelope: RouteEnvelope,
    *,
    gateway_config: Any,
    **handles: Any,
) -> RpcContext:
    """Build a channel-surface RPC context after successful pairing."""

    sender_id = envelope.sender_id
    access = AccessContext(
        surface=ConnectionSurface.CHANNEL,
        admitted=True,
        credential_verified=True,
    )
    return RpcContext(
        conn_id=f"channel:{envelope.source_name}:{sender_id or 'unknown'}",
        access=access,
        config=gateway_config,
        originating_envelope=envelope,
        **handles,
    )


def _build_default_command_table() -> dict[str, tuple[str, ParamsFactory]]:
    """Project the unified registry's CHANNEL surface into the dispatcher table.

    Inserts both the canonical command name and any declared aliases under
    their bare (slash-stripped, lowercase) form so an alias advertised via
    ``commands.list_for_surface`` actually dispatches when typed by a
    channel user. Skips ``CommandDef`` entries that lack RPC metadata —
    channels require a method + params factory to dispatch.
    """
    table: dict[str, tuple[str, ParamsFactory]] = {}
    for cmd in DEFAULT_REGISTRY.for_surface(Surface.CHANNEL):
        execution = cmd.execution_for(Surface.CHANNEL)
        if (
            execution is None
            or execution.kind is not ExecutionKind.RPC
            or execution.rpc_method is None
            or execution.rpc_params is None
        ):
            continue
        for word in cmd.words():
            table[word.lstrip("/").lower()] = (execution.rpc_method, execution.rpc_params)
    return table


DEFAULT_COMMAND_REGISTRY = CommandRegistry(_build_default_command_table())
