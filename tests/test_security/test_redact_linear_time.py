"""Masking takes time in proportion to the text, whatever the text is.

A pattern that starts over at every position of a long run holds the interpreter
for the square of its length, and with it everything else the gateway does: 125
KB took 24 seconds. The text comes from files and command output, so nobody
vouches for its shape. What is masked is the same as before.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from agentos import redact
from agentos.observability import decision_log
from agentos.tools.builtin import filesystem
from agentos.tools.envelope import build_tool_failure_envelope
from agentos.tools.types import SafeToolError

BEGIN = "-----BEGIN PRIVATE " + "KEY-----"
END = "-----END PRIVATE " + "KEY-----"


def _file(text: str) -> str:
    return redact.redact_file_output(text, path="notes.txt")


def _output(text: str) -> str:
    return redact.redact_terminal_output(text, "cat notes.txt", force=True)


def _failure(text: str) -> object:
    return build_tool_failure_envelope(SafeToolError(text), "read_file")


#: Each took a second or more before, at a size that takes a few milliseconds now.
HOSTILE: list[tuple[str, Callable[[str], object], str]] = [
    ("token starts, file", _file, "eyJ" * 10_000),
    ("token starts, command output", _output, "eyJ" * 10_000),
    ("token starts, lines", _file, ("eyJ" * 660 + "\n") * 400),
    ("token starts, a value", _file, "api_key=" + "eyJ" * 1_300 + " \n" + "eyJ" * 9_000),
    ("key blocks never closed", _file, (BEGIN + "\n") * 5_000),
    ("debugger addresses", redact.redact_cdp_url, "ws://a/devtools/" * 5_000),
    ("a file name", redact._is_credential_file_name, "service-account" * 20_000),
    ("no address, a message", decision_log.build_intent_summary, "-1" * 15_000),
    ("line breaks, an error", _failure, "x" + "\n" * 60_000 + "y"),
]


@pytest.mark.parametrize(
    ("call", "text"), [case[1:] for case in HOSTILE], ids=[case[0] for case in HOSTILE]
)
def test_masking_a_hostile_text_is_quick(call: Callable[[str], object], text: str) -> None:
    best = float("inf")
    for _ in range(3):
        start = time.process_time()
        call(text)
        best = min(best, time.process_time() - start)
        if best < 0.3:
            break
    assert best < 0.3


async def test_a_file_of_such_lines_is_read_quickly(tmp_path: Path) -> None:
    path = tmp_path / "lines.txt"
    path.write_text(("eyJ" * 660 + "\n") * 500, encoding="utf-8")

    start = time.process_time()
    shown = await filesystem.read_file(str(path))
    assert time.process_time() - start < 1.0
    assert shown.count("\n") == 500


def test_a_run_is_tried_once() -> None:
    """The same in steps instead of seconds: one attempt takes the whole run."""
    run = "eyJ" * 1_000
    assert [m.span() for m in redact._JWT_RE.finditer(run)] == [(0, len(run))]
    assert not redact._has_jwt(run)

    run = "ws://a/devtools/" * 100
    assert [m.span() for m in redact._CDP_WS_URL_RE.finditer(run)] == [(0, len(run))]


def test_the_end_of_a_block_is_looked_for_once(monkeypatch: pytest.MonkeyPatch) -> None:
    searched: list[int] = []

    class Counting:
        def search(self, text: str, start: int) -> re.Match[str] | None:
            found = pattern.search(text, start)
            searched.append((found.end() if found else len(text)) - start)
            return found

    pattern = redact._PEM_BLOCK_END_RE
    monkeypatch.setattr(redact, "_PEM_BLOCK_END_RE", Counting())
    text = f"{BEGIN}\nAAAA\n{END}\n" * 20 + f"{BEGIN}\n" * 500

    assert redact._redact_pem_blocks(text, line_safe=False).count("«redacted:private-key»") == 20
    # Every character is passed over at most once, by all the searches together.
    assert len(searched) == 21
    assert sum(searched) <= len(text)


# ── What is masked did not change ───────────────────────────────────────────

_TOKEN_BEFORE = re.compile(r"eyJ[A-Za-z0-9_-]{16,}(?:\.[A-Za-z0-9_=-]{8,}){1,2}")
_BLOCK_BEFORE = re.compile(
    r"-----BEGIN[A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END[A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE,
)
_ADDRESS_BEFORE = re.compile(
    r"(wss?://[^\s'\"]*?/devtools/(?:browser|page)/)[A-Za-z0-9._-]+", re.IGNORECASE
)
_MAIL_BEFORE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PIECES = {
    "mail": ["a", "b.c", "-", "+", "@", "x@y.com", "@z.org", "_", " ", ",", "1", ".co", "%"],
    "token": [
        "eyJ",
        "eyJ" + "hbGciOiJIUzI1NiJ9",
        ".",
        "a",
        "=",
        "-",
        "%3D",
        " ",
        "x" * 15,
        "z" * 8,
    ],
    "block": [
        BEGIN,
        END,
        BEGIN.lower(),
        "-----BEGIN",
        "KEY-----",
        "-----",
        "\n",
        "MIIE",
        " ",
        "1\t",
    ],
    "address": [
        "ws://",
        "WSS://",
        "h:1",
        "/devtools/browser/",
        "/devtools/page/",
        "/",
        "a1",
        '"',
        " ",
    ],
}


@pytest.mark.parametrize("kind", _PIECES)
def test_the_same_text_is_masked_as_before(kind: str) -> None:
    rng = random.Random(20261228)
    masked = 0
    for _ in range(3_000):
        text = "".join(rng.choice(_PIECES[kind]) for _ in range(rng.randint(1, 14)))
        if kind == "token":
            before = [m.span() for m in _TOKEN_BEFORE.finditer(text)]
            now = [m.span() for m in redact._JWT_RE.finditer(text) if m.group(1)]
        elif kind == "block":
            before = [m.span() for m in _BLOCK_BEFORE.finditer(text)]
            now = list(redact._pem_block_spans(text))
        elif kind == "mail":
            before = [m.span() for m in _MAIL_BEFORE.finditer(text)]
            now = [m.span() for m in decision_log._EMAIL_RE.finditer(text) if m.group(1)]
        else:
            before = [m.span() for m in _ADDRESS_BEFORE.finditer(text)]
            now = [m.span() for m in redact._CDP_WS_URL_RE.finditer(text) if m.group(1)]
        assert now == before, repr(text)
        masked += bool(before)
    assert masked > 100


def test_a_token_glued_to_what_precedes_it_is_masked() -> None:
    """A boundary in front of the token would have been the shorter fix."""
    token = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJ" + "zdWIiOiIxMjM0In0" + "." + "c2lnbmF0dXJl"
    for before in ("token%3D", "v1", "id_", "x-", "eyJ"):
        assert token not in _file(before + token)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("service-account.json", True),
        ("my-project-service_account-key.json", True),
        ("Serviceaccount.JSON", True),
        ("service-account.yaml", False),
        ("account.json", False),
    ],
)
def test_the_names_of_a_service_account_file(name: str, expected: bool) -> None:
    assert redact._is_credential_file_name(name) is expected
