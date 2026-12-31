"""A request for a change: its form, who may make one, and what an approval covers."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import replace
from typing import Any

import pytest

from agentos.work import change
from agentos.work.change import CheckResult, approval_digest, asks_for_change, file_flags
from agentos.work.config import WorkConfig
from agentos.work.model import ACCEPTED, JOINED, REFUSED, ChangePolicy, Comment, Policy
from agentos.work.policy import decide, mentions, own_text
from agentos.work.reply import public_reply

ALICE, BOB, AGENT = 1, 2, 900
QUESTIONS = Policy(
    account_id=AGENT, account_login="helper-bot", allowed_ids=frozenset({ALICE, BOB}), max_per_day=9
)
POLICY = replace(QUESTIONS, change=ChangePolicy(frozenset({ALICE}), max_per_day=2))
ASK = Comment(
    event_id="github:comment:1",
    thread_key="acme/site#7",
    number=7,
    title="Docs",
    thread_url="",
    text="@helper-bot change: say which port",
    url="",
    created_at_ms=1_000,
    actor_id=ALICE,
    actor_login="alice",
)


# ── the form ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "@helper-bot change: say which port",
        "@Helper-Bot CHANGE: say which port",
        "@helper-bot, change: x",
        "@helper-bot: change: x",
        "@helper-bot,change:x",
        "  @helper-bot \t change:\tx",
        "Thanks!\r\n@helper-bot change: x\r\nAnd more.",
        "> quoted\n\n@helper-bot change: x",
        "<!-- a note -->@helper-bot change: x",
        "@helper-bot change: `port = 1`",
        "@helper-bot change: x <!-- @helper-bot -->",
    ],
)
def test_the_form_is_a_request_for_a_change(text: str) -> None:
    decision = decide(replace(ASK, text=text), POLICY, ticket_open=False)
    assert (decision.outcome, decision.reason, decision.starts_run) == (
        ACCEPTED,
        "change_request",
        True,
    )


@pytest.mark.parametrize(
    "text",
    [
        "@helper-bot change the colour?",
        "@helper-bot change",
        "@helper-bot change:",
        "@helper-bot change:  \nsay which port",
        "@helper-bot change: <!-- say which port -->",
        "@helper-bot please change: x",
        "@helper-bot changes: x",
        "@helper-bot; change: x",
        "@helper-bot\nchange: x",
        "please @helper-bot change: x",
        "- @helper-bot change: x",
        "**@helper-bot** change: x",
        "`x` @helper-bot change: x",
        "<code>x</code> @helper-bot change: x",
        "hi @helper-bot\n> @helper-bot change: x",
        "hi @helper-bot\n```\n@helper-bot change: x\n```",
        "hi @helper-bot\n\n    @helper-bot change: x",
        "hi @helper-bot `@helper-bot change: x`",
        "hi @helper-bot <!--\n@helper-bot change: x\n-->",
    ],
)
def test_anything_else_stays_a_question(text: str) -> None:
    decision = decide(replace(ASK, text=text), POLICY, ticket_open=False)
    assert (decision.outcome, decision.reason) == (ACCEPTED, "direct_mention")


@pytest.mark.parametrize("text", ["@helper-bots change: x", "@other change: x", "change: x", ""])
def test_another_name_is_no_request(text: str) -> None:
    assert not asks_for_change(own_text(text), "helper-bot")
    assert not asks_for_change("@ change: x", "")
    assert not mentions(text, "helper-bot")


# ── who may, and how often ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("comment", "facts", "outcome", "reason"),
    [
        ({}, {}, ACCEPTED, "change_request"),
        ({}, {"ticket_open": True}, JOINED, "change_request"),
        ({"actor_id": BOB}, {}, REFUSED, "change_not_allowed"),
        ({"actor_id": BOB, "is_pull": True}, {}, REFUSED, "change_not_allowed"),
        ({"is_pull": True}, {}, REFUSED, "change_in_pull_request"),
        ({}, {"changes_last_day": 1}, ACCEPTED, "change_request"),
        ({}, {"changes_last_day": 2}, REFUSED, "change_daily_limit"),
        ({}, {"accepted_last_day": 9}, REFUSED, "daily_limit"),
        # Everything that refuses a question refuses this first.
        ({"actor_id": 66}, {}, REFUSED, "sender_not_allowed"),
        ({"person": False}, {}, REFUSED, "not_a_person"),
        ({"edited": True, "editor_id": BOB}, {}, REFUSED, "edited_by_other"),
        ({"text": "@helper-bot where?", "actor_id": BOB}, {}, ACCEPTED, "direct_mention"),
        ({"text": "@helper-bot where?"}, {"changes_last_day": 2}, ACCEPTED, "direct_mention"),
    ],
)
def test_the_decision_table_for_changes(
    comment: dict[str, Any], facts: dict[str, Any], outcome: str, reason: str
) -> None:
    decision = decide(replace(ASK, **comment), POLICY, **{"ticket_open": False, **facts})
    assert (decision.outcome, decision.reason, decision.mentioned) == (outcome, reason, True)


def test_without_a_change_policy_the_form_is_a_question_like_any_other() -> None:
    decision = decide(ASK, QUESTIONS, ticket_open=False, changes_last_day=99)
    assert (decision.outcome, decision.reason) == (ACCEPTED, "direct_mention")
    # The name kept with every decision is the one it always was.
    assert QUESTIONS.version == "eaa16993528e"
    other = replace(POLICY, change=ChangePolicy(frozenset({ALICE, BOB}), max_per_day=2))
    assert len({QUESTIONS.version, POLICY.version, other.version}) == 3


# ── the setting ──────────────────────────────────────────────────────────────

SETUP = {"enabled": True, "allowed_users": [{"id": ALICE}], "check_command": ["make", "test"]}


@pytest.mark.parametrize(
    ("changes", "available", "reason", "asked"),
    [
        ({"enabled": False}, True, "disabled", False),
        ({"enabled": False}, False, "disabled", False),
        ({}, False, "not_available", False),
        ({}, True, None, True),
        ({"allowed_users": []}, True, "change_nobody_allowed", True),
        ({"allowed_users": [{"id": ALICE}, {"id": 66}]}, True, "change_user_cannot_ask", True),
        ({"check_command": []}, True, "check_command_missing", True),
    ],
)
def test_what_a_setup_is_missing(
    changes: dict[str, Any], available: bool, reason: str | None, asked: bool
) -> None:
    work = WorkConfig.model_validate(
        {"github": {"allowed_users": [{"id": ALICE}]}, "change": {**SETUP, **changes}}
    )
    assert change.setup_reason(work, available=available) == reason
    assert reason is None or reason in change.HOLD_REASONS
    # Without a list nobody is on it: the request is refused with that reason.
    assert (change.change_policy(work, available=available) is not None) is asked


def test_a_change_can_be_asked_for_only_where_the_owner_switched_it_on() -> None:
    assert change.CHANGES_AVAILABLE is True
    work = WorkConfig.model_validate({"github": {"allowed_users": [{"id": ALICE}]}})
    assert change.setup_reason(work, available=change.CHANGES_AVAILABLE) == "disabled"
    assert change.change_policy(work, available=change.CHANGES_AVAILABLE) is None


@pytest.mark.parametrize(
    "setting",
    [
        {"allowed_users": [{"login": "alice"}]},
        {"check_command": "make test"},
        {"check_command": ["", "x"]},
        {"check_command": ["make", "a\0b"]},
        {"check_read_paths": ["venv"]},
        {"check_read_paths": ["~/venv"]},
        {"check_timeout_minutes": 61},
        {"run_timeout_minutes": 4},
        {"max_runs_per_day": 0},
        {"max_diff_kb": 513},
        {"checks": []},
    ],
)
def test_a_setting_that_makes_no_sense_is_refused(setting: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        WorkConfig.model_validate({"change": setting})
    WorkConfig.model_validate({"change": {"check_read_paths": ["/opt/venv", "C:\\venv"]}})


# ── what an approval covers ──────────────────────────────────────────────────

ROW: dict[str, Any] = {
    "ticket_id": "t1",
    "attempt": 2,
    "repo": "acme/site",
    "base_branch": "main",
    "base_sha": "b" * 40,
    "parent_sha": "a" * 40,
    "commit_sha": "c" * 40,
    "head_owner_id": AGENT,
    "branch": "agentos/issue-7-t1",
    "pull_number": None,
    "title": "St\xf8rrelse",
    "body": "B",
    "reply": "R",
    "commit_message": "M",
    "check_state": "failed",
    "check_json": json.dumps({"exit_code": 1}),
    "check_output": "1 failed",
}


def test_the_digest_is_the_documented_one() -> None:
    said = (
        '{"attempt":2,"baseBranch":"main","baseSha":"BASE","body":"B",'
        '"branch":"agentos/issue-7-t1","checkExitCode":1,"checkOutputSha256":"OUTPUT",'
        '"checkState":"failed","commit":"COMMIT","commitMessage":"M","headOwnerId":900,'
        '"parentSha":"PARENT","pullNumber":null,"reply":"R","repo":"acme/site",'
        '"ticketId":"t1","title":"St\xf8rrelse","v":1}'
    )
    output = hashlib.sha256(b"1 failed").hexdigest()
    filled = {"BASE": "b" * 40, "OUTPUT": output, "COMMIT": "c" * 40, "PARENT": "a" * 40}
    for name, value in filled.items():
        said = said.replace(f'"{name}"', f'"{value}"')
    assert approval_digest(ROW) == hashlib.sha256(said.encode()).hexdigest()


@pytest.mark.parametrize("column", sorted(ROW))
def test_anything_that_changes_makes_another_digest(column: str) -> None:
    other = {"attempt": 3, "head_owner_id": 1, "pull_number": 4, "check_json": '{"exit_code": 0}'}
    assert approval_digest({**ROW, column: other.get(column, "other")}) != approval_digest(ROW)


# ── branch, flags, texts ─────────────────────────────────────────────────────


def test_every_version_of_a_ticket_has_one_branch() -> None:
    assert change.branch_name(7, "0123456789abcdef") == "agentos/issue-7-01234567"


@pytest.mark.parametrize(
    ("path", "facts", "flags"),
    [
        ("src/app.py", {}, ()),
        ("docs/workflows/build.yml", {}, ()),
        ("src/build.yml", {}, ()),
        ("src/reaction.yml", {}, ()),
        (".github/workflows/ci.yml", {}, ("automation",)),
        (".GitHub/Workflows/CI.yml", {}, ("automation",)),
        ("tools/setup/action.yaml", {}, ("automation",)),
        (".gitlab-ci.yml", {}, ("automation",)),
        (".circleci/config.yml", {}, ("automation",)),
        ("ci/Jenkinsfile.release", {}, ("automation",)),
        ("azure-pipelines-nightly.yml", {}, ("automation",)),
        ("CODEOWNERS", {}, ("automation",)),
        ("docs/CODEOWNERS", {}, ("automation",)),
        (".github/dependabot.yml", {}, ("automation",)),
        ("renovate.json5", {}, ("automation",)),
        (".gitlab/renovate.json", {}, ("automation",)),
        (".mergify/config.yml", {}, ("automation",)),
        (".github/settings.yml", {}, ("automation",)),
        (".tekton/build.yaml", {}, ("automation",)),
        (".azure/pipelines/build.yml", {}, ("automation",)),
        (".azure/readme.md", {}, ()),
        (".github/settings.md", {}, ("automation",)),
        (".renovaterc", {}, ("automation",)),
        # Moved away, it stops doing what it did.
        ("old/ci.yml", {"old_path": ".github/workflows/ci.yml"}, ("automation",)),
        ("packages/web/AGENTS.md", {}, ("agent_rules",)),
        ("claude.md", {}, ("agent_rules",)),
        ("run.sh", {"executable": True}, ("executable",)),
        ("a.txt", {"added_text": "one\r\ntwo\tthree\n\U0001f44d\u2764\ufe0f"}, ()),
        ("a.txt", {"added_text": "ok\rrm -rf x"}, ("hidden_text",)),
        ("a.txt", {"added_text": "if a \u202e b"}, ("hidden_text",)),
        ("a.txt", {"added_text": "pass\u200bword"}, ("hidden_text",)),
        ("a.txt", {"added_text": "x\ufe0f\ufe01\ufe02"}, ("hidden_text",)),
        ("a.txt", {"added_text": "x\U000e0041"}, ("hidden_text",)),
        ("a.txt", {"added_text": "\x1b[8m"}, ("hidden_text",)),
        ("a\u202etxt.py", {}, ("hidden_text",)),
        (
            ".github/workflows/x.yml",
            {"executable": True, "added_text": "\u200b"},
            ("automation", "executable", "hidden_text"),
        ),
    ],
)
def test_what_is_pointed_out_about_a_file(
    path: str, facts: dict[str, Any], flags: tuple[str, ...]
) -> None:
    assert file_flags(path, **facts) == flags


def _clean(text: str) -> str:
    return text.replace("@", "(at)").strip()


def test_every_public_text_goes_through_the_cleaner() -> None:
    title = change.pull_title("Ask @everyone\n  now", 7, clean=_clean)
    assert title == "Ask (at)everyone now"
    assert change.commit_message(title, 7).splitlines() == [
        title,
        "",
        "Requested in #7. Written by an AI agent.",
    ]
    body = change.pull_body("Did it, @alice.", 7, None, clean=_clean)
    assert body.startswith("Requested in #7.\n\nAn AI agent wrote")
    assert body.endswith("\n\nWhat the agent says about it:\n\nDid it, (at)alice.")
    assert change.pull_body("", 7, None, clean=_clean).endswith("before it was published.")
    reply = change.issue_reply("Did it, @alice.", clean=_clean)
    assert reply.startswith("Did it, (at)alice.\n\nIt is a draft")
    url = "https://github.com/acme/site/pull/12"
    opened = change.with_pull_link(reply, url, updated=False)
    assert opened == f"Opened a draft pull request: {url}\n\n{reply}"
    assert change.with_pull_link(reply, url, updated=True).startswith("Updated a draft")


def _public(text: str) -> str:
    return public_reply(text, redact=lambda one: one)


@pytest.mark.parametrize(
    "words",
    [
        "fixes #1",
        "Fix #1",
        "FIXED: #1",
        "closes #1",
        "resolved GH-1",
        "Resolves acme/other#1",
        "close https://github.com/acme/site/issues/1",
        "fixes **#1**",
        "fix&#101;s #1",
        "(closes #1)",
        "[skip ci]",
        "[CI Skip]",
        "[no ci]",
        "[skip actions]",
        "[ci-skip]",
        "skip-checks: true",
        "***NO_CI***",
        "<b>Fixes</b> #1",
        "fixes <span class=x>#1</span>",
        "fixes<br/>#1",
        "fixes&nbsp;#1",
        "fixes <https://github.com/acme/site/issues/1>",
        "fixes ************ #1",
        "fixes \uff031",
        "\u4fee\u590dfixes #1",
    ],
)
def test_words_a_forge_acts_on_are_broken_in_a_pull_request(words: str) -> None:
    """Broken with a character that shows nothing: what is read stays the same."""
    title = change.pull_title(f"Crash on start, {words}", 7, clean=_public)
    message = change.commit_message(f"Crash on start, {words}", 7)
    body = change.pull_body(f"Done. {words}", 7, None, clean=_public)
    acts = re.compile(
        r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)(?:<[^>h]*>|&nbsp;|[\s:*<])*"
        r"(?:[\w/-]*[#\uff03]|gh-|https?:)"
        r"|\[(?:skip ci|ci skip|no ci|skip actions|ci-skip)\]|skip-checks:|no_ci",
        re.IGNORECASE,
    )
    plain = _public(words).replace("\u200b", "")
    assert acts.search(plain), "the test itself looks for the wrong thing"
    for text in (title, body, change.commit_message(title, 7)):
        assert not acts.search(text)
        assert plain in text.replace("\u200b", "")
    assert not acts.search(message)


@pytest.mark.parametrize(
    "words",
    [
        "Fix the port",
        "It closes the window, see #1",
        "prefix #1",
        "hotfix #1",
        "fixes 12 of them",
        "fixes <b>it</b>, see #1",
        "[skipper] and [x]",
        "skip this",
        "[a link](https://example.invalid/skip)",
    ],
)
def test_other_words_stay_as_they_are(words: str) -> None:
    assert change.pull_title(words, 7, clean=lambda text: text) == words
    assert change.pull_body(words, 7, None, clean=lambda text: text).endswith(f"\n\n{words}")


def test_a_summary_cannot_fold_away_what_the_gateway_says() -> None:
    check = CheckResult("failed", ("make",), 1, 1, 2)
    body = change.pull_body("Done.\n\n<details><summary>x", 7, check, clean=_public)
    summary = body.index("Done.")
    for said in ("Requested in #7.", "failed (exit 1).", "An AI agent wrote this change."):
        assert body.index(said) < summary


@pytest.mark.parametrize(
    "unit",
    [
        "fix.",
        "fix_",
        "fix-",
        "[skip ",
        "[",
        "closes a/",
        "no ",
        "fix *",
        "fix<b>",
        "fix" + "<>" * 30,
        "fix" + "<b " * 20,
        "fix" + "&a;" * 20,
        "fix" + " " * 60,
    ],
)
def test_a_long_text_is_read_quickly(unit: str) -> None:
    start = time.process_time()
    change.pull_body(unit * (16_000 // len(unit)), 7, None, clean=lambda text: text)
    assert time.process_time() - start < 1.0


def test_a_long_or_empty_title_and_summary_still_fit() -> None:
    assert change.pull_title(" \n ", 7, clean=_clean) == "Change requested in #7"
    assert len(change.pull_title("x" * 500, 7, clean=_clean)) == change.MAX_TITLE_CHARS
    assert len(change.issue_reply("x" * 9_000, clean=_clean)) < change.MAX_SUMMARY_CHARS + 100
    assert (
        change.issue_reply("", clean=_clean)
        == "It is a draft: a person has to review and merge it."
    )


@pytest.mark.parametrize(
    ("state", "exit_code", "said"),
    [
        ("passed", 0, "passed."),
        ("failed", 3, "failed (exit 3)."),
        ("timed_out", None, "did not end in time."),
        ("not_started", None, "could not be started."),
    ],
)
def test_the_body_says_how_the_check_ended_and_nothing_it_printed(
    state: str, exit_code: int | None, said: str
) -> None:
    check = CheckResult(state, ("/opt/private/check",), exit_code, 1, 2, output="all PASSED")
    body = change.pull_body("Did it.", 7, check, clean=_clean)
    assert f"The check that is set up for the agent {said}" in body
    assert "PASSED" not in body and "/opt/private" not in body
