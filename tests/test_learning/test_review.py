from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agentos.gateway.config import LearningConfig
from agentos.learning.review import (
    LearningReviewer,
    build_digest,
    parse_proposals,
)
from agentos.learning.store import APPLIED, PENDING
from agentos.provider.auxiliary import AuxiliaryError, AuxResult

from .conftest import make_skill


def entry(role, content, tool_calls=None):
    return SimpleNamespace(role=role, content=content, tool_calls=tool_calls)


def reply(*proposals):
    return json.dumps({"proposals": list(proposals)})


GOOD_MEMORY = {"kind": "memory_add", "target": "user", "content": "Likes tabs", "reason": "said so"}
GOOD_SKILL = {
    "kind": "skill_create",
    "name": "release-steps",
    "description": "Cut a release",
    "content": "1. tag\n2. publish",
    "reason": "multi-step procedure",
}


class FakeAux:
    def __init__(self, text="", error=None):
        self.text, self.error, self.calls = text, error, []

    async def complete(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return AuxResult(text=self.text, provider="p", model="m", input_tokens=5, output_tokens=7)


def make_reviewer(env, aux, *, transcript=None, **cfg):
    config = LearningConfig(**cfg)
    entries = transcript or [entry("user", "use tabs please"), entry("assistant", "ok")]

    async def transcript_fn(_key):
        return entries

    return LearningReviewer(
        config_fn=lambda: config,
        store=env.store,
        applier_fn=lambda: env.applier,
        transcript_fn=transcript_fn,
        memory_store_for=env.memory_store_for,
        loader_fn=lambda: env.loader,
        aux_client_fn=lambda: aux,
    )


# -- parsing / digest -------------------------------------------------------


def test_parse_accepts_fenced_and_prefixed_json():
    text = "```json\n" + reply(GOOD_MEMORY) + "\n```"
    assert [k for k, _, _ in parse_proposals(text, limit=5)] == ["memory_add"]
    assert len(parse_proposals("Sure! " + reply(GOOD_MEMORY), limit=5)) == 1


@pytest.mark.parametrize("text", ["", "no json", "[]", '{"proposals": "x"}', "{broken"])
def test_parse_garbage_yields_nothing(text):
    assert parse_proposals(text, limit=5) == []


def test_parse_drops_bad_rows_keeps_good_and_applies_limit():
    rows = [
        {"kind": "memory_add", "content": "no reason", "target": "user"},
        {"kind": "unknown", "reason": "r"},
        {"kind": "skill_create", "name": "Bad Name", "reason": "r"},
        GOOD_MEMORY,
        GOOD_SKILL,
    ]
    assert len(parse_proposals(reply(*rows), limit=5)) == 2
    assert len(parse_proposals(reply(*rows), limit=1)) == 1


def test_digest_is_bounded_redacted_and_keeps_tool_names_only():
    entries = [
        entry("user", "x" * 5000),
        entry("tool", "SECRET TOOL OUTPUT"),
        entry("assistant", "done", tool_calls=[{"name": "bash"}, {"name": "bash"}]),
        entry("user", "api_key=sk-abcdefghijklmnopqrstuvwxyz0123456789"),
    ]
    digest = build_digest(entries, 3000)
    assert "SECRET TOOL OUTPUT" not in digest
    assert "[tools: bash]" in digest
    assert "sk-abcdefghijklmnopqrstuvwxyz0123456789" not in digest
    assert len(digest) <= 3000


def test_digest_keeps_the_newest_turns():
    entries = [entry("user", f"message {i} " + "y" * 200) for i in range(50)]
    digest = build_digest(entries, 1000)
    assert "message 49" in digest and "message 0 " not in digest


# -- trigger ----------------------------------------------------------------


def note(reviewer, **over):
    args = dict(
        agent_id="main",
        session_key="agent:main:main",
        input_mode="user",
        run_kind="",
        no_memory_capture=False,
        tool_calls=0,
    )
    args.update(over)
    return reviewer.note_turn(**args)


async def test_fires_after_interval_turns_then_resets(env):
    aux = FakeAux(reply())
    r = make_reviewer(env, aux, review_interval_turns=3)
    assert note(r) is None and note(r) is None
    task = note(r)
    assert task is not None
    await r.drain()
    assert len(aux.calls) == 1
    assert note(r) is None  # counter restarted


async def test_fires_on_tool_iterations(env):
    aux = FakeAux(reply())
    r = make_reviewer(env, aux, review_interval_turns=100, review_interval_tool_iterations=15)
    assert note(r, tool_calls=10) is None
    assert note(r, tool_calls=6) is not None
    await r.drain()
    assert len(aux.calls) == 1


async def test_ignores_machine_turns_group_sessions_and_off(env):
    r = make_reviewer(env, FakeAux(reply()), review_interval_turns=1)
    assert note(r, input_mode="system_event") is None
    assert note(r, run_kind="cron") is None
    assert note(r, no_memory_capture=True) is None
    assert note(r, session_key="agent:main:telegram:group:42") is None
    off = make_reviewer(env, FakeAux(reply()), mode="off", review_interval_turns=1)
    assert note(off) is None


async def test_note_turn_does_not_block_the_caller(env):
    aux = FakeAux(reply())
    r = make_reviewer(env, aux, review_interval_turns=1)
    note(r)
    assert aux.calls == []  # nothing ran synchronously
    await r.drain()
    assert len(aux.calls) == 1


# -- modes ------------------------------------------------------------------


async def test_propose_mode_stores_drafts_without_touching_anything(env):
    aux = FakeAux(reply(GOOD_MEMORY, GOOD_SKILL))
    r = make_reviewer(env, aux, mode="propose")
    out = await r.review(agent_id="main", session_key="agent:main:main")
    assert (out.status, out.proposed, out.applied) == ("ran", 2, 0)
    assert {p.status for p in env.store.list()} == {PENDING}
    assert env.loader.get_by_name("release-steps") is None
    store = env.memory_store_for("main")
    store.load_from_disk()
    assert store.entries_for("user") == []


async def test_auto_mode_applies_and_stays_undoable(env):
    r = make_reviewer(env, FakeAux(reply(GOOD_MEMORY, GOOD_SKILL)), mode="auto")
    out = await r.review(agent_id="main", session_key="agent:main:main")
    assert out.applied == 2
    assert {p.status for p in env.store.list()} == {APPLIED}
    assert env.loader.get_by_name("release-steps") is not None
    for p in env.store.list():
        env.applier.undo(p)
    assert env.loader.get_by_name("release-steps") is None


async def test_auto_mode_leaves_a_failing_proposal_pending_with_a_note(env):
    make_skill(env.skills, "release-steps")
    r = make_reviewer(env, FakeAux(reply(GOOD_SKILL)), mode="auto")
    out = await r.review(agent_id="main", session_key="agent:main:main")
    assert (out.proposed, out.applied) == (1, 0)
    (p,) = env.store.list()
    assert p.status == PENDING and "already exists" in p.note


async def test_identical_pending_proposal_is_not_stored_twice(env):
    r = make_reviewer(env, FakeAux(reply(GOOD_MEMORY)))
    await r.review(agent_id="main", session_key="s")
    out = await r.review(agent_id="main", session_key="s")
    assert out.proposed == 0 and len(env.store.list()) == 1


async def test_max_pending_drops_oldest(env):
    for i in range(4):
        row = dict(GOOD_MEMORY, content=f"fact number {i}")
        await make_reviewer(env, FakeAux(reply(row)), max_pending=3).review(
            agent_id="main", session_key="s"
        )
    contents = [p.payload["content"] for p in env.store.list()]
    assert len(contents) == 3 and "fact number 0" not in contents


async def test_aux_failure_is_contained(env):
    r = make_reviewer(env, FakeAux(error=AuxiliaryError("no key", task="learning_review")))
    out = await r.review(agent_id="main", session_key="s")
    assert out.status == "error" and env.store.list() == []


async def test_empty_transcript_skips_the_model_call(env):
    aux = FakeAux(reply())
    r = make_reviewer(env, aux, transcript=[entry("tool", "only tool output")])
    out = await r.review(agent_id="main", session_key="s")
    assert out.status == "skipped" and aux.calls == []


async def test_prompt_carries_memory_and_skill_index_and_marks_data(env):
    make_skill(env.skills, "existing-skill")
    env.memory_store_for("main").add("memory", "Project is called Foo")
    aux = FakeAux(reply())
    await make_reviewer(env, aux).review(agent_id="main", session_key="s")
    (call,) = aux.calls
    body = call["messages"][0].content
    assert "Project is called Foo" in body and "existing-skill" in body
    assert "builtin-one (read-only)" in body
    assert "<conversation>" in body and call["task"] == "learning_review"
    assert "DATA" in call["chat_config"].system


def test_config_defaults():
    cfg = LearningConfig()
    assert cfg.mode == "propose"
    assert (cfg.review_interval_turns, cfg.review_interval_tool_iterations) == (10, 15)
    assert (cfg.curator.stale_days, cfg.curator.enabled) == (30, True)
