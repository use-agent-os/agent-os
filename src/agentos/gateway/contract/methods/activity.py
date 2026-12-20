"""Contract of the methods ``agentos.gateway.rpc_activity`` registers."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from agentos.gateway.contract.spec import MethodSpec, WireModel

TimelineKind = Literal["turn", "tool", "subagent", "cron", "compaction", "error", "approval"]
TimelineState = Literal["queued", "running", "done", "failed", "cancelled", "needs_you", "unknown"]


class ActivityTimelineParams(WireModel):
    #: One session's events; without it, every session's turns, child runs,
    #: errors and pending approvals (no tool or compaction events).
    sessionKey: str | None = Field(default=None, max_length=512)  # noqa: N815 - wire name
    #: Only these kinds (default: every kind the view lists).
    kinds: list[TimelineKind] | None = Field(default=None, min_length=1)
    #: The ``nextCursor`` of the previous page: an opaque string.
    before: str | None = Field(default=None, max_length=1024)
    #: Events per page (default 100).
    limit: int | None = Field(default=None, ge=1, le=200)


class TimelineRef(WireModel):
    """Ids to open and counts; never text an agent, a tool or a person wrote."""

    taskId: str | None = None  # noqa: N815 - wire name
    #: The task's run kind (``session_turn``, ``cron_turn``, ``subagent``, ...).
    runKind: str | None = None  # noqa: N815 - wire name
    #: ``start`` or ``end`` of a turn; ``queued`` for one that never started.
    phase: Literal["queued", "start", "end"] | None = None
    #: Why a tool event has no ``title``: a coding-agent session (or one whose
    #: row cannot be read), a name that is not an identifier, or a name that is
    #: no tool this gateway registered.
    unnamed: Literal["acp", "not_identifier", "unregistered"] | None = None
    durationMs: int | None = None  # noqa: N815 - wire name
    agentId: str | None = None  # noqa: N815 - wire name
    childSessionKey: str | None = None  # noqa: N815 - wire name
    childKind: Literal["subagent", "acp"] | None = None  # noqa: N815 - wire name
    endedAt: int | None = None  # noqa: N815 - wire name
    approvalId: str | None = None  # noqa: N815 - wire name
    namespace: str | None = None
    #: A compaction's message and token counts.
    removed: int | None = None
    kept: int | None = None
    tokensBefore: int | None = None  # noqa: N815 - wire name
    tokensAfter: int | None = None  # noqa: N815 - wire name


class TimelineEvent(WireModel):
    id: str
    #: Epoch milliseconds.
    ts: int
    kind: TimelineKind
    sessionKey: str | None = None  # noqa: N815 - wire name
    #: An identifier or nothing: the name of the tool the model called, when it
    #: is an identifier and a tool this gateway registered (never for a
    #: coding-agent session), an exception class, a compaction trigger.
    title: str | None = None
    state: TimelineState
    ref: TimelineRef


class ActivityTimelineResult(WireModel):
    #: The latest first.
    events: list[TimelineEvent]
    #: Pass as ``before`` for the next page; ``None`` when there is nothing older.
    nextCursor: str | None = None  # noqa: N815 - wire name
    #: A source walked its read budget without an event, so the page stopped at
    #: the time of the last row it read: follow the cursor.
    truncated: bool
    #: The gateway's clock (epoch ms), for relative times.
    now: int


SPECS: dict[str, MethodSpec] = {
    "activity.timeline": MethodSpec(params=ActivityTimelineParams, result=ActivityTimelineResult),
}

PENDING: frozenset[str] = frozenset(
    {
        "activity.inbox",
        "activity.mark_read",
        "sessions.diff_notes.get",
        "sessions.diff_notes.set",
    }
)
