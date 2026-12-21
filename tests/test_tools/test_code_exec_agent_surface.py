"""``execute_code`` runs the agent's code inside an exec window, like a shell does.

Before, it ran a host interpreter with no window and no token: a connection
the code opened to the gateway was ``unbound`` (approvals accepted it) and the
operator file, if the code got hold of it, was honoured.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.tools.builtin import code_exec
from agentos.tools.types import CallerKind, ToolContext, current_tool_context


@pytest.mark.asyncio
async def test_execute_code_holds_an_exec_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    surface = get_agent_surface()
    surface.reset()
    file_secret = surface.ensure_operator_file(tmp_path / "home").read_text().strip()
    host_runtime = SimpleNamespace(
        effective=SimpleNamespace(sandbox_enabled=False), workspace=tmp_path
    )
    monkeypatch.setattr(code_exec, "get_runtime", lambda: host_runtime)
    seen: list[Any] = []

    def _reader(data: bytes) -> asyncio.StreamReader:
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        reader.feed_eof()
        return reader

    class _Proc:
        returncode = 0

        def __init__(self) -> None:
            self.stdout = _reader(b"ok\n")
            self.stderr = _reader(b"")

        async def wait(self) -> int:
            return 0

    from agentos.gateway.agent_surface import AGENT_TOKEN_ENV

    minted: list[Any] = []

    async def fake_exec(*_args: Any, **kwargs: Any) -> _Proc:
        # What a connection the code opens right now would be bound as.
        seen.append(surface.bind({}))
        seen.append(surface.bind({"operatorSecret": file_secret}))
        minted.append(surface.resolve_token((kwargs.get("env") or {}).get(AGENT_TOKEN_ENV)))
        return _Proc()

    monkeypatch.setattr(code_exec.asyncio, "create_subprocess_exec", fake_exec)
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            session_key="agent:main:code",
            workspace_dir=str(tmp_path / "ws"),
            elevated="bypass",
        )
    )
    try:
        out = await code_exec.execute_code("print('ok')")
    finally:
        current_tool_context.reset(token)
        assert surface.active_windows() == 0
        surface.reset()
    assert '"exit_code": 0' in out
    # Without its token, a connection is the agent's and names no session.
    window = AgentBinding(via="window", session_key=None)
    assert seen == [window, window]
    # The code itself (and the CLI it may start) holds a token minted for this
    # session, as an exec_command shell does.
    assert [b.session_key if b else None for b in minted] == ["agent:main:code"]
