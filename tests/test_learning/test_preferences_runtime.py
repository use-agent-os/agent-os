"""TurnRunner wiring of owner preferences: who counts, and who sees accepted ones."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine.runtime import TurnRunner
from agentos.engine.turn_runner.input_stage import InputStage, InputStageInput
from agentos.gateway.config import LearningConfig, MemoryConfig
from agentos.learning import preferences as prefs_mod
from agentos.learning.preferences import CONTEXT_SECTION, PreferenceLearner
from agentos.learning.store import LearningStore
from agentos.tools.types import CallerKind, OperatorOrigin, ToolContext, TurnInputWatch

TEXT = "Please review the PR before merging"


class _Sessions:
    def __init__(self) -> None:
        self.ids: dict[str, str] = {}

    async def get_session(self, key: str) -> Any:
        sid = self.ids.get(key)
        return SimpleNamespace(session_id=sid) if sid else None


class _Runner:
    """The TurnRunner methods under test, on a minimal object."""

    _PREFERENCE_EXCLUDED_PROVENANCE = TurnRunner._PREFERENCE_EXCLUDED_PROVENANCE
    _preference_learner = TurnRunner._preference_learner
    _note_turn_for_preferences = TurnRunner._note_turn_for_preferences
    _owner_preference_context = TurnRunner._owner_preference_context
    _input_provenance_kind = staticmethod(TurnRunner._input_provenance_kind)
    _extra_context_for_tool_context = staticmethod(TurnRunner._extra_context_for_tool_context)
    _merge_extra_prompt_context = staticmethod(TurnRunner._merge_extra_prompt_context)
    extra_context_for = TurnRunner.extra_context_for
    merge = TurnRunner.merge
    capture_turn = TurnRunner.capture_turn

    def __init__(self) -> None:
        self._config = SimpleNamespace(
            memory=MemoryConfig(), learning=LearningConfig(mode="auto")
        )
        self._session_manager = _Sessions()
        self.memory_captures: list[dict[str, Any]] = []

    async def _capture_turn_memory(self, **kwargs: Any) -> None:
        self.memory_captures.append(kwargs)


@pytest.fixture
def learner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PreferenceLearner:
    monkeypatch.setattr(prefs_mod, "learning_dir", lambda: tmp_path / "learning")
    monkeypatch.setattr("agentos.learning.store.learning_dir", lambda: tmp_path / "learning")
    return PreferenceLearner()


@pytest.fixture
def no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("preference learning must not call a model")

    monkeypatch.setattr("agentos.provider.auxiliary.get_auxiliary_client", boom)
    monkeypatch.setattr("agentos.permission_judge.get_auxiliary_client", boom)


def owner_ctx(session_key: str = "agent:main:main", **overrides: Any) -> ToolContext:
    fields: dict[str, Any] = {
        "caller_kind": CallerKind.CLI,
        "agent_id": "main",
        "session_key": session_key,
        "operator_origin": OperatorOrigin(surface="cli", via="operator_secret"),
        "owner_request": TEXT,
    }
    fields.update(overrides)
    return ToolContext(**fields)


async def _turn(
    runner: _Runner,
    session_id: str,
    *,
    ctx: ToolContext | None = None,
    session_key: str = "agent:main:main",
    **overrides: Any,
) -> None:
    runner._session_manager.ids[session_key] = session_id
    kwargs: dict[str, Any] = {
        "agent_id": "main",
        "session_key": session_key,
        "runtime_message": TEXT,
        "final_text": "Sure, I will review the PR before merging.",
        "input_mode": "user",
        "tool_context": ctx if ctx is not None else owner_ctx(session_key),
        "input_provenance": None,
        "run_kind": "default",
        "no_memory_capture": False,
    }
    kwargs.update(overrides)
    await runner.capture_turn(**kwargs)


async def _three_sessions(runner: _Runner, **overrides: Any) -> None:
    for sid in ("sess-1", "sess-2", "sess-3"):
        await _turn(runner, sid, **overrides)


async def test_owner_turns_in_three_sessions_raise_a_suggestion(learner, no_model):
    learner.enable()
    runner = _Runner()
    await _three_sessions(runner)
    (item,) = learner.items()
    assert (item.pref_id, item.count, item.status) == ("workflow.review_before_merge", 3, "pending")
    # Memory capture still runs after the preference hook.
    assert len(runner.memory_captures) == 3


async def test_observe_runs_off_the_event_loop_thread(learner, no_model, monkeypatch):
    # observe() takes a blocking file lock and fsyncs; it must not run on the loop.
    learner.enable()
    loop_thread = threading.current_thread()
    seen: list[threading.Thread] = []
    real = PreferenceLearner.observe

    def recording(self: PreferenceLearner, **kwargs: Any) -> Any:
        seen.append(threading.current_thread())
        return real(self, **kwargs)

    monkeypatch.setattr(PreferenceLearner, "observe", recording)
    runner = _Runner()
    await _three_sessions(runner)
    assert len(seen) == 3
    assert all(t is not loop_thread for t in seen)
    assert [i.count for i in learner.items()] == [3]


async def test_off_counts_nothing(learner, tmp_path, no_model):
    runner = _Runner()
    await _three_sessions(runner)
    assert not (tmp_path / "learning").exists()


def _non_owner(kind: str) -> dict[str, Any]:
    session_key = "agent:main:main"
    contexts: dict[str, dict[str, Any]] = {
        "no tool context": {"tool_context": None},
        "no operator origin (api, webhook, loopback browser)": {
            "tool_context": owner_ctx(operator_origin=None)
        },
        "no owner text (queued, wake, cron, goal, merged)": {
            "tool_context": owner_ctx(owner_request=None)
        },
        "superseded by a later message": {
            "tool_context": owner_ctx(owner_request_watch=_superseded())
        },
        "subagent caller": {"tool_context": owner_ctx(caller_kind=CallerKind.SUBAGENT)},
        "agent caller": {"tool_context": owner_ctx(caller_kind=CallerKind.AGENT)},
        "non-owner channel DM": {
            "tool_context": owner_ctx(
                caller_kind=CallerKind.CHANNEL,
                operator_origin=None,
                sender_id="stranger",
            ),
            "session_key": "agent:main:telegram:direct:stranger",
        },
        "system event": {"input_mode": "system_event"},
        "no_memory_capture": {"no_memory_capture": True},
        "memory nudge run": {"run_kind": "memory_nudge"},
        "cron run": {"run_kind": "cron"},
        "subagent run": {"run_kind": "subagent"},
        "inter_session provenance": {"input_provenance": {"kind": "inter_session"}},
        "external_user provenance": {"input_provenance": {"kind": "external_user"}},
        "internal_system provenance": {"input_provenance": {"kind": "internal_system"}},
        "runtime_send provenance": {"input_provenance": {"kind": "runtime_send"}},
        "group session": {"session_key": "agent:main:slack:group:c1"},
        "cron session": {"session_key": "cron:nightly:run:1"},
        "subagent session": {"session_key": "agent:main:subagent:abc"},
    }
    overrides = contexts[kind]
    key = overrides.get("session_key", session_key)
    if "tool_context" not in overrides:
        overrides = {**overrides, "tool_context": owner_ctx(key)}
    return overrides


def _superseded() -> TurnInputWatch:
    watch = TurnInputWatch()
    watch.superseded = True
    return watch


@pytest.mark.parametrize(
    "kind",
    [
        "no tool context",
        "no operator origin (api, webhook, loopback browser)",
        "no owner text (queued, wake, cron, goal, merged)",
        "superseded by a later message",
        "subagent caller",
        "agent caller",
        "non-owner channel DM",
        "system event",
        "no_memory_capture",
        "memory nudge run",
        "cron run",
        "subagent run",
        "inter_session provenance",
        "external_user provenance",
        "internal_system provenance",
        "runtime_send provenance",
        "group session",
        "cron session",
        "subagent session",
    ],
)
async def test_synthetic_and_untrusted_turns_never_count(learner, no_model, kind):
    learner.enable()
    await _three_sessions(_Runner(), **_non_owner(kind))
    assert learner.items() == []
    assert learner.load()["agents"] == {}


async def test_assistant_and_runtime_text_are_never_read(learner, no_model):
    """Only the owner's own typed text counts, not the reply or the stamped message."""
    learner.enable()
    runner = _Runner()
    for sid in ("a", "b", "c"):
        await _turn(
            runner,
            sid,
            ctx=owner_ctx(owner_request="what is the status?"),
            runtime_message="[stamp] review before merge",
            final_text="I will review before merge.",
        )
    assert learner.load()["agents"] == {}


async def test_a_session_without_an_id_does_not_count(learner, no_model):
    learner.enable()
    runner = _Runner()
    for _ in range(3):
        await runner.capture_turn(
            agent_id="main",
            session_key="agent:main:unknown",
            runtime_message=TEXT,
            final_text="",
            input_mode="user",
            tool_context=owner_ctx("agent:main:unknown"),
            input_provenance=None,
            run_kind="default",
            no_memory_capture=False,
        )
    assert learner.items() == []


async def test_auto_learning_mode_never_applies_a_preference(learner, no_model):
    learner.enable()
    await _three_sessions(_Runner())
    assert [i.status for i in learner.items()] == ["pending"]
    assert LearningStore().list() == []
    assert _Runner()._owner_preference_context(owner_ctx()) == {}


async def test_a_broken_learner_never_fails_the_turn(learner, monkeypatch):
    runner = _Runner()

    def boom() -> Any:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(runner, "_preference_learner", boom)
    await _turn(runner, "s1")
    assert len(runner.memory_captures) == 1
    assert runner.extra_context_for(owner_ctx()) == {}


# -- applying accepted preferences ----------------------------------------------


@pytest.fixture
def accepted(learner) -> Any:
    learner.enable()
    for sid in ("s1", "s2", "s3"):
        learner.observe(agent_id="main", session_id=sid, text="keep it short")
    (item,) = learner.items()
    return learner.accept(item.id)


def test_owner_private_turn_gets_the_catalog_sentence(accepted):
    extra = _Runner().extra_context_for(owner_ctx())
    assert list(extra) == [CONTEXT_SECTION]
    assert accepted.instruction in extra[CONTEXT_SECTION]


def test_owner_dm_gets_it_too(accepted):
    ctx = owner_ctx(
        "agent:main:telegram:direct:42",
        caller_kind=CallerKind.CHANNEL,
        owner_dm=True,
        sender_id="42",
        operator_origin=OperatorOrigin(surface="channel_dm", sender_id="42", verified_sender=True),
    )
    assert CONTEXT_SECTION in _Runner().extra_context_for(ctx)


@pytest.mark.parametrize(
    "ctx",
    [
        None,
        owner_ctx(operator_origin=None),
        owner_ctx(caller_kind=CallerKind.SUBAGENT),
        owner_ctx("agent:main:slack:group:c1"),
        owner_ctx("cron:nightly:run:1"),
        owner_ctx(agent_id="ops"),
        owner_ctx(
            "agent:main:telegram:direct:stranger",
            caller_kind=CallerKind.CHANNEL,
            operator_origin=None,
            sender_id="stranger",
        ),
    ],
    ids=["none", "unproved", "subagent", "group", "cron", "other-agent", "non-owner-dm"],
)
def test_no_preference_context_outside_the_owner_private_scope(accepted, ctx):
    assert CONTEXT_SECTION not in _Runner().extra_context_for(ctx)


def test_subagent_protocol_is_kept_alongside(accepted):
    extra = _Runner().extra_context_for(owner_ctx(caller_kind=CallerKind.SUBAGENT))
    assert list(extra) == ["Subagent Task Protocol"]


def test_disable_and_clear_take_effect_on_the_next_turn(learner, accepted):
    runner = _Runner()
    assert CONTEXT_SECTION in runner.extra_context_for(owner_ctx())
    learner.disable()
    assert runner.extra_context_for(owner_ctx()) == {}
    learner.enable()
    assert CONTEXT_SECTION in runner.extra_context_for(owner_ctx())
    learner.clear()
    assert runner.extra_context_for(owner_ctx()) == {}


def test_runtime_keeps_the_section_in_the_cached_system_prompt():
    from agentos.engine import runtime

    assert runtime._OWNER_PREFERENCES_CONTEXT_KEY == CONTEXT_SECTION
    assert CONTEXT_SECTION in runtime._SESSION_FROZEN_EXTRA_CONTEXT_KEYS


async def test_input_stage_carries_it_as_a_section_not_in_the_message(accepted):
    """Through the real InputStage and section renderer, as a ## section."""
    stage = InputStage(_Runner())
    out = await stage.run(
        InputStageInput(
            message="status?",
            semantic_message=None,
            input_mode="user",
            persist_input=False,
            input_provenance=None,
            session_key="agent:main:main",
            tool_context=owner_ctx(),
            session_append=None,
        )
    )
    assert out.runtime_message == "status?"
    block = TurnRunner._render_volatile_block(None, None, out.extra_prompt_context)
    assert block.startswith(f"## {CONTEXT_SECTION}\n\n")
    assert accepted.instruction in block
