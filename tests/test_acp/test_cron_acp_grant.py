"""A scheduled job drives the coding harnesses its owner granted it, and only those.

Every run here goes through the real cron handler (``make_agent_run_handler``),
the real ``TaskRuntime`` with ``dispatch_task_runtime_turn``, the real spawn
tools, the real announce and the real ``AcpSessionManager`` with the real
``ApprovalQueuePermissionBridge``. Only the model (:class:`Model`: it calls the
tools a model would) and the harness process (:class:`Harness`) are scripted.

Nothing here waits on a wall-clock timer: a job's deadline is reached by making
the runtime's wait report it.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from acp_perm_helpers import STANDARD_OPTIONS, make_queue
from acp_s_fakes import FakeRuntime, Script
from acp_s_harness import Rig, acp_rig

import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
from agentos.acp.permissions import ApprovalQueuePermissionBridge
from agentos.acp.types import (
    AcpEvent,
    AcpSessionHandle,
    AcpTurn,
    AcpTurnResult,
    PermissionPromptUnavailableError,
    PermissionRequest,
)
from agentos.engine.types import DoneEvent, TextDeltaEvent
from agentos.gateway import subagent_announce
from agentos.gateway.routing import (
    build_cron_route_envelope,
    build_subagent_route_envelope,
    tool_context_from_envelope,
)
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import make_agent_run_handler
from agentos.scheduler.payloads import make_agent_turn_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, SessionTarget
from agentos.tools import job_grants
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    authority_from_context,
    authority_to_metadata,
    stored_metadata,
)
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.job_grants import ACP_RUN_GRANT_KEY, live_grant, open_run_grant
from agentos.tools.types import CallerKind, ToolContext, current_tool_context

RUN = "cron:nightly:run"
SCHEDULED_REFUSAL = (
    "runtime='acp' is unavailable in a scheduled run and its subagents; use runtime='subagent'"
)


def grant(mode: str = "approve-all", *agents: str) -> dict[str, Any]:
    return {"agents": list(agents or ("claude",)), "permission_mode": mode, "worktree": True}


def job(policy: dict[str, Any] | None, **overrides: Any) -> CronJob:
    fields: dict[str, Any] = {
        "id": "nightly",
        "name": "Nightly fix",
        "handler_key": "agent_run",
        "payload": make_agent_turn_payload("fix the failing test"),
        "session_target": SessionTarget.SESSION,
        "session_key": RUN,
        "timeout_seconds": 30.0,
        "tool_policy": policy or {},
        "delivery": DeliveryConfig(best_effort=True),
    }
    return CronJob(**{**fields, **overrides})


# ── The scripted harness and model ───────────────────────────────────────────


class Harness(FakeRuntime):
    """A harness whose turn asks the real bridge once (``ask:<kind>`` in the task),
    then answers; ``hang`` keeps the turn running until it is cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.bridge: Any = None
        self.hang = False
        self.decisions: list[str] = []

    def _next_script(self, text: str) -> Script:
        return Script(block=True) if self.hang else super()._next_script(text)

    async def start_turn(
        self,
        handle: AcpSessionHandle,
        *,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        session_key: str,
    ) -> AcpTurn:
        if "ask:" not in text:
            return await super().start_turn(
                handle, text=text, attachments=attachments, session_key=session_key
            )
        self.calls.append(("start_turn", text))
        kind = text.split("ask:", 1)[1].split()[0]
        result: asyncio.Future[AcpTurnResult] = asyncio.get_running_loop().create_future()
        request = PermissionRequest(
            session_key=session_key,
            acp_session_id=handle.acp_session_id or "",
            agent_id=handle.agent_id,
            tool_call_id="call-1",
            title="Write fix.py" if kind == "edit" else "Read fix.py",
            tool_kind=kind,
            raw_input={"path": "fix.py"},
            options=list(STANDARD_OPTIONS),
            cwd=handle.cwd,
        )

        async def _events() -> AsyncIterator[AcpEvent]:
            try:
                decision = await self.bridge.decide(request)
            except PermissionPromptUnavailableError as exc:
                result.set_exception(exc)
                return
            self.decisions.append(decision)
            answer = f"harness {kind}: {decision}"
            yield AcpEvent(kind="text_delta", text=answer)
            result.set_result(AcpTurnResult(stop_reason="end_turn", text=answer))

        async def _noop() -> None:
            return None

        return AcpTurn(events=_events(), result=result, cancel=_noop, close_stream=_noop)


Plan = Callable[[ToolContext], Awaitable[str]]


class Model:
    """The model, scripted: the cron turn runs ``plans["cron"]``, a subagent under
    it ``plans["subagent"]``. Each turn's context is kept as the route built it."""

    def __init__(self) -> None:
        self.sessions: Any = None
        self.plans: dict[str, Plan] = {}
        self.turns: list[str] = []
        self.contexts: dict[str, ToolContext] = {}

    async def run(self, message: str, session_key: str, **kwargs: Any) -> AsyncIterator[Any]:
        ctx: ToolContext = kwargs["tool_context"]
        self.turns.append(session_key)
        self.contexts[session_key] = ctx
        plan = self.plans.get("cron" if ctx.caller_kind is CallerKind.CRON else "subagent")
        token = current_tool_context.set(ctx)
        try:
            text = await plan(ctx) if plan is not None else "nothing to do"
        finally:
            current_tool_context.reset(token)
        await self.sessions.append_message(session_key, role="assistant", content=text)
        yield TextDeltaEvent(text=text)
        yield DoneEvent(text=text)


async def _spawn(**kwargs: Any) -> str:
    """``sessions_spawn`` as the model calls it: the result or the error text."""
    try:
        return await sessions_tool.sessions_spawn(**kwargs)
    except Exception as exc:  # noqa: BLE001 - the model reads the error
        return f"ERROR: {exc}"


class World:
    def __init__(self, rig: Rig, harness: Harness, model: Model, repo: Path) -> None:
        self.rig = rig
        self.harness = harness
        self.model = model
        self.repo = repo
        self.spawned: list[str] = []
        self.yielded: list[str] = []
        #: session key -> the route metadata its turn was queued with.
        self.routes: dict[str, dict[str, Any]] = {}
        self.handler = make_agent_run_handler(
            DeliveryChain(),
            session_manager_ref=lambda: rig.sessions,
            task_runtime_ref=lambda: rig.task_runtime,
        )

    def harness_plan(self, *, wait: bool = True, **extra: Any) -> Plan:
        """Start a harness in the allowed repo and report what came back."""

        async def _plan(_ctx: ToolContext) -> str:
            args = {"runtime": "acp", "acp_agent": "claude", "task": "fix it", **extra}
            args.setdefault("cwd", str(self.repo))
            out = await _spawn(**args)
            self.spawned.append(out)
            if out.startswith("ERROR") or not wait:
                return out
            collected = await sessions_tool.sessions_yield()
            self.yielded.append(collected)
            return f"Run report. {collected}"

        return _plan

    def subagent_plan(self) -> Plan:
        async def _plan(_ctx: ToolContext) -> str:
            out = await _spawn(task="have the specialist fix it")
            self.spawned.append(out)
            if out.startswith("ERROR"):
                return out
            return f"Team report. {await sessions_tool.sessions_yield()}"

        return _plan

    def harness_key(self) -> str:
        return next(json.loads(out)["session_key"] for out in self.spawned if '"acp"' in out)

    async def stopped_harness(self) -> str:
        """The harness session's key, once nothing runs on it any more."""
        key = self.harness_key()
        await self.settle(
            lambda: (
                not self.rig.manager.is_turn_active(key)
                and not self.rig.task_runtime.active_task_ids(key)
                and bool(self.harness.closed)
            )
        )
        for _ in range(1000):
            if str((await self.rig.sessions.get_session(key)).status) == "killed":
                return key
            await asyncio.sleep(0.005)
        raise AssertionError("the harness session was not marked stopped")

    async def run_tasks(self) -> int:
        return len(await self.rig.task_runtime.list(session_key=RUN))

    async def settle(self, predicate: Callable[[], bool]) -> None:
        for _ in range(1000):
            if predicate():
                return
            await asyncio.sleep(0.005)
        raise AssertionError("did not settle")


@pytest.fixture(autouse=True)
def _fast_inline_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subagent_announce, "_INLINE_SETTLE_POLL_S", 0.0)


@asynccontextmanager
async def _world(tmp_path: Path, **acp: Any) -> AsyncIterator[World]:
    repo = tmp_path / "repo"
    repo.mkdir()
    harness, model = Harness(), Model()
    async with acp_rig(tmp_path, harness, allowed_cwds=[str(repo)], **acp) as rig:
        bridge = ApprovalQueuePermissionBridge(rig.config.acp, queue=make_queue(tmp_path))
        harness.bridge = bridge
        rig.manager.permission_bridge = bridge
        rig.turn_runner = model  # type: ignore[assignment]
        model.sessions = rig.sessions
        subagent_announce._tracker.evict(RUN)
        out = World(rig, harness, model, repo)
        enqueue = rig.task_runtime.enqueue

        async def _enqueue(envelope: Any, *args: Any, **kwargs: Any) -> Any:
            out.routes[envelope.session_key] = dict(envelope.metadata)
            return await enqueue(envelope, *args, **kwargs)

        rig.task_runtime.enqueue = _enqueue  # type: ignore[method-assign]
        yield out


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    async with _world(tmp_path) as item:  # default [acp]: ask + fail
        assert item.rig.config.acp.permission_mode == "ask"
        yield item


# ── The grant: the granted harness runs, and its result lands inside the run ──


async def test_a_granted_job_starts_its_harness_and_gets_the_result_inside_the_run(
    world: World,
) -> None:
    world.model.plans["cron"] = world.harness_plan()

    result = await asyncio.wait_for(world.handler(job({"acp": grant()})), timeout=20)

    spawned = json.loads(world.spawned[0])
    assert spawned["acp_agent"] == "claude"
    assert spawned["permission_mode"] == "approve-all"
    # Told to collect, and it did: the harness's answer is in the run's own turn.
    assert spawned["completion_delivery"] == "returned_by_sessions_yield"
    assert "echo: fix it" in world.yielded[0]
    assert "echo: fix it" in (result.summary or "")
    # One turn on the run's session: nothing woke it.
    assert world.model.turns == [RUN]
    assert await world.run_tasks() == 1
    row = await world.rig.sessions.get_session(spawned["session_key"])
    # Marked as collected inline on its route and on its row: no path wakes the run.
    assert world.routes[spawned["session_key"]]["parent_collects"] is True
    assert row.origin["parent_collects"] is True
    assert str(row.status) == "done"
    # The grant was live for the run and is gone with it.
    ctx = world.model.contexts[RUN]
    assert {"sessions_spawn", "sessions_yield"} <= set(ctx.allowed_tools or ())
    assert ctx.acp_run_grant and live_grant(ctx.acp_run_grant) is None


async def test_a_harness_the_job_was_not_granted_is_refused(world: World) -> None:
    world.model.plans["cron"] = world.harness_plan(acp_agent="codex")

    await asyncio.wait_for(world.handler(job({"acp": grant()})), timeout=20)

    assert world.spawned[0].startswith("ERROR: ACP_AGENT_NOT_GRANTED")
    assert "(claude), not 'codex'" in world.spawned[0]
    assert world.harness.calls == []


@pytest.mark.parametrize(
    "policy",
    [{"delegation": True}, {"delegation": True, "elevated": "bypass"}],
    ids=["delegating", "delegating-elevated"],
)
async def test_a_job_without_the_grant_is_refused_as_before(
    world: World, policy: dict[str, Any]
) -> None:
    world.model.plans["cron"] = world.harness_plan()

    await asyncio.wait_for(world.handler(job(policy)), timeout=20)

    assert world.spawned == [f"ERROR: {SCHEDULED_REFUSAL}"]
    assert world.harness.calls == []
    assert world.model.contexts[RUN].acp_run_grant is None


async def test_a_plain_job_is_not_offered_sessions_spawn(world: World) -> None:
    await asyncio.wait_for(world.handler(job({})), timeout=20)

    ctx = world.model.contexts[RUN]
    assert "sessions_spawn" not in (ctx.allowed_tools or set())
    assert "sessions_spawn" in ctx.denied_tools


async def test_the_jobs_subagent_can_use_the_grant(world: World) -> None:
    world.model.plans["cron"] = world.subagent_plan()
    world.model.plans["subagent"] = world.harness_plan()

    result = await asyncio.wait_for(
        world.handler(job({"delegation": True, "acp": grant()})), timeout=20
    )

    subagent = json.loads(world.spawned[0])["session_key"]
    harness = json.loads(world.spawned[1])
    assert harness["completion_delivery"] == "returned_by_sessions_yield"
    # harness -> subagent -> the run, each inside the turn that asked.
    assert "echo: fix it" in world.yielded[0]
    assert "echo: fix it" in (result.summary or "")
    assert world.model.turns == [RUN, subagent]
    assert (await world.rig.sessions.get_session(harness["session_key"])).spawned_by == subagent


async def test_a_subagent_of_a_job_without_the_grant_is_refused_as_before(world: World) -> None:
    world.model.plans["cron"] = world.subagent_plan()
    world.model.plans["subagent"] = world.harness_plan()

    await asyncio.wait_for(world.handler(job({"delegation": True})), timeout=20)

    assert world.spawned[1] == f"ERROR: {SCHEDULED_REFUSAL}"


async def test_the_grant_alone_does_not_let_the_job_start_subagents(world: World) -> None:
    world.model.plans["cron"] = world.subagent_plan()

    await asyncio.wait_for(world.handler(job({"acp": grant()})), timeout=20)

    assert "not subagents: delegation is a separate grant" in world.spawned[0]
    assert world.model.turns == [RUN]


async def test_a_persistent_harness_session_is_refused_in_a_job(world: World) -> None:
    world.model.plans["cron"] = world.harness_plan(mode="persistent")

    await asyncio.wait_for(world.handler(job({"acp": grant()})), timeout=20)

    assert "mode='persistent' is unavailable in a scheduled run" in world.spawned[0]


# ── Lifecycle: the run's timeout and cancel stop the harness; nothing wakes ───


async def _deadline_once_the_harness_runs(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The job's deadline passes while its harness is still working."""
    wait = world.rig.task_runtime.wait
    state = {"fired": False}

    async def _wait(task_id: str, timeout: float | None = None) -> Any:
        if not state["fired"]:
            state["fired"] = True
            await world.harness.turn_started.wait()
            raise TimeoutError
        return await wait(task_id, timeout=timeout)

    monkeypatch.setattr(world.rig.task_runtime, "wait", _wait)


async def test_the_jobs_timeout_stops_the_harness_and_wakes_nobody(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.harness.hang = True
    world.model.plans["cron"] = world.harness_plan()
    await _deadline_once_the_harness_runs(world, monkeypatch)

    with pytest.raises(RuntimeError, match="timed out after 30s"):
        await asyncio.wait_for(world.handler(job({"acp": grant()})), timeout=20)

    key = await world.stopped_harness()
    # The harness turn was cancelled and its process closed, not left running.
    assert world.harness.turn_cancels == 1
    assert len(world.harness.closed) == 1
    assert world.rig.task_runtime.active_task_ids(key) == []
    # Nothing ran on the job's session after its one turn, and nothing will.
    assert world.model.turns == [RUN]
    assert await world.run_tasks() == 1
    assert live_grant(world.model.contexts[RUN].acp_run_grant) is None


async def test_cancelling_the_run_stops_the_harness(world: World) -> None:
    world.harness.hang = True
    world.model.plans["cron"] = world.harness_plan()

    running = asyncio.create_task(world.handler(job({"acp": grant()})))
    await asyncio.wait_for(world.harness.turn_started.wait(), timeout=20)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    await world.stopped_harness()
    assert world.harness.turn_cancels == 1
    assert len(world.harness.closed) == 1
    assert world.model.turns == [RUN]
    assert await world.run_tasks() == 1
    assert live_grant(world.model.contexts[RUN].acp_run_grant) is None


async def test_a_harness_the_turn_did_not_wait_for_is_collected_by_the_run(
    world: World,
) -> None:
    world.model.plans["cron"] = world.harness_plan(wait=False)

    result = await asyncio.wait_for(world.handler(job({"acp": grant()})), timeout=20)

    # The run waited for it under its own deadline and reports it; no wake.
    assert "echo: fix it" in (result.summary or "")
    assert world.model.turns == [RUN]
    assert await world.run_tasks() == 1


# ── The job's fixed mode ─────────────────────────────────────────────────────


async def _run_asking(world: World, policy: dict[str, Any], kind: str = "edit") -> str:
    world.model.plans["cron"] = world.harness_plan(task=f"ask:{kind} fix.py")
    result = await asyncio.wait_for(world.handler(job(policy)), timeout=20)
    return result.summary or ""


async def test_approve_all_runs_the_harness_edit_with_the_gateway_default_at_ask(
    world: World,
) -> None:
    summary = await _run_asking(world, {"acp": grant("approve-all")})

    assert world.harness.decisions == ["allow_once"]
    assert "harness edit: allow_once" in summary


async def test_approve_reads_rejects_an_edit_without_failing_the_run(world: World) -> None:
    summary = await _run_asking(world, {"acp": grant("approve-reads")})

    # Nobody answers a scheduled run: the edit is rejected, the turn goes on.
    assert world.harness.decisions == ["reject_once"]
    assert "harness edit: reject_once" in summary


async def test_approve_reads_allows_a_read(world: World) -> None:
    await _run_asking(world, {"acp": grant("approve-reads")}, kind="read")

    assert world.harness.decisions == ["allow_once"]


async def test_a_gateway_wide_deny_all_wins_over_the_jobs_mode(tmp_path: Path) -> None:
    async with _world(tmp_path, permission_mode="deny-all") as world:
        await _run_asking(world, {"acp": grant("approve-all")})

        assert json.loads(world.spawned[0])["permission_mode"] == "deny-all"
        assert world.harness.decisions == ["reject_once"]


async def test_the_agents_stricter_live_mode_wins_over_the_jobs_mode(tmp_path: Path) -> None:
    async with _world(tmp_path, agent_permission_modes={"main": "approve-reads"}) as world:
        await _run_asking(world, {"acp": grant("approve-all")})

        assert json.loads(world.spawned[0])["permission_mode"] == "approve-reads"
        assert world.harness.decisions == ["reject_once"]


async def test_the_turn_cannot_loosen_the_jobs_mode(world: World) -> None:
    world.model.plans["cron"] = world.harness_plan(permission_mode="approve-all")

    await asyncio.wait_for(world.handler(job({"acp": grant("approve-reads")})), timeout=20)

    assert world.spawned[0].startswith("ERROR: ACP_PERMISSION_MODE_NOT_ALLOWED")
    assert "this scheduled job's coding-harness grant" in world.spawned[0]


@pytest.mark.parametrize(
    ("mode", "refused"),
    [("approve-reads", True), ("deny-all", True), ("approve-all", False)],
)
async def test_a_harness_mode_that_stops_prompts_needs_approve_all(
    world: World, mode: str, refused: bool
) -> None:
    world.model.plans["cron"] = world.harness_plan(harness_mode="bypassPermissions")

    await asyncio.wait_for(world.handler(job({"acp": grant(mode)})), timeout=20)

    assert world.spawned[0].startswith("ERROR: ACP_HARNESS_MODE_NOT_ALLOWED") is refused
    assert bool(world.harness.calls) is not refused


# ── Where the harness starts ─────────────────────────────────────────────────


async def test_a_job_harness_outside_a_worktree_or_allowed_cwd_is_refused(world: World) -> None:
    world.model.plans["cron"] = world.harness_plan(cwd=str(world.rig.workspace))

    await asyncio.wait_for(world.handler(job({"acp": grant("approve-reads")})), timeout=20)

    assert world.spawned[0].startswith("ERROR: ACP_WORKTREE_REQUIRED")
    assert world.harness.calls == []


async def test_a_job_harness_starts_in_a_managed_worktree(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = world.rig.workspace
    for key, value in {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(key, value)

    def _git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=workspace, check=True, capture_output=True)

    _git("init", "-q", "-b", "main")
    (workspace / "README.md").write_text("hello\n", encoding="utf-8")
    _git("add", "README.md")
    _git("commit", "-q", "-m", "init")
    world.model.plans["cron"] = world.harness_plan(cwd=str(workspace), worktree=True)

    await asyncio.wait_for(world.handler(job({"acp": grant()})), timeout=20)

    spawned = json.loads(world.spawned[0])
    state_dir = Path(world.rig.config.state_dir).resolve()
    assert Path(spawned["worktree"]["path"]).resolve().is_relative_to(state_dir)
    assert spawned["cwd"] == spawned["worktree"]["path"] != str(workspace)
    assert "echo: fix it" in world.yielded[0]


# ── The grant is the live run's, and nobody else's ───────────────────────────


def _cron_ctx(rig: Rig, policy: dict[str, Any], token: str | None, **kwargs: Any) -> ToolContext:
    envelope = build_cron_route_envelope(
        job(policy), session_key=RUN, agent_id="main", delivery=None
    )
    if token is not None:
        envelope.metadata[ACP_RUN_GRANT_KEY] = token
    ctx = tool_context_from_envelope(envelope, workspace_dir=str(rig.workspace), **kwargs)
    ctx.task_id = "task-cron"
    return ctx


async def _spawn_under(ctx: ToolContext, world: World) -> str:
    token = current_tool_context.set(ctx)
    try:
        return await _spawn(runtime="acp", acp_agent="claude", task="fix it", cwd=str(world.repo))
    finally:
        current_tool_context.reset(token)


async def test_a_token_the_scheduler_did_not_issue_grants_nothing(world: World) -> None:
    ctx = _cron_ctx(world.rig, {"acp": grant()}, "f" * 32)

    assert ctx.acp_run_grant is None
    assert "sessions_spawn" not in (ctx.allowed_tools or set())
    assert await _spawn_under(ctx, world) == f"ERROR: {SCHEDULED_REFUSAL}"


async def test_a_grant_whose_run_has_ended_grants_nothing(world: World) -> None:
    token = open_run_grant(grant(), job_id="nightly")
    live = _cron_ctx(world.rig, {"acp": grant()}, token)
    assert live.acp_run_grant == token
    job_grants.close_run_grant(token)

    # The same turn, still running after its run was recorded.
    assert await _spawn_under(live, world) == f"ERROR: {SCHEDULED_REFUSAL}"
    assert _cron_ctx(world.rig, {"acp": grant()}, token).acp_run_grant is None


async def test_only_a_subagent_under_the_run_inherits_the_grant(world: World) -> None:
    token = open_run_grant(grant(), job_id="nightly")
    try:
        parent = _cron_ctx(world.rig, {"delegation": True, "acp": grant()}, token)
        ceiling = {AUTHORITY_METADATA_KEY: authority_to_metadata(authority_from_context(parent))}

        def _child(*, collects: bool) -> ToolContext:
            envelope = build_subagent_route_envelope(
                session_key="agent:main:subagent:helper",
                parent_session_key=RUN,
                agent_id="main",
                spawn_depth=1,
                parent_collects=collects,
            )
            envelope.metadata.update(ceiling)
            return tool_context_from_envelope(envelope, workspace_dir=str(world.rig.workspace))

        assert job_grants.context_grant(_child(collects=True)) is not None
        # The same ceiling on a turn that is not part of the run: no grant.
        assert job_grants.context_grant(_child(collects=False)) is None
        # What the task ledger keeps of either route never holds the token.
        stored = stored_metadata({**parent_metadata(token), **ceiling})
        assert token not in json.dumps(stored)
    finally:
        job_grants.close_run_grant(token)


def parent_metadata(token: str) -> dict[str, Any]:
    return {ACP_RUN_GRANT_KEY: token, "job_id": "nightly"}


async def test_a_later_turn_on_the_jobs_harness_session_does_not_keep_the_jobs_mode(
    world: World,
) -> None:
    world.model.plans["cron"] = world.harness_plan()
    await asyncio.wait_for(world.handler(job({"acp": grant("approve-all")})), timeout=20)
    key = world.harness_key()
    row = await world.rig.sessions.get_session(key)

    # The row was approve-all under the job; the run is over, so a turn someone
    # queues on it now is held to the gateway's own mode again.
    assert row.origin["permission_mode"] == "approve-all"
    assert world.rig.manager.turn_permission_mode(key, row.origin, world.rig.config.acp) == "ask"


async def test_a_job_from_your_dm_loses_its_grant_when_your_dm_is_turned_off(
    world: World,
) -> None:
    policy = {"acp": grant("approve-all"), "requester": "owner_dm"}
    token = open_run_grant(grant("approve-all"), job_id="nightly")
    try:
        kept = _cron_ctx(
            world.rig, policy, token, owner_dm_mode="bypass", default_elevated="bypass"
        )
        asks = _cron_ctx(world.rig, policy, token, owner_dm_mode="on", default_elevated="bypass")
        off = _cron_ctx(world.rig, policy, token, owner_dm_mode=None, default_elevated="bypass")
    finally:
        job_grants.close_run_grant(token)

    assert kept.acp_run_grant == token
    # A direct message that asks before each command gives no approve-all job.
    assert asks.acp_run_grant is None and off.acp_run_grant is None


async def test_a_scheduled_run_cannot_drive_a_harness_session_it_did_not_start(
    world: World,
) -> None:
    from agentos.tools.builtin.acp_spawn import send_to_acp_session

    # Your own persistent harness session, started at the console.
    yours = json.loads(
        await sessions_tool.sessions_spawn(
            runtime="acp", acp_agent="claude", task="hello", mode="persistent"
        )
    )["session_key"]
    await world.settle(lambda: not world.rig.task_runtime.active_task_ids(yours))

    async def _send(ctx: ToolContext) -> str:
        token = current_tool_context.set(ctx)
        try:
            return await send_to_acp_session(yours, "rm -rf")
        except Exception as exc:  # noqa: BLE001 - the model reads the error
            return f"ERROR: {exc}"
        finally:
            current_tool_context.reset(token)

    token = open_run_grant(grant(), job_id="nightly")
    try:
        policy = {"delegation": True, "elevated": "bypass", "acp": grant()}
        granted = await _send(_cron_ctx(world.rig, policy, token))
    finally:
        job_grants.close_run_grant(token)
    plain = await _send(_cron_ctx(world.rig, {"delegation": True, "elevated": "bypass"}, None))

    assert "was not started by this scheduled run" in granted
    assert plain == f"ERROR: {SCHEDULED_REFUSAL}"
    assert [call for call in world.harness.calls if call[0] == "start_turn"] == [
        ("start_turn", "hello")
    ]
