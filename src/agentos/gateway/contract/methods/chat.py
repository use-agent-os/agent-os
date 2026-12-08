"""Contract of the methods ``agentos.gateway.rpc_chat`` registers.

Every chat method takes ``sessionKey``; absent, empty, ``default`` or
``webchat:default`` all mean the main WebChat session. Fields the handler
reads in both spellings (``taskId`` / ``task_id``) are listed under both.
"""

from __future__ import annotations

from typing import Any, Literal

from agentos.gateway.contract.spec import MethodSpec, WireModel

# ``noqa: N815``: field names are the wire's camelCase.


class SessionParams(WireModel):
    sessionKey: str | None = None  # noqa: N815


# --- chat.send ---------------------------------------------------------------


class ChatSendParams(SessionParams):
    message: str
    #: ``new_chat`` sends without creating the session first.
    intent: str | None = None
    attachments: list[dict[str, Any]] | None = None
    #: Shown in the transcript instead of ``message`` when attachments are sent.
    displayText: str | None = None  # noqa: N815
    #: Client-minted id per message: a retry returns the first answer.
    idempotency_key: str | None = None
    idempotencyKey: str | None = None  # noqa: N815
    #: ``steer``, ``followup``, ``interrupt`` or ``collect``; the session's
    #: queue mode when absent.
    queueMode: str | None = None  # noqa: N815
    queue_mode: str | None = None


class ChatSendResult(WireModel):
    """``ok`` and ``sessionKey``, merged over the ``sessions.send`` answer."""

    ok: bool
    sessionKey: str  # noqa: N815
    #: Accepted without starting a turn (no session engine wired).
    instant_accept: bool | None = None
    #: ``accepted`` once a turn was started or queued.
    status: str | None = None
    key: str | None = None
    task_id: str | None = None
    queue_mode: str | None = None


# --- chat.suggestNext --------------------------------------------------------


class ChatSuggestNextResult(WireModel):
    #: ``null``: show nothing (feature off, no reply, nothing useful).
    text: str | None


# --- chat.abort ----------------------------------------------------------------


class ChatAbortParams(SessionParams):
    #: Withdraw this queued message (the ``task_id`` ``chat.send`` answered)
    #: instead of stopping the run.
    taskId: str | None = None  # noqa: N815
    task_id: str | None = None
    source: str | None = None


class ChatAbortResult(WireModel):
    sessionKey: str  # noqa: N815
    #: The run ids stopped (empty when ``taskId`` named a queued message), or
    #: a bare flag where no task runtime is wired.
    aborted: bool | list[str]
    ok: bool | None = None
    key: str | None = None
    #: Child session keys whose runs were stopped.
    children_aborted: list[str] | None = None
    withdrawn: bool | None = None
    #: A running turn already took the message.
    delivered: bool | None = None
    task_id: str | None = None
    removed_message_id: str | None = None


# --- chat.thinking -------------------------------------------------------------


class ChatThinkingParams(SessionParams):
    messageId: str | None = None  # noqa: N815
    message_id: str | None = None


class ChatThinkingResult(WireModel):
    sessionKey: str  # noqa: N815
    messageId: str  # noqa: N815
    #: ``null`` when the message has none, or thinking is hidden.
    reasoning: str | None


# --- chat.history --------------------------------------------------------------


class ChatHistoryParams(SessionParams):
    #: Page size; clamped to 1..500 (a numeric string is accepted).
    limit: int | str | None = None
    #: Cursors (an ``oldest_cursor`` / ``newest_cursor`` of an earlier page).
    before: str | None = None
    after: str | None = None
    #: Only the rows after this ``newest_cursor`` (``kind: "delta"``).
    delta_cursor: str | None = None
    deltaCursor: str | None = None  # noqa: N815
    includeCanonical: bool | str | None = None  # noqa: N815
    includeSummaries: bool | str | None = None  # noqa: N815


class ChatMessage(WireModel):
    """One display-ready transcript row (``agentos.chat.history``)."""

    id: str | None = None
    message_id: str | None = None
    role: str
    text: str
    timestamp: int | float | str | None = None
    transcript_id: int | str | None = None
    has_thinking: bool | None = None
    attachments: list[Any] | None = None
    artifacts: list[Any] | None = None
    tool_calls: list[Any] | None = None
    usage: dict[str, Any] | None = None
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    #: A part of a row cut at a steered message: the row's ``message_id``.
    split_from: str | None = None
    #: An oversized row: ``text`` is a preview, ``chat.entry`` fetches ``entry_id``.
    placeholder: bool | None = None
    truncated: bool | None = None
    byte_size: int | None = None
    entry_id: int | str | None = None


class CompactionSummary(WireModel):
    id: Any = None
    compaction_id: Any = None
    summary_text: str
    summary_format: str
    coverage_status: str


class InFlightRun(WireModel):
    """The session's running turn (``session_streams.in_flight_snapshot``)."""

    task_id: str | None = None
    status: str | None = None


class PendingInput(WireModel):
    """A message queued behind the running turn (``TaskRuntime.pending_inputs``)."""

    task_id: str
    queue_mode: str | None = None
    text: str
    attachments: int


class ChatHistoryResult(WireModel):
    messages: list[ChatMessage]
    has_more: bool
    newest_cursor: str | None
    loaded_count: int
    canonical_available: bool
    #: ``delta`` (rows after ``delta_cursor``) or ``reset`` (the cursor named
    #: no row: replace everything with this page); absent for a plain page.
    kind: Literal["delta", "reset"] | None = None
    # Absent from a delta.
    oldest_cursor: str | None = None
    history_scope: Literal["complete", "latest_window", "compacted"] | None = None
    page_size: int | None = None
    compaction_summaries: list[CompactionSummary] | None = None
    # Absent when paging backwards (``before``).
    in_flight_run: InFlightRun | None = None
    pending_inputs: list[PendingInput] | None = None


# --- chat.entry ----------------------------------------------------------------


class ChatEntryParams(SessionParams):
    #: A placeholder's ``entry_id``.
    entryId: int | str | None = None  # noqa: N815
    entry_id: int | str | None = None


class ChatEntryResult(WireModel):
    sessionKey: str  # noqa: N815
    entry_id: int | str
    byte_size: int
    message: ChatMessage


# --- chat.inject ---------------------------------------------------------------


class ChatInjectParams(WireModel):
    sessionKey: str  # noqa: N815
    role: Literal["user", "assistant", "system"]
    content: Any


class ChatInjectResult(WireModel):
    ok: bool
    sessionKey: str  # noqa: N815


SPECS: dict[str, MethodSpec] = {
    "chat.send": MethodSpec(params=ChatSendParams, result=ChatSendResult),
    "chat.suggestNext": MethodSpec(params=SessionParams, result=ChatSuggestNextResult),
    "chat.abort": MethodSpec(params=ChatAbortParams, result=ChatAbortResult),
    "chat.thinking": MethodSpec(params=ChatThinkingParams, result=ChatThinkingResult),
    "chat.history": MethodSpec(params=ChatHistoryParams, result=ChatHistoryResult),
    "chat.entry": MethodSpec(params=ChatEntryParams, result=ChatEntryResult),
    "chat.inject": MethodSpec(params=ChatInjectParams, result=ChatInjectResult),
}

PENDING: frozenset[str] = frozenset()
