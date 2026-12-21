"""EventBridge — emit session events to WebSocket subscribers without RpcContext.

Decouples channel dispatch event broadcasting from the RPC handler layer.
The gateway boot code creates an EventBridge and threads it through
ChannelManager → run_channel_dispatch.
"""

from __future__ import annotations

from typing import Any

import structlog

from agentos.gateway.contract.events import fan_out_allowed
from agentos.gateway.session_streams import get_session_streams
from agentos.gateway.websocket import deliverable_subscribers

log = structlog.get_logger(__name__)


class EventBridge:
    """Emit session events to WebSocket subscribers.

    Uses the same ``SubscriptionManager`` and ``ConnectionRegistry`` as
    the RPC path, but without requiring an ``RpcContext``.
    """

    def __init__(self, subscription_manager: Any, connection_registry: Any) -> None:
        self._subs = subscription_manager
        self._registry = connection_registry

    async def emit(
        self,
        session_key: str,
        event_name: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Broadcast an event to all WS connections subscribed to ``session_key``.

        Args:
            session_key: The session key to scope the broadcast.
            event_name: Event type (e.g. ``session.event.text_delta``,
                ``sessions.changed``).
            payload: Event payload dict.

        Replayable frames (``session.event.*``, ``task.*``,
        ``sessions.changed``) are recorded in the session's replay buffer
        first, so a client that subscribes late still receives them. The
        name is checked before anything else, subscribers or not.
        """
        if not fan_out_allowed(event_name):
            return
        if self._subs is None:
            return

        try:
            send_payload = get_session_streams().record_if_replayable(
                session_key, event_name, payload
            )

            # Asked at delivery: an agent's subscription gets only the events
            # of the sessions it may read (``SubscriptionManager.deliverable``).
            subscriber_ids = await deliverable_subscribers(self._subs, session_key, event_name)
            if not subscriber_ids:
                return

            for conn_id in subscriber_ids:
                conn = self._registry.get(conn_id)
                if conn is not None:
                    try:
                        await conn.send_event(event_name, send_payload)
                    except Exception:
                        log.debug(
                            "event_bridge.send_failed",
                            conn_id=conn_id,
                            event_name=event_name,
                        )
        except Exception as exc:
            log.debug(
                "event_bridge.emit_failed",
                event_name=event_name,
                error_type=type(exc).__name__,
                error=str(exc),
            )
