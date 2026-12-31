"""Channel protocol types: IncomingMessage, OutgoingMessage, Channel Protocol."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

import structlog
from pydantic import BaseModel, Field

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Message models (external API data → Pydantic)
# ---------------------------------------------------------------------------


class UnsupportedChannelOperation(RuntimeError):  # noqa: N818
    """Raised when a public channel API does not expose an operation."""

    def __init__(self, *, channel: str, operation: str, reason: str) -> None:
        self.channel = channel
        self.operation = operation
        self.reason = reason
        super().__init__(f"{channel}.{operation} is unsupported: {reason}")


class Attachment(BaseModel):
    """File or media attachment on a message."""

    name: str
    mime_type: str | None = None
    url: str | None = None
    data: bytes | None = None
    size: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


#: Metadata key an adapter sets to ``True`` only when the platform itself proved the
#: message is a one-to-one direct message from a human in the bot's own workspace:
#: a Telegram private chat whose id is the sender's, a Slack ``im`` (a ``D``
#: conversation) from this workspace, a Discord type-1 channel outside any guild,
#: never a bot or webhook. ``is_group: False`` is not that proof (a Slack
#: multi-person DM, an uncached Discord channel and an unknown Telegram chat type
#: all read as not a group). Absent means unproven; only a proven message can be
#: your own direct message (``agentos.tools.authority.owner_dm``).
DIRECT_1TO1_METADATA_KEY = "is_direct_1to1"

#: Metadata key an adapter (or the dispatch path) sets to ``True`` when the message
#: text is not what the sender typed themself, on the platform's own word: a
#: forwarded or shared message (Telegram ``forward_origin``, a Discord forward's
#: ``message_snapshots``, a Slack shared message), text another bot composed
#: (Telegram ``via_bot``), a voice or audio note (its text is a transcript), a
#: button press the adapter turns into a message, and a debounce batch of several
#: messages. Absent means nothing says otherwise: a plain typed message never
#: carries it. Read by ``agentos.permission_judge.owner_request_for_turn``: such a
#: message is never "the owner's own words" for Auto mode's judge.
NOT_TYPED_METADATA_KEY = "not_typed_by_sender"


class IncomingMessage(BaseModel):
    """Normalized inbound message from any channel.

    Metadata contract for channel adapters:
    - ``conversation_kind``: one of ``dm``, ``group``, ``group_dm``,
      ``thread``, ``topic``, or ``interaction``.
    - ``native_message_id``: platform-native message id.
    - ``native_chat_id``: platform-native chat, channel, or room id.
    - ``native_thread_id``: platform-native thread or topic id.
    - ``native_parent_id``: platform-native parent message id.
    - ``native_parent_channel_id``: platform-native parent channel id.
    - ``native_root_id``: platform-native root message id.
    - ``reply_target_id``: platform-native message id to reply to.
    - ``interaction_type``: explicit native interaction kind, such as
      ``slash_command``.
    - ``is_group``: bool consumed by ``ChannelManager`` for session keys.
    - ``is_direct_1to1``: ``True`` only when the platform proved a one-to-one
      direct message (:data:`DIRECT_1TO1_METADATA_KEY`).
    - ``dm_thread_scoped``: bool opt-in for adapters whose DM surface is
      itself threaded (email). When true, ``ChannelManager`` appends
      ``native_thread_id`` to the DM session key so each thread is its own
      session. Adapters that merely carry a thread id on a DM leave it unset
      and keep one session per peer.
    """

    sender_id: str
    channel_id: str
    content: str
    attachments: list[Attachment] = []
    metadata: dict[str, Any] = {}


class OutgoingMessage(BaseModel):
    """Normalized outbound message to any channel."""

    content: str
    attachments: list[Attachment] = []
    metadata: dict[str, Any] = {}
    reply_to: str | None = None


# ---------------------------------------------------------------------------
# Channel Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class Channel(Protocol):
    """Abstract channel adapter protocol."""

    async def receive(self) -> IncomingMessage:
        """Block until an inbound message arrives and return it."""
        ...

    async def send(self, message: OutgoingMessage) -> None:
        """Deliver an outbound message to the channel."""
        ...

    async def edit(self, message_id: str, content: str) -> None:
        """Edit a previously sent message by ID."""
        ...

    async def delete(self, message_id: str) -> None:
        """Delete a previously sent message by ID."""
        ...


@runtime_checkable
class ManagedChannel(Channel, Protocol):
    """Channel with lifecycle management (start/stop/health).

    External channels (Slack, Discord, Telegram) that need connection
    management implement this. Simple channels (Terminal, WebSocket)
    only need the base Channel protocol.

    Async-lifecycle convention
    --------------------------
    Adapters whose underlying SDK exposes only an infinite-loop entry
    point MUST wrap that loop in ``asyncio.create_task(...)`` spawned
    from ``start()`` and return once the task is registered. ``stop()``
    cancels the task and awaits its completion. ``ChannelManager``
    relies on this contract to bound ``start_all()`` with a 30 s
    timeout by default.
    Adapters with known slow cold starts may expose ``startup_timeout_s``.

    metadata['is_group'] contract
    -----------------------------
    Every ``IncomingMessage`` yielded from ``receive()`` MUST set
    ``metadata['is_group']: bool`` — ``True`` for group / room
    messages, ``False`` for DMs. ``ChannelManager._build_session_key``
    reads this flag first; it falls back to legacy hardcoded
    Slack / Discord checks for backward compatibility with
    older adapters.
    """

    async def start(self) -> None:
        """Validate credentials, open connections, start background tasks."""
        ...

    async def stop(self) -> None:
        """Close connections, cancel background tasks, release resources."""
        ...

    async def health_check(self) -> ChannelHealth:
        """Return current health status of the adapter."""
        ...


class ConnectionReporter:
    """Mixin for an adapter that notices its own connection come and go.

    ``ChannelManager`` sets ``on_connection_change`` on every adapter that has
    the attribute, and reads the new state through ``health_check()``. Call
    ``_set_connected`` where the connection drops or returns by itself; in
    ``start()`` and ``stop()`` assign ``_connected``, since the manager knows
    about those. The callback must run on the gateway's event loop.
    """

    on_connection_change: Callable[[], None] | None = None
    _connected: bool

    def _set_connected(self, connected: bool) -> None:
        if self._connected == connected:
            return
        self._connected = connected
        self._report_connection_change()

    def _report_connection_change(self) -> None:
        if self.on_connection_change is None:
            return
        try:
            self.on_connection_change()
        except Exception as exc:  # noqa: BLE001 - a listener must not break the connection
            log.warning("channel.connection_change_failed", error_type=type(exc).__name__)


# ---------------------------------------------------------------------------
# Internal channel state (dataclass for speed)
# ---------------------------------------------------------------------------


@dataclass
class ChannelMeta:
    """Internal runtime metadata for a channel instance."""

    channel_id: str
    label: str
    markdown_capable: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChannelHealth:
    """Health status of a channel adapter."""

    connected: bool
    bot_user_id: str | None = None
    last_message_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class DeliveryTargetResolution:
    """Resolved outbound delivery target for a managed channel."""

    ok: bool
    adapter: Any | None = None
    adapter_name: str = ""
    channel_type: str = ""
    to: str = ""
    account_id: str = ""
    thread_id: str = ""
    reason: str | None = None
