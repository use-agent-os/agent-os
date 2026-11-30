"""A gateway-in-a-box for the chat-channel setup approval tests and the demo run.

The real ``SetupProposalService`` (on a scratch SQLite file and a scratch config), the
real ``SetupChannelApprovals`` and the real Telegram, Slack and Discord adapters. Only
the HTTP layer is fake: each adapter's ``httpx`` client runs on a ``MockTransport`` that
records every request it would have sent and answers like the platform does. Nothing
touches the network and no token is real.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from agentos.agents.registry import AgentRegistry
from agentos.channel_pairing import ChannelAdmission
from agentos.channels import slack as slack_module
from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.slack import SlackChannel
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.gateway import setup_proposals as sp
from agentos.gateway.config import GatewayConfig
from agentos.gateway.setup_channels import SetupChannelApprovals, set_setup_channel_approvals
from agentos.session.storage import SessionStorage

_REAL_CLIENT = httpx.AsyncClient

TELEGRAM_APPROVER = "111"
SLACK_APPROVER = "U0APPROVER"
DISCORD_APPROVER = "222000000000000001"
EMAIL_APPROVER = "boss@example.com"

PROPOSER = {"agent_id": "main", "session_key": "agent:main:chat-1", "caller_kind": "agent"}
GROUP_ROUTE = {"channel": "telegram", "peer_kind": "group", "peer_id": "-1001234567890"}
TEAM_CHANGES: list[dict[str, Any]] = [
    {"op": "team.create", "prefix": "research"},
    {"op": "binding.add", "agent_id": "research-coordinator", "match": GROUP_ROUTE},
]


class Clock:
    def __init__(self) -> None:
        self.now = 1_750_000_000_000

    def __call__(self) -> int:
        return self.now


class FakeSessions:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, dict[str, Any]]] = []

    async def inject_message(
        self, session_key: str, message: str, provenance: dict[str, Any] | None = None
    ) -> bool:
        self.messages.append((session_key, message, provenance or {}))
        return True


class FakePairing:
    """Pairing grants by sender id; stands in for the on-disk store."""

    def __init__(self, platform: str, admitted: set[str]) -> None:
        self.platform = platform
        self.admitted = admitted

    def admission(self, channel_name: str, sender_id: str) -> ChannelAdmission | None:
        if str(sender_id) in self.admitted:
            return ChannelAdmission(channel_name, str(sender_id), "grant", 1)
        return None

    def validate_admission(self, admission: ChannelAdmission) -> bool:
        return admission.sender_id in self.admitted


@dataclass
class HttpLog:
    """Every request the adapters made, with the JSON body they sent."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    def of(self, platform: str, endpoint: str | None = None) -> list[dict[str, Any]]:
        return [
            call
            for call in self.calls
            if call["platform"] == platform and (endpoint is None or call["endpoint"] == endpoint)
        ]


def _body(request: httpx.Request) -> Any:
    if not request.content:
        return None
    try:
        return json.loads(request.content)
    except ValueError:
        return request.content.decode(errors="replace")


class Rig:
    """The scratch gateway. Build it with :meth:`create`; close it with :meth:`close`."""

    def __init__(self) -> None:
        self.http = HttpLog()
        self.clock = Clock()
        self.sessions = FakeSessions()
        self.cannot_dm: set[str] = set()
        self._counter = 0

    @classmethod
    async def create(
        cls,
        tmp_path: Path,
        monkeypatch: Any,
        *,
        telegram_approvers: list[str] | None = None,
        slack_approvers: list[str] | None = None,
        discord_approvers: list[str] | None = None,
        email_approvers: list[str] | None = None,
    ) -> Rig:
        rig = cls()
        monkeypatch.setattr("agentos.gateway.config_persist.persist_config", lambda *a, **k: None)
        rig.cfg = GatewayConfig(
            channels={
                "channels": [
                    {
                        "type": "telegram",
                        "name": "telegram",
                        "token": "tg-test-token",
                        "setup_approvers": (
                            [TELEGRAM_APPROVER]
                            if telegram_approvers is None
                            else telegram_approvers
                        ),
                    },
                    {
                        "type": "slack",
                        "name": "slack",
                        "token": "xoxb-test",
                        "signing_secret": "secret",
                        "allowed_user_ids": [SLACK_APPROVER, "U0OTHER"],
                        "setup_approvers": (
                            [SLACK_APPROVER] if slack_approvers is None else slack_approvers
                        ),
                    },
                    {
                        "type": "discord",
                        "name": "discord",
                        "token": "dc-test-token",
                        "allowed_user_ids": [DISCORD_APPROVER, "222000000000000002"],
                        "setup_approvers": (
                            [DISCORD_APPROVER] if discord_approvers is None else discord_approvers
                        ),
                    },
                    {
                        "type": "email",
                        "name": "mail",
                        "imap_host": "imap.example.com",
                        "imap_username": "agent",
                        "smtp_host": "smtp.example.com",
                        "from_address": "agent@example.com",
                        "allowed_senders": [EMAIL_APPROVER],
                        "setup_approvers": (
                            [EMAIL_APPROVER] if email_approvers is None else email_approvers
                        ),
                    },
                ]
            }
        )
        rig.storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
        rig.registry = AgentRegistry(rig.cfg)
        rig.service = sp.SetupProposalService(
            storage=rig.storage,
            registry=rig.registry,
            session_manager=rig.sessions,
            clock_ms=rig.clock,
            workspace_root=tmp_path / "workspaces",
        )
        rig._build_adapters(monkeypatch)
        rig.approvals = SetupChannelApprovals(
            config_getter=lambda: rig.cfg,
            channel_getter=rig.adapters.get,
            service_getter=lambda: rig.service,
            clock_ms=rig.clock,
        )
        rig.service.add_listener(rig.approvals.on_event)
        rig.service.set_approval_channels(rig.approvals.approval_channels)
        set_setup_channel_approvals(rig.approvals)
        return rig

    async def close(self) -> None:
        set_setup_channel_approvals(None)
        await self.storage.close()

    # ── Adapters on fake transports ──────────────────────────────────────────

    def _build_adapters(self, monkeypatch: Any) -> None:
        telegram = TelegramChannel(TelegramChannelConfig(name="telegram", token="tg-test-token"))
        telegram.pairing_store = FakePairing("telegram", {TELEGRAM_APPROVER, "333"})  # type: ignore[assignment]
        telegram._client = self._client("telegram", "https://api.telegram.org")

        slack = SlackChannel(
            token="xoxb-test",
            slack_channel_id="C0DEFAULT",
            name="slack",
            signing_secret="secret",
            allowed_user_ids=[SLACK_APPROVER, "U0OTHER"],
            team_id="T1",
        )
        slack._client = self._client("slack", "https://slack.com/api")
        monkeypatch.setattr(
            slack_module.httpx,
            "AsyncClient",
            lambda *a, **k: _REAL_CLIENT(
                transport=httpx.MockTransport(self._handler("slack_hook"))
            ),
        )

        discord = DiscordChannel(
            DiscordChannelConfig(
                name="discord",
                token="dc-test-token",
                allowed_user_ids=[DISCORD_APPROVER, "222000000000000002"],
            )
        )
        discord._client = self._client("discord", "https://discord.com/api/v10")
        self.telegram, self.slack, self.discord = telegram, slack, discord
        self.adapters: dict[str, Any] = {"telegram": telegram, "slack": slack, "discord": discord}

    def _client(self, platform: str, base_url: str) -> httpx.AsyncClient:
        return _REAL_CLIENT(
            base_url=base_url, transport=httpx.MockTransport(self._handler(platform))
        )

    def _handler(self, platform: str) -> Any:
        def handle(request: httpx.Request) -> httpx.Response:
            body = _body(request)
            path = request.url.path
            self._counter += 1
            call = {
                "platform": platform,
                "method": request.method,
                "endpoint": self._endpoint(platform, path),
                "json": body,
            }
            self.http.calls.append(call)
            recipient = self._recipient(platform, call["endpoint"], body)
            if recipient in self.cannot_dm:
                if platform == "slack":
                    return httpx.Response(200, json={"ok": False, "error": "cannot_dm_bot_user"})
                return httpx.Response(403, json={"ok": False, "description": "Forbidden"})
            return self._answer(platform, call, body)

        return handle

    @staticmethod
    def _endpoint(platform: str, path: str) -> str:
        if platform == "telegram":
            return path.rsplit("/", 1)[-1]
        if platform == "slack":
            return path.rsplit("/", 1)[-1]
        if path.startswith("/api/v10"):
            path = path[len("/api/v10") :]
        parts = path.strip("/").split("/")
        if parts[0] == "users":
            return "open_dm"
        if parts[0] == "channels" and len(parts) >= 3:
            return "message_post" if len(parts) == 3 else "message_edit"
        return "/".join(parts)

    @staticmethod
    def _recipient(platform: str, endpoint: str, body: Any) -> str | None:
        if not isinstance(body, dict):
            return None
        if platform == "telegram" and endpoint == "sendMessage":
            return str(body.get("chat_id"))
        if platform == "slack" and endpoint == "chat.postMessage":
            return str(body.get("channel"))
        if platform == "discord" and endpoint == "open_dm":
            return str(body.get("recipient_id"))
        return None

    def _answer(self, platform: str, call: dict[str, Any], body: Any) -> httpx.Response:
        endpoint = call["endpoint"]
        if platform == "telegram":
            if endpoint == "sendMessage":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "result": {
                            "message_id": 500 + self._counter,
                            "chat": {"id": body["chat_id"]},
                        },
                    },
                )
            return httpx.Response(200, json={"ok": True, "result": True})
        if platform == "slack":
            if endpoint == "chat.postMessage":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "channel": f"D{body['channel']}",
                        "ts": f"1750000000.{self._counter:06d}",
                    },
                )
            return httpx.Response(200, json={"ok": True})
        if platform == "discord":
            if endpoint == "open_dm":
                return httpx.Response(200, json={"id": f"dm-{body['recipient_id']}"})
            if endpoint == "message_post":
                return httpx.Response(200, json={"id": f"msg-{self._counter}"})
            return httpx.Response(204 if endpoint.startswith("interactions") else 200, json={})
        return httpx.Response(200, json={})

    # ── Filing and pressing ──────────────────────────────────────────────────

    async def file(
        self, changes: list[dict[str, Any]] | None = None, summary: str = "Set up a research team"
    ) -> dict[str, Any]:
        view = await self.service.propose(
            summary=summary, changes=changes or TEAM_CHANGES, **PROPOSER
        )
        await self.approvals.drain()
        return view

    def tokens(self, platform: str, endpoint: str, index: int = 0) -> dict[str, str]:
        """``{"approve": token, "deny": token}`` read back from a card the adapter sent."""
        sent = self.http.of(platform, endpoint)[index]["json"]
        if platform == "telegram":
            row = sent["reply_markup"]["inline_keyboard"][0]
            return {"approve": row[0]["callback_data"], "deny": row[1]["callback_data"]}
        if platform == "slack":
            elements = next(b for b in sent["blocks"] if b["type"] == "actions")["elements"]
            return {"approve": elements[0]["value"], "deny": elements[1]["value"]}
        row = sent["components"][0]["components"]
        return {"approve": row[0]["custom_id"], "deny": row[1]["custom_id"]}

    async def press_telegram(
        self,
        token: str,
        *,
        user: str = TELEGRAM_APPROVER,
        chat_id: str | None = None,
        chat_type: str = "private",
    ) -> None:
        await self.telegram._handle_telegram_callback(
            {
                "id": "cb-1",
                "from": {"id": int(user)},
                "message": {
                    "message_id": 700,
                    "chat": {"id": int(chat_id or user), "type": chat_type},
                    "text": "card",
                },
                "data": token,
            }
        )
        await self.approvals.drain()

    async def press_slack(
        self, token: str, *, user: str = SLACK_APPROVER, channel: str | None = None
    ) -> None:
        await self.slack._handle_slack_interactive(
            {
                "user": {"id": user, "team_id": "T1"},
                "channel": {"id": channel or f"D{user}"},
                "team": {"id": "T1"},
                "response_url": "https://hooks.slack.test/actions/1",
                "actions": [{"action_id": "setup_approve", "value": token}],
            }
        )
        await self.approvals.drain()

    async def press_discord(
        self,
        token: str,
        *,
        user: str = DISCORD_APPROVER,
        guild_id: str | None = None,
        interaction_id: str = "int-1",
        channel_type: int | None = None,
    ) -> None:
        """A press; *channel_type* is 1 (a one-to-one DM) outside a guild, 3 is a group DM."""
        data: dict[str, Any] = {
            "id": interaction_id,
            "token": "itoken",
            "channel_id": f"dm-{user}" if guild_id is None else "guild-channel",
            "channel": {
                "id": f"dm-{user}" if guild_id is None else "guild-channel",
                "type": channel_type
                if channel_type is not None
                else (1 if guild_id is None else 0),
            },
            "data": {"custom_id": token},
        }
        if guild_id is None:
            data["user"] = {"id": user}
        else:
            data["guild_id"] = guild_id
            data["member"] = {"user": {"id": user}}
        await self.discord._handle_discord_component_interaction(data)
        await self.approvals.drain()

    def answers(self, platform: str) -> list[str]:
        """What the adapters told the presser (toast / ephemeral text), oldest first."""
        out: list[str] = []
        for call in self.http.calls:
            body = call["json"] or {}
            if platform == "telegram" and call["platform"] == "telegram":
                if call["endpoint"] == "answerCallbackQuery":
                    out.append(body["text"])
            elif platform == "slack" and call["platform"] == "slack_hook":
                out.append(body["text"])
            elif platform == "discord" and call["platform"] == "discord":
                if call["endpoint"].startswith("interactions"):
                    out.append(body["data"]["content"])
        return out
