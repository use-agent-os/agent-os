"""Every signature the engine makes has someone's authority behind it.

``TradingService._signing_key`` is the one place a private key is read, and
it first names the authority for the order being executed
(``_signing_authority``): the operator's approval of it, the approval of the
mandate or trigger that made it, the agent's guardrail policy, or the
operator's own session. A row with none of them is not signed.
"""

from __future__ import annotations

import ast
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos
from agentos.trading import guardrails
from agentos.trading.chains import BASE
from agentos.trading.service import (
    TradingError,
    TradingService,
    _ApprovalBinding,
    _PlacementAuthority,
)
from tests.test_trading import test_dca as dca_suite
from tests.test_trading.fakes import FakeChain
from tests.test_trading.test_dca import World
from tests.test_trading.test_send_tools import _wire_send_effects

# The DCA suite's world (a funded wallet on a pinned clock) and its stable ids.
world = dca_suite.world
ids = dca_suite.ids

SRC = Path(agentos.__file__).resolve().parent


def _private_key_calls() -> list[tuple[str, str]]:
    """``(file, enclosing function)`` of every ``<x>.private_key(...)`` call under ``src``."""
    found: list[tuple[str, str]] = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if ".private_key(" not in text:
            continue
        tree = ast.parse(text)
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(func):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "private_key"
                ):
                    found.append((path.relative_to(SRC).as_posix(), func.name))
    return found


def test_the_key_is_read_in_one_place() -> None:
    """A new path to the key must go through ``_signing_key`` and so name its authority."""
    assert _private_key_calls() == [("trading/service.py", "_signing_key")]


def test_nothing_in_trading_reaches_into_the_vault() -> None:
    """The way round ``private_key``: a private attribute of the vault, read from outside it."""
    found: list[tuple[str, str]] = []
    for path in sorted((SRC / "trading").rglob("*.py")):
        if path.name == "vault.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Attribute) or not node.attr.startswith("_"):
                continue
            if node.attr.startswith("__") and node.attr.endswith("__"):
                continue
            owner = node.value
            name = (
                owner.id
                if isinstance(owner, ast.Name)
                else owner.attr
                if isinstance(owner, ast.Attribute)
                else ""
            )
            if name in ("vault", "_vault"):
                found.append((path.relative_to(SRC).as_posix(), node.attr))
    assert found == []


WALLET = "0x" + "ab" * 20
STANDING = {"approved_at": 10.0, "wallet": WALLET, "chain_id": 8453}


def _service(
    *,
    bindings: dict[str, _ApprovalBinding] | None = None,
    mandates: dict[str, Any] | None = None,
    triggers: dict[str, Any] | None = None,
    verdict: str | None = "ok",
    placements: dict[str, _PlacementAuthority] | None = None,
) -> TradingService:
    """A signer over rows held in memory, each under a seal that reads *verdict*."""
    service = TradingService.__new__(TradingService)
    service._approval_bindings = bindings or {}
    service._placement_authorities = placements or {}
    rows = {"mandate": mandates or {}, "trigger": triggers or {}}

    def check_sealed(kind: str, ident: str) -> tuple[dict[str, Any] | None, str | None]:
        row = rows[kind].get(ident)
        return row, (verdict if row is not None else None)

    service._check_sealed = check_sealed  # type: ignore[method-assign,assignment]
    return service


def _row(**fields: Any) -> dict[str, Any]:
    return {
        "order_id": "ord_1",
        "status": "executing",
        "initiator": "manual",
        "wallet": WALLET,
        "chain_id": 8453,
        **fields,
    }


def _placed(initiator: str, *, decision: str = "allow") -> _PlacementAuthority:
    """What the engine remembers of an order it placed: who placed it, on what word."""
    return _PlacementAuthority(
        initiator=initiator,
        verdict=guardrails.GuardVerdict(
            decision=decision,  # type: ignore[arg-type]
            value_usd=10.0,
            spent_today_usd=0.0,
            daily_cap_usd=1000.0,
            threshold_usd=100.0,
            reason="",
        ),
    )


def test_an_approved_order_signs_on_its_approval() -> None:
    bound = _ApprovalBinding(digest="d", tx=None, verified=True)
    service = _service(bindings={"ord_1": bound})
    # The approval outranks who placed the order.
    for initiator in ("agent", "manual"):
        row = _row(status="approved", initiator=initiator)
        assert service._signing_authority(row) == "order_approval"


def test_an_approval_that_was_not_checked_does_not_sign() -> None:
    bound = _ApprovalBinding(digest="d", tx=None, verified=False)
    service = _service(bindings={"ord_1": bound})
    with pytest.raises(TradingError) as err:
        service._signing_authority(_row(status="approved"))
    assert err.value.code == "trading.approval_changed"


def test_an_approved_row_with_no_held_approval_does_not_sign() -> None:
    with pytest.raises(TradingError) as err:
        _service()._signing_authority(_row(status="approved"))
    assert err.value.code == "trading.approval_changed"


@pytest.mark.parametrize("initiator", ["agent", "manual"])
def test_a_leg_of_an_approved_mandate_or_trigger(initiator: str) -> None:
    service = _service(mandates={"dca_1": STANDING}, triggers={"trg_1": STANDING})
    assert (
        service._signing_authority(_row(mandate_id="dca_1", initiator=initiator))
        == "mandate_approval"
    )
    assert (
        service._signing_authority(_row(trigger_id="trg_1", initiator=initiator))
        == "mandate_approval"
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"mandate_id": "dca_gone"},
        {"trigger_id": "trg_gone"},
        {"mandate_id": "dca_pending"},
        {"trigger_id": "trg_pending"},
    ],
)
def test_a_leg_of_something_never_approved_does_not_sign(fields: dict[str, Any]) -> None:
    pending = {**STANDING, "approved_at": None}
    service = _service(mandates={"dca_pending": pending}, triggers={"trg_pending": pending})
    # Whoever the row says placed it: the ids are the engine's own claim.
    for initiator in ("agent", "manual"):
        with pytest.raises(TradingError) as err:
            service._signing_authority(_row(initiator=initiator, **fields))
        assert err.value.code == "trading.no_signing_authority"


@pytest.mark.parametrize("verdict", ["mismatch", "missing"])
@pytest.mark.parametrize("fields", [{"mandate_id": "dca_1"}, {"trigger_id": "trg_1"}])
def test_an_approval_whose_seal_no_longer_holds_does_not_sign(
    verdict: str, fields: dict[str, Any]
) -> None:
    """``approved_at`` is a column anyone who can write the file can set; the seal is not."""
    service = _service(mandates={"dca_1": STANDING}, triggers={"trg_1": STANDING}, verdict=verdict)
    with pytest.raises(TradingError) as err:
        service._signing_authority(_row(initiator="agent", **fields))
    assert err.value.code == "trading.no_signing_authority"
    assert err.value.details["verdict"] == verdict


def test_a_seal_that_cannot_be_read_is_a_locked_vault() -> None:
    service = _service(mandates={"dca_1": STANDING}, verdict=None)
    with pytest.raises(TradingError) as err:
        service._signing_authority(_row(mandate_id="dca_1"))
    assert err.value.code == "wallet.locked"


@pytest.mark.parametrize(
    "leg", [{"wallet": "0x" + "cd" * 20}, {"chain_id": 1}, {"wallet": None}, {"chain_id": None}]
)
@pytest.mark.parametrize("fields", [{"mandate_id": "dca_1"}, {"trigger_id": "trg_1"}])
def test_a_leg_that_is_not_the_mandates_own_does_not_sign(
    leg: dict[str, Any], fields: dict[str, Any]
) -> None:
    """Carrying an approved mandate's id is not being one of its buys."""
    service = _service(mandates={"dca_1": STANDING}, triggers={"trg_1": STANDING})
    with pytest.raises(TradingError) as err:
        service._signing_authority(_row(**fields, **leg))
    assert err.value.code == "trading.no_signing_authority"


def test_the_wallet_is_compared_whatever_its_case() -> None:
    service = _service(mandates={"dca_1": STANDING})
    row = _row(mandate_id="dca_1", wallet=WALLET.upper().replace("0X", "0x"))
    assert service._signing_authority(row) == "mandate_approval"


@pytest.mark.parametrize("initiator", ["agent", "manual"])
@pytest.mark.parametrize("fields", [{}, {"mandate_id": "dca_1"}, {"trigger_id": "trg_1"}])
def test_a_parked_row_nobody_approved_does_not_sign(initiator: str, fields: dict[str, Any]) -> None:
    """Parked means the guardrails did not let it through: there is no policy to sign on."""
    service = _service(mandates={"dca_1": STANDING}, triggers={"trg_1": STANDING})
    with pytest.raises(TradingError) as err:
        service._signing_authority(_row(status="awaiting_approval", initiator=initiator, **fields))
    assert err.value.code == "trading.no_signing_authority"


def test_an_orders_authority_is_never_handed_in() -> None:
    service = _service()
    with pytest.raises(TradingError) as err:
        service._signing_key(None, _row(initiator="agent"), standing="operator_session")  # type: ignore[arg-type]
    assert err.value.code == "trading.no_signing_authority"


def test_an_agent_order_the_guardrails_let_through() -> None:
    """The policy the row carries is the one the engine holds in memory of it."""
    service = _service(placements={"ord_1": _placed("agent")})
    assert service._signing_authority(_row(initiator="agent")) == "agent_policy"


@pytest.mark.parametrize("session_key", [None, "sess_1", "sess_closed"])
def test_the_operators_own_order(session_key: str | None) -> None:
    """Signed on who placed it, whatever session it is filed under (#4275).

    The operator is proven when the order is placed; ``session_key`` is a label
    the client sends, so a missing, closed or different one is no refusal.
    """
    service = _service(placements={"ord_1": _placed("manual")})
    row = _row(initiator="manual", session_key=session_key)
    assert service._signing_authority(row) == "operator_session"


@pytest.mark.parametrize("initiator", ["", None, "system", "Agent"])
def test_a_row_from_no_one_does_not_sign(initiator: Any) -> None:
    with pytest.raises(TradingError) as err:
        _service()._signing_authority(_row(initiator=initiator))
    assert err.value.code == "trading.no_signing_authority"


@pytest.mark.parametrize("initiator", ["agent", "manual"])
def test_a_row_rewritten_to_the_other_initiator_does_not_sign(initiator: str) -> None:
    """The engine's memory, not the row, says who placed it (#4266).

    The seal over ``initiator`` is one record of who placed an order; this is
    the second. In the ledger-integrity suite the seal is taken away on
    purpose and the rewrite is still refused there.
    """
    other = "manual" if initiator == "agent" else "agent"
    service = _service(placements={"ord_1": _placed(initiator)})
    with pytest.raises(TradingError) as err:
        service._signing_authority(_row(initiator=other))
    assert err.value.code == "trading.no_signing_authority"


def test_an_order_in_flight_across_a_restart_is_not_signed() -> None:
    """A gateway restart loses the record of who placed it; it never signs silently.

    Nothing about the row changed -- the seal holds -- but the engine that
    placed it is gone, and with it the only record of the order's authority.
    """
    with pytest.raises(TradingError) as err:
        _service()._signing_authority(_row(initiator="agent"))
    assert err.value.code == "trading.no_signing_authority"
    assert "not placed by this engine" in str(err.value)


def test_an_agent_order_the_guardrails_parked_has_no_policy_to_sign_on() -> None:
    """Parked by the guardrails: only an approval releases it, never the row."""
    service = _service(placements={"ord_1": _placed("agent", decision="needs_approval")})
    with pytest.raises(TradingError) as err:
        # The status rewritten to look mid-flight; the verdict is in memory.
        service._signing_authority(_row(initiator="agent", status="executing"))
    assert err.value.code == "trading.no_signing_authority"


def test_a_signature_without_an_order_must_name_its_authority() -> None:
    service = _service()
    with pytest.raises(TradingError) as err:
        service._signing_key(object(), None)  # type: ignore[arg-type]
    assert err.value.code == "trading.no_signing_authority"


# ── through the engine, on the shared fakes ─────────────────────────────────


async def _leg(world: World, mandate_id: str) -> list[dict[str, Any]]:
    """One buy placed the way the DCA loop places it, naming *mandate_id*."""
    return await world.service.swap(
        chain=BASE,
        wallets=[world.wallet],
        token_in="USDC",
        token_out="WETH",
        amount_in=None,
        amount_pct=None,
        amount_usd=10.0,
        slippage_pct=None,
        initiator="agent",
        session_key=None,
        note=None,
        wait=True,
        mandate_id=mandate_id,
    )


async def test_a_leg_of_a_mandate_nobody_approved_reaches_the_signer_and_stops(
    world: World,
) -> None:
    pending = (await world.create(initiator="agent"))["mandate"]
    assert pending["status"] == "awaiting_approval"

    orders = await _leg(world, pending["id"])

    assert world.chain.sent == []
    (order,) = orders
    assert order["status"] == "failed", order
    assert "never approved" in str(order.get("reason") or order.get("error") or "")


async def test_a_mandate_changed_after_its_approval_does_not_sign_its_next_leg(
    world: World,
) -> None:
    """Changed between the loop's seal check and the signature: the signer reads the seal again."""
    service = world.service
    created = (await world.create(usd_per_run=10, cap_usd=50, every_seconds=3_600))["mandate"]
    await world.due()
    assert len(world.chain.sent) >= 1  # the first buy went out
    sent = len(world.chain.sent)

    # A row any process that can write the file can change; the seal it cannot make.
    service.ledger._conn.execute(
        "UPDATE mandates SET cap_usd = 900 WHERE mandate_id = ?", (created["id"],)
    )
    orders = await _leg(world, created["id"])

    assert len(world.chain.sent) == sent
    (order,) = orders
    assert order["status"] == "failed", order
    assert "no longer holds" in str(order.get("reason") or order.get("error") or "")


async def test_an_untouched_mandates_leg_signs(world: World) -> None:
    """Control for the two above: the same call, an approved and unchanged mandate."""
    created = (await world.create())["mandate"]
    (order,) = await _leg(world, created["id"])
    assert order["status"] == "confirmed", order
    assert world.chain.sent != []


# ── pruning a finished order's authority (#4275) ────────────────────────────


@pytest.mark.parametrize("status", ["confirmed", "failed", "rejected", "expired"])
def test_a_finished_order_is_not_signed_again(status: str) -> None:
    """Whatever authority was once held for it: approval, mandate or placement.

    The records are dropped on the way out too, so a placement record or an
    approval binding some path left behind cannot sign the order a second
    time.
    """
    bound = _ApprovalBinding(digest="d", tx=None, verified=True)
    service = _service(
        bindings={"ord_1": bound},
        mandates={"dca_1": STANDING},
        placements={"ord_1": _placed("manual")},
    )
    for fields in ({}, {"mandate_id": "dca_1"}):
        with pytest.raises(TradingError) as err:
            service._signing_authority(_row(status=status, **fields))
        assert err.value.code == "trading.no_signing_authority"
        assert "not signed again" in str(err.value)
    assert service._placement_authorities == {}
    assert service._approval_bindings == {}


def test_a_placement_that_never_lands_leaves_no_record() -> None:
    """The insert raising (a client-order-id race) must not leak the record."""
    service = _service()

    def refuse(row: dict[str, Any]) -> None:
        raise sqlite3.IntegrityError("UNIQUE constraint failed")

    service.ledger = SimpleNamespace(insert_order=refuse)  # type: ignore[assignment]
    with pytest.raises(sqlite3.IntegrityError):
        service._insert_order({"order_id": "ord_1", "initiator": "agent", "session_key": None})
    assert service._placement_authorities == {}


async def test_forgetting_a_wallet_drops_records_whose_rows_are_gone() -> None:
    """Wallet removal deletes its orders; their records go, a live order's stays."""
    bound = _ApprovalBinding(digest="d", tx=None, verified=True)
    service = _service(
        bindings={"ord_gone": bound, "ord_live": bound},
        placements={"ord_gone": _placed("agent"), "ord_live": _placed("agent")},
    )

    async def end_automation(record: Any) -> None:
        return None

    service._end_wallet_automation = end_automation  # type: ignore[method-assign,assignment]
    service._now = lambda: 0.0  # type: ignore[method-assign,assignment]
    service.ledger = SimpleNamespace(  # type: ignore[assignment]
        remove_wallet=lambda key, now: None,
        get_order=lambda order_id: {"order_id": order_id} if order_id == "ord_live" else None,
    )

    await service._forget_wallet(SimpleNamespace(key=WALLET))  # type: ignore[arg-type]

    assert set(service._placement_authorities) == {"ord_live"}
    assert set(service._approval_bindings) == {"ord_live"}


RECIPIENT = "0x" + "11" * 20


async def _send(service: TradingService, initiator: str, *, wait: bool = False) -> dict[str, Any]:
    orders = await service.send(
        chain=BASE,
        wallet=service.test_wallet,  # type: ignore[attr-defined]
        token="ETH",
        recipients=[{"to": RECIPIENT, "amount": "0.001"}],
        initiator=initiator,  # type: ignore[arg-type]
        session_key="sess_1" if initiator == "manual" else None,
        note=None,
        wait=wait,
    )
    return orders[0]


async def test_a_parked_order_keeps_its_record_until_it_is_rejected(
    funded_service: TradingService, base_chain: FakeChain
) -> None:
    """Parked is not final: the record stays while approval could still sign it."""
    service = funded_service
    order = await _send(service, "agent")
    assert order["status"] == "awaiting_approval", order
    assert order["orderId"] in service._placement_authorities

    rejected = await service.reject(str(order["orderId"]), "not now")

    assert rejected["status"] == "rejected"
    assert base_chain.sent == []
    assert order["orderId"] not in service._placement_authorities
    assert order["orderId"] not in service._approval_bindings


async def test_an_approved_order_signs_then_its_records_are_dropped(
    funded_service: TradingService, base_chain: FakeChain
) -> None:
    """The live order signs on its approval; once confirmed, nothing is held for it.

    And pruning opens no second signature: even with the row's status
    rewritten to look live again, executing it reaches the signer with no
    placement record and no approval binding, and is refused unsent.
    """
    service = funded_service
    _wire_send_effects(base_chain, service.test_wallet)  # type: ignore[attr-defined]
    order = await _send(service, "agent")
    order_id = str(order["orderId"])

    result = await service.approve(order_id, wait=True)

    assert result["status"] == "confirmed", result
    assert len(base_chain.sent) == 1
    assert order_id not in service._placement_authorities
    assert order_id not in service._approval_bindings

    service.ledger.update_order(order_id, status="quoted")
    with pytest.raises(TradingError) as err:
        await service._execute(order_id, None, wait=True)
    assert err.value.code == "trading.no_signing_authority"
    assert len(base_chain.sent) == 1


async def test_the_operators_own_send_signs_and_is_then_forgotten(
    funded_service: TradingService, base_chain: FakeChain
) -> None:
    service = funded_service
    _wire_send_effects(base_chain, service.test_wallet)  # type: ignore[attr-defined]
    order = await _send(service, "manual", wait=True)

    assert order["status"] == "confirmed", order
    assert len(base_chain.sent) == 1
    assert order["orderId"] not in service._placement_authorities


async def test_a_submitted_order_keeps_its_record_until_it_settles(
    funded_service: TradingService, base_chain: FakeChain
) -> None:
    """Submitted is not final: the record is dropped at settlement, not at broadcast."""
    service = funded_service
    _wire_send_effects(base_chain, service.test_wallet)  # type: ignore[attr-defined]
    order = await _send(service, "manual")
    assert order["status"] == "submitted", order
    assert order["orderId"] in service._placement_authorities

    await dca_suite._settle(service)

    assert service.get_order(str(order["orderId"]))["status"] == "confirmed"
    assert order["orderId"] not in service._placement_authorities


async def test_an_expired_parked_order_is_forgotten(
    funded_service: TradingService, base_chain: FakeChain
) -> None:
    service = funded_service
    order = await _send(service, "agent")
    assert order["orderId"] in service._placement_authorities

    service._now = lambda: time.time() + 1000  # type: ignore[method-assign,assignment]
    expired = await service.expire_orders()

    assert [o["orderId"] for o in expired] == [order["orderId"]]
    assert base_chain.sent == []
    assert order["orderId"] not in service._placement_authorities


async def test_approving_an_expired_order_forgets_it_too(
    funded_service: TradingService, base_chain: FakeChain
) -> None:
    """The expiry inside ``approve`` does not pass through ``_order_finished``."""
    service = funded_service
    order = await _send(service, "agent")

    service._now = lambda: time.time() + 1000  # type: ignore[method-assign,assignment]
    with pytest.raises(TradingError) as err:
        await service.approve(str(order["orderId"]))

    assert err.value.code == "trading.quote_expired"
    assert service.get_order(str(order["orderId"]))["status"] == "expired"
    assert base_chain.sent == []
    assert order["orderId"] not in service._placement_authorities


async def test_a_mandate_legs_record_is_dropped_when_it_confirms(world: World) -> None:
    """The DCA growth in #4275: a confirmed leg leaves no placement record behind."""
    created = (await world.create())["mandate"]
    (order,) = await _leg(world, created["id"])

    assert order["status"] == "confirmed", order
    assert world.chain.sent != []
    assert world.service._placement_authorities == {}
    assert world.service._approval_bindings == {}
