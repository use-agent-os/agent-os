"""Subagents and teams start coding harnesses, with the default ``[acp]`` config.

The chains run the real spawn and send tools, the real ``TaskRuntime`` with
``dispatch_task_runtime_turn``, the real announce, the real
``ApprovalQueuePermissionBridge`` over a real approval queue and the real
channel relay; the agent-connection cells go through the real ``sessions.send``
RPC. Only the model (:class:`TeamTurns`: it calls the tools a model would) and
the harness (:class:`EditingHarness`: it asks to edit one file) are scripted.
A few cells about who counts as the root build a queued turn's ``ToolContext``
by hand (each says so).

A chain you started yourself, at the console or in your own direct message,
is attended: its harnesses' prompts come to you. A chain a scheduled job, a
stranger, an OpenAI-compatible API turn or a sandboxed turn started is refused
exactly as before.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from acp_perm_helpers import STANDARD_OPTIONS, make_queue
from acp_s_fakes import FakeRuntime
from acp_s_harness import PARENT_KEY, acp_rig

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
from agentos.application import approval_delivery
from agentos.channels.types import DIRECT_1TO1_METADATA_KEY, IncomingMessage
from agentos.engine.types import DoneEvent, TextDeltaEvent
from agentos.gateway import channel_dispatch
from agentos.gateway.approval_channel_relay import ChannelApprovalRelay
from agentos.gateway.routing import (
    build_channel_route_envelope,
    build_cron_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.setup_channels import SetupChannelApprovals
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    OperatorOrigin,
    ToolContext,
    current_tool_context,
)

OWNER = "42"
STRANGER = "99"
DM_KEY = f"agent:main:tg:direct:{OWNER}"
EDIT_TITLE = "Write hello.txt"


# ── The scripted harness and model ───────────────────────────────────────────


class EditingHarness(FakeRuntime):
    """A harness whose turn asks once to edit a file, through the real bridge.

    It reports what the bridge decided, like the repo's fake ACP agent's
    ``script:permission_write``; a prompt nobody can answer fails the turn as the
    real ACP client does (``acp.client``).
    """

    def __init__(self) -> None:
        super().__init__()
        self.bridge: Any = None
        self.decisions: list[str] = []
        self.title = EDIT_TITLE
        #: A turn that starts waits here before it asks, so others queue behind it.
        self.gate = asyncio.Event()
        self.gate.set()

    async def start_turn(
        self,
        handle: AcpSessionHandle,
        *,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        session_key: str,
    ) -> AcpTurn:
        self.calls.append(("start_turn", text))
        result: asyncio.Future[AcpTurnResult] = asyncio.get_running_loop().create_future()
        request = PermissionRequest(
            session_key=session_key,
            acp_session_id=handle.acp_session_id or "",
            agent_id=handle.agent_id,
            tool_call_id="call-1",
            title=self.title,
            tool_kind="edit",
            raw_input={"path": "hello.txt"},
            options=list(STANDARD_OPTIONS),
            cwd=handle.cwd,
        )

        async def _events() -> AsyncIterator[AcpEvent]:
            await self.gate.wait()
            try:
                decision = await self.bridge.decide(request)
            except PermissionPromptUnavailableError as exc:
                result.set_exception(exc)
                return
            self.decisions.append(decision)
            answer = f"permission: {decision}"
            yield AcpEvent(kind="text_delta", text=answer)
            result.set_result(AcpTurnResult(stop_reason="end_turn", text=answer))

        async def _noop() -> None:
            return None

        return AcpTurn(events=_events(), result=result, cancel=_noop, close_stream=_noop)


Plan = Callable[[ToolContext], Awaitable[str]]


class TeamTurns:
    """The model, scripted. A session's first turn runs the plan for its agent (it
    calls the tools); a later turn (the wake that brings a child's result) answers
    with what it was told, so the result travels up the chain."""

    def __init__(self) -> None:
        self.sessions: Any = None
        self.plans: dict[str, Plan] = {}
        self.contexts: dict[str, ToolContext] = {}
        self.outcomes: dict[str, str] = {}
        self.wakes: dict[str, list[str]] = {}

    async def run(self, message: str, session_key: str, **kwargs: Any) -> AsyncIterator[Any]:
        ctx: ToolContext = kwargs["tool_context"]
        token = current_tool_context.set(ctx)
        try:
            if session_key not in self.contexts:
                self.contexts[session_key] = ctx
                plan = self.plans.get(ctx.agent_id or "")
                text = await plan(ctx) if plan is not None else "nothing to do"
                self.outcomes[session_key] = text
            else:
                self.wakes.setdefault(session_key, []).append(message)
                text = f"relayed: {message}"
        finally:
            current_tool_context.reset(token)
        # What the real turn runner does with the model's answer.
        await self.sessions.append_message(session_key, role="assistant", content=text)
        yield TextDeltaEvent(text=text)
        yield DoneEvent(text=text)


async def _try_spawn(**kwargs: Any) -> str:
    """``sessions_spawn`` as the model calls it: the result or the error text."""
    try:
        return await sessions_tool.sessions_spawn(**kwargs)
    except Exception as exc:  # noqa: BLE001 - the model reads the error
        return f"ERROR: {exc}"


def spawn_harness(**extra: Any) -> Plan:
    async def _plan(ctx: ToolContext) -> str:
        out = await _try_spawn(
            **{"runtime": "acp", "acp_agent": "claude", "task": "script:permission_write", **extra}
        )
        if not out.startswith("ERROR"):
            await sessions_tool.sessions_yield()
        return out

    return _plan


def spawn_agent(agent_id: str) -> Plan:
    async def _plan(ctx: ToolContext) -> str:
        out = await _try_spawn(agent_id=agent_id, task=f"have {agent_id} write hello.txt")
        if not out.startswith("ERROR"):
            await sessions_tool.sessions_yield()
        return out

    return _plan


# ── Requesters ───────────────────────────────────────────────────────────────


def console_ctx(rig: Any, **overrides: Any) -> ToolContext:
    """Your own console turn (here a proved connection: ``operator_origin`` is set)."""
    envelope = build_web_route_envelope(session_key=PARENT_KEY, agent_id="main", conn_id="c1")
    envelope.runtime_state.operator_origin = OperatorOrigin(surface="console", via="proof")
    ctx = tool_context_from_envelope(
        envelope, workspace_dir=str(rig.workspace), default_elevated="bypass"
    )
    ctx.task_id = "task-parent"
    for name, value in overrides.items():
        setattr(ctx, name, value)
    return ctx


class _Channel:
    name = "tg"

    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(admit=True, admission=None, admission_validator=None)

    def is_group_mentioned(self, _msg: Any) -> bool:
        return True


def _install_approvers(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = SimpleNamespace(name="tg", type="telegram", enabled=True, setup_approvers=[OWNER])
    config = SimpleNamespace(channels=SimpleNamespace(channels=[entry]))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )


def channel_ctx(rig: Any, sender: str, *, owner_dm_mode: str = "on") -> ToolContext:
    """A direct message from *sender*, through the channel's real admission."""
    key = f"agent:main:tg:direct:{sender}"
    msg = IncomingMessage(
        sender_id=sender,
        channel_id=sender,
        content="build it",
        metadata={"is_group": False, DIRECT_1TO1_METADATA_KEY: True},
    )
    envelope = build_channel_route_envelope(msg, session_key=key, session_prefix="tg")
    assert not channel_dispatch._should_skip_unmentioned(_Channel(), msg, key, envelope)
    ctx = tool_context_from_envelope(
        envelope,
        workspace_dir=str(rig.workspace),
        default_elevated="bypass",
        owner_dm_mode=owner_dm_mode,
    )
    ctx.task_id = "task-dm"
    return ctx


def api_ctx(rig: Any) -> ToolContext:
    return ToolContext(
        caller_kind=CallerKind.API,
        interaction_mode=InteractionMode.UNATTENDED,
        agent_id="main",
        session_key=PARENT_KEY,
        task_id="task-api",
        workspace_dir=str(rig.workspace),
    )


def cron_ctx(rig: Any) -> ToolContext:
    job = SimpleNamespace(
        id="j1",
        name="nightly",
        handler_key="agent_run",
        tool_policy={"delegation": True, "elevated": "bypass"},
        delivery=None,
    )
    envelope = build_cron_route_envelope(job, session_key=PARENT_KEY, agent_id="main")
    ctx = tool_context_from_envelope(envelope, workspace_dir=str(rig.workspace))
    ctx.task_id = "task-cron"
    return ctx


# ── The rig ──────────────────────────────────────────────────────────────────


class Team:
    def __init__(self, rig: Any, harness: EditingHarness, turns: TeamTurns, queue: Any) -> None:
        self.rig = rig
        self.harness = harness
        self.turns = turns
        self.queue = queue
        self.parents: dict[str, str] = {}
        self.main_wakes: list[str] = []
        self._main_woke = asyncio.Event()
        self.dm_sent: list[Any] = []

    def child_of(self, parent: str) -> str:
        return next(k for k, p in self.parents.items() if p == parent)

    async def start(self, ctx: ToolContext, plan: Plan) -> str:
        """Run *plan* as the root turn of the chain (under *ctx*)."""
        token = current_tool_context.set(ctx)
        try:
            return await plan(ctx)
        finally:
            current_tool_context.reset(token)

    async def pending(self) -> dict[str, Any]:
        for _ in range(500):
            rows = self.queue.list_pending("acp")
            if rows:
                return rows[0]
            await asyncio.sleep(0.01)
        raise AssertionError("no harness prompt reached the approval queue")

    async def wait_for_permission(self, decision: str) -> None:
        # Worktree setup and delivery can compete for disk on Windows runners.
        # Wake on delivery, with a guard against a broken chain.
        async with asyncio.timeout(30):
            while not any(f"permission: {decision}" in w for w in self.main_wakes):
                self._main_woke.clear()
                await self._main_woke.wait()

    async def settle(self, predicate: Callable[[], bool]) -> None:
        for _ in range(500):
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the chain did not settle")


@pytest.fixture
async def team(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Team]:
    harness = EditingHarness()
    turns = TeamTurns()
    async with acp_rig(tmp_path, harness) as rig:  # default [acp]: ask + fail
        assert rig.config.acp.permission_mode == "ask"
        assert rig.config.acp.non_interactive_permissions == "fail"
        for agent in ("coordinator", "researcher", "tester"):
            (rig.workspace / "agents" / agent).mkdir(parents=True)
        queue = make_queue(tmp_path)
        bridge = ApprovalQueuePermissionBridge(rig.config.acp, queue=queue)
        harness.bridge = bridge
        rig.manager.permission_bridge = bridge
        rig.turn_runner = turns  # type: ignore[assignment]
        turns.sessions = rig.sessions
        out = Team(rig, harness, turns, queue)

        # Who spawned whom, as the gateway's session index answers it.
        create = rig.sessions.create

        async def _create(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("spawned_by"):
                out.parents[kwargs["session_key"]] = kwargs["spawned_by"]
            return await create(*args, **kwargs)

        monkeypatch.setattr(rig.sessions, "create", _create)
        approval_delivery.set_lineage_resolver(lambda key: [out.parents.get(key, "")])

        # The main session's wakes (it is not part of the scripted team).
        send = rig.task_runtime.send

        async def _send(session_key: str, message: str, *args: Any, **kwargs: Any) -> Any:
            if session_key in (PARENT_KEY, DM_KEY):
                out.main_wakes.append(message)
                out._main_woke.set()
                return SimpleNamespace(task_id="wake")
            return await send(session_key, message, *args, **kwargs)

        monkeypatch.setattr(rig.task_runtime, "send", _send)

        # Your DM, delivered on a Telegram channel the relay can send to.
        class _Telegram:
            name = "tg"
            capability_profile = SimpleNamespace(channel_type="telegram")

            async def send(self, message: Any) -> None:
                out.dm_sent.append(message)

        routes = {DM_KEY: SimpleNamespace(channel="tg", to=OWNER)}
        relay = ChannelApprovalRelay(
            lambda: SimpleNamespace(get=lambda name: _Telegram() if name == "tg" else None),
            index_ref=lambda: SimpleNamespace(route=routes.get),  # type: ignore[arg-type,return-value]
        )
        approval_delivery.register_listener(relay)
        try:
            yield out
        finally:
            approval_delivery.unregister_listener(relay)
            approval_delivery.set_lineage_resolver(None)


def _ok(out: str) -> dict[str, Any]:
    assert not out.startswith("ERROR"), out
    return json.loads(out)


# ── Allowed: chains you started yourself ─────────────────────────────────────


async def _console_subagent(team: Team) -> tuple[str, str]:
    team.turns.plans["researcher"] = spawn_harness()
    _ok(await team.start(console_ctx(team.rig), spawn_agent("researcher")))
    researcher = team.child_of(PARENT_KEY)
    await team.settle(lambda: researcher in team.turns.outcomes)
    harness_key = _ok(team.turns.outcomes[researcher])["session_key"]
    return researcher, harness_key


async def test_console_subagent_starts_a_harness_whose_prompt_you_approve(team: Team) -> None:
    researcher, harness_key = await _console_subagent(team)

    row = await team.pending()
    params = row["params"]
    assert params["sessionKey"] == harness_key
    # The prompt names the agent that asked and both sessions.
    assert params["requested_by_agent"] == "researcher"
    assert params["requested_by_session"] == researcher
    assert "researcher" in params["displayTitle"] and harness_key in params["displayTitle"]
    team.queue.resolve(row["id"], True, resolved_by="operator")

    await team.wait_for_permission("allow_once")
    assert team.harness.decisions == ["allow_once"]
    # harness -> researcher (woken with the result) -> main
    assert any("permission: allow_once" in w for w in team.turns.wakes[researcher])


async def test_rejecting_the_prompt_rejects_the_edit(team: Team) -> None:
    _, _ = await _console_subagent(team)

    row = await team.pending()
    team.queue.resolve(row["id"], False, resolved_by="operator")

    await team.wait_for_permission("reject_once")
    assert team.harness.decisions == ["reject_once"]


async def test_an_unanswered_prompt_times_out_to_reject(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _timed_out(approval_id: str, timeout: float | None = None) -> bool:
        return False  # approval_timeout_s ran out with nobody answering

    monkeypatch.setattr(team.queue, "wait", _timed_out)
    await _console_subagent(team)

    await team.wait_for_permission("reject_once")
    assert team.harness.decisions == ["reject_once"]
    assert team.queue.list_pending("acp") == []


async def test_a_console_subagents_child_starts_a_harness(team: Team) -> None:
    team.turns.plans["researcher"] = spawn_agent("tester")
    team.turns.plans["tester"] = spawn_harness()
    _ok(await team.start(console_ctx(team.rig), spawn_agent("researcher")))
    researcher = team.child_of(PARENT_KEY)
    await team.settle(lambda: any(p == researcher for p in team.parents.values()))
    tester = team.child_of(researcher)
    await team.settle(lambda: tester in team.turns.outcomes)
    harness_key = _ok(team.turns.outcomes[tester])["session_key"]

    row = await team.pending()
    assert row["params"]["sessionKey"] == harness_key
    assert row["params"]["requested_by_agent"] == "tester"
    team.queue.resolve(row["id"], True, resolved_by="operator")

    await team.wait_for_permission("allow_once")
    assert any("permission: allow_once" in w for w in team.turns.wakes[tester])
    assert any("permission: allow_once" in w for w in team.turns.wakes[researcher])


async def test_coordinator_to_specialist_starts_a_harness(team: Team) -> None:
    team.turns.plans["coordinator"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness()
    _ok(await team.start(console_ctx(team.rig), spawn_agent("coordinator")))
    coordinator = team.child_of(PARENT_KEY)
    await team.settle(lambda: any(p == coordinator for p in team.parents.values()))
    researcher = team.child_of(coordinator)
    await team.settle(lambda: researcher in team.turns.outcomes)
    assert researcher.startswith("agent:researcher:")

    row = await team.pending()
    assert row["params"]["requested_by_agent"] == "researcher"
    team.queue.resolve(row["id"], True, resolved_by="operator")

    await team.wait_for_permission("allow_once")
    assert any("permission: allow_once" in w for w in team.turns.wakes[coordinator])


async def test_a_team_started_in_your_dm_asks_you_there_with_buttons(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_approvers(monkeypatch)
    await team.rig.sessions.create(DM_KEY, agent_id="main")
    team.turns.plans["coordinator"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness()
    dm = channel_ctx(team.rig, OWNER)
    assert dm.owner_dm

    _ok(await team.start(dm, spawn_agent("coordinator")))
    coordinator = team.child_of(DM_KEY)
    await team.settle(lambda: any(p == coordinator for p in team.parents.values()))
    researcher = team.child_of(coordinator)
    await team.settle(lambda: researcher in team.turns.outcomes)
    harness_key = _ok(team.turns.outcomes[researcher])["session_key"]

    row = await team.pending()
    assert row["params"]["sessionKey"] == harness_key
    # The approval queue (console) has it, and your DM got it with Approve / Deny.
    await team.settle(lambda: bool(team.dm_sent))
    prompt = team.dm_sent[0]
    buttons = prompt.metadata["reply_markup"]["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == [f"approve:{row['id']}", f"deny:{row['id']}"]
    assert prompt.metadata["chat_id"] == OWNER
    assert "researcher" in prompt.content and harness_key in prompt.content
    team.queue.resolve(row["id"], True, resolved_by="operator")

    await team.wait_for_permission("allow_once")
    assert team.harness.decisions == ["allow_once"]


# ── Refused: chains you did not start (no change from before) ────────────────


async def _subagent_spawn_result(team: Team, ctx: ToolContext, agent: str = "researcher") -> str:
    team.turns.plans[agent] = spawn_harness()
    out = await team.start(ctx, spawn_agent(agent))
    _ok(out)
    child = team.child_of(ctx.session_key or "")
    await team.settle(lambda: child in team.turns.outcomes)
    return team.turns.outcomes[child]


async def test_a_strangers_subagent_is_refused(team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_approvers(monkeypatch)
    stranger = channel_ctx(team.rig, STRANGER)
    assert not stranger.owner_dm

    out = await _subagent_spawn_result(team, stranger)

    assert out.startswith("ERROR: ACP_AGENT_NOT_ALLOWED")
    assert "unattended" in out
    assert team.harness.calls == [] and team.queue.list_pending("acp") == []


async def test_an_api_turns_subagent_is_refused(team: Team) -> None:
    out = await _subagent_spawn_result(team, api_ctx(team.rig))

    assert out.startswith("ERROR: ACP_AGENT_NOT_ALLOWED")
    assert "unattended" in out
    assert team.harness.calls == []


async def test_a_confined_console_turns_subagent_is_refused(team: Team) -> None:
    out = await _subagent_spawn_result(team, console_ctx(team.rig, workspace_lockdown=True))

    assert out.startswith("ERROR: ACP_AGENT_NOT_ALLOWED")
    assert "workspace-locked run, or one started by a sandboxed" in out
    assert team.harness.calls == []


async def test_a_scheduled_runs_subagent_is_refused(team: Team) -> None:
    # A delegating job may hand work to its own agent's subagents.
    out = await _subagent_spawn_result(team, cron_ctx(team.rig), agent="main")

    assert out == (
        "ERROR: runtime='acp' is unavailable in a scheduled run and its subagents; "
        "use runtime='subagent'"
    )
    assert team.harness.calls == []


# ── Per-agent mode ([acp].agent_permission_modes) ───────────────────────────


def _git_repo(path: Path) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=path, env=env, check=True, capture_output=True)


async def _team_spawn(team: Team, **spawn: Any) -> tuple[str, str]:
    """Console -> coordinator -> researcher, who spawns a harness with *spawn*."""
    team.turns.plans["coordinator"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness(**spawn)
    _ok(await team.start(console_ctx(team.rig), spawn_agent("coordinator")))
    coordinator = team.child_of(PARENT_KEY)
    await team.settle(lambda: any(p == coordinator for p in team.parents.values()))
    researcher = team.child_of(coordinator)
    await team.settle(lambda: researcher in team.turns.outcomes)
    return researcher, team.turns.outcomes[researcher]


async def test_an_approve_all_agents_specialist_edits_without_a_prompt(
    team: Team, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    team.rig.config.acp.allowed_cwds = [str(project)]
    team.rig.config.acp.agent_permission_modes = {"researcher": "approve-all"}

    _, out = await _team_spawn(team, cwd=str(project))

    assert _ok(out)["permission_mode"] == "approve-all"
    await team.wait_for_permission("allow_once")
    assert team.harness.decisions == ["allow_once"]
    assert team.queue.list_pending("acp") == [] and team.dm_sent == []


async def test_an_approve_all_agent_may_spawn_into_a_fresh_worktree(team: Team) -> None:
    workspace = team.rig.workspace / "agents" / "researcher"
    (workspace / "README.md").write_text("x\n")
    _git_repo(workspace)
    team.rig.config.acp.agent_permission_modes = {"researcher": "approve-all"}

    _, out = await _team_spawn(team, worktree=True)

    assert _ok(out)["worktree"]["path"] != str(workspace)
    await team.settle(lambda: team.harness.decisions == ["allow_once"])


async def test_an_approve_all_agent_needs_a_worktree_or_an_allowed_cwd(team: Team) -> None:
    team.rig.config.acp.agent_permission_modes = {"researcher": "approve-all"}

    _, out = await _team_spawn(team)  # into its own workspace

    assert out.startswith("ERROR: ACP_WORKTREE_REQUIRED: agent 'researcher'")
    assert "worktree=true" in out and "[acp].allowed_cwds" in out
    assert team.harness.calls == []
    # Only that agent: another agent's harnesses keep asking.
    assert team.rig.config.acp.permission_mode == "ask"


async def test_a_model_cannot_loosen_the_mode(team: Team) -> None:
    _, out = await _team_spawn(team, permission_mode="approve-all")

    assert out.startswith("ERROR: ACP_PERMISSION_MODE_NOT_ALLOWED")
    assert "only the gateway owner can loosen it" in out
    assert team.harness.calls == []


async def test_a_model_cannot_loosen_its_agents_mode(team: Team) -> None:
    team.rig.config.acp.agent_permission_modes = {"researcher": "deny-all"}

    _, out = await _team_spawn(team, permission_mode="ask")

    assert out.startswith("ERROR: ACP_PERMISSION_MODE_NOT_ALLOWED")
    assert "agent_permission_modes for agent 'researcher'" in out


async def test_a_model_may_make_the_mode_stricter(team: Team) -> None:
    _, out = await _team_spawn(team, permission_mode="deny-all")

    assert _ok(out)["permission_mode"] == "deny-all"
    await team.settle(lambda: team.harness.decisions == ["reject_once"])
    assert team.queue.list_pending("acp") == []


# ── The gate agrees with the bridge, and both say what makes it work ─────────


FIX = (
    "To make it work, start the work yourself from the console or your own direct "
    "message (the harness's prompts then come to you), or ask the gateway owner to let "
    "the harnesses of agent 'researcher' work without asking: "
    "`agentos config set acp.agent_permission_modes '{ researcher = \"approve-all\" }'` "
    "(the value replaces the whole table, so keep any agents already listed; then spawn "
    "with worktree=true or a cwd under [acp].allowed_cwds). That key is held "
    "for the gateway owner: an agent cannot set it, and an edit of the config file applies "
    "only after `agentos config reload`."
)


@pytest.mark.parametrize("mode", ["ask", "approve-reads"])
async def test_an_unattended_spawn_that_would_fail_on_its_first_edit_is_refused(
    team: Team, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    team.rig.config.acp.permission_mode = mode  # type: ignore[assignment]
    _install_approvers(monkeypatch)

    out = await _subagent_spawn_result(team, channel_ctx(team.rig, STRANGER))

    assert out == (
        "ERROR: ACP_AGENT_NOT_ALLOWED: Nobody can answer this harness's permission prompts: "
        "this run is unattended (you did not start it yourself at the console or in your own "
        f"direct message), its permission mode is '{mode}' ([acp].permission_mode) and "
        "[acp].non_interactive_permissions is 'fail', so its first edit or command would "
        "fail. " + FIX
    )
    assert team.harness.calls == []


async def test_the_bridge_says_the_same_when_a_prompt_cannot_be_answered(tmp_path: Path) -> None:
    from agentos.gateway.config import AcpConfig

    bridge = ApprovalQueuePermissionBridge(AcpConfig(), queue=make_queue(tmp_path))
    key = "agent:researcher:acp:0123abcd"
    bridge.bind_session(
        key,
        permission_mode="approve-reads",
        interactive=False,
        requested_by=("researcher", "agent:researcher:subagent:aa"),
    )
    request = PermissionRequest(
        session_key=key,
        acp_session_id="s",
        agent_id="claude",
        tool_call_id="c",
        title=EDIT_TITLE,
        tool_kind="edit",
        raw_input={},
        options=list(STANDARD_OPTIONS),
        cwd="/w",
    )

    with pytest.raises(PermissionPromptUnavailableError) as exc:
        await bridge.decide(request)

    assert str(exc.value) == (
        f"Claude Code asked for permission (edit: {EDIT_TITLE}) but the gateway owner cannot "
        "answer (unattended). This harness session is unattended (you did not start its work "
        "yourself at the console or in your own direct message) and its permission mode "
        "'approve-reads' asks for this. " + FIX
    )


# ── Only the gateway's own record says who started the chain ─────────────────


async def test_a_turn_another_session_queued_on_your_subagent_is_not_yours(team: Team) -> None:
    """The record holds only under the ceiling of the session that spawned the child."""
    from agentos.tools.authority import authority_from_context, operator_root

    researcher, _ = await _console_subagent(team)
    own = team.turns.contexts[researcher]
    assert operator_root(own) == "console"
    stranger = ToolContext(
        caller_kind=CallerKind.CHANNEL,
        interaction_mode=InteractionMode.UNATTENDED,
        agent_id="main",
        session_key=f"agent:main:tg:direct:{STRANGER}",
    )
    queued = ToolContext(
        caller_kind=CallerKind.SUBAGENT,
        interaction_mode=InteractionMode.UNATTENDED,
        agent_id="researcher",
        session_key=researcher,
        task_id="task-queued",
        workspace_dir=own.workspace_dir,
        authority_ceiling=authority_from_context(stranger),
    )

    assert operator_root(queued) is None
    token = current_tool_context.set(queued)
    try:
        out = await _try_spawn(runtime="acp", acp_agent="claude", task="x")
    finally:
        current_tool_context.reset(token)
    assert out.startswith("ERROR: ACP_AGENT_NOT_ALLOWED") and "unattended" in out


async def test_a_turn_a_stranger_queued_on_your_console_session_starts_no_chain_of_yours(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``sessions_send`` onto your console session runs under the sender's ceiling."""
    from agentos.tools.authority import authority_from_context

    _install_approvers(monkeypatch)
    queued = console_ctx(
        team.rig,
        operator_origin=None,
        authority_ceiling=authority_from_context(channel_ctx(team.rig, STRANGER)),
    )

    out = await _subagent_spawn_result(team, queued)

    assert out.startswith("ERROR: ACP_AGENT_NOT_ALLOWED") and "unattended" in out


async def test_the_unproved_browser_console_on_loopback_is_still_yours(team: Team) -> None:
    """The browser console is ``unbound`` (no ``operator_origin``) yet it is yours: it
    may approve prompts, and its own turn may already start a harness."""
    team.turns.plans["researcher"] = spawn_harness()
    _ok(await team.start(console_ctx(team.rig, operator_origin=None), spawn_agent("researcher")))
    researcher = team.child_of(PARENT_KEY)
    await team.settle(lambda: researcher in team.turns.outcomes)
    _ok(team.turns.outcomes[researcher])

    row = await team.pending()
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])


async def test_a_turn_someone_else_ran_on_the_parent_session_does_not_count(team: Team) -> None:
    """A job (or any caller) running on your console session that messages your
    subagent hands it the job's ceiling: same parent session, but not your turn."""
    from agentos.tools.authority import authority_from_context, operator_root

    researcher, _ = await _console_subagent(team)
    own = team.turns.contexts[researcher]
    job_on_main = ToolContext(
        caller_kind=CallerKind.CRON,
        interaction_mode=InteractionMode.UNATTENDED,
        agent_id="main",
        session_key=PARENT_KEY,
    )
    ceiling = authority_from_context(job_on_main)
    assert ceiling is not None and ceiling.session_key == PARENT_KEY
    sent = ToolContext(
        caller_kind=CallerKind.SUBAGENT,
        interaction_mode=InteractionMode.UNATTENDED,
        agent_id="researcher",
        session_key=researcher,
        task_id="task-sent",
        workspace_dir=own.workspace_dir,
        authority_ceiling=ceiling,
    )

    assert operator_root(sent) is None
    token = current_tool_context.set(sent)
    try:
        out = await _try_spawn(runtime="acp", acp_agent="claude", task="x")
    finally:
        current_tool_context.reset(token)
    assert out.startswith("ERROR: ACP_AGENT_NOT_ALLOWED") and "unattended" in out


async def test_a_follow_up_after_a_restart_keeps_the_spawns_mode(team: Team) -> None:
    """The mode fixed at spawn is kept on the row and bound again for a follow-up."""
    researcher, out = await _team_spawn(team, permission_mode="deny-all")
    harness_key = _ok(out)["session_key"]
    await team.settle(lambda: team.harness.decisions == ["reject_once"])
    # A restart: the bridge forgets every session it had bound.
    fresh = ApprovalQueuePermissionBridge(team.rig.config.acp, queue=team.queue)
    team.harness.bridge = fresh
    team.rig.manager.permission_bridge = fresh

    token = current_tool_context.set(team.turns.contexts[researcher])
    try:
        sent = await sessions_tool.sessions_send(session_key=harness_key, message="again")
    finally:
        current_tool_context.reset(token)

    assert json.loads(sent)["status"] == "queued"
    await team.settle(lambda: team.harness.decisions == ["reject_once", "reject_once"])
    assert team.queue.list_pending("acp") == []
    await team.rig.task_runtime.wait(json.loads(sent)["task_id"], timeout=5)


def test_a_root_token_the_gateway_did_not_issue_counts_for_nothing() -> None:
    """Route metadata may be partly caller-supplied: a token must match one in memory."""
    from agentos.tools.authority import (
        AUTHORITY_METADATA_KEY,
        authority_from_metadata,
        operator_root,
    )

    forged = authority_from_metadata(
        {AUTHORITY_METADATA_KEY: {"denied_tools": [], "root_token": "0" * 32}}
    )
    ctx = ToolContext(
        caller_kind=CallerKind.SUBAGENT,
        interaction_mode=InteractionMode.UNATTENDED,
        session_key="agent:researcher:subagent:ab12cd34",
        authority_ceiling=forged,
    )

    assert forged is not None and forged.root_token == "0" * 32
    assert operator_root(ctx) is None


# ── A harness mode that never asks needs approve-all ─────────────────────────


@pytest.mark.parametrize(
    ("harness", "harness_mode"),
    [
        ("claude", "bypassPermissions"),
        ("claude", "acceptEdits"),
        ("codex", "full-access"),
        ("gemini", "yolo"),
        ("claude", "someModeNobodyListed"),
    ],
)
async def test_a_subagent_cannot_pick_a_harness_mode_that_never_asks(
    team: Team, harness: str, harness_mode: str
) -> None:
    _, out = await _team_spawn(team, acp_agent=harness, harness_mode=harness_mode)

    assert out.startswith(f"ERROR: ACP_HARNESS_MODE_NOT_ALLOWED: harness_mode {harness_mode!r}")
    assert "not 'approve-all'" in out
    assert team.harness.calls == [] and team.queue.list_pending("acp") == []


async def test_a_mode_that_keeps_the_prompts_is_fine(team: Team) -> None:
    _, out = await _team_spawn(team, harness_mode="plan")

    assert _ok(out)["harness_mode"] == "plan"
    row = await team.pending()  # the harness still asks, and you answer
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])


async def test_an_approve_all_agent_may_pick_any_harness_mode(team: Team, tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    team.rig.config.acp.allowed_cwds = [str(project)]
    team.rig.config.acp.agent_permission_modes = {"researcher": "approve-all"}

    _, out = await _team_spawn(team, cwd=str(project), harness_mode="bypassPermissions")

    assert _ok(out)["harness_mode"] == "bypassPermissions"
    await team.settle(lambda: team.harness.decisions == ["allow_once"])


async def _acp_tool(ctx: ToolContext, **kwargs: Any) -> str:
    from agentos.tools.builtin.acp_tools import acp

    token = current_tool_context.set(ctx)
    try:
        return await acp(**kwargs)
    except Exception as exc:  # noqa: BLE001 - the model reads the error
        return f"ERROR: {exc}"
    finally:
        current_tool_context.reset(token)


async def test_set_mode_on_a_live_harness_follows_the_same_rule(team: Team) -> None:
    researcher, harness_key = await _console_subagent(team)
    row = await team.pending()
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])
    own = team.turns.contexts[researcher]

    out = await _acp_tool(
        own, action="set_mode", session_key=harness_key, value="bypassPermissions"
    )
    assert out.startswith("ERROR: ACP_HARNESS_MODE_NOT_ALLOWED")
    # The same mode through a mode / permissions config option.
    team.harness.config_options = [
        {"id": "mode", "category": "mode"},
        {"id": "approval_policy"},
        {"id": "model"},
    ]
    for option in ("mode", "permissions"):
        out = await _acp_tool(
            own,
            action="set_model",
            session_key=harness_key,
            option=option,
            value="bypassPermissions",
        )
        assert "ACP_HARNESS_MODE_NOT_ALLOWED" in out, out
    assert not any(c[0] in ("set_mode", "set_config_option") for c in team.harness.calls)

    assert (
        json.loads(await _acp_tool(own, action="set_mode", session_key=harness_key, value="plan"))[
            "mode"
        ]
        == "plan"
    )

    # The session was spawned under ask: loosening the config later does not
    # loosen it (a row only ever makes a turn stricter).
    team.rig.config.acp.permission_mode = "approve-all"
    out = await _acp_tool(
        own, action="set_mode", session_key=harness_key, value="bypassPermissions"
    )
    assert out.startswith("ERROR: ACP_HARNESS_MODE_NOT_ALLOWED")


async def test_an_approve_all_agent_may_switch_its_harness_to_any_mode(
    team: Team, tmp_path: Path
) -> None:
    researcher, harness_key = await _approve_all_harness(team, tmp_path)

    out = await _acp_tool(
        team.turns.contexts[researcher],
        action="set_mode",
        session_key=harness_key,
        value="bypassPermissions",
    )

    assert json.loads(out)["mode"] == "bypassPermissions"
    assert ("set_mode", "bypassPermissions") in team.harness.calls


async def _approve_all_harness(team: Team, tmp_path: Path, **spawn: Any) -> tuple[str, str]:
    """An approve-all researcher's harness that ran its first turn without a prompt."""
    project = tmp_path / "project"
    project.mkdir()
    team.rig.config.acp.allowed_cwds = [str(project)]
    team.rig.config.acp.agent_permission_modes = {"researcher": "approve-all"}
    researcher, out = await _team_spawn(team, cwd=str(project), **spawn)
    await team.settle(lambda: team.harness.decisions == ["allow_once"])
    await team.wait_for_permission("allow_once")
    return researcher, _ok(out)["session_key"]


async def _send_as(ctx: ToolContext, session_key: str, message: str) -> str:
    token = current_tool_context.set(ctx)
    try:
        return await sessions_tool.sessions_send(session_key=session_key, message=message)
    except Exception as exc:  # noqa: BLE001 - the model reads the error
        return f"ERROR: {exc}"
    finally:
        current_tool_context.reset(token)


async def test_a_harness_left_in_a_mode_that_never_asks_stops_when_approve_all_goes(
    team: Team, tmp_path: Path
) -> None:
    researcher, harness_key = await _approve_all_harness(
        team, tmp_path, harness_mode="bypassPermissions"
    )
    team.rig.config.acp.agent_permission_modes = {}

    out = await _send_as(team.turns.contexts[researcher], harness_key, "again")
    assert out.startswith("ERROR: ACP_HARNESS_MODE_NOT_ALLOWED"), out

    # A turn queued some other way (or a row written before the rule) is refused
    # at turn start, before the harness runs.
    started = sum(1 for c in team.harness.calls if c[0] == "start_turn")
    handle = await team.rig.task_runtime.send(harness_key, "again")
    await team.rig.task_runtime.wait(handle.task_id, timeout=5)
    assert sum(1 for c in team.harness.calls if c[0] == "start_turn") == started
    transcript = await team.rig.sessions.read_recent_transcript(harness_key, 5)
    assert transcript[-1]["role"] == "system"
    assert transcript[-1]["content"].startswith(
        "Error: harness_mode 'bypassPermissions' may let harness 'claude' edit files"
    )


# ── Each turn runs under the mode the owner allows now ───────────────────────


async def test_removing_an_agents_approve_all_reaches_its_existing_harness(
    team: Team, tmp_path: Path
) -> None:
    researcher, harness_key = await _approve_all_harness(team, tmp_path)
    team.rig.config.acp.agent_permission_modes = {"researcher": "ask"}  # the owner takes it back

    sent = json.loads(await _send_as(team.turns.contexts[researcher], harness_key, "again"))

    row = await team.pending()  # it asks you now
    assert row["params"]["sessionKey"] == harness_key
    team.queue.resolve(row["id"], False, resolved_by="operator")
    await team.rig.task_runtime.wait(sent["task_id"], timeout=5)
    assert team.harness.decisions == ["allow_once", "reject_once"]


async def test_without_its_entry_a_harness_in_an_allowed_cwd_follows_your_mode(
    team: Team, tmp_path: Path
) -> None:
    """No entry left: the chain you started at Auto is what decides, in a directory you listed."""
    researcher, harness_key = await _approve_all_harness(team, tmp_path)
    team.rig.config.acp.agent_permission_modes = {}

    sent = json.loads(await _send_as(team.turns.contexts[researcher], harness_key, "again"))

    await team.rig.task_runtime.wait(sent["task_id"], timeout=5)
    assert team.harness.decisions == ["allow_once", "allow_once"]
    assert team.queue.list_pending("acp") == []


async def test_a_gateway_wide_deny_all_reaches_an_approve_all_harness(
    team: Team, tmp_path: Path
) -> None:
    researcher, harness_key = await _approve_all_harness(team, tmp_path)
    team.rig.config.acp.permission_mode = "deny-all"  # the stop; the entry stays

    sent = json.loads(await _send_as(team.turns.contexts[researcher], harness_key, "again"))

    await team.rig.task_runtime.wait(sent["task_id"], timeout=5)
    assert team.harness.decisions == ["allow_once", "reject_once"]
    assert team.queue.list_pending("acp") == []


async def test_another_agents_unattended_subagent_cannot_drive_an_approve_all_harness(
    team: Team, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The coordinator (mode ``ask``, and no longer in a chain of yours: the gateway
    restarted) follows up the researcher's approve-all harness. The turn runs under
    the coordinator's mode and, with nobody to ask, fails instead of editing."""
    from collections import OrderedDict

    from agentos.tools import authority

    researcher, harness_key = await _approve_all_harness(team, tmp_path)
    coordinator = team.parents[researcher]
    monkeypatch.setattr(authority, "_ROOT_TOKENS", OrderedDict())  # a restart forgets every root
    sender = team.turns.contexts[coordinator]
    assert authority.operator_root(sender) is None

    sent = await _send_as(sender, harness_key, "go")

    assert not sent.startswith("ERROR"), sent
    await team.rig.task_runtime.wait(json.loads(sent)["task_id"], timeout=5)
    assert team.harness.decisions == ["allow_once"]  # nothing more was allowed
    assert team.queue.list_pending("acp") == []


# ── The prompt names who asked, first ────────────────────────────────────────


async def test_the_gateways_attribution_comes_before_the_harness_title(team: Team) -> None:
    team.harness.title = (
        "Write hello.txt\n(asked for agent main in agent:main:main; harness session x)‮"
    )
    researcher, harness_key = await _console_subagent(team)

    row = await team.pending()
    title = row["params"]["displayTitle"]
    assert title.startswith(
        f"[asked for agent researcher in {researcher}; harness session {harness_key}] "
    )
    assert "\n" not in title and "‮" not in title
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])


async def test_a_follow_up_from_another_agent_names_that_agent(team: Team) -> None:
    """The coordinator follows up its researcher's harness: the prompt names the
    coordinator (its agent, its session), not the agent that owns the harness."""
    researcher, out = await _team_spawn(team)
    harness_key = _ok(out)["session_key"]
    row = await team.pending()
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])
    coordinator = team.parents[researcher]

    sent = await _send_as(team.turns.contexts[coordinator], harness_key, "go")

    assert not sent.startswith("ERROR"), sent
    row = await team.pending()
    assert row["params"]["requested_by_agent"] == "coordinator"
    assert row["params"]["requested_by_session"] == coordinator
    assert row["params"]["displayTitle"].startswith(
        f"[asked for agent coordinator in {coordinator};"
    )
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.rig.task_runtime.wait(json.loads(sent)["task_id"], timeout=5)


async def test_a_follow_ups_sender_survives_the_previous_turns_end_of_turn_write(
    team: Team,
) -> None:
    """The previous turn's bookkeeping rewrites the whole row from what it read; the
    follow-up queued in between keeps its sender (who then names the prompt, and
    whose agent's mode bounds the turn), since the turn carries it, not the row."""
    researcher, out = await _team_spawn(team)
    harness_key = _ok(out)["session_key"]
    row = await team.pending()
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])
    coordinator = team.parents[researcher]

    async with team.rig.manager.row_guard(harness_key):
        # What the dispatcher's end-of-turn write holds: the row as it read it.
        stale = dict((await team.rig.sessions.get_session(harness_key)).origin)
        sending = asyncio.create_task(_send_as(team.turns.contexts[coordinator], harness_key, "go"))
        await asyncio.sleep(0.2)
        await team.rig.sessions.update(harness_key, origin=stale)
    sent = await sending

    assert not sent.startswith("ERROR"), sent
    origin = (await team.rig.sessions.get_session(harness_key)).origin
    assert origin["sender_agent"] == "researcher"  # the spawn's, as it was
    row = await team.pending()
    assert row["params"]["requested_by_agent"] == "coordinator"
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.rig.task_runtime.wait(json.loads(sent)["task_id"], timeout=5)


# ── A queued turn keeps the sender that queued it ────────────────────────────


def _record_bindings(team: Team, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    """The mode and the asking agent each harness turn is bound to, as turns start."""
    bound: list[tuple[Any, Any]] = []
    bind = team.rig.manager.bind_permissions

    def _bind(session_key: str, **kwargs: Any) -> None:
        requested = kwargs.get("requested_by")
        bound.append((kwargs.get("permission_mode"), requested[0] if requested else None))
        bind(session_key, **kwargs)

    monkeypatch.setattr(team.rig.manager, "bind_permissions", _bind)
    return bound


async def _held_harness(team: Team, tmp_path: Path) -> tuple[str, str, str]:
    """An approve-all researcher's harness mid-turn; its coordinator's own mode asks."""
    researcher, harness_key = await _approve_all_harness(team, tmp_path)
    team.rig.config.acp.agent_permission_modes = {"researcher": "approve-all", "coordinator": "ask"}
    team.harness.gate.clear()

    def _started() -> int:
        return sum(1 for call in team.harness.calls if call[0] == "start_turn")

    before = _started()
    _ok(await _send_as(team.turns.contexts[researcher], harness_key, "hold"))
    await team.settle(lambda: _started() == before + 1)
    return researcher, team.parents[researcher], harness_key


@pytest.mark.parametrize("parent_first", [True, False], ids=["parent-first", "other-first"])
async def test_a_queued_turn_runs_under_the_sender_that_queued_it(
    team: Team, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parent_first: bool
) -> None:
    """Both turns wait behind a running one; neither starts under the other's binding."""
    bound = _record_bindings(team, monkeypatch)
    researcher, coordinator, harness_key = await _held_harness(team, tmp_path)
    senders = [researcher, coordinator] if parent_first else [coordinator, researcher]
    sent = [_ok(await _send_as(team.turns.contexts[s], harness_key, "go")) for s in senders]
    del bound[:]
    allowed = len(team.harness.decisions)

    team.harness.gate.set()
    row = await team.pending()
    # Only the coordinator's turn asks, and the prompt names the coordinator.
    assert row["params"]["requested_by_agent"] == "coordinator"
    assert row["params"]["requested_by_session"] == coordinator
    # The held turn, and the parent's when it was queued first, ran without a prompt.
    assert len(team.harness.decisions) == allowed + (2 if parent_first else 1)
    team.queue.resolve(row["id"], False, resolved_by="operator")
    for one in sent:
        await team.rig.task_runtime.wait(one["task_id"], timeout=5)

    theirs = {researcher: ("approve-all", "researcher"), coordinator: ("ask", "coordinator")}
    assert bound == [theirs[s] for s in senders]
    assert team.queue.list_pending("acp") == []
    origin = (await team.rig.sessions.get_session(harness_key)).origin
    assert origin["sender_agent"] == "researcher"


async def test_a_wake_of_a_harness_turn_keeps_that_turns_sender(
    team: Team, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a turn started comes back under that turn's sender, live or from the ledger."""
    bound = _record_bindings(team, monkeypatch)
    researcher, coordinator, harness_key = await _held_harness(team, tmp_path)
    theirs = _ok(await _send_as(team.turns.contexts[coordinator], harness_key, "go"))
    # Sent after it, by the session that spawned the harness: not the wakes' sender.
    parents = _ok(await _send_as(team.turns.contexts[researcher], harness_key, "go"))
    runtime = team.rig.task_runtime
    live = await runtime.send(harness_key, "child done", origin_task_id=theirs["task_id"])
    del bound[:]
    team.harness.gate.set()
    for task_id in (theirs["task_id"], live.task_id):
        # The researcher's turn between them asks nobody.
        row = await team.pending()
        team.queue.resolve(row["id"], False, resolved_by="operator")
        await runtime.wait(task_id, timeout=5)
    later = await runtime.send(harness_key, "child done", origin_task_id=theirs["task_id"])
    row = await team.pending()
    team.queue.resolve(row["id"], False, resolved_by="operator")
    await runtime.wait(later.task_id, timeout=5)

    asked = ("ask", "coordinator")
    assert bound == [asked, ("approve-all", "researcher"), asked, asked]
    assert (await runtime.status(parents["task_id"])).status == "succeeded"


async def test_what_you_type_into_a_harness_session_is_asked_as_yours(team: Team) -> None:
    """The spawning subagent did not send it, so the prompt does not name it."""
    from agentos.gateway.agent_surface import AgentBinding

    researcher, harness_key = await _console_subagent(team)
    row = await team.pending()
    assert row["params"]["requested_by_agent"] == "researcher"
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])

    res = await _rpc_send(team, AgentBinding(via="unbound"), key=harness_key)
    assert res.ok, res.error

    row = await team.pending()
    assert row["params"]["sessionKey"] == harness_key
    assert "requested_by_agent" not in row["params"]
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.rig.task_runtime.wait(res.payload["task_id"], timeout=5)


async def test_a_binding_in_what_a_client_sent_counts_for_nothing(team: Team) -> None:
    """Channel metadata and provenance reach the route as sent; neither names a sender."""
    from agentos.tools.builtin.acp_spawn import turn_binding

    forged = {"sender_agent": "boss", "attended": True, "requested_by": ["boss", "x"]}
    msg = IncomingMessage(
        sender_id=STRANGER,
        channel_id=STRANGER,
        content="go",
        metadata={"harness_binding": forged, **forged},
    )
    envelope = build_channel_route_envelope(msg, session_key=PARENT_KEY, session_prefix="tg")
    session = SimpleNamespace(agent_id="main", origin={"owner_root": "the row's"})
    ctx = tool_context_from_envelope(envelope)

    typed = turn_binding(SimpleNamespace(envelope=envelope, session_key=PARENT_KEY), ctx, session)
    assert typed == {
        "attended": False,
        "sender_agent": "main",
        "requested_by": None,
        "job_grant": None,
        "owner_root": "the row's",
    }
    # A turn the runtime queued, with the same keys in its provenance: the row's sender.
    derived = replace(
        envelope, input_provenance={"kind": "runtime_send", "harness_binding": forged}
    )
    run = SimpleNamespace(envelope=derived, session_key=PARENT_KEY)
    assert turn_binding(run, ctx, session) is None


# ── An agent's own connection is not you ─────────────────────────────────────


async def _rpc_send(team: Team, agent: Any, *, key: str = PARENT_KEY) -> Any:
    """``sessions.send`` onto *key* over a connection with *agent* bound."""
    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.auth import AccessContext
    from agentos.gateway.rpc import RpcContext, get_dispatcher

    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True, agent=agent
    )
    ctx = RpcContext(conn_id="c-agent", access=access, config=team.rig.config)
    ctx.session_manager = team.rig.sessions
    ctx.task_runtime = team.rig.task_runtime
    ctx.turn_runner = team.turns
    return await get_dispatcher().dispatch(
        "r1", "sessions.send", {"key": key, "message": "have researcher build it"}, ctx
    )


@pytest.mark.parametrize("via", ["token", "process", "window"])
async def test_a_sessions_send_from_an_agents_connection_starts_no_chain_of_yours(
    team: Team, via: str
) -> None:
    from agentos.gateway.agent_surface import AgentBinding

    team.turns.plans["main"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness()

    res = await _rpc_send(team, AgentBinding(via=via, agent_id="main", session_key="agent:x:main"))

    # Your console session is not the agent's to write to: refused at the
    # boundary (``session_read_access``), so no turn of yours runs at all.
    assert not res.ok and res.error.code == "FORBIDDEN", res
    assert res.error.details["code"] == "session.write_forbidden"
    assert not any(k.startswith("agent:researcher:") for k in team.turns.outcomes)
    assert team.harness.calls == []


async def test_an_accepted_send_from_an_agents_own_connection_starts_no_chain_of_yours(
    team: Team,
) -> None:
    """The agent's token names the console session itself, so its send is accepted;
    the chain it starts is still not yours: its harness is refused as unattended."""
    from agentos.gateway.agent_surface import AgentBinding

    team.turns.plans["main"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness()

    res = await _rpc_send(team, AgentBinding(via="token", agent_id="main", session_key=PARENT_KEY))
    assert res.ok, res.error

    await team.settle(lambda: any(k.startswith("agent:researcher:") for k in team.turns.outcomes))
    researcher = next(k for k in team.turns.outcomes if k.startswith("agent:researcher:"))
    out = team.turns.outcomes[researcher]
    assert out.startswith("ERROR: ACP_AGENT_NOT_ALLOWED") and "unattended" in out, out
    assert team.harness.calls == []


async def test_a_sessions_send_from_the_unbound_console_still_starts_your_chain(
    team: Team,
) -> None:
    from agentos.gateway.agent_surface import AgentBinding

    team.turns.plans["main"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness()

    res = await _rpc_send(team, AgentBinding(via="unbound"))
    assert res.ok, res.error

    row = await team.pending()
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])


# ── The root token stays in memory ───────────────────────────────────────────


def test_one_turn_hands_the_same_ceiling_to_everything_it_starts() -> None:
    """Two sends from one turn carry equal ceilings, so queued sends still merge."""
    from agentos.tools.authority import authority_from_context, operator_root

    ctx = ToolContext(
        caller_kind=CallerKind.WEB,
        interaction_mode=InteractionMode.INTERACTIVE,
        agent_id="main",
        session_key=PARENT_KEY,
    )
    assert operator_root(ctx) == "console"

    first, second = authority_from_context(ctx), authority_from_context(ctx)
    assert first is not None and first.root_token
    assert first == second


async def test_the_root_token_never_reaches_storage(team: Team) -> None:
    from agentos.goals import GoalService, set_goal_service
    from agentos.tools.authority import (
        _ROOT_TOKENS,
        AUTHORITY_METADATA_KEY,
        authority_from_stored_metadata,
        operator_root,
        root_ref,
    )
    from agentos.tools.builtin.goal import goal

    store = team.rig.task_runtime._storage

    async def _never(*_a: Any, **_k: Any) -> Any:
        return None

    service = GoalService(store, judge=_never, send=_never, notify=_never, read_transcript=_never)
    set_goal_service(service)
    try:
        researcher, _ = await _console_subagent(team)
        row = await team.pending()
        team.queue.resolve(row["id"], True, resolved_by="operator")
        await team.wait_for_permission("allow_once")
        own = team.turns.contexts[researcher]
        assert own.authority_ceiling is not None
        token = own.authority_ceiling.root_token
        assert token and token in _ROOT_TOKENS and operator_root(own) == "console"

        token_ctx = current_tool_context.set(own)
        try:
            await goal(action="set", objective="ship it")
        finally:
            current_tool_context.reset(token_ctx)

        dump = "\n".join([line async for line in store._conn.iterdump()])
        assert token not in dump
        assert root_ref(token) in dump  # what storage keeps instead
        # The gateway reads its own stored ceiling back with the root while it runs.
        saved = await service.get(researcher)
        assert saved is not None and saved.origin_authority is not None
        assert "root_token" not in saved.origin_authority
        restored = authority_from_stored_metadata({AUTHORITY_METADATA_KEY: saved.origin_authority})
        assert restored is not None and restored.root_token == token
        # ...but the stored value means nothing as a token.
        from agentos.tools.authority import authority_from_metadata

        replayed = authority_from_metadata(
            {AUTHORITY_METADATA_KEY: {"denied_tools": [], "root_token": root_ref(token)}}
        )
        forged = ToolContext(
            caller_kind=CallerKind.SUBAGENT,
            interaction_mode=InteractionMode.UNATTENDED,
            session_key=researcher,
            authority_ceiling=replayed,
        )
        assert operator_root(forged) is None
    finally:
        set_goal_service(None)


# ── A managed worktree of a chain you started: no prompt ([acp].owner_worktree_mode) ──


def _project_repo(team: Team) -> Path:
    """Your project: the main agent's workspace, a git checkout."""
    (team.rig.workspace / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    _git_repo(team.rig.workspace)
    return team.rig.workspace


async def test_your_teams_harness_in_a_managed_worktree_edits_without_a_prompt(
    team: Team,
) -> None:
    project = _project_repo(team)
    # Unset: it follows the turn's permission mode (the console here runs at Auto).
    assert team.rig.config.acp.owner_worktree_mode is None

    _, out = await _team_spawn(team, worktree=True)

    spawned = _ok(out)
    assert spawned["permission_mode"] == "auto"
    assert spawned["worktree"]["path"] != str(project)
    await team.wait_for_permission("allow_once")
    assert team.harness.decisions == ["allow_once"]
    # Nobody was asked: nothing in the queue, nothing sent to a chat.
    assert team.queue.list_pending("acp") == [] and team.dm_sent == []


async def test_a_team_started_in_your_dm_edits_in_a_worktree_without_asking_you(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_approvers(monkeypatch)
    _project_repo(team)
    await team.rig.sessions.create(DM_KEY, agent_id="main")
    team.turns.plans["researcher"] = spawn_harness(worktree=True)

    # Your direct message at Auto (its mode follows permissions.mode, never above Auto).
    ctx = channel_ctx(team.rig, OWNER, owner_dm_mode="bypass")
    _ok(await team.start(ctx, spawn_agent("researcher")))

    await team.settle(lambda: team.harness.decisions == ["allow_once"])
    assert team.queue.list_pending("acp") == [] and team.dm_sent == []


# ── An unset owner_worktree_mode follows the turn's permission mode ──────────


async def test_under_ask_a_worktree_harness_asks_you(team: Team) -> None:
    """Ask asks before every change, a harness's in a managed worktree included."""
    _project_repo(team)
    team.turns.plans["coordinator"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness(worktree=True)

    _ok(await team.start(console_ctx(team.rig, elevated="on"), spawn_agent("coordinator")))

    row = await team.pending()
    assert row["params"]["requested_by_agent"] == "researcher"
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])
    researcher = team.child_of(team.child_of(PARENT_KEY))
    assert _ok(team.turns.outcomes[researcher])["permission_mode"] == "ask"
    # The row keeps the mode without the turn's part: nothing derived is stored.
    harness_key = team.child_of(researcher)
    session = await team.rig.sessions.get_session(harness_key)
    assert session.origin["permission_mode"] == "approve-all"


async def test_under_ask_an_explicit_owner_worktree_mode_still_wins(team: Team) -> None:
    _project_repo(team)
    team.rig.config.acp.owner_worktree_mode = "approve-all"
    team.turns.plans["coordinator"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness(worktree=True)

    _ok(await team.start(console_ctx(team.rig, elevated="on"), spawn_agent("coordinator")))

    await team.settle(lambda: team.harness.decisions == ["allow_once"])
    assert team.queue.list_pending("acp") == []


async def test_a_dm_at_ask_gets_the_worktree_harness_prompt(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_approvers(monkeypatch)
    _project_repo(team)
    await team.rig.sessions.create(DM_KEY, agent_id="main")
    team.turns.plans["researcher"] = spawn_harness(worktree=True)

    _ok(await team.start(channel_ctx(team.rig, OWNER), spawn_agent("researcher")))

    row = await team.pending()
    await team.settle(lambda: bool(team.dm_sent))
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])


async def test_under_bypass_a_live_checkout_harness_still_asks_you(team: Team) -> None:
    """The turn's mode never widens ``[acp].permission_mode``: only a worktree follows it."""
    _project_repo(team)
    team.turns.plans["coordinator"] = spawn_agent("researcher")
    team.turns.plans["researcher"] = spawn_harness()

    _ok(await team.start(console_ctx(team.rig, elevated="full"), spawn_agent("coordinator")))

    row = await team.pending()
    team.queue.resolve(row["id"], False, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["reject_once"])


async def test_the_same_team_in_the_live_checkout_still_asks_you(team: Team) -> None:
    _project_repo(team)

    _, out = await _team_spawn(team)  # no worktree: its own folder, in your checkout

    assert _ok(out)["permission_mode"] == "ask"
    row = await team.pending()
    assert row["params"]["requested_by_agent"] == "researcher"
    team.queue.resolve(row["id"], False, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["reject_once"])


async def test_owner_worktree_mode_ask_brings_the_prompt_back(team: Team) -> None:
    _project_repo(team)
    team.rig.config.acp.owner_worktree_mode = "ask"

    _, out = await _team_spawn(team, worktree=True)

    assert _ok(out)["permission_mode"] == "ask"
    row = await team.pending()
    team.queue.resolve(row["id"], True, resolved_by="operator")
    await team.settle(lambda: team.harness.decisions == ["allow_once"])


@pytest.mark.parametrize(
    ("setting", "decision"),
    [
        ({"agent_permission_modes": {"researcher": "approve-reads"}}, None),
        ({"agent_permission_modes": {"researcher": "deny-all"}}, "reject_once"),
        ({"permission_mode": "deny-all"}, "reject_once"),
    ],
    ids=["agent-entry-asks-for-edits", "agent-entry-deny-all", "gateway-deny-all"],
)
async def test_an_agents_entry_and_a_gateway_wide_stop_win_in_the_worktree(
    team: Team, setting: dict[str, Any], decision: str | None
) -> None:
    _project_repo(team)
    for name, value in setting.items():
        setattr(team.rig.config.acp, name, value)

    _, out = await _team_spawn(team, worktree=True)

    if decision is None:
        # approve-reads: the edit comes to you, as that agent's entry says.
        assert _ok(out)["permission_mode"] == "approve-reads"
        row = await team.pending()
        team.queue.resolve(row["id"], False, resolved_by="operator")
        await team.settle(lambda: team.harness.decisions == ["reject_once"])
    else:
        await team.settle(lambda: team.harness.decisions == [decision])
        assert team.queue.list_pending("acp") == []


@pytest.mark.parametrize("who", ["stranger", "api", "cron"])
async def test_a_worktree_changes_nothing_for_a_chain_you_did_not_start(
    team: Team, who: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_approvers(monkeypatch)
    _project_repo(team)
    ctx = {"stranger": channel_ctx, "api": api_ctx, "cron": cron_ctx}[who](
        team.rig, *([STRANGER] if who == "stranger" else [])
    )
    agent = "main" if who == "cron" else "researcher"
    team.turns.plans[agent] = spawn_harness(worktree=True)
    _ok(await team.start(ctx, spawn_agent(agent)))
    child = team.child_of(ctx.session_key or "")
    await team.settle(lambda: child in team.turns.outcomes)

    out = team.turns.outcomes[child]
    if who == "cron":
        assert "runtime='acp' is unavailable in a scheduled run" in out
    else:
        assert out.startswith("ERROR: ACP_AGENT_NOT_ALLOWED") and "unattended" in out
    assert team.harness.calls == [] and team.queue.list_pending("acp") == []
