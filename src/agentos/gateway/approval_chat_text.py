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

A command that does not fit in one message comes in parts. Each says which
approval it belongs to, its number, and whether it goes on inside a line, so
the exact command can be read back from them. Past :data:`MAX_PARTS` the chat
gets the first part and is told where the rest can be read; the caller then
offers no button that allows.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from agentos.display_text import shown_units

#: The most messages one command is shown in.
MAX_PARTS = 8
#: Where a fence longer than the command's own backticks holds.
_LONG_FENCE_KINDS = frozenset({"telegram", "email", "terminal"})
#: The most one message holds, in :func:`_width` units: Telegram's 4096 of rendered
#: HTML, a Slack section's 3000, Discord's 2000. A Teams activity takes 32 KB of
#: UTF-16 JSON, where one unit is at most 4 bytes.
_MESSAGE_UNITS = {"telegram": 4096, "slack": 3000, "discord": 2000, "msteams": 8000}
#: Room for the wording, the tags of the rendered code and the caller's note.
_KEPT_UNITS = 500
_NAME_UNITS = 400

_BACKTICK = "\\x60"
_CODES_NOTE = (
    "Codes such as \\x60 (a backtick) stand for hidden characters, and for backticks that would "
    "end the code block."
)
_ESCAPED_WIDTH = {"&": 5, "<": 4, ">": 4, '"': 6, "'": 6}


class ApprovalPrompt(NamedTuple):
    """The messages of one prompt, in the order to send them."""

    messages: list[str]
    #: Whether they show all of the command. If not, nothing may be allowed from them.
    whole: bool = True


def _width(shown: str) -> int:
    """UTF-16 units of *shown* once escaped for HTML: no channel counts it as more."""
    return sum(_ESCAPED_WIDTH.get(char) or (2 if char > "\uffff" else 1) for char in shown)


def _name(value: Any) -> str:
    units = shown_units(str(value or "").strip()[: _NAME_UNITS + 1] or "tool")
    codes = {"\n": "\\n", "\t": "\\t", "`": _BACKTICK}
    units = [codes.get(unit, unit) for unit in units]
    end = _fits(units, 0, _NAME_UNITS)
    return "".join(units[:end]) + ("…" if end < len(units) else "")


def _fits(units: list[str], start: int, room: int) -> int:
    """Where the longest run of *units* from *start* that fits in *room* ends."""
    end = start
    while end < len(units) and (room := room - _width(units[end])) >= 0:
        end += 1
    return end


def _pieces(units: list[str], room: int) -> list[tuple[int, int]]:
    """Where to cut *units* in parts of at most *room*: after a line, if one ends late enough.

    At most one part more than :data:`MAX_PARTS`, which says that they are too many.
    """
    pieces: list[tuple[int, int]] = []
    # Line breaks that end the command are shown with its last character, if they fit.
    last = next((at for at in range(len(units) - 1, -1, -1) if units[at] != "\n"), 0)
    together = _width("".join(units[last:])) <= room
    start = 0
    while (end := _fits(units, start, room)) < len(units) and len(pieces) < MAX_PARTS:
        if together and start < last:
            end = min(end, last)
        half = start + (end - start) // 2
        # The line break itself is not shown, so it may be the one that no longer fits,
        # but the one that ends the command has to be.
        edge = min(end + 1, len(units) - 1)
        cut = next((at for at in range(edge, half, -1) if units[at - 1] == "\n"), end)
        pieces.append((start, cut))
        start = cut
    return [*pieces, (start, end)]


def approval_prompt(pending: dict[str, Any], kind: str) -> ApprovalPrompt:
    """The prompt for *pending* on a channel of this *kind*."""

    def escaped(text: str) -> str:
        return _slack_escaped(text) if kind == "slack" else text

    name = _name(pending.get("tool_name"))
    head = f"⚠️ Tool `{name}` requires human approval"
    command = str(pending.get("command") or "")
    if not command:
        return ApprovalPrompt([escaped(f"{head}.")])

    limit = _MESSAGE_UNITS.get(kind)
    room = limit - _KEPT_UNITS - _width(name) if limit else len(command) * 10
    # Only a bound on the work: a part holds at most *room* characters and the line break
    # at its end, so a command that fits is never cut here.
    visible = command[: (room + 1) * MAX_PARTS]
    units = shown_units(visible)
    fence = "```"
    if kind in _LONG_FENCE_KINDS:
        fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`+", visible))])
    else:
        for run in re.finditer("`{3,}", visible):
            units[run.start() : run.end()] = [_BACKTICK] * len(run[0])

    pieces = _pieces(units, room)
    whole = len(pieces) <= MAX_PARTS and pieces[-1][1] == len(command)
    # The chat tells the parts of two approvals apart by this.
    request = re.sub(r"[^0-9A-Za-z_-]", "", str(pending.get("approval_id") or ""))[:8]
    messages: list[str] = []
    for number, (start, end) in enumerate(pieces if whole else pieces[:1], 1):
        part = ""
        if len(pieces) > 1:
            part = f", request {request}, part {number}" + (
                f" of {len(pieces)}" if whole else " only"
            )
        if start and units[start - 1] != "\n":
            part += ", continues the same line"
        # The line break a part ends with is said by the next one's header.
        shown = units[start:end]
        if end < len(units) and shown[-1] == "\n":
            shown = shown[:-1]
        text = f"{head}{part}:\n{fence}\n{''.join(shown)}\n{fence}"
        if units[start:end] != list(visible[start:end]):
            text += f"\n{_CODES_NOTE}"
        messages.append(escaped(text))
    if not whole:
        messages.append(
            f"⚠️ Request {request}: the command has {len(command):,} characters, and this chat "
            "cannot show all of it. Read it in full in the web console or the desktop app, and "
            "approve it there."
        )
    return ApprovalPrompt(messages, whole)


def _slack_escaped(text: str) -> str:
    """Slack makes mentions, channels and labelled links of ``<...>``, in code too."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


__all__ = ["MAX_PARTS", "ApprovalPrompt", "approval_prompt"]
