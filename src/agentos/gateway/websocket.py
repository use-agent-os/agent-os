"""WebSocket connection handler: handshake, frame parsing, event loop."""

from __future__ import annotations

import asyncio
import functools
import json
import time
import uuid
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

import structlog
from pydantic import ValidationError
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from agentos import __version__
from agentos.gateway.access import ConnectionSurface, resolve_client_ip
from agentos.gateway.auth import AccessContext
from agentos.gateway.auth_rate_limit import TOKEN_SCOPE, AuthGuard
from agentos.gateway.config import GatewayConfig
from agentos.gateway.contract.events import (
    UnregisteredEventError,
    check_event,
    event_names,
    fan_out_allowed,
)
from agentos.gateway.origin_policy import (
    OriginPolicy,
    build_origin_policy,
    origin_in_allowlist,  # noqa: F401 - re-exported for existing importers
    origin_key,
    request_is_forwarded,
)
from agentos.gateway.protocol import (
    CAPABILITIES,
    MAX_BUFFERED_BYTES,
    MAX_PREAUTH_PAYLOAD_BYTES,
    PREAUTH_TIMEOUT_MS,
    WS_CLOSE_MESSAGE_TOO_BIG,
    WS_CLOSE_POLICY_VIOLATION,
    WS_CLOSE_SERVICE_RESTART,
    ClientInfo,
    ConnectParams,
    ErrorCode,
    ErrorDetailCode,
    EventFrame,
    HelloOk,
    PolicyInfo,
    ReqFrame,
    ResFrame,
    ServerInfo,
    SnapshotInfo,
    make_error_res,
    make_event,
    negotiate_protocol,
    protocol_mismatch_details,
    validation_error_details,
)
from agentos.gateway.rpc import RpcContext, RpcDispatcher
from agentos.gateway.rpc.device_classes import DEVICE_VIAS
from agentos.gateway.ws_transport import TRANSPORT_PEER_EXTENSION, raise_message_limit
from agentos.session.keys import canonicalize_session_key

log = structlog.get_logger(__name__)


# Shared with the HTTP origin guard and CORS (``origin_policy``); re-exported
# under the names older call sites import.
_origin_key = origin_key


def is_allowed_ws_origin(
    origin: str | None,
    config: GatewayConfig,
    *,
    bind_is_loopback: bool | None = None,
    host_header: str | None = None,
    peer_ip: str | None = None,
    forwarded: bool = False,
    policy: OriginPolicy | None = None,
) -> bool:
    """Return True if a WebSocket handshake ``Origin`` may be accepted.

    The WS upgrade skips ``AuthMiddleware`` and a loopback peer may use
    no-auth Control admission, so a malicious page in the victim's browser
    could otherwise open a socket to the gateway and drive the Control RPC
    surface (Cross-Site WebSocket Hijacking; the CVE-2026-53869 class).
    Browsers always send ``Origin`` on WS handshakes and page JS cannot forge
    it, so it is the correct gate. The decision is ``origin_policy``'s, the
    same one the HTTP guard and CORS apply, on every bind: a missing Origin
    (CLI, node peers) passes, then the allowlist, private same-origin, and a
    loopback origin on a local socket. A malformed Origin fails closed.

    ``bind_is_loopback`` is the posture captured when the app was built:
    ``config.apply`` mutates ``config.host`` in place without rebinding the
    live socket, so reading it here would let a runtime host change alter the
    guard while the process still listens where it did (P2).
    """
    if not origin:
        return True
    if policy is None:
        policy = build_origin_policy(config, bind_is_loopback=bind_is_loopback)
    decision = policy.evaluate(
        origin, host_header=host_header, peer_ip=peer_ip, forwarded=forwarded
    )
    return decision.allowed


# ---------------------------------------------------------------------------
# Outbound writer queue primitives
# ---------------------------------------------------------------------------
#
# When the per-connection writer queue is enabled, every outbound frame
# (events, RPC responses, ticks) is enqueued from any producer task and
# drained sequentially by a dedicated writer task. WS-frame ``seq`` is
# minted by the writer at DEQUEUE time so that a depth-based lossy drop
# never consumes a seq number — the frontend at ``frontend/src/lib/ws-rpc.ts``
# closes the socket on any seq gap.
#
# ``_LOSSY_EVENTS`` is intentionally narrow: the lossy event MUST NOT be
# routed through ``SessionStreamRegistry.record()`` upstream, otherwise a
# silent drop here would create a ``stream_seq`` gap that the frontend
# would filter in its chat stream controller on reconnect. The
# only event that satisfies that constraint today is the
# liveness ``tick`` emitted from ``_tick_loop`` — its name is not prefixed
# ``session.event.`` so ``EventBridge.emit`` skips ``record()`` for it.
# Any future addition to this set MUST be verified against the same
# upstream invariant.
_LOSSY_EVENTS: frozenset[str] = frozenset({"tick"})

# Byte-based slow-consumer policy. Each queued frame is serialized at enqueue
# and its size counted; once more than ``MAX_BUFFERED_BYTES`` (the value
# ``hello-ok.policy.max_buffered_bytes`` advertises) wait for the writer, a
# frame in ``_DROPPABLE_EVENTS`` is dropped and its ``seq`` still consumed, so
# the client sees the gap and resynchronizes (reconnect + replay). Anything
# else closes the socket 1008 ``slow consumer``: losing a state-bearing frame
# silently is never an option. Like ``_LOSSY_EVENTS``, these are periodic
# refreshes that no session stream records.
_DROPPABLE_EVENTS: frozenset[str] = _LOSSY_EVENTS | frozenset({"health"})

# Sentinel pushed into the outbox by ``_stop_writer`` to wake a writer
# blocked in ``await self._outbox.get()`` and exit cleanly.
_SENTINEL_STOP: Any = object()


@dataclass(slots=True)
class _Flush:
    """Queued by :meth:`WsConnection.flush`; resolved once the writer reaches it."""

    done: asyncio.Future[None]


@dataclass(slots=True)
class _SeqSkip:
    """Queued in place of frames dropped under the byte budget.

    The writer consumes ``count`` seqs when it reaches it, so the gap shows
    exactly where the frames were dropped. Consecutive drops share one.
    """

    count: int = 1


# ``EventFrame.model_dump_json()`` ends with these fields, in this order. An
# event is serialized at enqueue with ``seq=0`` and the writer swaps in the
# real seq, so a frame is serialized exactly once.
_EVENT_SEQ_PLACEHOLDER_SUFFIX = ',"seq":0,"state_version":null}'


def _new_event(
    event: str,
    payload: Any,
    *,
    next_seq: Callable[[], int],
    meta: dict[str, Any] | None = None,
) -> EventFrame:
    """Every event frame a connection sends is built here, its name checked first.

    :func:`check_event` raises only under ``AGENTOS_RPC_CONTRACT=strict``; it
    runs before *next_seq*, so a refused frame takes no seq.
    """
    check_event(event)
    return make_event(event, payload, seq=next_seq(), meta=meta)


def _event_wire_template(event: str, payload: Any, meta: dict[str, Any] | None) -> str:
    return _new_event(event, payload, next_seq=lambda: 0, meta=meta).model_dump_json()


def _event_wire_with_seq(template: str, seq: int) -> str:
    if template.endswith(_EVENT_SEQ_PLACEHOLDER_SUFFIX):
        head = template[: -len(_EVENT_SEQ_PLACEHOLDER_SUFFIX)]
        return f'{head},"seq":{seq},"state_version":null}}'
    frame = json.loads(template)
    frame["seq"] = seq
    return json.dumps(frame, separators=(",", ":"), ensure_ascii=False)


@dataclass(slots=True)
class _OutboundFrame:
    """A frame queued for the writer task.

    ``seq`` is deliberately absent — it is minted by ``_writer_loop`` at
    dequeue time. ``kind`` is used by same-kind eviction; for events it is
    ``f"event:{event_name}"``, for RPC responses it is ``"res"``. ``wire`` is
    the serialized frame (an event's carries a placeholder seq) and ``size``
    its length, counted against the byte budget while the frame is queued.
    """

    kind: str
    classification: str  # "lossy" or "control"
    payload: Any
    event_name: str | None
    res_frame: ResFrame | None
    meta: dict[str, Any] | None = None
    raw_text: str | None = None
    wire: str | None = None
    size: int = 0


def _payload_field(payload: Any, key: str) -> Any:
    """Best-effort extraction of a field from a payload dict; tolerates non-dicts."""
    if isinstance(payload, dict):
        return payload.get(key)
    return None


@dataclass
class WsConnection:
    """Represents a connected WebSocket client."""

    conn_id: str
    ws: WebSocket
    access: AccessContext = field(
        default_factory=lambda: AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=False,
            credential_verified=False,
        )
    )
    connected_at: int = field(default_factory=lambda: int(time.time() * 1000))
    #: The nonce sent in this connection's ``connect.challenge``, kept for a
    #: signed-connect flow and echoed in ``hello-ok.auth``.
    challenge_nonce: str | None = None
    # Snapshot before hello-ok yields. A rotation may race registration.
    device_generation: str | None = field(default=None, init=False, repr=False)
    #: The ``client`` block the peer sent in ``connect`` (informational).
    client_info: ClientInfo | None = None
    node_declaration: dict[str, Any] | None = None
    _seq: int = field(default=0, init=False)
    # Seqs consumed by frames dropped under the byte budget; added to the next
    # minted seq so the client sees the gap.
    _seq_skips: int = field(default=0, init=False, repr=False)
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    # Writer-queue state.
    # ``_queue_enabled`` mirrors the kill-switch config at registration time;
    # once a connection starts in legacy mode it stays in legacy mode for life.
    _queue_enabled: bool = field(default=False, init=False, repr=False)
    _writer_queue_maxsize: int = field(default=512, init=False, repr=False)
    _max_buffered_bytes: int = field(default=MAX_BUFFERED_BYTES, init=False, repr=False)
    _buffered_bytes: int = field(default=0, init=False, repr=False)
    _outbox: asyncio.Queue[Any] | None = field(default=None, init=False, repr=False)
    _writer_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _closing: bool = field(default=False, init=False, repr=False)
    _background_tasks: set[asyncio.Task] = field(default_factory=set, init=False, repr=False)
    # Set by ``cut_off``: nothing more is sent, whatever the socket does.
    _cut_off: bool = field(default=False, init=False, repr=False)

    @property
    def authenticated(self) -> bool:
        return self.access.admitted

    def _sendable(self) -> bool:
        """Whether a frame may still go out on this connection.

        A connection a paired device proved is the device's only while the
        device stands. Asked before every frame, so a device that stopped
        standing (revoked, or its registry found tampered once the vault
        opened, by whichever path) is cut off before anything else reaches
        it: :func:`settle_devices` ends it and every other such connection.
        """
        if self._cut_off:
            return False
        access = self.access
        if access.device_id is not None or access.operator_via in DEVICE_VIAS:
            from agentos.gateway.devices import get_device_registry

            if get_device_registry().standing(access.device_id) is None:
                settle_devices()
        return not self._cut_off

    def cut_off(self, last: tuple[str, Any] | None = None) -> bool:
        """Send nothing more on this connection, after the event *last* if given.

        Synchronous, so a caller ends a connection without waiting on its
        peer; closing the socket comes after, in the background
        (:func:`settle_devices`). True when the closer must not send *last*:
        it was queued (the writer sends it), or the writer is live and it
        could not be queued (the socket closes without it, since a direct
        send would be a second sender beside the writer). False when there
        is no writer and the closer sends it.

        The connection is cut off first, so a *last* that cannot be queued
        (its name refused under strict, say) never leaves it open.
        """
        was_cut_off = self._cut_off
        self._cut_off = True
        _end_node_invokes(self)
        if was_cut_off or last is None:
            return False
        if not self._queue_enabled or self._outbox is None or self._closing:
            return False
        try:
            frame = self._event_frame(*last, None)
            if frame is not None:
                self._enqueue_frame(frame)
                return True
        except Exception:  # noqa: BLE001 - the cut-off stands whatever the last event does
            log.warning(
                "gateway.ws_cut_off_last_failed",
                conn_id=self.conn_id,
                event_name=last[0],
                exc_info=True,
            )
        log.warning("gateway.ws_cut_off_without_last", conn_id=self.conn_id, event_name=last[0])
        return True

    def post_event(self, event: str, payload: Any = None) -> bool:
        """:meth:`send_event` without awaiting, where it never has to.

        False only for a connection without a writer queue (the kill switch),
        which the caller has to ``send_event`` to.
        """
        if not self._queue_enabled:
            return False
        if self._sendable() and self._outbox is not None and not self._closing:
            frame = self._event_frame(event, payload, None)
            if frame is not None:
                self._enqueue_frame(frame)
        return True

    @property
    def buffered_bytes(self) -> int:
        """Approximate bytes queued for the writer and not yet sent."""
        return self._buffered_bytes

    def next_seq(self) -> int:
        self._seq += 1 + self._seq_skips
        self._seq_skips = 0
        return self._seq

    # ------------------------------------------------------------------
    # Public send entry points
    # ------------------------------------------------------------------

    async def send_event(
        self,
        event: str,
        payload: Any = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        # Atomic check + enqueue. The check and ``put_nowait`` are part of
        # one synchronous flow with no ``await`` between them, so
        # ``_force_close`` cannot flip ``_closing`` mid-flight (asyncio is
        # single-threaded; only awaits yield).
        if not self._sendable():
            return
        if self._queue_enabled and self._outbox is not None and not self._closing:
            frame = self._event_frame(event, payload, meta)
            if frame is not None:
                self._enqueue_frame(frame)
            return
        if self._queue_enabled:
            # The writer is being torn down (overflow or disconnect): the frame
            # has nowhere to go, and sending it directly would block this
            # producer on the very socket that stopped reading.
            return
        # Legacy direct-send path (pre-auth, kill-switch off).
        async with self._send_lock:
            if self.ws.client_state == WebSocketState.CONNECTED:
                wire_frame = _new_event(event, payload, next_seq=self.next_seq, meta=meta)
                await self.ws.send_text(wire_frame.model_dump_json())

    def _event_frame(
        self, event: str, payload: Any, meta: dict[str, Any] | None
    ) -> _OutboundFrame | None:
        try:
            wire = _event_wire_template(event, payload, meta)
        except UnregisteredEventError:
            raise
        except Exception:  # noqa: BLE001 - one bad payload must not kill the writer
            log.warning("gateway.ws_event_serialize_failed", conn_id=self.conn_id, event_name=event)
            return None
        return _OutboundFrame(
            kind=f"event:{event}",
            classification="lossy" if event in _LOSSY_EVENTS else "control",
            payload=payload,
            event_name=event,
            res_frame=None,
            meta=meta,
            wire=wire,
            size=len(wire),
        )

    async def send_res(self, frame: ResFrame) -> None:
        # RPC responses are always CONTROL: they carry state-bearing payloads
        # and a slow-client overflow must close the connection rather than
        # silently dropping the response.
        if not self._sendable():
            return
        if self._queue_enabled and self._outbox is not None and not self._closing:
            raw = frame.model_dump_json()
            outbound = _OutboundFrame(
                kind="res",
                classification="control",
                payload=None,
                event_name=None,
                res_frame=frame,
                raw_text=raw,
                size=len(raw),
            )
            self._enqueue_frame(outbound)
            return
        if self._queue_enabled:
            return  # writer torn down; see send_event
        async with self._send_lock:
            if self.ws.client_state == WebSocketState.CONNECTED:
                await self.ws.send_text(frame.model_dump_json())

    async def send_pong(self) -> None:
        raw = '{"type":"pong"}'
        if self._cut_off:
            return
        if self._queue_enabled and self._outbox is not None and not self._closing:
            outbound = _OutboundFrame(
                kind="pong",
                classification="control",
                payload=None,
                event_name=None,
                res_frame=None,
                raw_text=raw,
                size=len(raw),
            )
            self._enqueue_frame(outbound)
            return
        if self._queue_enabled:
            return  # writer torn down; see send_event
        async with self._send_lock:
            if self.ws.client_state == WebSocketState.CONNECTED:
                await self.ws.send_text(raw)

    async def close(self, code: int = WS_CLOSE_SERVICE_RESTART, reason: str = "") -> None:
        try:
            if reason:
                await self.ws.close(code=code, reason=reason)
            else:
                await self.ws.close(code=code)
        except Exception:
            pass

    async def flush(self, timeout: float = 1.0) -> None:
        """Wait (at most ``timeout``) until every frame queued so far is written.

        A no-op without a running writer. Used before a shutdown closes the
        socket, so the ``shutdown`` event already queued reaches the client.
        """
        if (
            not self._queue_enabled
            or self._outbox is None
            or self._writer_task is None
            or self._closing
        ):
            return
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        try:
            self._outbox.put_nowait(_Flush(done))
        except asyncio.QueueFull:
            return
        try:
            await asyncio.wait_for(asyncio.shield(done), timeout=timeout)
        except TimeoutError:
            log.debug("gateway.ws_flush_timeout", conn_id=self.conn_id)

    # ------------------------------------------------------------------
    # Writer task lifecycle
    # ------------------------------------------------------------------

    def _start_writer(
        self, *, maxsize: int, enabled: bool, max_buffered_bytes: int = MAX_BUFFERED_BYTES
    ) -> None:
        """Idempotently boot the per-connection writer task.

        Called from ``handle_ws_connection`` immediately after
        ``registry.register(conn)``. Pre-auth sends do NOT go through the
        queue because the writer task does not exist yet — see Step 4 of
        the plan and the comment block at the registration call site.
        """
        if self._writer_task is not None:
            return
        self._queue_enabled = bool(enabled)
        self._writer_queue_maxsize = int(maxsize)
        self._max_buffered_bytes = max(1, int(max_buffered_bytes))
        if not self._queue_enabled:
            return
        self._outbox = asyncio.Queue(maxsize=self._writer_queue_maxsize)
        self._writer_task = asyncio.create_task(
            self._writer_loop(), name=f"ws-writer-{self.conn_id}"
        )
        log.debug("gateway.ws_writer_started", conn_id=self.conn_id)

    async def _stop_writer(self) -> None:
        """Idempotent writer shutdown for the disconnect path.

        Unlike ``_force_close`` this does NOT call ``ws.close()`` — clean
        disconnects are already signaled by ``WebSocketDisconnect`` and the
        socket is already torn down by the time we hit the ``finally`` of
        ``handle_ws_connection``. Calling ws.close() here would race with
        starlette's own teardown.
        """
        self._closing = True
        task = self._writer_task
        if task is None:
            return
        self._writer_task = None
        # Best-effort wakeup for a writer blocked in ``outbox.get()``.
        if self._outbox is not None:
            try:
                self._outbox.put_nowait(_SENTINEL_STOP)
            except asyncio.QueueFull:
                pass
        if not task.done():
            task.cancel()
            # NOTE: ``gather(..., return_exceptions=True)`` deliberately
            # absorbs the writer's CancelledError as a result *value* so
            # it does not propagate into this teardown path. Do NOT
            # replace this with ``await task`` — that re-raises
            # CancelledError into ``_stop_writer`` and corrupts the
            # cleanup sequence.
            try:
                await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True),
                    timeout=2.0,
                )
            except TimeoutError:
                log.warning(
                    "gateway.ws_stop_writer_timeout",
                    conn_id=self.conn_id,
                )
        log.debug("gateway.ws_writer_stopped", conn_id=self.conn_id)

    async def _force_close(self, *, reason: str, code: int = 1011) -> None:
        """Forcefully tear down the connection due to writer backpressure.

        Idempotent. The ``_writer_task is None`` marker doubles as the
        "already-completed force_close" sentinel: the first invocation
        claims the task atomically, cancels it with a bounded timeout,
        then closes the socket. Concurrent invocations no-op.
        """
        self._closing = True
        task = self._writer_task
        if task is None:
            # Either there was never a writer (legacy mode) or another
            # force_close already ran. Either way: nothing to do.
            return
        # Atomically claim ownership so concurrent calls see _writer_task=None.
        self._writer_task = None
        if not task.done():
            task.cancel()
            # NOTE: ``gather(..., return_exceptions=True)`` deliberately
            # absorbs the writer's CancelledError as a result *value* so
            # it does not propagate into this teardown path. Do NOT
            # replace this with ``await task`` — that re-raises
            # CancelledError into ``_force_close`` and corrupts the close
            # sequence.
            try:
                await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True),
                    timeout=2.0,
                )
            except TimeoutError:
                log.warning(
                    "gateway.ws_writer_force_close_timeout",
                    conn_id=self.conn_id,
                    reason=reason,
                )
        try:
            await self.ws.close(code=code, reason=reason)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Writer loop and enqueue helper
    # ------------------------------------------------------------------

    async def _writer_loop(self) -> None:
        """Drain ``_outbox`` and serialize frames onto the wire.

        WS-frame ``seq`` is minted here, at dequeue. This guarantees a
        contiguous monotonic ``seq`` even when producers' lossy frames are
        evicted by ``_enqueue_frame`` — evictions never consume a seq. Only
        a byte-budget drop does, on purpose (see ``_DROPPABLE_EVENTS``).
        """
        assert self._outbox is not None
        try:
            while True:
                item = await self._outbox.get()
                if item is _SENTINEL_STOP or self._closing:
                    return
                if isinstance(item, _SeqSkip):
                    self._seq += item.count
                    continue
                if isinstance(item, _Flush):
                    if not item.done.done():
                        item.done.set_result(None)
                    continue
                if not isinstance(item, _OutboundFrame):
                    continue
                self._buffered_bytes = max(0, self._buffered_bytes - item.size)
                if self.ws.client_state != WebSocketState.CONNECTED:
                    return
                try:
                    if item.raw_text is not None:
                        await self.ws.send_text(item.raw_text)
                    elif item.event_name is not None:
                        if item.wire is not None:
                            text = _event_wire_with_seq(item.wire, self.next_seq())
                        else:
                            text = _new_event(
                                item.event_name,
                                item.payload,
                                next_seq=self.next_seq,
                                meta=item.meta,
                            ).model_dump_json()
                        await self.ws.send_text(text)
                    elif item.res_frame is not None:
                        await self.ws.send_text(item.res_frame.model_dump_json())
                except WebSocketDisconnect:
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.debug(
                        "gateway.ws_writer_send_failed",
                        conn_id=self.conn_id,
                        exc_info=True,
                    )
                    return
        except asyncio.CancelledError:
            raise

    def _over_byte_budget(self, frame: _OutboundFrame) -> bool:
        # A single frame larger than the budget still goes out when nothing
        # else is waiting; the budget bounds a backlog, not one response.
        return (
            self._buffered_bytes > 0
            and self._buffered_bytes + frame.size > self._max_buffered_bytes
        )

    def _enqueue_frame(self, frame: _OutboundFrame) -> None:
        """Synchronous enqueue with classification-aware overflow.

        Caller has already verified ``_queue_enabled`` and ``not _closing``
        and that ``_outbox is not None``. This method MUST NOT ``await`` —
        a yield point here would let ``_force_close`` flip ``_closing``
        between the guard check in ``send_event`` and the enqueue mutation.
        """
        if self._outbox is None:
            return
        if self._over_byte_budget(frame):
            if frame.event_name is not None and frame.event_name in _DROPPABLE_EVENTS:
                # Consume the seq this frame would have taken: the client
                # sees a gap and resynchronizes instead of silently missing
                # a refresh.
                self._record_seq_skip()
                log.warning(
                    "gateway.ws_writer_drop",
                    conn_id=self.conn_id,
                    event_name=frame.event_name,
                    session_key=_payload_field(frame.payload, "session_key"),
                    stream_seq=_payload_field(frame.payload, "stream_seq"),
                    queue_depth=self._outbox.qsize(),
                    buffered_bytes=self._buffered_bytes,
                    eviction=False,
                    seq_consumed=True,
                )
                return
            self._schedule_slow_consumer_close(frame)
            return
        try:
            self._outbox.put_nowait(frame)
            self._buffered_bytes += frame.size
            return
        except asyncio.QueueFull:
            pass

        if frame.classification == "lossy":
            evicted = self._evict_oldest_same_kind(frame.kind)
            if evicted:
                try:
                    self._outbox.put_nowait(frame)
                    self._buffered_bytes += frame.size
                    log.warning(
                        "gateway.ws_writer_drop",
                        conn_id=self.conn_id,
                        event_name=frame.event_name,
                        session_key=_payload_field(frame.payload, "session_key"),
                        stream_seq=_payload_field(frame.payload, "stream_seq"),
                        queue_depth=self._outbox.qsize(),
                        eviction=True,
                    )
                    return
                except asyncio.QueueFull:
                    pass
            # No same-kind candidate or impossibly rare race: drop the new
            # incoming frame to keep the close path moving.
            log.warning(
                "gateway.ws_writer_drop",
                conn_id=self.conn_id,
                event_name=frame.event_name,
                session_key=_payload_field(frame.payload, "session_key"),
                stream_seq=_payload_field(frame.payload, "stream_seq"),
                queue_depth=self._outbox.qsize(),
                eviction=False,
            )
            return

        # CONTROL overflow: cannot drop, cannot block. Schedule force-close.
        # Same-kind eviction policy note: under R-B the lossy set is {tick},
        # which has no session_key, so eviction is keyed on event_name only.
        # If the lossy set is later expanded to session-bearing events, the
        # eviction key MUST become (event_name, session_key) to prevent one
        # session's overflow from evicting another session's queued frame.
        # Keep this invariant if more lossy event kinds are added later.
        self._closing = True
        log.error(
            "gateway.ws_writer_overflow_close",
            conn_id=self.conn_id,
            event_name=frame.event_name,
            session_key=_payload_field(frame.payload, "session_key"),
            stream_seq=_payload_field(frame.payload, "stream_seq"),
            queue_depth=self._outbox.qsize(),
        )
        task = asyncio.create_task(
            self._force_close(reason="writer_backpressure", code=1011),
            name=f"ws-force-close-{self.conn_id}",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _record_seq_skip(self) -> None:
        """Mark one dropped frame's seq at its place in the stream."""
        assert self._outbox is not None
        backing = self._outbox._queue  # type: ignore[attr-defined]
        if backing and isinstance(backing[-1], _SeqSkip):
            backing[-1].count += 1
            return
        try:
            self._outbox.put_nowait(_SeqSkip())
        except asyncio.QueueFull:
            # No room for a marker: charge it to the next frame minted.
            self._seq_skips += 1

    def _schedule_slow_consumer_close(self, frame: _OutboundFrame) -> None:
        """Non-droppable frame over the byte budget: close 1008 ``slow consumer``."""
        self._closing = True
        log.error(
            "gateway.ws_slow_consumer_close",
            conn_id=self.conn_id,
            event_name=frame.event_name,
            kind=frame.kind,
            frame_bytes=frame.size,
            buffered_bytes=self._buffered_bytes,
            max_buffered_bytes=self._max_buffered_bytes,
        )
        task = asyncio.create_task(
            self._force_close(reason="slow consumer", code=WS_CLOSE_POLICY_VIOLATION),
            name=f"ws-slow-consumer-close-{self.conn_id}",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _evict_oldest_same_kind(self, kind: str) -> bool:
        """Evict the oldest queued frame whose ``kind`` matches.

        Manipulates ``asyncio.Queue._queue`` directly. Safe under asyncio
        because this method is fully synchronous (no await points), and the
        deque is the documented backing store. ``qsize()`` reflects
        ``len(_queue)`` so deletion alone is sufficient bookkeeping for
        our use (we do not use ``join()``/``task_done()``).
        """
        if self._outbox is None:
            return False
        backing = self._outbox._queue  # type: ignore[attr-defined]
        for index, queued in enumerate(backing):
            if isinstance(queued, _OutboundFrame) and queued.kind == kind:
                del backing[index]
                self._buffered_bytes = max(0, self._buffered_bytes - queued.size)
                return True
        return False


class ConnectionRegistry:
    """Tracks all active WebSocket connections."""

    def __init__(self) -> None:
        self._connections: dict[str, WsConnection] = {}

    def register(self, conn: WsConnection) -> None:
        self._connections[conn.conn_id] = conn

    def unregister(self, conn_id: str) -> None:
        self._connections.pop(conn_id, None)

    def get(self, conn_id: str) -> WsConnection | None:
        return self._connections.get(conn_id)

    def all(self) -> list[WsConnection]:
        return list(self._connections.values())

    async def broadcast(self, event: str, payload: Any = None) -> None:
        if not fan_out_allowed(event):
            return
        for conn in self.all():
            # A connection waiting to be paired is sent nothing.
            surface = getattr(getattr(conn, "access", None), "surface", None)
            if conn.authenticated and surface != ConnectionSurface.ENROLL:
                try:
                    await conn.send_event(event, payload)
                except Exception:
                    pass

    async def broadcast_control(self, event: str, payload: Any = None) -> None:
        """Send to admitted Control connections, except an agent's own shell.

        Channel and node connections never see these frames, nor a connection
        that presented an agent token (the CLI an agent turn spawned). The
        web console on the gateway's own host presents no operator secret, so
        it counts as *unbound* under the agent surface's fail-safe rules; it
        still gets them, as it can read the same list from
        ``GET /api/approvals``. A connection recognized as an agent's in
        another way (its process, an exec window) gets the frames about one
        session (``approval.*``, diff notes) only for its own
        (``session_read_access.frame_visible_to``).
        """
        if not fan_out_allowed(event):
            return
        from agentos.gateway.session_read_access import frame_visible_to

        for conn in self.control_audience():
            # An approval or diff-notes frame about another session does not
            # go to an agent's connection (``session_read_access``).
            if not frame_visible_to(getattr(conn.access, "agent", None), event, payload):
                continue
            try:
                await conn.send_event(event, payload)
            except Exception:
                log.debug("ws.broadcast_control_failed", conn_id=conn.conn_id, event_name=event)

    def control_audience(self) -> list[WsConnection]:
        """Who :meth:`broadcast_control` sends to."""
        audience = []
        for conn in self.all():
            access = conn.access
            if not access.admitted or access.surface != ConnectionSurface.CONTROL:
                continue
            if access.agent is not None and access.agent.via == "token":
                continue
            audience.append(conn)
        return audience


#: Whether a subscription may be delivered one session's events (by its key).
SubscriptionScope = Callable[[str], Awaitable[bool]]


async def deliverable_subscribers(sub_mgr: Any, session_key: str, event_name: str) -> set[str]:
    """``sub_mgr.deliverable``, for a manager without it (a test double): the old fan-out."""
    deliverable = getattr(sub_mgr, "deliverable", None)
    if callable(deliverable):
        return set(await deliverable(session_key, event_name))
    conn_ids = set(sub_mgr.get_message_subscribers(session_key))
    if event_name.startswith("sessions."):
        conn_ids |= set(sub_mgr.get_session_subscribers())
    return conn_ids


#: Every live subscription manager (the gateway has one; tests make more).
_SUBSCRIPTION_MANAGERS: weakref.WeakSet[SubscriptionManager] = weakref.WeakSet()


def drop_session_subscriptions(conn_id: str, session_key: str) -> None:
    """Drop *conn_id*'s message subscription to *session_key* in every manager.

    For a connection whose agent token was revoked with that session
    (``agent_surface.revoke_session_tokens``).
    """
    for manager in list(_SUBSCRIPTION_MANAGERS):
        manager.unsubscribe_messages(conn_id, session_key)


class SubscriptionManager:
    """Track which connections are subscribed to session-level and message-level events."""

    def __init__(self) -> None:
        _SUBSCRIPTION_MANAGERS.add(self)
        self._session_subs: set[str] = set()  # conn_ids subscribed to session lifecycle
        # conn_ids subscribed to the lifecycle of the sessions their scope admits
        self._scoped_session_subs: set[str] = set()
        self._message_subs: dict[str, set[str]] = {}  # session_key -> {conn_id}
        self._topic_subs: dict[str, set[str]] = {}  # topic -> {conn_id}
        # conn_id -> which sessions' events it may be delivered
        # (``session_read_access.subscription_scope``); absent: any.
        self._scopes: dict[str, SubscriptionScope] = {}

    # -- session-level (sessions.subscribe / sessions.unsubscribe) --

    def subscribe_sessions(self, conn_id: str, scope: SubscriptionScope | None = None) -> None:
        """Subscribe to every session's lifecycle, or with *scope* to the sessions it admits."""
        if scope is None:
            self._scoped_session_subs.discard(conn_id)
            self._session_subs.add(conn_id)
            return
        self._scopes[conn_id] = scope
        self._session_subs.discard(conn_id)
        self._scoped_session_subs.add(conn_id)

    def unsubscribe_sessions(self, conn_id: str) -> None:
        self._session_subs.discard(conn_id)
        self._scoped_session_subs.discard(conn_id)

    def get_session_subscribers(self) -> set[str]:
        """Connections subscribed to every session's lifecycle (not the scoped ones)."""
        return set(self._session_subs)

    def get_scoped_session_subscribers(self) -> set[str]:
        """Connections subscribed to the lifecycle of the sessions their scope admits."""
        return set(self._scoped_session_subs)

    # -- message-level (sessions.messages.subscribe / unsubscribe) --

    def subscribe_messages(
        self, conn_id: str, session_key: str, scope: SubscriptionScope | None = None
    ) -> None:
        if scope is not None:
            self._scopes[conn_id] = scope
        self._message_subs.setdefault(session_key, set()).add(conn_id)

    def unsubscribe_messages(self, conn_id: str, session_key: str) -> None:
        if session_key in self._message_subs:
            self._message_subs[session_key].discard(conn_id)
            if not self._message_subs[session_key]:
                del self._message_subs[session_key]

    def get_message_subscribers(self, session_key: str) -> set[str]:
        return set(self._message_subs.get(session_key, set()))

    async def deliverable(self, session_key: str, event_name: str) -> set[str]:
        """Who is sent *event_name* for *session_key*.

        Its message subscribers, plus, for a ``sessions.*`` lifecycle event,
        the lifecycle subscribers. A connection with a scope (an agent's) is
        sent only the events of a session its scope admits, asked here, at
        delivery, as well as when it subscribed.
        """
        conn_ids = self.get_message_subscribers(session_key)
        if event_name.startswith("sessions."):
            conn_ids |= self._session_subs | self._scoped_session_subs
        if not self._scopes:
            return conn_ids
        allowed: set[str] = set()
        for conn_id in conn_ids:
            scope = self._scopes.get(conn_id)
            if scope is None or await scope(session_key):
                allowed.add(conn_id)
        return allowed

    # -- topic-level (cron.subscribe / cron.unsubscribe) --

    def subscribe_topic(self, conn_id: str, topic: str) -> None:
        self._topic_subs.setdefault(topic, set()).add(conn_id)

    def unsubscribe_topic(self, conn_id: str, topic: str) -> None:
        if topic in self._topic_subs:
            self._topic_subs[topic].discard(conn_id)
            if not self._topic_subs[topic]:
                del self._topic_subs[topic]

    def get_topic_subscribers(self, topic: str) -> set[str]:
        return set(self._topic_subs.get(topic, set()))

    def remove_connection(self, conn_id: str) -> None:
        """Clean up all subscriptions for a disconnected connection."""
        self._session_subs.discard(conn_id)
        self._scoped_session_subs.discard(conn_id)
        self._scopes.pop(conn_id, None)
        empty_keys: list[str] = []
        for key, subs in self._message_subs.items():
            subs.discard(conn_id)
            if not subs:
                empty_keys.append(key)
        for key in empty_keys:
            del self._message_subs[key]
        empty_topics = []
        for topic, subs in self._topic_subs.items():
            subs.discard(conn_id)
            if not subs:
                empty_topics.append(topic)
        for topic in empty_topics:
            del self._topic_subs[topic]


# Module-level registry shared across connections
_registry = ConnectionRegistry()


def get_registry() -> ConnectionRegistry:
    return _registry


def _utf8_size_exceeds(text: str, limit: int) -> bool:
    """Whether ``text`` encodes to more than ``limit`` UTF-8 bytes (cheap first)."""
    if len(text) > limit:
        return True
    if len(text) * 4 <= limit:
        return False
    return len(text.encode("utf-8", "surrogatepass")) > limit


def _malformed(req_id: str, message: str, details: dict[str, Any]) -> ResFrame:
    return make_error_res(req_id, ErrorCode.INVALID_REQUEST, message, details=details)


async def handle_ws_connection(
    ws: WebSocket,
    config: GatewayConfig,
    dispatcher: RpcDispatcher,
    session_manager: Any = None,
    provider_selector: Any = None,
    tool_registry: Any = None,
    subscription_manager: Any = None,
    channel_manager: Any = None,
    usage_tracker: Any = None,
    skill_loader: Any = None,
    cron_scheduler: Any = None,
    turn_runner: Any = None,
    task_runtime: Any = None,
    heartbeat_service: Any = None,
    heartbeat_loop: Any = None,
    agent_registry: Any = None,
    diagnostics_state: Any = None,
    memory_managers: dict[str, Any] | None = None,
    memory_stores: dict[str, Any] | None = None,
    memory_retrievers: dict[str, Any] | None = None,
    bind_is_loopback: bool | None = None,
    auth_guard: AuthGuard | None = None,
    origin_policy: OriginPolicy | None = None,
) -> None:
    """Main WebSocket connection handler."""
    conn_id = str(uuid.uuid4())
    conn = WsConnection(conn_id=conn_id, ws=ws)
    registry = get_registry()

    # CSWSH / DNS-rebinding guard (every bind): reject a browser handshake the
    # origin policy refuses, before accept(). A cross-site page cannot forge
    # Origin, so this stops it from opening a socket to the gateway and
    # inheriting Control admission. Starlette Headers.get is case-insensitive.
    # bind_is_loopback / origin_policy are captured at app-build time (P2).
    origin = ws.headers.get("origin")
    peer_ip = ws.client.host if ws.client is not None else None
    if not is_allowed_ws_origin(
        origin,
        config,
        bind_is_loopback=bind_is_loopback,
        host_header=ws.headers.get("host"),
        peer_ip=peer_ip,
        forwarded=request_is_forwarded(ws.headers),
        policy=origin_policy,
    ):
        log.warning("ws.origin_rejected", conn_id=conn_id, origin=origin)
        await ws.close(code=WS_CLOSE_POLICY_VIOLATION)
        return

    client_ip = resolve_client_ip(
        peer_ip, ws.headers.get("x-forwarded-for"), config.auth.trusted_proxy
    )
    # Pre-auth budget: a peer may hold only so many sockets that have not
    # finished the handshake. Refused before accept(): no timer, no buffer.
    preauth = auth_guard.preauth if auth_guard is not None else None
    if preauth is not None and not preauth.try_acquire(client_ip):
        log.warning(
            "ws.preauth_budget_exceeded",
            conn_id=conn_id,
            client_ip=client_ip,
            limit=preauth.limit,
        )
        # Refused before accept(): the upgrade never completes, so the client
        # sees an HTTP 403 response rather than a WebSocket close code.
        await ws.close(code=1013)
        return
    try:
        hello = await _handshake(
            conn,
            config,
            dispatcher,
            peer_ip=peer_ip,
            transport_peer=_transport_peer_ip(ws),
            transport_addr=_transport_peer(ws),
            server_addr=_server_addr(ws),
            client_ip=client_ip,
            origin=origin,
            auth_guard=auth_guard,
        )
    finally:
        if preauth is not None:
            preauth.release(client_ip)
    if hello is None:
        return
    # Frames before hello-ok were held to MAX_PREAUTH_PAYLOAD_BYTES at the
    # transport (ws_transport.GatewayWebSocketProtocol); from here on the
    # advertised max_payload applies.
    raise_message_limit(getattr(ws, "scope", None), hello.policy.max_payload)

    registry.register(conn)
    # Boundary: pre-auth direct-send ends here. After registry.register(conn),
    # conn._writer_task owns all post-auth sends. send_event/send_res route
    # through conn._outbox; WS-frame seq is minted at dequeue inside the
    # writer loop (NOT at enqueue), so dropped lossy frames never consume a
    # seq number.
    # Kill switch (config.ws_writer_queue_enabled) is read here at registration
    # time only — affects new connections only; existing connections retain
    # their startup-time behavior.
    conn._start_writer(
        maxsize=config.ws_writer_queue_maxsize,
        enabled=config.ws_writer_queue_enabled,
        max_buffered_bytes=hello.policy.max_buffered_bytes,
    )
    # Acted on here, with this connection registered and nothing awaited since:
    # a device that stopped standing while hello-ok was on its way does not
    # keep the connection it proved, and an integrity alert raised now
    # reaches this connection too. So does one raised before it connected,
    # while the registry is still tampered: the first notice may have had no
    # console to go to.
    from agentos.gateway.devices import devices_required

    if devices_required(config):
        settle_devices(conn)
    client = conn.client_info
    log.info(
        "ws.authenticated",
        conn_id=conn_id,
        surface=conn.access.surface.value,
        client_id=client.id if client else None,
        client_version=client.version if client else None,
        client_mode=client.mode if client else None,
    )

    # Step 7: Main message loop
    tick_task = asyncio.create_task(_tick_loop(conn, hello.policy.tick_interval_ms))
    try:
        await _message_loop(
            conn,
            config,
            dispatcher,
            session_manager,
            provider_selector,
            tool_registry,
            subscription_manager,
            channel_manager,
            usage_tracker,
            skill_loader,
            cron_scheduler,
            turn_runner,
            task_runtime,
            heartbeat_service,
            heartbeat_loop,
            agent_registry,
            diagnostics_state,
            memory_managers,
            memory_stores,
            memory_retrievers,
        )
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.error("ws.error", conn_id=conn_id, error=str(exc))
    finally:
        # Download tickets are bound to this socket and die with it. Revoked
        # before the first await below so a cancelled handler cannot skip it.
        _revoke_download_grants(conn_id)
        _end_node_invokes(conn)
        # Stop the writer FIRST, before tick_task.cancel() and before
        # registry.unregister. Otherwise an EventBridge.emit on another
        # coroutine could still hold a reference to this connection while
        # the writer task is mid-cancel, producing a "zombie writer"
        # scenario.
        await conn._stop_writer()
        tick_task.cancel()
        try:
            await tick_task
        except asyncio.CancelledError:
            pass
        registry.unregister(conn_id)
        if subscription_manager is not None:
            subscription_manager.remove_connection(conn_id)
        log.info("ws.disconnected", conn_id=conn_id)


async def _refuse_while_starting(conn: WsConnection, req_id: str) -> bool:
    """Supervisor contract: answer ``connect`` during boot with a retry hint.

    While the boot sidecars (channel start) are still running, a connect is
    answered with a retryable ``UNAVAILABLE`` (``details.code`` =
    ``STARTUP_SIDECARS``, ``retry_after_ms``) and closed ``1013`` instead of
    being served by a half-started gateway (gateway/readiness.py).
    """
    from agentos.gateway.readiness import (
        WS_CLOSE_REASON_STARTING,
        WS_CLOSE_TRY_AGAIN_LATER,
        readiness_from_scope,
    )

    readiness = readiness_from_scope(getattr(conn.ws, "scope", None))
    if readiness is None or readiness.accepting_connections():
        return False
    retry_after_ms = readiness.retry_after_ms()
    try:
        await conn.send_res(
            make_error_res(
                req_id,
                ErrorCode.UNAVAILABLE,
                "Gateway is starting; retry shortly",
                retryable=True,
                details={
                    "code": ErrorDetailCode.STARTUP_SIDECARS.value,
                    "retry_after_ms": retry_after_ms,
                    "pending": readiness.pending_sidecars(),
                },
                retry_after_ms=retry_after_ms,
            )
        )
        await conn.ws.close(code=WS_CLOSE_TRY_AGAIN_LATER, reason=WS_CLOSE_REASON_STARTING)
    except Exception:  # noqa: BLE001 - the client may already be gone
        pass
    return True


def _revoke_download_grants(conn_id: str) -> None:
    from agentos.gateway.download_grants import get_download_grants

    get_download_grants().revoke_connection(conn_id)


def _end_node_invokes(conn: WsConnection) -> None:
    """A node's connection is over: what it was asked to run gets no answer."""
    if conn.node_declaration is None:
        return
    from agentos.gateway.node_invoke import get_node_invokes

    get_node_invokes().fail_connection(conn.conn_id)


def _transport_peer(ws: WebSocket) -> tuple[str, int] | None:
    """The ``(host, port)`` the socket itself saw, never an ``X-Forwarded-For`` claim.

    :class:`~agentos.gateway.ws_transport.GatewayWebSocketProtocol` records it
    before uvicorn's proxy-header middleware can rewrite ``ws.client`` (which
    it does for any loopback peer). Without that record, ``ws.client`` is only
    trusted when no forwarding header could have rewritten it; otherwise the
    answer is ``None``, which never earns the operator.
    """
    scope = getattr(ws, "scope", None)
    extensions = scope.get("extensions") if isinstance(scope, dict) else None
    if isinstance(extensions, dict) and TRANSPORT_PEER_EXTENSION in extensions:
        peer = extensions[TRANSPORT_PEER_EXTENSION]
        if isinstance(peer, (tuple, list)) and len(peer) >= 2:
            try:
                return str(peer[0]), int(peer[1])
            except (TypeError, ValueError):
                return None
        return None
    if request_is_forwarded(ws.headers) or ws.client is None:
        return None
    return ws.client.host, ws.client.port


def _transport_peer_ip(ws: WebSocket) -> str | None:
    peer = _transport_peer(ws)
    return peer[0] if peer is not None else None


def _server_addr(ws: WebSocket) -> tuple[str, int] | None:
    scope = getattr(ws, "scope", None)
    server = scope.get("server") if isinstance(scope, dict) else None
    if isinstance(server, (tuple, list)) and len(server) >= 2:
        try:
            return str(server[0]), int(server[1])
        except (TypeError, ValueError):
            return None
    return None


async def _handshake(
    conn: WsConnection,
    config: GatewayConfig,
    dispatcher: RpcDispatcher,
    *,
    peer_ip: str | None,
    client_ip: str,
    origin: str | None,
    auth_guard: AuthGuard | None,
    transport_peer: str | None = None,
    transport_addr: tuple[str, int] | None = None,
    server_addr: tuple[str, int] | None = None,
) -> HelloOk | None:
    """``connect.challenge`` → ``connect`` → ``hello-ok``; ``None`` when refused.

    Every frame before ``hello-ok`` is capped at ``MAX_PREAUTH_PAYLOAD_BYTES``
    and validated against ``ReqFrame`` / ``ConnectParams``; a refusal sends
    one typed error response and closes the socket.
    """
    ws = conn.ws
    await ws.accept()
    log.info("ws.connected", conn_id=conn.conn_id, remote=str(ws.client))

    # Step 1: Send connect.challenge. The nonce stays on the connection (a
    # signed connect answers it) and comes back in hello-ok.auth so a client
    # can check it answered this challenge; ts is the server clock (ms).
    nonce = str(uuid.uuid4())
    conn.challenge_nonce = nonce
    from agentos.gateway.devices import (
        devices_required,
        get_device_registry,
        is_local_request,
        presented_device_cookie,
        session_digest,
    )

    # With paired devices required, the challenge names this gateway: a device
    # signs the gateway's id with the nonce, so its answer is of no use elsewhere.
    need_device = devices_required(config)
    devices = get_device_registry()
    challenge: dict[str, Any] = {"nonce": nonce, "ts": int(time.time() * 1000)}
    if need_device:
        challenge["gatewayId"] = devices.gateway_id()
    try:
        await conn.send_event("connect.challenge", challenge)
    except WebSocketDisconnect:
        return None

    # Step 2: Pre-auth timeout — client must send connect request
    try:
        preauth_timeout = PREAUTH_TIMEOUT_MS / 1000
        raw = await asyncio.wait_for(ws.receive_text(), timeout=preauth_timeout)
    except TimeoutError:
        log.warning("ws.preauth_timeout", conn_id=conn.conn_id)
        await conn.close()
        return None
    except WebSocketDisconnect:
        return None
    except KeyError:
        # A binary frame: the protocol is JSON text only.
        await conn.send_res(
            _malformed(
                "handshake",
                "The connect frame must be a JSON text frame",
                {"code": ErrorDetailCode.INVALID_FRAME.value},
            )
        )
        await conn.close(code=1003)
        return None

    # Step 3: Size gate, then parse and validate the connect request. The
    # transport already refuses larger frames before reading them when the
    # gateway runs under ws_transport.GatewayWebSocketProtocol; this check
    # covers any other ASGI server.
    if _utf8_size_exceeds(raw, MAX_PREAUTH_PAYLOAD_BYTES):
        log.warning("ws.preauth_frame_too_large", conn_id=conn.conn_id, chars=len(raw))
        await conn.send_res(
            _malformed(
                "handshake",
                "Frame exceeds the pre-authentication size limit",
                {
                    "code": ErrorDetailCode.PAYLOAD_TOO_LARGE.value,
                    "limit_bytes": MAX_PREAUTH_PAYLOAD_BYTES,
                },
            )
        )
        await conn.close(code=WS_CLOSE_MESSAGE_TOO_BIG)
        return None

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        await conn.send_res(
            _malformed(
                "handshake",
                "Invalid JSON in connect frame",
                {"code": ErrorDetailCode.INVALID_FRAME.value},
            )
        )
        await conn.close(code=1002)
        return None

    raw_id = data.get("id") if isinstance(data, dict) else None
    fallback_id = raw_id if isinstance(raw_id, str) else "handshake"
    if not isinstance(data, dict) or data.get("type") != "req" or data.get("method") != "connect":
        await conn.send_res(
            _malformed(
                fallback_id,
                "First message must be connect request",
                {"code": ErrorDetailCode.INVALID_FRAME.value},
            )
        )
        await conn.close(code=1002)
        return None

    try:
        frame = ReqFrame.model_validate(data)
    except ValidationError as exc:
        await conn.send_res(
            _malformed(
                fallback_id,
                "Malformed connect request",
                validation_error_details(ErrorDetailCode.INVALID_FRAME, exc),
            )
        )
        await conn.close(code=1002)
        return None
    req_id = frame.id

    # Supervisor contract: a gateway still booting tells the client to retry.
    if await _refuse_while_starting(conn, req_id):
        return None

    try:
        params = ConnectParams.model_validate(frame.params if frame.params is not None else {})
    except ValidationError as exc:
        await conn.send_res(
            _malformed(
                req_id,
                "Malformed connect params",
                validation_error_details(ErrorDetailCode.INVALID_CONNECT_PARAMS, exc),
            )
        )
        await conn.close(code=1002)
        return None
    conn.client_info = params.client

    # Step 4: Resolve binary admission and the fixed protocol surface. A
    # presented gateway token counts against the failed-auth budget; a
    # missing one never does.
    from agentos.gateway.auth import resolve_auth, token_matches
    from agentos.gateway.devices import get_pairing_codes

    auth_params = params.auth or {}
    limiter = auth_guard.limiter if auth_guard is not None else None
    presented = config.auth.mode == "token" and bool(auth_params.get("token"))
    if limiter is not None and presented:
        decision = limiter.check(client_ip, TOKEN_SCOPE, origin=origin)
        if not decision.allowed:
            log.warning(
                "auth.rate_limited",
                conn_id=conn.conn_id,
                client_ip=client_ip,
                origin=origin,
                retry_after_ms=decision.retry_after_ms,
            )
            await conn.send_res(
                make_error_res(
                    req_id,
                    ErrorCode.UNAUTHORIZED,
                    "Too many failed authentication attempts; retry later",
                    retryable=True,
                    details={
                        "code": ErrorDetailCode.AUTH_RATE_LIMITED.value,
                        "retry_after_ms": decision.retry_after_ms,
                    },
                    retry_after_ms=decision.retry_after_ms,
                )
            )
            await conn.close(code=WS_CLOSE_POLICY_VIOLATION)
            return None

    bearer = auth_params.get("token") or ""
    scoped = None
    passkey = None
    pairing = False
    if (
        need_device
        and presented
        and config.auth.token
        and params.client_kind == "control"
        and not token_matches(bearer, config.auth.token)
    ):
        if bearer.startswith("dt1_"):
            proof = auth_params.get("device")
            candidate = devices.get(proof.get("deviceId")) if isinstance(proof, dict) else None
            if candidate is not None and token_matches(
                bearer, candidate.token(config.auth.token, devices.gateway_id())
            ):
                scoped = devices.verify_connect(
                    proof,
                    nonce,
                    token=bearer,
                    client_id=(params.client.id or "") if params.client else "",
                    platform=(params.client.platform or "") if params.client else "",
                )
        elif bearer.startswith("pk1_"):
            passkey = devices.passkey_token(bearer, config.auth.token)
            if passkey:
                cookie_device = devices.resolve_session(presented_device_cookie(ws.headers, config))
                pairing = not cookie_device or cookie_device[0] is not passkey
        elif bearer.startswith("pair:") and not is_local_request(transport_peer, ws.headers):
            pairing = get_pairing_codes().admits_enrollment(bearer[5:])
    access = (
        AccessContext(
            surface=ConnectionSurface.ENROLL, admitted=True, credential_verified=False, local=False
        )
        if pairing
        else resolve_auth(
            config,
            auth_params=auth_params,
            signed_device_token=bearer if scoped or passkey else None,
            client_kind=params.client_kind,
            peer_ip=peer_ip,
            transport=(transport_peer, server_addr[0] if server_addr is not None else None),
        )
    )
    if access is None:
        if limiter is not None and presented:
            decision = limiter.record_failure(client_ip, TOKEN_SCOPE, origin=origin)
            if decision.delay_s > 0:
                await asyncio.sleep(decision.delay_s)
        await conn.send_res(make_error_res(req_id, ErrorCode.UNAUTHORIZED, "Authentication failed"))
        await conn.close(code=WS_CLOSE_POLICY_VIOLATION)
        return None
    if limiter is not None and presented:
        limiter.record_success(client_ip, TOKEN_SCOPE, origin=origin)
    # An agent's connection is marked as such for its whole life: the trading
    # handlers read this instead of trusting an ``initiator`` param.
    from agentos.gateway.agent_surface import AgentBinding, get_agent_surface, operator_standing
    from agentos.gateway.peer_process import peer_is_descendant

    # Which process holds the other end, where the kernel can say: one the
    # gateway spawned is an agent's whatever it presents (gateway.peer_process).
    agent_process = (
        await asyncio.to_thread(peer_is_descendant, transport_addr, server_addr)
        if transport_addr is not None
        else False
    )
    # A paired device: its key signed this connection's challenge. Read only
    # when devices are required; a connection from another machine that
    # proves none is refused (the gateway token alone is no longer the
    # operator's, on any surface). The session header is not taken here: it
    # exists for HTTP, which cannot answer a challenge, and a socket can. A
    # copied session would otherwise be the device's key for as long as it
    # lives, on the one surface that reaches the vault.
    device = None
    device_signed = False
    device_session = None
    enrolling = pairing
    if pairing:
        access = replace(access, agent=AgentBinding(via="unbound"))
    if need_device and not pairing:
        if scoped:
            # An owner may have rotated the device while peer lookup yielded.
            if devices.standing(scoped[0].device_id) is None or not token_matches(
                bearer, scoped[0].token(config.auth.token, devices.gateway_id())
            ):
                await conn.close(code=WS_CLOSE_POLICY_VIOLATION)
                return None
            device = scoped
        elif not passkey:
            device = devices.verify_connect(auth_params.get("device"), nonce)
        device_signed = device is not None
        if device is None:
            # A browser's passkey cannot answer this challenge: it signed in
            # over HTTP (a WebAuthn assertion) and holds the session as an
            # HttpOnly cookie no script can read or copy. That cookie, on an
            # upgrade request from one of this gateway's own origins, is the
            # one session a socket takes, and only for a passkey device.
            cookie = presented_device_cookie(ws.headers, config)
            by_cookie = devices.resolve_session(cookie)
            if passkey and (
                not by_cookie
                or by_cookie[0] is not passkey
                or devices.passkey_token(bearer, config.auth.token) is not passkey
            ):
                await conn.close(code=WS_CLOSE_POLICY_VIOLATION)
                return None
            if (
                by_cookie is not None
                and by_cookie[0].key_format == "webauthn"
                and cookie
                and (passkey or not by_cookie[0].token_generation)
            ):
                device = by_cookie
                device_session = session_digest(cookie)
        remote = not is_local_request(transport_peer, ws.headers)
        # The gateway token from another machine, and no device: enough to
        # request pairing or redeem a code. Neither operation requires an
        # operator binding. The owner decides on a separate Control connection.
        if (
            device is None
            and remote
            and access.credential_verified
            and access.surface == ConnectionSurface.CONTROL
        ):
            enrolling = True
            access = replace(
                access,
                surface=ConnectionSurface.ENROLL,
                local=False,
                agent=AgentBinding(via="unbound"),
            )
        elif device is None and remote:
            log.warning("auth.device_required", conn_id=conn.conn_id, client_ip=client_ip)
            await conn.send_res(
                make_error_res(
                    req_id,
                    ErrorCode.UNAUTHORIZED,
                    "This gateway only accepts paired devices from another machine",
                    details={"code": ErrorDetailCode.DEVICE_REQUIRED.value},
                )
            )
            await conn.close(code=WS_CLOSE_POLICY_VIOLATION)
            return None
    if not enrolling:
        access = get_agent_surface().attach(
            replace(access, local=is_local_request(transport_peer, ws.headers)),
            auth_params,
            peer_ip=transport_peer,
            agent_process=agent_process,
            device=device,
            device_signed=device_signed,
            devices_required=need_device,
            device_session=device_session,
        )

    # Step 5: Negotiate protocol version
    negotiated = negotiate_protocol(params.min_protocol, params.max_protocol)
    if negotiated is None:
        await conn.send_res(
            make_error_res(
                req_id,
                ErrorCode.INVALID_REQUEST,
                "Unsupported protocol version range",
                details=protocol_mismatch_details(params.min_protocol, params.max_protocol),
            )
        )
        await conn.close(code=1002)
        return None

    if access.surface is ConnectionSurface.NODE:
        from agentos.gateway.rpc_nodes import declaration

        try:
            conn.node_declaration = declaration(params)
        except ValueError as exc:
            await conn.send_res(make_error_res(req_id, ErrorCode.INVALID_REQUEST, str(exc)))
            await conn.close(code=WS_CLOSE_POLICY_VIOLATION)
            return None
    conn.access = access

    if device is not None:
        conn.device_generation = device[0].token_generation

    # Step 6: Send HelloOk
    issued = (
        device[0].token(config.auth.token, devices.gateway_id())
        if device
        and access.operator_via in DEVICE_VIAS
        and access.surface == ConnectionSurface.CONTROL
        and config.auth.mode == "token"
        else None
    )
    hello = HelloOk(
        protocol=negotiated,
        server=ServerInfo(version=__version__, conn_id=conn.conn_id),
        # A connection that may only pair is told what it may call and
        # nothing about this machine: no paths, no method list.
        features=_build_features(dispatcher, enroll_only=enrolling),
        snapshot=SnapshotInfo(uptime_ms=int(time.time() * 1000), auth_mode=config.auth.mode)
        if enrolling
        else SnapshotInfo(
            uptime_ms=int(time.time() * 1000),
            config_path=config.config_path,
            state_dir=config.state_dir,
            auth_mode=config.auth.mode,
        ),
        policy=PolicyInfo(
            agent_stream_heartbeat_interval_ms=int(
                max(0.0, float(getattr(config, "agent_stream_heartbeat_interval_seconds", 15.0)))
                * 1000
            ),
            agent_stream_idle_timeout_ms=int(
                max(0.0, float(getattr(config, "agent_stream_idle_timeout_seconds", 600.0))) * 1000
            ),
            webui_stream_idle_grace_ms=int(
                max(0.0, float(getattr(config, "webui_stream_idle_grace_seconds", 630.0))) * 1000
            ),
            client_ws_keepalive_timeout_ms=int(
                max(0.0, float(getattr(config, "client_ws_keepalive_timeout_s", 120.0))) * 1000
            ),
        ),
        auth={
            "nonce": nonce,
            "operator": operator_standing(access, auth_params),
            **({"device_token": issued} if issued else {}),
            **(
                {
                    "devices": {
                        "mode": "required",
                        "epoch": devices.epoch,
                        "enroll": enrolling,
                        # How this connection is the operator's, when a device
                        # proved it: "device" (a key that signed the
                        # handshake) or "device_session" (a browser's passkey
                        # session), and which device. A client reads it to
                        # know which requests it has to sign.
                        **(
                            {"via": access.operator_via, "deviceId": access.device_id}
                            if access.operator_via in ("device", "device_session")
                            and access.device_id
                            else {}
                        ),
                    }
                }
                if need_device
                else {}
            ),
        },
    )
    await ws.send_text(hello.model_dump_json())
    return hello


async def revoke_device(device_id: str) -> str | None:
    """Revoke a paired device and close every connection it holds.

    Works while the vault is locked. The device's sessions end with it
    (``DeviceRegistry.revoke``), so its next HTTP request is refused too.
    Returns ``None`` for a device that is not paired, else the registry's
    outcome: ``"not_persisted"`` means the device is out until the gateway
    restarts and the caller must say so.
    """
    from agentos.gateway.chat_unlock import get_chat_unlocks
    from agentos.gateway.devices import get_device_registry
    from agentos.gateway.signed_requests import get_challenge_store

    outcome = get_device_registry().revoke(device_id)
    if outcome is None:
        return None
    get_challenge_store().forget_device(device_id)
    get_chat_unlocks().end_device(device_id)
    settle_devices()
    return outcome


def disconnect_device_credentials(device_id: str) -> None:
    """Invalidate pending proofs, browser/HTTP sessions and signed sockets on rotation."""
    from agentos.gateway.signed_requests import get_challenge_store

    get_challenge_store().forget_device(device_id)
    end_device_sessions(device_id)
    for conn in _registry.all():
        if not conn._cut_off and conn.access.device_id == device_id and conn.access.device_signed:
            conn.cut_off(None)
            _in_background(_end_device_connection(conn, "device credential changed", None))


def end_device_sessions(device_id: str) -> int | None:
    """End every session of a paired device, which stays paired. Never waits on a peer.

    Returns how many sessions ended, or ``None`` for a device that is not
    paired. What rode on those sessions ends with them: the chats a browser
    unlocked lock again, and a socket that came in on a session (a browser's
    cookie) is cut off here and closed in the background, as a revoked
    device's is. A connection the device's own key signed stays open: the
    device is still paired, and takes a new session with that key.
    """
    from agentos.gateway.chat_unlock import get_chat_unlocks
    from agentos.gateway.devices import get_device_registry

    ended = get_device_registry().end_sessions(device_id)
    if ended is None:
        return None
    get_chat_unlocks().end_device(device_id)
    for conn in _registry.all():
        access = conn.access
        if conn._cut_off or access.device_id != device_id or access.device_session is None:
            continue
        if access.operator_via == "desktop" or access.agent is not None:
            # Its own proof stands (``settle_devices``); the session it also named is gone.
            conn.access = replace(access, device_id=None, device_session=None)
            continue
        conn.cut_off()
        _in_background(_end_device_connection(conn, "device session ended", None))
    return ended


def post_to_device_session(session: str, event: str, payload: Any) -> int:
    """Send *event* to every open connection that presented the device session *session*.

    *session* is the session's digest (``AccessContext.device_session``). Never
    waits on a peer. How many connections it went to.
    """
    sent = 0
    if not fan_out_allowed(event):
        return sent
    for conn in _registry.all():
        if conn._cut_off or conn.access.device_session != session:
            continue
        if not conn.post_event(event, payload):
            try:
                _in_background(conn.send_event(event, payload))
            except RuntimeError:  # no running loop: nobody to send it
                continue
        sent += 1
    return sent


#: How long a background send of :func:`settle_devices` may wait on its peer
#: (a last frame, or the alert without a writer queue). The close handshake
#: is not bounded by it: the WebSocket server finishes a close it started
#: even when cancelled, so a peer that never answers holds its socket for
#: the server's own close timeout (about 20 s with the defaults). The
#: connection is cut off before that, and nobody waits on it.
DEVICE_END_TIMEOUT_S = 10.0
#: The background tasks :func:`settle_devices` started, held until they finish.
_device_tasks: set[asyncio.Task[None]] = set()


def _in_background(coro: Awaitable[None]) -> None:
    task = asyncio.ensure_future(_within_device_timeout(coro))
    _device_tasks.add(task)
    task.add_done_callback(_device_tasks.discard)


async def _within_device_timeout(coro: Awaitable[None]) -> None:
    try:
        async with asyncio.timeout(DEVICE_END_TIMEOUT_S):
            await coro
    except Exception:  # noqa: BLE001 - a peer that never answers is cut off already
        log.info("ws.device_background_send_failed", exc_info=True)


def cancel_device_tasks() -> None:
    """Cancel what :func:`settle_devices` left running; the gateway is stopping."""
    for task in list(_device_tasks):
        task.cancel()


async def _end_device_connection(
    conn: WsConnection, reason: str, last: tuple[str, Any] | None
) -> None:
    """Close a connection :func:`settle_devices` cut off; nobody waits on this."""
    try:
        if last is not None and conn.ws.client_state == WebSocketState.CONNECTED:
            # No writer queue (the kill switch): the last event goes direct.
            async with conn._send_lock:
                await conn.ws.send_text(_new_event(*last, next_seq=conn.next_seq).model_dump_json())
    finally:
        # Closed even when the last event could not be sent.
        try:
            await conn.flush()
        finally:
            await conn.close(code=WS_CLOSE_POLICY_VIOLATION, reason=reason)


def settle_devices(newcomer: WsConnection | None = None) -> None:
    """Act on what the paired-devices registry knows now. Never waits on a peer.

    Asks the registry (a provisional one checks its seal when the vault is
    open). Then, in one synchronous pass, every connection whose authority
    is a device that no longer stands is cut off: its signing challenges are
    dropped and nothing more is sent on it, so neither a broadcast nor the
    answer to a call it made before reaches it, whatever its peer does. Each
    such connection that the owner's console could be gets the integrity
    alert, the one time there is one, as its last frame; the other Control
    connections get it as a broadcast. The sockets are closed afterwards in
    background tasks no caller awaits.

    The alert is taken once, and with no console connected it reaches nobody.
    So *newcomer*, a connection whose handshake just completed, is sent it
    again while the registry is tampered: only if that broadcast would reach
    it, only when this call raised no alert of its own, and never when it is
    one of the connections ended here. No other connection hears it twice.

    A connection that only *also* named a device keeps what its own proof
    gives it: the desktop app's spawn secret, or an agent binding (which
    outranks a device). It loses the device, and stays open.

    Called wherever the registry may have changed its mind: a new connection
    once it is registered, a device connection's call that is refused, a
    wallet unlock, a revocation, and before any frame goes to a device's
    connection
    (``WsConnection._sendable``), which covers a vault opened any other way.
    """
    from agentos.gateway.chat_unlock import get_chat_unlocks
    from agentos.gateway.devices import get_device_registry
    from agentos.gateway.signed_requests import get_challenge_store

    devices = get_device_registry()
    tampered = devices.state() == "tampered"
    alert = devices.take_alert()
    # A chat a device unlocked locks when the device stops standing: its turns ask
    # again at their next tool call (``gateway.chat_unlock``).
    get_chat_unlocks().settle()
    ending: list[tuple[WsConnection, tuple[str, Any] | None]] = []
    for conn in _registry.all():
        access = conn.access
        if conn._cut_off or (access.device_id is None and access.operator_via not in DEVICE_VIAS):
            continue
        if devices.standing(access.device_id) is not None:
            if conn.device_generation is None:
                continue
            current = devices.get(access.device_id)
            if current is not None and current.token_generation == conn.device_generation:
                continue
            # This socket was not registered when the old generation was cut off.
            # Leave challenges and sessions of the new generation alone.
            conn.cut_off(None)
            _in_background(_end_device_connection(conn, "device credential changed", None))
            continue
        if access.device_id:
            get_challenge_store().forget_device(access.device_id)
        if access.operator_via == "desktop" or access.agent is not None:
            conn.access = replace(access, device_id=None, device_signed=False)
            continue
        last = None
        if alert is not None and access.admitted and access.surface == ConnectionSurface.CONTROL:
            last = ("trading.integrity.alert", alert)
        # The closer sends *last* only when the connection has no writer.
        closer_skips_last = conn.cut_off(last)
        ending.append((conn, None if closer_skips_last else last))
    if alert is not None:
        for conn in _registry.control_audience():
            if not conn.post_event("trading.integrity.alert", alert):
                _in_background(conn.send_event("trading.integrity.alert", alert))
    elif newcomer is not None and not newcomer._cut_off:
        standing_alert = devices.standing_alert()
        audience = _registry.control_audience()
        if standing_alert is not None and any(conn is newcomer for conn in audience):
            if not newcomer.post_event("trading.integrity.alert", standing_alert):
                _in_background(newcomer.send_event("trading.integrity.alert", standing_alert))
    reason = "paired devices failed their integrity check" if tampered else "device revoked"
    for conn, last in ending:
        _in_background(_end_device_connection(conn, reason, last))


def _grant_operator(conn: WsConnection) -> None:
    """Make *conn* the operator's: its later requests carry no agent binding.

    Only ``operator.unlock.redeem`` calls this, after it has spent a nonce. A
    paired device's connection stays one: an unlock does not take it out of
    the method table for devices (``gateway.rpc.device_classes``).
    """
    via = conn.access.operator_via
    conn.access = replace(
        conn.access,
        agent=None,
        operator_via=via if via in ("device", "device_session") else "proof",
    )


# ---------------------------------------------------------------------------
# Request start queue
# ---------------------------------------------------------------------------
#
# Requests on one connection are admitted through a bounded start queue
# instead of strictly one at a time. At most ``MAX_CONCURRENT_REQUESTS`` run
# at once; one that cannot start within ``REQUEST_START_TIMEOUT_S`` is
# answered ``UNAVAILABLE {details.code: REQUEST_START_TIMEOUT}`` (retryable).
#
# Ordering is kept where clients rely on it (``chat.send`` before
# ``sessions.abort``, ``subscribe`` before the history read, ``reset`` before
# the next send):
#
# * A request naming a session (``sessionKey`` / ``session_key``, or ``key``
#   on ``sessions.*``) runs in that session's lane: after the previous
#   request on the same session, concurrently with other sessions.
# * ``CONCURRENT_READ_METHODS`` (session-less reads such as ``sessions.list``)
#   wait only for the barriers before them, so a poll is not held back by
#   another session's slow request; later barriers still wait for them.
# * Any other request is a barrier: it starts after every earlier request
#   and every later request waits for it, exactly the old in-order rule.
# * ``UNORDERED_METHODS`` wait for nothing. They neither write state nor
#   read anything a later request on the connection depends on, and they
#   wait seconds on a model or the network (``chat.suggestNext`` at every
#   turn end held back ``chat.history`` by ~5 s).
#
# * A stop (``STOP_METHODS``) right behind another stop of the same session
#   joins it instead of queueing behind it: it waits for what the first stop
#   waited for, and later requests on the session wait for both. The first
#   stop holds its lane until the run settles (up to the cancel grace), and a
#   second stop exists precisely to cut that grace short.
#
# So one slow ``chat.history`` no longer holds back the same tab's other
# sessions, or a second tab sharing the socket.

#: Requests one connection may run at once.
MAX_CONCURRENT_REQUESTS = 4
#: Longest a request may wait for its turn before it is refused (retryable).
REQUEST_START_TIMEOUT_S = 30.0
#: Requests one connection may have admitted but not finished; more are
#: refused at once.
MAX_PENDING_REQUESTS = 256

UNORDERED_METHODS: frozenset[str] = frozenset(
    {
        "chat.suggestNext",
        "acp.doctor",
        "providers.probe",
        "onboarding.channel.probe",
        "trading.probe",
        # Waits on another machine, up to minutes: as a barrier it would hold
        # every later request on the operator's connection for as long.
        "node.invoke",
    }
)

#: Stops. A stop queued right behind another stop of the same session runs
#: alongside it (see above).
STOP_METHODS: frozenset[str] = frozenset({"chat.abort", "sessions.abort"})

#: Session-less methods that only read. They run alongside session lanes.
CONCURRENT_READ_METHODS: frozenset[str] = frozenset(
    {
        "acp.agents",
        "acp.sessions",
        "activity.inbox",
        "agents.list",
        "channels.status",
        "commands.list_for_surface",
        "config.get",
        "cron.list",
        "doctor.status",
        "health",
        "models.list",
        "providers.status",
        "sessions.list",
        "sessions.preview",
        "sessions.questions",
        "skills.list",
        "status",
        "usage.cost",
        "usage.daily",
        "usage.quota",
        "usage.status",
        "work.change.diff",
        "work.change.get",
        "work.events",
        "work.status",
        "work.tickets",
    }
)

_SESSION_PARAM_KEYS: tuple[str, ...] = ("sessionKey", "session_key")
_READ_LANE = "read"


def request_lane(method: str, params: Any) -> str | None:
    """The ordering lane of one request: ``"session:<key>"``, ``"read"``,
    ``"barrier"`` or ``None`` (unordered)."""
    if method in UNORDERED_METHODS:
        return None
    if isinstance(params, dict):
        keys = _SESSION_PARAM_KEYS + (("key",) if method.startswith("sessions.") else ())
        for name in keys:
            value = params.get(name)
            if isinstance(value, str) and value.strip():
                return "session:" + canonicalize_session_key(value)
    if method in CONCURRENT_READ_METHODS:
        return _READ_LANE
    return "barrier"


class RequestStartQueue:
    """Admits one connection's requests in arrival order, a few at a time."""

    def __init__(
        self,
        *,
        max_concurrent: int = MAX_CONCURRENT_REQUESTS,
        start_timeout_s: float = REQUEST_START_TIMEOUT_S,
        max_pending: int = MAX_PENDING_REQUESTS,
    ) -> None:
        self._slots = asyncio.Semaphore(max(1, max_concurrent))
        self._start_timeout_s = start_timeout_s
        self._max_pending = max_pending
        self._tasks: set[asyncio.Task[None]] = set()
        self._last_barrier: asyncio.Task[None] | None = None
        self._since_barrier: set[asyncio.Task[None]] = set()
        #: The requests a later request on the lane must wait for: the last one,
        #: or every stop of a group of consecutive stops.
        self._lane_tails: dict[str, set[asyncio.Task[None]]] = {}
        #: Lanes whose tail is a group of stops: what the group's first stop
        #: waited for, and the barrier it was admitted after.
        self._stop_groups: dict[str, tuple[set[asyncio.Task[None]], asyncio.Task[None] | None]] = {}

    @property
    def pending(self) -> int:
        return len(self._tasks)

    def full(self) -> bool:
        return len(self._tasks) >= self._max_pending

    def submit(
        self,
        lane: str | None,
        run: Callable[[], Awaitable[None]],
        on_start_timeout: Callable[[], Awaitable[None]],
        *,
        name: str = "ws-request",
        stop: bool = False,
    ) -> asyncio.Task[None]:
        """Admit one request. ``stop`` marks a session stop (``STOP_METHODS``)."""
        session_lane = lane is not None and lane not in ("barrier", _READ_LANE)
        group = self._stop_groups.get(lane) if stop and session_lane and lane else None
        joins_group = group is not None and group[1] is self._last_barrier
        deps: set[asyncio.Task[None]] = set()
        if joins_group and group is not None:
            # Behind a stop that is still waiting for its run to settle: start
            # when that stop could, not after it.
            deps |= group[0]
        else:
            if lane is not None and self._last_barrier is not None:
                deps.add(self._last_barrier)
            if lane == "barrier":
                deps |= self._since_barrier
            elif session_lane and lane is not None:
                deps |= self._lane_tails.get(lane, set())
        deps = {task for task in deps if not task.done()}

        task = asyncio.create_task(self._run(deps, run, on_start_timeout), name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        if lane == "barrier":
            self._last_barrier = task
            self._since_barrier = set()
        elif lane == _READ_LANE:
            self._since_barrier.add(task)
        elif lane is not None:
            if joins_group:
                self._lane_tails.setdefault(lane, set()).add(task)
            else:
                self._lane_tails[lane] = {task}
                if stop:
                    self._stop_groups[lane] = (set(deps), self._last_barrier)
                else:
                    self._stop_groups.pop(lane, None)
            self._since_barrier.add(task)
            task.add_done_callback(functools.partial(self._forget_tail, lane))
        if lane is not None:
            task.add_done_callback(self._since_barrier.discard)
        return task

    def _forget_tail(self, lane: str, task: asyncio.Task[None]) -> None:
        tails = self._lane_tails.get(lane)
        if tails is None or task not in tails:
            return
        tails.discard(task)
        if not tails:
            del self._lane_tails[lane]
            self._stop_groups.pop(lane, None)

    async def _run(
        self,
        deps: set[asyncio.Task[None]],
        run: Callable[[], Awaitable[None]],
        on_start_timeout: Callable[[], Awaitable[None]],
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._start_timeout_s
        if deps:
            await asyncio.wait(deps, timeout=max(0.0, deadline - loop.time()))
            if any(not task.done() for task in deps):
                await on_start_timeout()
                # Refused, but still a link in its lane: the requests queued
                # behind this one must keep waiting for what it waited for,
                # or they would overtake a request that is still running.
                await asyncio.wait(deps)
                return
        try:
            await asyncio.wait_for(self._slots.acquire(), timeout=max(0.0, deadline - loop.time()))
        except TimeoutError:
            await on_start_timeout()
            return
        try:
            await run()
        finally:
            self._slots.release()

    def cancel_all(self) -> None:
        for task in list(self._tasks):
            task.cancel()


async def _dispatch_and_send(
    conn: WsConnection,
    dispatcher: RpcDispatcher,
    req_id: str,
    method: str,
    params: Any,
    ctx: RpcContext,
) -> None:
    res = await dispatcher.dispatch(req_id, method, params, ctx)
    try:
        await conn.send_res(res)
    except Exception:  # noqa: BLE001 - the client may be gone by now
        log.debug("ws.request_send_failed", conn_id=conn.conn_id, method=method, exc_info=True)


async def _send_unavailable(
    conn: WsConnection, req_id: str, method: str, detail: ErrorDetailCode, message: str
) -> None:
    log.warning("ws.request_not_started", conn_id=conn.conn_id, method=method, reason=detail.value)
    try:
        await conn.send_res(
            make_error_res(
                req_id,
                ErrorCode.UNAVAILABLE,
                message,
                retryable=True,
                details={"code": detail.value, "method": method},
            )
        )
    except Exception:  # noqa: BLE001 - the client may be gone by now
        log.debug("ws.request_send_failed", conn_id=conn.conn_id, method=method, exc_info=True)


async def _tick_loop(conn: WsConnection, tick_interval_ms: int) -> None:
    interval_s = max(1.0, tick_interval_ms / 1000)
    while True:
        await asyncio.sleep(interval_s)
        try:
            await conn.send_event("tick", {"time_ms": int(time.time() * 1000)})
        except Exception:
            log.debug("ws.tick_failed", conn_id=conn.conn_id, exc_info=True)
            return


async def _message_loop(
    conn: WsConnection,
    config: GatewayConfig,
    dispatcher: RpcDispatcher,
    session_manager: Any,
    provider_selector: Any = None,
    tool_registry: Any = None,
    subscription_manager: Any = None,
    channel_manager: Any = None,
    usage_tracker: Any = None,
    skill_loader: Any = None,
    cron_scheduler: Any = None,
    turn_runner: Any = None,
    task_runtime: Any = None,
    heartbeat_service: Any = None,
    heartbeat_loop: Any = None,
    agent_registry: Any = None,
    diagnostics_state: Any = None,
    memory_managers: dict[str, Any] | None = None,
    memory_stores: dict[str, Any] | None = None,
    memory_retrievers: dict[str, Any] | None = None,
    start_queue: RequestStartQueue | None = None,
) -> None:
    queue = start_queue if start_queue is not None else RequestStartQueue()
    try:
        await _receive_loop(
            conn,
            config,
            dispatcher,
            queue,
            session_manager,
            provider_selector,
            tool_registry,
            subscription_manager,
            channel_manager,
            usage_tracker,
            skill_loader,
            cron_scheduler,
            turn_runner,
            task_runtime,
            heartbeat_service,
            heartbeat_loop,
            agent_registry,
            diagnostics_state,
            memory_managers,
            memory_stores,
            memory_retrievers,
        )
    finally:
        queue.cancel_all()


async def _receive_loop(
    conn: WsConnection,
    config: GatewayConfig,
    dispatcher: RpcDispatcher,
    queue: RequestStartQueue,
    session_manager: Any,
    provider_selector: Any,
    tool_registry: Any,
    subscription_manager: Any,
    channel_manager: Any,
    usage_tracker: Any,
    skill_loader: Any,
    cron_scheduler: Any,
    turn_runner: Any,
    task_runtime: Any,
    heartbeat_service: Any,
    heartbeat_loop: Any,
    agent_registry: Any,
    diagnostics_state: Any,
    memory_managers: dict[str, Any] | None,
    memory_stores: dict[str, Any] | None,
    memory_retrievers: dict[str, Any] | None,
) -> None:
    ws = conn.ws
    keepalive_timeout = max(0.0, float(getattr(config, "client_ws_keepalive_timeout_s", 0.0)))
    if conn.access.surface == ConnectionSurface.ENROLL:
        # A connection that may only pair has one thing to say, and a code
        # lasts two minutes: it is not kept open to wait for the next one.
        keepalive_timeout = (
            min(keepalive_timeout, ENROLL_IDLE_TIMEOUT_S)
            if keepalive_timeout > 0.0
            else ENROLL_IDLE_TIMEOUT_S
        )
    while True:
        try:
            if keepalive_timeout > 0.0:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=keepalive_timeout)
            else:
                raw = await ws.receive_text()
        except WebSocketDisconnect:
            return
        except TimeoutError:
            log.warning(
                "gateway.client_ws_keepalive_timeout",
                conn_id=conn.conn_id,
                timeout_s=keepalive_timeout,
            )
            try:
                await ws.close(code=1011)
            except Exception:  # noqa: BLE001
                pass
            return

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            await conn.send_res(
                _malformed("", "Invalid JSON", {"code": ErrorDetailCode.INVALID_FRAME.value})
            )
            continue
        if not isinstance(data, dict):
            await conn.send_res(
                _malformed(
                    "", "Frame must be a JSON object", {"code": ErrorDetailCode.INVALID_FRAME.value}
                )
            )
            continue

        frame_type = data.get("type")

        if frame_type == "ping":
            await conn.send_pong()
            continue

        if frame_type == "pong":
            continue

        if frame_type == "req":
            try:
                frame = ReqFrame.model_validate(data)
            except ValidationError as exc:
                raw_id = data.get("id")
                await conn.send_res(
                    _malformed(
                        raw_id if isinstance(raw_id, str) else "",
                        "Malformed request envelope",
                        validation_error_details(ErrorDetailCode.INVALID_FRAME, exc),
                    )
                )
                continue
            req_id, method, params = frame.id, frame.method, frame.params

            if queue.full():
                await _send_unavailable(
                    conn,
                    req_id,
                    method,
                    ErrorDetailCode.QUEUE_FULL,
                    "Too many requests in flight on this connection; retry shortly",
                )
                continue

            ctx = RpcContext(
                conn_id=conn.conn_id,
                access=conn.access,
                session_manager=session_manager,
                config=config,
                provider_selector=provider_selector,
                model_catalog=getattr(turn_runner, "_model_catalog", None),
                grant_operator=functools.partial(_grant_operator, conn),
                tool_registry=tool_registry,
                subscription_manager=subscription_manager,
                channel_manager=channel_manager,
                usage_tracker=usage_tracker,
                skill_loader=skill_loader,
                cron_scheduler=cron_scheduler,
                turn_runner=turn_runner,
                task_runtime=task_runtime,
                heartbeat_service=heartbeat_service,
                heartbeat_loop=heartbeat_loop,
                agent_registry=agent_registry,
                diagnostics_state=diagnostics_state,
                memory_managers=memory_managers or {},
                memory_stores=memory_stores or {},
                memory_retrievers=memory_retrievers or {},
            )
            queue.submit(
                request_lane(method, params),
                functools.partial(
                    _dispatch_and_send, conn, dispatcher, req_id, method, params, ctx
                ),
                functools.partial(
                    _send_unavailable,
                    conn,
                    req_id,
                    method,
                    ErrorDetailCode.REQUEST_START_TIMEOUT,
                    "The request could not start in time; retry",
                ),
                name=f"ws-req-{conn.conn_id}-{method}",
                stop=method in STOP_METHODS,
            )
        else:
            await conn.send_res(
                _malformed(
                    "",
                    f"Unknown frame type: {frame_type}",
                    {"code": ErrorDetailCode.INVALID_FRAME.value},
                )
            )


#: How long a connection that may only pair is kept with nothing said on it.
ENROLL_IDLE_TIMEOUT_S = 300.0


def _build_features(dispatcher: RpcDispatcher, *, enroll_only: bool = False) -> Any:
    from agentos.gateway.protocol import FeaturesInfo

    if enroll_only:
        from agentos.gateway.access import ENROLL_RPC_METHODS

        return FeaturesInfo(methods=sorted(ENROLL_RPC_METHODS), events=[], capabilities=[])
    methods = dispatcher.list_methods()
    return FeaturesInfo(methods=methods, events=event_names(), capabilities=sorted(CAPABILITIES))
