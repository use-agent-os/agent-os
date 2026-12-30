"""Paired devices: the keys that make a connection from another machine the operator's.

With ``[auth.devices] mode = "required"`` the gateway token alone no longer
makes a connection from another machine the operator's
(``gateway.agent_surface``, rule 4). The connection also has to prove a
**device key**: a P-256 key that never leaves the client, whose public half
this registry holds.

* **The copy in memory decides.** ``<agentos home>/wallets/devices.json``
  (0600) is read once, at boot, and written only when the gateway itself
  changes the registry. A device somebody writes into the file while the
  gateway runs is not a device.
* **The set of devices is MACed** with a key derived from the vault's ledger
  seal key (``Vault.ledger_seal_key``), so a process that can write the file
  but does not know the vault password cannot add a key of its own. The seal
  key exists only while the vault is unlocked:

  - a registry loaded while the vault is locked is *provisional*: its devices
    count like the on-disk operator file (an agent's exec window outranks
    them) until the first check after an unlock verifies the MAC;
  - a MAC that does not verify makes the registry *tampered*: no device is
    admitted, the sessions devices hold end, and ``trading.integrity.alert``
    is raised once (and sent again to each console that connects while the
    registry stays tampered). Connections a device opened while the registry was
    provisional are not left open: the dispatcher asks whether a device
    connection's device still stands before every call, the gateway asks
    before every frame it sends one, and ``gateway.websocket.settle_devices``
    cuts them off (and closes them in the background) at the first of those,
    the wallet unlock that finds the mismatch, or the next handshake,
    whichever way the vault was opened. This module never reaches into the
    connections itself.

* **Revoking always works**, vault locked or not: the device id goes on a
  revocation list (outside the MAC), the epoch goes up, and the device's
  sessions and connections end. The device leaves the MACed set the next time
  the gateway can seal it. The list is not sealed, so somebody who can write
  the file *and* restart the gateway while the vault has stayed locked since
  the revocation can take an entry off it again.
* **Device sessions** are what a proved connection exchanges its key for, so
  plain HTTP requests (uploads, the HTTP RPC) can show a bearer value instead
  of signing each one. Only a session's digest is kept, in memory: a gateway
  restart ends every session and the device asks for a new one. A browser
  chat's unlock (``gateway.chat_unlock``) is keyed by that digest and ends
  with the session.

The signature a device presents at connect covers
``b"agentos/device-connect/v1\\x00" + gateway_id + b"\\x00" + nonce``: the
gateway's own id, so a signature is of no use against another gateway, and
the nonce of this connection's ``connect.challenge``, so it is of no use
twice.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import structlog

from agentos.gateway.operator_proofs import clean_label
from agentos.paths import default_agentos_home

log = structlog.get_logger(__name__)

DEVICES_FILENAME = "wallets/devices.json"
CONNECT_CONTEXT = b"agentos/device-connect/v1\x00"
#: The header a device session travels in on plain HTTP requests.
DEVICE_SESSION_HEADER = "x-agentos-device-session"
#: A browser's device session. ``__Host-``: only this exact host, only over
#: TLS, never widened by a ``Domain``. The page's scripts cannot read it.
DEVICE_COOKIE = "__Host-agentos-device"
#: How long a WebAuthn challenge (pairing or signing in) stays good.
WEBAUTHN_CHALLENGE_TTL_MS = 120_000
MAX_WEBAUTHN_CHALLENGES = 256
KEY_FORMATS = ("p256-raw", "webauthn")
#: The RSA passkeys taken: what Windows Hello makes on a machine where it has
#: no ES256 (no usable TPM, or Windows before 11 22H2).
PASSKEY_RSA_BITS = (2048, 4096)
PASSKEY_RSA_EXPONENT = 65537
#: Base64 characters an assertion's signature may take: RSA-4096 is 684 padded.
MAX_ASSERTION_SIGNATURE_CHARS = 700
MAX_DEVICES = 32
#: A device session ends this long after it was last used...
SESSION_IDLE_MS = 12 * 60 * 60 * 1000
#: ...and this long after it was made, however often it is used.
SESSION_MAX_MS = 7 * 24 * 60 * 60 * 1000
MAX_SESSIONS = 256
_MAC_LABEL = b"agentos/devices/mac/v1"
_FILE_VERSION = 1

#: How far a device's proof goes. ``verified``: the registry's MAC checked
#: out. ``provisional``: the vault has been locked since boot, so nothing has
#: checked it yet.
type DeviceStanding = Literal["verified", "provisional"]
type RegistryState = Literal["verified", "provisional", "tampered"]
#: What :meth:`DeviceRegistry.revoke` did to a paired device.
type RevokeOutcome = Literal["revoked", "not_persisted"]


class DeviceRegistryLockedError(RuntimeError):
    """Adding a device needs the vault unlocked: the set is sealed with its key."""


class DeviceRegistryWriteError(RuntimeError):
    """The paired-devices file could not be written, so nothing was paired."""


class DevicePairingError(ValueError):
    """A key that cannot be paired. ``code`` is the RPC error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def p256_point_ok(pubkey: bytes) -> bool:
    """Whether *pubkey* is an uncompressed SEC1 point on P-256."""
    if len(pubkey) != 65 or pubkey[0] != 0x04:
        return False
    try:
        from Crypto.PublicKey import ECC

        ECC.import_key(pubkey, curve_name="P-256")
    except (ValueError, TypeError):
        return False
    return True


def default_devices_path(state_dir: Path | None = None) -> Path:
    root = Path(state_dir) if state_dir is not None else default_agentos_home()
    return root / DEVICES_FILENAME


def _b64decode(value: Any, *, max_chars: int = 512) -> bytes | None:
    """Base64 or base64url, padded or not; ``None`` for anything else."""
    if not isinstance(value, str) or not value or len(value) > max_chars:
        return None
    text = value.strip().replace("-", "+").replace("_", "/")
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None


def device_id_for(pubkey: bytes) -> str:
    """A device is named by its key: the first 16 hex of SHA-256(public key)."""
    return hashlib.sha256(pubkey).hexdigest()[:16]


def connect_message(gateway_id: str, nonce: str) -> bytes:
    """What a device signs to prove itself on one connection."""
    return CONNECT_CONTEXT + gateway_id.encode("utf-8") + b"\x00" + nonce.encode("utf-8")


def token_connect_message(
    gateway_id: str, nonce: str, device_id: str, token: str, client_id: str, platform: str
) -> bytes:
    fields = [gateway_id, nonce, device_id, client_id, "operator", token, platform]
    return b"agentos/device-connect/v2\0" + json.dumps(fields, separators=(",", ":")).encode()


def verify_p256(pubkey: bytes, message: bytes, signature: bytes) -> bool:
    """An ECDSA P-256 / SHA-256 signature, ``r || s`` (64 bytes), by a SEC1 uncompressed key."""
    if len(pubkey) != 65 or pubkey[0] != 0x04 or len(signature) != 64:
        return False
    try:
        from Crypto.Hash import SHA256
        from Crypto.PublicKey import ECC
        from Crypto.Signature import DSS

        key = ECC.import_key(pubkey, curve_name="P-256")
        DSS.new(key, "fips-186-3", encoding="binary").verify(SHA256.new(message), signature)
    except (ValueError, TypeError):
        return False
    return True


def import_passkey(spki_der: bytes) -> Any | None:
    """The P-256 or RSA key in a passkey's SubjectPublicKeyInfo DER, or ``None``.

    What ``AuthenticatorAttestationResponse.getPublicKey()`` hands the page:
    no CBOR to parse and no attestation to trust, the pairing code is what
    says this key is the owner's. The key's own type decides how its
    signatures are checked (ES256 or RS256), never what a request says.
    """
    # An RSA-4096 SubjectPublicKeyInfo is 550 bytes.
    if not isinstance(spki_der, bytes) or not 60 <= len(spki_der) <= 600:
        return None
    from Crypto.PublicKey import ECC, RSA

    try:
        key = ECC.import_key(spki_der)
    except (ValueError, TypeError, IndexError):
        pass
    else:
        if key.has_private() or key.curve not in ("NIST P-256", "p256", "P-256", "prime256v1"):
            return None
        return key
    try:
        rsa = RSA.import_key(spki_der)
    except (ValueError, TypeError, IndexError):
        return None
    low, high = PASSKEY_RSA_BITS
    if rsa.has_private() or not low <= rsa.size_in_bits() <= high or rsa.e != PASSKEY_RSA_EXPONENT:
        return None
    return rsa


#: Flags byte of WebAuthn authenticator data.
_FLAG_UP = 0x01  # a person was present
_FLAG_UV = 0x04  # and was verified (Face ID, fingerprint, PIN)
_FLAG_BE = 0x08  # the credential may be synced
_FLAG_BS = 0x10  # and currently is


@dataclass(frozen=True)
class RelyingParty:
    """Where passkeys of this gateway live: the RP ID and the origins that may use them."""

    rp_id: str
    origins: frozenset[tuple[str, str, int | None]]

    def allows(self, origin: Any) -> bool:
        from agentos.gateway.origin_policy import origin_key

        if not isinstance(origin, str) or not origin:
            return False
        key = origin_key(origin)
        return key is not None and key in self.origins


def relying_party(config: Any) -> RelyingParty | None:
    """The WebAuthn relying party of *config*, or ``None`` when browsers cannot pair.

    The RP ID is the host of ``[gateway] public_origin``, which must be
    ``https``: a passkey is bound to a name, and the gateway has to be told
    which name it is opened at. The origins are that one plus any
    ``control_ui.allowed_origins`` entry on the same host or under it; a
    browser refuses the RP ID from anywhere else.
    """
    from agentos.gateway.origin_policy import origin_key

    public = str(getattr(getattr(config, "gateway", None), "public_origin", "") or "").strip()
    key = origin_key(public) if public else None
    if key is None or key[0] != "https":
        return None
    rp_id = key[1]
    origins = {key}
    control_ui = getattr(config, "control_ui", None)
    for entry in getattr(control_ui, "allowed_origins", None) or []:
        other = origin_key(str(entry))
        if other is None or other[0] != "https":
            continue
        if other[1] == rp_id or other[1].endswith("." + rp_id):
            origins.add(other)
    return RelyingParty(rp_id=rp_id, origins=frozenset(origins))


def _client_data(client_data_json: bytes, *, kind: str, challenge: bytes, rp: RelyingParty) -> bool:
    """Whether ``clientDataJSON`` is *kind* for *challenge* from one of *rp*'s origins."""
    if not isinstance(client_data_json, bytes) or len(client_data_json) > 4096:
        return False
    try:
        data = json.loads(client_data_json.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False
    if not isinstance(data, dict) or data.get("type") != kind:
        return False
    if data.get("crossOrigin") is True or data.get("topOrigin") is not None:
        return False
    presented = _b64decode(data.get("challenge"), max_chars=1024)
    if presented is None or not hmac.compare_digest(presented, challenge):
        return False
    return rp.allows(data.get("origin"))


def clean_credential_id(value: Any) -> str | None:
    """A passkey's credential id as unpadded base64url, or ``None`` when it is not one."""
    raw = _b64decode(value, max_chars=1400)
    if raw is None or not 1 <= len(raw) <= 1023:
        return None
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def verify_webauthn_registration(client_data_json: bytes, *, challenge: bytes, rp: Any) -> bool:
    """A passkey's ``create()`` answered *challenge* at one of our origins.

    This does not prove the public key that comes with it (there is no
    attestation here); it keeps a pairing to a page of this gateway and a
    challenge this gateway just gave.
    """
    return _client_data(client_data_json, kind="webauthn.create", challenge=challenge, rp=rp)


def verify_webauthn_assertion(
    spki_der: bytes,
    *,
    authenticator_data: bytes,
    client_data_json: bytes,
    signature: bytes,
    challenge: bytes,
    rp: RelyingParty,
) -> int | None:
    """The flags byte of a valid passkey assertion over *challenge*, or ``None``.

    ES256 (DER) for a P-256 passkey, RS256 (PKCS#1 v1.5) for an RSA one, over
    ``authenticatorData || SHA-256(clientDataJSON)``. Checked: the client
    data's type, origin and challenge; the RP ID hash; that a person was
    present **and verified**. The signature counter is not read:
    a synced passkey reports zero.
    """
    key = import_passkey(spki_der)
    if key is None or not isinstance(authenticator_data, bytes) or not isinstance(signature, bytes):
        return None
    if not 37 <= len(authenticator_data) <= 1024 or not 8 <= len(signature) <= 512:
        return None
    if not _client_data(client_data_json, kind="webauthn.get", challenge=challenge, rp=rp):
        return None
    expected = hashlib.sha256(rp.rp_id.encode("utf-8")).digest()
    if not hmac.compare_digest(authenticator_data[:32], expected):
        return None
    flags = authenticator_data[32]
    if not flags & _FLAG_UP or not flags & _FLAG_UV:
        return None
    try:
        from Crypto.Hash import SHA256
        from Crypto.PublicKey import RSA
        from Crypto.Signature import DSS, pkcs1_15

        digest = SHA256.new(authenticator_data + hashlib.sha256(client_data_json).digest())
        if isinstance(key, RSA.RsaKey):
            pkcs1_15.new(key).verify(digest, signature)
        else:
            DSS.new(key, "fips-186-3", encoding="der").verify(digest, signature)
    except (ValueError, TypeError):
        return None
    return flags


def passkey_synced(flags: int | None) -> bool | None:
    """Whether authenticator-data *flags* say the passkey is backed up (synced)."""
    if flags is None:
        return None
    return bool(flags & _FLAG_BE) and bool(flags & _FLAG_BS)


class WebAuthnChallenges:
    """Challenges handed to a browser before it uses a passkey: one use, short-lived."""

    def __init__(self, *, clock_ms: Callable[[], int] | None = None) -> None:
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.Lock()
        self._live: dict[bytes, int] = {}

    def reset(self) -> None:
        with self._lock:
            self._live.clear()

    def mint(self) -> tuple[bytes, int]:
        value = secrets.token_bytes(32)
        now = self._clock_ms()
        with self._lock:
            for old in [c for c, at in self._live.items() if at <= now]:
                del self._live[old]
            while len(self._live) >= MAX_WEBAUTHN_CHALLENGES:
                del self._live[min(self._live, key=lambda c: self._live[c])]
            expires = now + WEBAUTHN_CHALLENGE_TTL_MS
            self._live[value] = expires
        return value, expires

    def spend(self, challenge: Any) -> bool:
        """Use *challenge* up; false when it was never given, was used, or is too old."""
        if not isinstance(challenge, bytes):
            return False
        with self._lock:
            expires = self._live.pop(challenge, None)
        return expires is not None and expires > self._clock_ms()


def _vault_seal_key() -> bytes | None:
    """The running gateway's ledger seal key; ``None`` while the vault is locked."""
    try:
        from agentos.trading import get_trading_service

        key = get_trading_service().vault.ledger_seal_key()
    except Exception:  # noqa: BLE001 - no service yet, no vault: nothing to seal with
        return None
    return key if isinstance(key, bytes) and key else None


@dataclass
class Device:
    device_id: str
    label: str
    pubkey: bytes
    key_format: str
    created_at: int
    last_used_at: int = 0
    #: A passkey's credential id (base64url): how a browser names it at sign-in.
    credential_id: str = ""
    #: A passkey's backup state as its last assertion reported it; ``None``
    #: until one did. Not sealed: the authenticator says it, and it can change.
    synced: bool | None = None

    # Empty for legacy pairings. Rotation changes only this device's credential.
    token_generation: str = ""

    def token(self, master: str | None, gateway_id: str) -> str | None:
        """Domain-separated Control credential. Never stored or included in list views."""
        if not master or self.token_generation == "revoked":
            return None
        fields = [
            gateway_id,
            self.device_id,
            self.pubkey.hex(),
            self.created_at,
            self.token_generation,
        ]
        payload = b"agentos/device-token/v1\0" + json.dumps(fields, separators=(",", ":")).encode()
        prefix = f"pk1_{self.device_id}_" if self.key_format == "webauthn" else "dt1_"
        return prefix + hmac.digest(master.encode(), payload, "sha256").hex()

    def sealed(self) -> dict[str, Any]:
        """The fields the MAC covers (``last_used_at`` and ``synced`` move on their own)."""
        fields: dict[str, Any] = {
            "device_id": self.device_id,
            "label": self.label,
            "pubkey": base64.b64encode(self.pubkey).decode("ascii"),
            "key_format": self.key_format,
            "created_at": self.created_at,
        }
        # Only a passkey has one, so a raw key's entry seals as it always did.
        if self.token_generation:
            fields["token_generation"] = self.token_generation
        if self.credential_id:
            fields["credential_id"] = self.credential_id
        return fields

    def view(self, *, current: bool = False) -> dict[str, Any]:
        return {
            "deviceId": self.device_id,
            "label": self.label,
            "keyFormat": self.key_format,
            "createdAt": self.created_at,
            "lastUsedAt": self.last_used_at or None,
            "current": current,
            "synced": self.synced if self.key_format == "webauthn" else None,
        }


class DeviceRegistry:
    """The devices of one gateway. Thread-safe; nothing here awaits."""

    def __init__(
        self,
        *,
        path: Path | None = None,
        seal_key: Callable[[], bytes | None] | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._path = path
        self._seal_key = seal_key or _vault_seal_key
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.RLock()
        self._devices: dict[str, Device] = {}
        self._revoked: dict[str, int] = {}
        self._epoch = 0
        self._gateway_id = ""
        self._mac: str | None = None
        self._state: RegistryState = "verified"
        self._loaded = False
        self._alert_pending = False
        self.sessions = DeviceSessionStore(clock_ms=self._clock_ms)

    # ── Setup ────────────────────────────────────────────────────────────────

    def configure(
        self,
        *,
        path: Path | None = None,
        seal_key: Callable[[], bytes | None] | None = None,
    ) -> None:
        with self._lock:
            if path is not None:
                self._path = path
            if seal_key is not None:
                self._seal_key = seal_key

    def reset(self) -> None:
        """Forget everything in memory (tests); the file is untouched."""
        with self._lock:
            self._devices.clear()
            self._revoked.clear()
            self._epoch = 0
            self._gateway_id = ""
            self._mac = None
            self._state = "verified"
            self._loaded = False
            self._alert_pending = False
            self._path = None
            self._seal_key = _vault_seal_key
            self.sessions.reset()

    def _file(self) -> Path:
        return self._path if self._path is not None else default_devices_path()

    def load(self) -> int:
        """Read the file, once (gateway boot); returns how many devices it holds.

        Later calls change nothing: what the file says after boot is not read.
        """
        with self._lock:
            if self._loaded:
                return len(self._devices)
            self._loaded = True
            try:
                raw = self._file().read_text(encoding="utf-8")
            except FileNotFoundError:
                return 0
            except OSError as exc:
                log.error("devices.unreadable", error=str(exc))
                self._tamper("unreadable")
                return 0
            try:
                self._read(json.loads(raw))
            except (ValueError, TypeError, KeyError) as exc:
                log.error("devices.malformed", error=str(exc))
                self._devices.clear()
                self._tamper("malformed")
                return 0
            # Nothing to check in an empty set; otherwise the MAC decides, now
            # if the vault is open and at the first check after an unlock if not.
            self._state = "provisional" if self._devices else "verified"
            self._check()
            return len(self._devices)

    def _read(self, data: Any) -> None:
        if not isinstance(data, dict) or data.get("version") != _FILE_VERSION:
            raise ValueError("unknown devices file version")
        self._gateway_id = str(data.get("gateway_id") or "")
        self._epoch = max(0, int(data.get("epoch") or 0))
        mac = data.get("mac")
        self._mac = mac if isinstance(mac, str) and mac else None
        self._revoked = {
            str(item["device_id"]): int(item.get("revoked_at") or 0)
            for item in data.get("revoked") or []
        }
        devices: dict[str, Device] = {}
        for item in data.get("devices") or []:
            pubkey = _b64decode(item["pubkey"], max_chars=1024)
            if pubkey is None or item.get("key_format") not in KEY_FORMATS:
                raise ValueError("malformed device entry")
            device = Device(
                device_id=str(item["device_id"]),
                label=str(item.get("label") or ""),
                pubkey=pubkey,
                key_format=str(item["key_format"]),
                created_at=int(item.get("created_at") or 0),
                last_used_at=int(item.get("last_used_at") or 0),
                credential_id=str(item.get("credential_id") or ""),
                token_generation=str(item.get("token_generation") or ""),
                synced=item["synced"] if isinstance(item.get("synced"), bool) else None,
            )
            if device.device_id != device_id_for(pubkey):
                raise ValueError("device id does not match its key")
            devices[device.device_id] = device
        self._devices = devices

    # ── The seal ─────────────────────────────────────────────────────────────

    def _compute_mac(self, seal_key: bytes) -> str:
        key = hmac.new(seal_key, _MAC_LABEL, hashlib.sha256).digest()
        body = json.dumps(
            {
                "gateway_id": self._gateway_id,
                "devices": [d.sealed() for _id, d in sorted(self._devices.items())],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hmac.new(key, body, hashlib.sha256).hexdigest()

    def _tamper(self, why: str) -> None:
        if self._state != "tampered":
            self._alert_pending = True
            log.error("devices.integrity_violation", reason=why, path=str(self._file()))
        self._state = "tampered"
        # No device stands any more, so none keeps a session either. Their
        # connections are ended by ``gateway.websocket.settle_devices``, which
        # also takes the alert.
        self.sessions.reset()

    def _check(self) -> None:
        """Verify a provisional registry as soon as the vault's key is there."""
        if self._state != "provisional":
            return
        seal_key = self._seal_key()
        if seal_key is None:
            return
        if self._mac is None or not hmac.compare_digest(self._mac, self._compute_mac(seal_key)):
            self._tamper("mac_mismatch")
            return
        self._state = "verified"
        # Revocations made while the vault was locked leave the sealed set now.
        if any(device_id in self._devices for device_id in self._revoked):
            for device_id in self._revoked:
                self._devices.pop(device_id, None)
            self._write(seal_key)

    def state(self) -> RegistryState:
        with self._lock:
            self.load()
            self._check()
            return self._state

    def take_alert(self) -> dict[str, Any] | None:
        """The integrity alert to broadcast, once, after the registry was found tampered."""
        with self._lock:
            if not self._alert_pending:
                return None
            self._alert_pending = False
            return self._alert()

    def standing_alert(self) -> dict[str, Any] | None:
        """That alert again, for a console that connects once it has been taken.

        ``None`` unless the registry is tampered; takes nothing, and asks the
        registry nothing new (:meth:`state` is where the check is made).
        """
        with self._lock:
            return self._alert() if self._state == "tampered" else None

    @staticmethod
    def _alert() -> dict[str, Any]:
        return {
            "kind": "devices",
            "id": DEVICES_FILENAME,
            "verdict": "mismatch",
            "wallet": None,
            "message": (
                "The paired-devices file was changed outside the gateway; no device "
                "is accepted. Check what can write the wallets directory, then pair "
                "the devices again."
            ),
        }

    # ── Reading ──────────────────────────────────────────────────────────────

    @property
    def epoch(self) -> int:
        with self._lock:
            self.load()
            return self._epoch

    def gateway_id(self) -> str:
        """This gateway's id, made (and written) the first time it is asked for."""
        with self._lock:
            self.load()
            if not self._gateway_id and self._state != "tampered":
                self._gateway_id = secrets.token_hex(16)
                self._write(self._seal_key())
            return self._gateway_id

    def get(self, device_id: Any) -> Device | None:
        with self._lock:
            self.load()
            if not isinstance(device_id, str) or device_id in self._revoked:
                return None
            return self._devices.get(device_id)

    def list(self, current: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            self.load()
            live = [d for d in self._devices.values() if d.device_id not in self._revoked]
            return [
                d.view(current=d.device_id == current)
                for d in sorted(live, key=lambda d: (d.created_at, d.device_id), reverse=True)
            ]

    def standing(self, device_id: Any) -> DeviceStanding | None:
        """How far *device_id*'s proof goes right now; ``None`` when it is no device."""
        with self._lock:
            state = self.state()
            if state == "tampered" or self.get(device_id) is None:
                return None
            return state

    def standing_pairing(self, device_id: Any) -> tuple[str, int, str] | None:
        """Which pairing of *device_id* stands right now; ``None`` when none does.

        The id is derived from the key, so a device paired again has the same
        one. What outlives a single call and rides on a device keeps this
        instead: a new pairing, or a rotated credential, is not the old one.
        """
        with self._lock:
            device = self.get(device_id) if self.standing(device_id) is not None else None
            if device is None:
                return None
            return device.device_id, device.created_at, device.token_generation

    # ── Proofs ───────────────────────────────────────────────────────────────

    def verify_connect(
        self,
        proof: Any,
        nonce: str | None,
        *,
        token: str | None = None,
        client_id: str = "",
        platform: str = "",
    ) -> tuple[Device, DeviceStanding] | None:
        """The device behind an ``auth.device`` block that answers *nonce*, or ``None``."""
        if not isinstance(proof, dict) or not nonce:
            return None
        signature = _b64decode(proof.get("signature"))
        with self._lock:
            device_id = proof.get("deviceId")
            standing = self.standing(device_id)
            device = self.get(device_id)
            if standing is None or device is None or signature is None:
                return None
            # A passkey signs a WebAuthn assertion, not this message (PR 3b).
            if device.key_format != "p256-raw":
                return None
            if token is not None:
                message = token_connect_message(
                    self._gateway_id, nonce, device.device_id, token, client_id, platform
                )
            elif device.token_generation:
                # The host rotated or suspended this credential. No legacy fallback.
                return None
            else:
                message = connect_message(self._gateway_id, nonce)
            if not verify_p256(device.pubkey, message, signature):
                return None
            device.last_used_at = self._clock_ms()
            return device, standing

    def passkey_token(self, bearer: str, master: str | None) -> Device | None:
        """Identify the passkey allowed to sign in. This is not a session."""
        if not bearer.startswith("pk1_") or len(bearer) != 85:
            return None
        with self._lock:
            device = self.get(bearer[4:20])
            if (
                device is None
                or device.key_format != "webauthn"
                or not self.standing(device.device_id)
            ):
                return None
            expected = device.token(master, self.gateway_id())
            if expected and hmac.compare_digest(expected.encode(), bearer.encode()):
                return device
            return None

    def by_credential(self, credential_id: Any) -> Device | None:
        """The passkey device a browser names by *credential_id* (base64 or base64url)."""
        raw = _b64decode(credential_id, max_chars=1400)
        if raw is None:
            return None
        wanted = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        with self._lock:
            self.load()
            for device in self._devices.values():
                if device.key_format == "webauthn" and hmac.compare_digest(
                    device.credential_id, wanted
                ):
                    return device
        return None

    def verify_passkey(
        self,
        credential_id: Any,
        *,
        authenticator_data: bytes,
        client_data_json: bytes,
        signature: bytes,
        challenge: bytes,
        rp: RelyingParty,
    ) -> tuple[Device, DeviceStanding] | None:
        """The device whose passkey made this assertion over *challenge*, or ``None``."""
        device = self.by_credential(credential_id)
        if device is None:
            return None
        flags = verify_webauthn_assertion(
            device.pubkey,
            authenticator_data=authenticator_data,
            client_data_json=client_data_json,
            signature=signature,
            challenge=challenge,
            rp=rp,
        )
        if flags is None:
            return None
        with self._lock:
            standing = self.standing(device.device_id)
            if standing is None or self.get(device.device_id) is None:
                return None
            device.last_used_at = self._clock_ms()
            synced = passkey_synced(flags)
            if synced != device.synced:
                device.synced = synced
                self._write(None)
            return device, standing

    def resolve_session(self, presented: Any) -> tuple[Device, DeviceStanding] | None:
        """The device a live session belongs to, or ``None``."""
        device_id = self.sessions.resolve(presented)
        if device_id is None:
            return None
        with self._lock:
            standing = self.standing(device_id)
            device = self.get(device_id)
            if standing is None or device is None:
                return None
            device.last_used_at = self._clock_ms()
            return device, standing

    # ── Writing ──────────────────────────────────────────────────────────────

    def check_pairable(
        self, pubkey: bytes, key_format: str = "p256-raw", credential_id: Any = ""
    ) -> bytes:
        """Raise unless *pubkey* could be paired right now; returns the seal key.

        Everything :meth:`add` would refuse, so a caller can refuse before it
        spends a pairing code: a key that is not a key, one already paired,
        one that was revoked, a full list, a locked or damaged registry. A
        ``webauthn`` device is a passkey: *pubkey* is its SubjectPublicKeyInfo
        DER and *credential_id* (base64url) is how a browser names it, so two
        devices never share one.
        """
        if key_format not in KEY_FORMATS:
            raise DevicePairingError("devices.key_format", f"unknown key format: {key_format!r}")
        if key_format == "p256-raw" and not p256_point_ok(pubkey):
            raise DevicePairingError(
                "devices.key_format", "a p256-raw key is an uncompressed point on P-256 (65 bytes)"
            )
        credential = ""
        if key_format == "webauthn":
            if import_passkey(pubkey) is None:
                raise DevicePairingError(
                    "devices.key_format",
                    "a passkey's public key is a P-256 or RSA-2048 to 4096 SubjectPublicKeyInfo",
                )
            cleaned = clean_credential_id(credential_id)
            if cleaned is None:
                raise DevicePairingError("devices.key_format", "a passkey needs its credential id")
            credential = cleaned
        with self._lock:
            state = self.state()
            seal_key = self._seal_key()
            if seal_key is None or state != "verified":
                raise DeviceRegistryLockedError(
                    "Unlock the vault first: the list of devices is sealed with its key."
                    if state != "tampered"
                    else "The paired-devices file failed its integrity check."
                )
            device_id = device_id_for(pubkey)
            if device_id in self._revoked:
                raise DevicePairingError(
                    "devices.key_revoked",
                    (
                        "This passkey was revoked and is never paired again. Delete it in "
                        "the device's password manager so the browser makes a new one, "
                        "then use this code."
                    )
                    if key_format == "webauthn"
                    else (
                        "This device key was revoked and is never paired again. Make a new "
                        "key for the device (`agentos devices enroll --new-key`), then use "
                        "this code."
                    ),
                )
            if device_id in self._devices or (
                credential
                and any(
                    hmac.compare_digest(d.credential_id, credential)
                    for d in self._devices.values()
                    if d.credential_id
                )
            ):
                # One credential id names one device: a second key under the
                # same id would make which passkey signs in a matter of order.
                raise DevicePairingError(
                    "devices.already_paired",
                    "This device is already paired with this gateway. Revoke it first to "
                    "pair it again.",
                )
            if len(self._devices) >= MAX_DEVICES:
                raise DevicePairingError(
                    "devices.full", f"At most {MAX_DEVICES} devices can be paired."
                )
            return seal_key

    def add(
        self,
        *,
        label: Any,
        pubkey: bytes,
        key_format: str = "p256-raw",
        credential_id: Any = "",
    ) -> Device:
        """Pair a device. Needs the vault unlocked: the new set is sealed at once."""
        with self._lock:
            seal_key = self.check_pairable(pubkey, key_format, credential_id)
            credential_id = (
                clean_credential_id(credential_id) or "" if key_format == "webauthn" else ""
            )
            device_id = device_id_for(pubkey)
            if not self._gateway_id:
                self._gateway_id = secrets.token_hex(16)
            device = Device(
                device_id=device_id,
                label=clean_label(label) if label else "Device",
                pubkey=pubkey,
                key_format=key_format,
                created_at=self._clock_ms(),
                credential_id=credential_id,
            )
            previous_mac = self._mac
            self._devices[device_id] = device
            if not self._write(seal_key):
                # A device that exists only until the next restart is not paired.
                del self._devices[device_id]
                self._mac = previous_mac
                raise DeviceRegistryWriteError(
                    "The paired-devices file could not be written, so the device was not "
                    "paired. The code is spent: fix the file's directory, then ask for a "
                    "new code."
                )
            log.info("devices.paired", device_id=device_id, key_format=key_format)
            return device

    def change_token(self, device_id: str, *, revoke: bool) -> Device:
        """Commit the new generation before disconnecting any client."""
        with self._lock:
            if self.state() != "verified" or not (key := self._seal_key()):
                raise DeviceRegistryLockedError("Unlock the vault before changing device tokens.")
            device = self.get(device_id)
            if device is None:
                raise DevicePairingError("devices.unknown", "No such paired device.")
            old = device.token_generation, self._mac, self._epoch
            device.token_generation = "revoked" if revoke else secrets.token_hex(16)
            self._epoch += 1
            if not self._write(key):
                device.token_generation, self._mac, self._epoch = old
                raise DeviceRegistryWriteError("The device credential could not be saved.")
            return device

    def revoke(self, device_id: Any) -> RevokeOutcome | None:
        """End a device, its sessions included. Works while the vault is locked.

        ``None``: no such paired device. ``"revoked"``: ended and saved.
        ``"not_persisted"``: ended in this process (connections and sessions
        are gone) but the file could not be written, so the device is back
        after a restart unless it is revoked again. The caller must say so.
        """
        with self._lock:
            self.state()
            if not isinstance(device_id, str) or device_id not in self._devices:
                return None
            if device_id in self._revoked:
                return None
            self._revoked[device_id] = self._clock_ms()
            self._epoch += 1
            self.sessions.revoke_device(device_id)
            seal_key = self._seal_key() if self._state == "verified" else None
            if seal_key is not None:
                self._devices.pop(device_id, None)
            saved = self._write(seal_key)
            log.info("devices.revoked", device_id=device_id, epoch=self._epoch, saved=saved)
            return "revoked" if saved else "not_persisted"

    def end_sessions(self, device_id: Any) -> int | None:
        """End every session of a paired device, which stays paired. How many ended.

        ``None``: no such paired device. Works while the vault is locked, as
        revoking does: it only takes access away. The sessions go in one step
        under the session store's lock, so none of them is honoured after
        this returns; a session the device takes afterwards is a new one, and
        asks the proof a session always asks.
        """
        with self._lock:
            self.state()
            if self.get(device_id) is None:
                return None
            ended = self.sessions.revoke_device(device_id)
            log.info("devices.sessions_ended", device_id=device_id, count=ended)
            return ended

    def _write(self, seal_key: bytes | None) -> bool:
        """Persist; ``False`` when the file could not be written.

        With *seal_key* the set is re-sealed; without, the old MAC stays.
        """
        if seal_key is not None and self._state == "verified":
            self._mac = self._compute_mac(seal_key)
        body = {
            "version": _FILE_VERSION,
            "gateway_id": self._gateway_id,
            "epoch": self._epoch,
            "devices": [
                {
                    **d.sealed(),
                    "last_used_at": d.last_used_at,
                    **({"synced": d.synced} if d.synced is not None else {}),
                }
                for _id, d in sorted(self._devices.items())
            ],
            "mac": self._mac,
            "revoked": [
                {"device_id": device_id, "revoked_at": at}
                for device_id, at in sorted(self._revoked.items())
            ],
        }
        path = self._file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".devices-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(body, handle, indent=2, sort_keys=True)
                os.chmod(tmp, 0o600)
                os.replace(tmp, path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
        except OSError as exc:
            # Memory decides; a registry that could not be written is as it was at boot
            # after a restart, which for a revocation means the device is back.
            log.error("devices.write_failed", error=str(exc), path=str(path))
            return False
        return True


def session_digest(presented: str) -> str:
    """What the store keeps of a device session: its SHA-256, never the value.

    A connection that came in on a session carries this digest
    (``AccessContext.device_session``), and a chat unlock is keyed by it
    (``gateway.chat_unlock``).
    """
    return hashlib.sha256(presented.encode("utf-8")).hexdigest()


@dataclass
class _Session:
    digest: str
    device_id: str
    created_at: int
    last_used_at: int


class DeviceSessionStore:
    """Bearer sessions of paired devices, in memory, by digest only."""

    def __init__(self, *, clock_ms: Callable[[], int] | None = None) -> None:
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}

    def reset(self) -> None:
        with self._lock:
            self._sessions.clear()

    def _expired(self, session: _Session, now: int) -> bool:
        return (
            now - session.last_used_at >= SESSION_IDLE_MS
            or now - session.created_at >= SESSION_MAX_MS
        )

    def mint(self, device_id: str, *, rotate: bool = False) -> tuple[str, int]:
        """A new session for *device_id*: the value (shown once) and when it ends at the latest."""
        value = secrets.token_urlsafe(32)
        now = self._clock_ms()
        with self._lock:
            # Rotate under the mint lock so two rotations cannot leave two valid tokens.
            for digest in [
                d
                for d, s in self._sessions.items()
                if self._expired(s, now) or (rotate and s.device_id == device_id)
            ]:
                del self._sessions[digest]
            while len(self._sessions) >= MAX_SESSIONS:
                oldest = min(self._sessions.values(), key=lambda s: s.last_used_at)
                del self._sessions[oldest.digest]
            digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
            self._sessions[digest] = _Session(digest, device_id, now, now)
        return value, now + SESSION_MAX_MS

    def resolve(self, presented: Any) -> str | None:
        """The device id of a live session; using it slides the idle limit."""
        if not isinstance(presented, str) or not presented or len(presented) > 256:
            return None
        candidate = hashlib.sha256(presented.encode("utf-8")).hexdigest()
        now = self._clock_ms()
        with self._lock:
            for digest, session in self._sessions.items():
                if hmac.compare_digest(digest, candidate):
                    if self._expired(session, now):
                        del self._sessions[digest]
                        return None
                    session.last_used_at = now
                    return session.device_id
        return None

    def device_of(self, digest: str) -> str | None:
        """The device id of the live session with this digest; using it does not slide it."""
        now = self._clock_ms()
        with self._lock:
            session = self._sessions.get(digest)
            if session is None or self._expired(session, now):
                return None
            return session.device_id

    def revoke(self, presented: Any) -> bool:
        if not isinstance(presented, str) or not presented:
            return False
        digest = session_digest(presented)
        with self._lock:
            return self._sessions.pop(digest, None) is not None

    def revoke_device(self, device_id: str) -> int:
        with self._lock:
            gone = [d for d, s in self._sessions.items() if s.device_id == device_id]
            for digest in gone:
                del self._sessions[digest]
            return len(gone)

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)


class WrongVaultPasswordError(ValueError):
    """The vault password given to :func:`forget_all_devices_offline` did not open the vault."""


def forget_all_devices_offline(password: Callable[[], str], state_dir: Path | None = None) -> bool:
    """Delete the paired-devices file of a gateway that is not running.

    For ``agentos devices reset``. The vault password is asked (through
    *password*, only when there is something to delete and a vault to check
    it against): the file is the gateway's list of who else is the owner, and
    deleting it is not something a process that merely runs as the user
    should do unasked. Returns whether a file was removed. The next gateway
    start makes a new gateway id, so every machine has to be paired again.
    """
    from agentos.trading.vault import Vault

    path = default_devices_path(state_dir)
    if not path.exists():
        return False
    vault = Vault()
    if vault.initialized:
        try:
            vault.verify_password(password())
        except Exception as exc:  # noqa: BLE001 - whatever the vault says, the answer is no
            raise WrongVaultPasswordError("wrong vault password") from exc
    path.unlink()
    return True


#: How long a pairing code can be redeemed.
PAIRING_CODE_TTL_S = 120.0
PAIRING_REQUEST_TTL_S = 300.0
PAIRING_CODE_CHARS = 8
#: Wrong codes, from anywhere, after which the live code is void.
PAIRING_MAX_WRONG = 5
_CODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def normalize_pairing_code(value: Any) -> str:
    """A typed code as it is compared: upper case, no spaces or dashes."""
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value.upper() if ch in _CODE_ALPHABET)[:64]


@dataclass(frozen=True)
class _PairRequest:
    pubkey: bytes
    label: str
    expires: float

    def view(self, request_id: str, now: float) -> dict[str, Any]:
        return {
            "requestId": request_id,
            "deviceId": device_id_for(self.pubkey),
            "label": self.label,
            "expiresInMs": int((self.expires - now) * 1000),
        }


class PairingCodes:
    """The one pairing code a gateway has out at a time. Only its digest is kept.

    A code is 8 base32 characters (40 bits), redeemable once within
    :data:`PAIRING_CODE_TTL_S`. Minting a new one voids the old one.
    After :data:`PAIRING_MAX_WRONG` failed redemptions the live code is void.
    Transport admission probes use their own per-address throttling.
    """

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._requests: dict[str, _PairRequest] = {}
        self._bound_key: bytes | None = None
        self._digest: str | None = None
        self._label = ""
        self._expires_at = 0.0
        self._wrong = 0

    def reset(self) -> None:
        with self._lock:
            self._digest = None
            self._bound_key = None
            self._requests.clear()
            self._wrong = 0

    def _prune(self) -> float:
        now = self._clock()
        self._requests = {i: r for i, r in self._requests.items() if r.expires > now}
        return now

    def request(self, pubkey: bytes, label: str) -> dict[str, Any]:
        # Do not disclose whether a key is already paired or revoked.
        if not p256_point_ok(pubkey):
            raise DevicePairingError("devices.key_format", "Invalid P-256 public key.")
        with self._lock:
            now = self._prune()
            if len(self._requests) >= MAX_DEVICES:
                raise DevicePairingError("devices.queue_full", "Too many pending pairing requests.")
            request_id = secrets.token_hex(16)
            entry = _PairRequest(
                pubkey, clean_label(label or "Device"), now + PAIRING_REQUEST_TTL_S
            )
            self._requests[request_id] = entry
            return entry.view(request_id, now)

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            now = self._prune()
            return [r.view(i, now) for i, r in self._requests.items()]

    def decide(self, request_id: str, *, approve: bool) -> tuple[str, float] | None:
        with self._lock:
            self._prune()
            entry = self._requests.pop(request_id, None)
            if entry is None:
                raise DevicePairingError("devices.request_unknown", "Unknown or expired request.")
            if not approve:
                return None
            return self._issue(entry.label, entry.pubkey)

    def mint(self, label: Any = None) -> tuple[str, float]:
        """A new code and how many seconds it lasts; the previous one is void."""
        with self._lock:
            return self._issue(clean_label(label) if label else "", None)

    def _issue(self, label: str, pubkey: bytes | None) -> tuple[str, float]:
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(PAIRING_CODE_CHARS))
        self._digest = hashlib.sha256(code.encode("ascii")).hexdigest()
        self._bound_key = pubkey
        self._label = label
        self._expires_at = self._clock() + PAIRING_CODE_TTL_S
        self._wrong = 0
        return code, PAIRING_CODE_TTL_S

    def admits_enrollment(self, presented: str) -> bool:
        """Only ENROLL. Redemption still checks the key, expiry and one-use code."""
        return self._matches(presented, redeeming=False)

    def _matches(self, presented: Any, *, redeeming: bool, pubkey: bytes | None = None) -> bool:
        code = normalize_pairing_code(presented)
        with self._lock:
            if self._digest is None:
                return False
            if self._clock() >= self._expires_at:
                self._digest = None
                return False
            candidate = hashlib.sha256(code.encode("ascii")).hexdigest()
            if (
                len(code) != PAIRING_CODE_CHARS
                or not hmac.compare_digest(candidate, self._digest)
                or (redeeming and self._bound_key is not None and pubkey != self._bound_key)
            ):
                # Admission probes are charged by the transport's address limiter.
                # Only a redemption attempt can spend the shared guess budget.
                if not redeeming:
                    return False
                self._wrong += 1
                if self._wrong >= PAIRING_MAX_WRONG:
                    self._digest = None
                    log.warning("devices.pairing_code_voided", wrong=self._wrong)
                return False
            return True

    def redeem(
        self,
        presented: Any,
        *,
        pubkey: bytes | None = None,
        before_spending: Callable[[], None] | None = None,
    ) -> str | None:
        """Spend the live code; ``None`` when it is not the live code.

        Returns the label the owner minted it with, which is empty when they
        gave none. *before_spending* runs once the code has matched and
        before it is spent: when it raises, the code stays live, so a device
        that cannot be paired does not cost the owner a second trip to the
        gateway's machine. A wrong code is counted before it is ever called.
        """
        with self._lock:
            if not self._matches(presented, redeeming=True, pubkey=pubkey):
                return None
            if before_spending is not None:
                before_spending()
            self._digest = None
            return self._label

    def live(self) -> bool:
        with self._lock:
            return self._digest is not None and self._clock() < self._expires_at


_registry = DeviceRegistry()
_pairing = PairingCodes()


def get_pairing_codes() -> PairingCodes:
    return _pairing


def get_device_registry() -> DeviceRegistry:
    return _registry


_webauthn_challenges = WebAuthnChallenges()


def get_webauthn_challenges() -> WebAuthnChallenges:
    return _webauthn_challenges


def _cookie_value(header: Any, name: str) -> str | None:
    """One cookie out of a ``Cookie`` header; ``None`` when it is absent or named twice."""
    if not isinstance(header, str) or not header or len(header) > 8192:
        return None
    found: list[str] = []
    for part in header.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key == name:
            found.append(value.strip())
    return found[0] if len(found) == 1 and found[0] else None


def cookie_request_allowed(headers: Any, config: Any) -> bool:
    """Whether a request may be admitted on the device cookie it carries.

    A browser sends the cookie to this host from any page it considers
    same-site, and another node of the same tailnet is same-site, so
    ``SameSite`` is not what keeps other pages out. The request itself has to
    say where it comes from: an ``Origin`` that is one of this gateway's own
    (``relying_party``), or, when the browser sent none (a same-origin GET),
    ``Sec-Fetch-Site: same-origin``, which a page cannot set. Neither: refused.
    The "no Origin" leniency of ``OriginPolicy`` is for clients that are not
    browsers, and those do not hold this cookie.
    """
    rp = relying_party(config)
    if rp is None:
        return False
    origin = headers.get("origin")
    if origin:
        return rp.allows(origin)
    return str(headers.get("sec-fetch-site") or "").strip().lower() == "same-origin"


def presented_device_cookie(headers: Any, config: Any) -> str | None:
    """The device session in a request's cookie, when the request may be admitted on it."""
    cookie = _cookie_value(headers.get("cookie"), DEVICE_COOKIE)
    if cookie is None or not cookie_request_allowed(headers, config):
        return None
    return cookie


def presented_device_session(headers: Any, config: Any) -> str | None:
    """The device session a request presents: the header, else an admissible cookie."""
    header = headers.get(DEVICE_SESSION_HEADER)
    if header:
        return str(header)
    return presented_device_cookie(headers, config)


def device_cookie_header(value: str, *, max_age_s: int) -> str:
    """``Set-Cookie`` for a device session; ``max_age_s`` of 0 removes it."""
    return (
        f"{DEVICE_COOKIE}={value}; Path=/; Max-Age={max(0, int(max_age_s))}; "
        "HttpOnly; Secure; SameSite=Strict"
    )


def devices_required(config: Any) -> bool:
    """Whether ``[auth.devices] mode`` is ``required``."""
    devices = getattr(getattr(config, "auth", None), "devices", None)
    return getattr(devices, "mode", "off") == "required"


#: Headers a proxy adds when it forwards a request. One of them on a request
#: from loopback means the client is somewhere else (Tailscale Serve, nginx).
FORWARDING_HEADERS = (
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "forwarded",
    "x-real-ip",
    "tailscale-user-login",
)


def is_local_request(peer_ip: str | None, headers: Any) -> bool:
    """Whether a request came from this machine, with no proxy in between.

    Local means the transport peer is loopback **and** no forwarding header is
    present: behind Tailscale Serve every client reaches the gateway from
    loopback, and the proxy's headers are what tells them from the CLI on the
    host. A client on the host can leave the headers out and a remote one
    cannot add loopback, so the mistake this can make is treating a local
    client as remote, never the reverse, as long as the proxy sets its
    headers on every request (Serve and the documented proxies do).
    """
    from agentos.gateway.access import is_loopback_address

    if not peer_ip or not is_loopback_address(peer_ip):
        return False
    return not any(headers.get(name) for name in FORWARDING_HEADERS)


__all__ = [
    "DevicePairingError",
    "p256_point_ok",
    "DeviceRegistryWriteError",
    "RevokeOutcome",
    "CONNECT_CONTEXT",
    "DEVICES_FILENAME",
    "DEVICE_COOKIE",
    "DEVICE_SESSION_HEADER",
    "RelyingParty",
    "WebAuthnChallenges",
    "cookie_request_allowed",
    "device_cookie_header",
    "get_webauthn_challenges",
    "import_passkey",
    "passkey_synced",
    "presented_device_session",
    "presented_device_cookie",
    "clean_credential_id",
    "relying_party",
    "verify_webauthn_assertion",
    "verify_webauthn_registration",
    "FORWARDING_HEADERS",
    "Device",
    "DeviceRegistry",
    "DeviceRegistryLockedError",
    "DeviceSessionStore",
    "PairingCodes",
    "WrongVaultPasswordError",
    "connect_message",
    "default_devices_path",
    "device_id_for",
    "devices_required",
    "forget_all_devices_offline",
    "get_device_registry",
    "get_pairing_codes",
    "is_local_request",
    "verify_p256",
]
