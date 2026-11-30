"""``agentos console --unlock``: a single-use nonce, never the operator file secret, in the link.

The link carries ``#unlock=<nonce>``. The console redeems it on its own WebSocket; the gateway
makes that connection the operator's and hands back a session proof (kept as a digest in memory)
that the tab presents on reconnect. This pins the properties the link's exposure (argv, browser
history) relies on: a nonce works once, expires, is bound to the connection that redeems it, is
refused to an agent's connection, and never turns into the file secret.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import (
    UNLOCK_NONCE_TTL_S,
    AgentSurface,
    get_agent_surface,
    operator_standing,
)
from agentos.gateway.app import create_gateway_app
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_persist import persist_config
from agentos.gateway.rpc import RpcContext, get_dispatcher

_HEADERS = {"host": "127.0.0.1:18791"}


@pytest.fixture(autouse=True)
def _clean() -> Any:
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()


@pytest.fixture
def secret(tmp_path: Path) -> str:
    path = get_agent_surface().ensure_operator_file(tmp_path / "home")
    return path.read_text(encoding="utf-8").strip()


def _access(auth: dict[str, Any], *, file_secret: bool = True) -> AccessContext:
    base = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False, agent=None
    )
    return get_agent_surface().attach(base, auth, file_secret=file_secret)


# ── the surface: mint, redeem, proof ─────────────────────────────────────────


def test_a_nonce_is_redeemed_once_for_a_session_proof() -> None:
    surface = AgentSurface()
    nonce, ttl = surface.mint_unlock_nonce()
    assert ttl == UNLOCK_NONCE_TTL_S == 120.0

    proof = surface.redeem_unlock_nonce(nonce)

    assert proof and proof != nonce
    assert surface.redeem_unlock_nonce(nonce) is None  # never grants anything twice
    assert surface.is_session_proof(proof)
    assert not surface.is_session_proof(nonce)


def test_an_expired_nonce_is_refused_and_spent() -> None:
    surface = AgentSurface()
    now = [1000.0]
    surface._clock = lambda: now[0]
    nonce, _ = surface.mint_unlock_nonce()
    now[0] += UNLOCK_NONCE_TTL_S + 1
    assert surface.redeem_unlock_nonce(nonce) is None
    now[0] -= UNLOCK_NONCE_TTL_S + 1  # even clock skew back does not revive it
    assert surface.redeem_unlock_nonce(nonce) is None


def test_unknown_or_malformed_nonces_are_refused() -> None:
    surface = AgentSurface()
    surface.mint_unlock_nonce()
    for bad in (None, "", "x", 5, {"a": 1}, "A" * 4000):
        assert surface.redeem_unlock_nonce(bad) is None


def test_only_digests_are_kept() -> None:
    surface = AgentSurface()
    nonce, _ = surface.mint_unlock_nonce()
    proof = surface.redeem_unlock_nonce(nonce)
    assert proof is not None
    state = repr(vars(surface))
    assert nonce not in state and proof not in state


def test_the_nonces_are_capped_and_a_restart_drops_everything() -> None:
    surface = AgentSurface()
    first, _ = surface.mint_unlock_nonce()
    for _ in range(10):
        surface.mint_unlock_nonce()
    assert surface.redeem_unlock_nonce(first) is None  # the oldest was dropped
    nonce, _ = surface.mint_unlock_nonce()
    proof = surface.redeem_unlock_nonce(nonce)
    surface.reset()
    assert not surface.is_session_proof(proof)


def test_a_proof_makes_the_websocket_the_operator_and_can_be_revoked(secret: str) -> None:
    surface = get_agent_surface()
    proof = surface.redeem_unlock_nonce(surface.mint_unlock_nonce()[0])
    access = _access({"operatorProof": proof})
    assert access.agent is None
    assert operator_standing(access, {"operatorProof": proof}) == {
        "proved": True,
        "via": None,
        "presented": True,
    }
    assert surface.revoke_session_proof(proof) is True
    assert _access({"operatorProof": proof}).agent.via == "unbound"  # type: ignore[union-attr]
    assert surface.revoke_session_proof(proof) is False


def test_a_proof_is_worth_what_the_file_secret_is_worth(secret: str) -> None:
    surface = get_agent_surface()
    proof = surface.redeem_unlock_nonce(surface.mint_unlock_nonce()[0])
    # Never over HTTP.
    assert _access({"operatorProof": proof}, file_secret=False).agent.via == "unbound"  # type: ignore[union-attr]
    # Not while an agent command runs.
    with surface.exec_window("agent:main:chat-1"):
        assert _access({"operatorProof": proof}).agent.via == "window"  # type: ignore[union-attr]
    # Not next to an agent token.
    token = surface.mint_token("agent:main:chat-1", "main")
    assert _access({"agentToken": token, "operatorProof": proof}).agent.via == "token"  # type: ignore[union-attr]
    # Not for an agent's process.
    base = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False
    )
    bound = surface.attach(base, {"operatorProof": proof}, agent_process=True)
    assert bound.agent is not None and bound.agent.via == "process"


# ── the RPCs ─────────────────────────────────────────────────────────────────


async def _call(method: str, params: Any, access: AccessContext, grant: Any = None) -> Any:
    ctx = RpcContext(conn_id="c", access=access, grant_operator=grant)
    return await get_dispatcher().dispatch("r", method, params, ctx)


async def test_only_the_operator_mints(secret: str) -> None:
    res = await _call("operator.unlock.mint", {}, _access({"operatorSecret": secret}))
    assert res.ok, res.error
    assert res.payload["expiresInMs"] == 120_000
    assert secret not in str(res.payload) and res.payload["nonce"] != secret

    for auth in ({}, {"agentToken": get_agent_surface().mint_token("agent:main:c", "main")}):
        refused = await _call("operator.unlock.mint", {}, _access(auth))
        assert refused.error.code == "operator.operator_required"


async def test_redeeming_grants_the_calling_connection_once(secret: str) -> None:
    nonce = (await _call("operator.unlock.mint", {}, _access({"operatorSecret": secret}))).payload[
        "nonce"
    ]
    granted: list[str] = []
    unbound = _access({})

    res = await _call(
        "operator.unlock.redeem", {"nonce": nonce}, unbound, lambda: granted.append("a")
    )

    assert res.ok, res.error
    assert granted == ["a"]
    assert res.payload["operator"]["proved"] is True
    assert get_agent_surface().is_session_proof(res.payload["proof"])
    assert secret not in str(res.payload)

    replay = await _call(
        "operator.unlock.redeem", {"nonce": nonce}, _access({}), lambda: granted.append("b")
    )
    assert replay.error.code == "operator.unlock_invalid"
    assert granted == ["a"]  # a replayed nonce grants nothing, on any connection


async def test_an_agents_connection_cannot_redeem_and_the_nonce_survives(secret: str) -> None:
    surface = get_agent_surface()
    nonce, _ = surface.mint_unlock_nonce()
    granted: list[str] = []
    token = surface.mint_token("agent:main:chat-1", "main")
    agent_access = [
        _access({"agentToken": token}),
        _access({"agentToken": "made-up"}),
        surface.attach(
            AccessContext(
                surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False
            ),
            {},
            agent_process=True,
        ),
    ]
    with surface.exec_window("agent:main:chat-1"):
        agent_access.append(_access({"operatorSecret": secret}))
    for access in agent_access:
        res = await _call(
            "operator.unlock.redeem", {"nonce": nonce}, access, lambda: granted.append("x")
        )
        assert res.error.code == "operator.operator_required"
    assert granted == []
    # The operator's own console can still spend it.
    ok = await _call(
        "operator.unlock.redeem", {"nonce": nonce}, _access({}), lambda: granted.append("o")
    )
    assert ok.ok and granted == ["o"]


async def test_redeem_needs_a_live_connection_and_a_string_nonce() -> None:
    nonce, _ = get_agent_surface().mint_unlock_nonce()
    no_conn = await _call("operator.unlock.redeem", {"nonce": nonce}, _access({}), None)
    assert no_conn.error.code == "operator.unlock_unavailable"
    bad = await _call("operator.unlock.redeem", {"nonce": 7}, _access({}), lambda: None)
    assert bad.error.code == "operator.unlock_invalid"
    assert (
        await _call("operator.unlock.redeem", None, _access({}), lambda: None)
    ).error is not None


async def test_a_console_locks_its_own_session(secret: str) -> None:
    surface = get_agent_surface()
    proof = surface.redeem_unlock_nonce(surface.mint_unlock_nonce()[0])
    res = await _call(
        "operator.session.revoke", {"proof": proof}, _access({"operatorProof": proof})
    )
    assert res.payload == {"revoked": True}
    assert not surface.is_session_proof(proof)
    agent = await _call("operator.session.revoke", {"proof": "x"}, _access({}))
    assert agent.error.code == "operator.operator_required"


async def test_revoke_all_is_the_operators_and_ends_every_session(secret: str) -> None:
    surface = get_agent_surface()
    proofs = [surface.redeem_unlock_nonce(surface.mint_unlock_nonce()[0]) for _ in range(3)]
    spare, _ = surface.mint_unlock_nonce()

    token = surface.mint_token("agent:main:c", "main")
    for auth in ({}, {"agentToken": token}):  # unbound and token-bound alike
        refused = await _call("operator.session.revoke_all", {}, _access(auth))
        assert refused.error.code == "operator.operator_required"
    assert all(surface.is_session_proof(p) for p in proofs)

    res = await _call("operator.session.revoke_all", {}, _access({"operatorSecret": secret}))
    assert res.payload == {"revoked": 3}
    assert not any(surface.is_session_proof(p) for p in proofs)
    assert surface.redeem_unlock_nonce(spare) is None


# ── over a real socket ───────────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    cfg = GatewayConfig(state_dir=str(tmp_path / "state"))
    cfg.config_path = str(tmp_path / "cfg.toml")
    persist_config(cfg)
    return TestClient(create_gateway_app(cfg), client=("127.0.0.1", 50000))


@contextmanager
def _socket(client: TestClient, auth: dict[str, str]) -> Iterator[SimpleNamespace]:
    with client.websocket_connect("/ws", headers=_HEADERS) as ws:
        ws.receive_json()
        params = {"minProtocol": 3, "maxProtocol": 3, "auth": auth}
        ws.send_json({"type": "req", "id": "c", "method": "connect", "params": params})
        hello = ws.receive_json()
        assert hello["type"] == "hello-ok"
        counter = iter(range(1000))

        def call(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            rid = f"r{next(counter)}"
            ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
            while True:
                frame = ws.receive_json()
                if frame.get("type") == "res" and frame.get("id") == rid:
                    return frame

        yield SimpleNamespace(hello=hello, call=call)


def _decide_error(sock: SimpleNamespace) -> str | None:
    frame = sock.call("setup.proposals.approve", {"id": "x", "contentHash": "y"})
    return (frame.get("error") or {}).get("code")


def test_the_link_flow_end_to_end(client: TestClient, secret: str) -> None:
    with _socket(client, {"operatorSecret": secret}) as cli:
        minted = cli.call("operator.unlock.mint")
    nonce = minted["payload"]["nonce"]

    with _socket(client, {}) as tab:
        assert tab.hello["auth"]["operator"]["proved"] is False
        assert _decide_error(tab) == "setup.operator_required"
        res = tab.call("operator.unlock.redeem", {"nonce": nonce})
        proof = res["payload"]["proof"]
        # The same connection is now the operator's, with no reconnect.
        assert _decide_error(tab) != "setup.operator_required"

        # Bound to that connection: a second tab replaying the nonce gets nothing.
        with _socket(client, {}) as other:
            replay = other.call("operator.unlock.redeem", {"nonce": nonce})
            assert replay["error"]["code"] == "operator.unlock_invalid"
            assert _decide_error(other) == "setup.operator_required"

    assert secret not in str(res) and secret not in str(minted)

    # The tab reconnects with the proof, never the secret.
    with _socket(client, {"operatorProof": proof}) as again:
        assert again.hello["auth"]["operator"] == {"proved": True, "via": None, "presented": True}
        assert _decide_error(again) != "setup.operator_required"
        assert again.call("operator.session.revoke", {"proof": proof})["payload"] == {
            "revoked": True
        }
    with _socket(client, {"operatorProof": proof}) as stale:
        assert stale.hello["auth"]["operator"]["proved"] is False
        assert stale.hello["auth"]["operator"]["presented"] is True


def test_an_agent_token_socket_cannot_redeem(client: TestClient, secret: str) -> None:
    surface = get_agent_surface()
    nonce, _ = surface.mint_unlock_nonce()
    token = surface.mint_token("agent:main:chat-1", "main")
    with _socket(client, {"agentToken": token}) as agent:
        res = agent.call("operator.unlock.redeem", {"nonce": nonce})
        assert res["error"]["code"] == "operator.operator_required"
        assert _decide_error(agent) == "setup.operator_required"
    with _socket(client, {}) as tab:
        assert tab.call("operator.unlock.redeem", {"nonce": nonce})["ok"] is True


def test_an_agents_process_presenting_the_file_secret_is_still_the_agents(secret: str) -> None:
    base = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False
    )
    bound = get_agent_surface().attach(base, {"operatorSecret": secret}, agent_process=True)
    assert bound.agent is not None and bound.agent.via == "process"
