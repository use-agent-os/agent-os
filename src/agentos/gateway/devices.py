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
    admitted, and the handshake raises ``trading.integrity.alert`` once.

* **Revoking always works**, vault locked or not: the device id goes on a
  revocation list (outside the MAC), the epoch goes up, and the device's
  sessions and connections end. The device leaves the MACed set the next time
  the gateway can seal it. The list is not sealed, so somebody who can write
  the file *and* restart the gateway while the vault has stayed locked since
  the revocation can take an entry off it again.
* **Device sessions** are what a proved connection exchanges its key for, so
  plain HTTP requests (uploads, the HTTP RPC) can show a bearer value instead
  of signing each one. Only a session's digest is kept, in memory: a gateway
  restart ends every session and the device asks for a new one.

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
KEY_FORMATS = ("p256-raw", "webauthn")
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

    def sealed(self) -> dict[str, Any]:
        """The fields the MAC covers (``last_used_at`` moves on its own)."""
        return {
            "device_id": self.device_id,
            "label": self.label,
            "pubkey": base64.b64encode(self.pubkey).decode("ascii"),
            "key_format": self.key_format,
            "created_at": self.created_at,
        }

    def view(self, *, current: bool = False) -> dict[str, Any]:
        return {
            "deviceId": self.device_id,
            "label": self.label,
            "keyFormat": self.key_format,
            "createdAt": self.created_at,
            "lastUsedAt": self.last_used_at or None,
            "current": current,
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
            pubkey = _b64decode(item["pubkey"])
            if pubkey is None or item.get("key_format") not in KEY_FORMATS:
                raise ValueError("malformed device entry")
            device = Device(
                device_id=str(item["device_id"]),
                label=str(item.get("label") or ""),
                pubkey=pubkey,
                key_format=str(item["key_format"]),
                created_at=int(item.get("created_at") or 0),
                last_used_at=int(item.get("last_used_at") or 0),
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

    # ── Proofs ───────────────────────────────────────────────────────────────

    def verify_connect(self, proof: Any, nonce: str | None) -> tuple[Device, DeviceStanding] | None:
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
            message = connect_message(self._gateway_id, nonce)
            if not verify_p256(device.pubkey, message, signature):
                return None
            device.last_used_at = self._clock_ms()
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

    def check_pairable(self, pubkey: bytes, key_format: str = "p256-raw") -> bytes:
        """Raise unless *pubkey* could be paired right now; returns the seal key.

        Everything :meth:`add` would refuse, so a caller can refuse before it
        spends a pairing code: a key that is not a key, one already paired,
        one that was revoked, a full list, a locked or damaged registry.
        """
        if key_format not in KEY_FORMATS:
            raise DevicePairingError("devices.key_format", f"unknown key format: {key_format!r}")
        if key_format == "p256-raw" and not p256_point_ok(pubkey):
            raise DevicePairingError(
                "devices.key_format", "a p256-raw key is an uncompressed point on P-256 (65 bytes)"
            )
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
                    "This device key was revoked and is never paired again. Make a new key "
                    "for the device (`agentos devices enroll --new-key`), then use this code.",
                )
            if device_id in self._devices:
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

    def add(self, *, label: Any, pubkey: bytes, key_format: str = "p256-raw") -> Device:
        """Pair a device. Needs the vault unlocked: the new set is sealed at once."""
        with self._lock:
            seal_key = self.check_pairable(pubkey, key_format)
            device_id = device_id_for(pubkey)
            if not self._gateway_id:
                self._gateway_id = secrets.token_hex(16)
            device = Device(
                device_id=device_id,
                label=clean_label(label) if label else "Device",
                pubkey=pubkey,
                key_format=key_format,
                created_at=self._clock_ms(),
            )
            previous_mac = self._mac
            self._devices[device_id] = device
            if not self._write(seal_key):
                # A device that exists only until the next restart is not paired.
                del self._devices[device_id]
                self._mac = previous_mac
                raise DeviceRegistryWriteError(
                    "The paired-devices file could not be written, so the device was not paired."
                )
            log.info("devices.paired", device_id=device_id, key_format=key_format)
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
                {**d.sealed(), "last_used_at": d.last_used_at}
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

    def mint(self, device_id: str) -> tuple[str, int]:
        """A new session for *device_id*: the value (shown once) and when it ends at the latest."""
        value = secrets.token_urlsafe(32)
        now = self._clock_ms()
        with self._lock:
            for digest in [d for d, s in self._sessions.items() if self._expired(s, now)]:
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

    def revoke(self, presented: Any) -> bool:
        if not isinstance(presented, str) or not presented:
            return False
        digest = hashlib.sha256(presented.encode("utf-8")).hexdigest()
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
PAIRING_CODE_CHARS = 8
#: Wrong codes, from anywhere, after which the live code is void.
PAIRING_MAX_WRONG = 5
_CODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def normalize_pairing_code(value: Any) -> str:
    """A typed code as it is compared: upper case, no spaces or dashes."""
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value.upper() if ch in _CODE_ALPHABET)[:64]


class PairingCodes:
    """The one pairing code a gateway has out at a time. Only its digest is kept.

    A code is 8 base32 characters (40 bits), redeemable once within
    :data:`PAIRING_CODE_TTL_S`. Minting a new one voids the old one. Wrong
    guesses are counted for the gateway as a whole, not per client address:
    after :data:`PAIRING_MAX_WRONG` the live code is void, so 40 bits are
    never guessed at more than five times.
    """

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._digest: str | None = None
        self._label = ""
        self._expires_at = 0.0
        self._wrong = 0

    def reset(self) -> None:
        with self._lock:
            self._digest = None
            self._wrong = 0

    def mint(self, label: Any = None) -> tuple[str, float]:
        """A new code and how many seconds it lasts; the previous one is void."""
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(PAIRING_CODE_CHARS))
        with self._lock:
            self._digest = hashlib.sha256(code.encode("ascii")).hexdigest()
            # Empty when the owner named nothing: the device may then name itself.
            self._label = clean_label(label) if label else ""
            self._expires_at = self._clock() + PAIRING_CODE_TTL_S
            self._wrong = 0
        return code, PAIRING_CODE_TTL_S

    def redeem(
        self, presented: Any, *, before_spending: Callable[[], None] | None = None
    ) -> str | None:
        """Spend the live code; ``None`` when it is not the live code.

        Returns the label the owner minted it with, which is empty when they
        gave none. *before_spending* runs once the code has matched and
        before it is spent: when it raises, the code stays live, so a device
        that cannot be paired does not cost the owner a second trip to the
        gateway's machine. A wrong code is counted before it is ever called.
        """
        code = normalize_pairing_code(presented)
        with self._lock:
            if self._digest is None:
                return None
            if self._clock() >= self._expires_at:
                self._digest = None
                return None
            candidate = hashlib.sha256(code.encode("ascii")).hexdigest()
            if len(code) != PAIRING_CODE_CHARS or not hmac.compare_digest(candidate, self._digest):
                self._wrong += 1
                if self._wrong >= PAIRING_MAX_WRONG:
                    self._digest = None
                    log.warning("devices.pairing_code_voided", wrong=self._wrong)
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
    "DEVICE_SESSION_HEADER",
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
