"""What an operator's approval of a parked order releases, as one digest.

Approving used to name a bare order id. For a multisend that id expanded to
every awaiting leg of its batch while the request, and every surface that
shows one order, named only that leg (WAL-12) — and nothing tied the
approval to the order's terms at all: a row changed between the moment it
was shown and the moment it was signed went out as changed.

So an approval binds to the terms it releases:

* :func:`approval_digest` hashes every leg one approve releases — chain,
  wallet, tokens, raw amounts, recipient, provider, slippage, the floor the
  order was judged at, its plan, its expiry — in creation order. The engine
  shows it beside the legs (``approval.digest``); a client echoes it on
  ``trading.orders.approve``. A batch is never approved without it; any
  change to any leg, or a leg added or dropped, changes it.
* The engine keeps each claimed leg's own digest in memory, beside the
  signer, and checks it again where the transaction is built and where it is
  signed (``TradingService._execute`` and ``_send``). A send or revoke
  additionally carries the exact ``to``/``value``/``data`` it may sign.

The binding lives in the approval itself, not in the ledger: a row edited
behind the engine's back after the approval is refused at signing, whatever
else the ledger says.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any

from agentos.trading.chains import is_native
from agentos.trading.evm import encode_approve, encode_transfer
from agentos.trading.integrity import MANDATE_TERMS, TRIGGER_TERMS

#: Bumped whenever :func:`leg_terms` changes shape, so an old digest never matches.
DIGEST_VERSION = 1


def _address(value: Any) -> str | None:
    return str(value).lower() if value else None


def _int_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        return str(int(str(value)))
    except ValueError:
        # Not a number: kept as it is, so it still changes the digest.
        return f"?{value}"


def _number(value: Any) -> float | str | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return f"?{value}"


def _plan(raw: Any) -> Any:
    """``quote_json`` as data: the client quote of a swap, the plan of an LP write or bridge."""
    if raw is None or raw == "":
        return None
    try:
        plan = json.loads(str(raw))
    except ValueError:
        return f"?{raw}"
    if isinstance(plan, dict):
        # Written only after the order settles; never part of what was approved.
        plan.pop("settlement", None)
    return plan


def leg_terms(row: dict[str, Any]) -> dict[str, Any]:
    """Everything about one order row that an approval of it agrees to."""
    return {
        "orderId": str(row.get("order_id") or ""),
        "kind": str(row.get("kind") or "swap"),
        "chainId": int(row.get("chain_id") or 0),
        "wallet": _address(row.get("wallet")),
        "tokenIn": _address(row.get("token_in")),
        "tokenOut": _address(row.get("token_out")),
        "amountRaw": _int_text(row.get("amount_raw")),
        "recipient": _address(row.get("recipient")),
        "provider": str(row.get("provider") or ""),
        "initiator": str(row.get("initiator") or ""),
        "batchId": row.get("batch_id"),
        "slippagePct": _number(row.get("slippage_pct")),
        "expectedOutRaw": _int_text(row.get("expected_out_raw")),
        "minOutRaw": _int_text(row.get("min_out_raw")),
        "valueUsd": _number(row.get("value_usd")),
        "expiresAt": _number(row.get("expires_at")),
        "mandateId": row.get("mandate_id"),
        "triggerId": row.get("trigger_id"),
        "note": row.get("note"),
        "plan": _plan(row.get("quote_json")),
    }


def approval_canonical(rows: Iterable[dict[str, Any]]) -> str:
    """The exact text :func:`approval_digest` hashes: every leg, in the order given.

    Sent beside the digest (``approval.canonical``) so whoever signs an
    approval can hash it themselves and read the terms from the very bytes
    the digest covers, instead of trusting a card drawn from other fields.
    ASCII only, so its bytes are the same in every client.
    """
    return json.dumps(
        {"v": DIGEST_VERSION, "legs": [leg_terms(r) for r in rows]},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )


def approval_digest(rows: Iterable[dict[str, Any]]) -> str:
    """The sha256 (hex) of every leg one approval releases, in the order given."""
    return hashlib.sha256(approval_canonical(rows).encode("ascii")).hexdigest()


#: Bumped whenever :func:`standing_terms` changes shape.
STANDING_DIGEST_VERSION = 1

#: What approving a standing order agrees to, per ledger table: everything the
#: proposal's card shows and everything the approve acts on, which is more
#: than its seal covers (``trading.integrity`` seals what outlives the
#: approval). So: the sealed terms without ``approved_at`` (the approval
#: itself writes that); ``expires_at``, the proposal's deadline; the name the
#: card is titled with; and, for a mandate, ``start_now`` -- whether the first
#: buy fires on the next tick or one period later.
_STANDING_TERMS: dict[str, tuple[str, ...]] = {
    "mandate": (
        *(f for f in MANDATE_TERMS if f != "approved_at"),
        "expires_at",
        "start_now",
        "name",
    ),
    "trigger": (
        *(f for f in TRIGGER_TERMS if f != "approved_at"),
        "expires_at",
        "name",
        "group_name",
    ),
}


def standing_terms(kind: str, row: dict[str, Any]) -> list[list[Any]]:
    """One mandate or trigger row as an approval of it reads it."""
    return [[name, row.get(name)] for name in _STANDING_TERMS[kind]]


def standing_canonical(kind: str, rows: Iterable[dict[str, Any]]) -> str:
    """The exact text :func:`standing_digest` hashes (see :func:`approval_canonical`)."""
    return json.dumps(
        {
            "v": STANDING_DIGEST_VERSION,
            "kind": kind,
            "rows": [standing_terms(kind, r) for r in rows],
        },
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )


def standing_digest(kind: str, rows: Iterable[dict[str, Any]]) -> str:
    """The sha256 (hex) of the standing order one approval starts.

    *kind* is the ledger table: ``mandate`` (a DCA mandate, one row) or
    ``trigger`` (a trigger, one row; a bracket, its take-profit then its
    stop-loss). Shown beside a proposal (``approval.digest``) and echoed on
    its approve: a row changed between the two is refused
    (``trading.approval_changed``), as it is for an order.

    *rows* are rows read back from the ledger, never a dict built before the
    insert: values are hashed as SQLite hands them back, so the storage class
    is settled and the digest at create equals the digest at the next read.
    """
    return hashlib.sha256(standing_canonical(kind, rows).encode("ascii")).hexdigest()


def expected_tx(row: dict[str, Any]) -> dict[str, Any] | None:
    """The exact ``to``/``value``/``data`` a send or revoke leg may sign; ``None`` otherwise.

    A send and a revoke are fully determined by their row, so the approval
    can pin the transaction itself. A swap, bridge or LP write is built at
    execution (a fresh quote, a re-validated plan); those are held to the
    approved terms by the provider pins, the floor and the plan hash.
    """
    kind = str(row.get("kind") or "swap")
    token = str(row.get("token_in") or "").lower()
    recipient = str(row.get("recipient") or "").lower()
    if kind not in ("send", "revoke") or not token or not recipient:
        return None
    amount = int(str(row.get("amount_raw") or "0"))
    if kind == "revoke":
        return {"to": token, "value": 0, "data": encode_approve(recipient, 0).lower()}
    if is_native(token):
        return {"to": recipient, "value": amount, "data": "0x"}
    return {"to": token, "value": 0, "data": encode_transfer(recipient, amount).lower()}
