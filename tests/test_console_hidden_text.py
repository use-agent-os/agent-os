"""What the gateway flags as hidden text is what the review page marks.

A file with the flag ``hidden_text`` has a character that shows nothing or
changes the order of the text. The owner reads that file on the console's
review page, which gives such a character a visible mark
(``frontend/src/web/features/github/marks.tsx``). A character that only one of
the two knows would be a warning with nothing to find, or worse, a file that
hides something without a warning.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from agentos.work.change import HIDDEN_TEXT, file_flags

_MARKS = (
    Path(__file__).resolve().parents[1]
    / "frontend"
    / "src"
    / "web"
    / "features"
    / "github"
    / "marks.tsx"
)


def _marked() -> re.Pattern[str]:
    """The page's own pattern. JavaScript's ``\\u{…}`` is the one thing Python spells otherwise."""
    source = _MARKS.read_text(encoding="utf-8")
    match = re.search(r"^const HIDDEN =\s*/(?P<body>.+)/gu$", source, re.M)
    assert match, "HIDDEN not found in marks.tsx"
    return re.compile(
        re.sub(r"\\u\{([0-9a-f]+)\}", lambda m: f"\\U{int(m[1], 16):08x}", match["body"])
    )


def _flagged(text: str) -> bool:
    return HIDDEN_TEXT in file_flags("a.py", added_text=text)


def test_every_character_is_flagged_and_marked_or_neither() -> None:
    marked = _marked()
    differ = [
        hex(code)
        for code in range(sys.maxunicode + 1)
        if not 0xD800 <= code <= 0xDFFF
        # Between two letters, so a rule about what comes after it is met.
        and _flagged(f"a{chr(code)}b") != bool(marked.search(f"a{chr(code)}b"))
    ]
    assert differ == []


def test_several_variation_selectors_in_a_row_are_marked_too() -> None:
    marked = _marked()
    for text, hidden in (
        ("\u2764\ufe0f", False),
        ("a\ufe0f\ufe0fb", True),
        ("a\ufe0f\ufe00", True),
    ):
        assert _flagged(text) is hidden
        assert bool(marked.search(text)) is hidden


def test_the_end_of_a_windows_line_is_marked_and_not_flagged() -> None:
    """It hides nothing, but two lines that differ in it alone would look the same."""
    assert not _flagged("a\r\nb")
    assert _marked().search("a\r")
