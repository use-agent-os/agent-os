"""A browser pairs a passkey, signs in with it, and is admitted on a cookie."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import hashlib
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
import websockets
from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC, RSA
from Crypto.Signature import DSS, pkcs1_15

from agentos.gateway import devices as devices_mod
from agentos.gateway.agent_surface import get_agent_surface
from agentos.gateway.app import create_gateway_app
from agentos.gateway.config import AuthConfig, DevicesConfig, GatewayConfig
from agentos.gateway.devices import (
    DEVICE_COOKIE,
    DEVICE_SESSION_HEADER,
    DevicePairingError,
    WebAuthnChallenges,
    cookie_request_allowed,
    get_device_registry,
    get_pairing_codes,
    get_webauthn_challenges,
    passkey_synced,
    presented_device_session,
    relying_party,
    verify_webauthn_assertion,
    verify_webauthn_registration,
)
from agentos.gateway.protocol import MAX_PAYLOAD_BYTES
from agentos.gateway.rpc.device_classes import DEVICE_METHOD_CLASSES
from agentos.gateway.ws_transport import GatewayWebSocketProtocol
from tests.test_gateway.test_devices import _REMOTE, _TOKEN, _call, _connect, _free_port, _Vault

ORIGIN = "https://box.tail1234.ts.net"
RP_ID = "box.tail1234.ts.net"
#: Another node of the same tailnet: same site as the gateway, another origin.
NEIGHBOUR = "https://laptop.tail1234.ts.net"

UP, UV, BE, BS = 0x01, 0x04, 0x08, 0x10


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class Passkey:
    """What a platform authenticator holds, and the two answers it gives."""

    def __init__(self) -> None:
        self._key = ECC.generate(curve="P-256")
        self.spki = self._key.public_key().export_key(format="DER")
        self.credential_id = _b64url(os.urandom(20))

    def sign(self, signed: bytes) -> bytes:
        return DSS.new(self._key, "fips-186-3", encoding="der").sign(SHA256.new(signed))

    def client_data(self, kind: str, challenge: bytes, origin: str, **extra: Any) -> bytes:
        return json.dumps(
            {"type": kind, "challenge": _b64url(challenge), "origin": origin, **extra}
        ).encode("utf-8")

    def assertion(
        self,
        challenge: bytes,
        *,
        origin: str = ORIGIN,
        rp_id: str = RP_ID,
        flags: int = UP | UV | BE | BS,
        kind: str = "webauthn.get",
        **extra: Any,
    ) -> dict[str, bytes]:
        authenticator_data = hashlib.sha256(rp_id.encode()).digest() + bytes([flags]) + b"\0" * 4
        client_data = self.client_data(kind, challenge, origin, **extra)
        signed = authenticator_data + hashlib.sha256(client_data).digest()
        signature = self.sign(signed)
        return {
            "authenticator_data": authenticator_data,
            "client_data_json": client_data,
            "signature": signature,
        }


@functools.cache
def _rsa_key(bits: int = 2048, e: int = 65537) -> RSA.RsaKey:
    """One RSA key per shape for the whole run: making one is slow."""
    return RSA.generate(bits, e=e)


class RsaPasskey(Passkey):
    """What Windows Hello holds where it has no ES256: an RS256 key."""

    def __init__(self, key: RSA.RsaKey | None = None) -> None:
        super().__init__()
        self._rsa = key or _rsa_key()
        self.spki = self._rsa.public_key().export_key(format="DER")

    def sign(self, signed: bytes) -> bytes:
        return pkcs1_15.new(self._rsa).sign(SHA256.new(signed))


def _config(**gateway: Any) -> GatewayConfig:
    config = GatewayConfig(
        auth=AuthConfig(mode="token", token=_TOKEN, devices=DevicesConfig(mode="required"))
    )
    config.gateway.public_origin = gateway.get("public_origin", ORIGIN)
    config.control_ui.allowed_origins = list(gateway.get("allowed_origins", []))
    return config


@pytest.fixture
def rp() -> devices_mod.RelyingParty:
    found = relying_party(_config())
    assert found is not None
    return found


# ── The relying party ────────────────────────────────────────────────────────


def test_browsers_pair_only_at_a_declared_https_origin() -> None:
    assert relying_party(_config(public_origin="")) is None
    assert relying_party(_config(public_origin="http://box.tail1234.ts.net")) is None
    rp = relying_party(
        _config(
            allowed_origins=[
                "https://console.box.tail1234.ts.net",
                NEIGHBOUR,
                "http://box.tail1234.ts.net",
            ]
        )
    )
    assert rp is not None and rp.rp_id == RP_ID
    assert rp.allows(ORIGIN) and rp.allows(ORIGIN + "/")
    assert rp.allows("https://console.box.tail1234.ts.net")
    # Another host cannot use this RP ID, and a browser would refuse it anyway.
    assert not rp.allows(NEIGHBOUR)
    assert not rp.allows("http://box.tail1234.ts.net")
    assert not rp.allows("") and not rp.allows(None) and not rp.allows("null")


# ── The assertion ────────────────────────────────────────────────────────────


def test_a_passkey_assertion_is_verified(rp: devices_mod.RelyingParty) -> None:
    passkey = Passkey()
    challenge = os.urandom(32)
    flags = verify_webauthn_assertion(
        passkey.spki, challenge=challenge, rp=rp, **passkey.assertion(challenge)
    )
    assert flags == UP | UV | BE | BS
    assert passkey_synced(flags) is True
    assert passkey_synced(UP | UV) is False and passkey_synced(UP | UV | BE) is False


@pytest.mark.parametrize(
    "change",
    [
        {"origin": NEIGHBOUR},
        {"origin": "http://box.tail1234.ts.net"},
        {"rp_id": "laptop.tail1234.ts.net"},
        {"flags": UP},  # present, not verified
        {"flags": UV},  # verified, not present
        {"kind": "webauthn.create"},
        {"crossOrigin": True},
        {"topOrigin": "https://evil.example"},
    ],
)
def test_an_assertion_from_elsewhere_or_without_the_person_is_refused(
    rp: devices_mod.RelyingParty, change: dict[str, Any]
) -> None:
    passkey = Passkey()
    challenge = os.urandom(32)
    answer = passkey.assertion(challenge, **change)
    assert verify_webauthn_assertion(passkey.spki, challenge=challenge, rp=rp, **answer) is None


def test_an_assertion_binds_its_challenge_its_key_and_every_byte(
    rp: devices_mod.RelyingParty,
) -> None:
    passkey = Passkey()
    challenge = os.urandom(32)
    answer = passkey.assertion(challenge)

    def check(spki: bytes = passkey.spki, used: bytes = challenge, **over: bytes) -> int | None:
        return verify_webauthn_assertion(spki, challenge=used, rp=rp, **{**answer, **over})

    assert check() is not None
    assert check(used=os.urandom(32)) is None
    assert check(spki=Passkey().spki) is None
    data = bytearray(answer["authenticator_data"])
    data[-1] ^= 1  # the counter is signed too
    assert check(authenticator_data=bytes(data)) is None
    assert check(client_data_json=answer["client_data_json"] + b" ") is None
    assert check(signature=answer["signature"][:-1]) is None
    assert check(signature=b"\x30\x06\x02\x01\x01\x02\x01\x01") is None
    assert check(client_data_json=b"not json") is None
    assert check(authenticator_data=b"short") is None
    # A raw SEC1 point is the other key format, never a passkey.
    assert check(spki=b"\x04" + b"\x01" * 64) is None


def test_an_rs256_assertion_is_verified_and_binds_every_byte(
    rp: devices_mod.RelyingParty,
) -> None:
    """Windows Hello without ES256 (no usable TPM, or before 11 22H2)."""
    passkey = RsaPasskey()
    challenge = os.urandom(32)
    answer = passkey.assertion(challenge)

    def check(spki: bytes = passkey.spki, used: bytes = challenge, **over: bytes) -> int | None:
        return verify_webauthn_assertion(spki, challenge=used, rp=rp, **{**answer, **over})

    assert check() == UP | UV | BE | BS
    assert check(used=os.urandom(32)) is None
    data = bytearray(answer["authenticator_data"])
    data[-1] ^= 1
    assert check(authenticator_data=bytes(data)) is None
    assert check(signature=answer["signature"][:-1]) is None
    assert check(signature=bytes(256)) is None
    present_only = passkey.assertion(challenge, flags=UP)
    assert check(**present_only) is None
    # The key's type decides the algorithm: neither kind's answer passes for the other's.
    other = Passkey()
    assert check(spki=other.spki) is None
    assert check(signature=other.assertion(challenge)["signature"]) is None


def test_an_rsa_passkey_is_taken_only_at_a_sound_size_and_exponent() -> None:
    key = _rsa_key()
    assert devices_mod.import_passkey(key.public_key().export_key(format="DER")) is not None
    assert devices_mod.import_passkey(key.export_key(format="DER")) is None  # a private key

    def spki(bits: int, e: int = 65537) -> bytes:
        modulus = (1 << (bits - 1)) | 1
        return RSA.construct((modulus, e), consistency_check=False).export_key(format="DER")

    assert devices_mod.import_passkey(spki(4096)) is not None
    assert devices_mod.import_passkey(spki(1024)) is None
    assert devices_mod.import_passkey(spki(4104)) is None
    assert devices_mod.import_passkey(spki(2048, e=3)) is None


def test_a_registration_is_held_to_its_page_and_challenge(rp: devices_mod.RelyingParty) -> None:
    passkey = Passkey()
    challenge = os.urandom(32)
    good = passkey.client_data("webauthn.create", challenge, ORIGIN)
    assert verify_webauthn_registration(good, challenge=challenge, rp=rp)
    assert not verify_webauthn_registration(good, challenge=os.urandom(32), rp=rp)
    elsewhere = passkey.client_data("webauthn.create", challenge, NEIGHBOUR)
    assert not verify_webauthn_registration(elsewhere, challenge=challenge, rp=rp)
    as_get = passkey.client_data("webauthn.get", challenge, ORIGIN)
    assert not verify_webauthn_registration(as_get, challenge=challenge, rp=rp)


def test_a_challenge_is_good_once_and_for_two_minutes() -> None:
    now = [1_000_000]
    store = WebAuthnChallenges(clock_ms=lambda: now[0])
    first, expires = store.mint()
    assert expires == now[0] + 120_000
    assert store.spend(first) is True
    assert store.spend(first) is False
    late, _ = store.mint()
    now[0] += 120_000
    assert store.spend(late) is False
    assert store.spend(os.urandom(32)) is False and store.spend("text") is False
    # Never more than a fixed number wait at once: the oldest goes first.
    minted = [store.mint()[0] for _ in range(devices_mod.MAX_WEBAUTHN_CHALLENGES + 1)]
    assert store.spend(minted[0]) is False and store.spend(minted[-1]) is True


# ── The cookie ───────────────────────────────────────────────────────────────


def test_a_cookie_counts_only_from_one_of_the_gateways_own_pages() -> None:
    config = _config()
    cookie = {"cookie": f"theme=dark; {DEVICE_COOKIE}=abc"}
    assert cookie_request_allowed({"origin": ORIGIN}, config)
    # Same site (the tailnet), another origin: SameSite would have let it through.
    assert not cookie_request_allowed({"origin": NEIGHBOUR}, config)
    assert not cookie_request_allowed(
        {"origin": NEIGHBOUR, "sec-fetch-site": "same-origin"}, config
    )
    # A same-origin GET carries no Origin; the browser says so itself.
    assert cookie_request_allowed({"sec-fetch-site": "same-origin"}, config)
    assert not cookie_request_allowed({"sec-fetch-site": "same-site"}, config)
    assert not cookie_request_allowed({"sec-fetch-site": "cross-site"}, config)
    # Neither header: not a browser page of ours, and nothing else holds the cookie.
    assert not cookie_request_allowed({}, config)
    assert not cookie_request_allowed({"origin": ORIGIN}, _config(public_origin=""))

    assert presented_device_session({**cookie, "origin": ORIGIN}, config) == "abc"
    assert presented_device_session(cookie, config) is None
    assert presented_device_session({**cookie, "origin": NEIGHBOUR}, config) is None
    # The header is a bearer value a script holds: no Origin rule (CLI, desktop).
    assert presented_device_session({DEVICE_SESSION_HEADER: "hdr"}, config) == "hdr"
    assert presented_device_session({DEVICE_SESSION_HEADER: "hdr", **cookie}, config) == "hdr"
    # Two cookies of the name is somebody else's cookie in the jar: neither counts.
    twice = {"cookie": f"{DEVICE_COOKIE}=abc; {DEVICE_COOKIE}=def", "origin": ORIGIN}
    assert presented_device_session(twice, config) is None


# ── The registry ─────────────────────────────────────────────────────────────


def test_a_passkey_is_a_device_found_by_its_credential_id(
    tmp_path: Path, rp: devices_mod.RelyingParty
) -> None:
    registry = devices_mod.DeviceRegistry(
        path=tmp_path / "wallets" / "devices.json", seal_key=_Vault()
    )
    passkey = Passkey()
    with pytest.raises(ValueError, match="credential id"):
        registry.add(label="phone", pubkey=passkey.spki, key_format="webauthn")
    with pytest.raises(ValueError, match="SubjectPublicKeyInfo"):
        registry.add(
            label="phone", pubkey=b"\x04" + b"\x01" * 64, key_format="webauthn", credential_id="AA"
        )
    device = registry.add(
        label="phone",
        pubkey=passkey.spki,
        key_format="webauthn",
        credential_id=passkey.credential_id,
    )
    assert device.view()["keyFormat"] == "webauthn" and device.view()["synced"] is None
    assert registry.by_credential(passkey.credential_id) is device
    assert registry.by_credential(_b64url(os.urandom(20))) is None
    # It cannot answer the handshake challenge a raw key signs.
    assert registry.verify_connect({"deviceId": device.device_id, "signature": "AA"}, "n") is None

    challenge = os.urandom(32)
    found = registry.verify_passkey(
        passkey.credential_id, challenge=challenge, rp=rp, **passkey.assertion(challenge)
    )
    assert found is not None and found[0] is device and found[1] == "verified"
    assert device.view()["synced"] is True

    # The file still verifies after a restart: the credential id is sealed, the flag is not.
    again = devices_mod.DeviceRegistry(
        path=tmp_path / "wallets" / "devices.json", seal_key=_Vault()
    )
    assert again.state() == "verified"
    reloaded = again.by_credential(passkey.credential_id)
    assert reloaded is not None and reloaded.synced is True

    registry.revoke(device.device_id)
    answer = passkey.assertion(challenge)
    assert (
        registry.verify_passkey(passkey.credential_id, challenge=challenge, rp=rp, **answer) is None
    )


def test_a_credential_id_changed_in_the_file_fails_the_seal(tmp_path: Path) -> None:
    path = tmp_path / "wallets" / "devices.json"
    registry = devices_mod.DeviceRegistry(path=path, seal_key=_Vault())
    passkey = Passkey()
    registry.add(
        label="phone",
        pubkey=passkey.spki,
        key_format="webauthn",
        credential_id=passkey.credential_id,
    )
    body = json.loads(path.read_text())
    body["devices"][0]["credential_id"] = _b64url(os.urandom(20))
    path.write_text(json.dumps(body))
    assert devices_mod.DeviceRegistry(path=path, seal_key=_Vault()).state() == "tampered"


# ── End to end ───────────────────────────────────────────────────────────────


@pytest.fixture
def registry(tmp_path: Path) -> Any:
    registry = get_device_registry()
    registry.reset()
    registry.configure(path=tmp_path / "wallets" / "devices.json", seal_key=_Vault())
    get_agent_surface().reset()
    get_pairing_codes().reset()
    get_webauthn_challenges().reset()
    yield registry
    registry.reset()
    get_pairing_codes().reset()
    get_agent_surface().reset()
    get_webauthn_challenges().reset()


@contextlib.asynccontextmanager
async def _gateway(config: GatewayConfig) -> AsyncIterator[str]:
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            create_gateway_app(config),
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="off",
            ws=GatewayWebSocketProtocol,
            ws_max_size=MAX_PAYLOAD_BYTES,
            proxy_headers=False,
        )
    )
    setattr(server, "capture_signals", contextlib.nullcontext)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


#: A browser page of the gateway, reached through the proxy that serves it.
_PAGE = {**_REMOTE, "Origin": ORIGIN, "Authorization": f"Bearer {_TOKEN}", "Host": RP_ID}


async def _post(client: httpx.AsyncClient, path: str, body: dict[str, Any], **headers: str) -> Any:
    return await client.post(f"/api/v1/devices/{path}", json=body, headers={**_PAGE, **headers})


async def _pair(
    client: httpx.AsyncClient, passkey: Passkey, code: str, label: str = "Phone"
) -> httpx.Response:
    begun = (await _post(client, "session/begin", {})).json()
    assert begun["rpId"] == RP_ID
    challenge = base64.urlsafe_b64decode(begun["challenge"] + "==")
    return await _post(
        client,
        "enroll/complete",
        {
            "code": code,
            "pubkey": _b64url(passkey.spki),
            "credentialId": passkey.credential_id,
            "challenge": begun["challenge"],
            "clientDataJSON": _b64url(passkey.client_data("webauthn.create", challenge, ORIGIN)),
            "label": label,
        },
    )


async def _sign_in(client: httpx.AsyncClient, passkey: Passkey, **change: Any) -> httpx.Response:
    begun = (await _post(client, "session/begin", {})).json()
    challenge = base64.urlsafe_b64decode(begun["challenge"] + "==")
    answer = passkey.assertion(challenge, **change)
    return await _post(
        client,
        "session/complete",
        {
            "credentialId": passkey.credential_id,
            "challenge": begun["challenge"],
            "authenticatorData": _b64url(answer["authenticator_data"]),
            "clientDataJSON": _b64url(answer["client_data_json"]),
            "signature": _b64url(answer["signature"]),
        },
    )


def _cookie(response: httpx.Response) -> str:
    header = response.headers["set-cookie"]
    assert header.startswith(f"{DEVICE_COOKIE}=")
    return header.split(";", 1)[0]


async def test_a_phone_pairs_signs_in_and_is_admitted_on_its_cookie(registry: Any) -> None:
    passkey = Passkey()
    async with _gateway(_config()) as host, httpx.AsyncClient(base_url=f"http://{host}") as client:
        # Before pairing: the token alone reads nothing.
        refused = await client.get("/api/config", headers=_PAGE)
        assert refused.status_code == 401 and refused.json()["code"] == "DEVICE_REQUIRED"

        code, _ = get_pairing_codes().mint("phone")
        paired = await _pair(client, passkey, code)
        assert paired.status_code == 200, paired.text
        assert "set-cookie" not in paired.headers  # pairing is not signing in
        device_id = paired.json()["deviceId"]
        assert registry.get(device_id).key_format == "webauthn"

        signed_in = await _sign_in(client, passkey)
        assert signed_in.status_code == 200, signed_in.text
        header = signed_in.headers["set-cookie"]
        for attribute in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/"):
            assert attribute in header
        assert "Domain" not in header
        cookie = _cookie(signed_in)
        assert cookie.split("=", 1)[1] not in signed_in.text  # only ever in the cookie

        page = {**_PAGE, "Cookie": cookie}
        assert (await client.get("/api/config", headers=page)).status_code == 200
        # A same-origin GET sends no Origin; the browser's own header stands in.
        no_origin = {k: v for k, v in page.items() if k != "Origin"}
        same = await client.get(
            "/api/config", headers={**no_origin, "Sec-Fetch-Site": "same-origin"}
        )
        assert same.status_code == 200
        # The cookie with nothing saying where the request comes from.
        bare = await client.get("/api/config", headers=no_origin)
        assert bare.status_code == 401 and bare.json()["code"] == "DEVICE_REQUIRED"
        # Another node of the tailnet: same-site, so the browser did send the cookie.
        other = await client.get("/api/config", headers={**page, "Origin": NEIGHBOUR})
        assert other.status_code in (401, 403)
        cross = await client.get(
            "/api/config", headers={**no_origin, "Sec-Fetch-Site": "same-site"}
        )
        assert cross.status_code == 401

        # The same cookie opens the socket, as a browser session.
        ws_headers = {**_REMOTE, "Origin": ORIGIN, "Cookie": cookie, "Host": RP_ID}
        async with websockets.connect(f"ws://{host}/ws", additional_headers=ws_headers) as ws:
            _challenge, hello = await _connect(ws)
            assert hello["type"] == "hello-ok", hello
            assert hello["auth"]["devices"]["enroll"] is False
            assert hello["auth"]["devices"]["via"] == "device_session"
            assert hello["auth"]["devices"]["deviceId"] == device_id
            listed = await _call(ws, "devices.list")
            assert listed["ok"] is True, listed
            (row,) = listed["payload"]["devices"]
            assert (
                row["current"] is True and row["keyFormat"] == "webauthn" and row["synced"] is True
            )
            # What spends or reveals asks the passkey for that request (PR 3c verifies it).
            unlock = await _call(ws, "wallet.unlock", {"password": "pw"})
            assert unlock["ok"] is False
            assert unlock["error"]["code"] == "device.signature_required"

        # Over HTTP too, the session alone approves nothing and elevates nothing.
        approve = await client.post(
            "/api/approvals/resolve", json={"id": "apr-1", "approved": True}, headers=page
        )
        assert approve.status_code >= 400 and "signed by this device" in approve.json()["error"]
        elevate = await client.post(
            "/api/elevated-mode",
            json={"sessionKey": "agent:main:web:1", "permissionMode": "bypass"},
            headers=page,
        )
        assert elevate.status_code == 403
        assert elevate.json()["code"] == "device.signature_required"

        # From a neighbour's page the socket gets the pairing surface at most.
        neighbour = {**_REMOTE, "Origin": NEIGHBOUR, "Cookie": cookie, "Host": RP_ID}
        with contextlib.suppress(websockets.exceptions.WebSocketException):
            async with websockets.connect(f"ws://{host}/ws", additional_headers=neighbour) as ws:
                _challenge, hello = await _connect(ws)
                assert hello.get("type") != "hello-ok" or (
                    hello["auth"]["devices"]["enroll"] is True
                )

        # The session never goes above the owner's mode (Auto, the default)
        # by itself, over any door: the mode route, a tool run outside a
        # turn. At or below it, the choice is its own.
        raised = await client.post(
            "/api/elevated-mode",
            json={"sessionKey": "agent:main:main", "permissionMode": "bypass"},
            headers=page,
        )
        assert raised.status_code == 403, raised.text
        assert raised.json()["code"] == "device.signature_required"
        older = await client.post(
            "/api/elevated-mode",
            json={"sessionKey": "agent:main:main", "mode": "full"},
            headers=page,
        )
        assert older.status_code == 403
        lowered = await client.post(
            "/api/elevated-mode",
            json={"sessionKey": "agent:main:main", "permissionMode": "default"},
            headers=page,
        )
        assert lowered.status_code == 200, lowered.text
        for body in ({"permissionMode": "ask"}, {"mode": "on"}, {"permissionMode": "auto"}):
            chosen = await client.post(
                "/api/elevated-mode", json={"sessionKey": "agent:main:main", **body}, headers=page
            )
            assert chosen.status_code == 200, (body, chosen.text)
        tool = await client.post(
            "/api/v1/tools/invoke", json={"tool": "read_file", "args": {}}, headers=page
        )
        assert tool.status_code == 403, tool.text

        ended = await _post(client, "session/end", {}, Cookie=cookie)
        assert ended.json() == {"ended": True}
        assert "Max-Age=0" in ended.headers["set-cookie"]
        gone = await client.get("/api/config", headers=page)
        assert gone.status_code == 401


async def test_a_browser_session_raising_the_mode_answers_nothing_that_waits(
    registry: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a gateway set to Bypass the session may pick Bypass, but not approve by it."""
    from agentos.application import approval_queue as approval_queue_mod
    from agentos.application.approval_queue import ApprovalQueue

    queue = ApprovalQueue(db_path=str(tmp_path / "approvals.sqlite"))
    monkeypatch.setattr(approval_queue_mod, "_queue", queue)
    config = _config()
    config.permissions.mode = "bypass"
    session_key = "agent:main:telegram:dm:42"
    passkey = Passkey()
    try:
        async with (
            _gateway(config) as host,
            httpx.AsyncClient(base_url=f"http://{host}") as client,
        ):
            code, _ = get_pairing_codes().mint("phone")
            assert (await _pair(client, passkey, code)).status_code == 200
            page = {**_PAGE, "Cookie": _cookie(await _sign_in(client, passkey))}
            waiting = queue.request("exec", {"sessionKey": session_key, "command": "rm -rf ~/x"})
            raised = await client.post(
                "/api/elevated-mode",
                json={"sessionKey": session_key, "permissionMode": "bypass"},
                headers=page,
            )
            assert raised.status_code == 200, raised.text
            assert raised.json()["permissionMode"] == "bypass"
            assert raised.json()["resolvedPending"] == 0
            assert [row["id"] for row in queue.list_pending("exec")] == [waiting]
    finally:
        queue.close()


async def test_pairing_and_signing_in_refuse_what_is_not_theirs(registry: Any) -> None:
    passkey = Passkey()
    async with _gateway(_config()) as host, httpx.AsyncClient(base_url=f"http://{host}") as client:
        # No gateway token: these routes are behind it like the rest of /api.
        no_token = {k: v for k, v in _PAGE.items() if k != "Authorization"}
        assert (
            await client.post("/api/v1/devices/session/begin", json={}, headers=no_token)
        ).status_code == 401
        # Not one of the gateway's pages.
        elsewhere = await _post(client, "session/begin", {}, Origin=NEIGHBOUR)
        assert elsewhere.status_code == 403
        # An agent's token beside the gateway's.
        agent = await _post(client, "session/begin", {}, **{"x-agentos-agent-token": "t"})
        assert agent.status_code == 403 and agent.json()["code"] == "devices.operator_required"

        # A wrong code pairs nothing, and the challenge it rode on is spent.
        get_pairing_codes().mint("phone")
        wrong = await _pair(client, passkey, "AAAAAAAA")
        assert wrong.status_code == 403 and wrong.json()["code"] == "devices.code_invalid"
        assert registry.list() == []

        code, _ = get_pairing_codes().mint("phone")
        # A challenge this gateway never gave.
        made_up = os.urandom(32)
        forged = await _post(
            client,
            "enroll/complete",
            {
                "code": code,
                "pubkey": _b64url(passkey.spki),
                "credentialId": passkey.credential_id,
                "challenge": _b64url(made_up),
                "clientDataJSON": _b64url(passkey.client_data("webauthn.create", made_up, ORIGIN)),
            },
        )
        assert forged.status_code == 400 and forged.json()["code"] == "devices.challenge_invalid"
        assert (await _pair(client, passkey, code)).status_code == 200
        # The code is spent.
        assert (await _pair(client, Passkey(), code)).status_code == 403

        # A passkey nobody paired, and a paired one answering for another page.
        stranger = await _sign_in(client, Passkey())
        assert stranger.status_code == 401 and "set-cookie" not in stranger.headers
        assert stranger.json()["code"] == "devices.assertion_invalid"
        assert (await _sign_in(client, passkey, origin=NEIGHBOUR)).status_code == 401
        assert (await _sign_in(client, passkey, flags=UP)).status_code == 401
        assert (await _sign_in(client, passkey)).status_code == 200


async def test_a_passkey_that_cannot_be_paired_does_not_spend_the_code(registry: Any) -> None:
    passkey = Passkey()
    async with _gateway(_config()) as host, httpx.AsyncClient(base_url=f"http://{host}") as client:
        code, _ = get_pairing_codes().mint("Mum's phone")
        first = await _pair(client, passkey, code, label="Phone")
        # The name the owner gave the code is the device's, not the browser's.
        assert first.status_code == 200 and first.json()["label"] == "Mum's phone"

        code, _ = get_pairing_codes().mint("")
        again = await _pair(client, passkey, code)
        assert again.status_code == 409 and again.json()["code"] == "devices.already_paired"
        # Another key under a credential id that already names a device.
        twin = Passkey()
        twin.credential_id = passkey.credential_id
        shadow = await _pair(client, twin, code)
        assert shadow.status_code == 409 and shadow.json()["code"] == "devices.already_paired"
        nameless = Passkey()
        nameless.credential_id = ""
        assert (await _pair(client, nameless, code)).json()["code"] == "devices.key_format"
        assert len(registry.list()) == 1
        # None of that spent the code, and with no name from the owner the
        # browser's own is used.
        assert get_pairing_codes().live()
        second = await _pair(client, Passkey(), code, label="Tablet")
        assert second.status_code == 200 and second.json()["label"] == "Tablet"
        assert not get_pairing_codes().live()
        # A name that is not text is no name.
        code, _ = get_pairing_codes().mint("")
        unnamed = Passkey()
        third = await _pair(client, unnamed, code, label={"a": 1})  # type: ignore[arg-type]
        assert third.status_code == 200 and third.json()["label"] == "Browser"
        # A revoked passkey is told what a passkey can do about it, not the CLI's flag.
        registry.revoke(third.json()["deviceId"])
        with pytest.raises(DevicePairingError) as revoked:
            registry.check_pairable(unnamed.spki, "webauthn", "another-credential")
        assert revoked.value.code == "devices.key_revoked"
        assert "password manager" in str(revoked.value) and "--new-key" not in str(revoked.value)

        # The passkey still signs in as the one device its credential id names.
        signed_in = await _sign_in(client, passkey)
        assert signed_in.status_code == 200
        assert signed_in.json()["deviceId"] == first.json()["deviceId"]


async def test_an_rsa_passkey_pairs_and_signs_in_over_http(registry: Any) -> None:
    """Its key and signature are several times a P-256 one's: the routes' limits let them by."""
    passkey = RsaPasskey()
    async with _gateway(_config()) as host, httpx.AsyncClient(base_url=f"http://{host}") as client:
        code, _ = get_pairing_codes().mint("Windows PC")
        paired = await _pair(client, passkey, code)
        assert paired.status_code == 200, paired.text
        signed_in = await _sign_in(client, passkey)
        assert signed_in.status_code == 200, signed_in.text
        assert signed_in.json()["deviceId"] == paired.json()["deviceId"]
    # It is read back from the file whole.
    again = devices_mod.DeviceRegistry(path=registry._file(), seal_key=_Vault())
    assert again.state() == "verified"
    reloaded = again.by_credential(passkey.credential_id)
    assert reloaded is not None and reloaded.pubkey == passkey.spki


async def test_ending_a_browsers_sessions_closes_the_socket_that_rode_on_one(
    registry: Any,
) -> None:
    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.auth import AccessContext
    from agentos.gateway.chat_unlock import get_chat_unlocks
    from agentos.gateway.rpc import RpcContext
    from agentos.gateway.rpc_devices import _devices_session_revoke

    passkey = Passkey()
    owner = RpcContext(
        conn_id="owner",
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via="desktop",
        ),
    )
    async with _gateway(_config()) as host, httpx.AsyncClient(base_url=f"http://{host}") as client:
        code, _ = get_pairing_codes().mint("phone")
        device_id = (await _pair(client, passkey, code)).json()["deviceId"]
        cookie = _cookie(await _sign_in(client, passkey))
        page = {**_PAGE, "Cookie": cookie}
        assert (await client.get("/api/config", headers=page)).status_code == 200
        ws_headers = {**_REMOTE, "Origin": ORIGIN, "Cookie": cookie, "Host": RP_ID}
        async with websockets.connect(f"ws://{host}/ws", additional_headers=ws_headers) as ws:
            _challenge, hello = await _connect(ws)
            assert hello["auth"]["devices"]["via"] == "device_session", hello
            # The browser's session is not the proof for ending the device's sessions.
            refused = await _call(ws, "devices.session.revoke", {"deviceId": device_id})
            assert refused["ok"] is False, refused
            assert refused["error"]["code"] == "devices.proof_required", refused
            assert (await client.get("/api/config", headers=page)).status_code == 200
            digest = devices_mod.session_digest(cookie.split("=", 1)[1])
            unlocks = get_chat_unlocks()
            unlocks._unlocks[(device_id, digest, "agent:main:main")] = object()  # type: ignore[assignment]
            try:
                ended = await _devices_session_revoke({"deviceId": device_id}, owner)
                assert ended == {"deviceId": device_id, "ended": 1}
                # A chat that session unlocked is locked again.
                assert not [key for key in unlocks._unlocks if key[0] == device_id]
            finally:
                unlocks._unlocks.clear()
            # The socket that came in on the session goes with it.
            with pytest.raises(websockets.ConnectionClosed):
                while True:
                    await asyncio.wait_for(ws.recv(), timeout=5)
        gone = await client.get("/api/config", headers=page)
        assert gone.status_code == 401 and gone.json()["code"] == "DEVICE_REQUIRED"
        async with websockets.connect(f"ws://{host}/ws", additional_headers=ws_headers) as ws:
            _challenge, hello = await _connect(ws)
            # The ended session opens no socket as the device any more.
            assert hello["auth"]["devices"].get("via") != "device_session", hello
        # The passkey is still paired: signing in again is all it takes.
        assert registry.get(device_id) is not None
        again = await _sign_in(client, passkey)
        assert again.status_code == 200, again.text
        back = {**_PAGE, "Cookie": _cookie(again)}
        assert (await client.get("/api/config", headers=back)).status_code == 200


async def test_a_socket_takes_a_session_only_from_a_passkeys_cookie(registry: Any) -> None:
    """A desktop or CLI device's session is for HTTP; a socket has it prove its key."""
    from Crypto.PublicKey import ECC as _ECC

    key = _ECC.generate(curve="P-256")
    raw = key.public_key().export_key(format="SEC1", compress=False)
    device = registry.add(label="Laptop", pubkey=raw)
    value, _ = registry.sessions.mint(device.device_id)
    async with _gateway(_config()) as host:
        for headers in (
            {"Cookie": f"{DEVICE_COOKIE}={value}"},
            {devices_mod.DEVICE_SESSION_HEADER: value},
        ):
            ws_headers = {**_REMOTE, "Origin": ORIGIN, "Host": RP_ID, **headers}
            async with websockets.connect(f"ws://{host}/ws", additional_headers=ws_headers) as ws:
                _challenge, hello = await _connect(ws)
                # The token alone: the pairing surface, nothing else.
                assert hello["type"] == "hello-ok", hello
                assert hello["auth"]["devices"]["enroll"] is True


def test_every_http_route_under_api_is_classed_for_a_browser_session() -> None:
    from starlette.routing import Route

    from agentos.gateway.rpc.device_classes import HTTP_ROUTE_CLASSES, http_route_refusal

    app = create_gateway_app(_config())
    served = {
        route.path
        for route in app.router.routes
        if isinstance(route, Route) and (route.path == "/api" or route.path.startswith("/api/"))
    }
    assert served == set(HTTP_ROUTE_CLASSES), (
        "class every /api route for a browser session in "
        "gateway/rpc/device_classes.py: HTTP_ROUTE_CLASSES"
    )
    # A session by itself raises no permission mode and runs no tool.
    assert HTTP_ROUTE_CLASSES["/api/elevated-mode"] == "signed"
    assert HTTP_ROUTE_CLASSES["/api/v1/tools/invoke"] == "signed"
    for route, route_class in HTTP_ROUTE_CLASSES.items():
        refused = http_route_refusal(route, "device_session") is not None
        assert refused == (route_class == "signed"), route
        # The table is about browser sessions and no other connection.
        assert http_route_refusal(route, "device") is None
        assert http_route_refusal(route, None) is None
    assert http_route_refusal("/api/new-thing", "device_session") is not None


def test_a_browser_session_asks_for_no_turn_above_the_owners_mode() -> None:
    from types import SimpleNamespace

    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.rpc_sessions import _trusted_elevated_hint
    from agentos.permissions import within_owner_mode

    def ctx(via: str | None, mode: str, signed: Any = None) -> Any:
        access = SimpleNamespace(
            admitted=True,
            surface=ConnectionSurface.CONTROL,
            operator_via=via,
            agent=None,
        )
        config = SimpleNamespace(permissions=SimpleNamespace(mode=mode))
        return SimpleNamespace(access=access, signed=signed, config=config)

    ask, auto, bypass = {"permissionMode": "ask"}, {"permissionMode": "auto"}, {"elevated": "full"}
    # The owner's mode is Auto: Ask and Auto are the browser's to pick, Bypass is not.
    assert _trusted_elevated_hint(ctx("device_session", "auto"), ask) == "on"
    assert _trusted_elevated_hint(ctx("device_session", "auto"), {"elevated": "on"}) == "on"
    assert _trusted_elevated_hint(ctx("device_session", "auto"), auto) == "bypass"
    assert _trusted_elevated_hint(ctx("device_session", "auto"), bypass) is None
    assert (
        _trusted_elevated_hint(ctx("device_session", "auto"), {"permissionMode": "bypass"}) is None
    )
    # The owner's mode is Ask: nothing above it.
    assert _trusted_elevated_hint(ctx("device_session", "ask"), ask) == "on"
    assert _trusted_elevated_hint(ctx("device_session", "ask"), auto) is None
    assert _trusted_elevated_hint(ctx("device_session", "ask"), bypass) is None
    # The owner's mode is Bypass: everything is at or below it.
    assert _trusted_elevated_hint(ctx("device_session", "bypass"), bypass) == "full"
    # Signed, or a key that signed its handshake: as any operator.
    assert _trusted_elevated_hint(ctx("device_session", "ask", signed=object()), bypass) == "full"
    for hint in (ask, auto, bypass):
        assert _trusted_elevated_hint(ctx("device", "ask"), hint) is not None

    # The rule itself, as the route and the hint both ask it.
    config = SimpleNamespace(permissions=SimpleNamespace(mode="auto"))
    assert within_owner_mode(None, config) and within_owner_mode("on", config)
    assert within_owner_mode("bypass", config) and not within_owner_mode("full", config)
    assert not within_owner_mode("nonsense", config)
    # An older config that asked for the sandbox posture has no mode to be within.
    legacy = SimpleNamespace(permissions=SimpleNamespace(mode=None, default_mode="off"))
    assert within_owner_mode(None, legacy) and not within_owner_mode("on", legacy)


async def test_a_gateway_set_to_ask_lets_a_browser_raise_nothing(
    registry: Any,  # noqa: ARG001 (the fixture resets the registry)
) -> None:
    config = _config()
    config.permissions.mode = "ask"
    async with _gateway(config) as host, httpx.AsyncClient(base_url=f"http://{host}") as client:
        passkey = Passkey()
        code, _ = get_pairing_codes().mint("phone")
        assert (await _pair(client, passkey, code)).status_code == 200
        page = {**_PAGE, "Cookie": _cookie(await _sign_in(client, passkey))}
        for body, status in (
            ({"permissionMode": "ask"}, 200),
            ({"permissionMode": "default"}, 200),
            ({"permissionMode": "auto"}, 403),
            ({"mode": "bypass"}, 403),
            ({"permissionMode": "bypass"}, 403),
        ):
            answer = await client.post(
                "/api/elevated-mode", json={"sessionKey": "agent:main:main", **body}, headers=page
            )
            assert answer.status_code == status, (body, answer.text)


async def test_a_gateway_with_no_public_origin_pairs_no_browser(registry: Any) -> None:
    config = _config(public_origin="")
    async with _gateway(config) as host, httpx.AsyncClient(base_url=f"http://{host}") as client:
        answer = await client.post(
            "/api/v1/devices/session/begin",
            json={},
            headers={**_REMOTE, "Authorization": f"Bearer {_TOKEN}"},
        )
        assert answer.status_code == 409 and answer.json()["code"] == "devices.web_unavailable"


def test_a_browser_session_reads_and_stops_and_signs_for_the_rest() -> None:
    table = DEVICE_METHOD_CLASSES["device_session"]
    for method in (
        "chat.send",
        "config.get",
        "config.patch.safe",
        "trading.portfolio",
        "trading.orders.reject",
        "trading.dca.pause",
        "trading.trigger.stop",
        "wallet.lock",
        "wallet.status",
    ):
        assert table[method] == "session", method
    for method in (
        "config.patch",
        "config.set",
        "devices.pair.mint",
        "env.reveal",
        "env.set",
        "exec.approval.resolve",
        "secrets.resolve",
        "sessions.patch",
        "trading.orders.approve",
        "trading.swap",
        "trading.send",
        "trading.sync",
        "trading.tokens.hide",
        "wallet.unlock",
        "wallet.export",
        "wallet.setup",
    ):
        assert table[method] == "signed", method
    # Every trading and wallet write is signed, whatever else changes in the table.
    safe = ("reject", "pause", "stop", "lock")
    desktop = DEVICE_METHOD_CLASSES["device"]
    for method, method_class in table.items():
        if desktop[method] == "signed":
            assert method_class == "signed", method
        if method.startswith(("trading.", "wallet.")) and method_class == "session":
            leaf = method.rsplit(".", 1)[1]
            assert leaf in safe or leaf in _READ_LEAVES, method
    assert {m for m, c in table.items() if c == "refused"} == {
        "devices.enroll.complete",
        "devices.pair.approve",
        "devices.pair.list",
        "devices.revoke",
        "devices.pair.reject",
        "devices.pair.request",
        "devices.token.revoke",
        "devices.token.rotate",
        # A node answers on a connection its device's key signed, never a session.
        "node.invoke.result",
        "node.pair.approve",
        "plugins.call",
    }


#: The last word of every trading/wallet method a browser session may call unsigned
#: that is not the safe direction: all of them read.
_READ_LEAVES = frozenset(
    {
        "balances",
        "batch",
        "book",
        "chart",
        "decode",
        "get",
        "history",
        "limits",
        "list",
        "markets",
        "network",
        "pool",
        "portfolio",
        "position",
        "positions",
        "quote",
        "ranges",
        "resolve",
        "routes",
        "search",
        "status",
        "wait",
    }
)


async def test_phone_uses_only_a_pairing_code_then_its_own_credential(registry, monkeypatch):
    phone = Passkey()
    async with _gateway(_config()) as host, httpx.AsyncClient(base_url=f"http://{host}") as client:
        code, _ = get_pairing_codes().mint("phone")
        monkeypatch.setitem(_PAGE, "Authorization", "Bearer pair:" + code)
        paired = await _pair(client, phone, code)
        assert paired.status_code == 200, paired.text
        token = paired.json()["device_token"]
        assert token.startswith("pk1_")
        monkeypatch.setitem(_PAGE, "Authorization", "Bearer " + token)
        assert (await client.get("/api/config", headers=_PAGE)).status_code == 401
        signed = await _sign_in(client, phone)
        assert signed.status_code == 200, signed.text
        assert signed.json()["device_token"] == token
        cookie = _cookie(signed)
        assert (
            await client.get("/api/config", headers={**_PAGE, "Cookie": cookie})
        ).status_code == 200
        headers = {**_REMOTE, "Origin": ORIGIN, "Host": RP_ID}
        for has_cookie in (True, False):
            async with websockets.connect(
                f"ws://{host}/ws",
                additional_headers={**headers, "Cookie": cookie if has_cookie else ""},
            ) as ws:
                _, hello = await _connect(ws, {"token": token})
                assert hello["auth"]["devices"]["enroll"] is not has_cookie
                if has_cookie:
                    assert hello["auth"]["devices"]["via"] == "device_session"
        registry.change_token(paired.json()["deviceId"], revoke=True)
        assert (await _post(client, "session/begin", {})).status_code == 401
