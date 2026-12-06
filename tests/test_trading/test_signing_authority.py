"""Every signature the engine makes has someone's authority behind it.

``TradingService._signing_key`` is the one place a private key is read, and
it first names the authority for the order being executed
(``_signing_authority``): the operator's approval of it, the approval of the
mandate or trigger that made it, the agent's guardrail policy, or the
operator's own session. A row with none of them is not signed.
"""

from __future__ import annotations

import ast
from pathlib import Path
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
from tests.test_trading.test_dca import World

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


def _placed(
    initiator: str, *, session_key: str | None = None, decision: str = "allow"
) -> _PlacementAuthority:
    """What the engine remembers of an order it placed: who placed it, on what word."""
    return _PlacementAuthority(
        initiator=initiator,
        session_key=session_key,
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


def test_the_operators_own_order() -> None:
    """The session the row carries is the one the engine holds in memory of it."""
    service = _service(placements={"ord_1": _placed("manual", session_key="sess_1")})
    assert service._signing_authority(_row(initiator="manual")) == "operator_session"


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
