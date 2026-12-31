"""memory_save on a note that is not UTF-8 text tells the model which file and why."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agentos.tool_boundary import ToolCall
from agentos.tools.builtin.memory_tools import create_memory_tools
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import CallerKind, ToolContext


class _Store:
    def __init__(self) -> None:
        self.indexed: list[str] = []

    async def index_file(self, *, path: str, content: str, source: Any) -> int:
        self.indexed.append(path)
        return 1

    async def total_size(self) -> int:
        return 0


@pytest.mark.parametrize("mode", ["append", "replace"])
@pytest.mark.parametrize("encoding", ["cp1252", "utf-16"])
async def test_the_model_is_told_the_note_is_not_utf8_text(
    tmp_path: Path, mode: str, encoding: str
) -> None:
    data = "the caf\u00e9 opens at nine\n".encode(encoding)
    note = tmp_path / "memory" / "places.md"
    note.parent.mkdir()
    note.write_bytes(data)
    registry, store = ToolRegistry(), _Store()
    create_memory_tools(
        stores=cast(Any, store),
        retrievers=cast(Any, SimpleNamespace()),
        memory_dir=str(tmp_path / "memory"),
        registry=registry,
        memory_source="workspace",
    )
    ctx = ToolContext(
        caller_kind=CallerKind.CLI,
        channel_kind="cli",
        channel_id="cli:test",
        session_key="agent:main:webchat:cafe0001",
        workspace_dir=str(tmp_path),
        surfaced_tools={"memory_save"},
    )
    arguments = {"path": "memory/places.md", "content": "closed on Monday", "mode": mode}

    result = await build_tool_handler(registry, ctx)(
        ToolCall(tool_use_id="s", tool_name="memory_save", arguments=arguments)
    )

    assert result.is_error
    assert json.loads(result.content)["user_message"] == (
        "Cannot save to memory/places.md: it is not valid UTF-8 text. Nothing was written."
    )
    assert note.read_bytes() == data
    assert store.indexed == []
