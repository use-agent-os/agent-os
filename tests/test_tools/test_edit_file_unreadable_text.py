"""edit_file on a file that is not UTF-8 text tells the model which file and why."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tool_boundary import ToolCall
from agentos.tools import get_default_registry
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.types import CallerKind, ToolContext


@pytest.fixture(autouse=True)
def _runtime(tmp_path: Path) -> Iterator[None]:
    configure_runtime(
        SandboxSettings(sandbox=False, security_grading=False, allow_legacy_mode=True),
        workspace=tmp_path,
    )
    yield
    reset_runtime()


async def test_the_model_is_told_the_file_is_not_utf8_text(tmp_path: Path) -> None:
    # read_file shows the first lines and does not decode the rest.
    data = b"plain\n" * 3000 + b"caf\xe9\n"
    target = tmp_path / "legacy.txt"
    target.write_bytes(data)
    ctx = ToolContext(
        caller_kind=CallerKind.CLI,
        channel_kind="cli",
        channel_id="cli:test",
        session_key="agent:main:webchat:cafe0001",
        workspace_dir=str(tmp_path),
    )
    handler = build_tool_handler(get_default_registry(), ctx)
    read = ToolCall(tool_use_id="r", tool_name="read_file", arguments={"path": "legacy.txt"})
    assert not (await handler(read)).is_error

    edit = {"path": "legacy.txt", "old_text": "caf", "new_text": "tea"}
    result = await handler(ToolCall(tool_use_id="e", tool_name="edit_file", arguments=edit))

    assert result.is_error
    envelope = json.loads(result.content)
    assert envelope["user_message"] == (
        "Cannot edit legacy.txt: it is not valid UTF-8 text. Nothing was written."
    )
    assert envelope["retry_allowed"] is False
    assert target.read_bytes() == data
