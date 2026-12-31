"""An approval prompt as the messages a chat gets, with the agent's text kept inside its marks.

The command is an agent's, and a tool's name can come from a plugin, an MCP
server or a coding harness. Both are shown as code that they cannot close, so
nothing in them reads as the gateway's words, a link or a mention.

What ends a code block depends on who draws it:

* Telegram: our own renderer (``channels/_telegram_formatting.py``) closes a
  block only on a fence at least as long as its opener, so the fence is made
  longer than any run of backticks in the command. Email and the terminal draw
  nothing: the same fence reads there as plain text.
* Slack and Discord end a block at the first three backticks, whatever opened
  it. How Teams reads a longer fence is not documented. For these, and for any
  other channel, three or more backticks in a row are written as codes.

A command that does not fit in one message is sent whole over several. The
caller puts the buttons on the last, so nobody is offered an answer before the
end of the command is on the screen.
"""

from __future__ import annotations

import re
from typing import Any

from agentos.display_text import UNSAFE_CHARS

#: Where a fence longer than the command's own backticks holds.
_LONG_FENCE_KINDS = frozenset({"telegram", "email", "terminal"})
#: The most one message holds, in :func:`_width` units: Telegram's 4096 of rendered
#: HTML, a Slack section's 3000, Discord's 2000. A Teams activity takes 32 KB of
#: UTF-16 JSON, where one unit is at most 4 bytes.
_MESSAGE_UNITS = {"telegram": 4096, "slack": 3000, "discord": 2000, "msteams": 8000}
#: Room for the wording, the tags of the rendered code and the caller's note.
_KEPT_UNITS = 400
_NAME_UNITS = 400

_CODES_NOTE = (
    "Hidden characters, and backticks that would end the code block, are shown as codes "
    "(\\x60 is a backtick)."
)
_ESCAPED_WIDTH = {"&": 5, "<": 4, ">": 4, '"': 6, "'": 6}


def _width(char: str) -> int:
    """UTF-16 units of *char* once escaped for HTML: no channel counts it as more."""
    return _ESCAPED_WIDTH.get(char) or (2 if char > "\uffff" else 1)


def _code(match: re.Match[str]) -> str:
    return "".join(
        "\\x60" if char == "`" else char.encode("unicode_escape").decode("ascii")
        for char in match.group()
    )


def _visible(text: str) -> str:
    """*text* with controls, direction marks and other hidden characters written as codes."""
    shown = UNSAFE_CHARS.sub(lambda m: m[0] if m[0] in "\n\t" else _code(m), text)
    # A lone surrogate cannot be sent at all.
    return shown.encode("utf-8", "backslashreplace").decode("utf-8")


def _name(value: Any) -> str:
    shown = re.sub(r"[\n\t`]", _code, _visible(str(value or "").strip() or "tool"))
    head = _head_end(shown, 0, _NAME_UNITS)
    return shown if head == len(shown) else f"{shown[:head]}…"


def _head_end(text: str, start: int, room: int) -> int:
    """Where the longest part of *text* from *start* that fits in *room* ends."""
    end = start
    while end < len(text) and (room := room - _width(text[end])) >= 0:
        end += 1
    return end


def _pieces(text: str, room: int) -> list[str]:
    """*text* in parts of at most *room*, cut after a line where one ends late enough."""
    pieces: list[str] = []
    start = 0
    while (end := _head_end(text, start, room)) < len(text):
        line = text.rfind("\n", start + (end - start) // 2, end)
        cut = end if line < 0 else line + 1
        pieces.append(text[start:cut])
        start = cut
    return [*pieces, text[start:]]


def approval_prompt_messages(pending: dict[str, Any], kind: str) -> list[str]:
    """The prompt for *pending* on a channel of this *kind*, in the order to send it."""
    command = str(pending.get("command") or "").replace("\r\n", "\n")
    shown = _visible(command)
    fence = "```"
    if kind in _LONG_FENCE_KINDS:
        fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`+", shown))])
    else:
        shown = re.sub("`{3,}", _code, shown)
    name = _name(pending.get("tool_name"))
    if not command:
        text = f"⚠️ Tool `{name}` requires human approval."
        return [_slack_escaped(text) if kind == "slack" else text]
    units = _MESSAGE_UNITS.get(kind)
    room = units - _KEPT_UNITS - sum(map(_width, name)) if units else len(shown) * 6 + 1
    pieces = _pieces(shown, room)

    messages: list[str] = []
    for number, piece in enumerate(pieces, 1):
        part = f", part {number} of {len(pieces)}" if len(pieces) > 1 else ""
        body = piece.removesuffix("\n") if number < len(pieces) else piece
        text = f"⚠️ Tool `{name}` requires human approval{part}:\n{fence}\n{body}\n{fence}"
        messages.append(_slack_escaped(text) if kind == "slack" else text)
    if shown != command:
        messages[-1] += f"\n{_CODES_NOTE}"
    return messages


def _slack_escaped(text: str) -> str:
    """Slack makes mentions, channels and labelled links of ``<...>``, in code too."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


__all__ = ["approval_prompt_messages"]
