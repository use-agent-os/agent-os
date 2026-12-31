"""DiscordChannel: adapter for Discord Bot Gateway (WebSocket) and REST API."""

from __future__ import annotations

import asyncio
import json
import random
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, cast

import httpx
import structlog
import websockets
import websockets.asyncio.client
from pydantic import BaseModel, field_validator

from agentos.channel_pairing import ChannelPairingStore
from agentos.channels._admission import SenderAdmission, normalize_user_ids
from agentos.channels._attachment_io import (
    attachment_limit_for_mime,
    ensure_declared_size_within_limit,
    fetch_httpx_bytes_limited,
    preferred_attachment_mime,
)
from agentos.channels._util import (
    AccessDecision,
    ChannelAccessPolicy,
    EventDedupeCache,
    RateLimiter,
    StreamThrottle,
    check_channel_file_size,
    retry_request,
    split_stream_segment,
    split_text_for_limit,
)
from agentos.channels.contract import (
    ChannelCapabilities,
    ChannelCapabilityProfile,
    ChannelPlatformCapability,
    ChannelPlatformCapabilityStatus,
    ChannelPlatformCategories,
    ChannelPlatformManifest,
    ChannelSendResult,
)
from agentos.channels.types import (
    DIRECT_1TO1_METADATA_KEY,
    NOT_TYPED_METADATA_KEY,
    Attachment,
    ChannelHealth,
    ConnectionReporter,
    IncomingMessage,
    OutgoingMessage,
)
from agentos.engine.native_commands import discord_application_commands
from agentos.env import trust_env as _trust_env
from agentos.util.bounded_registry import BoundedRegistry

log = structlog.get_logger(__name__)

_DISCORD_MENTION_RE = re.compile(r"<@!?(\d+)>")
_DISCORD_DM_CHANNEL_TYPES = {1}
_DISCORD_GROUP_DM_CHANNEL_TYPES = {3}
_DISCORD_THREAD_CHANNEL_TYPES = {10, 11, 12}
_DISCORD_APPLICATION_COMMAND_INTERACTION_TYPE = 2
_DISCORD_DEFERRED_CHANNEL_MESSAGE_RESPONSE_TYPE = 5
_DISCORD_MESSAGE_TEXT_LIMIT = 2000
#: Ceiling on the channel-type / thread-parent caches fed by gateway events. A
#: busy guild emits these for every channel and thread it ever creates, so the
#: caches evict least-recently-used entries instead of growing for the life
#: of the connection. Sized for channels, not sessions, hence the override.
_MAX_CACHED_CHANNEL_CONTEXTS = 10_000
#: A guildless channel's type lookup (``GET /channels/{id}``) is awaited before its
#: message is handled, so it is short; one that failed is not retried for that
#: channel until the backoff has passed (its messages stay unproven meanwhile).
_CHANNEL_TYPE_LOOKUP_TIMEOUT_S = 3.0
_CHANNEL_TYPE_LOOKUP_BACKOFF_S = 60.0

#: Close codes after which Discord says not to reconnect, and what to do about
#: them. https://docs.discord.com/developers/topics/opcodes-and-status-codes
_PERMANENT_CLOSE_CODES = {
    4004: "authentication failed: the bot token is wrong or was revoked",
    4010: "invalid shard",
    4011: "sharding required: the bot is in too many servers for one connection",
    4012: "invalid gateway API version",
    4013: "invalid intents",
    4014: (
        "disallowed intents: turn on the Message Content intent for the bot "
        "in the Discord Developer Portal"
    ),
}
#: Close codes after which the old session cannot be resumed, only a new one opened.
_SESSION_LOST_CLOSE_CODES = frozenset({4007, 4009})


def _permanent_close_reason(code: int | None) -> str | None:
    detail = _PERMANENT_CLOSE_CODES.get(code or 0)
    return f"Discord closed the connection ({code}): {detail}" if detail else None


class DiscordPermanentCloseError(RuntimeError):
    """Discord ended the login with a close code that no reconnect can fix."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.terminal_reason = reason


# Gateway intents bitmask
GATEWAY_INTENTS = (
    (1 << 0)  # GUILDS
    | (1 << 9)  # GUILD_MESSAGES
    | (1 << 12)  # DIRECT_MESSAGES
    | (1 << 15)  # MESSAGE_CONTENT (privileged)
    | (1 << 10)  # GUILD_MESSAGE_REACTIONS
)

# Channel-contract constants pinned by the adapter audit.
CAPABILITY_TIER = "GREEN-shipping"

# Discord is a DM/group channel; runtime capability and sandbox policy still apply.
DM_SAFETY_TIERS: tuple[str, ...] = ("safe", "confirm")

RETRYABLE_ERROR_CLASSES: tuple[str, ...] = (
    "transport_transient",
    "rate_limited",
    "channel_degraded",
)
FATAL_ERROR_CLASSES: tuple[str, ...] = (
    "auth_invalid",
    "payload_rejected",
    "target_missing",
    "contract_violation",
)


class DiscordChannelConfig(BaseModel):
    """Pydantic config for Discord channel adapter."""

    name: str = "discord"
    token: str
    application_id: str = ""
    default_channel_id: str = ""
    api_base: str = "https://discord.com/api/v10"
    gateway_url: str = "wss://gateway.discord.gg/?v=10&encoding=json"
    intents: int = GATEWAY_INTENTS
    reconnect_max_retries: int = 5
    reconnect_base_delay_s: float = 1.0
    # Off: typing for the whole turn, then the finished reply in one message.
    stream_replies: bool = False
    # Sender admission (see ``agentos.channels._admission``). With neither set
    # the channel refuses every inbound sender.
    allowed_user_ids: list[str] = []
    pairing_enabled: bool = False

    model_config = {}  # explicit params only; no env loading

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _normalize_allowed_user_ids(cls, value: Any) -> list[str]:
        return normalize_user_ids(value)


@dataclass
class _GatewayState:
    session_id: str | None = None
    sequence: int | None = None
    resume_url: str | None = None
    heartbeat_interval_ms: int = 41250
    last_heartbeat_ack: bool = True


_SUBCOMMAND_OPTION_TYPES = frozenset({1, 2})  # SUB_COMMAND, SUBCOMMAND_GROUP


def _command_content_from_options(command_name: str, options: object) -> str:
    """Reconstruct the normalized ``/command`` string from interaction data.

    Keeps falsy option values (``0``, ``False``, ``""``) instead of dropping
    them, and descends into subcommands (type 1) and subcommand groups
    (type 2), whose names belong to the command path rather than the
    argument list.
    """
    parts = [f"/{command_name}"]

    def _walk(opts: object) -> None:
        if not isinstance(opts, list):
            return
        for opt in opts:
            if not isinstance(opt, dict):
                continue
            if opt.get("type") in _SUBCOMMAND_OPTION_TYPES and isinstance(opt.get("name"), str):
                parts.append(opt["name"])
                _walk(opt.get("options"))
            elif "value" in opt:
                parts.append(str(opt["value"]))

    _walk(options)
    return " ".join(parts).strip()


@dataclass
class DiscordChannel(ConnectionReporter):
    """Channel adapter for Discord via Gateway WebSocket and REST API.

    Uses the ``websockets`` library for the gateway connection
    and ``httpx.AsyncClient`` for REST calls.
    """

    config: DiscordChannelConfig
    bot_user_id: str | None = None
    supports_slash_commands: bool = True
    pairing_store: ChannelPairingStore = field(default_factory=ChannelPairingStore)
    # Replaced in ``__post_init__`` by the strict policy derived from the
    # config's sender admission; ``evaluate_access`` is what dispatch uses.
    policy: ChannelAccessPolicy = field(
        default_factory=lambda: ChannelAccessPolicy(allowlist_enabled=True)
    )

    _queue: asyncio.Queue[IncomingMessage] = field(
        default_factory=asyncio.Queue, init=False, repr=False
    )
    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)
    _connected: bool = field(default=False, init=False, repr=False)
    _last_message_at: datetime | None = field(default=None, init=False, repr=False)
    _ws: Any = field(default=None, init=False, repr=False)
    _state: _GatewayState = field(default_factory=_GatewayState, init=False, repr=False)
    _heartbeat_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _dispatch_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _reconnect_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    _reconnecting: bool = field(default=False, init=False, repr=False)
    # Bumped at the end of each successful _do_reconnect. Concurrent callers
    # snapshot this before taking the lock so a second waiter does not IDENTIFY
    # again on a socket the first waiter already replaced.
    _reconnect_generation: int = field(default=0, init=False, repr=False)
    # Consecutive failed reconnect attempts. Reset by READY or RESUMED only: a
    # login Discord refuses also gets as far as IDENTIFY;
    # when it reaches config.reconnect_max_retries the channel goes dead
    # (_connected=False) instead of spinning forever or dying with an
    # unobserved task exception.
    _reconnect_failures: int = field(default=0, init=False, repr=False)
    # A reconnect got its socket, but READY or RESUMED has not come yet.
    _awaiting_ready: bool = field(default=False, init=False, repr=False)
    # A reconnect attempt failed and none has succeeded since. ``_connected``
    # stays True meanwhile: it is what keeps the dispatch loop trying.
    _link_down: bool = field(default=False, init=False, repr=False)
    # Why Discord closed the connection for good; an operator restart clears it.
    _terminal_reason: str | None = field(default=None, init=False, repr=False)
    _dedupe: EventDedupeCache = field(
        default_factory=lambda: EventDedupeCache(max_size=10_000),
        init=False,
        repr=False,
    )
    _rate_limiter: RateLimiter = field(default_factory=RateLimiter, init=False, repr=False)
    _sent_messages: BoundedRegistry[str, str] = field(
        default_factory=lambda: BoundedRegistry(
            name="DiscordChannel._sent_messages",
            max_entries=_MAX_CACHED_CHANNEL_CONTEXTS,
        ),
        init=False,
        repr=False,
    )
    _channel_types: BoundedRegistry[str, int] = field(
        default_factory=lambda: BoundedRegistry(
            name="DiscordChannel._channel_types",
            max_entries=_MAX_CACHED_CHANNEL_CONTEXTS,
        ),
        init=False,
        repr=False,
    )
    _channel_type_lookup_failed: BoundedRegistry[str, bool] = field(
        default_factory=lambda: BoundedRegistry(
            name="DiscordChannel._channel_type_lookup_failed",
            max_entries=_MAX_CACHED_CHANNEL_CONTEXTS,
            ttl_seconds=_CHANNEL_TYPE_LOOKUP_BACKOFF_S,
        ),
        init=False,
        repr=False,
    )
    _thread_parent_channels: BoundedRegistry[str, str] = field(
        default_factory=lambda: BoundedRegistry(
            name="DiscordChannel._thread_parent_channels",
            max_entries=_MAX_CACHED_CHANNEL_CONTEXTS,
        ),
        init=False,
        repr=False,
    )
    _admission: SenderAdmission = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._admission = SenderAdmission(
            channel_name=self.config.name,
            platform_label="Discord",
            allowed_user_ids=frozenset(self.config.allowed_user_ids),
            pairing_enabled=self.config.pairing_enabled,
            pairing_store=self.pairing_store,
        )
        self.policy = self._admission.strict_policy()

    # ------------------------------------------------------------------
    # Sender admission
    # ------------------------------------------------------------------

    def evaluate_access(
        self,
        message: IncomingMessage,
        *,
        is_group: bool,
        mentioned: bool,
    ) -> AccessDecision:
        return self._admission.evaluate(message.sender_id, is_group=is_group, mentioned=mentioned)

    def record_access_denial(self, message: IncomingMessage, reason: str) -> None:
        self._admission.record_denial(message, reason)

    async def notify_access_denied(self, message: IncomingMessage) -> None:
        notice = self._admission.denial_notice(message)
        if notice is None and message.metadata.get("interaction_type") == "slash_command":
            # The interaction was already deferred ("thinking..."); answer it
            # so the refused user is not left waiting on a reply that never comes.
            notice = "You are not authorized to use this bot."
        if notice is None:
            return
        await self.send(self.build_reply_message(notice, message))

    def access_snapshot(self) -> dict[str, Any]:
        return self._admission.snapshot()

    def resolve_access_request(self, sender_id: str, *, approved: bool) -> dict[str, Any]:
        return self._admission.resolve_request(sender_id, approved=approved)

    def revoke_sender(self, sender_id: str) -> str:
        return self._admission.revoke(sender_id)

    async def notify_access_resolution(
        self,
        request: dict[str, Any],
        *,
        approved: bool,
    ) -> None:
        chat_id = str(request.get("chat_id") or "")
        if not chat_id:
            return
        content = (
            "This Discord connection is paired. Send your message again to continue."
            if approved
            else "This Discord pairing request was denied."
        )
        await self.send(OutgoingMessage(content=content, reply_to=chat_id))

    @property
    def stream_update_strategy(self) -> str:
        """How dispatch keeps the chat informed while a reply is produced.

        ``send_streaming`` is always available, so without this the stream
        policy would live-edit every Discord reply. Unless the channel opts in
        with ``stream_replies``, it gets the typing keepalive for the whole run
        and one finished message instead.
        """
        return "adapter_stream" if self.config.stream_replies else "typing_final"

    @property
    def capability_profile(self) -> ChannelCapabilityProfile:
        return ChannelCapabilityProfile(
            channel_type="discord",
            group_chat=True,
            mentions=True,
            typing_indicator=True,
            streaming=True,
            native_file_upload=True,
            media=True,
            reactions=True,
            inbound_reactions=True,
            threads=True,
            group_dm=True,
            edit=True,
            delete=True,
            transports=("websocket",),
        )

    @property
    def platform_capability_manifest(self) -> ChannelPlatformManifest:
        return ChannelPlatformManifest.from_channel_profile(
            self.capability_profile,
            has_send_file=True,
            has_inbound_attachment_resolver=True,
        ).with_capabilities(
            ChannelPlatformCapability(
                category=ChannelPlatformCategories.FILES,
                status=ChannelPlatformCapabilityStatus.SUPPORTED,
                tools=("multipart/form-data message attachments",),
                mutates=True,
                notes=("Discord file delivery attaches files to create-message requests.",),
            ),
            ChannelPlatformCapability(
                category=ChannelPlatformCategories.ATTACHMENTS,
                status=ChannelPlatformCapabilityStatus.SUPPORTED,
                tools=("attachment.url",),
                notes=("Inbound Discord attachments are downloaded from message attachment URLs.",),
            ),
            ChannelPlatformCapability(
                category=ChannelPlatformCategories.THREADS,
                status=ChannelPlatformCapabilityStatus.SUPPORTED,
                notes=("Discord thread channels are detected from channel type metadata.",),
            ),
        )

    @property
    def capabilities(self) -> frozenset[str]:
        return self.capability_profile.capability_tags()

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.config.api_base,
                timeout=30.0,
                trust_env=_trust_env(),
            )
        return self._client

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bot {self.config.token}"}

    # ------------------------------------------------------------------
    # Gateway WebSocket helpers
    # ------------------------------------------------------------------

    async def _connect_ws(self, url: str) -> Any:
        ws = await websockets.asyncio.client.connect(url)
        return ws

    async def _ws_send(self, payload: dict[str, Any]) -> None:
        if self._ws is not None:
            await self._ws.send(json.dumps(payload))

    async def _ws_recv(self) -> dict[str, Any]:
        raw = await self._ws.recv()
        return cast(dict[str, Any], json.loads(raw))

    async def _close_ws(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def _fetch_gateway_url(self) -> str:
        client = self._get_client()
        resp = await client.get("/gateway/bot", headers=self._auth_headers())
        resp.raise_for_status()
        return cast(str, resp.json()["url"]) + "?v=10&encoding=json"

    async def _identify(self) -> None:
        await self._ws_send(
            {
                "op": 2,
                "d": {
                    "token": self.config.token,
                    "intents": self.config.intents,
                    "properties": {
                        "os": "linux",
                        "browser": "agentos",
                        "device": "agentos",
                    },
                },
            }
        )

    # ------------------------------------------------------------------
    # Heartbeat
    # ------------------------------------------------------------------

    async def _heartbeat_loop(self) -> None:
        while self._connected:
            if not self._state.last_heartbeat_ack:
                log.warning("discord.heartbeat_timeout")
                try:
                    await self._reconnect()
                except Exception as exc:  # noqa: BLE001
                    # Reconnect budget exhausted; _connected is already
                    # False. The while-guard exits on the next iteration
                    # without sending another heartbeat into a dead socket.
                    log.warning(
                        "discord.heartbeat_reconnect_contained",
                        error_type=type(exc).__name__,
                        error=str(exc),
                    )
                return
            self._state.last_heartbeat_ack = False
            try:
                await self._ws_send({"op": 1, "d": self._state.sequence})
            except Exception as exc:  # noqa: BLE001
                # A send failure into a dead socket means the connection is
                # gone; treat it like a missed ACK so the reconnect path
                # runs instead of this loop dying with an unobserved exception.
                log.warning(
                    "discord.heartbeat_send_failed",
                    error_type=type(exc).__name__,
                    error=str(exc),
                )
                self._state.last_heartbeat_ack = False
                try:
                    await self._reconnect()
                except Exception:  # noqa: BLE001
                    pass
                return
            await asyncio.sleep(self._state.heartbeat_interval_ms / 1000.0)

    # ------------------------------------------------------------------
    # Reconnection
    # ------------------------------------------------------------------

    async def _reconnect(self) -> None:
        """Re-establish the gateway connection with bounded exponential backoff.

        Concurrent callers wait for the in-flight reconnect rather than
        no-op returning: the dispatch loop keeps receiving after a
        reconnect and must not race past a still-closed socket. A second
        waiter that arrived after the socket was already replaced skips
        a duplicate IDENTIFY.

        Exceptions from ``_do_reconnect`` are contained and retried up to
        ``reconnect_max_retries``; a connection that ended before READY or
        RESUMED counts as a failed attempt too. When retries are exhausted,
        or Discord closed with a code that no reconnect can fix, the channel
        is marked dead (``_connected=False``) so the dispatch loop exits
        and operators see an accurate status.
        """
        generation = self._reconnect_generation
        async with self._reconnect_lock:
            if not self._connected:
                return
            if generation != self._reconnect_generation:
                log.info("discord.reconnect_skipped_already_in_flight")
                return
            self._reconnecting = True
            error: Exception | None = None
            if self._awaiting_ready:
                error = ConnectionError("connection ended before READY or RESUMED")
            try:
                while True:
                    if self._stopped_by_close_code():
                        return
                    if error is not None:
                        await self._note_reconnect_failure(error)
                    try:
                        await self._do_reconnect()
                    except Exception as exc:  # noqa: BLE001
                        error = exc
                        continue
                    self._awaiting_ready = True
                    self._reconnect_generation += 1
                    return
            finally:
                self._reconnecting = False

    def _stopped_by_close_code(self) -> bool:
        """Act on the code Discord closed the socket with; True when it is permanent."""
        code = getattr(self._ws, "close_code", None)
        if code in _SESSION_LOST_CLOSE_CODES:
            self._state.session_id = None
            self._state.sequence = None
        reason = _permanent_close_reason(code)
        if reason is None:
            return False
        log.error("discord.connection_refused", code=code, reason=reason)
        self._terminal_reason = reason
        self._give_up()
        return True

    async def _note_reconnect_failure(self, exc: Exception) -> None:
        """Count a failed attempt and back off, or give up and raise it."""
        self._reconnect_failures += 1
        backoff = min(
            60.0,
            self.config.reconnect_base_delay_s * (2 ** max(0, self._reconnect_failures - 1)),
        )
        log.warning(
            "discord.reconnect_attempt_connect_failed",
            attempt=self._reconnect_failures,
            max_retries=self.config.reconnect_max_retries,
            backoff_s=round(backoff, 3),
            error_type=type(exc).__name__,
            error=str(exc),
        )
        if self._reconnect_failures >= self.config.reconnect_max_retries:
            log.error(
                "discord.reconnect_exhausted",
                attempts=self._reconnect_failures,
                max_retries=self.config.reconnect_max_retries,
            )
            self._give_up()
            raise exc
        self._set_link_down(True)
        await asyncio.sleep(backoff)

    def _give_up(self) -> None:
        self._set_connected(False)
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            self._heartbeat_task.cancel()

    def _set_link_down(self, down: bool) -> None:
        if self._link_down != down:
            self._link_down = down
            self._report_connection_change()

    def _note_link_ready(self) -> None:
        """READY or RESUMED: Discord accepted the login."""
        self._awaiting_ready = False
        if self._reconnect_failures:
            log.info("discord.reconnect_recovered", after_failures=self._reconnect_failures)
            self._reconnect_failures = 0
        self._set_link_down(False)

    async def _do_reconnect(self) -> None:
        log.info("discord.reconnecting", session_id=self._state.session_id)
        current = asyncio.current_task()
        if self._heartbeat_task is not None and self._heartbeat_task is not current:
            self._heartbeat_task.cancel()
            self._heartbeat_task = None
        await self._close_ws()

        url = self._state.resume_url or await self._fetch_gateway_url()
        self._ws = await self._connect_ws(url)
        hello = await self._ws_recv()
        self._state.heartbeat_interval_ms = hello["d"]["heartbeat_interval"]

        if self._state.session_id and self._state.sequence is not None:
            await self._ws_send(
                {
                    "op": 6,
                    "d": {
                        "token": self.config.token,
                        "session_id": self._state.session_id,
                        "seq": self._state.sequence,
                    },
                }
            )
        else:
            await self._identify()

        self._state.last_heartbeat_ack = True
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    # ------------------------------------------------------------------
    # Dispatch loop
    # ------------------------------------------------------------------

    async def _dispatch_loop(self) -> None:
        while self._connected:
            try:
                if self._reconnecting:
                    # The heartbeat is replacing the socket: wait for it below.
                    raise websockets.exceptions.ConnectionClosedError(None, None)
                raw = await self._ws_recv()
            except (
                websockets.exceptions.ConnectionClosed,
                websockets.exceptions.ConnectionClosedError,
                websockets.exceptions.ConnectionClosedOK,
            ):
                if self._connected:
                    try:
                        await self._reconnect()
                    except Exception as exc:  # noqa: BLE001
                        log.warning(
                            "discord.connection_closed_reconnect_contained",
                            error_type=type(exc).__name__,
                            error=str(exc),
                        )
                    if not self._connected:
                        return
                    continue
                return

            op = raw.get("op")
            if op == 0:  # Dispatch
                self._state.sequence = raw.get("s")
                event_type = raw.get("t")
                data = raw.get("d", {})
                await self._handle_dispatch(event_type, data)
            elif op == 1:  # Heartbeat request
                await self._ws_send({"op": 1, "d": self._state.sequence})
            elif op == 7:  # Reconnect
                try:
                    await self._reconnect()
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "discord.op7_reconnect_contained",
                        error_type=type(exc).__name__,
                        error=str(exc),
                    )
                if not self._connected:
                    return
                continue
            elif op == 9:  # Invalid Session
                resumable = raw.get("d", False)
                if not resumable:
                    self._state.session_id = None
                    self._state.sequence = None
                await asyncio.sleep(1 + random.random() * 4)
                try:
                    await self._reconnect()
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "discord.op9_reconnect_contained",
                        error_type=type(exc).__name__,
                        error=str(exc),
                    )
                if not self._connected:
                    return
                continue
            elif op == 11:  # Heartbeat ACK
                self._state.last_heartbeat_ack = True

    async def _handle_dispatch(self, event_type: str | None, data: dict[str, Any]) -> None:
        if event_type == "READY":
            self._state.session_id = data["session_id"]
            self._state.resume_url = data.get("resume_gateway_url")
            self.bot_user_id = data["user"]["id"]
            log.info(
                "discord.ready",
                user=data["user"]["username"],
                guilds=len(data.get("guilds", [])),
            )
            self._note_link_ready()
        elif event_type == "MESSAGE_CREATE":
            if data.get("author", {}).get("id") == self.bot_user_id:
                return
            msg_id = str(data.get("id") or "")
            if msg_id and not self._dedupe.check_and_add(f"message:{msg_id}"):
                return
            await self._learn_dm_channel_type(data)
            msg = self.parse_event(self._annotate_channel_context(data))
            self.enqueue(msg)
        elif event_type == "MESSAGE_REACTION_ADD":
            reaction_key = self._reaction_dedupe_key(data)
            if reaction_key and not self._dedupe.check_and_add(reaction_key):
                return
            self._enqueue_reaction(self._annotate_channel_context(data))
        elif event_type == "INTERACTION_CREATE":
            interaction_type = data.get("type")
            if interaction_type == 3:  # Message Component (button click)
                await self._handle_discord_component_interaction(data)
                return
            if interaction_type != _DISCORD_APPLICATION_COMMAND_INTERACTION_TYPE:
                return
            interaction_id = str(data.get("id") or "")
            if interaction_id and not self._dedupe.check_and_add(f"interaction:{interaction_id}"):
                return
            await self._handle_interaction(self._annotate_channel_context(data))
        elif event_type in {"CHANNEL_CREATE", "CHANNEL_UPDATE", "THREAD_CREATE", "THREAD_UPDATE"}:
            self._cache_channel_context(data)
        elif event_type == "GUILD_CREATE":
            for channel in data.get("channels", []):
                if isinstance(channel, dict):
                    self._cache_channel_context(channel)
            for thread in data.get("threads", []):
                if isinstance(thread, dict):
                    self._cache_channel_context(thread)
        elif event_type == "THREAD_LIST_SYNC":
            for thread in data.get("threads", []):
                if isinstance(thread, dict):
                    self._cache_channel_context(thread)
        elif event_type == "RESUMED":
            log.info("discord.resumed")
            self._note_link_ready()

    def _cache_channel_context(self, data: dict[str, Any]) -> None:
        channel_id = data.get("id")
        channel_type = self._channel_type(data.get("type"))
        if isinstance(channel_id, str) and channel_id and channel_type is not None:
            self._channel_types[channel_id] = channel_type
        parent_id = data.get("parent_id")
        if isinstance(channel_id, str) and channel_id and isinstance(parent_id, str) and parent_id:
            self._thread_parent_channels[channel_id] = parent_id

    async def _learn_dm_channel_type(self, data: dict[str, Any]) -> None:
        """Ask Discord for the type of a guildless channel the cache does not know.

        ``MESSAGE_CREATE`` need not say whether a guildless channel is a one-to-one DM
        (type 1) or a group DM (type 3), and only the first proves a direct message
        (:data:`DIRECT_1TO1_METADATA_KEY`). When the lookup fails the type stays unknown,
        and the message is not proven; that channel is not looked up again until
        :data:`_CHANNEL_TYPE_LOOKUP_BACKOFF_S` has passed, so a rate-limited or down
        API does not hold up every message.
        """
        channel_id = data.get("channel_id")
        if (
            data.get("guild_id") is not None
            or "channel_type" in data
            or not isinstance(channel_id, str)
            or not channel_id
            or self._channel_types.get(channel_id) is not None
            or channel_id in self._channel_type_lookup_failed
        ):
            return
        try:
            resp = await self._get_client().get(
                f"/channels/{channel_id}",
                headers=self._auth_headers(),
                timeout=_CHANNEL_TYPE_LOOKUP_TIMEOUT_S,
            )
            resp.raise_for_status()
            channel = resp.json()
        except Exception as exc:
            log.warning("discord.channel_type_lookup_failed", error=str(exc))
            self._channel_type_lookup_failed[channel_id] = True
            return
        if isinstance(channel, dict) and str(channel.get("id") or "") == channel_id:
            self._cache_channel_context(channel)
        if self._channel_types.get(channel_id) is None:
            self._channel_type_lookup_failed[channel_id] = True

    def _annotate_channel_context(self, data: dict[str, Any]) -> dict[str, Any]:
        channel_id = data.get("channel_id")
        if not isinstance(channel_id, str) or not channel_id:
            return data
        enriched = dict(data)
        # ``get`` marks the entry recently used, so a channel that is still
        # active is not the one evicted when new channels arrive.
        if "channel_type" not in enriched:
            channel_type = self._channel_types.get(channel_id)
            if channel_type is not None:
                enriched["channel_type"] = channel_type
        if "thread_parent_channel_id" not in enriched:
            parent_id = self._thread_parent_channels.get(channel_id)
            if parent_id is not None:
                enriched["thread_parent_channel_id"] = parent_id
        return enriched

    @staticmethod
    def _reaction_dedupe_key(data: dict[str, Any]) -> str:
        emoji = data.get("emoji", {})
        emoji_key = emoji.get("id") or emoji.get("name") or ""
        if not data.get("message_id") or not data.get("user_id") or not emoji_key:
            return ""
        return f"reaction:{data.get('message_id', '')}:{data.get('user_id', '')}:{emoji_key}"

    def _enqueue_reaction(self, data: dict[str, Any]) -> None:
        user_id = data.get("user_id", "unknown")
        channel_id = data.get("channel_id", "unknown")
        emoji = data.get("emoji", {})
        channel_type = self._channel_type(data.get("channel_type"))
        thread_id = self._native_thread_id(data, channel_type)
        conversation_kind = self._conversation_kind(data, channel_type, thread_id)
        parent_channel_id = data.get("thread_parent_channel_id")
        msg = IncomingMessage(
            sender_id=user_id,
            channel_id=channel_id,
            content="",
            metadata={
                "event_type": "MESSAGE_REACTION_ADD",
                "message_id": data.get("message_id"),
                "emoji_name": emoji.get("name", ""),
                "emoji_id": emoji.get("id"),
                "guild_id": data.get("guild_id"),
                "channel_type": channel_type,
                "is_group": conversation_kind in {"group", "group_dm", "thread", "topic"},
                "conversation_kind": conversation_kind,
                "native_message_id": data.get("message_id"),
                "native_chat_id": channel_id,
                "native_thread_id": thread_id,
                "native_parent_channel_id": parent_channel_id,
                "reply_target_id": data.get("message_id"),
            },
        )
        self.enqueue(msg)

    async def _defer_interaction_response(
        self,
        interaction_id: str,
        interaction_token: str,
    ) -> bool:
        try:
            response = await self._get_client().post(
                f"/interactions/{interaction_id}/{interaction_token}/callback",
                json={"type": _DISCORD_DEFERRED_CHANNEL_MESSAGE_RESPONSE_TYPE},
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            status_code = (
                exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            )
            log.warning(
                "discord.interaction_ack_failed",
                interaction_id=interaction_id,
                error_type=type(exc).__name__,
                status_code=status_code,
            )
            return False
        log.debug("discord.interaction_deferred", interaction_id=interaction_id)
        return True

    async def send_setup_card(self, user_id: str, view: dict[str, Any]) -> str | None:
        """Send a setup proposal's card to *user_id*'s DM; return ``<dm channel>|<message id>``.

        The DM channel is opened for that user id (``POST /users/@me/channels``), so the card
        cannot land in a guild channel. Raises when Discord refuses (DMs closed to the bot).
        """
        from agentos.channels._setup_cards import discord_card

        client = self._get_client()
        await self._rate_limiter.acquire()
        opened = await retry_request(
            client.post,
            "/users/@me/channels",
            json={"recipient_id": str(user_id)},
            headers=self._auth_headers(),
        )
        opened.raise_for_status()
        dm_channel = str(opened.json().get("id") or "")
        if not dm_channel:
            return None
        await self._rate_limiter.acquire()
        sent = await retry_request(
            client.post,
            f"/channels/{dm_channel}/messages",
            json=discord_card(view),
            headers=self._auth_headers(),
        )
        sent.raise_for_status()
        message_id = str(sent.json().get("id") or "")
        return f"{dm_channel}|{message_id}" if message_id else None

    async def update_setup_card(self, ref: str, view: dict[str, Any]) -> None:
        """Rewrite a setup card (``<dm channel>|<message id>``) as closed, without components."""
        from agentos.channels._setup_cards import discord_closed

        channel_id, _, message_id = ref.partition("|")
        await self._rate_limiter.acquire()
        resp = await retry_request(
            self._get_client().patch,
            f"/channels/{channel_id}/messages/{message_id}",
            json=discord_closed(view),
            headers=self._auth_headers(),
        )
        resp.raise_for_status()

    async def _handle_setup_component(self, data: dict[str, Any], custom_id: str) -> None:
        """A press on a setup card. Authenticated by the Gateway event; decided by the gateway."""
        from agentos.gateway.setup_channels import get_setup_channel_approvals

        member = data.get("member")
        member_user = member.get("user") if isinstance(member, dict) else None
        user = member_user if isinstance(member_user, dict) else data.get("user")
        user_id = str(user.get("id") if isinstance(user, dict) else "")
        channel_id = str(data.get("channel_id") or "")
        # A one-to-one DM interaction carries no guild and no member, comes from a type-1
        # channel (or the bot-DM context). A guild or a group DM (type 3, context 2) is not.
        channel = data.get("channel")
        channel_type = channel.get("type") if isinstance(channel, dict) else None
        is_dm = (
            data.get("guild_id") is None
            and not isinstance(member, dict)
            and bool(user_id)
            and (channel_type == 1 or data.get("context") == 1)
            and channel_type in (None, 1)
        )
        admitted = self.evaluate_access(
            IncomingMessage(sender_id=user_id, channel_id=channel_id, content=""),
            is_group=not is_dm,
            mentioned=True,
        ).admit
        approvals = get_setup_channel_approvals()
        if approvals is None:
            text = "Setup proposals are not available right now."
        else:
            text = (
                await approvals.handle_press(
                    self.config.name,
                    sender_id=user_id,
                    is_dm=is_dm,
                    admitted=admitted,
                    token=custom_id,
                )
            ).text
        try:
            resp = await self._get_client().post(
                f"/interactions/{data.get('id')}/{data.get('token')}/callback",
                json={"type": 4, "data": {"content": text, "flags": 64}},
            )
            resp.raise_for_status()
        except Exception as exc:
            log.warning("discord.setup_component_response_failed", error=str(exc))

    async def _handle_discord_component_interaction(self, data: dict[str, Any]) -> None:
        interaction_id = str(data.get("id") or "")
        if interaction_id and not self._dedupe.check_and_add(f"interaction:{interaction_id}"):
            log.debug(
                "discord.component_interaction_duplicate_dropped",
                interaction_id=interaction_id,
            )
            return

        interaction_data = data.get("data", {})
        custom_id = interaction_data.get("custom_id", "")
        if custom_id.startswith("setup:"):
            await self._handle_setup_component(data, custom_id)
            return
        from agentos.gateway.approval_custody import parse_approval_press

        press = parse_approval_press(custom_id)
        if press is None:
            return
        act, approval_id = press
        approved = act != "deny"

        member = data.get("member")
        member_user = member.get("user") if isinstance(member, dict) else None
        direct_user = data.get("user")
        user = member_user if isinstance(member_user, dict) else direct_user
        user_id = str(user.get("id") if isinstance(user, dict) else "unknown")
        channel_id = str(data.get("channel_id") or "unknown")
        guild_id = data.get("guild_id")
        is_group = guild_id is not None

        # 1. Admission Check: the same sender admission that gates chat turns.
        decision = self.evaluate_access(
            IncomingMessage(sender_id=user_id, channel_id=channel_id, content=""),
            is_group=is_group,
            mentioned=True,
        )
        interaction_token = data.get("token")
        if not decision.admit:
            client = self._get_client()
            try:
                resp = await client.post(
                    f"/interactions/{interaction_id}/{interaction_token}/callback",
                    json={
                        "type": 4,  # CHANNEL_MESSAGE_WITH_SOURCE
                        "data": {
                            "content": "Unauthorized: only admitted users can approve/deny tools.",
                            "flags": 64,  # EPHEMERAL
                        },
                    },
                )
                resp.raise_for_status()
            except Exception as exc:
                log.warning("discord.component_unauthorized_response_failed", error=str(exc))
            return

        from agentos.gateway.approval_queue import get_approval_queue

        queue = get_approval_queue()

        # 2. Retrieve PendingApproval and verify sessionKey match
        try:
            entry = queue.get(approval_id)
        except KeyError:
            client = self._get_client()
            try:
                resp = await client.post(
                    f"/interactions/{interaction_id}/{interaction_token}/callback",
                    json={
                        "type": 4,  # CHANNEL_MESSAGE_WITH_SOURCE
                        "data": {
                            "content": "Error: Approval request not found or expired.",
                            "flags": 64,  # EPHEMERAL
                        },
                    },
                )
                resp.raise_for_status()
            except Exception as exc:
                log.warning("discord.component_keyerror_response_failed", error=str(exc))
            return

        # Custody: only the chat this approval's session is delivered to may
        # answer it (see gateway.approval_custody).
        from agentos.gateway.approval_custody import (
            ALLOW_SESSION_ACTION,
            channel_custody,
            custody_refusal_text,
            log_custody_refusal,
            press_outcome_text,
            resolve_press,
            session_grant_custody,
        )

        direct_1to1 = self._press_is_direct_1to1(data, approval_id, user_id, channel_id)
        custody = channel_custody(
            entry,
            channel_name=self.config.name,
            sender_id=user_id,
            chat_id=channel_id,
            # A positive DM signal only: a proven one-to-one DM (type 1).
            is_dm=direct_1to1,
        )
        if custody.allowed and act == ALLOW_SESSION_ACTION:
            custody = session_grant_custody(
                entry, channel_name=self.config.name, sender_id=user_id, chat_id=channel_id
            )
        if not custody.allowed:
            log_custody_refusal(custody, channel=self.config.name, approval_id=approval_id)
            client = self._get_client()
            try:
                resp = await client.post(
                    f"/interactions/{interaction_id}/{interaction_token}/callback",
                    json={
                        "type": 4,  # CHANNEL_MESSAGE_WITH_SOURCE
                        "data": {
                            "content": custody_refusal_text(custody),
                            "flags": 64,  # EPHEMERAL
                        },
                    },
                )
                resp.raise_for_status()
            except Exception as exc:
                log.warning("discord.component_mismatch_response_failed", error=str(exc))
            return

        # 3. Resolve Approval Queue
        try:
            resumed = resolve_press(queue, entry, act)
        except ValueError:
            client = self._get_client()
            try:
                resp = await client.post(
                    f"/interactions/{interaction_id}/{interaction_token}/callback",
                    json={
                        "type": 4,  # CHANNEL_MESSAGE_WITH_SOURCE
                        "data": {
                            "content": "Error: Approval request was already resolved.",
                            "flags": 64,  # EPHEMERAL
                        },
                    },
                )
                resp.raise_for_status()
            except Exception as exc:
                log.warning("discord.component_valueerror_response_failed", error=str(exc))
            return

        # 4. Respond with UPDATE_MESSAGE
        orig_message = data.get("message", {})
        orig_content = orig_message.get("content", "")
        decision_text = press_outcome_text(act)
        new_content = f"{orig_content}\n\n**{decision_text}**"

        client = self._get_client()
        try:
            resp = await client.post(
                f"/interactions/{interaction_id}/{interaction_token}/callback",
                json={
                    "type": 7,  # UPDATE_MESSAGE
                    "data": {
                        "content": new_content,
                        "components": [],
                    },
                },
            )
            resp.raise_for_status()
        except Exception as exc:
            log.warning("discord.component_response_failed", error=str(exc))

        # 5. Enqueue the virtual message -- unless the turn waiting on this approval
        # took the answer and goes on: a message would start another turn.
        if resumed:
            return
        msg = IncomingMessage(
            sender_id=user_id,
            channel_id=channel_id,
            content="Approve" if approved else "Deny",
            metadata={
                "interaction_type": "component_click",
                "guild_id": data.get("guild_id"),
                "is_group": is_group,
                # A button press, not typed text.
                NOT_TYPED_METADATA_KEY: True,
            },
        )
        if direct_1to1:
            msg.metadata[DIRECT_1TO1_METADATA_KEY] = True
        self.enqueue(msg)

    def _press_is_direct_1to1(
        self, data: dict[str, Any], approval_id: str, user_id: str, channel_id: str
    ) -> bool:
        """Whether a button press came from the presser's own one-to-one DM.

        Discord says so with the payload's ``channel.type`` (1). A payload without the
        channel's type falls back to the proof recorded when the prompt was sent
        (``approval_custody.prompted_in_direct_1to1``): the prompt went to this sender's
        proven 1:1 DM, this chat. Any other type, a guild, a member or a bot is not.
        """
        member = data.get("member")
        user = data.get("user")
        if (
            data.get("guild_id") is not None
            or isinstance(member, dict)
            or not isinstance(user, dict)
            or user.get("bot") is True
        ):
            return False
        channel = data.get("channel")
        channel_type = channel.get("type") if isinstance(channel, dict) else None
        if channel_type is not None:
            return channel_type in _DISCORD_DM_CHANNEL_TYPES
        from agentos.gateway.approval_custody import prompted_in_direct_1to1

        return prompted_in_direct_1to1(
            approval_id, channel_name=self.config.name, chat_id=channel_id, sender_id=user_id
        )

    async def _handle_interaction(self, data: dict[str, Any]) -> None:
        """Parse a slash command interaction into IncomingMessage."""
        interaction_data = data.get("data")
        interaction_id = str(data.get("id") or "")
        interaction_token = str(data.get("token") or "")
        if not isinstance(interaction_data, dict) or not interaction_id or not interaction_token:
            return

        command_name = interaction_data.get("name")
        if not isinstance(command_name, str) or not command_name:
            return
        if not await self._defer_interaction_response(interaction_id, interaction_token):
            return

        member = data.get("member")
        member_user = member.get("user") if isinstance(member, dict) else None
        direct_user = data.get("user")
        user = member_user if isinstance(member_user, dict) else direct_user
        if not isinstance(user, dict):
            user = {}
        channel_id = str(data.get("channel_id") or "unknown")

        # Build content from command name and options
        raw_options = interaction_data.get("options")
        options = raw_options if isinstance(raw_options, list) else []
        content = _command_content_from_options(command_name, options)
        channel_type = self._channel_type(data.get("channel_type"))
        thread_id = self._native_thread_id(data, channel_type)
        conversation_kind = self._conversation_kind(data, channel_type, thread_id)
        parent_channel_id = data.get("thread_parent_channel_id")
        application_id = str(data.get("application_id") or self.config.application_id)

        msg = IncomingMessage(
            sender_id=str(user.get("id") or "unknown"),
            channel_id=channel_id,
            content=content,
            metadata={
                "interaction_type": "slash_command",
                "command_name": command_name,
                "interaction_id": interaction_id,
                "interaction_token": interaction_token,
                "interaction_application_id": application_id,
                "guild_id": data.get("guild_id"),
                "channel_type": channel_type,
                "is_group": conversation_kind in {"group", "group_dm", "thread", "topic"},
                "conversation_kind": conversation_kind,
                "native_message_id": data.get("id"),
                "native_chat_id": channel_id,
                "native_thread_id": thread_id,
                "native_parent_channel_id": parent_channel_id,
                "reply_target_id": data.get("id"),
            },
        )
        if self._interaction_is_direct_1to1(data, channel_type):
            msg.metadata[DIRECT_1TO1_METADATA_KEY] = True
        self.enqueue(msg)

    @staticmethod
    def _interaction_is_direct_1to1(data: dict[str, Any], cached_type: int | None) -> bool:
        """Whether a slash command came from the invoker's own one-to-one DM.

        Only on Discord's word: no guild and no member, a person (not a bot), the bot-DM
        context (or none, for a bot-installed app), and a type-1 channel, read from the
        interaction's ``channel`` or, without it, from the channel type Discord reported
        earlier. A group DM (type 3), an unknown type, or a DM between two people (a
        user-installed app's ``context`` 2) is not.
        """
        user = data.get("user")
        if (
            data.get("guild_id") is not None
            or data.get("context") not in (None, 1)
            or isinstance(data.get("member"), dict)
            or not isinstance(user, dict)
            or not user.get("id")
            or user.get("bot") is True
        ):
            return False
        channel = data.get("channel")
        channel_type = channel.get("type") if isinstance(channel, dict) else None
        if channel_type is None:
            channel_type = cached_type
        return channel_type in _DISCORD_DM_CHANNEL_TYPES

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Connect to the Discord gateway and begin dispatch/heartbeat loops."""
        self._admission.log_if_closed()
        self._terminal_reason = None
        self._reset_link_state()
        url = self.config.gateway_url
        self._ws = await self._connect_ws(url)

        # Receive Hello
        hello = await self._ws_recv()
        self._state.heartbeat_interval_ms = hello["d"]["heartbeat_interval"]

        # Identify
        await self._identify()

        # Receive Ready
        try:
            ready = await self._ws_recv()
        except websockets.exceptions.ConnectionClosed as exc:
            reason = _permanent_close_reason(exc.rcvd.code if exc.rcvd else None)
            if reason:
                raise DiscordPermanentCloseError(reason) from exc
            raise
        if ready.get("t") == "READY":
            await self._handle_dispatch("READY", ready.get("d", {}))

        try:
            await self.register_native_slash_commands()
        except (httpx.HTTPError, RuntimeError) as exc:
            log.warning(
                "discord.commands_not_registered",
                reason="sync_failed",
                error=str(exc),
            )

        self._connected = True
        self._state.last_heartbeat_ack = True
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        dispatch_task = asyncio.create_task(self._dispatch_loop())

        def _on_dispatch_done(task: asyncio.Task[None]) -> None:
            if not self._connected:
                return
            self._set_connected(False)
            if self._heartbeat_task is not None and not self._heartbeat_task.done():
                self._heartbeat_task.cancel()
            if task.cancelled():
                log.info("discord.dispatch_loop_cancelled")
            elif exc := task.exception():
                log.error(
                    "discord.dispatch_loop_failed",
                    error_type=type(exc).__name__,
                    error=str(exc),
                )
            else:
                log.warning("discord.dispatch_loop_exited")

        dispatch_task.add_done_callback(_on_dispatch_done)
        self._dispatch_task = dispatch_task
        log.info("discord.started", bot_user_id=self.bot_user_id)

    async def stop(self) -> None:
        """Disconnect from gateway and clean up."""
        self._connected = False
        self._reset_link_state()
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            self._heartbeat_task = None
        if self._dispatch_task is not None:
            self._dispatch_task.cancel()
            self._dispatch_task = None
        await self._close_ws()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        log.info("discord.stopped")

    def _reset_link_state(self) -> None:
        self._reconnect_failures = 0
        self._awaiting_ready = False
        self._link_down = False

    def _is_running(self) -> bool:
        return (
            self._connected and self._dispatch_task is not None and not self._dispatch_task.done()
        )

    def is_connected(self) -> bool:
        return self._is_running() and not self._link_down

    async def health_check(self) -> ChannelHealth:
        extra: dict[str, Any] = {
            "session_id": self._state.session_id,
            "sequence": self._state.sequence,
        }
        if self._link_down and self._is_running():
            # The dispatch loop is still trying: a restart would not help.
            extra["reconnecting"] = True
        if self._terminal_reason:
            extra["terminal_reason"] = self._terminal_reason
        return ChannelHealth(
            connected=self.is_connected(),
            bot_user_id=self.bot_user_id,
            last_message_at=self._last_message_at,
            extra=extra,
        )

    # ------------------------------------------------------------------
    # Inbound
    # ------------------------------------------------------------------

    def enqueue(self, message: IncomingMessage) -> None:
        self._queue.put_nowait(message)
        self._last_message_at = datetime.now(UTC)

    async def receive(self) -> IncomingMessage:
        msg = await self._queue.get()
        log.debug("discord.receive", content=msg.content[:80])
        return msg

    async def resolve_inbound_attachment(self, attachment: Attachment) -> Attachment:
        """Fetch Discord attachment bytes; shared ingest owns validation."""

        if attachment.data is not None or not attachment.url:
            return attachment
        limit = attachment_limit_for_mime(attachment.mime_type)
        ensure_declared_size_within_limit(attachment.size, name=attachment.name, limit=limit)
        payload, content_type = await fetch_httpx_bytes_limited(
            self._get_client(),
            attachment.url,
            name=attachment.name,
            limit=limit,
        )
        return Attachment(
            name=attachment.name,
            mime_type=preferred_attachment_mime(content_type, attachment.mime_type),
            data=payload,
            size=len(payload),
            metadata={**attachment.metadata, "source_url": attachment.url},
        )

    def parse_event(self, data: dict[str, Any]) -> IncomingMessage:
        author = data.get("author", {})
        content = data.get("content", "")
        channel_id = data.get("channel_id", "unknown")
        message_id = data.get("id")
        channel_type = self._channel_type(data.get("channel_type"))
        thread_id = self._native_thread_id(data, channel_type)
        reference = data.get("message_reference") or {}
        referenced_message_id = reference.get("message_id")
        parent_channel_id = data.get("thread_parent_channel_id")
        if not isinstance(parent_channel_id, str):
            # A thread started from a message has that message's id, and its
            # starter message refers back to it (a plain reference, not a
            # forward) in the parent channel. Any other reference -- a reply, a
            # forward from elsewhere, one on a message outside a thread -- names
            # no parent.
            referenced_channel_id = reference.get("channel_id")
            starter = (
                thread_id is not None
                and reference.get("type") in (None, 0)
                and isinstance(referenced_message_id, str)
                and referenced_message_id == channel_id
                and isinstance(referenced_channel_id, str)
                and referenced_channel_id != channel_id
            )
            parent_channel_id = referenced_channel_id if starter else None
        conversation_kind = self._conversation_kind(data, channel_type, thread_id)
        is_group = conversation_kind in {"group", "group_dm", "thread", "topic"}

        attachments: list[Attachment] = []
        for att in data.get("attachments", []):
            attachments.append(
                Attachment(
                    name=att.get("filename", "unknown"),
                    mime_type=att.get("content_type"),
                    url=att.get("url"),
                    size=att.get("size"),
                )
            )

        metadata: dict[str, Any] = {
            "message_id": message_id,
            "channel_id": channel_id,
            "guild_id": data.get("guild_id"),
            "channel_type": channel_type,
            "is_group": is_group,
            "conversation_kind": conversation_kind,
            "thread_id": thread_id,
            "referenced_message_id": referenced_message_id,
            "native_message_id": message_id,
            "native_chat_id": channel_id,
            "native_thread_id": thread_id,
            "native_parent_id": referenced_message_id,
            "native_parent_channel_id": parent_channel_id,
            "native_root_id": referenced_message_id,
            "reply_target_id": message_id,
        }
        # A one-to-one DM only on Discord's word: no guild and a type-1 channel, never
        # an unknown type (a group DM is type 3), and a person, not a bot or a webhook.
        if (
            data.get("guild_id") is None
            and channel_type in _DISCORD_DM_CHANNEL_TYPES
            and author.get("bot") is not True
            and not data.get("webhook_id")
        ):
            metadata[DIRECT_1TO1_METADATA_KEY] = True
        # Not the author's typed words: a forward (reference type 1, the forwarded
        # text travels in ``message_snapshots``) and a voice message (flag 1 << 13).
        flags = data.get("flags")
        if (
            reference.get("type") == 1
            or data.get("message_snapshots")
            or (isinstance(flags, int) and not isinstance(flags, bool) and flags & (1 << 13))
        ):
            metadata[NOT_TYPED_METADATA_KEY] = True

        return IncomingMessage(
            sender_id=author.get("id", "unknown"),
            channel_id=channel_id,
            content=content,
            attachments=attachments,
            metadata=metadata,
        )

    @staticmethod
    def _channel_type(raw: Any) -> int | None:
        if isinstance(raw, int):
            return raw
        if isinstance(raw, str) and raw.isdecimal():
            return int(raw)
        return None

    @staticmethod
    def _native_thread_id(data: dict[str, Any], channel_type: int | None) -> str | None:
        explicit = data.get("thread_id")
        if isinstance(explicit, str) and explicit:
            return explicit
        thread = data.get("thread")
        if isinstance(thread, dict):
            thread_id = thread.get("id")
            if isinstance(thread_id, str) and thread_id:
                return thread_id
        if channel_type in _DISCORD_THREAD_CHANNEL_TYPES:
            channel_id = data.get("channel_id")
            if isinstance(channel_id, str) and channel_id:
                return channel_id
        return None

    @staticmethod
    def _conversation_kind(
        data: dict[str, Any],
        channel_type: int | None,
        thread_id: str | None,
    ) -> str:
        if thread_id or channel_type in _DISCORD_THREAD_CHANNEL_TYPES:
            return "thread"
        if channel_type in _DISCORD_GROUP_DM_CHANNEL_TYPES:
            return "group_dm"
        if channel_type in _DISCORD_DM_CHANNEL_TYPES:
            return "dm"
        if data.get("guild_id") is not None:
            return "group"
        return "dm"

    # ------------------------------------------------------------------
    # Outbound
    # ------------------------------------------------------------------

    def build_reply_message(self, content: str, inbound: IncomingMessage) -> OutgoingMessage:
        """Route replies to the triggering interaction or channel."""
        metadata: dict[str, Any] = {}
        if inbound.metadata.get("interaction_type") == "slash_command":
            for key in (
                "interaction_id",
                "interaction_token",
                "interaction_application_id",
            ):
                value = inbound.metadata.get(key)
                if isinstance(value, str) and value:
                    metadata[key] = value
        return OutgoingMessage(
            content=content,
            reply_to=inbound.channel_id,
            metadata=metadata,
        )

    def streaming_reply_kwargs(self, inbound: IncomingMessage) -> dict[str, Any]:
        """Route streaming replies to the triggering interaction or channel."""
        kwargs: dict[str, Any] = {"channel_id": inbound.channel_id}
        if inbound.metadata.get("interaction_type") == "slash_command":
            for key in (
                "interaction_id",
                "interaction_token",
                "interaction_application_id",
            ):
                value = inbound.metadata.get(key)
                if isinstance(value, str) and value:
                    kwargs[key] = value
        return kwargs

    async def send(self, message: OutgoingMessage) -> ChannelSendResult:
        client = self._get_client()
        channel_id = message.reply_to or self.config.default_channel_id
        segments = self._split_content_for_send(message.content)

        interaction_token = message.metadata.get("interaction_token")
        use_interaction_response = isinstance(interaction_token, str) and bool(interaction_token)
        application_id = ""
        interaction_id = ""
        if use_interaction_response:
            raw_application_id = message.metadata.get("interaction_application_id")
            application_id = (
                raw_application_id
                if isinstance(raw_application_id, str) and raw_application_id
                else self.config.application_id
            )
            interaction_id = str(message.metadata.get("interaction_id") or "")
            if not application_id:
                return ChannelSendResult.failed(
                    capability=ChannelCapabilities.GROUP_CHAT,
                    target_id=interaction_id or channel_id,
                    reason="missing Discord application id for interaction response",
                )

        result: ChannelSendResult | None = None
        for index, segment in enumerate(segments):
            payload: dict[str, Any] = {"content": segment}
            # A reply reference belongs on the first message of a chunked
            # reply; embeds/components describe the complete answer and
            # belong on the last one, not repeated on every continuation.
            if index == 0 and message.metadata.get("reply_to_message_id"):
                payload["message_reference"] = {
                    "message_id": message.metadata["reply_to_message_id"],
                }
            if index == len(segments) - 1:
                if message.metadata.get("embeds"):
                    payload["embeds"] = message.metadata["embeds"]
                if message.metadata.get("components"):
                    from agentos.channels._setup_cards import carries_setup_token

                    # A setup button is the gateway's: it is sent only by ``send_setup_card``.
                    if carries_setup_token(message.metadata["components"]):
                        log.warning("discord.setup_button_dropped")
                    else:
                        payload["components"] = message.metadata["components"]

            await self._rate_limiter.acquire()
            if use_interaction_response and index == 0:
                resp = await retry_request(
                    client.patch,
                    f"/webhooks/{application_id}/{interaction_token}/messages/@original",
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                message_id = str(data.get("id") or "")
                if message_id:
                    self._sent_messages[message_id] = channel_id
                log.debug(
                    "discord.interaction_response_completed",
                    interaction_id=interaction_id,
                    message_id=message_id,
                )
                result = ChannelSendResult.sent(
                    capability=ChannelCapabilities.GROUP_CHAT,
                    target_id=interaction_id or channel_id,
                    provider_message_id=message_id,
                )
                continue

            # Chunks after the first always go to the channel directly, even
            # for an interaction response: Discord's original-response slot
            # holds exactly one message, so overflow is delivered as regular
            # follow-up channel messages instead of being dropped.
            resp = await retry_request(
                client.post,
                f"/channels/{channel_id}/messages",
                json=payload,
                headers=self._auth_headers(),
            )
            resp.raise_for_status()
            data = resp.json()
            self._sent_messages[data["id"]] = channel_id
            log.debug("discord.send", channel_id=channel_id, message_id=data.get("id"))
            result = ChannelSendResult.sent(
                capability=ChannelCapabilities.GROUP_CHAT,
                target_id=channel_id,
                provider_message_id=str(data.get("id", "")),
            )

        assert result is not None  # segments always has at least one element
        return result

    @staticmethod
    def _split_content_for_send(content: str) -> list[str]:
        """Split *content* into one message per Discord's 2000-char cap.

        Reuses the same splitter Telegram's adapter relies on rather than a
        second, independently-drifting length check.
        """
        segments: list[str] = []
        remaining = content
        while True:
            head, tail = split_text_for_limit(remaining, _DISCORD_MESSAGE_TEXT_LIMIT)
            segments.append(head)
            if not tail:
                return segments
            remaining = tail

    MAX_FILE_BYTES: ClassVar[int] = 10 * 1024 * 1024

    def _resolve_file_target(self, channel_id: str) -> str:
        """The channel a file goes to, from what ``send_file`` was handed.

        Callers pass a bare channel id, the ``<channel_id>|<message_id>``
        composite that message routing and thread references produce, or
        nothing at all. Only the channel component can form a URL; the
        message component is discarded, ``""`` falls back to
        ``default_channel_id`` the way :meth:`send` does, and with neither
        there is no ``/channels/<id>/messages`` to build, so refuse rather
        than request ``/channels//messages`` or ``/channels/123|456/messages``.
        """
        head, sep, _message_id = channel_id.partition("|")
        target = (head if sep else channel_id) or self.config.default_channel_id
        if not target:
            raise ValueError(
                "discord.send_file requires a channel_id when default_channel_id is not configured"
            )
        return target

    async def send_file(
        self,
        channel_id: str,
        file_path: str,
        content: str = "",
    ) -> ChannelSendResult:
        target_channel = self._resolve_file_target(channel_id)
        check_channel_file_size(file_path, self.MAX_FILE_BYTES, "Discord")
        # Discord caps a message's content at 2000 characters whether or not
        # a file is attached, and 400s the whole upload past it. The first
        # chunk rides with the file as its caption; the rest follows as
        # ordinary channel messages, which send() already splits and orders.
        caption, overflow = "", ""
        if content:
            caption, overflow = split_text_for_limit(content, _DISCORD_MESSAGE_TEXT_LIMIT)
        await self._rate_limiter.acquire()
        client = self._get_client()
        path = Path(file_path)

        async def _upload() -> httpx.Response:
            # Reopened per attempt: retry_request re-invokes this on 429, on
            # 5xx and on connect/timeout errors, and a handle consumed by the
            # first attempt would upload an empty body on the second.
            with path.open("rb") as f:
                return await client.post(
                    f"/channels/{target_channel}/messages",
                    data={"content": caption} if caption else {},
                    files={"file": (path.name, f)},
                    headers=self._auth_headers(),
                )

        resp = await retry_request(_upload)
        resp.raise_for_status()
        data = resp.json()
        message_id = str(data.get("id", ""))
        if message_id:
            self._sent_messages[message_id] = target_channel
        if overflow:
            # The file is in the channel by now. A failure here must not be
            # reported as a failed file delivery -- the caller would retry and
            # upload it again -- so it is logged with the ids and the file's
            # own result stands.
            try:
                await self.send(OutgoingMessage(content=overflow, reply_to=target_channel))
            except httpx.HTTPError as exc:
                log.warning(
                    "discord.send_file_caption_overflow_failed",
                    channel_id=target_channel,
                    message_id=message_id,
                    overflow_chars=len(overflow),
                    error=str(exc),
                )
        return ChannelSendResult.sent(
            capability=ChannelCapabilities.NATIVE_FILE_UPLOAD,
            target_id=target_channel,
            provider_message_id=message_id,
        )

    def _split_message_ref(self, message_id: str) -> tuple[str, str]:
        """Resolve ``message_id`` to ``(channel_id, message_id)``.

        Mirrors Telegram's ``<chat_id>|<message_id>``: a Discord message id is
        only addressable through its channel, so callers that did not send
        the message themselves (the ``message`` tool, a process restarted
        since the send) pass ``<channel_id>|<message_id>``. A bare id is
        looked up in the sent-message cache, then falls back to
        ``default_channel_id``; with neither there is no valid URL to build,
        so refuse rather than request ``/channels//messages/<id>``.
        """
        channel_id, sep, raw_message_id = message_id.partition("|")
        if not sep:
            channel_id, raw_message_id = "", message_id
        channel_id = (
            channel_id
            or self._sent_messages.get(raw_message_id, "")
            or self.config.default_channel_id
        )
        if not channel_id:
            raise ValueError(
                "discord edit/delete requires '<channel_id>|<message_id>' for a message "
                "this adapter did not send when default_channel_id is not configured"
            )
        return channel_id, raw_message_id

    async def edit(self, message_id: str, content: str) -> ChannelSendResult:
        """Edit a message; ``message_id`` may be ``<channel_id>|<message_id>``."""
        await self._rate_limiter.acquire()
        client = self._get_client()
        channel_id, message_id = self._split_message_ref(message_id)
        resp = await retry_request(
            client.patch,
            f"/channels/{channel_id}/messages/{message_id}",
            json={"content": content},
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        log.debug("discord.edit", message_id=message_id)
        return ChannelSendResult.sent(
            capability=ChannelCapabilities.EDIT,
            target_id=channel_id,
            provider_message_id=message_id,
        )

    async def delete(self, message_id: str) -> ChannelSendResult:
        """Delete a message; ``message_id`` may be ``<channel_id>|<message_id>``."""
        await self._rate_limiter.acquire()
        client = self._get_client()
        channel_id, message_id = self._split_message_ref(message_id)
        resp = await retry_request(
            client.delete,
            f"/channels/{channel_id}/messages/{message_id}",
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        self._sent_messages.pop(message_id, None)
        log.debug("discord.delete", message_id=message_id)
        return ChannelSendResult.sent(
            capability=ChannelCapabilities.DELETE,
            target_id=channel_id,
            provider_message_id=message_id,
        )

    # ------------------------------------------------------------------
    # Slash commands
    # ------------------------------------------------------------------

    async def register_slash_commands(self, commands: list[dict[str, Any]]) -> None:
        """Register global slash commands for the bot application."""
        await self._rate_limiter.acquire()
        client = self._get_client()
        resp = await retry_request(
            client.put,
            f"/applications/{self.config.application_id}/commands",
            json=commands,
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        log.info("discord.commands_registered", count=len(commands))

    async def register_native_slash_commands(self) -> None:
        """Synchronize Discord's application-command menu with the registry."""
        if not self.config.application_id:
            log.warning(
                "discord.commands_not_registered",
                reason="missing_application_id",
                config_key="application_id",
                setup_hint=(
                    "Set channels.channels[].application_id to the Discord Application ID."
                ),
            )
            return
        await self.register_slash_commands(discord_application_commands())

    # ------------------------------------------------------------------
    # Mentions
    # ------------------------------------------------------------------

    @staticmethod
    def extract_mentions(text: str) -> list[str]:
        return _DISCORD_MENTION_RE.findall(text)

    @staticmethod
    def format_mention(user_id: str) -> str:
        return f"<@{user_id}>"

    def is_mentioned(self, text: str) -> bool:
        if self.bot_user_id is None:
            return False
        return self.bot_user_id in self.extract_mentions(text)

    def is_group_mentioned(self, msg: IncomingMessage) -> bool:
        """Uniform mention check for group gating. Delegates to is_mentioned."""
        if msg.metadata.get("interaction_type") == "slash_command":
            return True
        if msg.metadata.get("event_type") == "MESSAGE_REACTION_ADD":
            # A reaction carries no text to search for a mention in, so
            # is_mentioned("") is always False -- every reaction in a guild
            # channel/thread would otherwise be dropped by the mention gate,
            # even one on a message the bot itself just sent. Reacting to
            # the bot's own message is already an unambiguous, directed
            # response to it, equivalent to being mentioned.
            message_id = msg.metadata.get("native_message_id")
            return bool(message_id) and message_id in self._sent_messages
        return self.is_mentioned(msg.content)

    # ------------------------------------------------------------------
    # Typing indicator
    # ------------------------------------------------------------------

    async def send_typing(self, channel_id: str | None = None) -> ChannelSendResult:
        """Send typing indicator via Discord REST API (lasts ~10s)."""
        target = channel_id or self.config.default_channel_id
        if not target:
            return ChannelSendResult.unsupported(
                capability=ChannelCapabilities.TYPING_INDICATOR,
                reason="no channel target",
            )
        client = self._get_client()
        await client.post(
            f"/channels/{target}/typing",
            headers=self._auth_headers(),
        )
        return ChannelSendResult.sent(
            capability=ChannelCapabilities.TYPING_INDICATOR,
            target_id=target,
        )

    # ------------------------------------------------------------------
    # Streaming
    # ------------------------------------------------------------------

    async def send_streaming(
        self,
        chunks: AsyncIterator[str],
        *,
        channel_id: str | None = None,
        interaction_id: str | None = None,
        interaction_token: str | None = None,
        interaction_application_id: str | None = None,
        update_interval_ms: int = 500,
    ) -> str | None:
        """Stream a message: post first chunk, PATCH edits for subsequent.

        Returns the id of the last message written -- editing ``@original``
        for an interaction response returns its real message id, the same
        as a regular channel message -- or ``None`` if the iterator was
        empty.

        Uses ``StreamThrottle`` so two PATCH calls cannot race and a
        single transient failure does not lose accumulated text. Discord
        caps message content at 2000 characters (``_DISCORD_MESSAGE_TEXT_LIMIT``);
        once an edit's accumulated text would exceed that, the open message
        is frozen at the largest prefix that fits and the remainder rolls
        over into a new message via ``_post_segments`` -- the same shape as
        ``TelegramChannel.send_streaming``'s ``_post_segments``. This is
        safe only because the chunks this method receives are append-only
        deltas (``engine.types.TextDeltaEvent``, fed through
        ``gateway/channel_dispatch.py`` -- verified no caller ever revises
        already-yielded text or reads the id this method returns), so a
        message frozen mid-stream never needs to be un-frozen. For an
        interaction response, Discord's original-response slot holds
        exactly one message: only the first segment is delivered as an edit
        of the already-deferred ``@original``; everything past a rollover
        is a regular channel message, the same overflow handling
        ``send()`` already uses (see the comment there).
        """
        target = channel_id or self.config.default_channel_id
        client = self._get_client()
        throttle = StreamThrottle(interval_s=update_interval_ms / 1000.0)
        message_id: str | None = None
        segment_start = 0
        delivered = 0
        # The reopening fence the open message starts with, when it continues
        # a code block a rollover had to close (#3505).
        carry = ""
        original_path: str | None = None
        used_original = False
        if interaction_token:
            application_id = interaction_application_id or self.config.application_id
            if not application_id:
                raise ValueError("missing Discord application id for interaction response")
            original_path = f"/webhooks/{application_id}/{interaction_token}/messages/@original"

        async def _stream_send(text: str) -> str | None:
            await self._rate_limiter.acquire()
            resp = await retry_request(
                client.post,
                f"/channels/{target}/messages",
                json={"content": text},
                headers=self._auth_headers(),
            )
            resp.raise_for_status()
            new_id = resp.json().get("id")
            return str(new_id) if new_id else None

        async def _stream_edit(current_id: str | None, text: str) -> str | None:
            await self._rate_limiter.acquire()
            if original_path is not None and current_id is None:
                resp = await retry_request(client.patch, original_path, json={"content": text})
            else:
                resp = await retry_request(
                    client.patch,
                    f"/channels/{target}/messages/{current_id}",
                    json={"content": text},
                    headers=self._auth_headers(),
                )
            resp.raise_for_status()
            # Editing @original is the only way to learn its real message id
            # (there is no separate create call for it); a regular channel
            # edit echoes back the same id it was called with.
            new_id = resp.json().get("id")
            return str(new_id) if new_id else current_id

        async def _post_segments(remaining: str) -> None:
            """Deliver *remaining* as one or more messages, splitting at the cap."""
            nonlocal message_id, segment_start, delivered, used_original, carry
            while True:
                head, consumed, reopener = split_stream_segment(
                    carry + remaining, _DISCORD_MESSAGE_TEXT_LIMIT
                )
                if original_path is not None and not used_original:
                    message_id = await _stream_edit(None, head)
                    used_original = True
                else:
                    message_id = await _stream_send(head)
                used = consumed - len(carry)
                delivered = segment_start + used
                if used >= len(remaining):
                    return
                segment_start = delivered
                carry = reopener
                remaining = remaining[used:]

        async def _post(text: str) -> None:
            await _post_segments(text[segment_start:])

        async def _edit(text: str) -> None:
            nonlocal segment_start, delivered, message_id, carry
            pending = text[segment_start:]
            head, consumed, reopener = split_stream_segment(
                carry + pending, _DISCORD_MESSAGE_TEXT_LIMIT
            )
            message_id = await _stream_edit(message_id, head)
            used = consumed - len(carry)
            delivered = segment_start + used
            if used < len(pending):
                # This message is full: freeze it and roll over into a new one,
                # reopening the code block it was in the middle of.
                segment_start = delivered
                carry = reopener
                await _post_segments(text[delivered:])

        async for chunk in chunks:
            throttle.add(chunk)
            await throttle.maybe_flush(post=_post, edit=_edit)

        # delivered < len(text) mirrors TelegramChannel.send_streaming: skip a
        # final flush that would repeat the last one verbatim when nothing
        # arrived after the last successful post/edit.
        if delivered < len(throttle.text):
            await throttle.force_flush(post=_post, edit=_edit)
        return message_id

    # ------------------------------------------------------------------
    # Session key
    # ------------------------------------------------------------------

    def session_key(self, user_id: str, channel_id: str) -> str:
        return f"discord:{user_id}:{channel_id}"

    def session_key_from_event(self, data: dict[str, Any]) -> str:
        user_id = data.get("author", {}).get("id", "unknown")
        channel_id = data.get("channel_id", "unknown")
        return self.session_key(user_id, channel_id)
