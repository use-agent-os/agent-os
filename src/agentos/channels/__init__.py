"""agentos.channels — Channel adapter layer.

Adapters: Terminal, WebSocket, Slack, Discord, Telegram, Email.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agentos.channels.discord import DiscordChannel
    from agentos.channels.email import EmailChannel, EmailChannelConfig
    from agentos.channels.manager import ChannelManager
    from agentos.channels.slack import SlackChannel
    from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
    from agentos.channels.terminal import TerminalChannel
    from agentos.channels.types import (
        Attachment,
        Channel,
        ChannelHealth,
        ChannelMeta,
        IncomingMessage,
        ManagedChannel,
        OutgoingMessage,
    )
    from agentos.channels.websocket import WebSocketChannel

# Public name -> defining submodule, resolved on first access (PEP 562).
# `manager` imports the gateway's channel dispatch, which imports
# `channels.types` and `channels._util`; loading it from this package init
# made those gateway modules circular whenever they were imported first.
_LAZY_EXPORTS: dict[str, str] = {
    "DiscordChannel": "agentos.channels.discord",
    "EmailChannel": "agentos.channels.email",
    "EmailChannelConfig": "agentos.channels.email",
    "ChannelManager": "agentos.channels.manager",
    "SlackChannel": "agentos.channels.slack",
    "TelegramChannel": "agentos.channels.telegram",
    "TelegramChannelConfig": "agentos.channels.telegram",
    "TerminalChannel": "agentos.channels.terminal",
    "Attachment": "agentos.channels.types",
    "Channel": "agentos.channels.types",
    "ChannelHealth": "agentos.channels.types",
    "ChannelMeta": "agentos.channels.types",
    "IncomingMessage": "agentos.channels.types",
    "ManagedChannel": "agentos.channels.types",
    "OutgoingMessage": "agentos.channels.types",
    "WebSocketChannel": "agentos.channels.websocket",
}


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module_path), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    # Protocol + types
    "Channel",
    "ManagedChannel",
    "ChannelHealth",
    "ChannelMeta",
    "IncomingMessage",
    "OutgoingMessage",
    "Attachment",
    # Manager
    "ChannelManager",
    # Adapters
    "TerminalChannel",
    "WebSocketChannel",
    "SlackChannel",
    "DiscordChannel",
    "TelegramChannel",
    "TelegramChannelConfig",
    "EmailChannel",
    "EmailChannelConfig",
]
