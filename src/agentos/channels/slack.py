"""SlackChannel: adapter for Slack Web API with threading, mentions, lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import re
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, cast

import httpx
import structlog
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from agentos.channel_pairing import ChannelPairingStore
from agentos.channels._admission import SenderAdmission, normalize_user_ids
from agentos.channels._reactions import NULL_STATUS_REACTOR, SlackStatusReactor
from agentos.channels._util import (
    AccessDecision,
    ChannelAccessPolicy,
    EventDedupeCache,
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
    ChannelHealth,
    ConnectionReporter,
    IncomingMessage,
    OutgoingMessage,
)
from agentos.engine.native_commands import slack_command_manifest
from agentos.env import trust_env as _trust_env

log = structlog.get_logger(__name__)

SLACK_API_BASE = "https://slack.com/api"

# How long a slash command waits to learn the bot's own IM with its sender; an HTTP
# slash command must be answered within 3 seconds.
_BOT_IM_LOOKUP_TIMEOUT = 2.0

# Slack IDs: 'U' (workspace user), 'W' (Enterprise Grid user), 'B' (bot).
_MENTION_RE = re.compile(r"<@([UWB][A-Z0-9]+)(?:\|[^>]*)?>")

# Slack truncates (and may split) chat.postMessage's text field past 40000
# characters (https://docs.slack.dev/changelog/2018-truncating-really-long-messages/).
# #1544 fixed this exact class of gap -- send() posting an unbounded payload
# and losing/mangling the final reply -- for Telegram and Discord; Slack's
# send() had the identical gap. 38000 leaves headroom below the hard cutoff.
_SLACK_MESSAGE_TEXT_LIMIT = 38000

# Channel-contract constants pinned by the adapter audit.
CAPABILITY_TIER = "GREEN-shipping"

# Slack is a DM/group channel; runtime capability and sandbox policy still apply.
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


def _unsigned_url_verification_challenge(body: bytes, headers: Mapping[str, str]) -> str | None:
    """Return the challenge of an unsigned ``url_verification`` request.

    ``None`` means the request is anything else and must be rejected when no
    signing secret is configured.
    """
    if headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        return None
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("type") != "url_verification":
        return None
    challenge = data.get("challenge", "")
    return challenge if isinstance(challenge, str) else ""


#: Slack file subtypes that are a recording, not text (an audio or video clip).
_SLACK_CLIP_SUBTYPES = frozenset({"slack_audio", "slack_video"})


def _typed_text(text: str) -> str:
    """Message *text* as its sender typed it: Slack sends ``&``, ``<`` and ``>`` escaped.

    Only these three are escaped. ``&`` comes last, so a typed ``&lt;`` stays one.
    """
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _slack_event_not_typed(event: Mapping[str, Any]) -> bool:
    """Whether a Slack message carries words its sender did not type.

    A shared (forwarded) message arrives as an attachment marked ``is_share`` or
    ``is_msg_unfurl`` (the adapter does not copy that text into the content, but
    the message is then about someone else's words), and an audio or video clip
    is a recording. A plain message, with or without an ordinary file, is typed.
    """
    attachments = event.get("attachments")
    if isinstance(attachments, list) and any(
        isinstance(item, Mapping) and (item.get("is_share") or item.get("is_msg_unfurl"))
        for item in attachments
    ):
        return True
    files = event.get("files")
    return isinstance(files, list) and any(
        isinstance(item, Mapping) and item.get("subtype") in _SLACK_CLIP_SUBTYPES for item in files
    )


class SlackAuthError(Exception):
    """Raised when Slack token validation fails."""


class SlackManifestError(Exception):
    """Raised when Slack rejects a native-command manifest operation."""


@dataclass
class SlackChannel(ConnectionReporter):
    """Channel adapter for Slack Web API.

    Inbound messages are delivered via ``enqueue`` (populated by a Slack
    Events API webhook handler or socket-mode listener).

    Outbound messages use ``chat.postMessage`` via httpx.
    """

    MAX_FILE_BYTES: ClassVar[int] = 1024 * 1024 * 1024

    token: str
    slack_channel_id: str
    channel_id: str = "slack"
    # The gateway entry name (``SlackChannelEntry.name``). Session keys embed
    # it (``agent:<id>:<entry name>:group:<channel>``), so approvals are bound
    # to it, not to ``channel_id`` -- which stays the adapter type id that
    # keys ``pending_overflow_policy_per_channel``. The registry fills it in
    # for every managed entry; the default only covers a hand-built adapter.
    name: str = "slack"
    sender_id: str = "slack-user"
    bot_user_id: str | None = None
    #: The workspace this bot belongs to (from ``auth.test``); setup card presses must match it.
    team_id: str | None = None
    reply_in_thread: bool = False
    signing_secret: str | None = None
    status_reactions_enabled: bool = False
    # Transport selection. ``socket`` uses Slack Socket Mode (an outbound
    # websocket long-connection) and needs no public Request URL; it requires
    # ``app_token`` (an ``xapp-`` App-Level Token with ``connections:write``).
    connection_mode: str = "webhook"
    app_token: str = ""
    app_id: str = ""
    manifest_token: str = ""
    command_request_url: str = ""
    # Sender admission (see ``agentos.channels._admission``). With neither
    # set the channel refuses every inbound sender, slash command and button.
    allowed_user_ids: list[str] = field(default_factory=list)
    pairing_enabled: bool = False
    pairing_store: ChannelPairingStore = field(default_factory=ChannelPairingStore)
    # Replaced in ``__post_init__`` by the strict policy derived from the
    # sender admission above; ``evaluate_access`` is what dispatch uses.
    policy: ChannelAccessPolicy = field(
        default_factory=lambda: ChannelAccessPolicy(allowlist_enabled=True)
    )
    _queue: asyncio.Queue[IncomingMessage] = field(
        default_factory=asyncio.Queue, init=False, repr=False
    )
    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)
    _connected: bool = field(default=False, init=False, repr=False)
    _last_message_at: datetime | None = field(default=None, init=False, repr=False)
    _dedupe: EventDedupeCache = field(
        default_factory=lambda: EventDedupeCache(max_size=10_000),
        init=False,
        repr=False,
    )
    _socket_task: asyncio.Task | None = field(default=None, init=False, repr=False)
    _socket_stop: asyncio.Event | None = field(default=None, init=False, repr=False)
    _background_tasks: set[asyncio.Task] = field(default_factory=set, init=False, repr=False)
    # User id -> this bot's own IM with that user, from their DMs or ``conversations.open``.
    _bot_ims: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    supports_slash_commands: bool = True
    webhook_path: str = ""
    _admission: SenderAdmission = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._admission = SenderAdmission(
            channel_name=self.name,
            platform_label="Slack",
            allowed_user_ids=frozenset(normalize_user_ids(self.allowed_user_ids)),
            pairing_enabled=self.pairing_enabled,
            pairing_store=self.pairing_store,
            # parse_event falls back to ``sender_id`` when Slack sent no user.
            placeholder_sender_ids=frozenset({self.sender_id}),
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
            "This Slack connection is paired. Send your message again to continue."
            if approved
            else "This Slack pairing request was denied."
        )
        await self.send(OutgoingMessage(content=content, metadata={"channel": chat_id}))

    @property
    def transport_name(self) -> str:
        """``websocket`` in Socket Mode so the gateway skips webhook routing."""
        return "websocket" if self.connection_mode == "socket" else "webhook"

    @property
    def capability_profile(self) -> ChannelCapabilityProfile:
        return ChannelCapabilityProfile(
            channel_type="slack",
            group_chat=True,
            mentions=True,
            streaming=True,
            native_file_upload=True,
            media=True,
            reactions=self.status_reactions_enabled,
            outbound_status_reactions=self.status_reactions_enabled,
            threads=True,
            thread_reply=True,
            edit=True,
            delete=True,
            transports=(self.transport_name,),
        )

    @property
    def platform_capability_manifest(self) -> ChannelPlatformManifest:
        return ChannelPlatformManifest.from_channel_profile(
            self.capability_profile,
            has_send_file=True,
        ).with_capabilities(
            ChannelPlatformCapability(
                category=ChannelPlatformCategories.FILES,
                status=ChannelPlatformCapabilityStatus.SUPPORTED,
                tools=("files.getUploadURLExternal", "files.completeUploadExternal"),
                required_scopes=("files:write",),
                mutates=True,
                notes=(
                    "Slack file delivery uses the external upload flow and requires files:write.",
                ),
            ),
            ChannelPlatformCapability(
                category=ChannelPlatformCategories.THREADS,
                status=ChannelPlatformCapabilityStatus.SUPPORTED,
                tools=("thread_ts",),
                notes=("Slack uploads and replies can target an existing thread_ts.",),
            ),
            ChannelPlatformCapability(
                category=ChannelPlatformCategories.ATTACHMENTS,
                status=ChannelPlatformCapabilityStatus.UNSUPPORTED,
                notes=("Inbound Slack file download is not implemented in this adapter.",),
            ),
        )

    @property
    def capabilities(self) -> frozenset[str]:
        return self.capability_profile.capability_tags()

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=SLACK_API_BASE,
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=30.0,
                trust_env=_trust_env(),
            )
        return self._client

    @property
    def status_reactor(self) -> Any:
        if not self.status_reactions_enabled:
            return NULL_STATUS_REACTOR
        if (reactor := getattr(self, "_status_reactor", None)) is None:
            reactor = self._status_reactor = SlackStatusReactor(self, log)
        return reactor

    async def close(self) -> None:
        """Close the underlying httpx client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @staticmethod
    def slash_command_manifest(request_url: str) -> dict[str, Any]:
        """Return the app-manifest fragment that registers Slack slash commands."""
        return slack_command_manifest(request_url)

    async def register_native_slash_commands(self) -> None:
        """Merge AgentOS commands into the existing Slack app manifest."""
        if not (self.app_id and self.manifest_token and self.command_request_url):
            log.info(
                "slack.commands_not_registered",
                reason="missing_manifest_config",
                config_keys=("app_id", "manifest_token", "command_request_url"),
                setup_hint=(
                    "Set Slack manifest sync fields or export with "
                    "`agentos channels native-commands slack --request-url ...`."
                ),
            )
            return

        headers = {"Authorization": f"Bearer {self.manifest_token}"}
        client = self._get_client()
        exported = await client.post(
            "/apps.manifest.export",
            json={"app_id": self.app_id},
            headers=headers,
        )
        exported.raise_for_status()
        export_data = exported.json()
        if not isinstance(export_data, dict) or not export_data.get("ok"):
            error = (
                export_data.get("error", "invalid response")
                if isinstance(export_data, dict)
                else "invalid response"
            )
            raise SlackManifestError(f"apps.manifest.export failed: {error}")
        manifest = export_data.get("manifest")
        if not isinstance(manifest, dict):
            raise SlackManifestError("apps.manifest.export returned no manifest")

        features = manifest.get("features")
        if not isinstance(features, dict):
            features = {}
            manifest["features"] = features
        command_fragment = slack_command_manifest(self.command_request_url)
        features["slash_commands"] = command_fragment["features"]["slash_commands"]

        updated = await client.post(
            "/apps.manifest.update",
            json={"app_id": self.app_id, "manifest": json.dumps(manifest)},
            headers=headers,
        )
        updated.raise_for_status()
        update_data = updated.json()
        if not isinstance(update_data, dict) or not update_data.get("ok"):
            error = (
                update_data.get("error", "invalid response")
                if isinstance(update_data, dict)
                else "invalid response"
            )
            raise SlackManifestError(f"apps.manifest.update failed: {error}")
        log.info(
            "slack.commands_registered",
            count=len(features["slash_commands"]),
            app_id=self.app_id,
        )

    # ------------------------------------------------------------------
    # Inbound
    # ------------------------------------------------------------------

    def enqueue(self, message: IncomingMessage) -> None:
        """Push an inbound Slack message into the receive queue."""
        self._queue.put_nowait(message)

    async def receive(self) -> IncomingMessage:
        """Block until an inbound message is available."""
        msg = await self._queue.get()
        self._last_message_at = datetime.now(UTC)
        log.debug("slack.receive", channel=self.slack_channel_id, content=msg.content[:80])
        return msg

    def parse_event(self, event: dict[str, Any]) -> IncomingMessage:
        """Convert a Slack event payload dict into IncomingMessage."""
        ts = event.get("ts")
        thread_ts = event.get("thread_ts")

        # channel_type: "channel"/"group" = group, "im"/"mpim" = DM
        # Fallback: infer from channel ID prefix (C = public, G = private, D = direct)
        channel_type = event.get("channel_type")
        if channel_type is None:
            ch = event.get("channel", "")
            if ch.startswith("C"):
                channel_type = "channel"
            elif ch.startswith("G"):
                channel_type = "group"
            elif ch.startswith("D"):
                channel_type = "im"

        metadata: dict[str, Any] = {
            "ts": ts,
            "thread_ts": thread_ts,
            "team": event.get("team"),
            "channel_type": channel_type,
            "is_group": channel_type in {"channel", "group"},
        }
        if interaction_type := event.get("interaction_type"):
            metadata["interaction_type"] = interaction_type

        # Detect thread root: thread_ts == ts
        if thread_ts is not None and ts is not None:
            metadata["is_thread_root"] = thread_ts == ts

        if _slack_event_not_typed(event):
            metadata[NOT_TYPED_METADATA_KEY] = True

        return IncomingMessage(
            sender_id=event.get("user", self.sender_id),
            channel_id=event.get("channel", self.slack_channel_id),
            content=_typed_text(event.get("text") or ""),
            metadata=metadata,
        )

    def build_reply_message(self, content: str, inbound: IncomingMessage) -> OutgoingMessage:
        """Target the inbound conversation so batch replies need no static channel id."""
        metadata: dict[str, Any] = {"channel": inbound.channel_id}
        if thread_ts := self._reply_thread_ts(inbound):
            metadata["thread_ts"] = thread_ts
        return OutgoingMessage(content=content, reply_to=inbound.channel_id, metadata=metadata)

    def streaming_reply_kwargs(self, inbound: IncomingMessage) -> dict[str, Any]:
        """Stream the reply into the inbound conversation."""
        kwargs = {"channel": inbound.channel_id}
        if thread_ts := self._reply_thread_ts(inbound):
            kwargs["thread_ts"] = thread_ts
        return kwargs

    def file_reply_kwargs(self, inbound: IncomingMessage) -> dict[str, Any]:
        """Send files into the thread the text reply goes to."""
        thread_ts = self._reply_thread_ts(inbound)
        return {"thread_id": thread_ts} if thread_ts else {}

    def _reply_thread_ts(self, inbound: IncomingMessage) -> str | None:
        """Resolve the Slack thread target for a reply to ``inbound``."""
        if not self.reply_in_thread:
            return None
        metadata = inbound.metadata or {}
        raw = metadata.get("thread_ts") or metadata.get("ts")
        return str(raw) if raw else None

    # ------------------------------------------------------------------
    # Outbound
    # ------------------------------------------------------------------

    async def send(self, message: OutgoingMessage) -> None:
        """Post a message to the originating Slack conversation.

        The destination is resolved from ``reply_to``: the gateway routes the
        source conversation there, so the bot answers wherever it was
        addressed without a statically configured ``slack_channel_id``. Slack
        conversation ids are prefixed ``C``/``G``/``D``; a bare message
        timestamp is treated as a thread anchor instead. An explicit
        ``metadata['channel']`` / ``metadata['thread_ts']`` still wins.
        """
        meta = message.metadata or {}
        channel = self.slack_channel_id
        thread_ts: str | None = None
        rt = (message.reply_to or "").strip()
        if rt[:1] in ("C", "G", "D"):
            channel = rt
        elif rt:
            thread_ts = rt
        if meta.get("channel"):
            channel = str(meta["channel"])
        if "thread_ts" in meta:
            thread_ts = meta["thread_ts"]
        # No account-wide fallback anchor here on purpose: one shared
        # ``thread_ts`` serves every channel, thread and user, so an outgoing
        # message without its own anchor would land in whichever conversation
        # last spoke. A reply that needs a thread carries one already, via
        # ``build_reply_message``/``streaming_reply_kwargs``; anything else
        # belongs in the channel, un-threaded.
        if not channel:
            log.error("slack.send_failed", channel="", error="no_target_channel")
            raise RuntimeError("Slack send has no target channel")

        segments = self._split_content_for_send(message.content)
        client = self._get_client()
        last_ts: str | None = None
        for index, segment in enumerate(segments):
            payload: dict[str, Any] = {"channel": channel, "text": segment}
            if thread_ts:
                # Every chunk of one logical reply belongs in the same
                # thread -- unlike a reply reference, this isn't "point at
                # message N", so it isn't first-chunk-only.
                payload["thread_ts"] = thread_ts
            if index == len(segments) - 1:
                # blocks/attachments describe the complete answer; putting
                # them on every chunk would repeat them, so they belong on
                # the last one only, same as Discord's embeds/components.
                for key, value in meta.items():
                    if key in ("channel", "thread_ts") or value is None:
                        continue
                    payload[key] = value

            resp = await retry_request(client.post, "/chat.postMessage", json=payload)
            resp.raise_for_status()
            data = resp.json()
            if not data.get("ok"):
                log.error("slack.send_failed", channel=channel, error=data.get("error"))
                raise RuntimeError(f"Slack API error: {data.get('error')}")
            last_ts = data.get("ts")
        log.debug("slack.send", channel=channel, ts=last_ts)

    @staticmethod
    def _split_content_for_send(content: str) -> list[str]:
        """Split *content* into one message per Slack's text-field cap.

        Reuses the same splitter Telegram's and Discord's adapters rely on
        (see ``_SLACK_MESSAGE_TEXT_LIMIT``) rather than a fourth,
        independently-drifting length check.
        """
        segments: list[str] = []
        remaining = content
        while True:
            head, tail = split_text_for_limit(remaining, _SLACK_MESSAGE_TEXT_LIMIT)
            segments.append(head)
            if not tail:
                return segments
            remaining = tail

    async def send_file(
        self,
        channel_id: str,
        file_path: str,
        content: str = "",
        *,
        thread_id: str | None = None,
    ) -> ChannelSendResult:
        """Upload a local file to Slack using the external upload flow."""
        target_channel, sep, thread_ts = (channel_id or "").partition("|")
        if not sep:
            if target_channel[:1] in ("C", "G", "D"):
                target_channel, thread_ts = target_channel, ""
            elif target_channel:
                target_channel, thread_ts = "", target_channel
        target_channel = target_channel or self.slack_channel_id
        thread_ts = thread_id or thread_ts
        if not target_channel:
            raise RuntimeError("Slack file upload has no target channel")

        path = Path(file_path)
        file_size = check_channel_file_size(path, self.MAX_FILE_BYTES, "Slack")
        client = self._get_client()
        start_resp = await retry_request(
            client.post,
            "/files.getUploadURLExternal",
            # This method reads form fields only; it does not see a JSON body.
            data={"filename": path.name, "length": file_size},
        )
        start_resp.raise_for_status()
        start_data = start_resp.json()
        if not start_data.get("ok"):
            raise RuntimeError(f"Slack file upload init error: {start_data.get('error')}")
        upload_url = str(start_data.get("upload_url", ""))
        file_id = str(start_data.get("file_id", ""))
        if not upload_url or not file_id:
            raise RuntimeError("Slack file upload init response missing upload_url/file_id")

        async def _upload() -> httpx.Response:
            # Reopened per attempt: a retry that reused an already-consumed
            # handle would upload an empty body.
            with path.open("rb") as f:
                return await client.post(upload_url, files={"file": (path.name, f)})

        upload_resp = await retry_request(_upload)
        upload_resp.raise_for_status()

        complete_payload: dict[str, Any] = {
            "files": [{"id": file_id, "title": path.name}],
            "channel_id": target_channel,
        }
        if thread_ts:
            complete_payload["thread_ts"] = thread_ts
        if content:
            complete_payload["initial_comment"] = content
        complete_resp = await retry_request(
            client.post,
            "/files.completeUploadExternal",
            json=complete_payload,
        )
        complete_resp.raise_for_status()
        complete_data = complete_resp.json()
        if not complete_data.get("ok"):
            raise RuntimeError(f"Slack file upload complete error: {complete_data.get('error')}")
        return ChannelSendResult.sent(
            capability=ChannelCapabilities.NATIVE_FILE_UPLOAD,
            target_id=channel_id,
            provider_file_id=file_id,
        )

    def _split_message_ref(self, message_id: str) -> tuple[str, str]:
        """Split ``<channel_id>|<ts>`` into its parts; a bare ``ts`` uses the default.

        Mirrors Telegram's ``<chat_id>|<message_id>``: a ``ts`` is only unique
        within its conversation, so edit/delete must be told which one, and
        the ``message`` tool encodes ``target`` into the id for that reason.
        """
        channel, sep, ts = message_id.partition("|")
        if not sep:
            channel, ts = "", message_id
        channel = channel or self.slack_channel_id
        if not channel:
            raise RuntimeError("Slack edit/delete has no target channel; use '<channel_id>|<ts>'")
        return channel, ts

    async def edit(self, message_id: str, content: str) -> None:
        """Update an existing Slack message via chat.update.

        ``message_id`` may be ``<channel_id>|<ts>`` to address a conversation
        other than ``slack_channel_id``.
        """
        channel, ts = self._split_message_ref(message_id)
        payload: dict[str, Any] = {
            "channel": channel,
            "ts": ts,
            "text": content,
        }
        client = self._get_client()
        resp = await retry_request(client.post, "/chat.update", json=payload)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            log.error("slack.edit_failed", error=data.get("error"), message_id=message_id)
            raise RuntimeError(f"Slack API error: {data.get('error')}")
        log.debug("slack.edit", message_id=message_id)

    async def delete(self, message_id: str) -> None:
        """Delete a Slack message via chat.delete.

        ``message_id`` may be ``<channel_id>|<ts>`` to address a conversation
        other than ``slack_channel_id``.
        """
        channel, ts = self._split_message_ref(message_id)
        payload: dict[str, Any] = {
            "channel": channel,
            "ts": ts,
        }
        client = self._get_client()
        resp = await retry_request(client.post, "/chat.delete", json=payload)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            log.error("slack.delete_failed", error=data.get("error"), message_id=message_id)
            raise RuntimeError(f"Slack API error: {data.get('error')}")
        log.debug("slack.delete", message_id=message_id)

    # ------------------------------------------------------------------
    # Streaming (T008)
    # ------------------------------------------------------------------

    async def send_streaming(
        self,
        chunks: AsyncIterator[str],
        *,
        channel: str | None = None,
        thread_ts: str | None = None,
        update_interval_ms: int = 500,
    ) -> str | None:
        """Send a streaming message: post first chunk, update with subsequent chunks.

        Returns the message ``ts`` or ``None`` if the iterator was empty.
        ``channel`` targets the originating conversation (defaulting to
        ``slack_channel_id``) so a streamed reply lands where the bot was
        addressed without a statically configured channel.

        Uses ``StreamThrottle`` so a fast producer cannot fire two
        concurrent ``chat.update`` calls and a single network failure
        does not lose accumulated text.

        A stream longer than ``_SLACK_MESSAGE_TEXT_LIMIT`` is delivered as
        several messages, the way ``send()`` already splits a long reply and
        the way Telegram's and Discord's ``send_streaming`` roll over: the
        open message is edited up to the largest prefix that fits, frozen
        there, and the rest opens a new message (in the same thread). Before
        this, every ``chat.update`` carried the whole accumulated text, which
        Slack rejects past 40000 characters (``msg_too_long``), so a long
        streamed reply failed part way through (#3068). Safe because the
        chunks are append-only deltas -- see ``DiscordChannel.send_streaming``.
        Returns the ``ts`` of the last message opened.
        """
        client = self._get_client()
        target = channel or self.slack_channel_id
        if not target:
            log.error("slack.stream_failed", channel="", error="no_target_channel")
            raise RuntimeError("Slack stream has no target channel")
        throttle = StreamThrottle(interval_s=update_interval_ms / 1000.0)
        message_ts: str | None = None
        # Watermarks in *source* characters, so a fence the splitter had to
        # rebalance cannot shift them; ``carry`` is the reopening fence the
        # open message starts with when it continues a code block.
        segment_start = 0
        delivered = 0
        carry = ""

        async def _stream_post(text: str) -> str:
            payload: dict[str, Any] = {
                "channel": target,
                "text": text,
            }
            if thread_ts:
                payload["thread_ts"] = thread_ts
            resp = await retry_request(client.post, "/chat.postMessage", json=payload)
            resp.raise_for_status()
            data = resp.json()
            if not data.get("ok"):
                raise RuntimeError(f"Slack API error: {data.get('error')}")
            ts = str(data["ts"])
            log.debug("slack.stream_start", ts=ts)
            return ts

        async def _stream_edit(text: str) -> None:
            resp = await retry_request(
                client.post,
                "/chat.update",
                json={
                    "channel": target,
                    "ts": message_ts,
                    "text": text,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            if not data.get("ok"):
                log.error(
                    "slack.stream_edit_failed",
                    error=data.get("error"),
                    message_id=message_ts,
                )
                raise RuntimeError(f"Slack API error: {data.get('error')}")

        async def _post_segments(remaining: str) -> None:
            """Post *remaining* as one or more new messages, splitting at the cap.

            ``delivered`` advances after each successful post, so a failure
            part way through never resends text that is already visible.
            """
            nonlocal message_ts, segment_start, delivered, carry
            while True:
                head, consumed, reopener = split_stream_segment(
                    carry + remaining, _SLACK_MESSAGE_TEXT_LIMIT
                )
                message_ts = await _stream_post(head)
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
            nonlocal segment_start, delivered, carry
            pending = text[segment_start:]
            head, consumed, reopener = split_stream_segment(
                carry + pending, _SLACK_MESSAGE_TEXT_LIMIT
            )
            await _stream_edit(head)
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

        # ``delivered < len(text)`` mirrors the Telegram and Discord adapters:
        # skip a final flush that would repeat the last one verbatim when
        # nothing arrived after the last successful post or edit.
        if delivered < len(throttle.text):
            await throttle.force_flush(post=_post, edit=_edit)
        if message_ts is not None:
            log.debug("slack.stream_end", ts=message_ts, length=len(throttle.text))

        return message_ts

    # ------------------------------------------------------------------
    # Mentions (T004)
    # ------------------------------------------------------------------

    @staticmethod
    def extract_mentions(text: str) -> list[str]:
        """Extract user IDs from Slack mention markup like ``<@U123>`` or ``<@U123|name>``."""
        return _MENTION_RE.findall(text)

    @staticmethod
    def format_mention(user_id: str) -> str:
        """Format a user ID as a Slack mention string."""
        return f"<@{user_id}>"

    def is_mentioned(self, text: str) -> bool:
        """Check whether this bot is mentioned in the given text."""
        if self.bot_user_id is None:
            return False
        return self.bot_user_id in self.extract_mentions(text)

    def is_group_mentioned(self, msg: IncomingMessage) -> bool:
        """Uniform mention check for group gating. Delegates to is_mentioned."""
        return self.is_mentioned(msg.content)

    # Note: Slack Web API has no typing endpoint for webhook-based bots.
    # send_typing() is intentionally not implemented here.

    # ------------------------------------------------------------------
    # Lifecycle (T006)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Validate the bot token, store ``bot_user_id``, and - in Socket Mode -
        open the Slack Socket Mode long-connection."""
        self._admission.log_if_closed()
        client = self._get_client()
        resp = await client.post("/auth.test")
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise SlackAuthError(data.get("error", "unknown auth error"))
        self.bot_user_id = data["user_id"]
        self.team_id = data.get("team_id") or self.team_id
        try:
            await self.register_native_slash_commands()
        except (httpx.HTTPError, SlackManifestError, ValueError) as exc:
            log.warning("slack.commands_not_registered", reason="sync_failed", error=str(exc))
        if self.connection_mode == "socket":
            if not self.app_token:
                raise SlackAuthError(
                    "connection_mode='socket' requires app_token (an xapp- App-Level Token)"
                )
            initial_socket_url = await self._open_socket_connection()
            self._socket_stop = asyncio.Event()
            self._socket_task = asyncio.create_task(
                self._run_socket_loop(initial_socket_url), name="slack-socket-mode"
            )
        self._connected = True
        log.info("slack.started", bot_user_id=self.bot_user_id, mode=self.connection_mode)

    async def stop(self) -> None:
        """Gracefully shut down the channel adapter."""
        if self._socket_stop is not None:
            self._socket_stop.set()
        if self._socket_task is not None:
            self._socket_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._socket_task
            self._socket_task = None
        for task in list(self._background_tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._background_tasks.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._connected = False
        log.info("slack.stopped")

    # ------------------------------------------------------------------
    # Socket Mode transport (no public Request URL required)
    # ------------------------------------------------------------------

    async def _open_socket_connection(self) -> str:
        """Open a Socket Mode session and return the issued ``wss://`` url."""
        client = self._get_client()
        resp = await client.post(
            "/apps.connections.open",
            headers={"Authorization": f"Bearer {self.app_token}"},
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise SlackAuthError(f"apps.connections.open failed: {data.get('error')}")
        return str(data["url"])

    async def _run_socket_loop(self, initial_socket_url: str | None = None) -> None:
        """Maintain the Socket Mode websocket, reconnecting with backoff."""
        import websockets

        backoff = 1.0
        stop = self._socket_stop
        next_socket_url = initial_socket_url
        while stop is None or not stop.is_set():
            try:
                ws_url = next_socket_url or await self._open_socket_connection()
                next_socket_url = None
                async with websockets.connect(
                    ws_url, ping_interval=30, ping_timeout=20, max_size=None
                ) as ws:
                    self._set_connected(True)
                    backoff = 1.0
                    log.info("slack.socket_mode.connected")
                    async for raw in ws:
                        if stop is not None and stop.is_set():
                            break
                        await self._handle_socket_frame(ws, raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                next_socket_url = None
                self._set_connected(False)
                log.warning("slack.socket_mode.reconnect", error=str(exc), backoff=backoff)
                if stop is None:
                    break
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=backoff)
                if stop.is_set():
                    break
                backoff = min(backoff * 2, 30.0)

    async def _handle_socket_frame(self, ws: Any, raw: str | bytes) -> None:
        """Ack and dispatch a single Socket Mode frame."""
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
            return
        # Slack requires an ack (echo the envelope id) within 3 seconds.
        envelope_id = msg.get("envelope_id")
        if envelope_id:
            with contextlib.suppress(Exception):
                await ws.send(json.dumps({"envelope_id": envelope_id}))
        mtype = msg.get("type")
        if mtype == "disconnect":
            # Slack rotates connections periodically; close so the loop reconnects.
            with contextlib.suppress(Exception):
                await ws.close()
            return
        payload = msg.get("payload")
        if mtype == "slash_commands":
            if isinstance(payload, dict):
                await self._ingest_slash_command(payload)
            return
        if mtype == "interactive":
            if isinstance(payload, dict):
                task = asyncio.create_task(self._handle_slack_interactive(payload))
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
            return
        if mtype != "events_api":
            return
        if isinstance(payload, dict) and payload.get("type") == "event_callback":
            self._ingest_event_callback(payload)

    def is_connected(self) -> bool:
        """Return whether the adapter has been started and is connected."""
        return self._connected

    # ------------------------------------------------------------------
    # Gateway Webhook (T012)
    # ------------------------------------------------------------------

    def create_webhook_route(self, path: str | None = None) -> Route:
        """Return a Starlette Route for handling Slack Events API webhooks."""
        return Route(
            path or self.webhook_path or "/slack/events",
            endpoint=self._handle_webhook,
            methods=["POST"],
        )

    async def _handle_webhook(self, request: Request) -> Response:
        """Handle an incoming Slack Events API request."""
        body = await request.body()

        # Signature verification. A blank secret is treated as no secret: an
        # empty HMAC key is one anybody can compute with, so it would verify
        # forged requests rather than reject them.
        if self.signing_secret:
            timestamp = request.headers.get("X-Slack-Request-Timestamp", "")
            signature = request.headers.get("X-Slack-Signature", "")

            # Reject requests older than 5 minutes (replay protection)
            try:
                if abs(time.time() - float(timestamp)) > 300:
                    return Response(status_code=403)
            except (ValueError, TypeError):
                return Response(status_code=403)

            if not self._verify_signature(body, timestamp, signature):
                return Response(status_code=401)
        else:
            # Fail closed. Without a signing secret nothing about this request
            # can be attributed to Slack, so an unauthenticated caller could
            # forge events, slash commands, or interactive payloads. The one
            # exception is the ``url_verification`` handshake: it only echoes a
            # challenge back and has no side effects, so an operator can still
            # pass Slack's endpoint check while wiring the secret up.
            challenge = _unsigned_url_verification_challenge(body, request.headers)
            if challenge is None:
                log.warning("slack.webhook_unsigned_rejected")
                return Response(
                    "Slack signing secret required",
                    status_code=401,
                )
            log.warning("slack.webhook_no_signing_secret")
            return JSONResponse({"challenge": challenge})

        content_type = request.headers.get("content-type", "")
        if content_type.startswith("application/x-www-form-urlencoded"):
            form = await request.form()
            if "payload" in form:
                try:
                    payload_str = form["payload"]
                    if not isinstance(payload_str, str):
                        payload_str_bytes = await payload_str.read()
                        payload_str = (
                            payload_str_bytes.decode("utf-8")
                            if isinstance(payload_str_bytes, bytes)
                            else str(payload_str_bytes)
                        )
                    payload = json.loads(payload_str)
                except Exception:
                    return Response(status_code=400)
                task = asyncio.create_task(self._handle_slack_interactive(payload))
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
                return Response(status_code=200)
            if not await self._ingest_slash_command(form):
                return Response(status_code=400)
            return Response(status_code=200)

        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return Response(status_code=400)

        event_type = data.get("type")

        if event_type == "url_verification":
            challenge = data.get("challenge", "")
            return JSONResponse({"challenge": challenge})

        if event_type == "event_callback":
            self._ingest_event_callback(data)

        return Response(status_code=200)

    async def _ingest_slash_command(self, payload: Mapping[str, Any]) -> bool:
        """Normalize and enqueue a Slack slash command from either transport."""
        command = str(payload.get("command") or "").strip()
        if not command.startswith("/"):
            return False
        text = str(payload.get("text") or "").strip()
        message = self.parse_event(
            {
                "user": str(payload.get("user_id") or "unknown"),
                "channel": str(payload.get("channel_id") or self.slack_channel_id),
                "text": f"{command} {text}".strip(),
                "team": payload.get("team_id"),
                "interaction_type": "slash_command",
            }
        )
        # A slash command names its conversation by ``channel_name``: ``directmessage``
        # for a one-to-one DM (a multi-person DM is ``mpdm-...``). The proof needs that,
        # a D conversation from this bot's own workspace, and no Slack Connect sharing.
        # A slash command also runs in a DM between two people, so the D conversation
        # must be the bot's own IM with the sender.
        if (
            payload.get("channel_name") == "directmessage"
            and str(payload.get("is_ext_shared_channel") or "").lower() not in {"true", "1"}
            and self._is_own_workspace_im(
                payload.get("channel_id"),
                "im",
                payload.get("user_team") or payload.get("team_id"),
                payload.get("team_id"),
            )
            and await self._bot_im_with(message.sender_id) == payload.get("channel_id")
        ):
            message.metadata[DIRECT_1TO1_METADATA_KEY] = True
        self.enqueue(message)
        return True

    async def _bot_im_with(self, user_id: str) -> str | None:
        """This bot's own IM with *user_id*, or None when it cannot be learned.

        Known from that user's DMs to the bot; otherwise asked once with
        ``conversations.open`` (which opens or returns the bot's IM, never a DM between
        two people) and remembered. Any failure or timeout answers None.
        """
        if not user_id or user_id == "unknown":
            return None
        if known := self._bot_ims.get(user_id):
            return known
        try:
            data = await asyncio.wait_for(
                self._post_json("/conversations.open", {"users": user_id}),
                timeout=_BOT_IM_LOOKUP_TIMEOUT,
            )
        except Exception as exc:
            log.warning("slack.bot_im_lookup_failed", error=str(exc))
            return None
        channel = data.get("channel")
        channel_id = channel.get("id") if isinstance(channel, dict) else None
        if not isinstance(channel_id, str) or not channel_id:
            return None
        self._bot_ims[user_id] = channel_id
        return channel_id

    async def send_setup_card(self, user_id: str, view: dict[str, Any]) -> str | None:
        """Post a setup proposal's card to *user_id*'s DM; return ``<channel>|<ts>``.

        ``chat.postMessage`` with a user id as the channel opens that user's DM with the
        bot, so the card cannot land in a shared conversation.
        """
        from agentos.channels._setup_cards import slack_card

        data = await self._post_json("/chat.postMessage", slack_card(view, str(user_id)))
        channel, ts = data.get("channel"), data.get("ts")
        return f"{channel}|{ts}" if channel and ts else None

    async def update_setup_card(self, ref: str, view: dict[str, Any]) -> None:
        """Rewrite a setup card (``<channel>|<ts>``) as closed, without its buttons."""
        from agentos.channels._setup_cards import slack_closed

        channel, _, ts = ref.partition("|")
        await self._post_json("/chat.update", slack_closed(view, channel, ts))

    async def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        resp = await retry_request(self._get_client().post, path, json=payload)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Slack API error: {data.get('error')}")
        return cast("dict[str, Any]", data)

    async def _handle_setup_interactive(self, payload: dict[str, Any], value: str) -> None:
        """A press on a setup card: Slack authenticated the payload, the gateway decides."""
        from agentos.gateway.setup_channels import get_setup_channel_approvals

        user_id = str((payload.get("user") or {}).get("id") or "")
        channel_id = str((payload.get("channel") or {}).get("id") or "")
        # Slack direct-message conversation ids start with D; C and G are channels and groups
        # (a multi-person DM is a G or C conversation, never a D).
        is_dm = channel_id.startswith("D") and bool(user_id)
        # The press must come from this bot's own workspace: with Slack Connect a user id
        # from another workspace can collide with an approver's.
        # (the payload's ``user.team_id`` is the user's own workspace, which for a Slack
        # Connect user is another one).
        press_team = str((payload.get("team") or {}).get("id") or "")
        user_team = str((payload.get("user") or {}).get("team_id") or "")
        if not self.team_id or press_team != self.team_id or user_team != self.team_id:
            log.warning("slack.setup_press_wrong_team", user_id=user_id)
            is_dm = False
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
                    self.name, sender_id=user_id, is_dm=is_dm, admitted=admitted, token=value
                )
            ).text
        response_url = payload.get("response_url")
        if not response_url:
            return
        try:
            async with httpx.AsyncClient() as client:
                await client.post(
                    response_url,
                    json={"text": text, "response_type": "ephemeral", "replace_original": False},
                )
        except Exception as exc:
            log.warning("slack.setup_interactive_response_failed", error=str(exc))

    async def _handle_slack_interactive(self, payload: dict[str, Any]) -> None:
        actions = payload.get("actions", [])
        if not actions:
            return
        action = actions[0]
        value = action.get("value", "")
        if value.startswith("setup:"):
            await self._handle_setup_interactive(payload, value)
            return
        from agentos.gateway.approval_custody import parse_approval_press

        press = parse_approval_press(value)
        if press is None:
            return
        act, approval_id = press
        approved = act != "deny"

        user_id = payload.get("user", {}).get("id", "unknown")
        channel_id = payload.get("channel", {}).get("id", "unknown")
        team_id = payload.get("team", {}).get("id")

        # 1. Admission Check: the same sender admission that gates chat turns.
        is_group = not channel_id.startswith("D")
        decision = self.evaluate_access(
            IncomingMessage(sender_id=user_id, channel_id=channel_id, content=""),
            is_group=is_group,
            mentioned=True,
        )
        if not decision.admit:
            log.warning(
                "slack.interactive_unauthorized_click",
                user_id=user_id,
                channel_id=channel_id,
            )
            return

        from agentos.gateway.approval_queue import get_approval_queue

        queue = get_approval_queue()

        # 2. Retrieve PendingApproval and verify sessionKey match
        try:
            entry = queue.get(approval_id)
        except KeyError:
            response_url = payload.get("response_url")
            if response_url:
                try:
                    async with httpx.AsyncClient() as client:
                        await client.post(
                            response_url,
                            json={
                                "text": "Error: Approval request not found or expired.",
                                "response_type": "ephemeral",
                            },
                        )
                except Exception as exc:
                    log.warning("slack.interactive_keyerror_post_failed", error=str(exc))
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
            channel_name=self.name,
            sender_id=user_id,
            chat_id=channel_id,
            is_dm=not is_group,
        )
        if custody.allowed and act == ALLOW_SESSION_ACTION:
            custody = session_grant_custody(
                entry, channel_name=self.name, sender_id=user_id, chat_id=channel_id
            )
        if not custody.allowed:
            log_custody_refusal(custody, channel=self.name, approval_id=approval_id)
            response_url = payload.get("response_url")
            if response_url:
                try:
                    async with httpx.AsyncClient() as client:
                        await client.post(
                            response_url,
                            json={
                                "text": custody_refusal_text(custody),
                                "response_type": "ephemeral",
                            },
                        )
                except Exception as exc:
                    log.warning("slack.interactive_mismatch_post_failed", error=str(exc))
            return

        # 3. Resolve Approval Queue
        try:
            resumed = resolve_press(queue, entry, act)
        except ValueError:
            response_url = payload.get("response_url")
            if response_url:
                try:
                    async with httpx.AsyncClient() as client:
                        await client.post(
                            response_url,
                            json={
                                "text": "Error: Approval request was already resolved.",
                                "response_type": "ephemeral",
                            },
                        )
                except Exception as exc:
                    log.warning("slack.interactive_valueerror_post_failed", error=str(exc))
            return

        response_url = payload.get("response_url")
        orig_message = payload.get("message", {})
        orig_text = orig_message.get("text", "")
        new_blocks = []
        for block in orig_message.get("blocks", []):
            if block.get("block_id") != "approval_actions":
                new_blocks.append(block)

        decision_text = press_outcome_text(act)
        new_blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*{decision_text}*",
                },
            }
        )

        if response_url:
            try:
                async with httpx.AsyncClient() as client:
                    await client.post(
                        response_url,
                        json={
                            "text": orig_text,
                            "blocks": new_blocks,
                            "replace_original": True,
                        },
                    )
            except Exception as exc:
                log.warning("slack.interactive_response_post_failed", error=str(exc))

        if resumed:
            # The turn waiting on this approval took the answer and goes on.
            return
        msg = self.parse_event(
            {
                "user": user_id,
                "channel": channel_id,
                "text": "Approve" if approved else "Deny",
                "team": team_id,
                "ts": orig_message.get("ts"),
                "thread_ts": orig_message.get("thread_ts"),
            }
        )
        # A button press, not typed text.
        msg.metadata[NOT_TYPED_METADATA_KEY] = True
        if self._is_own_workspace_im(
            channel_id,
            msg.metadata.get("channel_type"),
            (payload.get("user") or {}).get("team_id"),
            team_id,
        ):
            msg.metadata[DIRECT_1TO1_METADATA_KEY] = True
        self.enqueue(msg)

    def _ingest_event_callback(self, data: dict[str, Any]) -> None:
        """Shared inbound path for an Events API ``event_callback`` payload,
        used by both the webhook handler and the Socket Mode loop."""
        event = data.get("event", {})
        if not isinstance(event, dict) or event.get("type") not in {"message", "app_mention"}:
            return
        # Only plain user messages are input; drop edits/deletes/joins and the
        # bot's own streaming-edit echoes (``message_changed`` etc.).
        if event.get("subtype") not in (None, "file_share", "me_message", "thread_broadcast"):
            return
        if self._is_own_message(event):
            return
        event_instance_key = (
            f"{event.get('channel')}:{event.get('ts')}"
            if event.get("channel") and event.get("ts")
            else ""
        )
        dedupe_key = str(
            event.get("client_msg_id") or event_instance_key or data.get("event_id") or ""
        ).strip(":")
        if dedupe_key and not self._dedupe.check_and_add(dedupe_key):
            return
        message = self.parse_event(event)
        # The envelope names the workspace that delivered the event; the
        # event's own ``team`` can be missing, or (Slack Connect) the sender's.
        if team_id := data.get("team_id"):
            message.metadata["team_id"] = team_id
        if self._is_own_workspace_im(
            event.get("channel"),
            message.metadata.get("channel_type"),
            event.get("user_team") or event.get("team"),
            event.get("team"),
            event.get("source_team"),
            data.get("team_id"),
        ):
            message.metadata[DIRECT_1TO1_METADATA_KEY] = True
            # Slack only delivers IMs the bot is in: this one is the bot's own IM.
            self._bot_ims[message.sender_id] = str(event.get("channel"))
        self.enqueue(message)

    def _is_own_workspace_im(
        self, channel_id: Any, channel_type: Any, user_team: Any, *other_teams: Any
    ) -> bool:
        """Slack's proof of a one-to-one DM from someone in this bot's own workspace.

        A ``D`` conversation of type ``im`` (a multi-person DM is ``mpim``, a ``G`` or
        ``C`` conversation), the sender's own workspace (*user_team*) is this bot's, and
        so is every other workspace the payload names: with Slack Connect a user id from
        another workspace can collide with an approver's.
        """
        if not self.team_id or channel_type != "im" or not str(channel_id or "").startswith("D"):
            return False
        if str(user_team or "") != self.team_id:
            return False
        return all(str(team) == self.team_id for team in other_teams if team)

    def _is_own_message(self, event: dict[str, Any]) -> bool:
        """Drop the bot's own messages so replies never loop back as input."""
        if event.get("subtype") == "bot_message" or event.get("bot_id"):
            return True
        return bool(self.bot_user_id and event.get("user") == self.bot_user_id)

    def _verify_signature(self, body: bytes, timestamp: str, signature: str) -> bool:
        """Verify Slack request signature using HMAC-SHA256."""
        if not self.signing_secret:
            return False
        sig_basestring = b"v0:" + timestamp.encode() + b":" + body
        expected = (
            "v0="
            + hmac.HMAC(
                self.signing_secret.encode(),
                sig_basestring,
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(expected, signature)

    # ------------------------------------------------------------------
    # Health Check (T014)
    # ------------------------------------------------------------------

    async def health_check(self) -> ChannelHealth:
        """Return current health status of the Slack adapter."""
        return ChannelHealth(
            connected=self._connected,
            bot_user_id=self.bot_user_id,
            last_message_at=self._last_message_at,
        )
