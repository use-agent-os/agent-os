"""Text from outside the operator, made safe to show to the operator.

A token's ``symbol()`` is whatever bytes its contract returns, an agent's
order fields are whatever the agent sent, and a provider's error is whatever
the provider wrote. Printed as they came, an ESC sequence recolours, moves or
erases what the operator is reading, a bidi override reorders it, and a
zero-width character makes two different strings look the same — on the
very surfaces an approval is decided from (WAL-13).

* :func:`clean_label` is for data the engine stores and serves (token
  symbols and names): controls are dropped, whitespace collapses to one
  space. Every client then shows the same, plain text.
* :func:`shown_units` / :func:`shown` are for a command or a name on an approval
  prompt: characters that are invisible or blank by definition are shown as codes.
* :func:`quoted` is for an agent's text inside a sentence of the gateway's,
  on an approval prompt: in quotes the text cannot close.
* :func:`terminal_text` / :func:`display_safe` are for a terminal sink:
  every control, bidi and invisible formatting character is shown as an
  escape (``\\x1b``, ``\\u202e``) instead of being sent, so it is visible
  rather than acted on, and line breaks become spaces unless kept.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Any

#: Bidi embeddings/overrides/isolates and marks, the zero-width and invisible
#: formatting characters, and the line/paragraph separators.
_FORMAT = "\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff"
#: ... plus every C0 and C1 control and DEL.
UNSAFE_CHARS = re.compile(f"[\x00-\x1f\x7f-\x9f{_FORMAT}]")
_UNSAFE_KEEPING_NEWLINES = re.compile(f"[\x00-\x09\x0b-\x1f\x7f-\x9f{_FORMAT}]")
_SPACES = re.compile(r"[\t\n\r\f\v]+| {2,}")


def _visible(match: re.Match[str]) -> str:
    code = ord(match.group())
    if code in (0x09, 0x0A, 0x0D):
        return " "
    return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"


def terminal_text(value: Any, *, keep_newlines: bool = False) -> str:
    """``value`` as text a terminal can print as-is: unsafe characters escaped, visibly."""
    text = str(value)
    pattern = _UNSAFE_KEEPING_NEWLINES if keep_newlines else UNSAFE_CHARS
    return pattern.sub(_visible, text)


#: Categories without a picture of their own, or that change how the rest is drawn:
#: controls, format characters, separators, private use, surrogates and unassigned.
HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cs", "Cn"})
#: Letters, marks and symbols that Unicode defines as blank, or as drawn only through
#: what they do to their neighbours, and U+FFFC, which common fonts leave empty. What
#: any other character looks like is up to the font.
_BLANK = re.compile(
    "["
    # fillers, the inherent vowels of Khmer, blank signs and variation selectors
    "\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\ufffc"
    "\U00013441\U00013442\U00016fe4\U0001d159\U000e0100-\U000e01ef"
    # joiners and stackers of letters (Indic_Syllabic_Category Invisible_Stacker and
    # Number_Joiner, and the Tifinagh joiner)
    "\u1039\u17d2\u1a60\u1bab\u2d7f\uaaf6\U00010a3f\U0001107f\U00011133\U000113d0"
    "\U0001193e\U00011a47\U00011a99\U00011d45\U00011d97\U00011f42"
    # signs that only turn, fill or thicken the one beside them
    "\U00013440\U0001bc9d\U0001da9b-\U0001da9f\U0001daa1-\U0001daaf"
    "]"
)


@lru_cache(maxsize=4096)
def _hidden(char: str) -> bool:
    category = unicodedata.category(char)
    return (
        category in HIDDEN_CATEGORIES
        or (category == "Zs" and char != " ")
        or _BLANK.match(char) is not None
    )


def shown_units(text: str) -> list[str]:
    """Each character of *text* as an approval prompt shows it.

    :data:`HIDDEN_CATEGORIES`, every space but the ordinary one and :data:`_BLANK`
    become codes such as ``\\u202e``, inside an emoji too. Line breaks and tabs stay.
    A font can still draw some other character as nothing.
    """
    return [
        char.encode("unicode_escape").decode("ascii")
        if char not in "\n\t" and _hidden(char)
        else char
        for char in text
    ]


def shown(text: str) -> str:
    """:func:`shown_units` as one text."""
    return "".join(shown_units(text))


def quoted(text: str, limit: int = 60) -> str:
    """An agent's *text* in quotes it cannot close, on one line, cut after about *limit*.

    ``repr`` escapes the quote, line breaks, control characters and direction
    marks, and :func:`shown` the rest. The default leaves an address or a
    mandate id whole.
    """
    text = shown(repr(text[: limit + 1]))
    return text if len(text) <= limit + 2 else f"{text[:limit]}…{text[0]}"


def display_safe(value: Any) -> Any:
    """``value`` with every string in it (keys included) passed through :func:`terminal_text`."""
    if isinstance(value, str):
        return terminal_text(value)
    if isinstance(value, dict):
        return {
            (terminal_text(k) if isinstance(k, str) else k): display_safe(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [display_safe(v) for v in value]
    if isinstance(value, tuple):
        return tuple(display_safe(v) for v in value)
    return value


def clean_label(value: Any) -> str:
    """A stored label (token symbol or name) with no control characters in it."""
    text = _SPACES.sub(" ", str(value or ""))
    return " ".join(UNSAFE_CHARS.sub("", text).split())
