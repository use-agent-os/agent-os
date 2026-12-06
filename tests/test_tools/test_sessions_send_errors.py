from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agentos.engine.types import ToolCall
from agentos.tools.builtin import sessions as sessions_tools
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import ToolSpec


class _SessionManager:
    def __init__(self, *, status: str = "done", lifecycle: str = "open") -> None:
        self.status = status
        self.lifecycle = lifecycle

    async def get_session(self, session_key: str) -> object:
        return SimpleNamespace(
            session_key=session_key, status=self.status, lifecycle=self.lifecycle
        )


class _Runtime:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, session_key: str, message: str, provenance=None, *, authority=None):
        self.sent.append((session_key, message))
        return SimpleNamespace(task_id="task-1")


async def _send(session_key: str = "agent:main:subagent:done"):
    handler = build_tool_handler(_sessions_send_registry())
    return await handler(
        ToolCall(
            tool_use_id="tc-sessions-send",
            tool_name="sessions_send",
            arguments={"session_key": session_key, "message": "hello"},
        )
    )


def _sessions_send_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="sessions_send",
            description="send",
            parameters={
                "session_key": {"type": "string"},
                "message": {"type": "string"},
            },
            required=["session_key", "message"],
        ),
        sessions_tools.sessions_send,
    )
    return registry


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["running", "done", "failed", "timeout", "killed"])
async def test_sessions_send_reaches_an_open_session_however_its_last_run_ended(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """``status`` is how the latest run ended: a chat is ``done`` after every reply."""
    runtime = _Runtime()
    monkeypatch.setattr(sessions_tools, "_session_manager", _SessionManager(status=status))
    monkeypatch.setattr(sessions_tools, "_task_runtime", runtime)

    result = await _send()

    assert result.is_error is False, result.content
    assert json.loads(result.content) == {
        "status": "queued",
        "session_key": "agent:main:subagent:done",
        "task_id": "task-1",
    }
    assert runtime.sent == [("agent:main:subagent:done", "hello")]


@pytest.mark.asyncio
@pytest.mark.parametrize("lifecycle", ["archived", "closed"])
async def test_sessions_send_to_a_session_that_is_not_open_is_user_actionable(
    monkeypatch: pytest.MonkeyPatch, lifecycle: str
) -> None:
    runtime = _Runtime()
    monkeypatch.setattr(sessions_tools, "_session_manager", _SessionManager(lifecycle=lifecycle))
    monkeypatch.setattr(sessions_tools, "_task_runtime", runtime)

    result = await _send()

    assert result.is_error is True
    payload = json.loads(result.content)
    assert payload["error_class"] == "SafeToolError"
    assert f"is {lifecycle} and takes no new messages" in payload["user_message"]
    assert "internal error" not in payload["user_message"]
    assert runtime.sent == []
