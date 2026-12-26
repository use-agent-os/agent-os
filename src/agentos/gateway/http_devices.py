"""How a browser pairs a passkey and signs in with it: four HTTP routes.

A desktop app or a CLI proves its device key inside the WebSocket handshake.
A browser cannot hold a key there, and the session it gets has to be a
cookie its own scripts cannot read, which only an HTTP response can set. So
for browsers both steps are HTTP:

* ``POST /api/v1/devices/session/begin``: a challenge for the passkey, and
  the relying-party id the browser must use.
* ``POST /api/v1/devices/enroll/complete``: a pairing code and a new
  passkey's public key; the passkey becomes a paired device.
* ``POST /api/v1/devices/session/complete``: an assertion by a paired
  passkey over a challenge; the answer sets the session cookie.
* ``POST /api/v1/devices/session/end``: ends the session and removes the
  cookie.

All four require a credential (a live code for enrollment, a passkey token
for sign-in, or the gateway token for legacy clients). They sit outside
the paired-device gate (``middleware._DEVICE_PAIRING_PATHS``): they are how a
session comes to exist. Wrong codes and wrong assertions count against the
failed-auth budget the handshake uses.

Browsers can pair only when ``[gateway] public_origin`` is an ``https``
origin (``devices.relying_party``): a passkey is bound to a name, and the
cookie is ``__Host-``, which a browser accepts over TLS only.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from typing import Any

import structlog
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from agentos.gateway.auth import extract_http_token, token_matches
from agentos.gateway.auth_rate_limit import AuthGuard, retry_after_seconds
from agentos.gateway.devices import (
    DEVICE_COOKIE,
    MAX_ASSERTION_SIGNATURE_CHARS,
    SESSION_MAX_MS,
    DevicePairingError,
    DeviceRegistryLockedError,
    DeviceRegistryWriteError,
    RelyingParty,
    _b64decode,
    _cookie_value,
    device_cookie_header,
    get_device_registry,
    get_pairing_codes,
    get_webauthn_challenges,
    import_passkey,
    relying_party,
    session_digest,
    verify_webauthn_registration,
)

log = structlog.get_logger(__name__)

#: The failed-auth budget wrong pairing codes and wrong assertions draw on.
DEVICE_SCOPE = "device-pairing"
MAX_BODY_BYTES = 16 * 1024


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _error(status: int, code: str, message: str, **headers: str) -> JSONResponse:
    return JSONResponse({"error": message, "code": code}, status_code=status, headers=headers)


async def _body(request: Request) -> dict[str, Any] | None:
    try:
        raw = await request.body()
    except Exception:  # noqa: BLE001 - a client that hung up mid-body
        return None
    if len(raw) > MAX_BODY_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def device_pairing_routes(
    config: Any,
    auth_guard: AuthGuard | None,
    *,
    client_ip: Callable[[Request], str | None],
    is_agent: Callable[[Request], bool],
) -> list[Route]:
    """The four routes, bound to *config* and the app's failed-auth budget."""
    limiter = auth_guard.limiter if auth_guard is not None else None

    def _credential(device: Any) -> dict[str, str]:
        if config.auth.mode == "token" and (
            token := device.token(config.auth.token, get_device_registry().gateway_id())
        ):
            return {"device_token": token}
        return {}

    def _unavailable() -> JSONResponse:
        return _error(
            409,
            "devices.web_unavailable",
            "This gateway cannot pair a browser yet: set [gateway] public_origin to the "
            "https address the console is opened at, then restart it.",
        )

    def _party(request: Request) -> RelyingParty | JSONResponse:
        """The relying party, when this request is a page of it and not an agent's."""
        rp = relying_party(config)
        if rp is None:
            return _unavailable()
        if is_agent(request) or request.headers.get("x-agentos-agent-token"):
            return _error(403, "devices.operator_required", "An agent cannot pair a device.")
        if not rp.allows(request.headers.get("origin")):
            return _error(
                403,
                "devices.origin",
                "Open the console at the gateway's public address to pair or sign in.",
            )
        return rp

    def _locked(request: Request) -> JSONResponse | None:
        if limiter is None:
            return None
        decision = limiter.check(client_ip(request), DEVICE_SCOPE)
        if decision.allowed:
            return None
        return _error(
            429,
            "AUTH_RATE_LIMITED",
            "Too many failed attempts; retry later",
            **{"Retry-After": str(retry_after_seconds(decision.retry_after_ms))},
        )

    async def _failed(request: Request) -> None:
        if limiter is None:
            return
        decision = limiter.record_failure(client_ip(request), DEVICE_SCOPE)
        if decision.delay_s > 0:
            await asyncio.sleep(decision.delay_s)

    def _passed(request: Request) -> None:
        if limiter is not None:
            limiter.record_success(client_ip(request), DEVICE_SCOPE)

    async def session_begin(request: Request) -> JSONResponse:
        rp = _party(request)
        if isinstance(rp, JSONResponse):
            return rp
        challenge, expires_at = get_webauthn_challenges().mint()
        return JSONResponse(
            {"challenge": _b64url(challenge), "rpId": rp.rp_id, "expiresAt": expires_at},
            headers={"Cache-Control": "no-store"},
        )

    async def enroll_complete(request: Request) -> JSONResponse:
        rp = _party(request)
        if isinstance(rp, JSONResponse):
            return rp
        if (locked := _locked(request)) is not None:
            return locked
        body = await _body(request)
        if body is None:
            return _error(400, "INVALID_REQUEST", "Expected a small JSON object.")
        pubkey = _b64decode(body.get("pubkey"), max_chars=1024)
        client_data = _b64decode(body.get("clientDataJSON"), max_chars=8192)
        challenge = _b64decode(body.get("challenge"), max_chars=128)
        if pubkey is None or import_passkey(pubkey) is None:
            return _error(
                400,
                "devices.key_format",
                "This browser's passkey is neither a P-256 nor an RSA key. Use a platform passkey "
                "(Face ID, Touch ID, Windows Hello, a phone).",
            )
        if (
            client_data is None
            or challenge is None
            or not verify_webauthn_registration(client_data, challenge=challenge, rp=rp)
            or not get_webauthn_challenges().spend(challenge)
        ):
            return _error(
                400,
                "devices.challenge_invalid",
                "That took too long, or the passkey was made for another page. Try again.",
            )
        registry = get_device_registry()
        credential_id = body.get("credentialId")

        def pairable() -> None:
            registry.check_pairable(pubkey, "webauthn", credential_id)

        # Whether this passkey can be paired is asked once the code has
        # matched and before it is spent: a passkey that cannot be (already
        # paired, the list full, the vault locked) does not cost the owner
        # another trip to the gateway's machine for a new code.
        try:
            owner_label = get_pairing_codes().redeem(body.get("code"), before_spending=pairable)
            if owner_label is None:
                await _failed(request)
                return _error(
                    403,
                    "devices.code_invalid",
                    "That pairing code is wrong, used or expired. Ask for a new one on the "
                    "gateway's machine (`agentos devices pair`).",
                )
            # The name the owner gave the code is the device's name; the
            # browser names itself only when the owner gave none.
            own_label = body.get("label")
            device = registry.add(
                label=owner_label or (own_label if isinstance(own_label, str) else "") or "Browser",
                pubkey=pubkey,
                key_format="webauthn",
                credential_id=credential_id,
            )
        except DevicePairingError as exc:
            return _error(400 if exc.code == "devices.key_format" else 409, exc.code, str(exc))
        except DeviceRegistryLockedError as exc:
            return _error(409, "devices.vault_locked", str(exc))
        except DeviceRegistryWriteError as exc:
            return _error(500, "devices.not_saved", str(exc))
        _passed(request)
        return JSONResponse(
            {
                **_credential(device),
                "deviceId": device.device_id,
                "label": device.label,
                "gatewayId": registry.gateway_id(),
                "epoch": registry.epoch,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def session_complete(request: Request) -> JSONResponse:
        rp = _party(request)
        if isinstance(rp, JSONResponse):
            return rp
        if (locked := _locked(request)) is not None:
            return locked
        body = await _body(request)
        if body is None:
            return _error(400, "INVALID_REQUEST", "Expected a small JSON object.")
        challenge = _b64decode(body.get("challenge"), max_chars=128)
        authenticator_data = _b64decode(body.get("authenticatorData"), max_chars=2048)
        client_data = _b64decode(body.get("clientDataJSON"), max_chars=8192)
        signature = _b64decode(body.get("signature"), max_chars=MAX_ASSERTION_SIGNATURE_CHARS)
        registry = get_device_registry()
        found = None
        # The challenge is spent whatever the assertion turns out to be.
        if (
            challenge is not None
            and authenticator_data is not None
            and client_data is not None
            and signature is not None
            and get_webauthn_challenges().spend(challenge)
        ):
            found = registry.verify_passkey(
                body.get("credentialId"),
                authenticator_data=authenticator_data,
                client_data_json=client_data,
                signature=signature,
                challenge=challenge,
                rp=rp,
            )
        if found and config.auth.mode == "token":
            presented = extract_http_token(request)
            # A rotated credential cannot be recovered with the shared token.
            if found[0].token_generation or not token_matches(presented, config.auth.token):
                if not token_matches(
                    presented, found[0].token(config.auth.token, registry.gateway_id())
                ):
                    found = None
        if found is None:
            await _failed(request)
            log.warning("devices.passkey_refused", client_ip=client_ip(request))
            return _error(
                401,
                "devices.assertion_invalid",
                "That passkey is not paired with this gateway, or it did not confirm it is "
                "you. Pair this browser again if it was revoked.",
            )
        _passed(request)
        device, _standing = found
        value, expires_at = registry.sessions.mint(device.device_id)
        response = JSONResponse(
            {
                **_credential(device),
                "deviceId": device.device_id,
                "label": device.label,
                "expiresAt": expires_at,
            },
            headers={"Cache-Control": "no-store"},
        )
        response.headers.append(
            "Set-Cookie", device_cookie_header(value, max_age_s=SESSION_MAX_MS // 1000)
        )
        return response

    async def session_end(request: Request) -> JSONResponse:
        # Ending a session only takes access away: whoever holds the cookie may.
        value = _cookie_value(request.headers.get("cookie"), DEVICE_COOKIE)
        ended = get_device_registry().sessions.revoke(value) if value else False
        if value:
            # Signing out locks every chat this session unlocked.
            from agentos.gateway.chat_unlock import announce, get_chat_unlocks

            announce(get_chat_unlocks().end_device_session(session_digest(value)), config)
        response = JSONResponse({"ended": ended}, headers={"Cache-Control": "no-store"})
        response.headers.append("Set-Cookie", device_cookie_header("", max_age_s=0))
        return response

    return [
        Route("/api/v1/devices/session/begin", session_begin, methods=["POST"]),
        Route("/api/v1/devices/enroll/complete", enroll_complete, methods=["POST"]),
        Route("/api/v1/devices/session/complete", session_complete, methods=["POST"]),
        Route("/api/v1/devices/session/end", session_end, methods=["POST"]),
    ]


__all__ = ["DEVICE_SCOPE", "device_pairing_routes"]
