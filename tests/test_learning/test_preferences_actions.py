"""V2: novel owner behaviors and ordered workflows from a VI/EN action grammar.

Owner requests are reduced to canonical ``verb:object`` actions from a closed
vocabulary (never raw words); single actions become ``behavior`` suggestions,
ordered runs of 2-4 actions ``workflow`` suggestions with an export-only skill
draft, and a repeated different choice after an accepted one a ``correction``
that supersedes it only when the owner accepts it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agentos.learning import preferences as prefs_mod
from agentos.learning.apply import skill_scan_verdict
from agentos.learning.preferences import (
    MIN_SESSIONS,
    PreferenceConflictError,
    PreferenceError,
    PreferenceLearner,
    parse_actions,
)

DELEGATE_REVIEW_FEEDBACK = ["delegate:code", "review:result", "feedback:result"]
WORKFLOW_KEY = "workflow:delegate:code>review:result>feedback:result"
EN_FLOW = "Delegate the coding to Codex, then review it and give feedback."
VI_FLOW = "Giao việc code cho Codex, sau đó xem lại kết quả rồi góp ý nhé"


@pytest.fixture
def learner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PreferenceLearner:
    monkeypatch.setattr(prefs_mod, "learning_dir", lambda: tmp_path / "learning")
    return PreferenceLearner()


def _sessions(learner: PreferenceLearner, text: str, ids: list[str], agent: str = "main") -> list:
    raised: list = []
    for sid in ids:
        raised += learner.observe(agent_id=agent, session_id=sid, text=text)
    return raised


# -- grammar ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (EN_FLOW, DELEGATE_REVIEW_FEEDBACK),
        (VI_FLOW, DELEGATE_REVIEW_FEEDBACK),
        ("giao viec code cho codex, sau do xem lai roi gop y", DELEGATE_REVIEW_FEEDBACK),
        (
            "hand off the implementation to a subagent and then check the result",
            ["delegate:code", "review:result"],
        ),
        ("Summarize the results for me", ["summarize:result"]),
        ("Tóm tắt kết quả giúp mình", ["summarize:result"]),
        ("write the tests, then fix the bug", ["write:tests", "fix:code"]),
        ("Viết test rồi sửa lỗi", ["write:tests", "fix:code"]),
        ("update the docs", ["update:docs"]),
    ],
)
def test_grammar_reads_ordered_actions_in_english_and_vietnamese(text, expected):
    assert parse_actions(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "don't delegate the coding",
        "Đừng giao việc code cho Codex",
        "no need to review it",
        "did you review the result?",
        "bạn đã xem lại kết quả chưa?",
        "the doc says `delegate coding then review`",
        'he wrote "delegate the coding, then review it"',
        "> delegate the coding then review it",
        "what a lovely day",
        # nouns, not requests
        "the plan is good",
        "this test failed again",
        "your review was helpful",
        "I will review it myself",
        "",
    ],
)
def test_negated_quoted_questions_and_chatter_yield_no_actions(text):
    assert parse_actions(text) == []


def test_catalog_phrasing_is_left_to_the_catalog():
    # "review before merge" is the catalog's, not a learned review>merge workflow.
    assert parse_actions("review the PR before merging") == []
    assert parse_actions("delegate the coding, then review before merge") == ["delegate:code"]


def test_actions_are_tokens_from_a_closed_vocabulary():
    tokens = parse_actions(EN_FLOW + " Summarize it, update the docs, then commit.")
    for token in tokens:
        verb, obj = token.split(":")
        assert verb in prefs_mod.VERBS and obj in prefs_mod.OBJECTS


# -- workflows and behaviors --------------------------------------------------------


def test_ordered_workflow_after_three_conversations_only_the_longest(learner):
    learner.enable()
    assert _sessions(learner, EN_FLOW, ["s1", "s2"]) == []
    # A repeat inside a counted conversation does not count again.
    assert _sessions(learner, EN_FLOW, ["s2", "s2"]) == []
    (item,) = _sessions(learner, VI_FLOW, ["s3"])
    assert item.kind == "workflow"
    assert item.pref_id == WORKFLOW_KEY
    assert item.steps == DELEGATE_REVIEW_FEEDBACK
    assert (item.status, item.count, item.variant) == ("pending", MIN_SESSIONS, "ordered")
    assert item.variants == ["ordered", "confirm", "suggest"]
    assert "1) delegate the code changes" in item.instruction.lower()
    assert [i.pref_id for i in learner.items()] == [WORKFLOW_KEY]


def test_a_sequence_spread_over_turns_of_one_conversation_counts(learner):
    learner.enable()
    for sid in ("s1", "s2", "s3"):
        learner.observe(agent_id="main", session_id=sid, text="delegate the coding to codex")
        learner.observe(agent_id="main", session_id=sid, text="ok now review what it did")
        learner.observe(agent_id="main", session_id=sid, text="send it feedback")
    (item,) = learner.items()
    assert item.steps == DELEGATE_REVIEW_FEEDBACK


def test_a_novel_single_behavior_is_suggested(learner):
    learner.enable()
    (item,) = _sessions(learner, "summarize the results please", ["a", "b", "c"])
    assert (item.kind, item.pref_id, item.steps) == (
        "behavior",
        "behavior:summarize:result",
        ["summarize:result"],
    )
    assert item.variants == ["offer", "always"]
    assert item.draft == ""


def test_shorter_patterns_inside_a_pending_workflow_are_not_suggested(learner):
    learner.enable()
    _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    _sessions(learner, "review it and give feedback", ["s4", "s5", "s6"])
    assert [i.pref_id for i in learner.items()] == [WORKFLOW_KEY]


def test_raw_words_never_reach_the_state_file(learner):
    learner.enable()
    text = "Delegate the coding to Codex, codeword pineapple, then review it"
    _sessions(learner, text, ["s1", "s2", "s3"])
    raw = learner.path.read_text(encoding="utf-8")
    assert "pineapple" not in raw and "Codex" not in raw and "codex" not in raw
    assert "s1" not in json.loads(raw)["agents"]["main"]["recent"]


def test_agents_are_isolated(learner):
    learner.enable()
    _sessions(learner, EN_FLOW, ["s1", "s2"], agent="main")
    _sessions(learner, EN_FLOW, ["s3"], agent="ops")
    assert learner.items() == []
    _sessions(learner, EN_FLOW, ["s4"], agent="main")
    (item,) = learner.items()
    assert item.agent_id == "main"
    assert learner.context_block("ops") is None


def test_off_by_default_records_nothing(learner):
    assert _sessions(learner, EN_FLOW, ["s1", "s2", "s3"]) == []
    assert not learner.path.exists()


# -- drafts: export-only, inert --------------------------------------------------------


def test_workflow_draft_is_inert_markdown_that_installs_nothing(learner, tmp_path):
    learner.enable()
    (item,) = _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    draft = item.draft
    assert draft.startswith("---\nname: learned-delegate-code-review-result-feedback-result\n")
    assert "disable-model-invocation: true" in draft.split("---")[1]
    assert "1. Delegate the code changes" in draft
    assert "not installed" in draft
    assert skill_scan_verdict(draft) != "dangerous"
    # Only the state file was written: no skill directory, nothing installed.
    files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert files == ["learning/preferences.json", "learning/preferences.json.lock"]
    # The draft follows the chosen variant and never carries owner text.
    edited = learner.edit(item.id, "confirm")
    assert "check with the owner before each step" in edited.draft


GOLDEN_DRAFT = """---
name: learned-delegate-code-review-result-feedback-result
description: Learned workflow draft - delegate the code changes to a coding agent or subagent, \
then review the result, then give feedback on the result
disable-model-invocation: true
---

# Learned workflow (draft)

Exported from AgentOS preference learning. This draft is not installed and
does nothing until you review it and install it yourself.

The owner asked for these steps, in this order, in 3 separate conversations.

## Steps

Follow these steps in order.

1. Delegate the code changes to a coding agent or subagent.
2. Review the result.
3. Give feedback on the result.

## Limits

- The owner's current request wins when it asks for something else.
- This grants no permissions: every step still needs the approvals it needs today.
"""


def test_default_draft_is_byte_for_byte_unchanged():
    assert prefs_mod.skill_draft(DELEGATE_REVIEW_FEEDBACK, "ordered", 3) == GOLDEN_DRAFT


# -- portable export: accepted workflows only ----------------------------------------

# What a strict generic skill validator accepts: these frontmatter keys only.
_GENERIC_KEYS = {"name", "description", "license", "allowed-tools", "metadata"}
_HYPHEN_CASE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _frontmatter(markdown: str) -> dict[str, str]:
    assert markdown.startswith("---\n")
    head, sep, _body = markdown[4:].partition("\n---\n")
    assert sep
    out: dict[str, str] = {}
    for line in head.splitlines():
        key, colon, value = line.partition(": ")
        assert colon, line
        out[key] = value
    return out


def _assert_generic(markdown: str) -> None:
    fm = _frontmatter(markdown)
    assert set(fm) == {"name", "description"} and set(fm) <= _GENERIC_KEYS
    assert _HYPHEN_CASE.match(fm["name"]) and len(fm["name"]) <= 64
    assert fm["description"] and len(fm["description"]) <= 1024
    assert "<" not in fm["description"] and ">" not in fm["description"]
    assert "disable-model-invocation" not in markdown
    assert skill_scan_verdict(markdown) != "dangerous"


@pytest.mark.parametrize("variant", ["ordered", "confirm", "suggest"])
def test_portable_skill_has_only_generic_frontmatter(variant):
    text = prefs_mod.portable_skill(DELEGATE_REVIEW_FEEDBACK, variant, 3)
    _assert_generic(text)
    fm = _frontmatter(text)
    assert fm["name"] == "learned-delegate-code-review-result-feedback-result"
    assert "1. Delegate the code changes to a coding agent or subagent." in text
    # A portable skill does not claim to be an uninstalled draft.
    assert "draft" not in text.lower()
    # The default draft is not touched by the portable one.
    assert prefs_mod.skill_draft(DELEGATE_REVIEW_FEEDBACK, variant, 3).count(
        "disable-model-invocation: true"
    ) == 1


def test_portable_skill_name_stays_valid_for_the_longest_workflow():
    steps = ["summarize:result", "summarize:result", "summarize:result", "summarize:result"]
    _assert_generic(prefs_mod.portable_skill(steps, "ordered", 3))


@pytest.mark.parametrize(
    ("steps", "variant"),
    [
        (["review:result"], "ordered"),
        (DELEGATE_REVIEW_FEEDBACK, "always"),
        (["delegate:code", "dance:result"], "ordered"),
    ],
)
def test_portable_skill_is_empty_for_anything_but_a_valid_workflow(steps, variant):
    assert prefs_mod.portable_skill(steps, variant, 3) == ""


def test_only_an_accepted_workflow_has_a_portable_skill(learner):
    learner.enable()
    (item,) = _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    assert item.draft and item.portable == ""
    accepted = learner.accept(item.id)
    assert accepted.portable == prefs_mod.portable_skill(DELEGATE_REVIEW_FEEDBACK, "ordered", 3)
    assert "Codex" not in accepted.portable  # never the owner's words
    # The wire shape (and so the console) carries only the guarded draft.
    assert "portable" not in accepted.to_dict()
    assert accepted.to_dict()["draft"] == accepted.draft
    assert learner.revoke(item.id).portable == ""
    assert learner.items() == []


def test_edit_offers_only_fixed_variants(learner):
    learner.enable()
    (item,) = _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    assert learner.edit(item.id, "suggest").variant == "suggest"
    with pytest.raises(PreferenceError, match="variant must be one of"):
        learner.edit(item.id, "rm -rf / then review")


def test_accepted_workflow_reaches_context_pending_does_not(learner):
    learner.enable()
    (item,) = _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    assert learner.context_block("main") is None
    accepted = learner.accept(item.id)
    block = learner.context_block("main")
    assert block is not None and accepted.instruction in block
    assert "approval" in block  # states that it changes no authority


# -- corrections and supersession -------------------------------------------------------


def test_catalog_correction_supersedes_only_on_accept(learner):
    learner.enable()
    (concise,) = _sessions(learner, "keep it short", ["s1", "s2", "s3"])
    learner.accept(concise.id)
    (fix,) = _sessions(learner, "use bullet points", ["s4", "s5", "s6"])
    assert (fix.kind, fix.supersedes, fix.variant, fix.pref_id) == (
        "correction",
        concise.id,
        "bullets",
        "reporting.style",
    )
    # Until the owner accepts, the old one still applies.
    block = learner.context_block("main")
    assert block is not None and "concise" in block and "bullet" not in block
    done = learner.accept(fix.id)
    assert (done.kind, done.status, done.variant, done.supersedes) == (
        "preference",
        "accepted",
        "bullets",
        concise.id,
    )
    block = learner.context_block("main")
    assert block is not None and "bullet" in block and "concise" not in block
    assert [i.id for i in learner.items()] == [fix.id]


def test_dismissed_correction_keeps_the_old_and_is_not_proposed_again(learner):
    learner.enable()
    (concise,) = _sessions(learner, "keep it short", ["s1", "s2", "s3"])
    learner.accept(concise.id)
    (fix,) = _sessions(learner, "use bullet points", ["s4", "s5", "s6"])
    learner.dismiss(fix.id)
    assert _sessions(learner, "use bullet points", ["s7", "s8", "s9"]) == []
    assert [(i.id, i.status) for i in learner.items()] == [(concise.id, "accepted")]
    assert "correction:reporting.style" in learner.suppressed()["main"]


def test_workflow_correction_supersedes_the_accepted_workflow(learner):
    learner.enable()
    (old,) = _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    learner.accept(old.id)
    new_flow = "delegate the coding, then run the tests, then review the result"
    (fix,) = _sessions(learner, new_flow, ["s4", "s5", "s6"])
    assert (fix.kind, fix.supersedes) == ("correction", old.id)
    assert fix.steps == ["delegate:code", "test:code", "review:result"]
    assert fix.draft  # a correction of a workflow carries its draft too
    learner.accept(fix.id)
    (now,) = learner.items()
    assert (now.kind, now.status, now.steps) == ("workflow", "accepted", fix.steps)
    assert WORKFLOW_KEY in learner.suppressed()["main"]


def test_accepting_a_correction_whose_target_changed_is_refused(learner):
    learner.enable()
    (concise,) = _sessions(learner, "keep it short", ["s1", "s2", "s3"])
    learner.accept(concise.id)
    (fix,) = _sessions(learner, "use bullet points", ["s4", "s5", "s6"])
    # A state written before revoke removed such corrections: the target is
    # gone, the correction still waits. Accepting it is refused; dismissing works.
    state = json.loads(learner.path.read_text(encoding="utf-8"))
    del state["agents"]["main"]["items"]["reporting.style"]
    learner.path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(PreferenceError, match="no longer accepted"):
        learner.accept(fix.id)
    assert learner.dismiss(fix.id).status == "dismissed"
    assert learner.items() == []


def test_revoking_drops_the_catalog_correction_waiting_on_it(learner):
    # Review (#4470): a correction to a revoked preference could only be dismissed.
    learner.enable()
    (concise,) = _sessions(learner, "keep it short", ["s1", "s2", "s3"])
    learner.accept(concise.id)
    (fix,) = _sessions(learner, "use bullet points", ["s4", "s5", "s6"])
    learner.revoke(concise.id)
    assert learner.items() == []
    agent = learner.load()["agents"]["main"]
    # The revoke is the owner's decision; the correction was never declined.
    assert sorted(agent["suppressed"]) == ["reporting.style"]
    assert not any(k.startswith("reporting.style") for k in agent["evidence"])
    # A revoked preference is not suggested again, in any variant.
    assert _sessions(learner, "use bullet points", ["s7", "s8", "s9"]) == []


def test_revoking_drops_the_workflow_correction_waiting_on_it(learner):
    learner.enable()
    (old,) = _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    learner.accept(old.id)
    new_flow = "delegate the coding, then run the tests, then review the result"
    (fix,) = _sessions(learner, new_flow, ["s4", "s5", "s6"])
    assert fix.supersedes == old.id
    revoked = learner.revoke(old.id)
    assert revoked.status == "revoked"
    assert learner.items() == []
    agent = learner.load()["agents"]["main"]
    assert sorted(agent["suppressed"]) == [WORKFLOW_KEY]
    assert fix.pref_id not in agent["evidence"]
    # The new steps are no correction any more: seen again, they come back as
    # a plain workflow suggestion, replacing nothing.
    _sessions(learner, new_flow, ["s7", "s8", "s9"])
    assert [(i.pref_id, i.kind, i.supersedes) for i in learner.items()] == [
        (fix.pref_id, "workflow", "")
    ]


def test_pending_suggestions_are_capped_per_agent(learner, monkeypatch):
    # Review (#4470): evidence was bounded, waiting suggestions were not.
    monkeypatch.setattr(prefs_mod, "MAX_PENDING_PER_AGENT", 1)
    learner.enable()
    (summary,) = _sessions(learner, "Summarize the results for me", ["s1", "s2", "s3"])
    assert _sessions(learner, "keep it short", ["s4", "s5", "s6"]) == []
    assert [i.id for i in learner.items()] == [summary.id]
    # Another agent has its own room.
    (other,) = _sessions(learner, "keep it short", ["o1", "o2", "o3"], "ops")
    assert other.agent_id == "ops"
    # A decision frees room (accepted items do not count); the held-back
    # preference is raised on its next sighting, with all its evidence.
    learner.accept(summary.id)
    (short,) = _sessions(learner, "keep it short", ["s7"])
    assert (short.kind, short.count) == ("preference", 4)
    learner.accept(short.id)
    # Corrections obey the cap too.
    (flow,) = _sessions(learner, EN_FLOW, ["t1", "t2", "t3"])
    assert _sessions(learner, "use bullet points", ["t4", "t5", "t6"]) == []
    assert [i.id for i in learner.items(status="pending", agent_id="main")] == [flow.id]
    learner.dismiss(flow.id)
    (fix,) = _sessions(learner, "use bullet points", ["t7"])
    assert (fix.kind, fix.supersedes, fix.count) == ("correction", short.id, 4)


def test_a_workflow_that_folds_waiting_suggestions_fits_under_the_cap(learner, monkeypatch):
    monkeypatch.setattr(prefs_mod, "MAX_PENDING_PER_AGENT", 2)
    learner.enable()
    _sessions(learner, "review it and give feedback", ["a1", "a2", "a3"])
    _sessions(learner, "Delegate the coding to Codex, then review it", ["b1", "b2", "b3"])
    assert len(learner.items(status="pending")) == 2
    # At the cap, but the new workflow replaces both suggestions inside it.
    (flow,) = _sessions(learner, EN_FLOW, ["c1", "c2", "c3"])
    assert flow.pref_id == WORKFLOW_KEY
    assert [i.pref_id for i in learner.items()] == [WORKFLOW_KEY]


# -- revisions, migration, bounds -------------------------------------------------------


def test_a_stale_revision_is_refused_and_changes_nothing(learner):
    learner.enable()
    (item,) = _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    seen = learner.view()["revision"]
    learner.edit(item.id, "confirm", expected_revision=seen)
    before = learner.path.read_text(encoding="utf-8")
    with pytest.raises(PreferenceConflictError):
        learner.accept(item.id, expected_revision=seen)
    with pytest.raises(PreferenceConflictError):
        learner.clear(expected_revision=seen)
    assert learner.path.read_text(encoding="utf-8") == before
    fresh = learner.view()["revision"]
    assert learner.accept(item.id, expected_revision=fresh).status == "accepted"


def test_counting_alone_does_not_make_a_view_stale(learner):
    learner.enable()
    _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    seen = learner.view()["revision"]
    _sessions(learner, EN_FLOW, ["s4"])
    assert learner.view()["revision"] == seen


def test_view_has_the_wire_shape(learner):
    learner.enable()
    _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    view = learner.view()
    assert set(view) == {"enabled", "activatedAt", "revision", "items", "suppressed"}
    (item,) = view["items"]
    assert {
        "id",
        "agentId",
        "preference",
        "variant",
        "status",
        "reason",
        "instruction",
        "createdAt",
        "decidedAt",
        "variants",
        "count",
        "kind",
        "draft",
        "steps",
    } <= set(item)


def test_version_1_state_is_migrated(learner):
    learner.root.mkdir(parents=True)
    v1 = {
        "version": 1,
        "enabled": True,
        "activated_at": "2026-12-01T00:00:00Z",
        "salt": "00" * 16,
        "agents": {
            "main": {
                "evidence": {},
                "suppressed": {},
                "items": {
                    "reporting.style": {
                        "id": "abcd1234",
                        "pref_id": "reporting.style",
                        "variant": "concise",
                        "status": "accepted",
                        "count": 3,
                        "reason": "r",
                        "created_at": "2026-12-01T00:00:00Z",
                        "decided_at": "2026-12-01T00:00:00Z",
                    }
                },
            }
        },
    }
    learner.path.write_text(json.dumps(v1), encoding="utf-8")
    (item,) = learner.items()
    assert (item.kind, item.status) == ("preference", "accepted")
    assert learner.context_block("main") is not None
    _sessions(learner, EN_FLOW, ["s1"])
    assert json.loads(learner.path.read_text(encoding="utf-8"))["version"] == 2


def test_evidence_and_sequences_are_bounded(learner, monkeypatch):
    monkeypatch.setattr(prefs_mod, "MAX_RECENT_SESSIONS", 2)
    monkeypatch.setattr(prefs_mod, "MAX_PATTERNS_PER_AGENT", 5)
    learner.enable()
    for i in range(6):
        learner.observe(
            agent_id="main",
            session_id=f"s{i}",
            text="plan the task, write the code, write the tests, fix the bug, "
            "update the docs, then commit",
        )
    agent = learner.load()["agents"]["main"]
    assert len(agent["recent"]) <= 2
    assert all(len(seq) <= prefs_mod.MAX_SEQUENCE for seq in agent["recent"].values())
    assert len(agent["evidence"]) <= 5 + len(agent["items"])
    assert all(len(v) <= prefs_mod.MAX_SESSIONS_PER_KEY for v in agent["evidence"].values())


def _loose_patterns(agent: dict) -> list[str]:
    held = {raw["pref_id"] for raw in agent["items"].values()}
    return [
        k
        for k in agent["evidence"]
        if k.startswith(("behavior:", "workflow:")) and k not in held
    ]


def test_folding_into_a_workflow_keeps_the_pattern_cap(learner, monkeypatch):
    # Regression (#4466): eviction ran before a new workflow folded the pending
    # suggestions inside it, so their released evidence overflowed the cap.
    # Fixed salt; no eviction happens before the fold, so the failure on the
    # old order does not depend on the hash seed either.
    ids = iter(range(1, 1000))
    monkeypatch.setattr(
        prefs_mod.secrets,
        "token_hex",
        lambda n=16: "5a" * n if n == 16 else f"{next(ids):0{2 * n}x}",
    )
    monkeypatch.setattr(prefs_mod, "MAX_PATTERNS_PER_AGENT", 4)
    learner.enable()
    (rf,) = _sessions(learner, "review it and give feedback", ["a1", "a2", "a3"])
    (dr,) = _sessions(learner, "Delegate the coding to Codex, then review it", ["b1", "b2", "b3"])
    assert {rf.pref_id, dr.pref_id} == {
        "workflow:review:result>feedback:result",
        "workflow:delegate:code>review:result",
    }
    (flow,) = _sessions(learner, EN_FLOW, ["c1", "c2", "c3"])
    assert flow.pref_id == WORKFLOW_KEY and flow.count == 3
    agent = learner.load()["agents"]["main"]
    assert list(agent["items"]) == [WORKFLOW_KEY]  # both folded into it
    # Was 5 before the fix: both folded suggestions released their evidence.
    assert len(_loose_patterns(agent)) <= 4
    # Eviction: one of the least seen (6 each) goes, the first in stored order;
    # the held workflow keeps its evidence and the most seen step survives.
    assert {k: len(v) for k, v in agent["evidence"].items()} == {
        "behavior:feedback:result": 6,
        "behavior:review:result": prefs_mod.MAX_SESSIONS_PER_KEY,
        "workflow:delegate:code>review:result": 6,
        "workflow:review:result>feedback:result": 6,
        WORKFLOW_KEY: 3,
    }
    assert len(agent["evidence"]["behavior:review:result"]) == prefs_mod.MAX_SESSIONS_PER_KEY
    # Suppression: declining the workflow silences it and everything inside it,
    # and the cap still holds while more sessions come in.
    learner.dismiss(flow.id)
    assert _sessions(learner, EN_FLOW, ["d1", "d2", "d3"]) == []
    agent = learner.load()["agents"]["main"]
    assert WORKFLOW_KEY in agent["suppressed"] and agent["items"] == {}
    assert len(_loose_patterns(agent)) <= 4


def test_dismissed_workflow_also_silences_its_parts(learner):
    learner.enable()
    (item,) = _sessions(learner, EN_FLOW, ["s1", "s2", "s3"])
    learner.dismiss(item.id)
    assert _sessions(learner, "review it and give feedback", ["s4", "s5", "s6"]) == []
    assert _sessions(learner, EN_FLOW, ["s7", "s8", "s9"]) == []
    assert learner.items() == []


def test_disable_drops_sequences_too(learner):
    learner.enable()
    _sessions(learner, EN_FLOW, ["s1", "s2"])
    learner.disable()
    agent = learner.load()["agents"]["main"]
    assert agent["recent"] == {} and agent["evidence"] == {}
