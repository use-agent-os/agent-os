"""Issue #2888 (with #2889, #2890, #2891): authored tool refusals reached the model as
"The tool received an invalid argument".

The failure envelope forwards a message only for ``SafeToolUserMessage``
subclasses -- exception text may carry secrets, so anything else is replaced
by a generic line. Three tools raised a plain ``ValueError`` whose text was
authored for the model to act on, and lost it: ``edit_file``'s closest-match
hint and ambiguous line numbers, ``grep_search``'s regex diagnostic, and
``web_fetch``'s "Cannot resolve hostname".

Every test here drives the tool through the public dispatch path
(``build_tool_handler`` -> ``finalize``), the way the model receives it.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest

from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tool_boundary import ToolCall
from agentos.tools import get_default_registry
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.types import CallerKind, ToolContext

SESSION_KEY = "agent:main:webchat:cafe0001"


@pytest.fixture(autouse=True)
def _runtime(tmp_path: Path):
    """``sandbox=False`` so the ``@sandboxed`` gate runs handlers inline instead
    of refusing fail-closed, as ``test_git_diff_revision`` does."""
    configure_runtime(
        SandboxSettings(sandbox=False, security_grading=False, allow_legacy_mode=True),
        workspace=tmp_path,
    )
    try:
        yield
    finally:
        reset_runtime()


def _call(tool_name: str, arguments: dict[str, Any]) -> ToolCall:
    return ToolCall(tool_use_id=f"{tool_name}-1", tool_name=tool_name, arguments=arguments)


async def _failure(ctx: ToolContext, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Dispatch the call and return the failure envelope the model would read."""
    handler = build_tool_handler(get_default_registry(), ctx)
    result = await handler(_call(tool_name, arguments))
    assert result.is_error is True, result.content
    envelope = json.loads(result.content)
    assert envelope["status"] == "error"
    assert envelope["tool"] == tool_name
    return envelope


async def _read(ctx: ToolContext, path: str) -> None:
    """Read *path* as the model would: edit_file refuses a file the session has not read."""
    handler = build_tool_handler(get_default_registry(), ctx)
    result = await handler(_call("read_file", {"path": path}))
    assert result.is_error is False, result.content


def _workspace_ctx(workspace: Path) -> ToolContext:
    return ToolContext(
        caller_kind=CallerKind.CLI,
        channel_kind="cli",
        channel_id="cli:test",
        session_key=SESSION_KEY,
        workspace_dir=str(workspace),
    )


# ── edit_file (#2888) ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_edit_file_closest_match_hint_reaches_the_model(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    target.write_text("def calculate_total(items):\n    return 0\n", encoding="utf-8")

    await _read(_workspace_ctx(tmp_path), "sample.py")
    envelope = await _failure(
        _workspace_ctx(tmp_path),
        "edit_file",
        {
            "path": "sample.py",
            "old_text": "def calculate_grand_totals(a, b, c, d):\n",
            "new_text": "x",
        },
    )

    assert "old_text not found in sample.py" in envelope["user_message"]
    assert "Closest match: line 1" in envelope["user_message"]
    assert "calculate_total" in envelope["user_message"]
    assert "invalid argument" not in envelope["user_message"]
    assert target.read_text(encoding="utf-8") == "def calculate_total(items):\n    return 0\n"


@pytest.mark.asyncio
async def test_edit_file_ambiguous_line_numbers_reach_the_model(tmp_path: Path) -> None:
    (tmp_path / "dup.py").write_text("x = 1\ny = 0\nx = 1\n", encoding="utf-8")

    await _read(_workspace_ctx(tmp_path), "dup.py")
    envelope = await _failure(
        _workspace_ctx(tmp_path),
        "edit_file",
        {"path": "dup.py", "old_text": "x = 1", "new_text": "x = 2"},
    )

    assert "matches 2 locations in dup.py" in envelope["user_message"]
    assert "lines 1, 3" in envelope["user_message"]


@pytest.mark.asyncio
async def test_edit_file_hint_is_still_redacted_on_the_way_out(tmp_path: Path) -> None:
    """The closest-match hint quotes file lines; it must keep the file-read mask."""
    secret = "sk-proj-" + "A" * 24
    (tmp_path / "config.py").write_text(f'OPENAI_API_KEY = "{secret}"\n', encoding="utf-8")

    await _read(_workspace_ctx(tmp_path), "config.py")
    envelope = await _failure(
        _workspace_ctx(tmp_path),
        "edit_file",
        {"path": "config.py", "old_text": 'OPENAI_API_KEY = "sk-proj-ZZZZ"\n', "new_text": "x"},
    )

    assert "old_text not found" in envelope["user_message"]
    assert secret not in envelope["user_message"]


# ── grep_search (#2890) ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_grep_search_regex_diagnostic_reaches_the_model(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")

    envelope = await _failure(
        _workspace_ctx(tmp_path),
        "grep_search",
        {"pattern": "(unclosed", "path": "."},
    )

    assert envelope["user_message"].startswith("Invalid regex pattern:")
    assert "missing )" in envelope["user_message"]
    assert "invalid argument" not in envelope["user_message"]


# ── web_fetch (#2891) ──────────────────────────────────────────────────────


def _agent_ctx() -> ToolContext:
    return ToolContext(caller_kind=CallerKind.AGENT, session_key=SESSION_KEY, agent_id="main")


@pytest.mark.asyncio
async def test_web_fetch_unresolvable_host_is_a_fetch_failure_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_such_host(*_args: Any, **_kwargs: Any) -> list[Any]:
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", _no_such_host)
    handler = build_tool_handler(get_default_registry(), _agent_ctx())

    result = await handler(
        _call("web_fetch", {"url": "https://nonexistent.invalid/page", "extract_mode": "text"})
    )

    assert result.is_error is False, result.content
    payload = json.loads(result.content)
    assert payload["status"] == 0
    assert payload["error"] == "Cannot resolve hostname: nonexistent.invalid"
    assert payload["url"] == "https://nonexistent.invalid/page"
    assert payload["extract_mode"] == "text"
    assert payload["text"] == ""


@pytest.mark.asyncio
async def test_web_fetch_policy_refusals_still_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blocked destination is a refusal, not an unreachable URL: it keeps its
    SSRFBlockedError and the envelope's policy message."""
    envelope = await _failure(_agent_ctx(), "web_fetch", {"url": "http://169.254.169.254/"})

    assert envelope["error_class"] == "SSRFBlockedError"
    assert "network safety policy" in envelope["user_message"]


@pytest.mark.asyncio
async def test_web_fetch_scheme_refusal_still_raises() -> None:
    envelope = await _failure(_agent_ctx(), "web_fetch", {"url": "ftp://example.com/x"})

    assert envelope["error_class"] == "UnsupportedURLSchemeError"
    assert "http://" in envelope["user_message"]
