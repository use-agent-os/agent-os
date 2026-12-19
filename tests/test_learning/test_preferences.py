"""Opt-in recurring owner preferences: detector, consent, counting, review, context."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentos.learning import preferences as prefs_mod
from agentos.learning.preferences import (
    MAX_SESSIONS_PER_KEY,
    MIN_SESSIONS,
    PreferenceError,
    PreferenceLearner,
    detect,
)

REVIEW = ("workflow.review_before_merge", "required")
CONCISE = ("reporting.style", "concise")
BULLETS = ("reporting.style", "bullets")
LANG_VI = ("reporting.language", "vi")
LANG_EN = ("reporting.language", "en")


@pytest.fixture
def learner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PreferenceLearner:
    monkeypatch.setattr(prefs_mod, "learning_dir", lambda: tmp_path / "learning")
    return PreferenceLearner()


def _sessions(learner: PreferenceLearner, text: str, ids: list[str], agent: str = "main") -> list:
    raised: list = []
    for sid in ids:
        raised += learner.observe(agent_id=agent, session_id=sid, text=text)
    return raised


# -- detector -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Please review the PR before merging.", {REVIEW}),
        ("review before merge", {REVIEW}),
        ("Don't merge until I review it", {REVIEW}),
        ("Don't forget to review before merge", {REVIEW}),
        ("Nhớ xem lại code trước khi merge nhé", {REVIEW}),
        ("nho xem lai truoc khi merge", {REVIEW}),
        ("Đừng merge khi chưa review", {REVIEW}),
        ("keep it short", {CONCISE}),
        ("Trả lời ngắn gọn thôi", {CONCISE}),
        ("use bullet points please", {BULLETS}),
        ("Báo cáo dạng gạch đầu dòng", {BULLETS}),
        ("reply in Vietnamese", {LANG_VI}),
        ("trả lời bằng tiếng Anh", {LANG_EN}),
        ("tra loi bang tieng viet", {LANG_VI}),
        ("Review before merge, and keep it short.", {REVIEW, CONCISE}),
    ],
)
def test_detects_catalog_requests_in_english_and_vietnamese(text, expected):
    assert detect(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        # negation, EN and VI, before and after the phrase
        "No need to review before merge this time",
        "you don't need to review before merging",
        "Review before merge is not needed",
        "không cần review trước khi merge",
        "đừng trả lời ngắn gọn",
        "don't be concise",
        # quoted, code and quoted lines are not the owner's own instruction
        'The doc says "review before merge" - what does it mean?',
        "the checklist says `review before merge`",
        "> review before merge\nok what next",
        "Nó ghi “xem lại trước khi merge” là sao?",
        "I'd call 'review before merge' a team rule",
        "```\nreview before merge\n```",
        # unrelated
        "I merged it but review later",
        "translate this to English",
        "",
    ],
)
def test_ignores_negated_quoted_and_unrelated_text(text):
    assert detect(text) == set()


def test_conflicting_variants_in_one_message_count_for_neither():
    assert detect("reply in english, or trả lời bằng tiếng việt") == set()


def test_only_bounded_text_is_scanned():
    assert detect("x " * prefs_mod.MAX_TEXT_CHARS + "review before merge") == set()


# -- consent and counting -----------------------------------------------------


def test_off_by_default_counts_nothing_and_writes_nothing(learner, tmp_path):
    assert learner.is_enabled() is False
    assert _sessions(learner, "review before merge", ["s1", "s2", "s3", "s4"]) == []
    assert not (tmp_path / "learning").exists()
    assert learner.context_block("main") is None


def test_three_distinct_sessions_raise_one_suggestion_with_count_and_reason(learner):
    learner.enable()
    assert _sessions(learner, "review before merge", ["s1", "s2"]) == []
    raised = _sessions(learner, "Nhớ xem lại trước khi merge", ["s3"])
    assert [(i.pref_id, i.variant, i.count, i.status) for i in raised] == [
        (*REVIEW, MIN_SESSIONS, "pending")
    ]
    assert "3 separate conversations" in raised[0].reason
    # A fourth conversation updates the count; still one suggestion.
    assert _sessions(learner, "review before merge", ["s4"]) == []
    (item,) = learner.items()
    assert item.count == 4 and "4 separate" in item.reason


def test_repeats_in_one_session_never_count_twice(learner):
    learner.enable()
    assert _sessions(learner, "review before merge", ["s1"] * 10) == []
    assert learner.items() == []


def test_variants_count_separately(learner):
    learner.enable()
    _sessions(learner, "keep it short", ["s1", "s2"])
    _sessions(learner, "use bullet points", ["s3"])
    assert learner.items() == []
    raised = _sessions(learner, "use bullet points", ["s4", "s5"])
    assert [(i.pref_id, i.variant) for i in raised] == [BULLETS]


def test_agents_are_counted_in_isolation(learner):
    learner.enable()
    _sessions(learner, "review before merge", ["s1", "s2"], agent="main")
    _sessions(learner, "review before merge", ["s3"], agent="ops")
    assert learner.items() == []
    raised = _sessions(learner, "review before merge", ["s4"], agent="main")
    assert [i.agent_id for i in raised] == ["main"]


def test_state_holds_no_text_or_session_ids_and_stays_bounded(learner):
    learner.enable()
    secret_sessions = [f"session-secret-{n}" for n in range(MAX_SESSIONS_PER_KEY + 5)]
    text = "Please review the PR before merging, codeword pineapple"
    _sessions(learner, text, secret_sessions)
    raw = learner.path.read_text(encoding="utf-8")
    for leaked in ("pineapple", "session-secret", "Please review the PR", "codeword"):
        assert leaked not in raw
    evidence = json.loads(raw)["agents"]["main"]["evidence"]
    assert all(len(v) <= MAX_SESSIONS_PER_KEY for v in evidence.values())


def test_agent_cap_bounds_state(learner, monkeypatch):
    monkeypatch.setattr(prefs_mod, "MAX_AGENTS", 2)
    learner.enable()
    for agent in ("a", "b", "c"):
        _sessions(learner, "review before merge", ["s1"], agent=agent)
    assert sorted(learner.load()["agents"]) == ["a", "b"]


def test_sessions_before_activation_never_count(learner):
    _sessions(learner, "review before merge", ["s1", "s2", "s3"])
    learner.enable()
    assert _sessions(learner, "review before merge", ["s4", "s5"]) == []
    assert len(_sessions(learner, "review before merge", ["s6"])) == 1


def test_disable_drops_counts_and_suggestions_and_stops_counting(learner):
    learner.enable()
    _sessions(learner, "review before merge", ["s1", "s2", "s3"])
    _sessions(learner, "keep it short", ["s1", "s2"])
    learner.disable()
    assert learner.items() == []
    assert _sessions(learner, "keep it short", ["s3", "s4"]) == []
    state = learner.load()
    assert state["enabled"] is False and state["agents"]["main"]["evidence"] == {}
    # Re-enabling starts from zero with a fresh salt: the same sessions count anew.
    learner.enable()
    assert _sessions(learner, "keep it short", ["s1", "s2"]) == []


# -- review: edit, accept, dismiss, revoke, clear -------------------------------


def _pending(learner, text="keep it short", agent="main"):
    learner.enable()
    (item,) = _sessions(learner, text, ["s1", "s2", "s3"], agent=agent)
    return item


def test_edit_picks_another_catalog_variant_only(learner):
    item = _pending(learner)
    edited = learner.edit(item.id, "bullets")
    assert (edited.variant, edited.status) == ("bullets", "pending")
    with pytest.raises(PreferenceError, match="variant must be one of"):
        learner.edit(item.id, "write whatever I said")


def test_accept_applies_only_the_catalog_sentence_while_enabled(learner):
    item = _pending(learner, text="Make the report short, codeword pineapple")
    accepted = learner.accept(item.id)
    assert accepted.status == "accepted"
    block = learner.context_block("main")
    assert block is not None and accepted.instruction in block
    assert "pineapple" not in block
    assert learner.context_block("ops") is None
    learner.disable()
    assert learner.context_block("main") is None
    learner.enable()
    assert learner.context_block("main") is not None


def test_accepted_preference_is_not_suggested_again(learner):
    item = _pending(learner)
    learner.accept(item.id)
    assert _sessions(learner, "keep it short", ["s7", "s8", "s9"]) == []
    assert [i.status for i in learner.items()] == ["accepted"]


def test_dismiss_suppresses_further_suggestions(learner):
    item = _pending(learner)
    assert learner.dismiss(item.id).status == "dismissed"
    assert _sessions(learner, "keep it short", ["s4", "s5", "s6", "s7"]) == []
    assert _sessions(learner, "use bullet points", ["s4", "s5", "s6"]) == []
    assert learner.items() == []
    assert learner.suppressed() == {"main": ["reporting.style"]}


def test_revoke_removes_the_preference_from_context_and_suppresses_it(learner):
    item = _pending(learner, text="review before merge")
    learner.accept(item.id)
    assert learner.revoke(item.id).status == "revoked"
    assert learner.context_block("main") is None
    assert _sessions(learner, "review before merge", ["s4", "s5", "s6"]) == []
    with pytest.raises(PreferenceError):
        learner.revoke(item.id)


def test_decisions_require_the_right_status(learner):
    item = _pending(learner)
    with pytest.raises(PreferenceError, match="not accepted"):
        learner.revoke(item.id)
    learner.accept(item.id)
    with pytest.raises(PreferenceError, match="not pending"):
        learner.accept(item.id)
    with pytest.raises(PreferenceError, match="no preference"):
        learner.dismiss("deadbeef")


def test_clear_removes_every_trace(learner):
    item = _pending(learner)
    learner.accept(item.id)
    learner.clear()
    assert not learner.path.exists()
    assert learner.is_enabled() is False
    assert learner.items() == [] and learner.context_block("main") is None


def test_unreadable_state_reads_as_off(learner):
    learner.root.mkdir(parents=True)
    learner.path.write_text("{not json", encoding="utf-8")
    assert learner.is_enabled() is False
    assert _sessions(learner, "review before merge", ["s1", "s2", "s3"]) == []


def test_a_repeat_from_a_counted_conversation_does_not_rewrite(learner, monkeypatch):
    learner.enable()
    writes: list[Path] = []
    real = prefs_mod.atomic_write_text

    def counting(path: Path, text: str) -> None:
        writes.append(path)
        real(path, text)

    monkeypatch.setattr(prefs_mod, "atomic_write_text", counting)
    learner.observe(agent_id="main", session_id="s1", text="review before merge")
    assert len(writes) == 1
    for _ in range(3):
        learner.observe(agent_id="main", session_id="s1", text="review before merge")
    learner.enable()  # already on: nothing to change either
    assert len(writes) == 1
    learner.observe(agent_id="main", session_id="s2", text="review before merge")
    assert len(writes) == 2
