"""TurnRunner's learning-review hook: counts tool calls, builds the reviewer lazily."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine.runtime import TurnRunner
from agentos.gateway.config import LearningConfig


class _Runner:
    _learning_config = TurnRunner._learning_config
    _learning_reviewer = TurnRunner._learning_reviewer
    _note_turn_for_learning_review = TurnRunner._note_turn_for_learning_review

    def __init__(self, learning: Any) -> None:
        self._config = SimpleNamespace(learning=learning, memory=SimpleNamespace())
        self._learning_reviewer_instance = None
        self._skill_loader = None
        self._session_manager = None

    def _resolve_memory_source_dir(self, agent_id: str):  # pragma: no cover - not reached
        raise AssertionError


def _note(runner, segments):
    runner._note_turn_for_learning_review(
        agent_id="main",
        session_key="agent:main:main",
        input_mode="user",
        run_kind="",
        no_memory_capture=False,
        turn_segments=segments,
    )


def test_off_never_builds_a_reviewer():
    r = _Runner(LearningConfig(mode="off"))
    _note(r, [])
    assert r._learning_reviewer_instance is None


def test_missing_or_malformed_config_is_ignored():
    for learning in (None, object(), SimpleNamespace(mode="propose-ish")):
        r = _Runner(learning)
        _note(r, [])
        assert r._learning_reviewer_instance is None


@pytest.mark.parametrize("mode", ["propose", "auto"])
async def test_counts_tool_segments_and_fires_detached(mode, monkeypatch):
    r = _Runner(LearningConfig(mode=mode, review_interval_turns=100))
    reviewer = r._learning_reviewer()
    ran = []

    async def fake_review(**kw):
        ran.append(kw)

    monkeypatch.setattr(reviewer, "review", fake_review)
    segments = [{"name": "bash"}, {"tool": "read"}, {"text": "prose"}] * 5  # 10 tools
    _note(r, segments)
    assert ran == []
    _note(r, segments)  # 20 >= 15
    await reviewer.drain()
    assert ran == [{"agent_id": "main", "session_key": "agent:main:main"}]


def test_a_broken_reviewer_never_raises_into_the_turn(monkeypatch):
    r = _Runner(LearningConfig(mode="propose"))
    monkeypatch.setattr(r, "_learning_reviewer", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    _note(r, [])
