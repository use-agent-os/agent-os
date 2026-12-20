"""Contract of the methods ``agentos.gateway.rpc_tasks`` registers."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from agentos.gateway.contract.spec import MethodSpec, WireModel

TaskKind = Literal["main", "channel", "subagent", "acp", "cron", "heartbeat", "memory"]


class TasksActiveParams(WireModel):
    #: List the queued and running tasks (default true).
    includeLive: bool | None = None  # noqa: N815 - wire name
    #: Also list the tasks that finished last, the latest first.
    includeRecent: bool | None = None  # noqa: N815 - wire name
    #: How many finished tasks (default 50).
    recentLimit: int | None = Field(default=None, ge=1, le=200)  # noqa: N815 - wire name
    #: Only these kinds. Without it every kind but ``heartbeat`` and ``memory``.
    kinds: list[TaskKind] | None = None


class TaskUsage(WireModel):
    """The session's running totals: they move when one of its turns ends."""

    totalTokens: int  # noqa: N815 - wire name
    costUsd: float  # noqa: N815 - wire name


class AcpActivity(WireModel):
    """What a coding-agent harness is doing. Never its command, paths or process."""

    #: An ACP tool kind (``read``, ``edit``, ``execute``, ...), ``think`` or
    #: ``text``; ``None`` between steps.
    kind: str | None = None
    #: Tool calls in the current harness turn.
    toolCalls: int  # noqa: N815 - wire name
    #: Seconds the current harness turn has run.
    turnElapsedS: float | None = None  # noqa: N815 - wire name
    #: A harness process is up.
    live: bool
    agentName: str | None = None  # noqa: N815 - wire name


class TaskRow(WireModel):
    taskId: str  # noqa: N815 - wire name
    sessionKey: str  # noqa: N815 - wire name
    agentId: str  # noqa: N815 - wire name
    kind: TaskKind
    #: ``queued``, ``running``, or how it ended (``succeeded``, ``failed``, ...).
    status: str
    #: Epoch milliseconds.
    queuedAt: int  # noqa: N815 - wire name
    startedAt: int | None = None  # noqa: N815 - wire name
    finishedAt: int | None = None  # noqa: N815 - wire name
    parentSessionKey: str | None = None  # noqa: N815 - wire name
    #: The session's name, when it has one.
    title: str | None = None
    #: The tool a running turn is in, as its identifier (``exec_command``), and
    #: since when. Never set on a coding-agent (``acp``) row: see ``acpActivity``.
    currentTool: str | None = None  # noqa: N815 - wire name
    toolStartedAt: int | None = None  # noqa: N815 - wire name
    acpActivity: AcpActivity | None = None  # noqa: N815 - wire name
    usage: TaskUsage
    #: The stop that applies: ``sessions.abort`` (``session``), ``acp.cancel``
    #: (``acp``), or none (the task ended).
    cancel: Literal["session", "acp"] | None = None


class TasksActiveResult(WireModel):
    #: Queued and running tasks first (oldest first), then, when asked for,
    #: the ones that finished last (the latest first).
    tasks: list[TaskRow]
    #: The gateway's clock (epoch ms), for elapsed times.
    now: int


SPECS: dict[str, MethodSpec] = {
    "tasks.active": MethodSpec(params=TasksActiveParams, result=TasksActiveResult),
}

PENDING: frozenset[str] = frozenset()
