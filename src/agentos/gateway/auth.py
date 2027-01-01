"""Binary connection admission for gateway clients."""

from __future__ import annotations

import hmac
import ipaddress
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog

from agentos.gateway.access import (
    ConnectionSurface,
    is_loopback_address,
    is_loopback_bind,
    peer_is_trusted_proxy,
)

if TYPE_CHECKING:
    from starlette.requests import Request

    from agentos.gateway.agent_surface import AgentBinding
    from agentos.gateway.config import GatewayConfig

log = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class AccessContext:
    """Server-computed connection admission.

    The context intentionally carries no role, scope, admin, or owner flag.
    ``admitted`` is the entire human authorization state. ``surface`` limits
    which protocol contract the connection may use.
    """

    surface: ConnectionSurface
    admitted: bool
    credential_verified: bool
    # Set at admission when the connection is an agent's (see
    # ``gateway.agent_surface``). Read by handlers whose answer depends on
    # who is asking — the trading guardrails — never by admission itself.
    agent: AgentBinding | None = None
    # How a connection with no agent binding proved the operator: ``desktop`` (the
    # spawn secret), ``file`` (the operator file), ``proof`` (a console session
    # proof, or an unlock just redeemed), ``remote`` (the gateway token from
    # another machine), ``device`` (a paired device's key, signed at connect) or
    # ``device_session`` (a paired device's bearer session). Set by
    # ``AgentSurface.attach``; ``None`` when not proved.
    operator_via: str | None = None
    # The paired device this connection proved (``gateway.devices``), whatever
    # that proof earned it: an agent binding outranks it. ``None`` for none.
    device_id: str | None = None
    # Whether that device's own key signed this connection's challenge, as
    # opposed to the connection presenting one of the device's sessions.
    device_signed: bool = False
    # The digest of the device session this connection presented
    # (``devices.session_digest``), when a session rather than the device's key
    # proved it. A chat unlock is keyed by it (``gateway.chat_unlock``).
    device_session: str | None = None
    # Whether the connection came from this machine with no proxy in between
    # (``devices.is_local_request``). ``None`` where nothing decided it.
    local: bool | None = None
    # Whether what this connection sends is kept from the network between the
    # client and the gateway (:func:`transport_is_private`). ``None`` for a
    # context that has no network transport (an in-process caller); the
    # WebSocket handshake and the HTTP routes always decide it. Read by the
    # RPCs that carry a vault password or a private key.
    private_transport: bool | None = None
    # The agent ids an API key is limited to (``gateway.api_keys``). ``None``
    # for a key without a limit and for any other credential.
    api_key_agents: frozenset[str] | None = None


#: The two ends of a connection's socket: the transport peer (never an
#: ``X-Forwarded-For`` claim; ``None`` when it could not be established) and
#: the local address it arrived on.
type TransportEnds = tuple[str | None, str | None]

#: The shared address space tailnets assign from (``gateway.bind_modes``).
_TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")


def _is_tailnet_listener(config: GatewayConfig, server_host: str | None) -> bool:
    """Whether the socket's local address is the tailnet address the gateway bound.

    ``[gateway] bind = "tailnet"`` makes ``config.host`` the machine's
    ``tailscale ip -4``; a connection that arrived on it came over WireGuard.
    The check is on the local address, never the peer's: a peer inside
    100.64.0.0/10 on another interface says nothing about encryption. A host
    whose provider hands it a carrier-NAT address from that range, and which
    binds exactly that address, is mistaken for a tailnet listener.
    """
    if not server_host or server_host != str(getattr(config, "host", "") or ""):
        return False
    try:
        return ipaddress.ip_address(server_host) in _TAILNET_V4
    except ValueError:
        return False


def transport_is_private(
    config: GatewayConfig, *, peer_ip: str | None, server_host: str | None
) -> bool:
    """Whether a secret sent on this connection stays off the network in the clear.

    True when the transport peer is loopback (a local client, an SSH tunnel,
    or a TLS-terminating proxy on this host such as Tailscale Serve), when the
    gateway terminates TLS itself, when the peer is the declared trusted
    proxy, or when the connection arrived on the tailnet listener. *peer_ip*
    is the transport peer, never an ``X-Forwarded-For`` claim; ``None`` (the
    peer could not be established) earns nothing by itself.

    Two of these rest on what the operator set up, not on what the gateway
    can see. Declaring ``auth.trusted_proxy`` asserts that the hop from the
    proxy to the gateway is private (the same host, a container network);
    the gateway does not check it. And a loopback peer says nothing about
    the hop before a local proxy: one that accepts plain HTTP from the
    network still reaches the gateway from loopback.
    """
    tls = getattr(config, "tls", None)
    if getattr(tls, "keyfile", "") and getattr(tls, "certfile", ""):
        return True
    if peer_ip and is_loopback_address(peer_ip):
        return True
    auth = getattr(config, "auth", None)
    if peer_ip and peer_is_trusted_proxy(getattr(auth, "trusted_proxy", None), peer_ip):
        return True
    return _is_tailnet_listener(config, server_host)


def denied_access(surface: ConnectionSurface = ConnectionSurface.CONTROL) -> AccessContext:
    """Build a fail-closed context for a rejected connection."""

    return AccessContext(surface=surface, admitted=False, credential_verified=False)


def token_matches(provided: str | None, configured: str | None) -> bool:
    """Return True iff ``provided`` equals the configured gateway token.

    Uses ``hmac.compare_digest`` so a remote caller cannot walk the secret a
    byte at a time from response latency. Missing or empty configured values
    fail closed; the attacker-controlled side is never short-circuited with
    ``==`` / ``!=``.
    """

    if not isinstance(configured, str) or not configured:
        return False
    candidate = provided if isinstance(provided, str) else ""
    return hmac.compare_digest(candidate.encode("utf-8"), configured.encode("utf-8"))


def _surface(value: str | ConnectionSurface | None) -> ConnectionSurface:
    try:
        return ConnectionSurface(value or ConnectionSurface.CONTROL)
    except ValueError as exc:
        raise ValueError(f"Invalid client kind: {value!r}") from exc


def resolve_auth(
    config: GatewayConfig,
    auth_params: dict,
    client_kind: str | ConnectionSurface = ConnectionSurface.CONTROL,
    *,
    peer_ip: str | None = None,
    transport: TransportEnds | None,
    signed_device_token: str | None = None,
) -> AccessContext | None:
    """Authenticate one connection and return its fixed protocol surface.

    *transport* is the socket's two ends, ``(transport peer, local address)``,
    from which ``private_transport`` is decided; it has no default, so every
    admission path says what it is. ``None`` is for a caller with no network
    transport at all (an in-process context), never for a peer that could not
    be established: that is ``(None, ...)``, which earns nothing.

    ``mode=none`` is accepted only when both the listener and peer are
    loopback. Token mode is all-or-nothing: a valid token admits the complete
    selected surface. Fine-grained human scopes are deliberately unsupported.
    """

    try:
        surface = _surface(client_kind)
    except ValueError as exc:
        log.warning("auth.failed", mode=config.auth.mode, error=str(exc))
        return None
    if surface not in {ConnectionSurface.CONTROL, ConnectionSurface.NODE}:
        log.warning("auth.failed", mode=config.auth.mode, error="unsupported client surface")
        return None

    private = (
        None
        if transport is None
        else transport_is_private(config, peer_ip=transport[0], server_host=transport[1])
    )

    if config.auth.mode == "token":
        provided = (auth_params or {}).get("token")
        if not token_matches(provided, config.auth.token) and not (
            surface is ConnectionSurface.CONTROL and token_matches(provided, signed_device_token)
        ):
            log.warning("auth.failed", mode=config.auth.mode, error="invalid token")
            return None
        return AccessContext(
            surface=surface,
            admitted=True,
            credential_verified=True,
            private_transport=private,
        )

    if config.auth.mode == "none":
        local = is_loopback_bind(config.host) and is_loopback_address(peer_ip)
        if not local:
            log.warning(
                "auth.failed",
                mode=config.auth.mode,
                error="no-auth connections require a loopback listener and peer",
            )
            return None
        return AccessContext(
            surface=surface,
            admitted=True,
            credential_verified=False,
            private_transport=private,
        )

    if config.auth.mode == "trusted-proxy":
        # Secondary gate at the RPC layer: the transport peer must be a trusted
        # proxy. This is the same check as AuthMiddleware._is_trusted_proxy --
        # the middleware admits the request on that basis, and the RPC layer
        # confirms it. X-Forwarded-For consumption is gated by the middleware
        # (RateLimitMiddleware._get_client_ip) which uses the same trusted-set
        # check, so a spoofed XFF from a non-trusted peer is never honored.
        if not peer_is_trusted_proxy(config.auth.trusted_proxy, peer_ip):
            log.warning(
                "auth.failed",
                mode=config.auth.mode,
                error="peer is not a trusted proxy",
            )
            return None
        return AccessContext(
            surface=surface,
            admitted=True,
            credential_verified=False,
            private_transport=private,
        )

    log.warning("auth.unsupported_mode", mode=config.auth.mode)
    return None


def extract_http_token(request: Request | None) -> str | None:
    """Header-only gateway token (``Authorization: Bearer`` or ``x-agentos-token``)."""

    if request is None:
        return None
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:]
    return request.headers.get("x-agentos-token")


def http_device_token(config: GatewayConfig, request: Request) -> str | None:
    """A scoped bearer is usable only with a live session of the same device."""
    from agentos.gateway.devices import (
        devices_required,
        get_device_registry,
        presented_device_session,
    )

    if not devices_required(config) or "/api/" not in request.url.path:
        return None
    token = extract_http_token(request)
    if not token or not token.startswith(("dt1_", "pk1_")):
        return None
    registry = get_device_registry()
    session = registry.resolve_session(presented_device_session(request.headers, config))
    return session[0].token(config.auth.token, registry.gateway_id()) if session else None


def resolve_http_auth(config: GatewayConfig, request: Request) -> AccessContext | None:
    """``resolve_auth`` for a plain HTTP request, against its transport peer.

    Routes that do their own admission call this instead of re-implementing a
    mode-specific check, so every auth mode (token, trusted-proxy, none) is
    enforced the same way it is for RPC and the WebSocket handshake. An API key
    (``gateway.api_keys``) is admitted here, on its own two paths, and nowhere
    else: ``resolve_auth``, which the WebSocket uses, does not know about them.
    """

    from agentos.gateway.api_keys import admitted_api_key

    token = extract_http_token(request)
    server = request.scope.get("server")
    key = admitted_api_key(config, request, token)
    if key is not None:
        # Not ``credential_verified``: that says the gateway token was proved.
        return AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=False,
            private_transport=transport_is_private(
                config,
                peer_ip=request.client.host if request.client else None,
                server_host=str(server[0]) if server else None,
            ),
            api_key_agents=None if key.agents is None else frozenset(key.agents),
        )
    return resolve_auth(
        config,
        auth_params={"token": token} if token else {},
        signed_device_token=http_device_token(config, request),
        client_kind=ConnectionSurface.CONTROL,
        peer_ip=request.client.host if request.client else None,
        transport=(
            request.client.host if request.client else None,
            str(server[0]) if server else None,
        ),
    )


__all__ = [
    "AccessContext",
    "denied_access",
    "extract_http_token",
    "resolve_auth",
    "resolve_http_auth",
    "token_matches",
    "transport_is_private",
]
