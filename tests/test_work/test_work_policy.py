"""The decision table: who asked, whether they mentioned the agent, what happens."""

from __future__ import annotations

import time
from dataclasses import replace

import pytest

from agentos.work.model import (
    ACCEPTED,
    IGNORED,
    JOINED,
    REFUSED,
    WOULD_ACCEPT,
    Comment,
    Policy,
    cut,
)
from agentos.work.policy import decide, mentions

AGENT_ID = 900
ALICE = 1
STRANGER = 2

POLICY = Policy(account_id=AGENT_ID, account_login="helper-bot", allowed_ids=frozenset({ALICE}))

ASK = Comment(
    event_id="github:comment:1",
    thread_key="acme/site#7",
    number=7,
    title="Docs",
    thread_url="https://github.invalid/acme/site/issues/7",
    text="@helper-bot where is the port set?",
    url="https://github.invalid/acme/site/issues/7#issuecomment-1",
    created_at_ms=1_000,
    actor_id=ALICE,
    actor_login="alice",
)
CHAT = replace(ASK, text="I think it is in the config")


@pytest.mark.parametrize(
    ("comment", "policy", "ticket_open", "outcome", "reason", "runs"),
    [
        (ASK, POLICY, False, ACCEPTED, "direct_mention", True),
        (ASK, POLICY, True, JOINED, "follow_up", True),
        (CHAT, POLICY, True, JOINED, "context", False),
        (CHAT, POLICY, False, WOULD_ACCEPT, "allowed_person_without_mention", False),
        # off: an explicit mention still works, anything inferred is ignored.
        (ASK, replace(POLICY, accept_mode="off"), False, ACCEPTED, "direct_mention", True),
        (CHAT, replace(POLICY, accept_mode="off"), False, IGNORED, "no_mention", False),
        (CHAT, replace(POLICY, accept_mode="off"), True, JOINED, "context", False),
        # Somebody else, on a new thread or an open one.
        (replace(ASK, actor_id=STRANGER), POLICY, False, REFUSED, "sender_not_allowed", False),
        (replace(ASK, actor_id=STRANGER), POLICY, True, REFUSED, "sender_not_allowed", False),
        (replace(CHAT, actor_id=STRANGER), POLICY, True, IGNORED, "sender_not_allowed", False),
        # Bots, apps and accounts GitHub no longer names, even with an allowed id.
        (replace(ASK, person=False), POLICY, True, REFUSED, "not_a_person", False),
        (replace(ASK, via_app=True), POLICY, False, REFUSED, "not_a_person", False),
        (replace(ASK, actor_id=None), POLICY, False, REFUSED, "not_a_person", False),
        (replace(CHAT, person=False), POLICY, True, IGNORED, "not_a_person", False),
        # The agent's own comments, whatever they say.
        (replace(ASK, actor_id=AGENT_ID), POLICY, True, IGNORED, "own_comment", False),
        # Words another account put in an allowed person's comment.
        (
            replace(ASK, edited=True, editor_id=STRANGER),
            POLICY,
            False,
            REFUSED,
            "edited_by_other",
            False,
        ),
        (
            replace(ASK, edited=True, editor_id=None),
            POLICY,
            False,
            REFUSED,
            "edited_by_other",
            False,
        ),
        (
            replace(CHAT, edited=True, editor_id=STRANGER),
            POLICY,
            True,
            IGNORED,
            "edited_by_other",
            False,
        ),
        (
            replace(ASK, edited=True, editor_id=ALICE),
            POLICY,
            False,
            ACCEPTED,
            "direct_mention",
            True,
        ),
    ],
)
def test_the_decision_table(comment, policy, ticket_open, outcome, reason, runs) -> None:
    decision = decide(comment, policy, ticket_open=ticket_open)
    assert (decision.outcome, decision.reason, decision.starts_run) == (outcome, reason, runs)
    assert decision.stored is (outcome != IGNORED)


def test_a_person_is_their_account_id_not_their_name() -> None:
    renamed = replace(ASK, actor_login="somebody-else")
    taken = replace(ASK, actor_id=STRANGER, actor_login="alice")
    assert decide(renamed, POLICY, ticket_open=False).outcome == ACCEPTED
    assert decide(taken, POLICY, ticket_open=False).reason == "sender_not_allowed"


def test_the_daily_limit_refuses_the_next_mention_and_not_context() -> None:
    policy = replace(POLICY, max_per_day=2)
    assert decide(ASK, policy, ticket_open=False, accepted_last_day=1).outcome == ACCEPTED
    for ticket_open in (True, False):
        full = decide(ASK, policy, ticket_open=ticket_open, accepted_last_day=2)
        assert (full.outcome, full.reason, full.starts_run) == (REFUSED, "daily_limit", False)
    assert decide(CHAT, policy, ticket_open=True, accepted_last_day=2).outcome == JOINED


@pytest.mark.parametrize(
    "text",
    [
        "@helper-bot please look",
        "please look, @Helper-Bot",
        "(@helper-bot) could you?",
        "**@helper-bot** hi",
        "@helper-bot: hi",
        "@helper-bot.",
        "@helper-bot's opinion?",
        "> quoted\n\n@helper-bot what about this?",
        "```\ncode\n```\n@helper-bot see above",
        "~~~\n```\n~~~\n@helper-bot see above",
        "a `b` @helper-bot `c`",
        "one ` stray backtick @helper-bot",
        "- item\n    - @helper-bot nested item",
        "<!-- note --> @helper-bot",
        "<code>x</code> @helper-bot",
        "line one\r\n@helper-bot line two",
    ],
)
def test_a_mention_counts(text: str) -> None:
    assert mentions(text, "helper-bot")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "helper-bot please look",
        "@helper-bot2 hi",
        "@helper-bots hi",
        "@helper-bot-staging hi",
        "@helper-bot_x hi",
        "@other-helper-bot hi",
        "mail me at someone@helper-bot.example",
        "someone+tag@helper-bot",
        "https://example.invalid/@helper-bot",
        "@helper-bot/reviewers hi",
        "@@helper-bot",
        "`@helper-bot`",
        "``a ` @helper-bot``",
        "```\n@helper-bot\n```",
        "```\n@helper-bot never closed",
        "~~~sh\n@helper-bot\n~~~",
        "````\n```\n@helper-bot\n```\n````",
        "``` not a close\n@helper-bot\n``` still open",
        "> @helper-bot what about this?",
        "   > @helper-bot",
        ">> @helper-bot",
        "text\n\n    @helper-bot in an indented block",
        "\t@helper-bot",
        "<!-- @helper-bot -->",
        "<!-- @helper-bot never closed",
        "<code>@helper-bot</code>",
        "<PRE lang=x>\n@helper-bot\n</PRE>",
        "<code>@helper-bot never closed",
    ],
)
def test_a_mention_does_not_count(text: str) -> None:
    assert not mentions(text, "helper-bot")


@pytest.mark.parametrize(
    "unit", ["`", "` ``", "<code>", "<!--", "@helper-bo", "\n>", "\n```", "\n    ", "<pre `"]
)
def test_the_longest_comment_is_read_quickly(unit: str) -> None:
    """GitHub allows 65,536 characters; none of them may cost quadratic time."""
    text = (unit * 65_536)[:65_536]
    # The CPU time of this thread, best of three: the clock of the process also counts
    # its other threads, and a garbage collection of all a test worker holds is no
    # part of the reading.
    took = []
    for _ in range(3):
        start = time.thread_time()
        mentions(text + "@helper-bot", "helper-bot")
        took.append(time.thread_time() - start)
    assert min(took) < 1.0, took


def test_a_comment_without_the_name_is_not_taken_apart(monkeypatch) -> None:
    """Most comments are like that, and taking one apart costs up to 10 ms."""
    monkeypatch.setattr("agentos.work.policy.own_text", lambda _text: pytest.fail("parsed"))
    assert not mentions("@somebody else, ` `` <pre> " * 100, "helper-bot")


def test_a_deleted_comment_is_refused_without_its_text() -> None:
    gone = replace(ASK, text="", gone=True)
    decision = decide(gone, POLICY, ticket_open=True)
    assert (decision.outcome, decision.reason, decision.starts_run) == (
        REFUSED,
        "comment_gone",
        False,
    )


def test_the_policy_version_names_one_policy() -> None:
    same = Policy(account_id=AGENT_ID, account_login="renamed", allowed_ids=frozenset({ALICE}))
    assert same.version == POLICY.version
    for other in (
        replace(POLICY, accept_mode="off"),
        replace(POLICY, allowed_ids=frozenset({ALICE, STRANGER})),
        replace(POLICY, max_per_day=5),
    ):
        assert other.version != POLICY.version


def test_a_cut_text_says_so_and_fits() -> None:
    assert cut("short", 10) == "short"
    assert cut("x" * 50, 20) == "x" * 14 + "\n[cut]"
