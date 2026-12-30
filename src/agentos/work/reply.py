"""An agent's answer as the text of a public comment."""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Sequence

from agentos.work.model import cut

MAX_REPLY_CHARS = 8_000
#: Characters of an answer looked at. What is cut off could not be shown anyway.
MAX_RAW_CHARS = 2 * MAX_REPLY_CHARS
#: How often hidden text and entities are undone: one can be built from the other.
MAX_ROUNDS = 10

_ZERO_WIDTH = "\u200b"
_ENTITY = re.compile(r"&(?:#(?P<dec>[0-9]+)|#[xX](?P<hex>[0-9a-fA-F]+)|(?P<name>[A-Za-z]{2,31}));?")
#: Every character that ends a line for a reader, besides ``\n``.
_LINE_END = re.compile("\r\n|[\r\x0b\x0c\x85\u2028\u2029]")
#: Control characters, and characters that show nothing but can split a word.
_UNSEEN = re.compile(
    "[\x00-\x08\x0e-\x1f\x7f\u00ad\u200b\u2060-\u2064\ufeff\u202a-\u202e\u2066-\u2069]"
)
#: More of them, which some scripts and emoji need: only between two plain
#: characters, where they can do nothing but split a word.
_JOINERS = "\u061c\u200c-\u200f\ufe00-\ufe0f\U000e0000-\U000e007f\U000e0100-\U000e01ef"
_SPLITTER = re.compile(f"(?<=[!-~])[{_JOINERS}]+(?=[!-~])")
_JOINER = re.compile(f"[{_JOINERS}]")
#: Tags GitHub loads something for when the comment is shown.
_LOADS = re.compile(
    r"<(?=/?(?:img|picture|source|video|audio|image|svg|iframe|object|embed)\b)", re.IGNORECASE
)
#: ``/deploy``, ``/ok-to-test``: one word after a slash that no path goes on from.
_COMMAND = re.compile(r"(?<![\w./~:%<-])/(?=[A-Za-z][\w-]*(?![\w/.]))")
#: ``owner/name#12``: GitHub links it, and may note it in that other thread. An
#: escaped ``\#`` as well.
_REFERENCE = re.compile(r"(?<=[\w.-])(\\?#)(?=\d)")
#: The address of a thread or commit, which GitHub turns into the same reference.
_THREAD_URL = re.compile(
    r"(?i)(github\.com/[\w.-]+/[\w.-]+/(?:issues|pull|discussions|commit)/)(?=\w)"
)

#: A closing remark shorter than this ("Done.") is not the answer on its own,
#: nor is one under this share of the longest part.
_MIN_ANSWER_CHARS = 40
_ANSWER_SHARE = 0.5


def marker(delivery_id: str) -> str:
    """The hidden first line of a reply. It is how a reply already posted is found again."""
    return f"<!-- agentos-{delivery_id} -->"


def final_answer(parts: Sequence[str]) -> str:
    """The answer among the text *parts* a turn wrote between its tool calls.

    From the last substantial part to the end, so "Now I read X." before a tool
    call is left out and a report followed by a short remark is kept whole.
    """
    texts = [text for part in parts if (text := part.strip())]
    if not texts:
        return ""
    enough = max(_MIN_ANSWER_CHARS, _ANSWER_SHARE * max(len(text) for text in texts))
    first = next((i for i in range(len(texts) - 1, -1, -1) if len(texts[i]) >= enough), None)
    return "\n\n".join(texts if first is None else texts[first:])


def _start_of(answer: str) -> str:
    """The part of a long *answer* worth cleaning, ending between two words."""
    if len(answer) <= MAX_RAW_CHARS:
        return answer
    # Half a credential at the end would not be recognised as one.
    words = re.match(r"(?s).*\s", answer[:MAX_RAW_CHARS])
    return f"{words[0]}\n[cut]" if words else ""


def _decoded(entity: re.Match[str]) -> str:
    """The plain character an HTML *entity* stands for, or the entity when it must stay.

    GitHub reads ``&#64;`` as ``@``, with or without the ``;``, so it is cleaned
    as ``@``. ``&lt;``, ``&gt;`` and ``&amp;`` stay: they are there to show the
    character.
    """
    if entity["name"]:
        text = html.unescape(entity[0])
    else:
        digits = (entity["dec"] or entity["hex"]).lstrip("0")
        code = int(digits or "0", 10 if entity["dec"] else 16) if len(digits) <= 7 else 0
        text = chr(code) if 0 < code <= 0x10FFFF else ""
    if _UNSEEN.match(text) or _JOINER.match(text):
        return text
    plain = len(text) == 1 and " " < text < "\x7f" and text not in "<>&"
    return text if plain else entity[0]


def _without_hidden_text(text: str) -> str:
    """*text* with no HTML comment left."""
    out: list[str] = []
    at = 0
    while (start := text.find("<!--", at)) >= 0:
        out.append(text[at:start])
        end = text.find("-->", start + 4)
        at = len(text) if end < 0 else end + 3
    out.append(text[at:])
    return "".join(out)


def _plain(text: str) -> str:
    """*text* with everything undone that can disguise a word: hidden text, unseen
    characters, entities. Repeated, as undoing one can put another together.
    """
    for _ in range(MAX_ROUNDS):
        seen = _without_hidden_text(_SPLITTER.sub("", _UNSEEN.sub("", text)))
        plain = _ENTITY.sub(_decoded, seen)
        if plain == text:
            return text
        text = plain
    # Nested deeper than anybody writes by accident: show the rest as it is written.
    return _UNSEEN.sub("", text).replace("&", "&amp;").replace("<!--", "&lt;!--")


def _without_paths(text: str, hidden_paths: Sequence[tuple[str, str, str]]) -> str:
    for path, before_a_name, alone in sorted(hidden_paths, key=lambda h: len(h[0]), reverse=True):
        text = re.sub(rf"{re.escape(path)}[/\\](?=[\w.])", before_a_name, text)
        text = re.sub(rf"{re.escape(path)}(?![\w-])", alone, text)
    return text


def public_reply(
    answer: str,
    *,
    redact: Callable[[str], str],
    hidden_paths: Sequence[tuple[str, str, str]] = (),
) -> str:
    """*answer* made safe to post, or ``""`` when nothing is left to say.

    First everything that can disguise a word is undone. Then credentials are masked, and each of
    *hidden_paths*, ``(folder, before a name inside it, on its own)``, is
    replaced by the latter two. What stood on both sides of a folder can make a new
    word, so all of that is repeated until nothing changes. Last, what GitHub or a
    bot would act on is broken with a zero-width space: ``@names``, ``/commands``,
    references to threads, and images, which are left as plain links.
    """
    text = _plain(_LINE_END.sub("\n", _start_of(answer)))
    for _ in range(MAX_ROUNDS):
        shown = _without_paths(redact(text), hidden_paths)
        if shown == text:
            break
        text = _plain(shown)
    else:
        text = redact(text)
    text = text.replace("@", f"@{_ZERO_WIDTH}").replace("![", f"!{_ZERO_WIDTH}[")
    text = _LOADS.sub(f"<{_ZERO_WIDTH}", _COMMAND.sub(f"{_ZERO_WIDTH}/", text))
    text = _THREAD_URL.sub(rf"\1{_ZERO_WIDTH}", _REFERENCE.sub(rf"\1{_ZERO_WIDTH}", text))
    return cut(text.strip(), MAX_REPLY_CHARS)


def with_marker(body: str, delivery_id: str) -> str:
    # First, so an unclosed code block in the answer cannot make it visible.
    return f"{marker(delivery_id)}\n{body}"
