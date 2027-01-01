"""A request a paired device signed: the command carries a signature over its own bytes.

Proving a device at connect (``gateway.devices``) says whose connection it
is. It does not say the person holding the device meant *this* command: a
page or process that can write on the connection can call anything the
connection may. For the methods in the ``signed`` class of
``rpc.device_classes`` the device therefore signs each request::

    signed = {
        "params":    "<the params, as the JSON text the device signed>",
        "statement": "<JSON: gatewayId, deviceId, method, paramsHash, secretsHash,
                             nonce, expiresAt>",
        "signature": "<base64: the device key over the statement's bytes>",
        "secrets":   {...},  # optional; never stored or logged
        "secretsSalt": "<base64url: 32 random bytes, drawn by the device per request>"
    }

sent as the request's whole ``params`` (``{"signed": {...}}``).

A browser's passkey cannot sign arbitrary bytes, only a WebAuthn assertion
over a challenge. Its envelope carries two more fields, ``authenticatorData``
and ``clientDataJSON``, and the challenge it answers is
:func:`request_challenge`: the SHA-256 of exactly what a raw key would have
signed. The assertion must come from the gateway's own origin, with the
person verified (Face ID, a fingerprint, the screen lock), for every request.

* The gateway hashes the bytes of ``params`` exactly as received, checks
  them against ``paramsHash``, and then parses **that same string** as the
  handler's params. Neither side re-serializes JSON, so there is no
  canonical form to disagree about.
* The parse is strict: a duplicate key, a number outside what a JavaScript
  client can hold exactly, or ``NaN`` is a refusal, because those are the
  inputs two JSON parsers read differently.
* ``nonce`` is one the gateway handed out for this device and this method
  (:class:`ChallengeStore`, ``devices.challenge``): one use, 120 seconds.
* A vault password or private key never goes in ``params``. ``paramsHash``
  would then be an unsalted single-round hash of the password inside a
  guessable JSON frame, and with the stored statement a way to test guesses
  offline, past the vault's own KDF. Such values travel in ``secrets``,
  which is merged into the handler's params after the check.
* The statement still commits to ``secrets``, or whatever relays the
  envelope after the person said yes could swap the value an ``env.set``
  writes, the key a ``wallet.import`` takes or a ``newPassword``.
  ``secretsHash`` is the SHA-256 of :func:`secrets_message`: a context
  string, the 32 bytes of ``secretsSalt``, then every name in ``secrets``
  in sorted order with its value, each part length-prefixed. It is there on
  every request, over an empty block when nothing is secret, so a secret
  cannot be added to a request signed without one, nor taken out of one
  signed with it. The salt is what keeps it from being a way to test
  guesses: the device draws it at random for each request, it travels
  beside the statement and not in it, and the gateway uses it for this
  check and keeps it nowhere. Drawing it well is the device's duty; the
  gateway refuses only one that is plainly not drawn (one byte repeated).
  The audit row (statement and signature) can still be checked against the
  device's key without it; what was secret cannot be recovered or guessed
  from the row.

The device signature is checked here, at the RPC, and goes no further: the
trading signer keeps its own authorities (a sealed mandate, an in-memory
order binding). An accepted request leaves one row in the ledger's
``approvals`` table, which is an audit log and nothing reads it to decide.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets as _secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from agentos.gateway.devices import (
    DeviceRegistry,
    RelyingParty,
    _b64decode,
    verify_p256,
    verify_webauthn_assertion,
)

log = structlog.get_logger(__name__)

#: What a device signs for one request, before the statement's bytes.
REQUEST_CONTEXT = b"agentos/device-request/v1\x00"
#: What ``secretsHash`` hashes first (:func:`secrets_message`).
SECRETS_CONTEXT = b"agentos/device-request-secrets/v1\x00"
#: The length of ``secretsSalt``, in bytes.
SECRETS_SALT_BYTES = 32
#: The statement form this gateway takes, as ``devices.challenge`` says it:
#: 2 has ``secretsHash``. A client that finds none is talking to an older gateway.
STATEMENT_VERSION = 2
#: How long a challenge nonce can be spent.
CHALLENGE_TTL_MS = 120_000
#: Live challenges per device: a confirmation sheet takes one, a few may be open.
MAX_CHALLENGES_PER_DEVICE = 16
MAX_CHALLENGES = 512
#: The largest signed ``params`` text taken, in characters.
MAX_SIGNED_PARAMS_CHARS = 262_144
MAX_STATEMENT_CHARS = 2_048
#: The integers a JavaScript client holds exactly.
MAX_SAFE_INTEGER = 2**53 - 1

#: Param names that carry a vault password or key material. Refused inside
#: ``signed.params``; the only names ``signed.secrets`` may hold.
SECRET_PARAMS: frozenset[str] = frozenset(
    {
        "password",
        "newPassword",
        "privateKey",
        "privateKeys",
        "keystoreJson",
        "keystorePassword",
    }
)

#: Per method: top-level params that are a secret in that method only (the
#: value of an environment variable is an API key or a password as often as
#: not). Like :data:`SECRET_PARAMS` they are refused inside ``signed.params``
#: and travel in ``signed.secrets``; unlike them the name means nothing in
#: any other method, and only the top level is looked at.
METHOD_SECRET_PARAMS: dict[str, frozenset[str]] = {
    "env.set": frozenset({"value"}),
}

#: Approvals: the request must name the digest of what it approves, so the
#: signature covers the terms and not only an id. (An answer to an approval
#: prompt is held to its digest by its own handler, ``rpc_approvals``: it is
#: signed on a paired browser only, and this list is of what every device signs.)
DIGEST_REQUIRED: frozenset[str] = frozenset(
    {
        "trading.orders.approve",
        "trading.dca.approve",
        "trading.trigger.approve",
        "trading.bracket.approve",
        "work.change.approve",
    }
)

_STATEMENT_KEYS = frozenset(
    {"gatewayId", "deviceId", "method", "paramsHash", "secretsHash", "nonce", "expiresAt"}
)
#: The statement a client built before ``secretsHash``: refused, with a word on why.
_STATEMENT_KEYS_V0 = _STATEMENT_KEYS - {"secretsHash"}
_ENVELOPE_KEYS = frozenset(
    {
        "params",
        "statement",
        "signature",
        "secrets",
        "secretsSalt",
        "authenticatorData",
        "clientDataJSON",
    }
)
_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
#: A Uniswap V4 pool id: the 32-byte hash of the pool's key.
_POOL_ID = re.compile(r"^0x[0-9a-fA-F]{64}$")


class SignedRequestError(Exception):
    """A signed request the gateway does not accept. ``code`` is the RPC error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _required(message: str) -> SignedRequestError:
    return SignedRequestError("device.signature_required", message)


def _invalid(message: str) -> SignedRequestError:
    return SignedRequestError("device.signature_invalid", message)


# ── Strict JSON ──────────────────────────────────────────────────────────────


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _safe_int(text: str) -> int:
    value = int(text)
    if abs(value) > MAX_SAFE_INTEGER:
        raise ValueError(f"integer {text[:24]} is outside the range every client reads exactly")
    return value


def _safe_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or abs(value) > MAX_SAFE_INTEGER:
        raise ValueError(f"number {text[:24]} is outside the range every client reads exactly")
    return value


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def strict_json_object(text: str) -> dict[str, Any]:
    """Parse *text* as one JSON object, refusing what two parsers may read differently.

    Raises :class:`ValueError` for a duplicate key at any depth, an integer
    or float beyond ±(2**53 - 1), ``NaN``/``Infinity``, or anything that is
    not an object at the top.
    """
    value = json.loads(
        text,
        object_pairs_hook=_no_duplicates,
        parse_int=_safe_int,
        parse_float=_safe_float,
        parse_constant=_no_constant,
    )
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


# ── Challenges ───────────────────────────────────────────────────────────────


@dataclass(slots=True)
class _Challenge:
    device_id: str
    method: str
    expires_at: int


class ChallengeStore:
    """One-use nonces for signed requests. In memory; only a digest of each is kept.

    A nonce is bound to the device it was given to and the method it was
    asked for, and lasts :data:`CHALLENGE_TTL_MS`. Spending removes it, so a
    captured request cannot be sent twice; a gateway restart forgets them
    all, which costs a client one retry.
    """

    def __init__(self, *, clock_ms: Callable[[], int] | None = None) -> None:
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.Lock()
        self._live: dict[str, _Challenge] = {}

    @staticmethod
    def _digest(nonce: str) -> str:
        return hashlib.sha256(nonce.encode("utf-8")).hexdigest()

    def now_ms(self) -> int:
        return self._clock_ms()

    def reset(self) -> None:
        with self._lock:
            self._live.clear()

    def _prune(self, now: int) -> None:
        for key in [k for k, c in self._live.items() if c.expires_at <= now]:
            del self._live[key]

    def mint(self, device_id: str, method: str) -> tuple[str, int]:
        """A nonce for *device_id* to sign one *method* request with, and when it ends (ms)."""
        nonce = _secrets.token_urlsafe(24)
        with self._lock:
            now = self._clock_ms()
            self._prune(now)
            mine = [k for k, c in self._live.items() if c.device_id == device_id]
            # Oldest first out: dicts keep insertion order.
            for key in mine[: max(0, len(mine) - MAX_CHALLENGES_PER_DEVICE + 1)]:
                del self._live[key]
            while len(self._live) >= MAX_CHALLENGES:
                del self._live[next(iter(self._live))]
            expires_at = now + CHALLENGE_TTL_MS
            self._live[self._digest(nonce)] = _Challenge(device_id, method, expires_at)
        return nonce, expires_at

    def spend(self, nonce: Any, device_id: str, method: str, expires_at: Any) -> bool:
        """Use up *nonce*. True only for a live one given to this device for this method."""
        if not isinstance(nonce, str) or not nonce or len(nonce) > 128 or not nonce.isascii():
            return False
        with self._lock:
            now = self._clock_ms()
            self._prune(now)
            key = self._digest(nonce)
            challenge = self._live.get(key)
            if (
                challenge is None
                or challenge.device_id != device_id
                or challenge.method != method
                or challenge.expires_at != expires_at
            ):
                return False
            del self._live[key]
            return True

    def forget_device(self, device_id: str) -> None:
        with self._lock:
            for key in [k for k, c in self._live.items() if c.device_id == device_id]:
                del self._live[key]


# ── Verification ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SignedRequest:
    """A request whose signature was checked. ``params`` already has the secrets merged in."""

    device_id: str
    method: str
    #: What the handler receives: the signed params plus ``signed.secrets``.
    params: dict[str, Any] = field(repr=False)
    #: The signed params alone, for the audit row's subject. No secret is in it.
    signed_params: dict[str, Any] = field(repr=False)
    params_hash: str
    statement: str
    signature: str


def is_signed_envelope(params: Any) -> bool:
    """Whether a request's params are a signed envelope: ``{"signed": {...}}`` and nothing else."""
    return isinstance(params, dict) and set(params) == {"signed"}


def request_message(statement: str) -> bytes:
    """What a ``p256-raw`` device signs for one request."""
    return REQUEST_CONTEXT + statement.encode("utf-8")


def request_challenge(statement: str) -> bytes:
    """The WebAuthn challenge a passkey answers for one request.

    A hash of :func:`request_message`, so the context string keeps a request
    assertion apart from a sign-in assertion (whose challenge the gateway
    draws at random), and a browser signs the same statement a raw key does.
    """
    return hashlib.sha256(request_message(statement)).digest()


def _utf8(text: str, what: str) -> bytes:
    """*text* as the bytes that were hashed or signed.

    JSON can spell a lone surrogate (``"\\ud800"``), which is a Python string
    and not UTF-8: nothing can have signed it, so it is a bad signature and
    not a crash.
    """
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _invalid(f"{what} is not valid UTF-8 text.") from exc


def _secret_names(value: Any, found: set[str], depth: int = 0) -> set[str]:
    """Every name from :data:`SECRET_PARAMS` used as a key anywhere inside *value*."""
    if depth > 64:
        raise _invalid("signed.params is nested too deeply")
    if isinstance(value, dict):
        for key, item in value.items():
            if key in SECRET_PARAMS:
                found.add(key)
            _secret_names(item, found, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _secret_names(item, found, depth + 1)
    return found


def _secrets_block(raw: Any, method: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _invalid("signed.secrets must be an object")
    own = METHOD_SECRET_PARAMS.get(method, frozenset())
    for key, value in raw.items():
        if key not in SECRET_PARAMS and key not in own:
            raise _invalid(f"signed.secrets cannot carry {key!r}")
        if key in own and not isinstance(value, str):
            raise _invalid(f"signed.secrets.{key} must be a string")
        strings = value if isinstance(value, list) else [value]
        if not all(isinstance(item, str) for item in strings):
            raise _invalid(f"signed.secrets.{key} must be a string or a list of strings")
    return dict(raw)


def _field(text: str) -> bytes:
    data = _utf8(text, "signed.secrets")
    return len(data).to_bytes(4, "big") + data


def secrets_message(salt: bytes, secrets: dict[str, str | list[str]]) -> bytes:
    """The bytes ``secretsHash`` is the SHA-256 of, for *secrets* under *salt*.

    ``SECRETS_CONTEXT``, the salt (:data:`SECRETS_SALT_BYTES`), the count of
    names, then per name in sorted order: the name, ``0x00`` and the value
    for a string, or ``0x01``, the count and each item for a list. Every
    count and every text's UTF-8 length is four bytes, big-endian, before
    it. The clients build the same bytes (``frontend/src/lib/secrets-commitment.ts``).
    """
    if len(salt) != SECRETS_SALT_BYTES:
        raise _invalid(f"signed.secretsSalt must be {SECRETS_SALT_BYTES} bytes")
    out = bytearray(SECRETS_CONTEXT)
    out += salt
    out += len(secrets).to_bytes(4, "big")
    for name in sorted(secrets):
        value = secrets[name]
        out += _field(name)
        if isinstance(value, str):
            out += b"\x00" + _field(value)
        else:
            out += b"\x01" + len(value).to_bytes(4, "big")
            for item in value:
                out += _field(item)
    return bytes(out)


def secrets_hash(salt: bytes, secrets: dict[str, str | list[str]]) -> str:
    """``secretsHash``: the hex SHA-256 of :func:`secrets_message`."""
    return hashlib.sha256(secrets_message(salt, secrets)).hexdigest()


def verify_signed_request(
    registry: DeviceRegistry,
    challenges: ChallengeStore,
    *,
    device_id: str | None,
    method: str,
    params: Any,
    rp: RelyingParty | None = None,
) -> SignedRequest:
    """Check a signed envelope for *method* from *device_id*; return what the handler gets.

    Raises :class:`SignedRequestError`. The nonce is spent last, after the
    signature has been checked, so a request that is not the device's cannot
    use up a nonce the device is about to sign with.

    *rp* is the gateway's WebAuthn relying party; without one a passkey's
    signature cannot be checked and is refused.
    """
    if not is_signed_envelope(params):
        raise _required(f"Method {method} needs a request signed by this device.")
    envelope = params["signed"]
    if not isinstance(envelope, dict) or not set(envelope) <= _ENVELOPE_KEYS:
        raise _invalid(
            "signed must be an object of params, statement, signature, secrets and"
            " secretsSalt (and authenticatorData, clientDataJSON from a passkey)"
        )
    text = envelope.get("params")
    statement = envelope.get("statement")
    signature = envelope.get("signature")
    if not isinstance(text, str) or len(text) > MAX_SIGNED_PARAMS_CHARS:
        raise _invalid("signed.params must be the params as JSON text")
    if not isinstance(statement, str) or not statement or len(statement) > MAX_STATEMENT_CHARS:
        raise _invalid("signed.statement must be the statement as JSON text")
    signature_bytes = _b64decode(signature, max_chars=2048)
    if not isinstance(signature, str) or signature_bytes is None:
        raise _invalid("signed.signature must be base64")
    secret_values = _secrets_block(envelope.get("secrets"), method)

    device = registry.get(device_id) if device_id else None
    if not device_id or device is None or registry.standing(device_id) is None:
        raise SignedRequestError("device.revoked", "This device is no longer paired.")

    try:
        claims = strict_json_object(statement)
    except ValueError as exc:
        raise _invalid(f"signed.statement is not acceptable JSON: {exc}") from exc
    if set(claims) == _STATEMENT_KEYS_V0:
        raise _invalid(
            "signed.statement has no secretsHash: this client signs requests in a form"
            " the gateway no longer takes. Update it."
        )
    if set(claims) != _STATEMENT_KEYS:
        raise _invalid("signed.statement must have exactly " + ", ".join(sorted(_STATEMENT_KEYS)))
    # After the statement's shape, so a client that predates both is told so.
    salt = _b64decode(envelope.get("secretsSalt"), max_chars=64)
    # A salt of one byte repeated is a constant, not a draw: the commitment
    # under it would be a way to test guesses. Its quality is the device's
    # duty; this refuses only what is plainly not random.
    if salt is None or len(salt) != SECRETS_SALT_BYTES or len(set(salt)) == 1:
        raise _invalid(
            f"signed.secretsSalt must be {SECRETS_SALT_BYTES} random bytes, base64url"
            " (a client that predates it must be updated)"
        )
    params_hash = hashlib.sha256(_utf8(text, "signed.params")).hexdigest()
    expires_at = claims["expiresAt"]
    if (
        claims["gatewayId"] != registry.gateway_id()
        or claims["deviceId"] != device_id
        or claims["method"] != method
        or claims["paramsHash"] != params_hash
        # The secrets are bound here, before anything is merged or spent.
        or claims["secretsHash"] != secrets_hash(salt, secret_values)
        or not isinstance(expires_at, int)
        or isinstance(expires_at, bool)
    ):
        raise _invalid("The signature is for another request.")

    # What was signed, as bytes: a raw key signs it; a passkey answers its hash.
    message = REQUEST_CONTEXT + _utf8(statement, "signed.statement")
    audit_signature = signature
    if device.key_format == "webauthn":
        authenticator_data = _b64decode(envelope.get("authenticatorData"), max_chars=2048)
        client_data = _b64decode(envelope.get("clientDataJSON"), max_chars=8192)
        if authenticator_data is None or client_data is None:
            raise _invalid(
                "A passkey's signed request carries authenticatorData and clientDataJSON."
            )
        if rp is None:
            raise _invalid("This gateway has no https public_origin to check a passkey against.")
        flags = verify_webauthn_assertion(
            device.pubkey,
            authenticator_data=authenticator_data,
            client_data_json=client_data,
            signature=signature_bytes,
            challenge=hashlib.sha256(message).digest(),
            rp=rp,
        )
        if flags is None:
            raise _invalid("The signature does not verify.")
        # The audit row keeps all three parts: the signature alone cannot be
        # checked later without the bytes it covers.
        audit_signature = json.dumps(
            {
                "signature": signature,
                "authenticatorData": envelope["authenticatorData"],
                "clientDataJSON": envelope["clientDataJSON"],
            },
            separators=(",", ":"),
        )
    elif device.key_format != "p256-raw" or not verify_p256(
        device.pubkey, message, signature_bytes
    ):
        raise _invalid("The signature does not verify.")

    try:
        signed_params = strict_json_object(text)
    except ValueError as exc:
        raise _invalid(f"signed.params is not acceptable JSON: {exc}") from exc
    # At any depth: a password one level down is hashed just the same.
    leaked = sorted(
        _secret_names(signed_params, set())
        | (METHOD_SECRET_PARAMS.get(method, frozenset()) & set(signed_params))
    )
    if leaked:
        raise SignedRequestError(
            "device.secret_in_signed_params",
            "A password or key must not be part of what is signed: send "
            + ", ".join(leaked)
            + " in signed.secrets.",
        )
    if method in DIGEST_REQUIRED:
        digest = signed_params.get("approvalDigest")
        if not isinstance(digest, str) or not digest.strip():
            raise _invalid(
                "A signed approval must name what it approves: params.approvalDigest is required."
            )
    check_unambiguous(method, signed_params)

    if challenges.now_ms() >= expires_at or not challenges.spend(
        claims["nonce"], device_id, method, expires_at
    ):
        raise _invalid("The request's nonce is unknown, used or expired. Ask for a new one.")

    return SignedRequest(
        device_id=device_id,
        method=method,
        params={**signed_params, **secret_values},
        signed_params=signed_params,
        params_hash=params_hash,
        statement=statement,
        signature=audit_signature,
    )


# ── What a signature must spell out ──────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Spelled:
    """What one signed trading write must spell out, in the params its handler reads.

    ``names``: params that name a token or a counterparty; each must be an
    address. ``wallet``: how the spending wallet is named -- ``"wallet"`` (an
    address in ``params.wallet``; ``params.wallets`` is not read and is
    refused), ``"wallets"`` (``params.wallets`` as a list of addresses or
    ``"all"``, or ``params.wallet`` as one address, never both: the handler
    reads ``wallets`` first). ``one_of``: spellings of which the handler reads
    only the first one present, so at most one may be sent (for a chain, a
    key counts as sent when it is there at all).
    ``pool``: the param that pins a pool by its id (32 bytes, never an
    address or a symbol), and what it must stand beside (``_check_pool``).
    """

    names: tuple[str, ...]
    wallet: str = "wallet"
    one_of: tuple[tuple[str, ...], ...] = ()
    pool: str | None = None


#: Every handler reads ``chainId`` before ``chain``.
_CHAIN = ("chainId", "chain")
_TO_CHAIN = ("toChainId", "toChain")
#: Spellings the handler reads whenever the first key is there, even as null
#: or "": both keys present is refused, not only both filled in.
_READ_WHEN_PRESENT = (_CHAIN, _TO_CHAIN)

#: Per trading write a browser signs. In a signed request each token,
#: counterparty and spending wallet must be an address, named in the param the
#: handler reads: the engine resolves a symbol or a missing wallet itself, and
#: the person would then have signed "USDC" while the engine picked the
#: contract. (``trading.lp.collect`` / ``lp.remove`` name a position, whose
#: owner pays, and so may an ``lp.add`` into ``toPosition``; the other signed
#: trading writes name a mandate, a trigger or an order by id, or are held to
#: an ``approvalDigest``.)
_ADDRESS_PARAMS: dict[str, _Spelled] = {
    "trading.swap": _Spelled(("tokenIn", "tokenOut"), "wallets", (_CHAIN,)),
    # ``recipients`` replaces ``to`` and its amount when both are sent.
    "trading.send": _Spelled(
        ("token", "to"),
        one_of=(
            _CHAIN,
            ("recipients", "to"),
            ("recipients", "amount"),
            ("recipients", "amountUsd"),
        ),
    ),
    "trading.bridge.create": _Spelled(("token",), one_of=(_CHAIN, _TO_CHAIN)),
    "trading.dca.create": _Spelled(("token", "quote"), one_of=(_CHAIN,)),
    "trading.trigger.create": _Spelled(("token", "quote"), one_of=(_CHAIN,)),
    "trading.bracket.create": _Spelled(("token", "quote"), one_of=(_CHAIN,)),
    # ``target`` is another name for ``token``. ``poolId`` pins the pool the
    # deposit goes into, beside the token it is laid out around.
    "trading.lp.add": _Spelled(
        ("token", "target", "quote"), one_of=(_CHAIN, ("token", "target")), pool="poolId"
    ),
    "trading.allowances.revoke": _Spelled(("token", "spender"), one_of=(_CHAIN,)),
    "trading.unwrap": _Spelled((), one_of=(_CHAIN,)),
}

#: Who asks and for which chat (``rpc_trading._initiator``).
_ASKED = ("initiator", "sessionKey")
#: What every signed trading write accepts: the params its handler in
#: ``rpc_trading`` reads. The sheet shows any other param as a raw row, which a
#: person may read as a term nobody keeps, so it is refused (``_check_read``).
#: ``tests/test_gateway/test_signed_trading_params.py`` holds this to the
#: handlers and to what the web console sends.
SIGNED_TRADING_PARAMS: dict[str, frozenset[str]] = {
    method: frozenset(names)
    for method, names in {
        "trading.allowances.revoke": (
            *_CHAIN, *_ASKED, "wallet", "token", "spender", "note", "wait",
        ),
        "trading.bracket.approve": ("bracketId", "approvalDigest"),
        "trading.bracket.create": (
            *_CHAIN, *_ASKED, "kind", "token", "quote", "takeProfit", "stopLoss", "trailPct",
            "amountUsd", "amountPct", "amount", "tpPct", "wallet", "slippagePct", "name",
            "validForSeconds",
        ),
        "trading.bracket.fire": ("bracketId", "leg", "wait"),
        "trading.bracket.resume": ("bracketId",),
        "trading.bridge.create": (
            *_CHAIN, *_TO_CHAIN, *_ASKED, "token", "amount", "amountUsd", "amountPct", "wallet",
            "minOutRaw", "expectedOutRaw", "note", "wait", "clientOrderId",
        ),
        "trading.dca.approve": ("mandateId", "approvalDigest"),
        "trading.dca.create": (
            *_CHAIN, *_ASKED, "token", "quote", "usdPerRun", "capUsd", "runsMax", "everySeconds",
            "maxPriceUsd", "wallet", "slippagePct", "name", "startNow",
        ),
        "trading.dca.resume": ("mandateId",),
        "trading.dca.run": ("mandateId", "wait"),
        "trading.dca.update": (
            "mandateId", "usdPerRun", "capUsd", "runsMax", "everySeconds", "maxPriceUsd", "name",
        ),
        "trading.lot.setCost": ("entryId", "costUsdPerToken"),
        "trading.lp.add": (
            *_CHAIN, *_ASKED, "token", "target", "poolId", "toPosition", "quote", "feePct", "usd",
            "amountBase", "amountQuote", "range", "wallet", "slippagePct", "note", "clientOrderId",
        ),
        "trading.lp.collect": (
            *_CHAIN, *_ASKED, "tokenId", "allowEmpty", "note", "clientOrderId",
        ),
        "trading.lp.remove": (
            *_CHAIN, *_ASKED, "tokenId", "pct", "slippagePct", "note", "clientOrderId",
        ),
        "trading.orders.approve": ("orderId", "approvalDigest", "wait"),
        "trading.probe": (),
        "trading.send": (
            *_CHAIN, *_ASKED, "wallet", "token", "recipients", "to", "amount", "amountUsd",
            "note", "wait", "clientOrderId",
        ),
        "trading.swap": (
            *_CHAIN, *_ASKED, "wallets", "wallet", "tokenIn", "tokenOut", "amountIn", "amountPct",
            "amountUsd", "slippagePct", "expectedOutRaw", "minOutRaw", "quoteId", "note", "wait",
            "clientOrderId",
        ),
        "trading.sync": ("wallet", "full"),
        "trading.tokens.hide": (*_CHAIN, "address", "hidden"),
        "trading.trigger.approve": ("triggerId", "approvalDigest"),
        "trading.trigger.create": (
            *_CHAIN, *_ASKED, "kind", "token", "quote", "direction", "price", "trailPct",
            "amountUsd", "amountPct", "amount", "wallet", "slippagePct", "name",
            "validForSeconds",
        ),
        "trading.trigger.fire": ("triggerId", "wait"),
        "trading.trigger.resume": ("triggerId",),
        "trading.unwrap": (*_CHAIN, "wallet", "amount"),
    }.items()
}  # fmt: skip
#: What one entry of a send's ``recipients`` holds.
SIGNED_RECIPIENT_PARAMS = frozenset({"to", "amount", "amountUsd"})


def _ambiguous(message: str) -> SignedRequestError:
    return SignedRequestError("trading.signed_params_ambiguous", message)


def _is_address(value: Any) -> bool:
    return isinstance(value, str) and _ADDRESS.fullmatch(value) is not None


def _check_pool(method: str, name: str, params: dict[str, Any]) -> None:
    """Hold a pool id a signed deposit pins to its shape and to the token beside it.

    The handler deposits into that pool or refuses. Alone it would be read as
    the token's own name, and the engine would then pick which of the pool's
    two tokens the amounts and the range are of: so a new position names its
    token too. A deposit into ``toPosition`` has its pool already; an id
    named there only has to be that pool's.
    """
    value = params.get(name)
    if value is None:
        return
    if not isinstance(value, str) or _POOL_ID.fullmatch(value) is None:
        raise _ambiguous(
            f"params.{name} must be a pool id (0x and 64 hex digits) in a signed request,"
            " not an address or a symbol."
        )
    if params.get("toPosition") not in (None, ""):
        return
    if all(params.get(key) in (None, "") for key in ("token", "target")):
        raise _ambiguous(
            f"Name the token's address in params.token beside params.{name} in a signed"
            f" request: {method} lays the position out around that token."
        )


def _check_read(method: str, params: dict[str, Any]) -> None:
    """Refuse a signed trading write with a param its handler does not read."""
    read = SIGNED_TRADING_PARAMS.get(method)
    if read is None:
        return
    unread = [name for name in params if name not in read]
    if unread == ["wallets"] and "wallet" in read:
        raise _ambiguous(
            f"{method} does not read params.wallets: name the wallet's address in params.wallet."
        )
    if unread:
        raise _ambiguous(_unread(method, "params", unread))
    recipients = params.get("recipients")
    for item in recipients if isinstance(recipients, list) else ():
        if isinstance(item, dict):
            unread = [name for name in item if name not in SIGNED_RECIPIENT_PARAMS]
            if unread:
                raise _ambiguous(_unread(method, "params.recipients[]", unread))


def _unread(method: str, where: str, names: list[str]) -> str:
    # A name is the client's own text: a few of them, cut short.
    named = ", ".join(f"{where}.{name[:40]}" for name in names[:5])
    return f"{method} does not read {named}: leave it out of what is signed."


def check_unambiguous(method: str, params: dict[str, Any]) -> None:
    """Refuse a signed trading write that leaves the engine something to pick.

    Nor may it carry a param the handler does not read (``_check_read``).

    Amounts as a share of the balance (``amountPct``), ``wallets: "all"`` on a
    swap (the one write that reads ``wallets``) and a quote refreshed inside
    the signed slippage are fine: those are terms, and they are in what was
    signed.
    """
    if method == "trading.bracket.fire" and params.get("leg") is None:
        # The handler would fire the leg nearest the price at that moment:
        # which side is sold would not be in what was signed.
        raise _ambiguous(
            'Name the leg in params.leg ("tp" or "sl") in a signed request: without it'
            " trading.bracket.fire picks the one nearest the price when it runs."
        )
    _check_read(method, params)
    rule = _ADDRESS_PARAMS.get(method)
    if rule is None:
        return
    for names in rule.one_of:
        if names in _READ_WHEN_PRESENT:
            sent = [name for name in names if name in params]
        else:
            sent = [name for name in names if params.get(name) not in (None, "")]
        if len(sent) > 1:
            raise _ambiguous(
                f"Send one of params.{' or params.'.join(sent)} in a signed request:"
                f" {method} reads only params.{sent[0]}."
            )
    for name in rule.names:
        value = params.get(name)
        if value is not None and not _is_address(value):
            raise _ambiguous(
                f"params.{name} must be a contract address in a signed request, not a symbol."
            )
    if rule.pool is not None:
        _check_pool(method, rule.pool, params)
    wallet = params.get("wallet")
    wallets = params.get("wallets")
    if rule.wallet == "wallets" and "wallets" in params:
        # Read whenever the key is there, even as null: null is the primary.
        if wallet is not None:
            raise _ambiguous(
                f"Send one of params.wallet or params.wallets in a signed request:"
                f" {method} reads only params.wallets."
            )
        if wallets != "all" and not (
            isinstance(wallets, list) and wallets and all(_is_address(w) for w in wallets)
        ):
            raise _ambiguous(
                'params.wallets must be a list of wallet addresses or "all" in a signed request.'
            )
        # The engine sells once per wallet; a repeat would be counted twice on the sheet.
        if isinstance(wallets, list) and len({w.lower() for w in wallets}) != len(wallets):
            raise _ambiguous("params.wallets must name each wallet once in a signed request.")
    else:
        # A deposit into a position that exists: its owner pays, as for a
        # collect or a remove, and the handler has no other wallet to pick.
        owner_pays = (
            method == "trading.lp.add"
            and wallet is None
            and params.get("toPosition") not in (None, "")
        )
        if not owner_pays and not _is_address(wallet):
            raise _ambiguous("params.wallet must name the wallet's address in a signed request.")
    recipients = params.get("recipients")
    if isinstance(recipients, list):
        for item in recipients:
            to = item.get("to") if isinstance(item, dict) else None
            if not _is_address(to):
                raise _ambiguous(
                    "Every recipient must be an address in a signed request, not a name."
                )


# ── Audit ────────────────────────────────────────────────────────────────────

_SUBJECT_KEYS = (
    ("order", "orderId"),
    ("batch", "batchId"),
    ("mandate", "mandateId"),
    ("trigger", "triggerId"),
    ("bracket", "bracketId"),
    ("wallet", "address"),
    ("device", "deviceId"),
    ("ticket", "ticketId"),
)


def audit_subject(signed: SignedRequest) -> tuple[str, str]:
    """``(subject_kind, subject_id)`` of a signed request, from its signed params."""
    for kind, key in _SUBJECT_KEYS:
        value = signed.signed_params.get(key)
        if isinstance(value, str) and value:
            return kind, value[:128]
    generic = signed.signed_params.get("id")
    if isinstance(generic, str) and generic:
        return signed.method.rsplit(".", 1)[0], generic[:128]
    return signed.method.rsplit(".", 1)[0], ""


def record_signed_request(signed: SignedRequest) -> None:
    """Write the audit row of an accepted signed request (ledger ``approvals``).

    Raises when the ledger cannot be written: a signed request that leaves
    no record is not carried out.
    """
    from agentos.trading import get_trading_service

    kind, subject_id = audit_subject(signed)
    digest = signed.signed_params.get("approvalDigest")
    get_trading_service().ledger.record_approval(
        device_id=signed.device_id,
        method=signed.method,
        subject_kind=kind,
        subject_id=subject_id,
        digest=digest if isinstance(digest, str) and digest else signed.params_hash,
        statement=signed.statement,
        signature=signed.signature,
    )


_challenges = ChallengeStore()


def get_challenge_store() -> ChallengeStore:
    return _challenges


__all__ = [
    "CHALLENGE_TTL_MS",
    "DIGEST_REQUIRED",
    "MAX_SAFE_INTEGER",
    "METHOD_SECRET_PARAMS",
    "REQUEST_CONTEXT",
    "SECRETS_CONTEXT",
    "SECRETS_SALT_BYTES",
    "STATEMENT_VERSION",
    "SECRET_PARAMS",
    "SIGNED_RECIPIENT_PARAMS",
    "SIGNED_TRADING_PARAMS",
    "ChallengeStore",
    "SignedRequest",
    "SignedRequestError",
    "request_challenge",
    "audit_subject",
    "check_unambiguous",
    "get_challenge_store",
    "is_signed_envelope",
    "record_signed_request",
    "request_message",
    "secrets_hash",
    "secrets_message",
    "strict_json_object",
    "verify_signed_request",
]
