"""Contract of the methods ``agentos.gateway.rpc_work`` registers."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel

WorkStage = Literal["queued", "running", "replying", "answered", "needs_you", "stopped"]
WorkChangeState = Literal[
    "writing", "ready", "approved", "published", "discarded", "superseded", "failed"
]


class WorkChangeStatus(WireModel):
    #: ``off``: ``[work.change]`` is not enabled. ``blocked``: something is
    #: missing or not allowed, see ``reason``; questions are answered all the same.
    state: Literal["off", "blocked", "ready"]
    #: One fixed word, or null when changes can be asked for.
    reason: str | None = None


class WorkTicketChange(WireModel):
    #: The run it belongs to.
    attempt: int
    state: WorkChangeState


class WorkStatusResult(WireModel):
    #: ``off``: not enabled. ``blocked``: something in the setup is missing or
    #: not allowed, see ``reason``. ``held``: the gateway is in safe mode.
    #: ``failing``: the last read of GitHub failed. ``ready``: reading.
    state: Literal["off", "blocked", "held", "failing", "ready"]
    #: One fixed word, or null when nothing holds the source back.
    reason: str | None = None
    repo: str | None = None
    agentId: str | None = None  # noqa: N815 - wire name
    acceptMode: Literal["off", "observe"]  # noqa: N815 - wire name
    #: The agent's GitHub name, once ``gh`` reported the configured account.
    accountLogin: str | None = None  # noqa: N815 - wire name
    #: Epoch milliseconds of the last complete read.
    lastOkAt: int | None = None  # noqa: N815 - wire name
    lastError: str | None = None  # noqa: N815 - wire name
    #: Failed reads in a row.
    failures: int
    nextPollAt: int | None = None  # noqa: N815 - wire name
    #: Whether people can ask for a change of the code.
    change: WorkChangeStatus


class WorkTicketsParams(WireModel):
    limit: int | None = Field(default=None, ge=1, le=100)
    #: ``nextCursor`` of the page before, read with the same ``stage``.
    cursor: str | None = None
    #: Only tickets in this stage.
    stage: WorkStage | None = None


class WorkTicket(WireModel):
    ticketId: str  # noqa: N815 - wire name
    repo: str
    number: int
    isPull: bool  # noqa: N815 - wire name
    title: str
    url: str
    stage: WorkStage
    #: One fixed word: why the ticket needs you, why it does not go on (``queued``),
    #: why the last try to post the reply failed (``replying``), or why the
    #: gateway ended it (``stopped``; null when you did).
    stageReason: str | None = None  # noqa: N815 - wire name
    #: Who opened it, by the name GitHub gave then.
    openedBy: str  # noqa: N815 - wire name
    agentId: str  # noqa: N815 - wire name
    #: The latest run's session: every run has its own. Null before the first.
    sessionKey: str | None = None  # noqa: N815 - wire name
    #: Runs so far.
    attempt: int
    #: The last reply on GitHub.
    replyUrl: str | None = None  # noqa: N815 - wire name
    #: The latest change of the code asked for in it: ``work.change.get`` has the rest.
    change: WorkTicketChange | None = None
    #: Epoch milliseconds, as every time here.
    createdAt: int  # noqa: N815 - wire name
    updatedAt: int  # noqa: N815 - wire name
    endedAt: int | None = None  # noqa: N815 - wire name


class WorkTicketsResult(WireModel):
    #: Newest first.
    tickets: list[WorkTicket]
    nextCursor: str | None = None  # noqa: N815 - wire name


class WorkEventsParams(WireModel):
    limit: int | None = Field(default=None, ge=1, le=100)
    #: ``nextCursor`` of the page before.
    cursor: str | None = None
    #: Only this ticket's comments.
    ticketId: str | None = None  # noqa: N815 - wire name


class WorkEvent(WireModel):
    eventId: str  # noqa: N815 - wire name
    repoThread: str  # noqa: N815 - wire name
    actorLogin: str  # noqa: N815 - wire name
    actorId: int | None = None  # noqa: N815 - wire name
    #: The comment addressed the agent.
    mentioned: bool
    decision: Literal["accepted", "joined", "would_accept", "refused"]
    #: Why, as one fixed word.
    reason: str
    #: The start of the comment.
    excerpt: str
    url: str
    ticketId: str | None = None  # noqa: N815 - wire name
    createdAt: int  # noqa: N815 - wire name
    receivedAt: int  # noqa: N815 - wire name


class WorkEventsResult(WireModel):
    #: Newest first.
    events: list[WorkEvent]
    nextCursor: str | None = None  # noqa: N815 - wire name


class WorkStopParams(WireModel):
    ticketId: str  # noqa: N815 - wire name


class WorkStopResult(WireModel):
    ticket: WorkTicket
    #: ``false`` when the ticket had ended before.
    stopped: bool


SPECS: dict[str, MethodSpec] = {
    "work.status": MethodSpec(params=NoParams, result=WorkStatusResult),
    "work.tickets": MethodSpec(params=WorkTicketsParams, result=WorkTicketsResult),
    "work.events": MethodSpec(params=WorkEventsParams, result=WorkEventsResult),
    "work.stop": MethodSpec(params=WorkStopParams, result=WorkStopResult),
}

PENDING: frozenset[str] = frozenset()
