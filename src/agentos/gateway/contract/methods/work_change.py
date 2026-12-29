"""Contract of the methods ``agentos.gateway.rpc_work_change`` registers."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from agentos.gateway.contract.methods.work import WorkChangeState, WorkTicket
from agentos.gateway.contract.spec import MethodSpec, WireModel


class WorkChangeGetParams(WireModel):
    ticketId: str  # noqa: N815 - wire name
    #: The latest one by default.
    attempt: int | None = Field(default=None, ge=1)


class WorkChangeHead(WireModel):
    """Where the change is pushed to: a branch in the agent account's fork."""

    owner: str
    #: Null until the fork is known.
    repo: str | None = None
    branch: str


class WorkChangePull(WireModel):
    number: int
    url: str


class WorkChangeFile(WireModel):
    path: str
    #: Its name before, of a renamed file.
    oldPath: str | None = None  # noqa: N815 - wire name
    status: Literal["added", "modified", "deleted", "renamed"]
    #: Lines.
    added: int
    removed: int
    #: What to look at twice: ``automation``, ``agent_rules``, ``executable``,
    #: ``hidden_text``.
    flags: list[str]


class WorkChangeChecks(WireModel):
    #: From the gateway's own record of the exit code, never from the output.
    state: Literal["passed", "failed", "timed_out", "not_started"]
    command: list[str]
    exitCode: int | None = None  # noqa: N815 - wire name
    durationMs: int  # noqa: N815 - wire name
    #: What the command printed. Untrusted text.
    output: str
    #: The output is not whole.
    outputCut: bool  # noqa: N815 - wire name
    startedAt: int  # noqa: N815 - wire name


class WorkChange(WireModel):
    """One change of the code. What it is made of is null until its run has finished it."""

    ticketId: str  # noqa: N815 - wire name
    attempt: int
    #: The ticket's newest change: another number means that this one is not it.
    latestAttempt: int  # noqa: N815 - wire name
    state: WorkChangeState
    #: One fixed word: why it failed, or why it could not be published.
    stateReason: str | None = None  # noqa: N815 - wire name
    repo: str
    #: The issue.
    number: int
    baseBranch: str | None = None  # noqa: N815 - wire name
    baseSha: str | None = None  # noqa: N815 - wire name
    #: The commit it goes on top of. ``work.change.diff`` is against this one.
    parentSha: str | None = None  # noqa: N815 - wire name
    commit: str | None = None
    head: WorkChangeHead | None = None
    #: The pull request it updated, will update, or opened.
    pull: WorkChangePull | None = None
    #: The four texts that become public, word for word. The pull request's
    #: address is put in front of ``reply`` when it is posted.
    title: str | None = None
    body: str | None = None
    reply: str | None = None
    commitMessage: str | None = None  # noqa: N815 - wire name
    #: What the agent says it did.
    summary: str | None = None
    #: The owner's own request this version answers.
    note: str | None = None
    files: list[WorkChangeFile]
    linesAdded: int  # noqa: N815 - wire name
    linesRemoved: int  # noqa: N815 - wire name
    checks: WorkChangeChecks | None = None
    #: What ``work.change.approve`` needs. Null when there is nothing to approve.
    approvalDigest: str | None = None  # noqa: N815 - wire name
    #: Epoch milliseconds, as every time here. The last approval, also when the
    #: change was stopped or could not be published after it.
    approvedAt: int | None = None  # noqa: N815 - wire name
    #: The commit is public in the agent account's fork since then, whatever
    #: became of the change afterwards. Null with an ``approvedAt``: it may be
    #: public already. Null without one: nothing of it is.
    pushedAt: int | None = None  # noqa: N815 - wire name
    createdAt: int  # noqa: N815 - wire name
    updatedAt: int  # noqa: N815 - wire name


class WorkChangeGetResult(WireModel):
    #: Null when the ticket has no such change.
    change: WorkChange | None = None


class WorkChangeDiffParams(WireModel):
    ticketId: str  # noqa: N815 - wire name
    attempt: int = Field(ge=1)
    #: ``path`` of one of the change's ``files``.
    path: str


class WorkChangeDiffResult(WireModel):
    path: str
    oldPath: str | None = None  # noqa: N815 - wire name
    #: The whole difference of the file. Bytes that are not UTF-8 are escaped.
    text: str
    #: Before they were escaped.
    totalBytes: int  # noqa: N815 - wire name


class WorkChangeApproveParams(WireModel):
    ticketId: str  # noqa: N815 - wire name
    attempt: int = Field(ge=1)
    commit: str
    #: ``approvalDigest`` of the change that was read.
    approvalDigest: str  # noqa: N815 - wire name


class WorkChangeApproveResult(WireModel):
    change: WorkChange
    ticket: WorkTicket
    #: ``false`` when exactly this was approved before.
    approved: bool


class WorkChangeReviseParams(WireModel):
    ticketId: str  # noqa: N815 - wire name
    attempt: int = Field(ge=1)
    note: str = Field(min_length=1, max_length=4_000)


class WorkChangeReviseResult(WireModel):
    ticket: WorkTicket


class WorkChangeDiscardParams(WireModel):
    ticketId: str  # noqa: N815 - wire name
    attempt: int = Field(ge=1)


class WorkChangeDiscardResult(WireModel):
    change: WorkChange
    ticket: WorkTicket
    #: ``false`` when it was discarded before.
    discarded: bool


SPECS: dict[str, MethodSpec] = {
    "work.change.get": MethodSpec(params=WorkChangeGetParams, result=WorkChangeGetResult),
    "work.change.diff": MethodSpec(params=WorkChangeDiffParams, result=WorkChangeDiffResult),
    "work.change.approve": MethodSpec(
        params=WorkChangeApproveParams, result=WorkChangeApproveResult
    ),
    "work.change.revise": MethodSpec(params=WorkChangeReviseParams, result=WorkChangeReviseResult),
    "work.change.discard": MethodSpec(
        params=WorkChangeDiscardParams, result=WorkChangeDiscardResult
    ),
}

PENDING: frozenset[str] = frozenset()
