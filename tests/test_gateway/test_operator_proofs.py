"""Remembered consoles: a durable, sliding, revocable proof kept as a digest in the gateway DB."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, AgentSurface, get_agent_surface
from agentos.gateway.auth import AccessContext
from agentos.gateway.operator_proofs import (
    DAY_MS,
    MAX_LIFETIME_DAYS,
    MAX_PROOFS,
    OperatorProofStore,
    clean_label,
)
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.session.storage import SessionStorage

T0 = 1_750_000_000_000


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> int:
        return self.now

    def days(self, n: float) -> None:
        self.now += int(n * DAY_MS)


@pytest.fixture
async def storage(tmp_path: Path):
    db = await SessionStorage.open(str(tmp_path / "gateway.db"))
    yield db
    await db.close()


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _store(storage: SessionStorage, clock: Clock, days: int = 30) -> OperatorProofStore:
    store = OperatorProofStore(clock_ms=clock, lifetime_days=lambda: days)
    store.bind_storage(storage)
    return store


async def test_a_proof_is_stored_as_a_digest_and_never_as_itself(storage, clock, tmp_path) -> None:
    store = _store(storage, clock)

    proof = store.mint("Chrome on Linux")
    await store.flush()

    (row,) = await storage.list_operator_proofs()
    assert row["label"] == "Chrome on Linux"
    assert row["created_at"] == row["last_used_at"] == T0
    assert row["expires_at"] == T0 + 30 * DAY_MS
    assert proof not in row.values() and row["digest"] != proof
    raw = sqlite3.connect(tmp_path / "gateway.db")
    try:
        dump = "\n".join(raw.iterdump())
    finally:
        raw.close()
    assert proof not in dump


async def test_a_proof_is_valid_until_it_expires_and_then_it_is_gone(storage, clock) -> None:
    store = _store(storage, clock)
    proof = store.mint()
    await store.flush()

    clock.days(29)
    assert store.is_valid(proof) is True
    clock.days(31)
    assert store.is_valid(proof) is False
    await store.flush()

    assert await storage.list_operator_proofs() == []
    assert store.is_valid(proof) is False


async def test_each_use_slides_the_expiry_forward(storage, clock) -> None:
    store = _store(storage, clock)
    proof = store.mint()

    for _ in range(3):
        clock.days(20)  # 60 days in all: far past the 30 of one lifetime
        assert store.is_valid(proof) is True
    await store.flush()

    (row,) = await storage.list_operator_proofs()
    assert row["last_used_at"] == clock.now
    assert row["expires_at"] == clock.now + 30 * DAY_MS
    assert store.list()[0]["lastUsedAt"] == clock.now


async def test_sliding_stops_at_the_absolute_maximum_from_creation(storage, clock) -> None:
    store = _store(storage, clock)
    created = clock.now
    proof = store.mint()

    for _ in range(4):
        clock.days(20)  # used every 20 days, so the sliding window never lapses
        assert store.is_valid(proof) is True
    # 80 days in: the window slid to 90 days from creation, not to 110.
    assert store.list()[0]["expiresAt"] == created + MAX_LIFETIME_DAYS * DAY_MS
    clock.days(9)
    assert store.is_valid(proof) is True  # day 89
    clock.days(2)
    assert store.is_valid(proof) is False  # day 91: unlock the browser again
    await store.flush()
    assert await storage.list_operator_proofs() == []


async def test_a_restart_applies_the_absolute_maximum_to_stored_rows(storage, clock) -> None:
    first = _store(storage, clock)
    first.mint()
    await first.flush()
    (row,) = await storage.list_operator_proofs()
    # A row written before the cap existed, with a window reaching past 90 days.
    await storage.touch_operator_proof(row["id"], clock.now, clock.now + 200 * DAY_MS)
    clock.days(91)

    second = _store(storage, clock, days=365)

    assert await second.load() == 0


async def test_the_least_recently_used_proof_is_evicted_first(storage, clock) -> None:
    store = _store(storage, clock)
    proofs = [store.mint() for _ in range(MAX_PROOFS)]
    clock.days(1)
    assert store.is_valid(proofs[0]) is True  # the oldest, but just used

    store.mint()  # the store is full: one goes

    assert store.is_valid(proofs[0]) is True
    assert store.is_valid(proofs[1]) is False


async def test_the_lifetime_is_configurable(storage, clock) -> None:
    store = _store(storage, clock, days=2)
    proof = store.mint()

    clock.days(1)
    assert store.is_valid(proof) is True
    clock.days(2.5)
    assert store.is_valid(proof) is False
    assert store.lifetime_days() == 2


async def test_a_proof_survives_a_gateway_restart(storage, clock) -> None:
    first = _store(storage, clock)
    proof = first.mint("Safari")
    clock.days(3)
    assert first.is_valid(proof)
    await first.flush()

    second = _store(storage, clock)  # a new process: nothing in memory
    assert second.is_valid(proof) is False
    assert await second.load() == 1

    assert second.is_valid(proof) is True
    assert second.list()[0]["label"] == "Safari"


async def test_a_restart_drops_the_proofs_that_expired_meanwhile(storage, clock) -> None:
    first = _store(storage, clock)
    proof = first.mint()
    await first.flush()
    clock.days(40)

    second = _store(storage, clock)

    assert await second.load() == 0
    assert second.is_valid(proof) is False
    assert await storage.list_operator_proofs() == []


async def test_revoking_one_proof_leaves_the_others(storage, clock) -> None:
    store = _store(storage, clock)
    one, two = store.mint("one"), store.mint("two")
    await store.flush()

    assert store.revoke(one) is True
    await store.flush()

    assert store.is_valid(one) is False
    assert store.is_valid(two) is True
    assert [r["label"] for r in await storage.list_operator_proofs()] == ["two"]
    assert store.revoke(one) is False


async def test_forgetting_a_browser_by_id(storage, clock) -> None:
    store = _store(storage, clock)
    proof = store.mint("old laptop")
    listed = store.list()[0]

    assert store.revoke_id(listed["id"]) is True
    await store.flush()

    assert store.is_valid(proof) is False
    assert await storage.list_operator_proofs() == []
    assert store.revoke_id("op_nope") is False


async def test_revoking_all_ends_every_proof_even_after_a_restart(storage, clock) -> None:
    store = _store(storage, clock)
    proofs = [store.mint(f"b{i}") for i in range(3)]
    await store.flush()

    assert store.revoke_all() == 3
    await store.flush()
    restarted = _store(storage, clock)
    await restarted.load()

    assert all(not store.is_valid(p) and not restarted.is_valid(p) for p in proofs)


async def test_the_list_marks_the_callers_own_browser(storage, clock) -> None:
    store = _store(storage, clock)
    mine, other = store.mint("mine"), store.mint("other")
    clock.days(1)

    rows = {r["label"]: r for r in store.list(current=mine)}

    assert rows["mine"]["current"] is True
    assert rows["other"]["current"] is False
    assert other not in str(rows)


async def test_the_store_keeps_a_bounded_number_of_browsers(storage, clock) -> None:
    store = _store(storage, clock)
    proofs = []
    for i in range(MAX_PROOFS + 3):
        clock.now += 1
        proofs.append(store.mint(f"b{i}"))
    await store.flush()

    assert len(store) == MAX_PROOFS
    assert store.is_valid(proofs[0]) is False
    assert store.is_valid(proofs[-1]) is True
    assert len(await storage.list_operator_proofs()) == MAX_PROOFS


def test_a_label_is_short_printable_text() -> None:
    assert clean_label("  Chrome\n on   Mac ") == "Chrome on Mac"
    assert clean_label("") == "Browser"
    assert clean_label(None) == "Browser"
    assert len(clean_label("x" * 500)) == 64


def test_a_malformed_proof_is_never_valid() -> None:
    store = OperatorProofStore()
    store.mint()

    assert not any(store.is_valid(x) for x in (None, "", 5, "x" * 300, "nope"))


# ── Through the agent surface ────────────────────────────────────────────────


def _access(**kw: Any) -> AccessContext:
    return AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False, **kw
    )


def test_a_presented_proof_makes_the_connection_the_operators() -> None:
    surface = AgentSurface()
    proof = surface.proofs.mint("Firefox")

    access = surface.attach(_access(), {"operatorProof": proof})

    assert access.agent is None
    assert access.operator_via == "proof"


@pytest.mark.parametrize("how", ["token", "unknown-token", "process", "window"])
def test_an_agent_bound_connection_cannot_present_a_proof(how) -> None:
    surface = AgentSurface()
    proof = surface.proofs.mint()
    auth: dict[str, Any] = {"operatorProof": proof}
    kwargs: dict[str, Any] = {}
    if how == "token":
        auth["agentToken"] = surface.mint_token("agent:main:x", "main")
    elif how == "unknown-token":
        auth["agentToken"] = "made-up"
    elif how == "process":
        kwargs["agent_process"] = True
    else:
        surface.begin_window("agent:main:x")

    access = surface.attach(_access(), auth, **kwargs)

    assert isinstance(access.agent, AgentBinding)
    assert access.operator_via is None


def test_http_never_honours_a_proof() -> None:
    surface = AgentSurface()
    proof = surface.proofs.mint()

    access = surface.attach(_access(), {"operatorProof": proof}, file_secret=False)

    assert access.agent is not None and access.agent.via == "unbound"


def test_an_unlock_nonce_is_still_single_use_and_buys_a_durable_proof() -> None:
    surface = AgentSurface()
    nonce, _ = surface.mint_unlock_nonce()

    proof = surface.redeem_unlock_nonce(nonce, "Edge")

    assert proof and surface.is_session_proof(proof)
    assert surface.redeem_unlock_nonce(nonce) is None
    assert surface.proofs.list()[0]["label"] == "Edge"


def test_lock_all_ends_every_proof_and_every_open_nonce() -> None:
    surface = AgentSurface()
    nonce, _ = surface.mint_unlock_nonce()
    proofs = [surface.proofs.mint(), surface.proofs.mint()]

    assert surface.revoke_all_session_proofs() == 2

    assert not any(surface.is_session_proof(p) for p in proofs)
    assert surface.redeem_unlock_nonce(nonce) is None


# ── The RPCs ─────────────────────────────────────────────────────────────────


@pytest.fixture
def surface():
    s = get_agent_surface()
    s.reset()
    yield s
    s.reset()


def _rpc(binding: AgentBinding | None = None, *, via: str | None = "proof") -> RpcContext:
    return RpcContext(
        conn_id="c1",
        access=_access(agent=binding, operator_via=None if binding else via),
    )


async def _call(method: str, ctx: RpcContext, params: dict[str, Any] | None = None):
    return await get_dispatcher().dispatch("r1", method, params or {}, ctx)


async def test_the_operator_lists_forgets_and_locks_all(surface) -> None:
    mine = surface.proofs.mint("mine")
    surface.proofs.mint("phone")

    listed = await _call("operator.session.list", _rpc(), {"proof": mine})
    assert listed.ok
    assert {r["label"] for r in listed.payload["sessions"]} == {"mine", "phone"}
    assert listed.payload["lifetimeDays"] == 30
    assert [r["label"] for r in listed.payload["sessions"] if r["current"]] == ["mine"]
    assert mine not in str(listed.payload)

    phone = next(r for r in listed.payload["sessions"] if r["label"] == "phone")
    gone = await _call("operator.session.forget", _rpc(), {"id": phone["id"]})
    assert gone.payload == {"forgotten": True}

    swept = await _call("operator.session.revoke_all", _rpc())
    assert swept.payload == {"revoked": 1}
    assert surface.is_session_proof(mine) is False


@pytest.mark.parametrize(
    "binding",
    [
        pytest.param(AgentBinding(via="unbound"), id="unbound"),
        pytest.param(AgentBinding(via="token", agent_id="main", session_key="k"), id="token"),
        pytest.param(AgentBinding(via="process"), id="process"),
        pytest.param(AgentBinding(via="window", session_key="k"), id="window"),
    ],
)
@pytest.mark.parametrize(
    "method,params",
    [
        ("operator.session.list", {}),
        ("operator.session.forget", {"id": "op_x"}),
        ("operator.session.revoke_all", {}),
        ("operator.session.remember", {}),
    ],
)
async def test_an_agent_bound_connection_can_neither_list_nor_revoke_nor_mint(
    surface, binding, method, params
) -> None:
    proof = surface.proofs.mint("mine")

    res = await _call(method, _rpc(binding), params)

    assert res.ok is False
    assert res.error.code == "operator.operator_required"
    assert surface.is_session_proof(proof) is True


async def test_a_console_unlocked_with_the_pasted_secret_can_be_remembered(surface) -> None:
    res = await _call("operator.session.remember", _rpc(via="file"), {"label": "Chrome"})

    assert res.ok
    assert surface.is_session_proof(res.payload["proof"])
    assert res.payload["rememberedDays"] == 30
    assert surface.proofs.list()[0]["label"] == "Chrome"
