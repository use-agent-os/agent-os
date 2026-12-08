"""Every safe read the consoles call answers ``ok`` or a documented error.

The method names come from the two required-method lists the consoles ship
(``frontend/src/lib/required-methods.ts`` and the desktop's), parsed the way
``tests/test_console_required_methods.py`` parses them. :data:`READS` holds
the methods whose handlers were read and found free of side effects and of
outbound network calls when called with bare params; :data:`SKIPPED` holds
read-looking methods kept out, each with the reason. Everything else in the
lists changes state and is not called here. Both sets live in
``bb_methods.py``.

Each read is called with ``{}`` and again with an unknown extra field; both
must answer the same way. An error must carry a documented ``error.code``
and must not be ``INTERNAL_ERROR`` (a handler crashing on bare params). When
the tree exports contract schemas, an ``ok`` payload is validated too.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from bb_client import connect, is_documented_error_code
from bb_contract import CONTRACT, schema_errors
from bb_gateway import TOKEN, Gateway
from bb_methods import READS, SKIPPED

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUIRED_LISTS = {
    "web": (REPO_ROOT / "frontend" / "src" / "lib" / "required-methods.ts", "REQUIRED_METHODS"),
    "desktop": (
        REPO_ROOT / "desktop" / "src" / "renderer" / "src" / "lib" / "required-methods.ts",
        "DESKTOP_REQUIRED_METHODS",
    ),
}
_STRING = re.compile(r"""['"]([^'"\n]+)['"]""")


def required_methods(label: str) -> list[str]:
    path, name = REQUIRED_LISTS[label]
    source = path.read_text(encoding="utf-8")
    match = re.search(rf"export const {name}\b[^=]*=\s*\[(?P<body>.*?)\]", source, re.DOTALL)
    assert match, f"{name} array not found in {path.name}"
    return _STRING.findall(re.sub(r"//[^\n]*", "", match.group("body")))


REQUIRED = frozenset(required_methods("web")) | frozenset(required_methods("desktop"))


def test_lists_parse_and_the_classification_is_current() -> None:
    assert len(required_methods("web")) > 100
    assert len(required_methods("desktop")) > 10
    assert not READS & SKIPPED.keys()
    assert all(reason.strip() for reason in SKIPPED.values())
    stale = sorted((READS | SKIPPED.keys()) - REQUIRED)
    assert stale == [], f"no longer in a required list, drop them here: {stale}"


@pytest.mark.parametrize("method", sorted(READS))
async def test_read_method_answers_ok_or_a_documented_error(
    live_gateway: Gateway, method: str
) -> None:
    client = await connect(live_gateway.ws_url, TOKEN)
    try:
        bare = await client.request(method, {})
        extra = await client.request(method, {"bbUnknownField": 1})
    finally:
        await client.close()

    for res in (bare, extra):
        if res["ok"]:
            errors = schema_errors(CONTRACT.result_schema(method), res["payload"])
            assert errors == [], f"{method} payload breaks its exported schema: {errors}"
            continue
        code = res["error"]["code"]
        assert is_documented_error_code(code), f"{method}: undocumented error code {code!r}"
        assert code != "INTERNAL_ERROR", f"{method} crashed on bare params: {res['error']}"
    assert extra["ok"] is bare["ok"], f"{method}: an unknown field changed the answer"
    if not bare["ok"]:
        assert extra["error"]["code"] == bare["error"]["code"]
