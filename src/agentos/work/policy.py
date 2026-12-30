"""Whether a comment asks for work. Pure: no clock, no network, no model call."""

from __future__ import annotations

import re
from functools import lru_cache

from agentos.work.change import CODE, asks_for_change
from agentos.work.model import (
    ACCEPT_OBSERVE,
    ACCEPTED,
    IGNORED,
    JOINED,
    REFUSED,
    WOULD_ACCEPT,
    Comment,
    Decision,
    Policy,
)

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_QUOTE = re.compile(r" {0,3}>")
_INDENTED = re.compile(r"(?: {4}| {0,3}\t)")
_BACKTICKS = re.compile(r"`+")
_CODE_TAG = re.compile(r"<(pre|code)\b[^<>]*>", re.IGNORECASE)


def _own_lines(text: str) -> list[str]:
    """The lines that are the author's own prose: no code block, no quoted line."""
    kept: list[str] = []
    fence = ""
    blank_before = True
    in_indented = False
    for line in text.splitlines():
        opened = _FENCE.match(line)
        if fence:
            closing = line.strip()
            if (
                opened
                and opened[1][0] == fence[0]
                and len(opened[1]) >= len(fence)
                and not closing.strip(fence[0])
            ):
                fence = ""
            blank_before = False
            continue
        if opened:
            fence = opened[1]
            continue
        blank = not line.strip()
        in_indented = bool(_INDENTED.match(line)) and (blank_before or in_indented)
        if not blank:
            blank_before = False
            if in_indented or _QUOTE.match(line):
                continue
        else:
            blank_before = True
        kept.append(line)
    return kept


def _without_comments(text: str) -> str:
    """*text* less its HTML comments, which nobody reading the page sees."""
    out: list[str] = []
    at = 0
    while (start := text.find("<!--", at)) >= 0:
        out.append(text[at:start])
        end = text.find("-->", start + 4)
        if end < 0:
            return " ".join(out)
        at = end + 3
    out.append(text[at:])
    return " ".join(out)


def _without_code_tags(text: str, gap: str) -> str:
    out: list[str] = []
    lowered = text.lower()
    at = 0
    for tag in _CODE_TAG.finditer(text):
        if tag.start() < at:
            continue
        out.append(text[at : tag.start()])
        end = lowered.find(f"</{tag[1].lower()}", tag.end())
        if end < 0:
            return gap.join(out)
        at = end
    out.append(text[at:])
    return gap.join(out)


def _without_code_spans(text: str, gap: str) -> str:
    """*text* less its inline code: from a run of backticks to the next equal run."""
    runs = [(run.start(), run.end()) for run in _BACKTICKS.finditer(text)]
    later: dict[int, list[int]] = {}
    for index in range(len(runs) - 1, -1, -1):
        later.setdefault(runs[index][1] - runs[index][0], []).append(index)
    out: list[str] = []
    at = 0
    index = 0
    while index < len(runs):
        start, end = runs[index]
        same = later[end - start]
        while same and same[-1] <= index:
            same.pop()
        if same:
            out.append(text[at:start])
            index = same[-1]
            at = runs[index][1]
        index += 1
    out.append(text[at:])
    return gap.join(out)


def own_text(text: str, *, gap: str = " ") -> str:
    """What the author wrote themselves and a reader sees as prose.

    *gap* stands where code was taken out of a line.
    """
    prose = "\n".join(_own_lines(text))
    return _without_code_spans(_without_code_tags(_without_comments(prose), gap), gap)


@lru_cache(maxsize=8)
def _mention(login: str) -> re.Pattern[str]:
    # Not inside a longer name, an email address, a path or a team name.
    return re.compile(rf"(?<![\w@/.+-])@{re.escape(login)}(?![\w/-])", re.IGNORECASE)


def mentions(text: str, login: str) -> bool:
    """Whether *text* addresses ``@login``. Code, quotes and hidden text do not count."""
    # Most comments do not have the name at all: only then is the text taken apart.
    if not login or f"@{login}".lower() not in text.lower():
        return False
    return bool(_mention(login).search(own_text(text)))


def decide(
    comment: Comment,
    policy: Policy,
    *,
    ticket_open: bool,
    accepted_last_day: int = 0,
    changes_last_day: int = 0,
) -> Decision:
    """The one decision on *comment*: by account id, never by a name in the text."""
    if comment.actor_id is not None and comment.actor_id == policy.account_id:
        return Decision(IGNORED, "own_comment")
    if comment.gone:
        return Decision(REFUSED, "comment_gone")
    mentioned = mentions(comment.text, policy.account_login)
    if not comment.person or comment.via_app or comment.actor_id is None:
        if mentioned:
            return Decision(REFUSED, "not_a_person", mentioned)
        return Decision(IGNORED, "not_a_person")
    if comment.actor_id not in policy.allowed_ids:
        if mentioned:
            return Decision(REFUSED, "sender_not_allowed", mentioned)
        return Decision(IGNORED, "sender_not_allowed")
    if comment.edited and comment.editor_id != comment.actor_id:
        if mentioned:
            return Decision(REFUSED, "edited_by_other", mentioned)
        return Decision(IGNORED, "edited_by_other")
    if mentioned:
        change = policy.change
        if change and not asks_for_change(own_text(comment.text, gap=CODE), policy.account_login):
            change = None
        if change and comment.actor_id not in change.allowed_ids:
            return Decision(REFUSED, "change_not_allowed", mentioned)
        if change and comment.is_pull:
            return Decision(REFUSED, "change_in_pull_request", mentioned)
        if accepted_last_day >= policy.max_per_day:
            return Decision(REFUSED, "daily_limit", mentioned)
        if change and changes_last_day >= change.max_per_day:
            return Decision(REFUSED, "change_daily_limit", mentioned)
        if change:
            return Decision(JOINED if ticket_open else ACCEPTED, "change_request", mentioned)
        if ticket_open:
            return Decision(JOINED, "follow_up", mentioned)
        return Decision(ACCEPTED, "direct_mention", mentioned)
    if ticket_open:
        return Decision(JOINED, "context")
    if policy.accept_mode == ACCEPT_OBSERVE:
        return Decision(WOULD_ACCEPT, "allowed_person_without_mention")
    return Decision(IGNORED, "no_mention")
