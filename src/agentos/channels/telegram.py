"""Telegram channel adapter backed by the public Bot API over HTTP."""

from __future__ import annotations

import asyncio
import hmac
import html
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Literal

import httpx
import structlog
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from agentos.channel_pairing import ChannelPairingStore, PairingStoreError
from agentos.channels._attachment_io import (
    attachment_limit_for_mime,
    ensure_declared_size_within_limit,
    fetch_httpx_bytes_limited,
    preferred_attachment_mime,
)
from agentos.channels._telegram_formatting import render_telegram_html
from agentos.channels._util import (
    AccessDecision,
    ChannelAccessPolicy,
    EventDedupeCache,
    FloodStrikeBackoff,
    StreamThrottle,
    check_channel_file_size,
    open_fence_reopener,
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
from agentos.engine.native_commands import telegram_bot_commands
from agentos.env import trust_env as _trust_env
from agentos.gateway.audio_transcription import MAX_TRANSCRIPTION_BYTES

log = structlog.get_logger(__name__)


def _is_private_chat_with(chat: Any, sender: Any) -> bool:
    """Telegram's own proof of a one-to-one DM: a private chat whose id is the sender's.

    A private chat's id is the user's id; a group, a channel, an unknown chat type, a
    bot sender or a chat with someone else is not one.
    """
    if not isinstance(chat, dict) or not isinstance(sender, dict):
        return False
    sender_id = str(sender.get("id") or "")
    return (
        chat.get("type") == "private"
        and bool(sender_id)
        and str(chat.get("id") or "") == sender_id
        and sender.get("is_bot") is not True
    )


CAPABILITY_TIER = "GREEN-shipping"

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

_DEFAULT_TIMEOUT_S = 30.0
#: Polls must keep failing this long, counted from the first failure, before the
#: channel reads disconnected. One timed-out poll never does.
_POLL_DOWN_AFTER_S = 30.0
_monotonic = time.monotonic
#: Wait after a failed poll: doubled from the first value up to the second, or
#: as long as a 429 asks for when that is longer.
_POLL_RETRY_MIN_S = 1.0
_POLL_RETRY_MAX_S = 30.0
_POLL_TIMEOUT_HEADROOM_S = 5.0
_CONNECT_RETRY_DELAYS_S = (0.25, 0.5)
#: Transport failures that happen before any request bytes are written, and so
#: can be retried without risking a duplicate Bot API call.
_PRE_SEND_CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

#: ``TelegramApiError`` covers both "Telegram answered no" and "we never reached
#: Telegram". These substrings mark the second kind, which is not a verdict on
#: whatever was asked about — see :meth:`TelegramChannel.probe_target`.
_TRANSPORT_FAILURE_MARKERS = (
    "connection failed",
    "request failed",
    "returned invalid JSON",
    "returned an invalid response",
)
_DEDUPE_SIZE = 4096
#: Message fields that mean the text is not what the sender typed: every
#: forward field (``forward_origin`` and the ones it replaced), a message sent
#: through an inline bot, and the media a transcript is made from.
_TELEGRAM_NOT_TYPED_KEYS = (
    "forward_origin",
    "forward_from",
    "forward_from_chat",
    "forward_from_message_id",
    "forward_sender_name",
    "forward_signature",
    "forward_date",
    "is_automatic_forward",
    "via_bot",
    "voice",
    "audio",
    "video_note",
)
_CALLBACK_MAX_ATTEMPTS = 3
_ALLOWED_UPDATES = (
    "message",
    "edited_message",
    "channel_post",
    "edited_channel_post",
    "callback_query",
)
#: Hard ceiling Telegram enforces on ``sendMessage``/``editMessageText`` text.
#: Measured on the *rendered* HTML, which is longer than the markdown it came
#: from, and in UTF-16 code units, which is how Telegram counts (:func:`_utf16_length`).
_MESSAGE_TEXT_LIMIT = 4096
#: Hard ceiling Telegram enforces on media/document captions (``sendDocument``).
_CAPTION_TEXT_LIMIT = 1024

#: Telegram tolerates roughly one edit per second per chat — well below Slack's
#: 500ms default, so streaming updates get their own slower cadence.
_STREAM_UPDATE_INTERVAL_MS = 1200
_STREAM_FLOOD_STRIKE_CAP = 3
_STREAM_FLOOD_DECAY_S = 30.0

#: Telegram refuses an edit whose rendered content matches what is already on
#: screen ("Bad Request: message is not modified: ..."). That is a no-op, not a
#: failure: the message already says what the edit was going to make it say.
#: It is easy to reach while streaming, because it is the *rendered* text that
#: is compared -- a chunk that is only a newline renders to the same HTML as
#: the text before it, since the renderer works line by line.
_EDIT_IS_A_NO_OP = "message is not modified"


class TelegramApiError(RuntimeError):
    """Raised when the Telegram Bot API returns ``ok: false``."""

    #: What Telegram answered with an HTTP error, when it said more than the status.
    description: str | None = None
    #: Set when Telegram refused the bot token: no retry can fix that.
    terminal_reason: str | None = None

    @property
    def reason(self) -> str:
        """Telegram's own words when it gave any, else the error message."""
        return self.description or str(self)


class TelegramFloodError(TelegramApiError):
    """Raised when Telegram rate-limits a call (HTTP 429 / ``retry_after``).

    A subclass so every existing ``except TelegramApiError`` site keeps working;
    callers that care about flood control catch this one and read
    :attr:`retry_after`.
    """

    def __init__(self, message: str, retry_after: float = 1.0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class TelegramChannelConfig(BaseModel):
    """Adapter-level config for Telegram Bot API."""

    name: str = "telegram"
    token: str = ""
    default_chat_id: str = ""
    api_base: str = "https://api.telegram.org"
    transport_name: Literal["polling", "webhook"] = "polling"
    webhook_path: str = "/telegram/events"
    webhook_url: str = ""
    webhook_secret_token: str = ""
    drop_pending_updates: bool = False
    poll_timeout_s: int = 30
    poll_limit: int = 100
    poll_idle_sleep_s: float = 0.1
    event_dedupe_size: int = _DEDUPE_SIZE
    allowed_updates: tuple[str, ...] = _ALLOWED_UPDATES
    groups_enabled: bool = False
    group_chat_ids: list[str] = Field(default_factory=list)
    group_mention_required: bool = True
    transcribe_voice: bool = False
    max_voice_duration_s: int = Field(default=120, gt=0)
    stream_replies: bool = False
    """Live-edit the reply as tokens arrive instead of sending it once.

    Off by default: the chat shows Telegram's typing status for the whole run
    and the finished reply lands in one go, rather than a message that keeps
    rewriting itself while the model writes.
    """

    model_config = {}

    @field_validator("group_chat_ids", mode="before")
    @classmethod
    def _normalize_group_chat_ids(cls, value: Any) -> list[str]:
        values = value.split(",") if isinstance(value, str) else (value or [])
        normalized = (str(item).strip() for item in values)
        return list(dict.fromkeys(item for item in normalized if item))

    @model_validator(mode="after")
    def _validate_group_configuration(self) -> TelegramChannelConfig:
        if self.groups_enabled and not self.group_chat_ids:
            raise ValueError("telegram groups_enabled requires at least one group_chat_id")
        return self


def _coerce_telegram_int(value: Any) -> int | str:
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    return str(value)


def _text_mentions_username(text: str, username: str) -> bool:
    """Whether *text* contains ``@username`` as a whole username.

    The last-resort check when there is no entity to match structurally --
    and the one that runs after every entity has been checked and none was
    us. Plain containment is not enough: a Telegram username is word
    characters after the ``@``, so ``@helper`` is a substring of a different
    bot's ``@helperbot2`` and of the address ``someone@helperdesk.com``, and
    ``bob@helper.com`` has the word character on the other side. A word
    character on either side means the ``@`` belongs to something else.
    """
    pattern = r"(?<!\w)@" + re.escape(username.lstrip("@").casefold()) + r"(?!\w)"
    return re.search(pattern, text.casefold()) is not None


def _utf16_length(text: str) -> int:
    """Length of *text* in UTF-16 code units, which is how Telegram counts.

    The same grid :func:`_slice_utf16` indexes on, applied to the 4096-unit
    cap on a message's text: ``len`` counts code points, so every non-BMP
    character (emoji, math letters, CJK extensions) is one there and two on
    the wire. Measuring the cut with ``len`` let an emoji-heavy reply go out
    as a single message of up to twice the cap, which Telegram refuses with
    ``message is too long`` -- an error no send path retries, so the reply was
    dropped rather than split (#3547). The MS Teams adapter measures its own
    cap the same way, for the same reason (``_measure_activity_text``, #2433).
    """
    return len(text.encode("utf-16-le")) // 2


def _measure_telegram_text(text: str) -> int:
    """Size of the markdown *text* once rendered, as Telegram counts it."""
    return _utf16_length(render_telegram_html(text))


def _forum_topic_id(msg: dict[str, Any]) -> str | None:
    """The forum topic *msg* was sent in, or ``None``.

    In a group without topics a chain of replies carries a ``message_thread_id``
    too, but Telegram refuses that id when a message is sent.
    """
    if msg.get("is_topic_message") is not True:
        return None
    thread_id = msg.get("message_thread_id")
    return str(thread_id) if thread_id is not None else None


def _slice_utf16(text: str, offset: int, length: int) -> str:
    """Slice ``text`` by a Telegram message-entity offset/length.

    Telegram entity ``offset``/``length`` are counted in UTF-16 code units
    (per the Bot API), while Python string indexing is by Unicode code point.
    Any non-BMP character (emoji, some CJK-ext, math letters) earlier in the
    message is one Python index but two UTF-16 units, so slicing the ``str``
    directly drifts and misaligns the extracted mention/command. Encode to
    UTF-16 and slice on the code-unit grid so the entity lines up exactly.
    """
    if offset < 0 or length < 0:
        return ""
    u16 = text.encode("utf-16-le")
    return u16[offset * 2 : (offset + length) * 2].decode("utf-16-le", errors="replace")


@dataclass
class TelegramChannel(ConnectionReporter):
    """Managed adapter for Telegram Bot API polling or webhooks."""

    config: TelegramChannelConfig
    pairing_store: ChannelPairingStore = field(default_factory=ChannelPairingStore)

    supports_slash_commands: bool = True
    typing_keepalive_interval_s: ClassVar[float] = 4.0
    MAX_FILE_BYTES: ClassVar[int] = 50 * 1024 * 1024
    policy: ChannelAccessPolicy = field(
        default_factory=lambda: ChannelAccessPolicy(
            dm_allowed=True,
            group_allowed=True,
            mention_required_in_group=True,
            allowlist=frozenset(),
        )
    )
    _queue: asyncio.Queue[IncomingMessage] = field(
        default_factory=asyncio.Queue, init=False, repr=False
    )
    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)
    _owns_client: bool = field(default=False, init=False, repr=False)
    _poll_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _update_offset: int | None = field(default=None, init=False, repr=False)
    _dedupe: EventDedupeCache = field(init=False, repr=False)
    _connected: bool = field(default=False, init=False, repr=False)
    # Why polling stopped for good; an operator restart clears it.
    _terminal_reason: str | None = field(default=None, init=False, repr=False)
    _last_message_at: datetime | None = field(default=None, init=False, repr=False)
    bot_user_id: str | None = None
    bot_username: str | None = None

    def __post_init__(self) -> None:
        self._dedupe = EventDedupeCache(max_size=self.config.event_dedupe_size)
        self._refresh_access_policy()

    def _refresh_access_policy(self) -> None:
        # Telegram uses ``evaluate_access`` for separate DM/group policies.
        # Keep this declaration open so generic dispatch behavior is unchanged
        # for adapters without a custom evaluator.
        self.policy = ChannelAccessPolicy(
            dm_allowed=True,
            group_allowed=self.config.groups_enabled,
            mention_required_in_group=self.config.group_mention_required,
        )

    @staticmethod
    def _sender_profile(message: IncomingMessage) -> dict[str, str]:
        sender_id = str(message.sender_id or "").strip()
        return {
            "sender_id": sender_id,
            "username": str(message.metadata.get("sender_username") or ""),
            "display_name": str(message.metadata.get("sender_display_name") or ""),
            "chat_id": str(message.channel_id or message.metadata.get("chat_id") or ""),
        }

    def record_access_denial(self, message: IncomingMessage, reason: str) -> None:
        """Create a durable pairing request for an unauthorized Telegram DM."""
        if reason != "not_paired" or bool(message.metadata.get("is_group")):
            return
        profile = self._sender_profile(message)
        sender_id = profile["sender_id"]
        if not sender_id:
            return
        try:
            result = self.pairing_store.request(
                self.config.name,
                sender_id,
                profile=profile,
            )
        except PairingStoreError as exc:
            log.error(
                "telegram.pairing_store_error",
                channel=self.config.name,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            message.metadata["pairing_request_status"] = "store_error"
            return
        message.metadata["pairing_request_status"] = result.status
        message.metadata["pairing_request_created"] = result.created
        if result.code:
            message.metadata["pairing_code"] = result.code
        if result.retry_after_s:
            message.metadata["pairing_retry_after_s"] = result.retry_after_s
        message.metadata["access_denial_reason"] = reason

    async def notify_access_denied(self, message: IncomingMessage) -> None:
        """Return a Hermes-style one-time pairing code to a new DM sender."""
        if not message.metadata.get("pairing_request_created"):
            return
        code = str(message.metadata.get("pairing_code") or "")
        if not code:
            return
        await self.send(
            self.build_reply_message(
                "Pairing code: "
                f"{code}\n\nIt expires in 1 hour. Approve this connection in "
                "AgentOS Control UI or run: "
                f"agentos channels pairing approve {self.config.name} {code}",
                message,
            )
        )

    def access_snapshot(self) -> dict[str, Any]:
        snapshot = self.pairing_store.snapshot(self.config.name)
        return {
            "pending": snapshot["pending"],
            "paired": snapshot["approved"],
            "locked_until": snapshot["locked_until"],
            "groups_enabled": self.config.groups_enabled,
            "group_chat_ids": list(self.config.group_chat_ids),
            "group_mention_required": self.config.group_mention_required,
        }

    def evaluate_access(
        self,
        message: IncomingMessage,
        *,
        is_group: bool,
        mentioned: bool,
    ) -> AccessDecision:
        sender_id = str(message.sender_id or "").strip()
        try:
            admission = self.pairing_store.admission(self.config.name, sender_id)
        except PairingStoreError as exc:
            log.error(
                "telegram.pairing_store_error",
                channel=self.config.name,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            admission = None

        if is_group:
            if not self.config.groups_enabled:
                return AccessDecision(admit=False, reason="group_denied")
            if str(message.channel_id or "") not in self.config.group_chat_ids:
                return AccessDecision(admit=False, reason="group_not_configured")
            if self.config.group_mention_required and not mentioned:
                return AccessDecision(admit=False, reason="not_mentioned_in_group")
            if admission is None:
                return AccessDecision(admit=False, reason="not_paired")
            return AccessDecision(
                admit=True,
                reason="group_admitted",
                admission=admission,
                admission_validator=self.pairing_store.validate_admission,
            )

        if admission is not None:
            return AccessDecision(
                admit=True,
                reason="dm_admitted",
                admission=admission,
                admission_validator=self.pairing_store.validate_admission,
            )
        return AccessDecision(admit=False, reason="not_paired")

    def resolve_access_request(self, sender_id: str, *, approved: bool) -> dict[str, Any]:
        sender_id = str(sender_id).strip()
        pending = next(
            (
                item
                for item in self.pairing_store.snapshot(self.config.name)["pending"]
                if str(item.get("sender_id") or "") == sender_id
            ),
            None,
        )
        if pending is None:
            raise KeyError(f"Telegram pairing request not found: {sender_id}")
        if approved:
            return self.pairing_store.approve(self.config.name, str(pending["code"]))
        return self.pairing_store.deny(self.config.name, sender_id)

    def revoke_sender(self, sender_id: str) -> str:
        sender_id = str(sender_id).strip()
        self.pairing_store.revoke(self.config.name, sender_id)
        return "pairing"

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
            "This Telegram connection is paired. Send your message again to continue."
            if approved
            else "This Telegram pairing request was denied."
        )
        await self.send(
            OutgoingMessage(content=content, reply_to=chat_id, metadata={"chat_id": chat_id})
        )

    @property
    def transport_name(self) -> str:
        return self.config.transport_name

    @property
    def stream_update_strategy(self) -> str:
        """How dispatch keeps the chat informed while a reply is produced.

        ``send_streaming`` is always available, so without this the stream
        policy would pick live edits for every Telegram channel. Unless the
        channel opts in with ``stream_replies``, it gets the typing keepalive
        for the whole run and one final message instead.
        """
        return "adapter_stream" if self.config.stream_replies else "typing_final"

    @property
    def capability_profile(self) -> ChannelCapabilityProfile:
        return ChannelCapabilityProfile(
            channel_type="telegram",
            group_chat=True,
            mentions=True,
            typing_indicator=True,
            streaming=True,
            native_file_upload=True,
            media=True,
            reply=True,
            thread_reply=True,
            edit=True,
            delete=True,
            transports=(self.config.transport_name,),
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
                tools=("sendDocument", "getFile"),
                mutates=True,
                notes=("Telegram sends generated files with sendDocument.",),
            ),
            ChannelPlatformCapability(
                category=ChannelPlatformCategories.ATTACHMENTS,
                status=ChannelPlatformCapabilityStatus.SUPPORTED,
                tools=("getFile",),
                notes=("Inbound Telegram files are resolved through getFile.",),
            ),
            ChannelPlatformCapability(
                category=ChannelPlatformCategories.THREADS,
                status=ChannelPlatformCapabilityStatus.SUPPORTED,
                notes=("Forum topic thread IDs are preserved when Telegram provides them.",),
            ),
        )

    @property
    def capabilities(self) -> frozenset[str]:
        return self.capability_profile.capability_tags()

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.config.api_base,
                timeout=_DEFAULT_TIMEOUT_S,
                trust_env=_trust_env(),
            )
            self._owns_client = True
        return self._client

    def _safe_api_error_detail(self, value: Any, fallback: str) -> str:
        detail = str(value or fallback)
        if self.config.token:
            detail = detail.replace(self.config.token, "[REDACTED]")
        return detail[:1000]

    @staticmethod
    def _retry_after_seconds(payload: Any) -> float | None:
        """Pull ``parameters.retry_after`` out of a Bot API error body."""
        if not isinstance(payload, dict):
            return None
        parameters = payload.get("parameters")
        if not isinstance(parameters, dict):
            return None
        try:
            return float(parameters["retry_after"])
        except (KeyError, TypeError, ValueError):
            return None

    def _parse_api_response(self, response: Any, method: str) -> Any:
        """Validate a Bot API response without exposing the token-bearing URL."""
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError:
            status_code = getattr(response, "status_code", "unknown")
            message = f"Telegram {method} failed with HTTP {status_code}"
            try:
                body = response.json()
            except (TypeError, ValueError):
                body = None
            if status_code == 429:
                raise TelegramFloodError(
                    message,
                    retry_after=self._retry_after_seconds(body) or 1.0,
                ) from None
            error = TelegramApiError(message)
            answered = isinstance(body, dict) and body.get("error_code") == status_code
            if answered and body.get("description"):
                error.description = self._safe_api_error_detail(body["description"], "")
            # An unknown token is answered 401, a malformed one 404. A 404 that is
            # not Telegram's own answer comes from a proxy or a wrong address.
            if status_code == 401 or (
                status_code == 404 and answered and method in {"getMe", "getUpdates"}
            ):
                error.terminal_reason = (
                    f"Telegram refused the bot token (HTTP {status_code}): "
                    "it is wrong or was revoked"
                )
            raise error from None
        try:
            data = response.json()
        except (TypeError, ValueError):
            raise TelegramApiError(f"Telegram {method} returned invalid JSON") from None
        if not isinstance(data, dict):
            raise TelegramApiError(f"Telegram {method} returned an invalid response")
        if data.get("ok") is not True:
            fallback = f"Telegram {method} failed"
            detail = self._safe_api_error_detail(data.get("description"), fallback)
            # Telegram also answers ``ok: false`` with a 200 for some floods.
            if (retry_after := self._retry_after_seconds(data)) is not None:
                raise TelegramFloodError(detail, retry_after=retry_after)
            raise TelegramApiError(detail)
        return data.get("result")

    async def _api(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        if not self.config.token:
            raise ValueError("telegram API call requires token")
        client = self._get_client()
        request_payload = payload or {}
        request_timeout: float | None = None
        if method == "getUpdates":
            try:
                poll_timeout = float(request_payload.get("timeout") or 0)
            except (TypeError, ValueError):
                poll_timeout = 0.0
            request_timeout = max(
                _DEFAULT_TIMEOUT_S,
                poll_timeout + _POLL_TIMEOUT_HEADROOM_S,
            )
        for retry_delay in (*_CONNECT_RETRY_DELAYS_S, None):
            try:
                request_kwargs: dict[str, Any] = {"json": request_payload}
                if request_timeout is not None:
                    request_kwargs["timeout"] = request_timeout
                response = await client.post(f"/bot{self.config.token}/{method}", **request_kwargs)
                break
            except _PRE_SEND_CONNECT_ERRORS:
                # Nothing reached Telegram yet — DNS/TLS never completed, or we
                # never got a pooled connection to write to — so resending is
                # safe. ConnectTimeout and PoolTimeout are TimeoutException
                # siblings of ConnectError, not subclasses, so they have to be
                # named here or they fall through to the generic branch below
                # and fail on the first attempt. ReadTimeout deliberately stays
                # out: by then the request is in flight, and re-sending a
                # getUpdates long poll would double-poll it.
                if retry_delay is None:
                    raise TelegramApiError(f"Telegram {method} connection failed") from None
                log.warning(
                    "telegram.api_connect_retry",
                    method=method,
                    retry_in_s=retry_delay,
                )
                await asyncio.sleep(retry_delay)
            except httpx.RequestError:
                raise TelegramApiError(f"Telegram {method} request failed") from None
        return self._parse_api_response(response, method)

    async def start(self) -> None:
        self._terminal_reason = None
        if not self.config.token:
            raise ValueError("telegram.start: token is required")
        if self.config.transport_name == "webhook":
            if not self.config.webhook_url:
                raise ValueError("telegram.start: webhook_url is required for webhook mode")
            if not self.config.webhook_secret_token:
                raise ValueError(
                    "telegram.start: webhook_secret_token is required for webhook mode"
                )

        me = await self._api("getMe")
        if isinstance(me, dict):
            self.bot_user_id = str(me.get("id", "")) or None
            username = me.get("username")
            self.bot_username = str(username) if username else None

        try:
            await self.register_slash_commands()
        except TelegramApiError as exc:
            log.warning("telegram.commands_not_registered", error=str(exc))

        if self.config.transport_name == "webhook":
            if self.config.webhook_url:
                payload: dict[str, Any] = {
                    "url": self.config.webhook_url,
                    "drop_pending_updates": self.config.drop_pending_updates,
                    "allowed_updates": list(self.config.allowed_updates),
                }
                payload["secret_token"] = self.config.webhook_secret_token
                await self._api("setWebhook", payload)
        else:
            await self._api(
                "deleteWebhook",
                {"drop_pending_updates": self.config.drop_pending_updates},
            )
            self._poll_task = asyncio.create_task(self._poll_loop(), name="telegram:poll")

        self._connected = True
        log.info(
            "telegram.started",
            name=self.config.name,
            transport=self.config.transport_name,
            bot_user_id=self.bot_user_id,
        )

    async def register_slash_commands(self) -> None:
        """Synchronize Telegram's native command menu with the channel registry."""
        commands = telegram_bot_commands()
        scope = {"type": "default"}
        await self._api("setMyCommands", {"commands": commands, "scope": scope})
        log.info("telegram.commands_registered", count=len(commands))

    async def stop(self) -> None:
        task = self._poll_task
        self._poll_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._client is not None and self._owns_client:
            await self._client.aclose()
        self._client = None
        self._owns_client = False
        self._connected = False
        log.info("telegram.stopped", name=self.config.name)

    async def health_check(self) -> ChannelHealth:
        extra: dict[str, Any] = {"transport": self.config.transport_name}
        if not self._connected and self._poll_task is not None and not self._poll_task.done():
            # The loop polls on and recovers by itself: a restart would not help.
            extra["reconnecting"] = True
        if self._terminal_reason:
            extra["terminal_reason"] = self._terminal_reason
        return ChannelHealth(
            connected=self._connected,
            bot_user_id=self.bot_user_id,
            last_message_at=self._last_message_at,
            extra=extra,
        )

    async def _wait_after_failed_poll(self, delay: float, *, down_at: float) -> None:
        """Sleep ``delay``; reading disconnected from ``down_at`` does not wait for its end."""
        until_down = down_at - _monotonic()
        if self._connected and 0 < until_down < delay:
            await asyncio.sleep(until_down)
            self._set_connected(False)
            delay -= until_down
        await asyncio.sleep(delay)

    async def _poll_loop(self) -> None:
        callback_dedupe = EventDedupeCache(max_size=self.config.event_dedupe_size)
        failed_update_id: int | None = None
        callback_failures = 0
        failing_since: float | None = None
        failures = 0
        logged_error = ""
        while True:
            try:
                updates = await self._api(
                    "getUpdates",
                    self._get_updates_payload(),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - polling must survive transient faults.
                reason = getattr(exc, "terminal_reason", None)
                if reason:
                    log.error("telegram.polling_stopped", name=self.config.name, reason=reason)
                    self._terminal_reason = reason
                    self._set_connected(False)
                    return
                failures += 1
                delay = min(_POLL_RETRY_MIN_S * 2 ** min(failures - 1, 10), _POLL_RETRY_MAX_S)
                if isinstance(exc, TelegramFloodError):
                    delay = max(delay, exc.retry_after)
                # The same failure over and over is one warning.
                write = log.debug if str(exc) == logged_error else log.warning
                logged_error = str(exc)
                write(
                    "telegram.poll_error",
                    error_type=type(exc).__name__,
                    error=str(exc),
                    detail=getattr(exc, "description", None),
                    failures=failures,
                    retry_in_s=delay,
                )
                now = _monotonic()
                if failing_since is None:
                    failing_since = now
                elif now - failing_since >= _POLL_DOWN_AFTER_S:
                    self._set_connected(False)
                await self._wait_after_failed_poll(
                    delay, down_at=failing_since + _POLL_DOWN_AFTER_S
                )
                continue
            if failures:
                log.info("telegram.poll_recovered", after_failures=failures)
            failing_since = None
            failures = 0
            logged_error = ""
            self._set_connected(True)
            if not isinstance(updates, list):
                updates = []
            for update in updates:
                if not isinstance(update, dict):
                    continue
                update_id = update.get("update_id")
                if (
                    isinstance(update_id, int)
                    and self._update_offset is not None
                    and update_id < self._update_offset
                ):
                    continue
                if "callback_query" in update:
                    callback = update["callback_query"]
                    callback_id = callback.get("id") if isinstance(callback, dict) else None
                    dedupe_key = callback_id if isinstance(callback_id, str) else ""
                    try:
                        if not dedupe_key or callback_dedupe.check_and_add(dedupe_key):
                            await self._handle_telegram_callback(callback)
                    except Exception as exc:
                        callback_failures = (
                            callback_failures + 1 if update_id == failed_update_id else 1
                        )
                        failed_update_id = update_id if isinstance(update_id, int) else None
                        if callback_failures < _CALLBACK_MAX_ATTEMPTS:
                            callback_dedupe.discard(dedupe_key)
                            log.warning(
                                "telegram.callback_query_handle_failed",
                                update_id=update_id,
                                attempts=callback_failures,
                                error=str(exc),
                            )
                            # Retry this update before processing the rest of the batch.
                            await asyncio.sleep(self.config.poll_idle_sleep_s)
                            break
                        log.error(
                            "telegram.callback_query_retries_exhausted",
                            update_id=update_id,
                            attempts=callback_failures,
                            error=str(exc),
                        )
                else:
                    try:
                        msg = self.parse_incoming(update)
                    except ValueError:
                        log.debug("telegram.unsupported_update_ignored", update_id=update_id)
                    else:
                        self.enqueue(msg)
                failed_update_id = None
                callback_failures = 0
                if isinstance(update_id, int):
                    self._update_offset = update_id + 1
            if not updates:
                await asyncio.sleep(self.config.poll_idle_sleep_s)

    def _get_updates_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "timeout": self.config.poll_timeout_s,
            "limit": self.config.poll_limit,
            "allowed_updates": list(self.config.allowed_updates),
        }
        if self._update_offset is not None:
            payload["offset"] = self._update_offset
        return payload

    def enqueue(self, message: IncomingMessage) -> None:
        msg_id = str(message.metadata.get("message_id", ""))
        update_id = message.metadata.get("update_id")
        dedupe_key = f"{update_id}:{msg_id}" if update_id is not None else msg_id
        if dedupe_key and not self._dedupe.check_and_add(dedupe_key):
            log.debug("telegram.duplicate_dropped", key=dedupe_key)
            return
        self._queue.put_nowait(message)
        self._last_message_at = datetime.now(UTC)

    async def receive(self) -> IncomingMessage:
        msg = await self._queue.get()
        self._last_message_at = datetime.now(UTC)
        return msg

    def create_webhook_route(self, path: str | None = None) -> Route:
        if not self.config.webhook_secret_token:
            raise ValueError("telegram webhook route requires webhook_secret_token")
        route_path = path or self.config.webhook_path
        return Route(route_path, endpoint=self._handle_webhook, methods=["POST"])

    async def _handle_webhook(self, request: Request) -> Response:
        secret = self.config.webhook_secret_token
        if not secret:
            return Response(status_code=503)
        # Constant-time: ``!=`` returns as soon as two bytes differ, which
        # leaks the length of the matching prefix through response latency and
        # lets a remote caller walk the secret out one byte at a time. Same
        # guarantee ``gateway/auth.py`` and ``channels/slack.py`` already give.
        provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        if not hmac.compare_digest(provided.encode("utf-8"), secret.encode("utf-8")):
            return Response(status_code=401)
        try:
            update = await request.json()
        except Exception:
            return Response(status_code=400)
        if not isinstance(update, dict):
            return Response(status_code=400)
        if "callback_query" in update:
            try:
                await self._handle_telegram_callback(update["callback_query"])
            except Exception as exc:
                log.warning("telegram.callback_query_handle_failed", error=str(exc))
            return Response(status_code=200)
        try:
            msg = self.parse_incoming(update)
        except ValueError:
            log.debug("telegram.unsupported_update_ignored", update_id=update.get("update_id"))
            return Response(status_code=200)
        self.enqueue(msg)
        return Response(status_code=200)

    @staticmethod
    def _telegram_file_attachment(
        media: dict[str, Any],
        *,
        media_kind: str,
        default_name: str,
        default_mime: str | None = None,
    ) -> Attachment | None:
        file_id = media.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            return None
        name = media.get("file_name")
        if not isinstance(name, str) or not name.strip():
            unique = media.get("file_unique_id")
            suffix = str(unique) if unique else file_id
            name = f"{default_name}-{suffix}"
        mime = media.get("mime_type") if isinstance(media.get("mime_type"), str) else default_mime
        size = media.get("file_size") if isinstance(media.get("file_size"), int) else None
        duration = (
            media.get("duration") if isinstance(media.get("duration"), (int, float)) else None
        )
        metadata = {"telegram_file_id": file_id, "telegram_media_kind": media_kind}
        if duration is not None:
            metadata["duration"] = duration
        return Attachment(
            name=name,
            mime_type=mime,
            size=size,
            metadata=metadata,
        )

    def _telegram_media_attachments(self, msg: dict[str, Any]) -> list[Attachment]:
        attachments: list[Attachment] = []

        document = msg.get("document")
        if isinstance(document, dict):
            att = self._telegram_file_attachment(
                document,
                media_kind="document",
                default_name="telegram-document",
            )
            if att is not None:
                attachments.append(att)

        photo = msg.get("photo")
        if isinstance(photo, list) and photo:
            candidates = [p for p in photo if isinstance(p, dict)]
            if candidates:
                best = max(
                    candidates,
                    key=lambda p: (
                        int(p.get("file_size") or 0),
                        int(p.get("width") or 0) * int(p.get("height") or 0),
                    ),
                )
                att = self._telegram_file_attachment(
                    best,
                    media_kind="photo",
                    default_name="telegram-photo",
                    default_mime="image/jpeg",
                )
                if att is not None:
                    attachments.append(att)

        for key, default_name in (
            ("video", "telegram-video"),
            ("audio", "telegram-audio"),
            ("voice", "telegram-voice"),
            ("sticker", "telegram-sticker"),
            ("video_note", "telegram-video-note"),
        ):
            media = msg.get(key)
            if isinstance(media, dict):
                default_mime = "image/webp" if key == "sticker" else None
                att = self._telegram_file_attachment(
                    media,
                    media_kind=key,
                    default_name=default_name,
                    default_mime=default_mime,
                )
                if att is not None:
                    attachments.append(att)

        return attachments

    async def resolve_inbound_attachment(self, attachment: Attachment) -> Attachment:
        """Resolve Telegram file references into bytes; shared ingest validates."""

        if attachment.data is not None:
            return attachment
        file_id = attachment.metadata.get("telegram_file_id")
        if not isinstance(file_id, str) or not file_id:
            return attachment

        media_kind = attachment.metadata.get("telegram_media_kind")
        is_transcription_kind = media_kind in ("voice", "audio", "video_note")
        transcribe_enabled = getattr(self.config, "transcribe_voice", False)

        if transcribe_enabled and is_transcription_kind:
            # Check duration limit pre-download
            duration = attachment.metadata.get("duration")
            max_duration = getattr(self.config, "max_voice_duration_s", 120)
            if duration is not None and duration > max_duration:
                raise ValueError(
                    f"Audio clip exceeds the maximum duration of {max_duration} "
                    "seconds and could not be transcribed."
                )
            # Check size limit pre-download
            if attachment.size is not None and attachment.size > MAX_TRANSCRIPTION_BYTES:
                raise ValueError(
                    "Audio clip exceeds the maximum size of 30 MB and could not be transcribed."
                )
            limit = MAX_TRANSCRIPTION_BYTES
        else:
            limit = attachment_limit_for_mime(attachment.mime_type)

        ensure_declared_size_within_limit(attachment.size, name=attachment.name, limit=limit)
        file_info = await self._api("getFile", {"file_id": file_id})
        if not isinstance(file_info, dict):
            raise TelegramApiError("Telegram getFile returned invalid result")
        ensure_declared_size_within_limit(
            file_info.get("file_size"),
            name=attachment.name,
            limit=limit,
        )
        file_path = file_info.get("file_path")
        if not isinstance(file_path, str) or not file_path:
            raise TelegramApiError("Telegram getFile returned no file_path")
        try:
            payload, content_type = await fetch_httpx_bytes_limited(
                self._get_client(),
                f"/file/bot{self.config.token}/{file_path}",
                name=attachment.name,
                limit=limit,
            )
        except httpx.HTTPError:
            raise TelegramApiError("Telegram file download failed") from None
        name = attachment.name
        if not name or name.startswith("telegram-"):
            path_name = file_path.rsplit("/", 1)[-1]
            if path_name:
                name = path_name
        return Attachment(
            name=name,
            mime_type=preferred_attachment_mime(content_type, attachment.mime_type),
            data=payload,
            size=len(payload),
            metadata={**attachment.metadata, "telegram_file_path": file_path},
        )

    async def send_setup_card(self, user_id: str, view: dict[str, Any]) -> str | None:
        """Send a setup proposal's card to *user_id*'s private chat; return its edit handle.

        A private chat's id is the user's id, so the card can only land in that user's
        DM. Raises when Telegram refuses (the user never started the bot).
        """
        from agentos.channels._setup_cards import telegram_card

        result = await self._api("sendMessage", telegram_card(view, str(user_id)))
        message_id = result.get("message_id") if isinstance(result, dict) else None
        return f"{user_id}|{message_id}" if message_id is not None else None

    async def update_setup_card(self, ref: str, view: dict[str, Any]) -> None:
        """Rewrite a setup card (``<chat_id>|<message_id>``) as closed, with no keyboard."""
        from agentos.channels._setup_cards import telegram_closed

        chat_id, _, raw_message_id = ref.partition("|")
        await self._api(
            "editMessageText", telegram_closed(view, chat_id, _coerce_telegram_int(raw_message_id))
        )

    async def _handle_setup_callback(self, cb: dict[str, Any]) -> None:
        """A press on a setup card. Authenticated by Telegram's ``from``; decided by the gateway."""
        from agentos.gateway.setup_channels import get_setup_channel_approvals

        cb_id = cb.get("id")
        sender_id = str((cb.get("from") or {}).get("id") or "")
        msg = cb.get("message") or {}
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        # A private chat's id is the user's id: anything else is a group, a channel
        # or somebody else's chat.
        is_dm = chat.get("type") == "private" and bool(sender_id) and chat_id == sender_id
        admitted = self.evaluate_access(
            IncomingMessage(sender_id=sender_id, channel_id=chat_id, content=""),
            is_group=not is_dm,
            mentioned=True,
        ).admit
        approvals = get_setup_channel_approvals()
        if approvals is None:
            text, ok, reason = "Setup proposals are not available right now.", False, "unavailable"
        else:
            result = await approvals.handle_press(
                self.config.name,
                sender_id=sender_id,
                is_dm=is_dm,
                admitted=admitted,
                token=str(cb.get("data") or ""),
            )
            text, ok, reason = result.text, result.ok, result.reason
        try:
            await self._api(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": text, "show_alert": not ok},
            )
        except Exception as exc:
            log.warning("telegram.setup_callback_answer_failed", error=str(exc))
        if reason in {"not_pending", "expired", "already_decided", "not_found"} and is_dm:
            # The proposal is over; take the buttons off a card the gateway no longer tracks.
            try:
                await self._api(
                    "editMessageReplyMarkup",
                    {
                        "chat_id": chat_id,
                        "message_id": msg.get("message_id"),
                        "reply_markup": {"inline_keyboard": []},
                    },
                )
            except Exception as exc:
                log.warning("telegram.setup_markup_clear_failed", error=str(exc))

    async def _handle_telegram_callback(self, cb: dict[str, Any]) -> None:
        cb_id = cb.get("id")
        data = cb.get("data", "")
        if data.startswith("setup:"):
            await self._handle_setup_callback(cb)
            return
        from agentos.gateway.approval_custody import parse_approval_press

        press = parse_approval_press(data)
        if press is None:
            return
        act, approval_id = press
        approved = act != "deny"

        sender = cb.get("from", {})
        sender_id = str(sender.get("id") or "")
        msg = cb.get("message", {})
        chat = msg.get("chat", {})
        chat_id = str(chat.get("id") or "")
        chat_type = chat.get("type", "")
        is_group = chat_type in {"group", "supergroup", "channel"}

        # 1. Admission Check
        temp_msg = IncomingMessage(
            sender_id=sender_id,
            channel_id=chat_id,
            content="",
        )
        decision = self.evaluate_access(temp_msg, is_group=is_group, mentioned=True)
        if not decision.admit:
            try:
                await self._api(
                    "answerCallbackQuery",
                    {
                        "callback_query_id": cb_id,
                        "text": "Unauthorized: Only paired users can approve/deny tools.",
                        "show_alert": True,
                    },
                )
            except Exception as exc:
                log.warning("telegram.callback_unauthorized_answer_failed", error=str(exc))
            return

        from agentos.gateway.approval_queue import get_approval_queue

        queue = get_approval_queue()

        # 2. Retrieve PendingApproval and verify sessionKey match
        try:
            entry = queue.get(approval_id)
        except KeyError:
            try:
                await self._api(
                    "answerCallbackQuery",
                    {
                        "callback_query_id": cb_id,
                        "text": "Error: Approval request not found or expired.",
                        "show_alert": True,
                    },
                )
            except Exception as exc:
                log.warning("telegram.callback_keyerror_answer_failed", error=str(exc))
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

        custody = channel_custody(
            entry,
            channel_name=self.config.name,
            sender_id=sender_id,
            chat_id=chat_id,
            is_dm=chat_type == "private" and chat_id == sender_id,
        )
        if custody.allowed and act == ALLOW_SESSION_ACTION:
            custody = session_grant_custody(
                entry, channel_name=self.config.name, sender_id=sender_id, chat_id=chat_id
            )
        if not custody.allowed:
            log_custody_refusal(custody, channel=self.config.name, approval_id=approval_id)
            try:
                await self._api(
                    "answerCallbackQuery",
                    {
                        "callback_query_id": cb_id,
                        "text": custody_refusal_text(custody),
                        "show_alert": True,
                    },
                )
            except Exception as exc:
                log.warning("telegram.callback_mismatch_answer_failed", error=str(exc))
            return

        # 3. Resolve Approval Queue
        try:
            resumed = resolve_press(queue, entry, act)
        except ValueError:
            try:
                await self._api(
                    "answerCallbackQuery",
                    {
                        "callback_query_id": cb_id,
                        "text": "Error: Approval request was already resolved.",
                        "show_alert": True,
                    },
                )
            except Exception as exc:
                log.warning("telegram.callback_valueerror_answer_failed", error=str(exc))
            return

        # 4. Answer Callback Query and Edit message text
        try:
            await self._api("answerCallbackQuery", {"callback_query_id": cb_id})
        except Exception as exc:
            log.warning("telegram.callback_query_answer_failed", error=str(exc))

        message_id = msg.get("message_id")
        # Telegram hands back a message's ``text`` as plain text: whatever the
        # prompt showed -- ``cat a > b``, ``<done>``, ``&&`` -- arrives with raw
        # ``<``, ``>`` and ``&``. Spliced into an HTML-mode edit unescaped, those
        # made Telegram refuse the whole edit ("can't parse entities").
        orig_text = html.escape(msg.get("text", ""), quote=False)
        decision_text = press_outcome_text(act)
        new_text = f"{orig_text}\n\n<b>{decision_text}</b>"

        if chat_id and message_id:
            try:
                await self._api(
                    "editMessageText",
                    {
                        "chat_id": str(chat_id),
                        "message_id": message_id,
                        "text": new_text,
                        "parse_mode": "HTML",
                        "reply_markup": None,
                    },
                )
            except Exception as exc:
                log.warning("telegram.callback_message_edit_failed", error=str(exc))
                # The request is resolved either way, so its buttons must go
                # even when the text cannot be rewritten (the edit can still be
                # refused -- escaping lengthens the text, and it may then pass
                # the length cap). Left in place, every later tap on them
                # reports an approval that no longer exists.
                try:
                    await self._api(
                        "editMessageReplyMarkup",
                        {
                            "chat_id": str(chat_id),
                            "message_id": message_id,
                            "reply_markup": {"inline_keyboard": []},
                        },
                    )
                except Exception as markup_exc:
                    log.warning("telegram.callback_markup_clear_failed", error=str(markup_exc))

        # 5. Enqueue the virtual message -- unless the turn waiting on this approval
        # took the answer and goes on: a message would start another turn.
        if resumed:
            return
        metadata = {
            "is_group": is_group,
            "chat_type": chat_type,
            "chat_id": chat_id,
            "message_id": str(msg.get("message_id", "")),
        }
        if (thread_id := _forum_topic_id(msg)) is not None:
            metadata["thread_id"] = thread_id
        if _is_private_chat_with(chat, sender):
            metadata[DIRECT_1TO1_METADATA_KEY] = True
        username = sender.get("username")
        if username:
            metadata["sender_username"] = str(username)

        # A button press, not typed text.
        metadata[NOT_TYPED_METADATA_KEY] = True
        virtual_msg = IncomingMessage(
            sender_id=sender_id,
            channel_id=chat_id,
            content="Approve" if approved else "Deny",
            metadata=metadata,
        )
        self.enqueue(virtual_msg)

    def parse_incoming(self, update: dict[str, Any]) -> IncomingMessage:
        fresh = isinstance(update.get("message"), dict)
        msg = (
            update.get("message")
            or update.get("edited_message")
            or update.get("channel_post")
            or update.get("edited_channel_post")
        )
        if not isinstance(msg, dict):
            raise ValueError("Telegram update did not contain a supported message payload")
        chat = msg.get("chat", {}) or {}
        sender = msg.get("from", {}) or {}
        chat_type = chat.get("type", "")
        is_group = chat_type in {"group", "supergroup", "channel"}
        message_id = msg.get("message_id", "")

        metadata: dict[str, Any] = {
            "is_group": is_group,
            "chat_type": chat_type,
            "chat_id": str(chat.get("id", self.config.default_chat_id)),
            "message_id": str(message_id),
        }
        # Only a fresh message proves a one-to-one DM: an edit re-sends text that
        # already ran, and a channel post has no person behind it.
        if fresh and _is_private_chat_with(chat, sender):
            metadata[DIRECT_1TO1_METADATA_KEY] = True
        username = sender.get("username")
        if username:
            metadata["sender_username"] = str(username)
        if self.bot_username:
            metadata["bot_username"] = self.bot_username
        display_name = " ".join(
            str(sender.get(key) or "").strip() for key in ("first_name", "last_name")
        ).strip()
        if display_name:
            metadata["sender_display_name"] = display_name
        if (update_id := update.get("update_id")) is not None:
            metadata["update_id"] = update_id
        if (thread_id := _forum_topic_id(msg)) is not None:
            metadata["thread_id"] = thread_id
        for key in ("entities", "caption_entities"):
            if key in msg:
                metadata[key] = msg[key]

        reply_to_message = msg.get("reply_to_message")
        if isinstance(reply_to_message, dict):
            reply_to_from = reply_to_message.get("from") or {}
            metadata["reply_to_message_id"] = str(reply_to_message.get("message_id", ""))
            metadata["reply_to_message_from_id"] = str(reply_to_from.get("id", ""))
            metadata["reply_to_message_from_username"] = str(reply_to_from.get("username", ""))

        # Text the sender did not type: a forward (someone else's words, sent
        # under the sender's id), a message another bot composed (``via_bot``),
        # and a voice, audio or video note (what reaches the turn is a transcript).
        if any(key in msg for key in _TELEGRAM_NOT_TYPED_KEYS):
            metadata[NOT_TYPED_METADATA_KEY] = True

        content = msg.get("text") or msg.get("caption") or ""
        content_entity_key = "entities" if msg.get("text") else "caption_entities"
        content_entities = msg.get(content_entity_key)
        if isinstance(content_entities, list):
            metadata["content_entities"] = content_entities
        attachments = self._telegram_media_attachments(msg)
        if not content:
            for media_key in (
                "document",
                "photo",
                "video",
                "audio",
                "voice",
                "sticker",
                "video_note",
            ):
                if media_key in msg:
                    content = f"[{media_key}]"
                    break

        return IncomingMessage(
            sender_id=str(sender.get("id", "")),
            channel_id=str(chat.get("id", self.config.default_chat_id)),
            content=str(content),
            attachments=attachments,
            metadata=metadata,
        )

    def is_group_mentioned(self, msg: IncomingMessage) -> bool:
        if not msg.metadata.get("is_group"):
            return True
        username = self.bot_username
        if not username:
            return False

        # If this message is a reply to the bot, count it as a mention.
        reply_to_from_id = msg.metadata.get("reply_to_message_from_id")
        reply_to_from_username = msg.metadata.get("reply_to_message_from_username")
        if (reply_to_from_id and str(reply_to_from_id) == str(self.bot_user_id or "")) or (
            reply_to_from_username
            and reply_to_from_username.casefold() == username.lstrip("@").casefold()
        ):
            return True

        mention = f"@{username}".lower()
        text = msg.content or ""
        entities = msg.metadata.get("content_entities")
        if not isinstance(entities, list):
            entities = msg.metadata.get("entities") or msg.metadata.get("caption_entities") or []
        has_mismatched_bot_command = False
        if isinstance(entities, list):
            for entity in entities:
                if not isinstance(entity, dict):
                    continue
                entity_type = entity.get("type")
                if entity_type == "mention":
                    offset = int(entity.get("offset", 0))
                    length = int(entity.get("length", 0))
                    if _slice_utf16(text, offset, length).lower() == mention:
                        return True
                if entity_type == "text_mention":
                    user = entity.get("user") or {}
                    if str(user.get("id", "")) == str(self.bot_user_id or ""):
                        return True
                if entity_type == "bot_command":
                    offset = int(entity.get("offset", 0))
                    length = int(entity.get("length", 0))
                    command = _slice_utf16(text, offset, length)
                    _, separator, target = command.partition("@")
                    if not separator:
                        return True
                    if target.casefold() == username.lstrip("@").casefold():
                        return True
                    has_mismatched_bot_command = True
        if has_mismatched_bot_command:
            return False
        return _text_mentions_username(text, username)

    def build_reply_message(self, content: str, inbound: IncomingMessage) -> OutgoingMessage:
        metadata: dict[str, Any] = {"chat_id": inbound.channel_id}
        if (thread_id := inbound.metadata.get("thread_id")) is not None:
            metadata["thread_id"] = thread_id
        return OutgoingMessage(content=content, reply_to=inbound.channel_id, metadata=metadata)

    def streaming_reply_kwargs(self, inbound: IncomingMessage) -> dict[str, Any]:
        """Stream the reply into the chat (and forum topic) that triggered it.

        Without this hook dispatch calls ``send_streaming`` with no kwargs, so a
        bot with no ``default_chat_id`` — the normal deployment — would have
        nowhere to stream to.
        """
        kwargs: dict[str, Any] = {"chat_id": inbound.channel_id}
        if (thread_id := inbound.metadata.get("thread_id")) is not None:
            kwargs["thread_id"] = thread_id
        return kwargs

    def file_reply_kwargs(self, inbound: IncomingMessage) -> dict[str, Any]:
        """Send files into the forum topic that triggered them."""
        thread_id = inbound.metadata.get("thread_id")
        return {"thread_id": thread_id} if thread_id is not None else {}

    async def probe_target(self, target: str) -> tuple[bool, str]:
        """Whether ``getChat`` can see *target*, and why not when it cannot.

        Callers that are about to *store* a chat id use this to fail early —
        cron does, at save time, because otherwise a mistyped recipient is only
        discovered by a scheduled run hours later.

        A transport failure is re-raised rather than answered ``False``: the bot
        being unable to reach Telegram is not evidence about the chat id, and
        the caller is the one that knows whether to treat "don't know" as fatal.
        """
        chat_id = (target or "").strip()
        if not chat_id:
            return True, ""
        try:
            await self._api("getChat", {"chat_id": chat_id})
        except TelegramApiError as exc:
            if exc.description:
                return False, exc.description
            message = str(exc)
            if any(marker in message for marker in _TRANSPORT_FAILURE_MARKERS):
                raise
            # "Telegram getChat failed: Bad Request: chat not found" reads better
            # as just the part Telegram said.
            _, _, detail = message.partition(": ")
            return False, detail or message
        return True, ""

    async def send_typing(
        self,
        channel_id: str | None = None,
        *,
        thread_id: str | None = None,
    ) -> ChannelSendResult:
        """Show Telegram's native typing status in a chat or forum topic."""
        target = channel_id or self.config.default_chat_id
        if not target:
            return ChannelSendResult.unsupported(
                capability=ChannelCapabilities.TYPING_INDICATOR,
                reason="no chat target",
            )
        payload: dict[str, Any] = {"chat_id": str(target), "action": "typing"}
        if thread_id:
            payload["message_thread_id"] = _coerce_telegram_int(thread_id)
        await self._api("sendChatAction", payload)
        return ChannelSendResult.sent(
            capability=ChannelCapabilities.TYPING_INDICATOR,
            target_id=str(target),
        )

    async def send(self, message: OutgoingMessage) -> dict[str, Any]:
        payload = self._build_send_payload(message)
        auto_rendered = "parse_mode" not in message.metadata
        segments = self._split_message_for_send(message.content, auto_rendered=auto_rendered)

        result: dict[str, Any] = {}
        for index, segment in enumerate(segments):
            chunk_payload = dict(payload)
            chunk_payload["text"] = render_telegram_html(segment) if auto_rendered else segment
            if index > 0:
                # A reply reference and any keyboard belong on the first
                # message of a chunked reply, not on every continuation.
                chunk_payload.pop("reply_parameters", None)
                chunk_payload.pop("reply_markup", None)
            try:
                result = await self._api("sendMessage", chunk_payload)
            except TelegramApiError as exc:
                if not auto_rendered or "parse entities" not in exc.reason.lower():
                    raise
                log.warning("telegram.markdown_fallback", error=exc.reason)
                chunk_payload["text"] = segment
                chunk_payload.pop("parse_mode", None)
                result = await self._api("sendMessage", chunk_payload)
        return result if isinstance(result, dict) else {"result": result}

    @staticmethod
    def _split_message_for_send(content: str, *, auto_rendered: bool) -> list[str]:
        """Split *content* into one message per Telegram's length cap.

        Reuses ``_split_for_limit`` — the same primitive ``send_streaming``
        already relies on — rather than a second splitter with its own,
        possibly-diverging notion of where a message can safely be cut.
        """
        # Raw text goes to Telegram verbatim, so it is measured directly --
        # but still on the UTF-16 grid Telegram counts on, not by code point.
        measure = None if auto_rendered else _utf16_length
        segments: list[str] = []
        remaining = content
        while True:
            head, tail = TelegramChannel._split_for_limit(remaining, measure=measure)
            segments.append(head)
            if not tail:
                return segments
            remaining = tail

    @staticmethod
    def _split_for_limit(
        segment: str,
        *,
        limit: int = _MESSAGE_TEXT_LIMIT,
        measure: Callable[[str], int] | None = None,
    ) -> tuple[str, str]:
        """Split *segment* into the largest prefix that fits one message, plus the rest.

        The 4096 budget applies to the *rendered* HTML by default, which is
        longer than the markdown it came from, and is counted in UTF-16 code
        units, which is what Telegram counts (:func:`_utf16_length`).
        ``measure`` overrides what's measured against the budget — callers
        that send raw text verbatim (an explicit ``parse_mode``, where there
        is no HTML render step) pass ``_utf16_length`` directly so the cut
        reflects what Telegram will actually receive. See
        :func:`split_text_for_limit` for the shared cut-point and
        fenced-code-block logic.
        """
        length = measure if measure is not None else _measure_telegram_text
        return split_text_for_limit(segment, limit, measure=length)

    @staticmethod
    def _split_stream_for_limit(
        segment: str,
        *,
        limit: int = _MESSAGE_TEXT_LIMIT,
        measure: Callable[[str], int] | None = None,
    ) -> tuple[str, int, str]:
        """:meth:`_split_for_limit` for a stream: also the source consumed.

        A rollover inside a fenced code block closes the fence on the head and
        reopens it on the tail, so ``len(head)`` is not what the head took out
        of the source and the tail carries a reopener the next message has to
        start with. See :func:`split_stream_segment` (#3505).
        """
        length = measure if measure is not None else _measure_telegram_text
        return split_stream_segment(segment, limit, measure=length)

    async def _stream_send(
        self,
        chat_id: str,
        text: str,
        thread_id: str | None,
    ) -> int | str:
        """Post one streaming message and return its Telegram ``message_id``."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": render_telegram_html(text),
            "parse_mode": "HTML",
        }
        if thread_id:
            payload["message_thread_id"] = _coerce_telegram_int(thread_id)
        try:
            result = await self._api("sendMessage", payload)
        except TelegramApiError as exc:
            if "parse entities" not in exc.reason.lower():
                raise
            log.warning("telegram.markdown_fallback", error=exc.reason)
            payload["text"] = text
            payload.pop("parse_mode", None)
            result = await self._api("sendMessage", payload)
        if not isinstance(result, dict) or result.get("message_id") is None:
            raise TelegramApiError("Telegram sendMessage returned no message_id")
        message_id = result["message_id"]
        return message_id if isinstance(message_id, int) else str(message_id)

    async def _stream_edit(self, chat_id: str, message_id: int | str, text: str) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": _coerce_telegram_int(message_id),
            "text": render_telegram_html(text),
            "parse_mode": "HTML",
        }
        try:
            await self._api("editMessageText", payload)
        except TelegramApiError as exc:
            reason = exc.reason.lower()
            if _EDIT_IS_A_NO_OP in reason:
                return
            if "parse entities" not in reason:
                raise
            log.warning("telegram.markdown_fallback", error=exc.reason)
            payload["text"] = text
            payload.pop("parse_mode", None)
            try:
                await self._api("editMessageText", payload)
            except TelegramApiError as fallback_exc:
                # The plain-text retry can be the no-op just as easily: it is
                # the *rendered* text Telegram compares, and dropping the
                # parse mode does not change that it may be unchanged.
                if _EDIT_IS_A_NO_OP not in fallback_exc.reason.lower():
                    raise

    async def send_streaming(
        self,
        chunks: AsyncIterator[str],
        *,
        chat_id: str | None = None,
        thread_id: str | None = None,
        update_interval_ms: int = _STREAM_UPDATE_INTERVAL_MS,
    ) -> str | None:
        """Stream a reply by posting one message and editing it as text arrives.

        Returns the ``"<chat_id>|<message_id>"`` reference of the last message
        written — the form :meth:`edit` and :meth:`delete` accept — or ``None``
        when the stream produced no text.

        ``StreamThrottle`` keeps a fast producer from firing two concurrent
        ``editMessageText`` calls and preserves accumulated text when a flush
        fails. ``FloodStrikeBackoff`` watches for 429s: once Telegram has said
        "too many requests" three times in 30s the edit loop stops and the
        remaining text is delivered as one final message rather than fighting
        the rate limiter.
        """
        target = str(chat_id or self.config.default_chat_id or "").strip()
        if not target:
            # Raising (rather than returning a soft "unsupported") is what makes
            # dispatch replay the answer through ``channel.send``; a quiet return
            # would drop the user's reply entirely.
            raise RuntimeError("Telegram stream has no target chat")

        throttle = StreamThrottle(interval_s=update_interval_ms / 1000.0)
        backoff = FloodStrikeBackoff(
            cap=_STREAM_FLOOD_STRIKE_CAP,
            decay_s=_STREAM_FLOOD_DECAY_S,
            adapter="telegram",
        )
        message_id: int | str | None = None
        segment_start = 0
        delivered = 0
        # The reopening fence the open message starts with, when it continues
        # a code block a rollover had to close (#3505).
        carry = ""

        async def _post_segments(remaining: str) -> None:
            """Post *remaining* as one or more new messages, splitting at the cap.

            ``delivered`` advances after each successful send, so a failure part
            way through never causes already-visible text to be resent.
            """
            nonlocal message_id, segment_start, delivered, carry
            while True:
                head, consumed, reopener = self._split_stream_for_limit(carry + remaining)
                message_id = await self._stream_send(target, head, thread_id)
                used = consumed - len(carry)
                delivered = segment_start + used
                if used >= len(remaining):
                    return
                segment_start = delivered
                carry = reopener
                remaining = remaining[used:]

        async def _post(text: str) -> int | str | None:
            await _post_segments(text[segment_start:])
            log.debug("telegram.stream_start", chat_id=target, message_id=message_id)
            return message_id

        async def _edit(text: str) -> int | str | None:
            nonlocal delivered, segment_start, carry
            current = message_id
            if current is None:  # pragma: no cover - throttle opens before it edits
                raise TelegramApiError("Telegram stream edit before the message was opened")
            pending = text[segment_start:]
            head, consumed, reopener = self._split_stream_for_limit(carry + pending)
            await self._stream_edit(target, current, head)
            used = consumed - len(carry)
            delivered = segment_start + used
            if used < len(pending):
                # This message is full: freeze it and roll over into a new one,
                # reopening the code block it was in the middle of.
                segment_start = delivered
                carry = reopener
                await _post_segments(text[delivered:])
            return message_id

        async for chunk in chunks:
            throttle.add(chunk)
            if backoff.should_fallback():
                continue
            try:
                if await throttle.maybe_flush(post=_post, edit=_edit) is not None:
                    backoff.record_success()
            except TelegramFloodError as exc:
                backoff.record_429()
                log.warning(
                    "telegram.stream_rate_limited",
                    chat_id=target,
                    retry_after=exc.retry_after,
                )

        text = throttle.text
        if not text:
            return None

        # ``delivered < len(text)`` skips a final flush that would repeat the
        # last one verbatim — Telegram rejects an edit that changes nothing.
        if delivered < len(text) and not backoff.should_fallback():
            try:
                await throttle.force_flush(post=_post, edit=_edit)
            except TelegramFloodError as exc:
                backoff.record_429()
                log.warning(
                    "telegram.stream_rate_limited",
                    chat_id=target,
                    retry_after=exc.retry_after,
                )

        if delivered < len(text):
            # Either the circuit opened or the last flush was rate-limited.
            # Everything past the watermark still has to reach the user, as a
            # plain message rather than another edit. It continues the code
            # block the open message ends in, if any -- which is not always
            # the one that message started in (#3505).
            carry = open_fence_reopener(carry + text[segment_start:delivered])
            segment_start = delivered
            await self._deliver_stream_remainder(_post_segments, text[delivered:])

        log.debug("telegram.stream_end", chat_id=target, length=len(text))
        return f"{target}|{message_id}" if message_id is not None else None

    @staticmethod
    async def _deliver_stream_remainder(
        post_segments: Any,
        remainder: str,
    ) -> None:
        """Final-only delivery of text the edit loop could not place.

        One bounded retry: a flood that just tripped the circuit usually clears
        within ``retry_after``, and there is no consumer left to fall back to.
        """
        try:
            await post_segments(remainder)
        except TelegramFloodError as exc:
            await asyncio.sleep(min(exc.retry_after, 5.0))
            await post_segments(remainder)

    async def send_file(
        self,
        chat_id: str,
        file_path: str,
        content: str = "",
        *,
        thread_id: str | None = None,
    ) -> ChannelSendResult:
        if not self.config.token:
            raise ValueError("telegram.send_file requires token")
        path = Path(file_path)
        check_channel_file_size(path, self.MAX_FILE_BYTES, "Telegram")
        payload = {"chat_id": str(chat_id)}
        if thread_id:
            payload["message_thread_id"] = str(thread_id)
        head = ""
        tail = ""
        if content:
            head, tail = self._split_for_limit(content, limit=_CAPTION_TEXT_LIMIT)
            if head:
                payload["caption"] = render_telegram_html(head)
                payload["parse_mode"] = "HTML"
        client = self._get_client()
        try:
            with path.open("rb") as f:
                response = await client.post(
                    f"/bot{self.config.token}/sendDocument",
                    data=payload,
                    files={"document": (path.name, f)},
                )
        except httpx.RequestError:
            raise TelegramApiError("Telegram sendDocument request failed") from None
        raw_result = self._parse_api_response(response, "sendDocument")
        result: dict[str, Any] = raw_result if isinstance(raw_result, dict) else {}
        raw_document = result.get("document")
        document: dict[str, Any] = raw_document if isinstance(raw_document, dict) else {}
        if tail and tail.strip():
            await self.send(
                OutgoingMessage(
                    content=tail,
                    reply_to=str(chat_id),
                    metadata={"chat_id": str(chat_id), "thread_id": thread_id},
                )
            )
        return ChannelSendResult.sent(
            capability=ChannelCapabilities.NATIVE_FILE_UPLOAD,
            target_id=str(chat_id),
            provider_message_id=str(result.get("message_id", "")),
            provider_file_id=str(document.get("file_id", "")),
        )

    def _build_send_payload(self, message: OutgoingMessage) -> dict[str, Any]:
        metadata = message.metadata
        route_chat_id = metadata.get("channel")
        chat_id = (
            metadata.get("chat_id")
            or metadata.get("channel_id")
            or route_chat_id
            or message.reply_to
            or self.config.default_chat_id
        )
        if not chat_id:
            raise ValueError("telegram.send requires chat_id via metadata, reply_to, or config")
        payload: dict[str, Any] = {"chat_id": str(chat_id), "text": message.content}
        thread_id = metadata.get("thread_id") or metadata.get("message_thread_id")
        if thread_id is None and route_chat_id and message.reply_to:
            thread_id = message.reply_to
        if thread_id:
            payload["message_thread_id"] = _coerce_telegram_int(thread_id)
        if (reply_message_id := metadata.get("reply_to_message_id")) is not None:
            payload["reply_parameters"] = {
                "message_id": _coerce_telegram_int(reply_message_id),
            }
        if "parse_mode" in metadata:
            if parse_mode := metadata.get("parse_mode"):
                payload["parse_mode"] = str(parse_mode)
        else:
            payload["text"] = render_telegram_html(message.content)
            payload["parse_mode"] = "HTML"
        if "reply_markup" in metadata:
            from agentos.channels._setup_cards import carries_setup_token

            # A setup button is the gateway's: it is sent only by ``send_setup_card``.
            if carries_setup_token(metadata["reply_markup"]):
                log.warning("telegram.setup_button_dropped")
            else:
                payload["reply_markup"] = metadata["reply_markup"]
        return payload

    async def edit(self, message_id: str, content: str) -> None:
        chat_id, raw_message_id = self._split_message_ref(message_id)
        await self._api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": _coerce_telegram_int(raw_message_id),
                "text": render_telegram_html(content),
                "parse_mode": "HTML",
            },
        )

    async def delete(self, message_id: str) -> None:
        chat_id, raw_message_id = self._split_message_ref(message_id)
        await self._api(
            "deleteMessage",
            {
                "chat_id": chat_id,
                "message_id": _coerce_telegram_int(raw_message_id),
            },
        )

    def _split_message_ref(self, message_id: str) -> tuple[str, str]:
        chat_id, sep, raw_message_id = message_id.partition("|")
        if sep:
            return chat_id, raw_message_id
        if not self.config.default_chat_id:
            raise ValueError("telegram edit/delete requires '<chat_id>|<message_id>'")
        return self.config.default_chat_id, message_id


__all__ = [
    "CAPABILITY_TIER",
    "DM_SAFETY_TIERS",
    "FATAL_ERROR_CLASSES",
    "RETRYABLE_ERROR_CLASSES",
    "TelegramApiError",
    "TelegramChannel",
    "TelegramChannelConfig",
    "TelegramFloodError",
]
