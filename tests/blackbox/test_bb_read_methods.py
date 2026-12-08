"""Every safe read the consoles call answers the way it did when it was classified.

The method names come from the two required-method lists the consoles ship
(``frontend/src/lib/required-methods.ts`` and the desktop's). Each name is
classified in ``bb_methods.py``; a name in no set fails
:func:`test_every_required_method_is_classified`.

Each read in :data:`bb_methods.READS` is called with ``{}`` and again with an
unknown extra field. Both must give the pinned outcome: ``ok``, or the
pinned ``error.code``. So a read that is removed (``METHOD_NOT_FOUND``),
starts crashing (``INTERNAL_ERROR``), is refused (``FORBIDDEN``) or starts
rejecting bare params fails here. Every error code must be in the declared
sets, and an ``ok`` payload is validated against the method's exported
result schema when the tree has one; until then a pass says nothing about
the payload's shape.
"""

from __future__ import annotations

import pytest
from bb_client import connect
from bb_contract import CONTRACT, error_code_problems, schema_errors
from bb_gateway import TOKEN, Gateway
from bb_methods import NOT_CALLED, OK, READS, REQUIRED, SKIPPED, required_methods


def test_lists_parse_and_the_sets_do_not_overlap() -> None:
    assert len(required_methods("web")) > 100
    assert len(required_methods("desktop")) > 10
    assert not READS.keys() & SKIPPED.keys()
    assert not READS.keys() & NOT_CALLED
    assert not SKIPPED.keys() & NOT_CALLED
    assert all(reason.strip() for reason in SKIPPED.values())


def test_every_required_method_is_classified() -> None:
    unclassified = sorted(REQUIRED - READS.keys() - SKIPPED.keys() - NOT_CALLED)
    assert unclassified == [], (
        f"classify {unclassified} in tests/blackbox/bb_methods.py: a handler that only "
        "reads with {} goes in READS with the outcome it answers; anything else goes in "
        "NOT_CALLED, or in SKIPPED with the reason"
    )
    stale = sorted((READS.keys() | SKIPPED.keys() | NOT_CALLED) - REQUIRED)
    assert stale == [], f"no longer in a required list, drop them from bb_methods.py: {stale}"


@pytest.mark.parametrize("method", sorted(READS))
async def test_read_method_answers_as_classified(live_gateway: Gateway, method: str) -> None:
    client = await connect(live_gateway.ws_url, TOKEN)
    try:
        bare = await client.request(method, {})
        extra = await client.request(method, {"bbUnknownField": 1})
    finally:
        await client.close()

    assert method in client.hello["features"]["methods"], f"{method} is not advertised"
    expected = READS[method]
    for label, res in (("{}", bare), ("an extra field", extra)):
        outcome = OK if res["ok"] else res["error"]["code"]
        assert outcome == expected, (
            f"{method} with {label}: expected {expected}, got {outcome}: {res.get('error')}"
        )
        if res["ok"]:
            errors = schema_errors(CONTRACT.result_schema(method), res["payload"])
            assert errors == [], f"{method} payload breaks its exported schema: {errors}"
        else:
            assert error_code_problems(res["error"]) == [], res["error"]
    if not bare["ok"]:
        assert extra["error"].get("details") == bare["error"].get("details")
