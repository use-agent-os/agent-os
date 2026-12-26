"""Unit tests for ``StreamConsumerStage`` driven directly (no full
TurnRunner stack).

Drives the stage through ``StreamConsumerStage.run`` with recording
fakes for all five ports + the warning transformer, plus per-handler
unit tests for the eight internal handler classes.

Raising-fake cases exercise the exception-propagation contracts without the
runtime wrapper.
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine import runtime as runtime_module
from agentos.engine.pricing import PriceEntry
from agentos.engine.turn_runner.stream_consumer_stage import (
    _SUPPRESS,
    StreamConsumerStage,
    StreamConsumerStageInput,
    _ArtifactHandler,
    _CompactionHandler,
    _DoneHandler,
    _ErrorHandler,
    _StreamState,
    _TextDeltaHandler,
    _ToolResultHandler,
    _ToolUseStartHandler,
    _WarningHandler,
)
from agentos.engine.types import (
    ArtifactEvent,
    CompactionEvent,
    DoneEvent,
    ErrorEvent,
    TextDeltaEvent,
    ToolResultEvent,
    ToolUseStartEvent,
    WarningEvent,
)

# ---------------------------------------------------------------------------
# Recording fakes
# ---------------------------------------------------------------------------


@dataclass
class _RecordingAgentRun:
    events: list[Any] = field(default_factory=list)
    raises: type[BaseException] | None = None
    received: list[dict[str, Any]] = field(default_factory=list)

    def run_turn(
        self,
        agent: Any,
        *,
        turn_input: str,
        extra_messages: list[Any] | None,
        semantic_message: str | None,
    ) -> AsyncIterator[Any]:
        self.received.append(
            {
                "agent": agent,
                "turn_input": turn_input,
                "extra_messages": extra_messages,
                "semantic_message": semantic_message,
            }
        )
        events = list(self.events)
        raises = self.raises

        async def _iter():
            for ev in events:
                yield ev
            if raises is not None:
                raise raises("recording agent boom")

        return _iter()


@dataclass
class _RecordingCompactionPersist:
    calls: list[dict[str, Any]] = field(default_factory=list)
    raises: type[BaseException] | None = None

    async def persist_and_notify(
        self,
        *,
        session_key: str,
        summary: str,
        kept_entries: list[Any],
        compaction_id: str | None = None,
        trigger: str | None = None,
    ) -> None:
        self.calls.append(
            {
                "session_key": session_key,
                "summary": summary,
                "kept_entries": kept_entries,
                "compaction_id": compaction_id,
                "trigger": trigger,
            }
        )
        if self.raises is not None:
            raise self.raises("recording persist boom")


@dataclass
class _RecordingMemorySnapshotRefresh:
    calls: list[dict[str, Any]] = field(default_factory=list)

    def refresh_snapshot(
        self,
        *,
        agent_id: str,
        session_key: str,
        private_memory_allowed: bool,
    ) -> None:
        self.calls.append(
            {
                "agent_id": agent_id,
                "session_key": session_key,
                "private_memory_allowed": private_memory_allowed,
            }
        )


@dataclass
class _RecordingMemorySyncNotify:
    calls: list[dict[str, Any]] = field(default_factory=list)

    def notify_message_bytes(
        self,
        sync_manager: Any | None,
        runtime_message: str,
    ) -> None:
        self.calls.append(
            {
                "sync_manager_present": sync_manager is not None,
                "runtime_message": runtime_message,
            }
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_turn(metadata: dict[str, Any] | None = None, tool_defs: list[Any] | None = None) -> Any:
    return SimpleNamespace(
        metadata=metadata if metadata is not None else {},
        tool_defs=tool_defs if tool_defs is not None else [],
    )


def _make_state() -> _StreamState:
    return _StreamState(
        current_text_parts=[],
        final_text_parts=[],
        turn_segments=[],
        turn_artifacts=[],
        artifact_delivery_failures=[],
    )


def _make_input(
    *,
    state: _StreamState | None = None,
    turn: Any | None = None,
    session_manager_present: bool = True,
    private_memory_allowed: bool = True,
    sync_manager: Any | None = None,
    input_provenance: dict[str, Any] | None = None,
    router_cfg: Any | None = None,
) -> StreamConsumerStageInput:
    return StreamConsumerStageInput(
        agent=SimpleNamespace(),
        agent_id="agent:main",
        sync_manager=sync_manager,
        private_memory_allowed=private_memory_allowed,
        turn=turn if turn is not None else _make_turn(),
        tool_defs=[],
        turn_input="hi",
        extra_messages=None,
        semantic_input="hi",
        effective_runtime_message="hello there",
        input_provenance=input_provenance,
        session_key="agent:main:s1",
        run_kind="default",
        heartbeat_ack_max_chars=300,
        bootstrap_context_mode=None,
        router_cfg=router_cfg,
        session_manager_present=session_manager_present,
        state=state if state is not None else _make_state(),
    )


def _make_stage(
    *,
    agent_run: _RecordingAgentRun | None = None,
    compaction_persist: _RecordingCompactionPersist | None = None,
    memory_snapshot_refresh: _RecordingMemorySnapshotRefresh | None = None,
    memory_sync_notify: _RecordingMemorySyncNotify | None = None,
    warning_transformer=None,
) -> tuple[StreamConsumerStage, dict[str, Any]]:
    agent_run = agent_run or _RecordingAgentRun()
    compaction_persist = compaction_persist or _RecordingCompactionPersist()
    memory_snapshot_refresh = memory_snapshot_refresh or _RecordingMemorySnapshotRefresh()
    memory_sync_notify = memory_sync_notify or _RecordingMemorySyncNotify()
    if warning_transformer is None:
        warning_transformer = lambda event: event  # noqa: E731

    stage = StreamConsumerStage(
        agent_run=agent_run,
        compaction_persist=compaction_persist,
        memory_snapshot_refresh=memory_snapshot_refresh,
        memory_sync_notify=memory_sync_notify,
        warning_transformer=warning_transformer,
    )
    recordings = {
        "agent_run": agent_run,
        "compaction_persist": compaction_persist,
        "memory_snapshot_refresh": memory_snapshot_refresh,
        "memory_sync_notify": memory_sync_notify,
    }
    return stage, recordings


async def _drain(stage: StreamConsumerStage, inp: StreamConsumerStageInput) -> list[Any]:
    yielded: list[Any] = []
    async for event in stage.run(inp):
        yielded.append(event)
    return yielded


# ---------------------------------------------------------------------------
# Per-handler tests
# ---------------------------------------------------------------------------


def test_text_delta_handler_appends_to_both_buffers() -> None:
    state = _make_state()
    handler = _TextDeltaHandler()
    out = handler.handle(TextDeltaEvent(text="hi"), state)
    assert out.text == "hi"
    assert state.final_text_parts == ["hi"]
    assert state.current_text_parts == ["hi"]


def test_text_delta_handler_suppresses_malformed_tool_protocol_html() -> None:
    state = _make_state()
    handler = _TextDeltaHandler()
    payload = (
        "Let me write the dashboard now.\n\n"
        '<tvoe_calls><invoke name="write_file">'
        '<parameter name="path">index.html</parameter>'
        '<parameter name="content"><!DOCTYPE html><html><body>app</body></html>'
        "</parameter></invoke></tvoe_calls>"
    )

    out = handler.handle(TextDeltaEvent(text=payload), state)

    assert out.text == "Let me write the dashboard now."
    assert state.final_text_parts == ["Let me write the dashboard now."]
    assert state.current_text_parts == ["Let me write the dashboard now."]
    assert "<!DOCTYPE html>" not in "".join(state.final_text_parts)


def test_text_delta_handler_holds_split_malformed_tool_protocol_html() -> None:
    state = _make_state()
    handler = _TextDeltaHandler()

    first = handler.handle(
        TextDeltaEvent(text="Let me write the dashboard now.\n\n<tvoe"),
        state,
    )
    second = handler.handle(
        TextDeltaEvent(
            text=(
                '_calls><invoke name="write_file">'
                '<parameter name="content"><!DOCTYPE html><html></html>'
            )
        ),
        state,
    )

    assert first.text == "Let me write the dashboard now."
    assert second.text == ""
    assert state.final_text_parts == ["Let me write the dashboard now."]
    assert "<tvoe" not in "".join(state.final_text_parts)


def test_tool_use_start_handler_drops_promoted_text_call() -> None:
    state = _make_state()
    text_handler = _TextDeltaHandler()
    tool_handler = _ToolUseStartHandler()

    first = text_handler.handle(
        TextDeltaEvent(text='Let me read the config.\n\n<invoke name="read_file">'),
        state,
    )
    second = text_handler.handle(
        TextDeltaEvent(text='<parameter name="path">a.toml</parameter></invoke>'),
        state,
    )
    tool_handler.handle(
        ToolUseStartEvent(
            tool_use_id="t1",
            tool_name="read_file",
            synthetic_from_text=True,
        ),
        state,
    )

    assert first.text == "Let me read the config."
    assert second.text == ""
    assert state.turn_segments[0] == {"type": "text", "text": "Let me read the config."}
    assert "<invoke" not in "".join(state.final_text_parts)


def test_tool_use_start_handler_releases_markup_before_a_native_call() -> None:
    # A native call means the text markup was not promoted, so it never ran
    # and must be shown rather than silently dropped.
    state = _make_state()
    text_handler = _TextDeltaHandler()
    tool_handler = _ToolUseStartHandler()
    markup = '<invoke name="read_file"><parameter name="path">a</parameter></invoke>'

    text_handler.handle(TextDeltaEvent(text="Checking.\n" + markup), state)
    tool_handler.handle(
        ToolUseStartEvent(tool_use_id="t1", tool_name="exec", synthetic_from_text=False),
        state,
    )

    assert "".join(state.final_text_parts) == "Checking.\n" + markup


def test_tool_use_start_handler_flushes_text_and_appends_segment() -> None:
    state = _make_state()
    state.current_text_parts = ["pre"]
    state.final_text_parts = ["pre"]
    handler = _ToolUseStartHandler()
    handler.handle(
        ToolUseStartEvent(
            tool_use_id="t1",
            tool_name="echo",
            synthetic_from_text=False,
        ),
        state,
    )
    assert state.turn_segments == [
        {"type": "text", "text": "pre"},
        {"type": "tool_use", "tool_use_id": "t1", "name": "echo", "input": ""},
    ]
    assert state.current_text_parts == []
    assert state.final_text_parts == ["pre"]  # unchanged when not synthetic


def test_tool_result_handler_projects_large_write_file_arguments() -> None:
    state = _make_state()
    state.turn_segments.append(
        {
            "type": "tool_use",
            "tool_use_id": "write-1",
            "name": "write_file",
            "input": "",
        }
    )
    large_content = "HTML_START\n" + ("x" * 6000)

    _ToolResultHandler().handle(
        ToolResultEvent(
            tool_use_id="write-1",
            tool_name="write_file",
            result="Written 6011 bytes to index.html",
            arguments={"path": "index.html", "content": large_content},
        ),
        state,
    )

    tool_use = state.turn_segments[0]
    assert tool_use["input"]["path"] == "index.html"
    projected_content = tool_use["input"]["content"]
    assert projected_content.startswith("[historical_tool_argument_omitted]\n")
    assert "tool: write_file" in projected_content
    assert "field: content" in projected_content
    assert "path: index.html" in projected_content
    assert "sha256:" in projected_content
    assert large_content not in projected_content
    assert len(projected_content) < len(large_content)
    assert state.turn_segments[1] == {
        "type": "tool_result",
        "tool_use_id": "write-1",
        "name": "write_file",
        "result": "Written 6011 bytes to index.html",
        "is_error": False,
    }


def test_tool_result_handler_keeps_small_write_file_arguments() -> None:
    state = _make_state()
    state.turn_segments.append(
        {
            "type": "tool_use",
            "tool_use_id": "write-1",
            "name": "write_file",
            "input": "",
        }
    )
    arguments = {"path": "index.html", "content": "<h1>ok</h1>"}

    _ToolResultHandler().handle(
        ToolResultEvent(
            tool_use_id="write-1",
            tool_name="write_file",
            result="Written 11 bytes to index.html",
            arguments=arguments,
        ),
        state,
    )

    assert state.turn_segments[0]["input"] is arguments


def test_tool_result_handler_updates_tool_use_name_after_runtime_coercion() -> None:
    state = _make_state()
    state.turn_segments.append(
        {
            "type": "tool_use",
            "tool_use_id": "tool-1",
            "name": "skill_view",
            "input": "",
        }
    )

    _ToolResultHandler().handle(
        ToolResultEvent(
            tool_use_id="tool-1",
            tool_name="memory_search",
            result="memory_search completed.",
            arguments={"name": "notes"},
        ),
        state,
    )

    assert state.turn_segments[0]["name"] == "memory_search"
    assert state.turn_segments[0]["input"] == {"name": "notes"}
    assert state.turn_segments[1]["name"] == "memory_search"


def test_artifact_handler_appends_payload() -> None:
    state = _make_state()
    handler = _ArtifactHandler()
    event = ArtifactEvent(
        id="art-a1",
        sha256="deadbeef",
        name="x.png",
        mime="image/png",
        size=10,
        session_id="s1",
        session_key="agent:main:s1",
        source="tool",
        created_at="2026-05-15T00:00:00Z",
        download_url="https://x/y",
    )
    handler.handle(event, state)
    assert len(state.turn_artifacts) == 1


def test_error_handler_rewrites_timeout_envelope() -> None:
    state = _make_state()
    handler = _ErrorHandler()
    result = handler.handle(ErrorEvent(message="x", code="timeout"), state)
    assert result is _SUPPRESS
    assert state.pending_error_event is not None
    assert state.pending_error_event.code == "llm_timeout"


def test_error_handler_drops_unpaired_tool_use_on_incomplete_stream() -> None:
    state = _make_state()
    state.turn_segments[:] = [
        {"type": "tool_use", "tool_use_id": "t1", "name": "x", "input": ""},
    ]
    handler = _ErrorHandler()
    result = handler.handle(
        ErrorEvent(message="boom", code="incomplete_tool_stream"),
        state,
    )
    assert result is _SUPPRESS
    assert state.turn_segments == []  # unpaired tool_use dropped


def test_error_handler_drops_unpaired_tool_use_on_output_truncation() -> None:
    state = _make_state()
    state.turn_segments[:] = [
        {"type": "text", "text": "partial"},
        {"type": "tool_use", "tool_use_id": "t1", "name": "x", "input": ""},
    ]
    handler = _ErrorHandler()
    result = handler.handle(
        ErrorEvent(message="boom", code="provider_output_truncated"),
        state,
    )
    assert result is _SUPPRESS
    assert state.turn_segments == [{"type": "text", "text": "partial"}]


def test_error_handler_flushes_pending_protocol_guard_text() -> None:
    """Regression for #1796: text held back by the protocol-leak guard
    because it merely resembled the start of a tool-protocol marker (e.g.
    "<tool_c") is genuine assistant output once the stream ends in an
    error instead of continuing. It must be flushed into final_text_parts /
    current_text_parts the same way _DoneHandler and _ToolUseStartHandler
    already do, not silently dropped.
    """
    state = _make_state()
    delta_handler = _TextDeltaHandler()

    delta_handler.handle(TextDeltaEvent(text="Sure, here is the tag:"), state)
    delta_handler.handle(TextDeltaEvent(text="\n<tool_c"), state)

    # The guard is holding "\n<tool_c" back pending disambiguation -- it
    # hasn't reached current_text_parts/final_text_parts yet.
    assert "".join(state.final_text_parts) == "Sure, here is the tag:"

    handler = _ErrorHandler()
    result = handler.handle(ErrorEvent(message="boom", code="timeout"), state)

    assert result is _SUPPRESS
    assert "".join(state.final_text_parts) == "Sure, here is the tag:\n<tool_c"
    assert "".join(state.current_text_parts) == "Sure, here is the tag:\n<tool_c"


def test_warning_handler_forwards_through_transformer() -> None:
    captured: list[WarningEvent] = []

    def transformer(event: WarningEvent) -> WarningEvent:
        captured.append(event)
        return WarningEvent(code="rewritten", message="from-transformer")

    handler = _WarningHandler(transformer)
    out = handler.handle(WarningEvent(code="orig", message="m"))
    assert captured == [WarningEvent(code="orig", message="m")]
    assert out.code == "rewritten"


def test_done_handler_normalizes_and_emits_done() -> None:
    state = _make_state()
    handler = _DoneHandler()
    inp = _make_input(
        state=state,
        turn=_make_turn(
            metadata={
                "routed_tier": "L1",
                "routing_applied": False,
                "rollout_phase": "observe",
            }
        ),
    )
    done = DoneEvent(text="result", input_tokens=10, output_tokens=5)
    transformed, extra = handler.handle(done, inp, state)
    assert isinstance(transformed, DoneEvent)
    assert transformed.routed_tier == "L1"
    assert transformed.routing_applied is False
    assert transformed.rollout_phase == "observe"
    assert state.done_event is transformed
    assert extra == []


def test_done_handler_uses_provider_from_exact_routed_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups: list[tuple[str, str]] = []

    def lookup_price(model_id: str, provider_id: str = "") -> PriceEntry:
        lookups.append((model_id, provider_id))
        prices = {
            ("minimax-m3", "bankr"): PriceEntry(0.08, 0.32),
            ("minimax-m3", "opencap"): PriceEntry(0.25, 1.0),
            ("claude-opus-4.8", "opencap"): PriceEntry(2.0, 8.0),
        }
        return prices.get((model_id, provider_id), PriceEntry(0.0, 0.0))

    monkeypatch.setattr(runtime_module, "lookup_price", lookup_price)
    tiers = {
        "c0": {"provider": "bankr", "model": "minimax-m3"},
        "c1": {"provider": "opencap", "model": "minimax-m3"},
        "c3": {"provider": "opencap", "model": "claude-opus-4.8"},
    }
    state = _make_state()
    inp = _make_input(
        state=state,
        turn=_make_turn(
            metadata={
                "routed_tier": "c1",
                "routed_model": "minimax-m3",
            }
        ),
        router_cfg=SimpleNamespace(tiers=tiers, estimated_output_savings_pct=0.03),
    )

    transformed, extra = _DoneHandler().handle(
        DoneEvent(text="result", input_tokens=1_000_000, model="minimax-m3"),
        inp,
        state,
    )

    assert ("minimax-m3", "opencap") in lookups
    assert transformed.total_savings_usd == pytest.approx(1.75)
    assert transformed.total_savings_pct == pytest.approx(87.5)
    assert extra == []


def test_done_handler_prices_the_model_that_actually_ran(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Routing not applied → price the turn from the model the provider billed.

    Regression: the routed model was priced even when it never ran (observe
    rollout, or an explicit model that beat the route), inventing a cost and a
    saving for a model nobody called.
    """
    lookups: list[tuple[str, str]] = []

    def lookup_price(model_id: str, provider_id: str = "") -> PriceEntry:
        lookups.append((model_id, provider_id))
        prices = {
            ("minimax-m3", "bankr"): PriceEntry(0.08, 0.32),
            ("claude-opus-4.8", "opencap"): PriceEntry(2.0, 8.0),
        }
        return prices.get((model_id, provider_id), PriceEntry(0.0, 0.0))

    monkeypatch.setattr(runtime_module, "lookup_price", lookup_price)
    tiers = {
        "c0": {"provider": "bankr", "model": "minimax-m3"},
        "c3": {"provider": "opencap", "model": "claude-opus-4.8"},
    }
    state = _make_state()
    inp = _make_input(
        state=state,
        turn=_make_turn(
            metadata={
                "routed_tier": "c0",
                "routed_model": "minimax-m3",
                "routing_applied": False,
                "routing_override_source": "explicit_model",
            }
        ),
        router_cfg=SimpleNamespace(tiers=tiers, estimated_output_savings_pct=0.03),
    )

    transformed, extra = _DoneHandler().handle(
        DoneEvent(text="result", input_tokens=1_000_000, model="claude-opus-4.8"),
        inp,
        state,
    )

    # Priced as opus (what ran), not as the c0 tier the router only advised:
    # same model as the savings baseline, so there is nothing to claim.
    assert transformed.total_savings_usd == pytest.approx(0.0)
    assert transformed.total_savings_pct == pytest.approx(0.0)
    assert lookups[-1] == ("claude-opus-4.8", "opencap")
    assert extra == []


@pytest.mark.asyncio
async def test_compaction_handler_runs_persist_then_snapshot() -> None:
    persist = _RecordingCompactionPersist()
    snapshot = _RecordingMemorySnapshotRefresh()
    handler = _CompactionHandler(
        persist=persist,
        memory_snapshot=snapshot,
    )
    inp = _make_input()
    await handler.handle(
        CompactionEvent(compaction_id="cmp_inline_1", summary="s", kept_entries=[1, 2]),
        inp,
    )
    assert len(persist.calls) == 1
    assert persist.calls[0]["summary"] == "s"
    assert persist.calls[0]["kept_entries"] == [1, 2]
    assert persist.calls[0]["compaction_id"] == "cmp_inline_1"
    assert len(snapshot.calls) == 1


@pytest.mark.asyncio
async def test_compaction_handler_skips_persist_when_session_manager_absent() -> None:
    persist = _RecordingCompactionPersist()
    snapshot = _RecordingMemorySnapshotRefresh()
    handler = _CompactionHandler(
        persist=persist,
        memory_snapshot=snapshot,
    )
    inp = _make_input(session_manager_present=False)
    await handler.handle(CompactionEvent(summary="s", kept_entries=[]), inp)
    assert persist.calls == []
    # The snapshot refresh still fires; the persist guard is the only conditional.
    assert len(snapshot.calls) == 1


@pytest.mark.asyncio
async def test_compaction_handler_preserves_recoverable_state_on_persist_failure() -> None:
    persist = _RecordingCompactionPersist(raises=RuntimeError)
    snapshot = _RecordingMemorySnapshotRefresh()
    handler = _CompactionHandler(
        persist=persist,
        memory_snapshot=snapshot,
    )
    inp = _make_input()
    # Must NOT raise, but failed durable persistence must not refresh runtime state
    # into a false post-compaction view.
    await handler.handle(CompactionEvent(summary="s", kept_entries=[]), inp)
    assert len(persist.calls) == 1
    assert snapshot.calls == []


@pytest.mark.asyncio
async def test_compaction_handler_forwards_the_events_trigger() -> None:
    # The event's ``trigger`` reaches the persist port; an event built without
    # one carries the default, ``overflow``.
    persist = _RecordingCompactionPersist()
    handler = _CompactionHandler(persist=persist, memory_snapshot=_RecordingMemorySnapshotRefresh())
    with_trigger = CompactionEvent(summary="s", kept_entries=[], trigger="timeout")

    await handler.handle(with_trigger, _make_input())
    await handler.handle(CompactionEvent(summary="s", kept_entries=[]), _make_input())

    assert [call["trigger"] for call in persist.calls] == ["timeout", "overflow"]


@pytest.mark.asyncio
async def test_a_failed_persist_reports_the_events_trigger_as_its_phase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentos.engine.cache_break_monitor as cbm

    notices: list[dict[str, Any]] = []
    monkeypatch.setattr(
        cbm, "notify_compaction", lambda _session_key, **payload: notices.append(payload)
    )
    handler = _CompactionHandler(
        persist=_RecordingCompactionPersist(raises=RuntimeError),
        memory_snapshot=_RecordingMemorySnapshotRefresh(),
    )
    event = CompactionEvent(summary="s", kept_entries=[])
    event.trigger = "preflight"  # type: ignore[attr-defined]

    await handler.handle(event, _make_input())
    await handler.handle(CompactionEvent(summary="s", kept_entries=[]), _make_input())

    assert [notice["phase"] for notice in notices] == [
        "agent_inline_preflight",
        "agent_inline_overflow",
    ]


def test_inline_compaction_phase_falls_back_to_overflow() -> None:
    from agentos.engine.turn_runner.stream_consumer_stage import inline_compaction_phase

    assert inline_compaction_phase("timeout") == "agent_inline_timeout"
    assert inline_compaction_phase(None) == "agent_inline_overflow"
    assert inline_compaction_phase("  ") == "agent_inline_overflow"


# ---------------------------------------------------------------------------
# Outer-stage tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outer_stage_yields_text_then_done_and_notifies_post_stream() -> None:
    agent_run = _RecordingAgentRun(
        events=[
            TextDeltaEvent(text="hi"),
            TextDeltaEvent(text=" world"),
            DoneEvent(text="hi world"),
        ]
    )
    stage, recs = _make_stage(agent_run=agent_run)
    inp = _make_input(sync_manager=object())
    yielded = await _drain(stage, inp)
    kinds = [type(e).__name__ for e in yielded]
    assert kinds == ["TextDeltaEvent", "TextDeltaEvent", "DoneEvent"]
    assert inp.state.final_text_parts == ["hi", " world"]
    assert len(recs["memory_sync_notify"].calls) == 1
    assert recs["memory_sync_notify"].calls[0]["runtime_message"] == "hello there"
    assert recs["memory_sync_notify"].calls[0]["sync_manager_present"] is True


@pytest.mark.asyncio
async def test_turn_finish_does_not_wait_on_a_live_price_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression for #4158: a cold price cache froze the event loop at done.

    The savings estimate looks up every tier's price when the turn finishes.
    The OpenRouter fetch below does not return until the test releases it, so
    ``done`` can only arrive if no lookup waits on it, and the fetch must run
    off the event loop's thread.
    """
    from agentos.engine import pricing

    monkeypatch.setenv("AGENTOS_OPENROUTER_LIVE_PRICING", "1")
    pricing.reset_live_price_cache_for_tests()
    release = threading.Event()
    fetch_returned = threading.Event()
    loop_thread = threading.get_ident()
    fetched: list[tuple[str, bool]] = []

    def blocked_fetch(url: str) -> dict:
        fetched.append((url, threading.get_ident() == loop_thread))
        try:
            # Bounds the wait: on the loop thread nothing can set ``release``.
            # The lookup's ``except Exception`` swallows this assert, so a
            # blocking lookup fails below on ``done_before_fetch_returned``.
            assert release.wait(5), "price fetch blocked the turn until timeout"
            return {"data": {"endpoints": []}}
        finally:
            fetch_returned.set()

    monkeypatch.setattr(pricing, "_fetch_openrouter_json_sync", blocked_fetch)
    tiers = {
        "c0": {"provider": "openrouter", "model": "vendor/small"},
        "c3": {"provider": "openrouter", "model": "vendor/large"},
    }
    agent_run = _RecordingAgentRun(
        events=[
            TextDeltaEvent(text="hi"),
            DoneEvent(text="hi", input_tokens=1000, output_tokens=10, model="vendor/small"),
        ]
    )
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input(
        turn=_make_turn(metadata={"routed_tier": "c0", "routed_model": "vendor/small"}),
        router_cfg=SimpleNamespace(tiers=tiers, estimated_output_savings_pct=0.03),
    )
    try:
        yielded = await _drain(stage, inp)
        done_before_fetch_returned = not fetch_returned.is_set()
    finally:
        release.set()
        pricing.reset_live_price_cache_for_tests()

    assert type(yielded[-1]).__name__ == "DoneEvent"
    assert done_before_fetch_returned
    assert sorted(fetched) == [
        (pricing._openrouter_endpoint_url("vendor/large"), False),
        (pricing._openrouter_endpoint_url("vendor/small"), False),
    ]


@pytest.mark.asyncio
async def test_outer_stage_injects_partial_failure_disclosure_before_done() -> None:
    agent_run = _RecordingAgentRun(
        events=[
            TextDeltaEvent(text="Parent synthesis."),
            DoneEvent(text="Parent synthesis."),
        ]
    )
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input(
        input_provenance={
            "kind": "internal_system",
            "runtime_partial_failure_disclosure_required": True,
            "subagent_group_outcome": {
                "total": 2,
                "succeeded": 1,
                "failed": 1,
                "timeout": 0,
                "cancelled": 0,
                "abandoned": 0,
                "non_success": 1,
                "failed_children": [
                    {
                        "child_session_key": "agent:worker:subagent:failed",
                        "task_id": "task-failed",
                        "agent_id": "worker-b",
                        "display_name": "Researcher",
                        "status": "failed",
                        "terminal_reason": "tool_error",
                        "error_class": "RuntimeError",
                        "error_message": "400: provider exploded",
                    }
                ],
            },
        }
    )

    yielded = await _drain(stage, inp)

    kinds = [type(e).__name__ for e in yielded]
    assert kinds == ["TextDeltaEvent", "TextDeltaEvent", "DoneEvent"]
    disclosure = yielded[1]
    assert isinstance(disclosure, TextDeltaEvent)
    assert "Subagents: 1/2 succeeded; failures: Researcher failed." in disclosure.text
    # Chat text only: no session key, task/agent id, reason, or raw error.
    for internal in (
        "agent:worker:subagent:failed",
        "task-failed",
        "worker-b",
        "tool_error",
        "RuntimeError",
        "400: provider exploded",
    ):
        assert internal not in disclosure.text
    done = yielded[2]
    assert isinstance(done, DoneEvent)
    assert done.text == "".join(inp.state.final_text_parts)
    assert "Subagents: 1/2 succeeded" in done.text
    assert "agent:worker:subagent:failed" not in done.text
    assert "provider exploded" not in done.text


@pytest.mark.asyncio
async def test_outer_stage_disclosure_keeps_context_exhaustion_out_of_chat() -> None:
    agent_run = _RecordingAgentRun(events=[DoneEvent(text="Parent synthesis.")])
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input(
        input_provenance={
            "kind": "internal_system",
            "runtime_partial_failure_disclosure_required": True,
            "subagent_group_outcome": {
                "total": 2,
                "succeeded": 1,
                "failed": 1,
                "non_success": 1,
                "failed_children": [
                    {
                        "child_session_key": "agent:main:subagent:failed",
                        "status": "failed",
                        "terminal_reason": "error",
                        "error_class": "current_turn_context_exhausted",
                        "error_message": (
                            "Context overflow is in the current turn's recent tool calls "
                            "or reasoning tail; history compaction cannot reduce it."
                        ),
                    }
                ],
            },
        }
    )

    yielded = await _drain(stage, inp)

    disclosure = yielded[0]
    assert isinstance(disclosure, TextDeltaEvent)
    # No display name recorded (provenance from before it existed): fixed
    # wording only, and no error class of any kind reaches the chat.
    assert "Subagents: 1/2 succeeded; failures: a helper failed." in disclosure.text
    assert "agent:main:subagent:failed" not in disclosure.text
    assert "provider_request_too_large" not in disclosure.text
    assert "current_turn_context_exhausted" not in disclosure.text
    assert "history compaction cannot reduce it" not in disclosure.text


@pytest.mark.asyncio
async def test_outer_stage_injects_disclosure_for_all_failed_group() -> None:
    agent_run = _RecordingAgentRun(events=[DoneEvent(text="No usable result.")])
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input(
        input_provenance={
            "kind": "internal_system",
            "runtime_partial_failure_disclosure_required": True,
            "subagent_group_outcome": {
                "total": 2,
                "succeeded": 0,
                "failed": 2,
                "timeout": 0,
                "cancelled": 0,
                "abandoned": 0,
                "non_success": 2,
                "failed_children": [
                    {
                        "child_session_key": "agent:worker:subagent:a",
                        "status": "failed",
                        "terminal_reason": "error",
                    },
                    {
                        "child_session_key": "agent:worker:subagent:b",
                        "status": "failed",
                        "terminal_reason": "error",
                    },
                ],
            },
        }
    )

    yielded = await _drain(stage, inp)

    kinds = [type(e).__name__ for e in yielded]
    assert kinds == ["TextDeltaEvent", "DoneEvent"]
    disclosure = yielded[0]
    assert isinstance(disclosure, TextDeltaEvent)
    assert (
        "Subagents: 0/2 succeeded; failures: a helper failed; a helper failed." in disclosure.text
    )
    assert "agent:worker:subagent:a" not in disclosure.text
    assert "agent:worker:subagent:b" not in disclosure.text
    done = yielded[1]
    assert isinstance(done, DoneEvent)
    assert done.text == "".join(inp.state.final_text_parts)
    assert "Subagents: 0/2 succeeded" in done.text


@pytest.mark.asyncio
async def test_outer_stage_disclosure_names_failed_and_abandoned_helpers_only() -> None:
    agent_run = _RecordingAgentRun(events=[DoneEvent(text="Parent synthesis.")])
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input(
        input_provenance={
            "kind": "internal_system",
            "runtime_partial_failure_disclosure_required": True,
            "subagent_group_outcome": {
                "total": 4,
                "succeeded": 1,
                "failed": 1,
                "abandoned": 1,
                "blocked": 1,
                "non_success": 3,
                "failed_children": [
                    {
                        "child_session_key": "agent:researcher:subagent:one",
                        "task_id": "task-one",
                        "agent_id": "researcher",
                        "display_name": "Researcher",
                        "status": "failed",
                        "terminal_reason": "error",
                        "error_class": "ProviderError",
                        "error_message": "400: raw provider error text",
                    },
                    {
                        "child_session_key": "agent:writer:subagent:two",
                        "task_id": "task-two",
                        "agent_id": "writer",
                        "display_name": "Writer",
                        "status": "abandoned",
                        "terminal_reason": "lost",
                        "error_class": "ProviderError",
                        "error_message": "503: another raw provider error",
                    },
                    {
                        "child_session_key": "agent:guard:subagent:three",
                        "task_id": "task-three",
                        "agent_id": "guard",
                        "display_name": "Guard",
                        "status": "blocked",
                        "terminal_reason": "request_vetoed",
                        "error_class": "request_vetoed",
                        "error_message": "The daily spend limit is reached.",
                    },
                ],
            },
        }
    )

    yielded = await _drain(stage, inp)

    disclosure = yielded[0]
    assert isinstance(disclosure, TextDeltaEvent)
    assert (
        "Subagents: 1/4 succeeded; failures: Researcher failed; "
        "Writer was abandoned; Guard was blocked."
        in disclosure.text
    )
    for internal in (
        "agent:researcher:subagent:one",
        "agent:writer:subagent:two",
        "task-one",
        "task-two",
        "ProviderError",
        "400: raw provider error text",
        "503: another raw provider error",
    ):
        assert internal not in disclosure.text
    done = yielded[1]
    assert isinstance(done, DoneEvent)
    assert "raw provider error" not in done.text


@pytest.mark.asyncio
async def test_outer_stage_disclosure_distinguishes_same_agent_siblings() -> None:
    # The gateway records the notice ordinal in display_name, so two failed
    # helpers of one agent read as Researcher #1 / #2, not twice the same.
    agent_run = _RecordingAgentRun(events=[DoneEvent(text="Parent synthesis.")])
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input(
        input_provenance={
            "kind": "internal_system",
            "runtime_partial_failure_disclosure_required": True,
            "subagent_group_outcome": {
                "total": 2,
                "succeeded": 0,
                "failed": 2,
                "non_success": 2,
                "failed_children": [
                    {
                        "child_session_key": "agent:researcher:subagent:one",
                        "task_id": "task-one",
                        "agent_id": "researcher",
                        "display_name": "Researcher #1",
                        "status": "failed",
                        "terminal_reason": "error",
                        "error_message": "400: raw provider error text",
                    },
                    {
                        "child_session_key": "agent:researcher:subagent:two",
                        "task_id": "task-two",
                        "agent_id": "researcher",
                        "display_name": "Researcher #2",
                        "status": "failed",
                        "terminal_reason": "error",
                        "error_message": "503: another raw provider error",
                    },
                ],
            },
        }
    )

    yielded = await _drain(stage, inp)

    disclosure = yielded[0]
    assert isinstance(disclosure, TextDeltaEvent)
    assert (
        "Subagents: 0/2 succeeded; failures: Researcher #1 failed; "
        "Researcher #2 failed." in disclosure.text
    )
    for internal in (
        "agent:researcher:subagent:one",
        "agent:researcher:subagent:two",
        "400: raw provider error text",
        "503: another raw provider error",
    ):
        assert internal not in disclosure.text


@pytest.mark.asyncio
async def test_outer_stage_fails_when_disclosure_required_without_outcome() -> None:
    agent_run = _RecordingAgentRun(events=[DoneEvent(text="Parent synthesis.")])
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input(
        input_provenance={
            "kind": "internal_system",
            "runtime_partial_failure_disclosure_required": True,
        }
    )

    with pytest.raises(RuntimeError, match="outcome metadata is missing"):
        await _drain(stage, inp)


@pytest.mark.asyncio
async def test_outer_stage_suppresses_compaction_event_and_refreshes_runtime_state() -> None:
    agent_run = _RecordingAgentRun(
        events=[
            TextDeltaEvent(text="hi"),
            CompactionEvent(summary="sum", kept_entries=[1, 2, 3]),
            TextDeltaEvent(text=" after"),
            DoneEvent(text="hi after"),
        ]
    )
    stage, recs = _make_stage(agent_run=agent_run)
    inp = _make_input()
    yielded = await _drain(stage, inp)
    kinds = [type(e).__name__ for e in yielded]
    # CompactionEvent must NOT be yielded.
    assert "CompactionEvent" not in kinds
    assert kinds == ["TextDeltaEvent", "TextDeltaEvent", "DoneEvent"]
    # In-turn compaction refreshes fired in order.
    assert len(recs["compaction_persist"].calls) == 1
    assert recs["compaction_persist"].calls[0]["kept_entries"] == [1, 2, 3]
    assert len(recs["memory_snapshot_refresh"].calls) == 1


@pytest.mark.asyncio
async def test_outer_stage_suppresses_error_event_and_records_pending() -> None:
    agent_run = _RecordingAgentRun(
        events=[
            TextDeltaEvent(text="partial"),
            ErrorEvent(message="boom", code="agent_error"),
        ]
    )
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input()
    yielded = await _drain(stage, inp)
    # ErrorEvent is NOT yielded; the stream continues without yielding it.
    kinds = [type(e).__name__ for e in yielded]
    assert kinds == ["TextDeltaEvent"]
    assert inp.state.pending_error_event is not None
    assert inp.state.pending_error_event.code == "agent_error"
    assert inp.state.error_message == "boom"


@pytest.mark.asyncio
async def test_outer_stage_propagates_agent_run_exception() -> None:
    agent_run = _RecordingAgentRun(
        events=[TextDeltaEvent(text="partial")],
        raises=RuntimeError,
    )
    stage, _ = _make_stage(agent_run=agent_run)
    inp = _make_input()
    with pytest.raises(RuntimeError):
        await _drain(stage, inp)
    assert inp.state.final_text_parts == ["partial"]


@pytest.mark.asyncio
async def test_outer_stage_empty_stream_still_notifies() -> None:
    agent_run = _RecordingAgentRun(events=[])
    stage, recs = _make_stage(agent_run=agent_run)
    inp = _make_input(sync_manager=object())
    yielded = await _drain(stage, inp)
    assert yielded == []
    assert len(recs["memory_sync_notify"].calls) == 1


def test_stage_name() -> None:
    assert StreamConsumerStage.name == "stream_consumer_stage"


def test_turn_context_surface_kind_defaults_to_unknown() -> None:
    """PR3: surface_kind is "unknown" unless gateway/CLI/channel sets it."""
    from agentos.engine.pipeline import TurnContext

    # TurnContext requires: message, session_key, config, provider, model,
    # tool_defs, system_prompt — check the actual signature in pipeline.py
    # if this construction fails; pass minimal-but-valid args.
    ctx = TurnContext(
        message="hi",
        session_key="S",
        config=None,
        provider=None,
        model="",
        tool_defs=[],
        system_prompt="",
    )
    assert ctx.surface_kind == "unknown"


@pytest.mark.asyncio
async def test_closing_the_stage_closes_the_agent_stream_at_once() -> None:
    # A consumer that stops reading (the harness's replay ``break``) closes the
    # stage; the agent's own ``finally`` must run then, not at garbage collection.
    closed: list[str] = []

    class _AgentRun:
        def run_turn(self, _agent: Any, **_kwargs: Any) -> AsyncIterator[Any]:
            async def _iter() -> AsyncIterator[Any]:
                try:
                    yield TextDeltaEvent(text="one")
                    yield TextDeltaEvent(text="two")
                finally:
                    closed.append("agent")

            return _iter()

    stage, _recs = _make_stage(agent_run=_AgentRun())
    events = stage.run(_make_input())
    assert isinstance(await events.__anext__(), TextDeltaEvent)

    await events.aclose()

    assert closed == ["agent"]
