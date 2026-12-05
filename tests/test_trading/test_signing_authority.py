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
from agentos.trading.service import TradingError, TradingService, _ApprovalBinding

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


class _Ledger:
    def __init__(self, mandates: dict[str, Any], triggers: dict[str, Any]) -> None:
        self._mandates, self._triggers = mandates, triggers

    def get_mandate(self, mandate_id: str) -> dict[str, Any] | None:
        return self._mandates.get(mandate_id)

    def get_trigger(self, trigger_id: str) -> dict[str, Any] | None:
        return self._triggers.get(trigger_id)


def _service(
    *,
    bindings: dict[str, _ApprovalBinding] | None = None,
    mandates: dict[str, Any] | None = None,
    triggers: dict[str, Any] | None = None,
) -> TradingService:
    service = TradingService.__new__(TradingService)
    service._approval_bindings = bindings or {}
    service.ledger = _Ledger(mandates or {}, triggers or {})  # type: ignore[assignment]
    return service


def _row(**fields: Any) -> dict[str, Any]:
    return {"order_id": "ord_1", "status": "executing", "initiator": "manual", **fields}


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
    service = _service(
        mandates={"dca_1": {"approved_at": 10.0}}, triggers={"trg_1": {"approved_at": 10.0}}
    )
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
    service = _service(
        mandates={"dca_pending": {"approved_at": None}},
        triggers={"trg_pending": {"approved_at": None}},
    )
    # Whoever the row says placed it: the ids are the engine's own claim.
    for initiator in ("agent", "manual"):
        with pytest.raises(TradingError) as err:
            service._signing_authority(_row(initiator=initiator, **fields))
        assert err.value.code == "trading.no_signing_authority"


def test_an_agent_order_the_guardrails_let_through() -> None:
    assert _service()._signing_authority(_row(initiator="agent")) == "agent_policy"


def test_the_operators_own_order() -> None:
    assert _service()._signing_authority(_row(initiator="manual")) == "operator_session"


@pytest.mark.parametrize("initiator", ["", None, "system", "Agent"])
def test_a_row_from_no_one_does_not_sign(initiator: Any) -> None:
    with pytest.raises(TradingError) as err:
        _service()._signing_authority(_row(initiator=initiator))
    assert err.value.code == "trading.no_signing_authority"


def test_a_signature_without_an_order_must_name_its_authority() -> None:
    service = _service()
    with pytest.raises(TradingError) as err:
        service._signing_key(object(), None)  # type: ignore[arg-type]
    assert err.value.code == "trading.no_signing_authority"
