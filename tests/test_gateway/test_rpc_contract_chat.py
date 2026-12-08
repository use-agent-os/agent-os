"""The ``rpc_chat`` specs accept what the chat handlers accept and return.

Each call goes through the process registry under ``strict`` (the suite's
default), so a spec stricter than its handler fails here.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.session.models import TranscriptEntry

_SESSION_KEY = "agent:main:webchat:test"


@pytest.fixture(autouse=True)
def _strict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_RPC_CONTRACT", "strict")


class _Manager:
    def __init__(self, entries: list[TranscriptEntry] | None = None) -> None:
        self.entries = entries or []
        self.appended: list[tuple[str, str, Any]] = []

    async def get_transcript(self, session_key: str) -> list[TranscriptEntry]:
        return self.entries

    async def append_message(self, session_key: str, *, role: str, content: Any) -> None:
        self.appended.append((session_key, role, content))


def _row(idx: int, content: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=idx,
        session_id="s",
        session_key=_SESSION_KEY,
        role="user",
        content=content,
        created_at=idx,
        message_id=f"msg-{idx}",
    )


async def _dispatch(method: str, params: Any, manager: _Manager) -> Any:
    ctx = RpcContext(conn_id="c1", session_manager=manager)
    return await get_dispatcher().dispatch("r1", method, params, ctx)


@pytest.mark.parametrize("session_key", [None, ""])
async def test_chat_inject_takes_a_null_or_empty_session_key_as_the_main_session(
    session_key: str | None,
) -> None:
    manager = _Manager()
    res = await _dispatch(
        "chat.inject", {"sessionKey": session_key, "role": "system", "content": "note"}, manager
    )
    assert res.ok, res.error
    assert manager.appended == [(res.payload["sessionKey"], "system", "note")]


async def test_chat_history_reads_flags_and_limit_as_the_handler_does() -> None:
    manager = _Manager([_row(i, f"message {i}") for i in range(1, 4)])
    res = await _dispatch(
        "chat.history",
        {"sessionKey": _SESSION_KEY, "limit": "2", "includeCanonical": 0, "includeSummaries": 2},
        manager,
    )
    assert res.ok, res.error
    assert [m["text"] for m in res.payload["messages"]] == ["message 2", "message 3"]
    assert res.payload["canonical_available"] is False


async def test_chat_history_sends_a_stored_envelopes_falsy_text_and_odd_attachments_as_stored() -> (
    None
):
    """Pins today's handler: a row stored as a JSON object with a ``"text"`` key
    is read as an attachment envelope, whatever the types inside it."""
    stored: list[Any] = [None, 0, False, [], {}]
    entries = [_row(i, json.dumps({"text": text})) for i, text in enumerate(stored, start=1)]
    entries.append(_row(9, json.dumps({"text": "with odd attachments", "attachments": "x"})))
    res = await _dispatch("chat.history", {"sessionKey": _SESSION_KEY}, _Manager(entries))
    assert res.ok, res.error
    messages = res.payload["messages"]
    assert [m["text"] for m in messages] == [*stored, "with odd attachments"]
    assert messages[-1]["attachments"] == "x"


async def test_chat_history_fails_a_page_with_a_stored_envelope_whose_text_is_truthy_non_str() -> (
    None
):
    """Pins today's handler: the whole page fails, before the contract check."""
    entries = [_row(1, "plain"), _row(2, json.dumps({"text": 5}))]
    res = await _dispatch("chat.history", {"sessionKey": _SESSION_KEY}, _Manager(entries))
    assert res.ok is False
    assert res.error.code == "INTERNAL_ERROR"
    assert (res.error.details or {}).get("code") != "CONTRACT_VIOLATION"
