"""This machine's device key: what the CLI proves itself with to a gateway elsewhere.

``agentos devices enroll`` makes a P-256 key here and pairs its public half
with a gateway on another machine (``gateway.devices``). From then on the CLI
signs that gateway's connect challenge with it, which is what makes a
connection from this machine the owner's once the gateway requires paired
devices.

The private key never leaves this machine. It is kept in
``<agentos home>/wallets/cli-device.json`` (0600): the wallets directory is
on the sensitive-path floor, so an agent's file tools and sandboxed shell on
this machine cannot read it, and the CLI never signs with it from an agent's
session (:func:`connect_proof`). One key serves every gateway this machine
is paired with; the signature names the gateway, so it is of no use against
another one.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from agentos.paths import default_agentos_home

KEY_FILENAME = "wallets/cli-device.json"
_CONNECT_CONTEXT = b"agentos/device-connect/v1\x00"
_REQUEST_CONTEXT = b"agentos/device-request/v1\x00"


def key_path() -> Path:
    return default_agentos_home() / KEY_FILENAME


def _read() -> dict[str, Any] | None:
    try:
        data = json.loads(key_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("private_key"), str) else None


def _write(data: dict[str, Any]) -> None:
    path = key_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".cli-device-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        if _IS_WINDOWS:
            # Before the rename: the key never sits under its real name with
            # the folder's inherited ACL. Raises OSError when it cannot be set.
            _restrict_windows_acl(Path(tmp))
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


_IS_WINDOWS = os.name == "nt"


def _restrict_windows_acl(path: Path) -> None:
    from agentos.cli.wallet_cmd import _restrict_windows_acl as restrict

    restrict(path)


def url_host(url: Any) -> str:
    """The host a gateway URL names, lowercased; empty when there is none."""
    from urllib.parse import urlsplit

    try:
        return (urlsplit(str(url or "")).hostname or "").rstrip(".").lower()
    except ValueError:
        return ""


def _load_key(data: dict[str, Any]) -> Any:
    from Crypto.PublicKey import ECC

    return ECC.import_key(data["private_key"])


def ensure_key() -> dict[str, Any]:
    """This machine's key file, made on first use."""
    data = _read()
    if data is not None:
        return data
    from Crypto.PublicKey import ECC

    key = ECC.generate(curve="P-256")
    data = {"private_key": key.export_key(format="PEM"), "gateways": {}}
    _write(data)
    return data


def fresh_key() -> dict[str, Any]:
    """A new key, in memory only: nothing on disk changes until :func:`adopt`.

    For a key a gateway revoked: a revoked key is never paired again, so the
    machine needs another one. It is kept apart from the key file until a
    gateway has paired it, so a mistyped or expired code costs nothing.
    """
    from Crypto.PublicKey import ECC

    return {"private_key": ECC.generate(curve="P-256").export_key(format="PEM"), "gateways": {}}


def adopt(data: dict[str, Any]) -> int:
    """Make *data* this machine's key; returns how many pairings went with the old one.

    Every gateway that paired the old key knows nothing of the new one.
    """
    forgotten = len(paired_gateways())
    _write({"private_key": data["private_key"], "gateways": {}})
    return forgotten


def new_key() -> tuple[dict[str, Any], int]:
    """Replace this machine's key at once; returns it and how many pairings it cost."""
    data = fresh_key()
    return data, adopt(data)


def public_key_b64(data: dict[str, Any]) -> str:
    """The public half, uncompressed SEC1 (65 bytes), base64: what a gateway pairs."""
    raw = _load_key(data).public_key().export_key(format="raw")
    return base64.b64encode(raw).decode("ascii")


def device_id(data: dict[str, Any]) -> str:
    raw = _load_key(data).public_key().export_key(format="raw")
    return hashlib.sha256(raw).hexdigest()[:16]


def valid_device_token(token: Any) -> bool:
    return isinstance(token, str) and re.fullmatch(r"dt1_[0-9a-f]{64}", token) is not None


def remember_gateway(gateway_id: str, *, url: str, epoch: int, token: str | None = None) -> None:
    """Record that *gateway_id* paired this machine's key."""
    data = ensure_key()
    gateways = data.setdefault("gateways", {})
    gateways[gateway_id] = {"url": url, "epoch": int(epoch)}
    if valid_device_token(token):
        gateways[gateway_id]["device_token"] = token
    _write(data)


def paired_gateways() -> dict[str, dict[str, Any]]:
    data = _read()
    gateways = data.get("gateways") if data else None
    return dict(gateways) if isinstance(gateways, dict) else {}


def forget_gateway(gateway_id: str) -> bool:
    data = _read()
    if data is None or gateway_id not in (data.get("gateways") or {}):
        return False
    del data["gateways"][gateway_id]
    _write(data)
    return True


def paired_host(gateway_id: Any) -> str | None:
    """The host *gateway_id* was paired at; ``None`` when it never paired this key."""
    data = _read()
    entry = (data.get("gateways") or {}).get(gateway_id) if data and gateway_id else None
    return url_host(entry.get("url")) if isinstance(entry, dict) else None


def _same_endpoint(left: Any, right: Any) -> bool:
    """Treat the default WS port as implicit. Keep scheme, path and query pinned."""
    from urllib.parse import urlsplit

    def parts(url: Any) -> tuple[Any, ...]:
        parsed = urlsplit(str(url))
        if parsed.scheme not in {"ws", "wss"} or not parsed.hostname or parsed.username is not None:
            raise ValueError
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "wss" else 80)
        return parsed.scheme, parsed.hostname, port, parsed.path or "/", parsed.query

    try:
        return parts(left) == parts(right)
    except ValueError:
        return False


def connect_proof(
    gateway_id: Any,
    nonce: Any,
    *,
    url: Any = None,
    preferred: str | None = None,
    gateway_retry: bool = False,
) -> dict[str, str] | None:
    """``auth.device`` for a gateway this machine is paired with, or ``None``.

    Nothing is signed for a gateway that never paired this key, and nothing
    from an agent's session: the key is the owner's. Nothing is signed
    either for an address other than the one the gateway was paired at: the
    gateway's id is in the challenge, which anyone who reaches the port can
    read, so a server this machine was pointed at by mistake could otherwise
    relay the real gateway's challenge and be handed a valid signature.
    """
    if not isinstance(gateway_id, str) or not gateway_id or not isinstance(nonce, str) or not nonce:
        return None
    data = _read()
    if data is None or gateway_id not in (data.get("gateways") or {}):
        return None
    if url is not None and url_host(url) != paired_host(gateway_id):
        return None
    from agentos.cli.gateway_client import AGENT_TOKEN_ENV, agent_session_marker

    if os.environ.get(AGENT_TOKEN_ENV, "").strip() or agent_session_marker() is not None:
        return None
    message = _CONNECT_CONTEXT + gateway_id.encode("utf-8") + b"\x00" + nonce.encode("utf-8")
    entry = data["gateways"][gateway_id]
    token = preferred if valid_device_token(preferred) else entry.get("device_token")
    if gateway_retry or valid_device_token(token):
        if not _same_endpoint(url, entry.get("url")):
            return None
    if gateway_retry:
        token = None
    if valid_device_token(token):
        fields = [
            gateway_id,
            nonce,
            device_id(data),
            "agentos-cli",
            "operator",
            token,
            sys.platform,
        ]
        message = (
            b"agentos/device-connect/v2\0" + json.dumps(fields, separators=(",", ":")).encode()
        )
    signature = _sign(data, message)
    if signature is None:
        return None
    proof = {"deviceId": device_id(data), "signature": signature}
    if isinstance(token, str) and valid_device_token(token):
        proof["device_token"] = token
    return proof


def _sign(data: dict[str, Any], message: bytes) -> str | None:
    """ECDSA P-256 / SHA-256 over *message*: ``r || s``, base64url. ``None`` for a bad key."""
    try:
        from Crypto.Hash import SHA256
        from Crypto.Signature import DSS

        signer = DSS.new(_load_key(data), "fips-186-3", encoding="binary")
        signature = signer.sign(SHA256.new(message))
    except (ValueError, TypeError):
        return None
    return base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")


def request_proof(gateway_id: Any, statement: str) -> str | None:
    """This machine's signature over one request's statement, or ``None``.

    The statement is the JSON text the gateway will check, byte for byte
    (``gateway.signed_requests``). Like :func:`connect_proof`, nothing is
    signed for a gateway that never paired this key, or from an agent's
    session.
    """
    if not isinstance(gateway_id, str) or not gateway_id or not statement:
        return None
    data = _read()
    if data is None or gateway_id not in (data.get("gateways") or {}):
        return None
    from agentos.cli.gateway_client import AGENT_TOKEN_ENV, agent_session_marker

    if os.environ.get(AGENT_TOKEN_ENV, "").strip() or agent_session_marker() is not None:
        return None
    return _sign(data, _REQUEST_CONTEXT + statement.encode("utf-8"))


def note_epoch(gateway_id: str, epoch: Any, *, token: Any = None, url: Any = None) -> int | None:
    """Remember the highest epoch *gateway_id* has shown.

    Returns the remembered epoch when the gateway now shows a lower one, else ``None``.

    A gateway's epoch only ever goes up (it counts revocations). One lower
    than this machine has seen means the gateway's device list was replaced
    by an older one.
    """
    if not isinstance(epoch, int):
        return None
    data = _read()
    entry = (data.get("gateways") or {}).get(gateway_id) if data else None
    if data is None or not isinstance(entry, dict):
        return None
    seen = int(entry.get("epoch") or 0)
    if epoch < seen:
        return seen
    changed = (
        valid_device_token(token)
        and _same_endpoint(url, entry.get("url"))
        and entry.get("device_token") != token
    )
    if changed:
        entry["device_token"] = token
    if epoch > seen or changed:
        entry["epoch"] = epoch
        _write(data)
    return None


__all__ = [
    "KEY_FILENAME",
    "connect_proof",
    "device_id",
    "ensure_key",
    "forget_gateway",
    "key_path",
    "adopt",
    "fresh_key",
    "new_key",
    "note_epoch",
    "paired_gateways",
    "paired_host",
    "public_key_b64",
    "remember_gateway",
    "url_host",
]
