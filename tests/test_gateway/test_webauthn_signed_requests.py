"""A paired browser signs a request with its passkey: one assertion per command.

The same checks as ``test_signed_requests`` (a raw device key), with the
signature being a WebAuthn assertion whose challenge is the hash of the
statement. Runs through the real dispatcher and trading service.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from agentos.gateway import signed_requests as signing
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AuthConfig, DevicesConfig, GatewayConfig
from agentos.gateway.devices import get_device_registry, relying_party
from agentos.gateway.middleware import SecurityHeadersMiddleware
from agentos.gateway.rpc import RpcContext
from agentos.gateway.signed_requests import request_challenge, request_message
from tests.test_gateway.test_rpc_trading import (  # noqa: F401
    PASSWORD,
    call,
    ctx,
    stack,
)
from tests.test_gateway.test_signed_requests import (  # noqa: F401
    _approvals,
    _Clock,
    _funded,
    _Key,
    clock,
)
from tests.test_gateway.test_webauthn_devices import (
    NEIGHBOUR,
    ORIGIN,
    RP_ID,
    UP,
    Passkey,
    RsaPasskey,
    _b64url,
)

_SEAL = b"s" * 32


class Browser:
    """One paired browser: its passkey, its device id, and its session's context."""

    def __init__(self, stack: dict[str, Any], tmp_path: Path) -> None:  # noqa: F811
        stack["config"].gateway.public_origin = ORIGIN
        self.config = stack["config"]
        self.registry = get_device_registry()
        self.registry.reset()
        self.registry.configure(path=tmp_path / "devices" / "devices.json", seal_key=lambda: _SEAL)
        self.passkey = Passkey()
        self.id = self.registry.add(
            label="phone",
            pubkey=self.passkey.spki,
            key_format="webauthn",
            credential_id=self.passkey.credential_id,
        ).device_id
        self.ctx = self.context()

    def context(self, device_id: str | None = None) -> RpcContext:
        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via="device_session",
            device_id=device_id or self.id,
            private_transport=True,
        )
        return RpcContext(conn_id="browser-conn", access=access, config=self.config)

    def statement(self, method: str, text: str, secrets_hash: str) -> str:
        nonce, expires_at = signing.get_challenge_store().mint(self.id, method)
        return json.dumps(
            {
                "gatewayId": self.registry.gateway_id(),
                "deviceId": self.id,
                "method": method,
                "paramsHash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "secretsHash": secrets_hash,
                "nonce": nonce,
                "expiresAt": expires_at,
            },
            separators=(",", ":"),
        )

    def envelope(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        secrets: dict[str, Any] | None = None,
        challenge: bytes | None = None,
        passkey: Passkey | None = None,
        drop: tuple[str, ...] = (),
        **assertion: Any,
    ) -> dict[str, Any]:
        """A request signed by the passkey; ``challenge`` overrides what it answers."""
        text = json.dumps(params or {}, separators=(",", ":"))
        salt = os.urandom(signing.SECRETS_SALT_BYTES)
        statement = self.statement(method, text, signing.secrets_hash(salt, secrets or {}))
        answer = (passkey or self.passkey).assertion(
            challenge if challenge is not None else request_challenge(statement), **assertion
        )
        signed: dict[str, Any] = {
            "params": text,
            "statement": statement,
            "signature": _b64url(answer["signature"]),
            "authenticatorData": _b64url(answer["authenticator_data"]),
            "clientDataJSON": _b64url(answer["client_data_json"]),
            "secretsSalt": _b64url(salt),
        }
        if secrets is not None:
            signed["secrets"] = secrets
        for name in drop:
            del signed[name]
        return {"signed": signed}


@pytest.fixture
def browser(stack: dict[str, Any], tmp_path: Path, clock: _Clock) -> Iterator[Browser]:  # noqa: F811
    browser = Browser(stack, tmp_path)
    yield browser
    browser.registry.reset()


async def _locked(ctx: RpcContext, stack: dict[str, Any]) -> None:  # noqa: F811
    await _funded(ctx, stack)
    await call("wallet.lock", {}, ctx)


async def test_a_browser_session_alone_does_not_unlock_the_vault(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    await _locked(ctx, stack)
    res = await call("wallet.unlock", {"password": PASSWORD}, browser.ctx)
    assert res.ok is False and res.error.code == "device.signature_required"
    assert _approvals(stack) == []


async def test_a_request_signed_by_the_passkey_is_carried_out_and_recorded(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    await _locked(ctx, stack)
    request = browser.envelope("wallet.unlock", {}, secrets={"password": PASSWORD})
    res = await call("wallet.unlock", request, browser.ctx)
    assert res.ok, res.error
    assert res.payload == {"unlocked": True}

    (row,) = _approvals(stack)
    assert row["method"] == "wallet.unlock" and row["device_id"] == browser.id
    # The row can be checked again later: it keeps the assertion's three parts.
    kept = json.loads(row["signature"])
    assert set(kept) == {"signature", "authenticatorData", "clientDataJSON"}
    assert kept["signature"] == request["signed"]["signature"]
    assert PASSWORD not in json.dumps(row)


async def test_a_request_signed_by_an_rsa_passkey_is_carried_out(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    """Windows Hello without ES256 signs RS256: a longer signature, the same checks."""
    await _locked(ctx, stack)
    browser.passkey = RsaPasskey()
    browser.id = browser.registry.add(
        label="pc",
        pubkey=browser.passkey.spki,
        key_format="webauthn",
        credential_id=browser.passkey.credential_id,
    ).device_id
    stranger = browser.envelope("wallet.unlock", {}, passkey=Passkey())
    res = await call("wallet.unlock", stranger, browser.context())
    assert res.ok is False and res.error.code == "device.signature_invalid"
    request = browser.envelope("wallet.unlock", {}, secrets={"password": PASSWORD})
    res = await call("wallet.unlock", request, browser.context())
    assert res.ok, res.error


async def test_a_secret_swapped_beside_a_passkey_signature_is_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    """The passkey's challenge is the statement's hash, and the statement commits to the secrets."""
    await _funded(ctx, stack)
    secrets = {"password": PASSWORD, "newPassword": "the password the owner chose"}
    request = browser.envelope("wallet.changePassword", {}, secrets=secrets)
    request["signed"]["secrets"]["newPassword"] = "a password nobody confirmed"
    res = await call("wallet.changePassword", request, browser.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    assert _approvals(stack) == []
    request = browser.envelope("wallet.changePassword", {}, secrets=secrets)
    res = await call("wallet.changePassword", request, browser.ctx)
    assert res.ok, res.error


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"origin": NEIGHBOUR}, "another site's page asked the passkey"),
        ({"origin": "http://" + RP_ID}, "a plain-http page"),
        ({"rp_id": "laptop.tail1234.ts.net"}, "a passkey of another relying party"),
        ({"flags": UP}, "the person was not verified"),
        ({"kind": "webauthn.create"}, "a registration, not an assertion"),
        ({"challenge": os.urandom(32)}, "an assertion over something else (a sign-in)"),
        ({"passkey": Passkey()}, "another passkey"),
        ({"drop": ("authenticatorData",)}, "no authenticator data"),
        ({"drop": ("clientDataJSON",)}, "no client data"),
    ],
)
async def test_an_assertion_that_is_not_this_request_is_refused(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
    change: dict[str, Any],
    why: str,
) -> None:
    await _locked(ctx, stack)
    request = browser.envelope("wallet.unlock", {}, secrets={"password": PASSWORD}, **change)
    res = await call("wallet.unlock", request, browser.ctx)
    assert res.ok is False, why
    assert res.error.code == "device.signature_invalid", why
    assert _approvals(stack) == []
    status = await call("wallet.status", {}, ctx)
    assert status.payload["unlocked"] is False, why


async def test_the_assertion_covers_the_params(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    """Params swapped under a valid assertion do not match its statement."""
    await _funded(ctx, stack)
    request = browser.envelope("trading.tokens.hide", {"chainId": 8453, "token": "0x" + "11" * 20})
    request["signed"]["params"] = json.dumps({"chainId": 8453, "token": "0x" + "22" * 20})
    res = await call("trading.tokens.hide", request, browser.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"


async def test_an_assertion_is_good_for_one_request(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    await _locked(ctx, stack)
    request = browser.envelope("wallet.unlock", {}, secrets={"password": PASSWORD})
    assert (await call("wallet.unlock", request, browser.ctx)).ok
    await call("wallet.lock", {}, ctx)
    again = await call("wallet.unlock", request, browser.ctx)
    assert again.ok is False and again.error.code == "device.signature_invalid"
    # Nor does it carry over to another method.
    other = await call("wallet.setUnlockMode", request, browser.ctx)
    assert other.ok is False and other.error.code == "device.signature_invalid"


async def test_a_raw_key_signature_is_not_a_passkeys(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    """The statement signed the way a CLI key signs it is not an assertion."""
    await _locked(ctx, stack)
    request = browser.envelope("wallet.unlock", {}, secrets={"password": PASSWORD})
    statement = request["signed"]["statement"]
    request["signed"]["signature"] = _Key().sign(request_message(statement))
    res = await call("wallet.unlock", request, browser.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"


async def test_a_gateway_without_its_https_origin_checks_no_passkey(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    await _locked(ctx, stack)
    request = browser.envelope("wallet.unlock", {}, secrets={"password": PASSWORD})
    browser.config.gateway.public_origin = ""
    res = await call("wallet.unlock", request, browser.ctx)
    assert res.ok is False and res.error.code == "device.signature_invalid"
    challenge = await call("devices.challenge", {"method": "wallet.unlock"}, browser.ctx)
    assert challenge.ok is False and challenge.error.code == "devices.web_unavailable"


async def test_devices_challenge_tells_a_browser_which_passkey_to_ask(
    ctx: RpcContext,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    browser: Browser,
) -> None:
    res = await call("devices.challenge", {"method": "config.patch"}, browser.ctx)
    assert res.ok, res.error
    assert res.payload["credentialId"] == browser.passkey.credential_id
    assert res.payload["rpId"] == RP_ID
    assert res.payload["deviceId"] == browser.id
    assert res.payload["statementVersion"] == 2

    # The flow the console runs: statement from the answer, challenge from the statement.
    text = "{}"
    statement = json.dumps(
        {
            "gatewayId": res.payload["gatewayId"],
            "deviceId": res.payload["deviceId"],
            "method": "wallet.unlock",
            "paramsHash": hashlib.sha256(text.encode()).hexdigest(),
            "secretsHash": signing.secrets_hash(b"\x07" * 32, {}),
            "nonce": res.payload["nonce"],
            "expiresAt": res.payload["expiresAt"],
        }
    )
    assert request_challenge(statement) == hashlib.sha256(request_message(statement)).digest()


def test_a_request_challenge_is_not_the_bare_statement_hash() -> None:
    """The context string is in the challenge, so no other protocol's hash stands in."""
    statement = '{"method":"wallet.unlock"}'
    assert request_challenge(statement) != hashlib.sha256(statement.encode()).digest()
    assert len(request_challenge(statement)) == 32


# ── What a browser may still write without its passkey ───────────────────────


def test_the_unsigned_settings_patch_reaches_no_owner_only_setting() -> None:
    """``config.patch.safe`` is in the session class: its keys must stay harmless."""
    from agentos.config_roots import (
        AGENT_REFUSED_CONFIG_ROOTS,
        OPERATOR_ONLY_CONFIG_ROOTS,
        OPERATOR_ONLY_ENTRY_FIELDS,
    )
    from agentos.gateway.rpc.device_classes import DEVICE_METHOD_CLASSES
    from agentos.gateway.rpc_config import _SAFE_WRITE_PATCH_PATHS

    table = DEVICE_METHOD_CLASSES["device_session"]
    assert table["config.patch.safe"] == "session"
    for method in ("config.patch", "config.set", "config.apply"):
        assert table[method] == "signed", method

    def under(path: str, root: str) -> bool:
        return path == root or path.startswith(root + ".") or root.startswith(path + ".")

    guarded = (*OPERATOR_ONLY_CONFIG_ROOTS, *AGENT_REFUSED_CONFIG_ROOTS)
    for path in sorted(_SAFE_WRITE_PATCH_PATHS):
        assert not any(under(path, root) for root in guarded), path
        for root, fields in OPERATOR_ONLY_ENTRY_FIELDS.items():
            assert not under(path, root), path
            assert path.rsplit(".", 1)[-1] not in fields, path


# ── The console's Content-Security-Policy ───────────────────────────────────


def _policy(config: GatewayConfig | None) -> dict[str, str]:
    app = Starlette(
        routes=[Route("/control/", lambda _request: PlainTextResponse("ok"))],
        middleware=[Middleware(SecurityHeadersMiddleware, path_prefix="/control", config=config)],
    )
    header = TestClient(app).get("/control/").headers["content-security-policy"]
    directives = [part.strip() for part in header.split(";") if part.strip()]
    return {d.split(" ", 1)[0]: d.split(" ", 1)[1] if " " in d else "" for d in directives}


def test_the_console_cannot_be_framed_rebased_or_posted_elsewhere() -> None:
    policy = _policy(None)
    # 'self', not 'none': the console's own page carries a <base> for its
    # mount path (frontend/index.html), which 'none' would make the browser
    # drop along with every relative asset URL.
    assert policy["base-uri"] == "'self'"
    assert policy["object-src"] == "'none'"
    assert policy["form-action"] == "'self'"
    assert policy["frame-ancestors"] == "'none'"
    assert policy["script-src"] == "'self'"
    # Remote gateway profiles: any WebSocket host, unless devices are required.
    assert policy["connect-src"] == "'self' ws: wss:"


def test_a_gateway_that_takes_signed_commands_serves_a_console_that_talks_only_to_it() -> None:
    config = GatewayConfig(
        auth=AuthConfig(mode="token", token="t" * 32, devices=DevicesConfig(mode="required"))
    )
    config.gateway.public_origin = ORIGIN
    assert relying_party(config) is not None
    assert _policy(config)["connect-src"] == f"'self' wss://{RP_ID}"

    config.gateway.public_origin = "https://box.example:8443"
    assert _policy(config)["connect-src"] == "'self' wss://box.example:8443"

    # No https origin declared: no browser pairs, and the console still talks to itself only.
    config.gateway.public_origin = ""
    assert _policy(config)["connect-src"] == "'self'"

    config.auth.devices.mode = "off"
    assert _policy(config)["connect-src"] == "'self' ws: wss:"
