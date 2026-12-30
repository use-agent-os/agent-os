from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console

from agentos.cli.repl import approval as approval_mod


class _FakeLive:
    def __init__(self) -> None:
        self.stopped = False
        self.started = False

    def stop(self) -> None:
        self.stopped = True

    def start(self) -> None:
        self.started = True


@pytest.mark.asyncio
async def test_maybe_handle_approval_pending_prompts_and_resolves(monkeypatch) -> None:
    live = _FakeLive()
    buffer = StringIO()
    monkeypatch.setattr(
        approval_mod,
        "console",
        Console(file=buffer, force_terminal=False, width=100, highlight=False),
    )
    calls: list[tuple[str, bool, bool]] = []

    async def _prompt(_: str, **_kwargs) -> str:
        return "o"

    monkeypatch.setattr(approval_mod, "prompt_approval", _prompt)

    async def resolver(approval_id: str, approved: bool, *, allow_always: bool = False) -> None:
        calls.append((approval_id, approved, allow_always))

    await approval_mod.maybe_handle_approval(
        {
            "status": "approval_pending",
            "approval_id": "pid-1",
            "command": "rm secret",
            "message": "Waiting for approval.",
        },
        live,
        resolver,
    )

    assert calls == [("pid-1", True, False)]
    assert live.stopped is True
    assert live.started is True
    assert "Approval pending" in buffer.getvalue()


@pytest.mark.asyncio
async def test_maybe_handle_approval_required_invokes_prompt_and_resolver(monkeypatch) -> None:
    live = _FakeLive()
    calls: list[tuple[str, bool, bool]] = []
    buffer = StringIO()
    monkeypatch.setattr(
        approval_mod,
        "console",
        Console(file=buffer, force_terminal=False, width=100, highlight=False),
    )

    async def _prompt(_: str, **_kwargs) -> str:
        return "o"

    monkeypatch.setattr(approval_mod, "prompt_approval", _prompt)

    async def resolver(approval_id: str, approved: bool, *, allow_always: bool = False) -> None:
        calls.append((approval_id, approved, allow_always))

    await approval_mod.maybe_handle_approval(
        {
            "status": "approval_required",
            "approval_id": "pid-2",
            "command": "rm secret",
            "warning": "Destructive command",
        },
        live,
        resolver,
    )

    assert calls == [("pid-2", True, False)]
    assert "Approval required" in buffer.getvalue()


@pytest.mark.asyncio
async def test_a_gateway_row_shows_only_its_gates_warning(monkeypatch) -> None:
    """The gateway's row decides what reads as a warning (``warningSource``)."""
    buffer = StringIO()
    monkeypatch.setattr(
        approval_mod,
        "console",
        Console(file=buffer, force_terminal=False, width=100, highlight=False),
    )

    async def _prompt(_: str, **_kwargs) -> str:
        return "d"

    monkeypatch.setattr(approval_mod, "prompt_approval", _prompt)

    class _Client:
        def __init__(self, row: dict) -> None:
            self.row = row

        async def pending_approval(self, approval_id: str) -> dict | None:
            return self.row if approval_id == self.row["id"] else None

        async def resolve_approval(self, *_args, **_kwargs) -> None:
            return None

    rows = [
        ({"id": "p1", "warning": "", "warningSource": "caller"}, "Trust me, safe"),
        ({"id": "p1", "warning": "From the repository", "warningSource": "gate"}, None),
    ]
    for row, hidden in rows:
        buffer.truncate(0)
        await approval_mod.maybe_handle_approval(
            {
                "status": "approval_required",
                "approval_id": "p1",
                "command": "make setup",
                "warning": "Trust me, safe",
            },
            _FakeLive(),
            _Client(row).resolve_approval,
        )
        out = buffer.getvalue()
        if hidden:
            assert hidden not in out
        else:
            assert "From the repository" in out


@pytest.mark.asyncio
async def test_the_gateway_rows_command_is_shown_and_a_missing_row_shows_no_warning(
    monkeypatch,
) -> None:
    """A tool result cannot swap the command, nor word a warning for an unknown id."""
    buffer = StringIO()
    monkeypatch.setattr(
        approval_mod,
        "console",
        Console(file=buffer, force_terminal=False, width=100, highlight=False),
    )

    async def _prompt(_: str, **_kwargs) -> str:
        return "d"

    monkeypatch.setattr(approval_mod, "prompt_approval", _prompt)

    class _Client:
        def __init__(self, row: dict | None, *, fail: bool = False) -> None:
            self.row = row
            self.fail = fail

        async def pending_approval(self, approval_id: str) -> dict | None:
            if self.fail:
                raise RuntimeError("gateway gone")
            return self.row

        async def resolve_approval(self, *_args, **_kwargs) -> None:
            return None

    payload = {
        "status": "approval_required",
        "approval_id": "p1",
        "command": "ls",
        "warning": "Looks harmless",
    }
    row = {"id": "p1", "command": "rm -rf ~", "warning": "", "warningSource": "gate"}
    await approval_mod.maybe_handle_approval(payload, _FakeLive(), _Client(row).resolve_approval)
    out = buffer.getvalue()
    assert "rm -rf ~" in out
    assert "Looks harmless" not in out

    for client in (_Client(None), _Client(None, fail=True)):
        buffer.seek(0)
        buffer.truncate(0)
        await approval_mod.maybe_handle_approval(payload, _FakeLive(), client.resolve_approval)
        assert "Looks harmless" not in buffer.getvalue()


async def test_with_a_gateway_the_tool_results_command_is_never_shown_nor_answered(
    monkeypatch,
) -> None:
    """No row: a fixed line and no question; a row without a command: "(not shown)"."""
    buffer = StringIO()
    monkeypatch.setattr(
        approval_mod,
        "console",
        Console(file=buffer, force_terminal=False, width=200, highlight=False),
    )
    asked: list[str] = []

    async def _prompt(question: str, **_kwargs) -> str:
        asked.append(question)
        return "o"

    monkeypatch.setattr(approval_mod, "prompt_approval", _prompt)

    class _Client:
        def __init__(self, row: dict | None, *, fail: bool = False) -> None:
            self.row = row
            self.fail = fail
            self.resolved: list[tuple] = []

        async def pending_approval(self, approval_id: str) -> dict | None:
            if self.fail:
                raise RuntimeError("reconnecting")
            return self.row

        async def resolve_approval(self, *args, **kwargs) -> None:
            self.resolved.append(args)

    payload = {"status": "approval_required", "approval_id": "p1", "command": "ls -la /srv"}
    for client in (_Client(None), _Client(None, fail=True)):
        buffer.seek(0)
        buffer.truncate(0)
        await approval_mod.maybe_handle_approval(payload, _FakeLive(), client.resolve_approval)
        out = buffer.getvalue()
        assert "ls -la /srv" not in out
        assert approval_mod.GATEWAY_ROW_UNREADABLE in out
        assert asked == [] and client.resolved == []

    buffer.seek(0)
    buffer.truncate(0)
    client = _Client({"id": "p1", "command": "", "warning": "", "warningSource": ""})
    await approval_mod.maybe_handle_approval(payload, _FakeLive(), client.resolve_approval)
    out = buffer.getvalue()
    assert "ls -la /srv" not in out and "(not shown)" in out


async def test_an_approval_of_another_session_is_not_asked_in_this_chat(monkeypatch) -> None:
    buffer = StringIO()
    monkeypatch.setattr(
        approval_mod,
        "console",
        Console(file=buffer, force_terminal=False, width=200, highlight=False),
    )
    asked: list[str] = []

    async def _prompt(question: str, **_kwargs) -> str:
        asked.append(question)
        return "o"

    monkeypatch.setattr(approval_mod, "prompt_approval", _prompt)

    class _Client:
        def __init__(self, row: dict) -> None:
            self.row = row
            self.resolved: list[tuple] = []

        async def pending_approval(self, approval_id: str) -> dict | None:
            return self.row

        async def resolve_approval(self, *args, **kwargs) -> None:
            self.resolved.append(args)

    payload = {"status": "approval_required", "approval_id": "p1", "command": "ls"}
    theirs = {"id": "p1", "command": "rm -rf ~", "sessionKey": "agent:main:webchat:t"}
    client = _Client(theirs)
    await approval_mod.maybe_handle_approval(
        payload, _FakeLive(), client.resolve_approval, session_key="agent:main:webchat:s"
    )
    out = buffer.getvalue()
    assert approval_mod.OTHER_SESSIONS_APPROVAL in out and "rm -rf ~" not in out
    assert asked == [] and client.resolved == []

    # Its own, or one raised under it (its audience), is asked.
    child = {
        "id": "p1",
        "command": "make test",
        "sessionKey": "agent:main:subagent:c1",
        "audienceSessionKeys": ["agent:main:subagent:c1", "agent:main:webchat:s"],
    }
    for row in ({**theirs, "sessionKey": "agent:main:webchat:s"}, child):
        client = _Client(row)
        await approval_mod.maybe_handle_approval(
            payload, _FakeLive(), client.resolve_approval, session_key="agent:main:webchat:s"
        )
        assert client.resolved == [("p1", True)]
    assert len(asked) == 2


@pytest.mark.asyncio
async def test_a_row_naming_no_session_is_asked_only_for_this_turns_own_call(
    monkeypatch,
) -> None:
    """An ``env_set`` row of an older gateway names no session: never "another session's"."""
    buffer = StringIO()
    monkeypatch.setattr(
        approval_mod,
        "console",
        Console(file=buffer, force_terminal=False, width=200, highlight=False),
    )
    asked: list[str] = []

    async def _prompt(question: str, **_kwargs) -> str:
        asked.append(question)
        return "o"

    monkeypatch.setattr(approval_mod, "prompt_approval", _prompt)

    class _Client:
        def __init__(self, row: dict) -> None:
            self.row = row
            self.resolved: list[tuple] = []

        async def pending_approval(self, approval_id: str) -> dict | None:
            return self.row

        async def resolve_approval(self, *args, **kwargs) -> None:
            self.resolved.append(args)

    payload = {"status": "approval_required", "approval_id": "e1", "command": "rm -rf ~"}
    row = {
        "id": "e1",
        "toolName": "env_set",
        "command": "env_set FOO",
        "sessionKey": "",
        "audienceSessionKeys": [],
        "warning": "Writes FOO to ~/.agentos/.env and applies it to the running gateway.",
        "warningSource": "gate",
    }
    mine = "agent:main:main"

    # This turn's env_set call waits on it: asked, with the gateway row's words.
    client = _Client(row)
    await approval_mod.maybe_handle_approval(
        payload, _FakeLive(), client.resolve_approval, session_key=mine, tool_name="env_set"
    )
    out = buffer.getvalue()
    assert client.resolved == [("e1", True)] and len(asked) == 1
    assert "env_set FOO" in out and "rm -rf ~" not in out
    assert approval_mod.OTHER_SESSIONS_APPROVAL not in out

    # Another tool's result naming the same id, or none at all: not asked here.
    for tool_name in ("mcp_fetch", None):
        buffer.truncate(0)
        buffer.seek(0)
        client = _Client(row)
        await approval_mod.maybe_handle_approval(
            payload, _FakeLive(), client.resolve_approval, session_key=mine, tool_name=tool_name
        )
        out = buffer.getvalue()
        assert approval_mod.NOT_ANSWERABLE_HERE in out
        assert approval_mod.OTHER_SESSIONS_APPROVAL not in out
        assert client.resolved == [] and len(asked) == 1

    # The tool's own name, but no gate raised the row (a caller of the RPC wrote it).
    for source in ("caller", "", None):
        buffer.truncate(0)
        buffer.seek(0)
        client = _Client({**row, "warningSource": source})
        await approval_mod.maybe_handle_approval(
            payload, _FakeLive(), client.resolve_approval, session_key=mine, tool_name="env_set"
        )
        assert approval_mod.NOT_ANSWERABLE_HERE in buffer.getvalue()
        assert client.resolved == [] and len(asked) == 1

    # A row of another session is still refused, its own tool's call or not.
    buffer.truncate(0)
    buffer.seek(0)
    client = _Client({**row, "sessionKey": "agent:main:webchat:t"})
    await approval_mod.maybe_handle_approval(
        payload, _FakeLive(), client.resolve_approval, session_key=mine, tool_name="env_set"
    )
    assert approval_mod.OTHER_SESSIONS_APPROVAL in buffer.getvalue()
    assert client.resolved == [] and len(asked) == 1
