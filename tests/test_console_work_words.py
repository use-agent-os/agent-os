"""The console's GitHub page has a text for every word ``work.*`` answers with.

The gateway names each state and each reason with one fixed word. The page
turns it into a sentence with the tables in
``frontend/src/lib/github/words.ts``. This reads the words out of the
gateway's source, so a word that is added there without a text here fails, and
so does a text whose word is gone.
"""

from __future__ import annotations

import ast
import inspect
import re
import types
import typing
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.gateway import work_change, work_change_store, work_store, work_wiring
from agentos.gateway.contract.methods import work as contract
from agentos.gateway.contract.methods import work_change as change_contract
from agentos.session_messaging.outbox import DELIVERY_TIMEOUT_REASON
from agentos.work import change, engine, github, model, policy, publish, repository

_WORDS_TS = Path(__file__).resolve().parents[1] / "frontend" / "src" / "lib" / "github" / "words.ts"


def _table_body(name: str) -> str:
    """What stands in one table in ``words.ts``."""
    source = _WORDS_TS.read_text(encoding="utf-8")
    match = re.search(rf"^export const {name}\b[^=]*= \{{\n(?P<body>.*?)^\}}", source, re.M | re.S)
    assert match, f"{name} not found in words.ts"
    return match["body"]


def _table(name: str) -> set[str]:
    """The keys of one table in ``words.ts``."""
    return set(re.findall(r"^  ([a-z_]+):", _table_body(name), re.M))


def _nodes(source: typing.Any) -> Iterator[ast.AST]:
    return ast.walk(ast.parse(inspect.cleandoc("\n" + inspect.getsource(source))))


def _strings(node: ast.AST | None) -> set[str]:
    """Every string constant in *node*: both sides of ``x or "word"`` and of an ``if``."""
    if node is None:
        return set()
    return {
        child.value
        for child in ast.walk(node)
        if isinstance(child, ast.Constant) and isinstance(child.value, str)
    }


def _calls(source: typing.Any, name: str) -> Iterator[ast.Call]:
    for node in _nodes(source):
        if isinstance(node, ast.Call):
            called = node.func
            if getattr(called, "attr", getattr(called, "id", None)) == name:
                yield node


def _returned(function: typing.Any) -> set[str]:
    return {
        word
        for node in _nodes(function)
        if isinstance(node, ast.Return)
        for word in _strings(node.value)
    }


def _said(module: types.ModuleType, node: ast.AST) -> set[str]:
    """The words an argument can be: written out, a constant, or a name set just before.

    Anything else fails: a word this cannot read is a word nobody checks.
    """
    match node:
        case ast.Constant(value=str(word)):
            return {word}
        case ast.IfExp():
            return _said(module, node.body) | _said(module, node.orelse)
        case ast.BoolOp():
            return set().union(*(_said(module, value) for value in node.values))
        case ast.Attribute(value=ast.Name(id=owner)) if isinstance(
            getattr(module, owner, None), types.ModuleType
        ):
            return {getattr(getattr(module, owner), node.attr)}
        case ast.Name(id=name) if isinstance(getattr(module, name, None), str):
            return {getattr(module, name)}
        case ast.Name(id=name):
            found = [
                _said(module, assigned.value)
                for assigned in _nodes(module)
                if isinstance(assigned, ast.Assign)
                and any(isinstance(to, ast.Name) and to.id == name for to in assigned.targets)
                and _is_word(module, assigned.value)
            ]
            assert found, f"{module.__name__}: cannot tell what {name} is"
            return set().union(*found)
    raise AssertionError(f"{module.__name__}: cannot read {ast.unparse(node)}")


def _is_word(module: types.ModuleType, node: ast.AST) -> bool:
    match node:
        case ast.Constant(value=str()):
            return True
        case ast.IfExp():
            return _is_word(module, node.body) and _is_word(module, node.orelse)
        case ast.Name(id=name):
            return isinstance(getattr(module, name, None), str)
    return False


def _github_errors() -> set[str]:
    return {
        word
        for module in (github, engine, work_wiring)
        for call in _calls(module, "GitHubError")
        for word in _said(module, call.args[0])
    }


def hold_reasons() -> set[str]:
    """What ``WorkService.hold_reason`` can answer."""
    return _returned(work_wiring.blocked_reason) | _returned(work_wiring.WorkService.hold_reason)


def read_errors() -> set[str]:
    """The first word of ``lastError``."""
    mismatch = str(engine.AccountMismatchError())
    failed = {
        "".join(part.value for part in arg.values if isinstance(part, ast.Constant))
        for call in _calls(work_wiring.WorkService.poll_once, "_failed")
        for arg in call.args
        if isinstance(arg, ast.JoinedStr)
    }
    # The same table explains why a publication is tried again (``publish._word_of``).
    publishing = {repository.PUSH_FAILED, publish.UNEXPECTED}
    return _github_errors() | {mismatch} | {text.split(":")[0] for text in failed} | publishing


def ticket_reasons() -> set[str]:
    """What a ticket that needs the owner can carry as its ``stageReason``."""
    failed_runs = {
        word
        for module in (work_wiring, work_change)
        for call in _calls(module, "RunResult")
        for keyword in call.keywords
        if keyword.arg in ("failed", "lost")
        for word in _strings(keyword.value)
    }
    no_text = {word for call in _calls(engine, "fail_run") for word in _strings(call.args[2])}
    refused = {f"reply_{word}" for word in _github_errors() if github.GitHubError(word).permanent}
    given_up = {
        arg.value
        for call in _calls(engine, "_give_up")
        for arg in call.args
        if isinstance(arg, ast.Constant)
    }
    dropped = {
        word
        for module in (engine, work_wiring)
        for call in _calls(module, "reply_dropped")
        for word in _strings(call.args[2])
    }
    interrupted = {
        node.value.elts[1].value
        for node in _nodes(work_store.WorkStore.recover_interrupted)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Tuple)
        and isinstance(node.value.elts[1], ast.Constant)
        and node.value.elts[1].value
    }
    # Written by the statement itself.
    in_sql = set(re.findall(r"stage_reason = '([a-z_]+)'", inspect.getsource(work_store)))
    # What a claim that finds nobody left to answer says.
    unclaimed = {
        word
        for node in _nodes(work_store.WorkStore.claim_run)
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "why"
        for word in _strings(node.value)
    }
    # ``recover`` passes on the reason the outbox gave up for.
    expired = {DELIVERY_TIMEOUT_REASON}
    said = failed_runs | no_text | refused | given_up | dropped | interrupted | in_sql | expired
    return said | unclaimed


def every_ticket_reason() -> set[str]:
    """With those a change brings: declared in one place, where the parts that say them look."""
    return ticket_reasons() | change.TICKET_REASONS


def decision_reasons() -> set[str]:
    """Why a comment that is recorded was decided as it was."""
    noted = re.findall(r"'owner_note'", inspect.getsource(work_change_store.ChangeStore.revise))
    assert len(noted) == 2, "the kind and the reason of the owner's own request"
    return {
        call.args[1].value
        for call in _calls(policy.decide, "Decision")
        if ast.unparse(call.args[0]) != "IGNORED" and isinstance(call.args[1], ast.Constant)
    } | {change.OWNER_NOTE}


def decisions() -> set[str]:
    return _literals(contract.WorkEvent, "decision")


def _literals(model: typing.Any, field: str) -> set[str]:
    return set(typing.get_args(model.model_fields[field].annotation))


def check_states() -> set[str]:
    said = {value for name, value in vars(change).items() if name.startswith("CHECK_")}
    assert said == _literals(change_contract.WorkChangeChecks, "state")
    return said


def change_states() -> set[str]:
    assert set(change.CHANGE_STATES) == _literals(change_contract.WorkChange, "state")
    return set(change.CHANGE_STATES)


@pytest.mark.parametrize(
    ("table", "words", "one_of_them"),
    [
        ("HOLD_WORDS", hold_reasons, "safe_mode"),
        ("ERROR_WORDS", read_errors, "internal"),
        ("STAGE_WORDS", lambda: set(model.STAGES), "needs_you"),
        ("TICKET_WORDS", every_ticket_reason, "interrupted"),
        ("DECISION_WORDS", decisions, "would_accept"),
        ("REASON_WORDS", decision_reasons, "daily_limit"),
        ("CHANGE_HOLD_WORDS", lambda: set(change.HOLD_REASONS), "not_available"),
        ("CHANGE_STATE_WORDS", change_states, "superseded"),
        ("CHECK_WORDS", check_states, "not_started"),
        ("FLAG_WORDS", lambda: set(change.FILE_FLAGS), "automation"),
    ],
)
def test_every_word_has_a_text(
    table: str, words: typing.Callable[[], set[str]], one_of_them: str
) -> None:
    said = words()
    assert one_of_them in said, "the words are not read from the source any more"
    has_text = _table(table)
    assert said - has_text == set(), f"give these a text in words.ts, {table}"
    assert has_text - said == set(), f"the gateway does not say these any more: {table}"


#: A ticket with one of these is not shown as one that failed, on Home and in the Inbox.
NOT_A_FAILURE = {
    # It waits for a decision, or for somebody to look or to ask.
    "change_ready",
    "change_not_allowed",
    "sender_not_allowed",
    "posted_as_other_account",
    # It never waits for the owner: it is over, or goes on by itself.
    "change_discarded",
    "change_held",
    "change_put_back",
    "agent_changed",
    "repository_changed",
}


def test_every_reason_is_a_failure_or_named_as_none() -> None:
    """A new word is marked with ``failed: true`` in ``TICKET_WORDS`` or listed above."""
    entries = re.findall(r"^  ([a-z_]+): \{(.*?)\},?$", _table_body("TICKET_WORDS"), re.M | re.S)
    marked = {word for word, entry in entries if "failed: true" in entry}
    assert "run_failed" in marked, "the marks are not read from the table any more"
    assert marked & NOT_A_FAILURE == set(), "marked as a failure, and named as none"
    assert every_ticket_reason() - marked - NOT_A_FAILURE == set(), "decide what these are"
    assert NOT_A_FAILURE - every_ticket_reason() == set(), "the gateway does not say these"


def test_the_console_says_how_long_lines_are_really_kept() -> None:
    logic = (_WORDS_TS.parent / "review-logic.ts").read_text(encoding="utf-8")
    assert re.findall(r"^export const KEEP_LINES_DAYS = (\d+)$", logic, re.M) == [
        str(change.KEEP_LINES_DAYS)
    ]


def test_the_documented_reasons_are_the_ones_the_gateway_gives() -> None:
    """The guide's list is what the texts were written from."""
    guide = (_WORDS_TS.parents[4] / "docs" / "github-work.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"`([a-z_]+)`", guide))
    assert hold_reasons() - documented <= {"check_failed"}
    assert ticket_reasons() - change.TICKET_REASONS - documented <= {DELIVERY_TIMEOUT_REASON}
    # What only a change brings is documented from the release that makes one.
    if change.CHANGES_AVAILABLE:
        assert (change.TICKET_REASONS | change.HOLD_REASONS) - documented == set()
    else:
        assert change.NOT_AVAILABLE in documented
