"""RPC for paired devices (``gateway.devices``): pairing codes, the list, sessions."""

from __future__ import annotations

import contextlib
from typing import Any

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import agent_binding
from agentos.gateway.devices import (
    DEVICE_SESSION_HEADER,
    DevicePairingError,
    DeviceRegistryLockedError,
    DeviceRegistryWriteError,
    _b64decode,
    get_device_registry,
    get_pairing_codes,
)
from agentos.gateway.rpc.device_classes import DEVICE_VIAS
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher

_dispatcher = get_dispatcher()

#: Proofs that came from the gateway's own machine. The token from another
#: machine alone never changes who the devices are.
_HOST_PROOFS = frozenset({"desktop", "file", "proof"})


def _require_host_operator(ctx: RpcContext, what: str, *, device: bool = False) -> str:
    """The proof of the operator on the gateway's own machine, or a refusal.

    The desktop app's spawn secret is only ever on this machine. The operator
    file and a console proof can be carried elsewhere, so they count only on
    a connection that came from this machine with no proxy in between.

    With *device*, a paired device whose own key signed the connection
    counts too. The dispatcher has already held it to the method's class
    (``rpc.device_classes``): a signature on the request for ``signed``.
    """
    access = ctx.access
    via = access.operator_via
    allowed = _HOST_PROOFS | ({"device"} if device else set())
    if (
        not access.admitted
        or access.surface is not ConnectionSurface.CONTROL
        or agent_binding(ctx) is not None
        or via not in allowed
        or (via in ("file", "proof") and access.local is not True)
    ):
        raise RpcHandlerError(
            "devices.operator_required",
            f"{what} is for the gateway's owner, on the machine that runs the gateway: "
            "use the desktop app there, or `agentos devices` in your own terminal.",
        )
    return str(via)


def _vault() -> Any:
    try:
        from agentos.trading import get_trading_service

        return get_trading_service().vault
    except Exception as exc:  # noqa: BLE001 - no trading service: no vault to ask
        raise RpcHandlerError(
            "devices.vault_required", "Set up the wallet vault before pairing a device."
        ) from exc


_VAULT_LOCKED = (
    "The vault is locked, and the list of devices is sealed with its key. Unlock it "
    "first: `agentos wallet unlock` in your own terminal, or Unlock on the desktop "
    "app's Trading page."
)
_VAULT_LATCHED = (
    "You locked the vault, and the list of devices is sealed with its key. Unlock it "
    "first: `agentos wallet unlock` in your own terminal, or Unlock on the desktop "
    "app's Trading page."
)


async def _open_vault(ctx: RpcContext, vault: Any, password: str | None) -> None:
    """Open a vault that is only not open *yet*, instead of sending the owner off to do it.

    After a restart the vault stays shut until something needs it: an ``auto``
    vault opens from its stored password on first use, and a ``manual`` one
    waits for the password. Pairing is such a use. The stored password is
    tried first; failing that, *password* (the vault password the owner just
    typed for this request, already verified) opens it, exactly as
    ``wallet.unlock`` would. A vault the owner locked on purpose stays locked:
    pairing a device is no reason to lift that.
    """
    if vault.ledger_seal_key() is not None:
        return
    if getattr(vault, "operator_locked", False):
        raise RpcHandlerError("devices.vault_locked", _VAULT_LATCHED)
    opened = False
    try_auto = getattr(vault, "try_auto_unlock", None)
    if callable(try_auto):
        opened = bool(try_auto())
    if not opened and password:
        try:
            vault.unlock(password)
        except Exception as exc:  # noqa: BLE001 - whatever the vault says, it stays shut
            raise RpcHandlerError("devices.vault_locked", _VAULT_LOCKED) from exc
        opened = True
    if not opened:
        return
    from agentos.gateway.devices import devices_required

    if devices_required(ctx.config):
        from agentos.gateway.websocket import settle_devices

        with contextlib.suppress(Exception):
            settle_devices()
    with contextlib.suppress(Exception):
        from agentos.trading import get_trading_service

        await get_trading_service()._emit("trading.changed", {"reason": "wallet"})


@_dispatcher.method("devices.pair.mint")
async def _devices_pair_mint(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """A pairing code for one new device, shown to the owner on the gateway's machine.

    The desktop app that spawned the gateway proved a secret no other process
    holds, and needs nothing more. Any other proof from this machine (the
    operator file, a console session) is one a process on the host could have
    read, so the vault password is asked on top, and only from a connection
    that came from this machine with no proxy in between: without it,
    whoever can read ``operator.secret`` could pair a device that outranks
    the file it was read from.
    """
    body = params if isinstance(params, dict) else {}
    await _authorize_pairing(ctx, body, allow_device=True)
    code, ttl_s = get_pairing_codes().mint(body.get("label"))
    return {"code": code, "expiresInMs": int(ttl_s * 1000)}


async def _authorize_pairing(ctx: RpcContext, body: dict, *, allow_device: bool) -> None:
    via = _require_host_operator(ctx, "Pairing a device", device=allow_device)
    vault = _vault()
    password: str | None = None
    if via == "device":
        # The request itself is signed by a paired key (the dispatcher checked
        # it): that is a stronger proof than a password typed into a session.
        if ctx.signed is None:
            raise RpcHandlerError(
                "device.signature_required", "Pairing a device needs a signed request."
            )
    elif via != "desktop":
        password = body.get("password")
        if not isinstance(password, str) or not password:
            raise RpcHandlerError(
                "devices.password_required", "The vault password is needed to pair a device."
            )
        try:
            vault.verify_password(password)
        except Exception as exc:  # noqa: BLE001 - whatever the vault says, the answer is no
            raise RpcHandlerError("devices.password_wrong", "Wrong vault password.") from exc
    await _open_vault(ctx, vault, password if via not in ("desktop", "device") else None)
    if get_device_registry().state() != "verified" or vault.ledger_seal_key() is None:
        raise RpcHandlerError("devices.vault_locked", _VAULT_LOCKED)


@_dispatcher.method("devices.pair.request", audiences=frozenset({ConnectionSurface.ENROLL}))
async def _devices_pair_request(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Queue a public key only. No access, pairing or live code changes here."""
    binding = agent_binding(ctx)
    if not ctx.access.credential_verified or (binding is not None and binding.recognized):
        raise RpcHandlerError(
            "devices.operator_required", "Request pairing with the gateway token."
        )
    body = params or {}
    key = _b64decode(body.get("pubkey"))
    label = body.get("label", "")
    if not isinstance(label, str):
        raise ValueError("label must be text")
    try:
        return get_pairing_codes().request(key or b"", label)
    except DevicePairingError as exc:
        raise RpcHandlerError(exc.code, str(exc)) from exc


@_dispatcher.method("devices.pair.list")
async def _devices_pair_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    _require_host_operator(ctx, "Listing pairing requests")
    return {"requests": get_pairing_codes().pending()}


def _request_id(params: dict | None) -> str:
    request_id = (params or {}).get("requestId")
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("requestId is required")
    return request_id


@_dispatcher.method("devices.pair.reject")
async def _devices_pair_reject(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    _require_host_operator(ctx, "Rejecting a pairing request")
    request_id = _request_id(params)
    try:
        get_pairing_codes().decide(request_id, approve=False)
    except DevicePairingError as exc:
        raise RpcHandlerError(exc.code, str(exc)) from exc
    return {"rejected": request_id}


@_dispatcher.method("devices.pair.approve")
async def _devices_pair_approve(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    request_id = _request_id(params)
    await _authorize_pairing(ctx, params or {}, allow_device=False)
    # Resolve only after the vault check: expiry and a competing decision still win.
    try:
        issued = get_pairing_codes().decide(request_id, approve=True)
    except DevicePairingError as exc:
        raise RpcHandlerError(exc.code, str(exc)) from exc
    assert issued is not None
    code, ttl_s = issued
    return {"code": code, "expiresInMs": int(ttl_s * 1000)}


@_dispatcher.method(
    "devices.enroll.complete",
    audiences=frozenset({ConnectionSurface.CONTROL, ConnectionSurface.ENROLL}),
)
async def _devices_enroll_complete(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Spend a pairing code: the caller's public key becomes a paired device.

    A connection waiting to be paired may redeem a code here. The code is
    the proof; who is asking does not matter, which is also why an agent's
    connection is refused outright instead of being asked for one.
    """
    body = params if isinstance(params, dict) else {}
    binding = agent_binding(ctx)
    if binding is not None and binding.recognized:
        raise RpcHandlerError("devices.operator_required", "An agent cannot pair a device.")
    key_format = body.get("keyFormat") or "p256-raw"
    if key_format != "p256-raw":
        raise RpcHandlerError("devices.key_format", "Only p256-raw keys can be paired.")
    pubkey = _b64decode(body.get("pubkey"))
    if pubkey is None:
        raise RpcHandlerError(
            "devices.key_format", "pubkey must be 65 bytes of uncompressed P-256, base64."
        )
    registry = get_device_registry()

    # Everything that could refuse this key is checked once the code has
    # matched and before it is spent. Not earlier: a wrong code is still a
    # counted guess, and what is wrong with a key is not told to a caller
    # who holds no code.
    def pairable() -> None:
        registry.check_pairable(pubkey)

    try:
        owner_label = get_pairing_codes().redeem(
            body.get("code"), pubkey=pubkey, before_spending=pairable
        )
        if owner_label is None:
            raise RpcHandlerError(
                "devices.code_invalid",
                "That pairing code is wrong, used or expired. Ask for a new one on the "
                "gateway's machine (`agentos devices pair`).",
            )
        # The owner's name for the device wins: the list of devices is what
        # they read to decide which one to revoke.
        device = registry.add(label=owner_label or body.get("label") or "Device", pubkey=pubkey)
    except DevicePairingError as exc:
        raise RpcHandlerError(exc.code, str(exc)) from exc
    except DeviceRegistryLockedError as exc:
        raise RpcHandlerError("devices.vault_locked", str(exc)) from exc
    except DeviceRegistryWriteError as exc:
        raise RpcHandlerError("devices.not_saved", str(exc)) from exc
    auth = getattr(ctx.config, "auth", None)
    token = (
        device.token(auth.token, registry.gateway_id())
        if auth is not None and auth.mode == "token"
        else None
    )
    return {
        **({"device_token": token} if token else {}),
        "deviceId": device.device_id,
        "label": device.label,
        "gatewayId": registry.gateway_id(),
        "epoch": registry.epoch,
    }


@_dispatcher.method("devices.list")
async def _devices_list(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if agent_binding(ctx) is not None or not ctx.access.operator_via:
        raise RpcHandlerError(
            "devices.operator_required", "Listing paired devices is for the gateway's owner."
        )
    registry = get_device_registry()
    return {
        "devices": registry.list(current=ctx.access.device_id),
        "epoch": registry.epoch,
        "state": registry.state(),
    }


@_dispatcher.method("devices.revoke")
async def _devices_revoke(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """End a device: its sessions and its open connections go with it. Works vault-locked."""
    from agentos.gateway.websocket import revoke_device

    body = params if isinstance(params, dict) else {}
    # No signature asked of a paired device: revoking only ever takes access away.
    via = _require_host_operator(ctx, "Revoking a device", device=True)
    device_id = body.get("deviceId")
    if not isinstance(device_id, str) or not device_id:
        raise ValueError("deviceId is required")
    if via == "device" and (not ctx.access.device_signed or ctx.access.device_id != device_id):
        raise RpcHandlerError("devices.operator_required", "A device can unpair only itself.")
    outcome = await revoke_device(device_id)
    if outcome is None:
        raise RpcHandlerError("devices.unknown", f"No paired device {device_id!r}.")
    if outcome == "not_persisted":
        raise RpcHandlerError(
            "devices.revoke_not_persisted",
            f"Device {device_id} is cut off now, but the paired-devices file could not be "
            "written: it will be paired again when the gateway restarts. Fix the file's "
            "permissions on the gateway's machine and revoke it again.",
        )
    return {"revoked": device_id, "epoch": get_device_registry().epoch}


def _change_token(params: dict | None, ctx: RpcContext, *, revoke: bool) -> dict[str, Any]:
    from agentos.gateway.websocket import disconnect_device_credentials

    _require_host_operator(ctx, "Changing a device token")
    device_id = (params or {}).get("deviceId")
    if not isinstance(device_id, str) or not device_id:
        raise ValueError("deviceId is required")
    auth = ctx.config.auth
    if auth.mode != "token" or not auth.token:
        raise RpcHandlerError("devices.token_required", "This gateway does not use tokens.")
    registry = get_device_registry()
    try:
        device = registry.change_token(device_id, revoke=revoke)
    except DevicePairingError as exc:
        raise RpcHandlerError(exc.code, str(exc)) from exc
    except DeviceRegistryLockedError as exc:
        raise RpcHandlerError("devices.vault_locked", _VAULT_LOCKED) from exc
    except DeviceRegistryWriteError as exc:
        raise RpcHandlerError("devices.not_saved", str(exc)) from exc
    disconnect_device_credentials(device_id)
    result: dict[str, Any] = {"deviceId": device_id, "epoch": registry.epoch}
    if not revoke:
        result["device_token"] = device.token(auth.token, registry.gateway_id())
    return result


@_dispatcher.method("devices.token.rotate")
async def _devices_token_rotate(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    return _change_token(params, ctx, revoke=False)


@_dispatcher.method("devices.token.revoke")
async def _devices_token_revoke(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    return _change_token(params, ctx, revoke=True)


@_dispatcher.method("devices.challenge")
async def _devices_challenge(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """A nonce for this device to sign one request for ``method`` with.

    One use, 120 seconds, bound to the device and the method. The client
    builds the statement from what comes back, so it signs the gateway's id
    and its own device id as the gateway knows them. A browser also gets its
    passkey's ``credentialId`` and the ``rpId`` to ask the passkey with.
    ``statementVersion`` names the statement form taken, so a client newer
    or older than the gateway can say so before it signs.
    """
    from agentos.gateway.signed_requests import STATEMENT_VERSION, get_challenge_store

    body = params if isinstance(params, dict) else {}
    access = ctx.access
    if access.operator_via not in ("device", "device_session") or not access.device_id:
        raise RpcHandlerError(
            "devices.proof_required", "Only a paired device's connection signs requests."
        )
    method = body.get("method")
    if not isinstance(method, str) or _dispatcher.get_entry(method) is None:
        raise ValueError("method must name an RPC method")
    registry = get_device_registry()
    if registry.standing(access.device_id) is None:
        raise RpcHandlerError("device.revoked", "This device is no longer paired.")
    device = registry.get(access.device_id)
    passkey: dict[str, Any] = {}
    if device is not None and device.key_format == "webauthn":
        from agentos.gateway.devices import relying_party

        rp = relying_party(ctx.config)
        if rp is None:
            raise RpcHandlerError(
                "devices.web_unavailable",
                "This gateway has no https [gateway] public_origin, so a passkey cannot sign.",
            )
        passkey = {"credentialId": device.credential_id, "rpId": rp.rp_id}
    nonce, expires_at = get_challenge_store().mint(access.device_id, method)
    return {
        "nonce": nonce,
        "expiresAt": expires_at,
        "gatewayId": registry.gateway_id(),
        "deviceId": access.device_id,
        "method": method,
        "statementVersion": STATEMENT_VERSION,
        **passkey,
    }


@_dispatcher.method("devices.session.create")
async def _devices_session_create(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """A bearer session for the device that signed this connection.

    A plain HTTP request cannot answer a challenge, so a device that proved
    its key on the WebSocket takes a session here and sends it in the
    ``x-agentos-device-session`` header (uploads, the HTTP RPC). Only a
    connection whose own key signed the handshake gets one: not an agent's
    connection, not a local one, and not a connection that is itself riding
    on a session, which could otherwise outlive a session's longest life by
    trading each one for the next.
    """
    access = ctx.access
    if access.operator_via != "device" or not access.device_id or not access.device_signed:
        raise RpcHandlerError(
            "devices.proof_required",
            "Only a connection a paired device signed can take a device session.",
        )
    registry = get_device_registry()
    if registry.standing(access.device_id) is None:
        raise RpcHandlerError("devices.unknown", "This device is no longer paired.")
    rotate = (params or {}).get("rotate", False)
    if not isinstance(rotate, bool):
        raise ValueError("rotate must be a boolean")
    session, expires_at = registry.sessions.mint(access.device_id, rotate=rotate)
    return {"session": session, "expiresAt": expires_at, "header": DEVICE_SESSION_HEADER}


@_dispatcher.method("devices.session.revoke")
async def _devices_session_revoke(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """End every bearer session of one paired device. The device stays paired.

    The owner on the gateway's own machine names any paired device
    (``deviceId``). A paired device ends only its own sessions, on a
    connection its own key signed: the proof ``devices.session.create`` asks,
    so what cannot make a session cannot end the others either. It need not
    name itself, and naming any other device is refused instead of being read
    as its own. A browser's session never reaches here
    (``rpc.device_classes``), and an agent's connection is refused whatever
    else it proved.

    The sessions end in one step (``websocket.end_device_sessions``). None
    left to end is not an error: ``ended`` is ``0``.
    """
    from agentos.gateway.websocket import end_device_sessions

    body = params if isinstance(params, dict) else {}
    access = ctx.access
    if agent_binding(ctx) is not None:
        raise RpcHandlerError(
            "devices.operator_required", "An agent cannot end a device's sessions."
        )
    named = body.get("deviceId")
    if access.operator_via in DEVICE_VIAS:
        if access.operator_via != "device" or not access.device_id or not access.device_signed:
            raise RpcHandlerError(
                "devices.proof_required",
                "Only a connection a paired device signed can end that device's sessions.",
            )
        if named is not None and (not isinstance(named, str) or not named):
            raise ValueError("deviceId must be a device id")
        if named is not None and named != access.device_id:
            raise RpcHandlerError(
                "devices.operator_required",
                "A paired device ends only its own sessions. Ending another device's is "
                "for the gateway's owner, on the machine that runs the gateway.",
            )
        device_id = access.device_id
    else:
        _require_host_operator(ctx, "Ending a device's sessions")
        if not isinstance(named, str) or not named:
            raise ValueError("deviceId is required")
        device_id = named
    ended = end_device_sessions(device_id)
    if ended is None:
        raise RpcHandlerError("devices.unknown", f"No paired device {device_id!r}.")
    return {"deviceId": device_id, "ended": ended}
