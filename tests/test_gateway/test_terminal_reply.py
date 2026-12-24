from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentos.session.models import AgentTaskStatus
from agentos.session.terminal_reply import build_terminal_reply, sanitize_agent_error

RAW_INTERNAL_STRINGS = (
    "Gateway task timeout",
    "Stream idle for more than",
    "Context overflow is in the current turn",
    "current_turn_context_exhausted",
    "Provider output limit reached before completion",
)


@pytest.mark.parametrize(
    ("payload", "expected_fragment"),
    [
        (
            {
                "status": "timeout",
                "terminal_reason": "timeout",
                "error_class": "TimeoutError",
                "error_message": "Gateway task timeout: Stream idle for more than 60s",
            },
            "timed out",
        ),
        (
            {
                "status": "failed",
                "terminal_reason": "error",
                "error_class": "RuntimeError",
                "error_message": "boom",
            },
            "failed",
        ),
        (
            {
                "status": "abandoned",
                "terminal_reason": "shutdown_timeout",
            },
            "stopped",
        ),
        (
            {
                "status": "cancelled",
                "terminal_reason": "cancelled",
            },
            "cancelled",
        ),
        (
            {
                "status": "failed",
                "terminal_reason": "provider_request_budget_exhausted",
                "error_class": "provider_request_budget_exhausted",
                "error_message": '{"fallback_reason":"provider_request_budget_exhausted"}',
            },
            "automatic context compaction",
        ),
        (
            {
                "status": "failed",
                "terminal_reason": "error",
                "error_class": "current_turn_context_exhausted",
                "error_message": (
                    "Context overflow is in the current turn's recent tool calls "
                    "or reasoning tail; history compaction cannot reduce it."
                ),
            },
            "too large",
        ),
        (
            {
                "status": "failed",
                "terminal_reason": "provider_request_too_large",
                "error_class": "provider_request_too_large",
                "error_message": "provider request too large",
            },
            "too large",
        ),
        (
            {
                "status": "failed",
                "terminal_message": (
                    "Context overflow is in the current turn's recent tool calls "
                    "or reasoning tail; history compaction cannot reduce it."
                ),
            },
            "too large",
        ),
        (
            {
                "status": "failed",
                "terminal_reason": "output_truncated",
                "error_class": "provider_output_truncated",
                "error_message": "Provider output limit reached before completion",
            },
            "output limit",
        ),
    ],
)
def test_build_terminal_reply_returns_user_readable_messages(
    payload: dict[str, Any],
    expected_fragment: str,
) -> None:
    message = build_terminal_reply(payload)

    assert message
    assert expected_fragment in message.lower()
    assert not message.startswith("terminal_reason=")
    for raw in RAW_INTERNAL_STRINGS:
        assert raw not in message


def test_build_terminal_reply_accepts_agent_task_record_like_objects() -> None:
    record = SimpleNamespace(
        status=AgentTaskStatus.TIMEOUT,
        terminal_reason="timeout",
        error_class="TimeoutError",
        error_message="Gateway task timeout: Stream idle for more than 120s",
    )

    message = build_terminal_reply(record, surface="terminal", locale="en")

    assert "timed out" in message.lower()
    for raw in RAW_INTERNAL_STRINGS:
        assert raw not in message


def test_sanitize_agent_error_rewrites_raw_provider_output_limit_message() -> None:
    error_class, message = sanitize_agent_error(
        "Provider output limit reached before completion",
        fallback_error_class="provider_output_truncated",
    )

    assert error_class == "provider_output_truncated"
    assert "output limit" in message.lower()
    assert "Provider output limit reached before completion" not in message


def test_sanitize_agent_error_rewrites_raw_iteration_timeout_message() -> None:
    error_class, message = sanitize_agent_error(
        "Iteration 1 exceeded iteration_timeout",
        fallback_error_class="iteration_timeout",
    )

    assert error_class == "iteration_timeout"
    assert "timed out" in message.lower()
    assert "Iteration 1 exceeded iteration_timeout" not in message


def test_a_request_hook_veto_carries_the_hooks_reason() -> None:
    # A request hook (a spend gate, a policy check) refusing the request is a
    # deliberate stop: the reply is the hook's reason, not generic failure text.
    payload = {
        "status": "failed",
        "terminal_reason": "error",
        "error_class": "request_vetoed",
        "error_message": "The daily spend limit is reached.",
    }

    assert build_terminal_reply(payload) == "The daily spend limit is reached."
    assert sanitize_agent_error(payload) == ("request_vetoed", "The daily spend limit is reached.")


def test_a_request_hook_veto_without_a_reason_still_names_the_hook() -> None:
    payload = {"status": "failed", "terminal_reason": "error", "error_class": "request_vetoed"}

    assert (
        build_terminal_reply(payload) == "A request hook stopped the task before it could finish."
    )


def test_a_blocked_task_carries_the_hooks_reason_and_never_reads_as_failed() -> None:
    reason = "The daily spend limit is reached."
    payload = {
        "status": "blocked",
        "terminal_reason": "request_vetoed",
        "error_class": "request_vetoed",
        "error_message": reason,
    }

    assert build_terminal_reply(payload) == reason
    # A row that kept only its status still does not read as a failure.
    for bare in ({"status": "blocked"}, {"terminal_reason": "request_vetoed"}):
        assert build_terminal_reply(bare) == (
            "A request hook stopped the task before it could finish."
        )


def test_a_spend_budget_stop_keeps_its_message_as_written() -> None:
    payload = {
        "status": "failed",
        "terminal_reason": "error",
        "error_class": "budget_exceeded",
        "error_message": "Daily spend budget of $5.00 for agent Ops is reached.",
    }

    assert build_terminal_reply(payload) == "Daily spend budget of $5.00 for agent Ops is reached."
