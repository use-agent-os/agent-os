"""An agent's answer as the text of a public comment."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from agentos.work.model import cut

MAX_REPLY_CHARS = 8_000

_ZERO_WIDTH = "\u200b"
_AT_ENTITY = re.compile(r"&#0*64;|&#x0*40;|&commat;", re.IGNORECASE)
_COMMAND_LINE = re.compile(r"^([ \t>*-]*)/(?=\w)", re.MULTILINE)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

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


def _without_hidden_text(text: str) -> str:
    """*text* with no HTML comment left, so an answer cannot carry a marker or hidden words."""
    out: list[str] = []
    at = 0
    while (start := text.find("<!--", at)) >= 0:
        out.append(text[at:start])
        end = text.find("-->", start + 4)
        at = len(text) if end < 0 else end + 3
    out.append(text[at:])
    return "".join(out).replace("<!--", "&lt;!--")


def _without_paths(text: str, hidden_paths: Sequence[tuple[str, str, str]]) -> str:
    for path, before_a_name, alone in sorted(hidden_paths, key=lambda h: len(h[0]), reverse=True):
        text = re.sub(rf"{re.escape(path)}[/\\\\](?=[\w.])", before_a_name, text)
        text = re.sub(rf"{re.escape(path)}(?![\w-])", alone, text)
    return text


def public_reply(
    answer: str,
    *,
    redact: Callable[[str], str],
    hidden_paths: Sequence[tuple[str, str, str]] = (),
) -> str:
    """*answer* made safe to post, or ``""`` when nothing is left to say.

    Credentials are masked and hidden text removed. Each of *hidden_paths* is
    ``(folder, before a name inside it, on its own)`` and is replaced by the
    latter two. Every ``@`` and line-start ``/command`` is broken with a
    zero-width space, so a reply notifies nobody and calls no other bot.
    """
    text = _CONTROL.sub("", answer.replace("\r\n", "\n"))
    text = _without_hidden_text(text)
    text = _without_paths(redact(text), hidden_paths)
    text = _AT_ENTITY.sub("@", text).replace("@", f"@{_ZERO_WIDTH}")
    text = _COMMAND_LINE.sub(rf"\1{_ZERO_WIDTH}/", text)
    return cut(text.strip(), MAX_REPLY_CHARS)


def with_marker(body: str, delivery_id: str) -> str:
    # First, so an unclosed code block in the answer cannot make it visible.
    return f"{marker(delivery_id)}\n{body}"
