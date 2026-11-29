"""Event parsers, fed hand-written streams in each CLI's output format."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentos.provider.cli.backend import (
    SessionStarted,
    StepUsage,
    TextChunk,
    ThinkingChunk,
    ToolAnnounce,
    TurnFailed,
    TurnFinished,
    classify_cli_error,
)
from agentos.provider.cli.claude import ClaudeStreamParser
from agentos.provider.cli.codex import CodexJsonParser

STREAMS = Path(__file__).with_name("streams")


def _parse(parser: Any, name: str) -> list[Any]:
    events: list[Any] = []
    for line in (STREAMS / name).read_text(encoding="utf-8").splitlines():
        events.extend(parser.feed(json.loads(line)))
    return events


def _of(events: list[Any], kind: type) -> list[Any]:
    return [event for event in events if isinstance(event, kind)]


def test_claude_stream_with_tool_calls() -> None:
    events = _parse(ClaudeStreamParser(), "claude_tool_turn.jsonl")

    assert _of(events, SessionStarted) == [
        SessionStarted(native_id="11111111-1111-4111-8111-111111111111")
    ]
    assert [e.text for e in _of(events, ThinkingChunk)] == ["Need the lookup tool."]
    # Deltas only: the assistant snapshots repeat them and are skipped, and
    # the sub-agent's stream is not the conversation's.
    assert "".join(e.text for e in _of(events, TextChunk)) == "Let me check.Done."
    assert [e.new_block for e in _of(events, TextChunk)] == [True, False, True]
    # Announced once the message is complete, with the CLI's own ids.
    assert _of(events, ToolAnnounce) == [
        ToolAnnounce(native_id="toolu_one"),
        ToolAnnounce(native_id="toolu_two"),
    ]
    first_announce = events.index(ToolAnnounce(native_id="toolu_one"))
    assert isinstance(events[first_announce - 1], StepUsage)

    first, second = _of(events, StepUsage)
    assert (first.input_tokens, first.cached_tokens, first.cache_write_tokens) == (543, 500, 40)
    assert (first.output_tokens, first.reasoning_tokens) == (60, 12)
    assert (second.input_tokens, second.output_tokens) == (562, 5)
    assert first.model == "claude-test-1"

    (finished,) = _of(events, TurnFinished)
    assert finished.native_id == "11111111-1111-4111-8111-111111111111"
    # Per-response usage was already reported: the total is not added again.
    assert finished.usage is None


def test_claude_without_partial_messages_falls_back_to_snapshots() -> None:
    parser = ClaudeStreamParser()
    events = parser.feed(
        {
            "type": "assistant",
            "message": {
                "id": "msg_x",
                "content": [
                    {"type": "thinking", "thinking": "hm"},
                    {"type": "text", "text": "whole answer"},
                    {"type": "tool_use", "id": "toolu_x", "name": "mcp__agentos__t", "input": {}},
                ],
            },
        }
    )
    events += parser.feed(
        {
            "type": "result",
            "is_error": False,
            "stop_reason": "end_turn",
            "session_id": "s",
            "usage": {"input_tokens": 4, "cache_read_input_tokens": 6, "output_tokens": 9},
        }
    )

    assert events[:3] == [
        ThinkingChunk(text="hm"),
        TextChunk(text="whole answer", new_block=True),
        ToolAnnounce(native_id="toolu_x"),
    ]
    assert events[3].usage == StepUsage(input_tokens=10, output_tokens=9, cached_tokens=6)


def test_claude_error_result_is_a_classified_failure() -> None:
    parser = ClaudeStreamParser()
    (failed,) = parser.feed(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": "Invalid API key · Please run /login",
        }
    )
    assert failed == TurnFailed(
        message="Invalid API key · Please run /login", code="cli_not_logged_in"
    )

    (bare,) = ClaudeStreamParser().feed(
        {"type": "result", "subtype": "error_during_execution", "is_error": True}
    )
    assert bare.message == "error_during_execution"


def test_codex_json_with_tool_calls() -> None:
    parser = CodexJsonParser()
    events = _parse(parser, "codex_tool_turn.jsonl")

    assert _of(events, SessionStarted) == [
        SessionStarted(native_id="22222222-2222-7222-8222-222222222222")
    ]
    assert [e.text.strip() for e in _of(events, ThinkingChunk)] == ["Need the lookup tool."]
    # Whole messages, each its own block; a repeated completion is not doubled.
    assert _of(events, TextChunk) == [
        TextChunk(text="Let me check.", new_block=True),
        TextChunk(text="Done.", new_block=True),
    ]
    # Only the AgentOS bridge's calls are announced: by name and arguments,
    # because Codex gives the bridge request no id.
    assert _of(events, ToolAnnounce) == [ToolAnnounce(name="lookup", arguments={"q": "a"})]
    (finished,) = _of(events, TurnFinished)
    assert finished.usage == StepUsage(
        input_tokens=9000, output_tokens=180, cached_tokens=7000, reasoning_tokens=40
    )
    assert finished.native_id == "22222222-2222-7222-8222-222222222222"
    # A retried stream error is not a failure, but is kept in case the turn dies.
    assert not _of(events, TurnFailed)
    assert parser.last_error == "stream error: retrying 1/5"


def test_codex_turn_failed() -> None:
    parser = CodexJsonParser()
    parser.feed({"type": "error", "message": "You've hit your usage limit."})
    (failed,) = parser.feed({"type": "turn.failed", "error": {}})

    assert failed == TurnFailed(message="You've hit your usage limit.", code="cli_usage_limit")


def test_parsers_ignore_unknown_and_malformed_events() -> None:
    for parser in (ClaudeStreamParser(), CodexJsonParser()):
        assert parser.feed({}) == []
        assert parser.feed({"type": "something_new", "payload": [1, 2]}) == []
        assert parser.feed({"type": "stream_event", "event": "nope"}) == []
        assert parser.feed({"type": "item.completed", "item": None}) == []
        assert parser.feed({"type": "assistant", "message": {"content": "text"}}) == []


def test_error_text_classification() -> None:
    assert classify_cli_error("Not logged in. Run codex login") == "cli_not_logged_in"
    assert classify_cli_error("OAuth token has expired") == "cli_not_logged_in"
    assert classify_cli_error("Claude usage limit reached|1796511600") == "cli_usage_limit"
    assert classify_cli_error("429 Too Many Requests") == "cli_usage_limit"
    missing = "The model `x` does not exist or you do not have access to it"
    assert classify_cli_error(missing) == "cli_model_not_found"
    assert classify_cli_error("API Error: 401 token rejected") == "cli_not_logged_in"
    # A status code is matched as a number, not as digits inside one.
    assert classify_cli_error("processed 14291 tokens, then crashed") == "cli_error"
    assert classify_cli_error("API Error: 529 Overloaded") == "cli_overloaded"
    assert classify_cli_error("something else broke") == "cli_error"
    assert classify_cli_error("") == "cli_error"
