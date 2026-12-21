"""Team jobs scheduled from your own direct message (``cron`` tool).

Your own DM (``permissions.owner_dm_mode``) may create a job that delegates to
subagents and runs as another configured agent (``agent_id``), delivered back to
that DM. The job is marked as created there and never runs above what your DM may
do unattended: ``bypass`` only when your DM itself runs warned commands without
asking, otherwise no elevation at all, so a warned command in it is refused rather
than run. Scripts stay console-only. Every other caller keeps every refusal,
including a turn your DM queued, woke or spawned.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin.control as control_mod
from agentos.channels.types import DIRECT_1TO1_METADATA_KEY, IncomingMessage
from agentos.gateway import channel_dispatch
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.gateway.auth import AccessContext, ConnectionSurface
from agentos.gateway.routing import (
    build_channel_route_envelope,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.rpc import RpcContext, RpcHandlerError
from agentos.gateway.rpc_cron import _handle_cron_update
from agentos.gateway.setup_channels import SetupChannelApprovals
from agentos.permissions import (
    CRON_OWNER_DM_REQUESTER,
    CRON_REQUESTER_KEY,
    owner_dm_cron_elevation,
)
from agentos.sandbox.integration import reset_runtime
from agentos.sandbox.intent_cache import reset_intent_cache
from agentos.scheduler.handlers import _build_cron_tool_context
from agentos.scheduler.ops import SchedulerOps
from agentos.scheduler.payloads import make_agent_turn_payload, payload_agent_id
from agentos.scheduler.persistence import JobStore
from agentos.scheduler.routing import build_cron_route_envelope
from agentos.scheduler.types import DeliveryMode, ScheduleKind, SessionTarget
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    OWNER_DM_REQUESTER,
    authority_from_context,
    authority_to_metadata,
)
from agentos.tools.builtin import shell
from agentos.tools.builtin.control import cron as cron_tool
from agentos.tools.types import (
    CallerKind,
    ToolContext,
    ToolError,
    UnsupportedSurfaceError,
    current_tool_context,
)

OWNER = "4242"
STRANGER = "9999"
DM_KEY = f"agent:main:tg:direct:{OWNER}"
_SCHEDULE = {"kind": "cron", "expr": "0 8 * * *"}
_TASK = "Plan today's content and assign it to the team"


# ── Fixtures ─────────────────────────────────────────────────────────────────


class _Channel:
    """An admitted channel adapter named ``tg``."""

    name = "tg"

    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(admit=True, admission=None, admission_validator=None)

    def is_group_mentioned(self, _msg: Any) -> bool:
        return True


class _OpsScheduler:
    def __init__(self, ops: SchedulerOps) -> None:
        self._ops = ops

    async def list_jobs(self) -> list[Any]:
        return await self._ops.list_all()

    async def add_job(self, name: str, **kwargs: Any) -> Any:
        return await self._ops.add(name=name, **kwargs)

    async def get_job(self, job_id: str) -> Any | None:
        return await self._ops.get(job_id)

    async def update_job(self, job_id: str, **patch: Any) -> Any:
        return await self._ops.update(job_id, **patch)

    async def remove_job(self, job_id: str) -> bool:
        return await self._ops.remove(job_id)

    async def run_job_now(self, job_id: str) -> Any:
        return SimpleNamespace(status="ok", execution=None)


def _config(owner_dm_mode: str = "on", default_mode: str = "bypass") -> Any:
    return SimpleNamespace(
        permissions=SimpleNamespace(
            default_mode=default_mode, cron_default_mode="bypass", owner_dm_mode=owner_dm_mode
        ),
        agents=[
            SimpleNamespace(id="cmo", enabled=True),
            SimpleNamespace(id="retired", enabled=False),
        ],
    )


@pytest.fixture
def approvers(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = SimpleNamespace(name="tg", type="telegram", enabled=True, setup_approvers=[OWNER])
    config = SimpleNamespace(channels=SimpleNamespace(channels=[entry]))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )


@pytest.fixture
async def sched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approvers: None):
    store = JobStore(str(tmp_path / "cron.db"))
    await store.open()
    scheduler = _OpsScheduler(SchedulerOps(store))
    monkeypatch.setattr(control_mod, "_scheduler", scheduler)
    monkeypatch.setattr(control_mod, "_gateway_config", _config())
    try:
        yield scheduler
    finally:
        await store.close()


def _set_mode(monkeypatch: pytest.MonkeyPatch, mode: str, default_mode: str = "bypass") -> None:
    monkeypatch.setattr(control_mod, "_gateway_config", _config(mode, default_mode))


def _route(sender: str = OWNER, *, is_group: bool = False) -> Any:
    """One inbound Telegram message, through the channel's real admission."""
    key = "agent:main:tg:group:-100" if is_group else f"agent:main:tg:direct:{sender}"
    metadata: dict[str, Any] = {"is_group": is_group}
    if not is_group:
        metadata[DIRECT_1TO1_METADATA_KEY] = True
    msg = IncomingMessage(sender_id=sender, channel_id=sender, content="hi", metadata=metadata)
    envelope = build_channel_route_envelope(msg, session_key=key, session_prefix="tg")
    assert not channel_dispatch._should_skip_unmentioned(_Channel(), msg, key, envelope)
    return envelope


def _chat(envelope: Any, mode: str | None = "on") -> ToolContext:
    return tool_context_from_envelope(envelope, default_elevated="bypass", owner_dm_mode=mode)


def _your_dm(mode: str = "on") -> ToolContext:
    return _chat(_route(), mode)


def _console(mode: str = "bypass") -> ToolContext:
    return tool_context_from_envelope(
        build_web_route_envelope(session_key="agent:main:main", conn_id="c1"),
        default_elevated=mode,
    )


def _queued_on_console(ctx: ToolContext, key: str = "agent:main:main") -> ToolContext:
    """The turn *ctx* queues on a console session with ``sessions_send``."""
    web = build_web_route_envelope(session_key=key, conn_id="c1")
    web.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(authority_from_context(ctx))
    return tool_context_from_envelope(web, default_elevated="bypass")


async def _call(ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
    token = current_tool_context.set(ctx)
    try:
        return json.loads(await cron_tool(**kwargs))
    finally:
        current_tool_context.reset(token)


async def _add_team_job(ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "action": "add",
        "schedule": _SCHEDULE,
        "task": _TASK,
        "job_kind": "agent_turn",
        "agent_id": "cmo",
        "tool_policy": {"delegation": True},
    }
    params.update(kwargs)
    return await _call(ctx, **params)


def _run_ctx(job: Any, *, mode: str | None, default_mode: str = "bypass") -> ToolContext:
    """The tool context a run of *job* gets, on the legacy turn-runner path."""
    return _build_cron_tool_context(
        payload_agent_id(job.payload),
        job,
        default_elevated=default_mode if default_mode != "off" else None,
        cron_default_elevated="bypass",
        owner_dm_mode=mode,
    )


def _runtime_run_ctx(job: Any, *, mode: str | None) -> ToolContext:
    """The tool context a run of *job* gets, on the task-runtime path."""
    envelope = build_cron_route_envelope(
        job, session_key=f"cron:{job.id}", agent_id=payload_agent_id(job.payload)
    )
    return tool_context_from_envelope(envelope, default_elevated="bypass", owner_dm_mode=mode)


def _offered(ctx: ToolContext, name: str) -> bool:
    return name not in ctx.denied_tools and (ctx.allowed_tools is None or name in ctx.allowed_tools)


@pytest.fixture
def exec_env(monkeypatch: pytest.MonkeyPatch):
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()
    monkeypatch.setattr(shell, "_sandbox_effectively_off", lambda: True)
    elevate = shell._elevate_current_call.set(False)
    yield get_approval_queue()
    shell._elevate_current_call.reset(elevate)
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()


async def _warned_command(ctx: ToolContext, *, warned: bool = True) -> Any:
    """A warnlisted command, classed the way ``exec_command`` classes it for *ctx*.

    ``warned=False``: an ordinary command the warnlist does not name. Only the
    approval gate is called; nothing is run.
    """
    command = "rm dummy-target.txt" if warned else "touch dummy-target.txt"
    verdict = SimpleNamespace(
        needs_approval=warned, reason="command requires approval" if warned else ""
    )
    token = current_tool_context.set(ctx)
    try:
        action, warning = shell._command_action(command, verdict)
        return await shell._check_exec_approval(
            "exec_command", command, None, warning, None, False, action=action
        )
    finally:
        current_tool_context.reset(token)


# ── Your DM schedules a team job for another agent ───────────────────────────


async def test_your_dm_schedules_a_delegating_job_for_the_cmo(sched) -> None:
    added = await _add_team_job(_your_dm())

    # The reply says who runs it and that it may hand work to the team.
    assert (added["agent_id"], added["delegation"]) == ("cmo", True)

    job = await sched.get_job(added["job_id"])
    assert payload_agent_id(job.payload) == "cmo"
    assert job.session_target == SessionTarget.ISOLATED
    assert job.tool_policy["delegation"] is True
    assert job.tool_policy["elevated"] == "off"
    assert job.tool_policy[CRON_REQUESTER_KEY] == CRON_OWNER_DM_REQUESTER
    # Results come back to the DM it was created from.
    assert job.delivery.mode == DeliveryMode.ORIGIN
    assert job.delivery.channel_id == OWNER
    assert job.creator_session_key == DM_KEY
    # Each run is the CMO's turn, and it may start (and wait for) its team.
    for run in (_run_ctx(job, mode="on"), _runtime_run_ctx(job, mode="on")):
        assert run.agent_id == "cmo"
        assert run.caller_kind is CallerKind.CRON
        assert _offered(run, "sessions_spawn")
        assert _offered(run, "sessions_yield")
        assert not _offered(run, "exec_command")
        assert not _offered(run, "acp")
        assert not _offered(run, "cron")
        assert run.elevated is None


async def test_your_dm_manages_the_cmos_jobs_by_naming_it(sched) -> None:
    dm = _your_dm()
    added = await _add_team_job(dm)

    listed = await _call(dm, action="list", agent_id="cmo")
    assert [job["job_id"] for job in listed["jobs"]] == [added["job_id"]]
    assert (await _call(dm, action="list"))["jobs"] == []
    got = await _call(dm, action="get", job_id=added["job_id"], agent_id="cmo")
    assert got["job"]["from_your_dm"] is True
    assert got["job"]["delegation"] is True
    with pytest.raises(ToolError, match="different profile"):
        await _call(dm, action="get", job_id=added["job_id"])
    # It created the job, so it may run, edit and remove it there.
    await _call(dm, action="run", job_id=added["job_id"], agent_id="cmo")
    await _call(
        dm, action="update", job_id=added["job_id"], agent_id="cmo", task="Plan this week instead"
    )
    job = await sched.get_job(added["job_id"])
    assert job.payload["task"] == "Plan this week instead"
    assert payload_agent_id(job.payload) == "cmo"
    assert job.tool_policy["delegation"] is True
    assert job.tool_policy[CRON_REQUESTER_KEY] == CRON_OWNER_DM_REQUESTER
    await _call(dm, action="remove", job_id=added["job_id"], agent_id="cmo")
    assert await sched.get_job(added["job_id"]) is None


@pytest.mark.parametrize("agent_id", ["ghost", "retired"])
async def test_agent_id_must_be_a_configured_agent(sched, agent_id: str) -> None:
    for caller in (_your_dm(), _console()):
        with pytest.raises(ToolError, match="not a configured agent"):
            await _add_team_job(caller, agent_id=agent_id)
    assert await sched.list_jobs() == []


@pytest.mark.parametrize("session_target", ["current", "session"])
async def test_a_job_for_another_agent_runs_isolated(sched, session_target: str) -> None:
    with pytest.raises(ToolError, match="isolated"):
        await _add_team_job(_console(), session_target=session_target, target_session_key="k")
    assert await sched.list_jobs() == []


async def test_scripts_stay_console_only_from_your_dm(sched) -> None:
    dm = _your_dm("bypass")
    with pytest.raises(ToolError, match="script"):
        await _call(dm, action="add", schedule=_SCHEDULE, job_kind="script", script="report.sh")
    with pytest.raises(ToolError, match="script"):
        await _add_team_job(dm, script="collect.sh")
    assert await sched.list_jobs() == []


# ── Nobody else gets it ──────────────────────────────────────────────────────


def _not_you() -> dict[str, ToolContext]:
    dm = _your_dm("bypass")
    queued_on_dm = _route()
    queued_on_dm.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(
        authority_from_context(dm)
    )
    child = tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key="agent:main:subagent:s1",
            parent_session_key=DM_KEY,
            run_id="r1",
            authority=authority_from_context(dm),
        )
    )
    first_hop = _queued_on_console(dm)
    return {
        "a-strangers-dm": _chat(_route(STRANGER), "bypass"),
        "you-in-a-group": _chat(_route(is_group=True), "bypass"),
        "your-dm-with-the-mode-off": _your_dm_off(),
        "an-agent": ToolContext(caller_kind=CallerKind.AGENT, session_key="agent:main:webchat:a"),
        "a-turn-queued-on-your-dm": _chat(queued_on_dm, "bypass"),
        "your-dm-via-a-console-session": first_hop,
        "your-dm-via-two-console-hops": _queued_on_console(
            _queued_on_console(first_hop, "agent:main:other")
        ),
        "a-subagent-of-your-dm-via-a-console": _queued_on_console(child),
    }


def _your_dm_off() -> ToolContext:
    return _chat(_route(), None)


_NOT_YOU = [
    "a-strangers-dm",
    "you-in-a-group",
    "your-dm-with-the-mode-off",
    "an-agent",
    "a-turn-queued-on-your-dm",
    "your-dm-via-a-console-session",
    "your-dm-via-two-console-hops",
    "a-subagent-of-your-dm-via-a-console",
]


@pytest.mark.parametrize("who", _NOT_YOU)
async def test_no_one_else_can_name_another_agent(sched, who: str) -> None:
    caller = _not_you()[who]

    with pytest.raises(ToolError, match="agent_id is only accepted"):
        await _call(
            caller,
            action="add",
            schedule=_SCHEDULE,
            task=_TASK,
            job_kind="agent_turn",
            agent_id="cmo",
        )
    assert await sched.list_jobs() == []


@pytest.mark.parametrize("who", _NOT_YOU)
async def test_no_one_else_can_give_a_job_delegation_or_elevation(sched, who: str) -> None:
    caller = _not_you()[who]

    for tool_policy in ({"delegation": True}, {"elevated": "bypass"}):
        with pytest.raises(ToolError, match="tool_policy|requires an interactive"):
            await _add_team_job(caller, agent_id=None, tool_policy=tool_policy)
    assert await sched.list_jobs() == []


async def test_a_turn_your_dm_queued_records_you_and_still_gets_chat_rules(sched) -> None:
    hop = _queued_on_console(_your_dm("bypass"))
    assert hop.authority_ceiling is not None
    assert hop.authority_ceiling.caller_kind == OWNER_DM_REQUESTER

    added = await _call(hop, action="add", schedule=_SCHEDULE, task=_TASK, job_kind="agent_turn")

    job = await sched.get_job(added["job_id"])
    assert job.tool_policy["elevated"] == "off"
    assert "delegation" not in job.tool_policy
    # Not marked as your DM's either, so your DM's leeway on its own jobs is not reached.
    assert CRON_REQUESTER_KEY not in job.tool_policy


# ── Elevation is capped at what your DM may do unattended ────────────────────


@pytest.mark.parametrize("mode", ["on", "bypass"])
async def test_full_is_never_offered_from_your_dm(sched, monkeypatch, mode: str) -> None:
    _set_mode(monkeypatch, mode)
    with pytest.raises(ToolError, match="'bypass' at most"):
        await _add_team_job(_your_dm(mode), tool_policy={"elevated": "full"})
    assert await sched.list_jobs() == []


async def test_under_on_a_job_from_your_dm_cannot_be_elevated(sched) -> None:
    with pytest.raises(ToolError, match="higher permission mode than this chat"):
        await _add_team_job(_your_dm("on"), tool_policy={"delegation": True, "elevated": "bypass"})
    assert await sched.list_jobs() == []


async def test_a_chat_you_set_to_ask_cannot_schedule_an_auto_job(sched, monkeypatch) -> None:
    """The config would let your DM give Auto; this session is in Ask (/permissions ask)."""
    _set_mode(monkeypatch, "bypass")
    with pytest.raises(ToolError, match="higher permission mode than this chat"):
        await _add_team_job(_your_dm("on"), tool_policy={"elevated": "bypass"})
    assert await sched.list_jobs() == []


async def test_with_the_sandbox_on_a_job_from_your_dm_cannot_be_elevated(
    sched, monkeypatch
) -> None:
    _set_mode(monkeypatch, "bypass", default_mode="off")
    with pytest.raises(ToolError, match="nobody to ask"):
        await _add_team_job(_your_dm("bypass"), tool_policy={"elevated": "bypass"})


async def test_under_auto_a_job_from_your_dm_is_refused_a_warned_command_at_once(
    sched, monkeypatch, exec_env
) -> None:
    """``owner_dm_mode = "bypass"`` is Auto: the job runs ordinary commands unasked.
    One on the warnlist, which your DM would ask about, is refused at once: nobody
    answers a job, so nothing waits in the queue."""
    _set_mode(monkeypatch, "bypass")
    added = await _add_team_job(
        _your_dm("bypass"), tool_policy={"delegation": True, "elevated": "bypass"}
    )
    job = await sched.get_job(added["job_id"])
    assert job.tool_policy["elevated"] == "bypass"

    run = _run_ctx(job, mode="bypass")
    assert run.elevated == "bypass"
    assert _offered(run, "exec_command")
    # The same as your DM itself does under Auto: an ordinary command, no prompt.
    assert await _warned_command(run, warned=False) is None
    assert exec_env.list_pending("exec") == []
    # A warned one is refused at once: it does not run and nothing is queued.
    monkeypatch.setattr(shell, "_APPROVAL_RETRY_WAIT_SECONDS", 60.0)
    shell._elevate_current_call.set(False)
    with pytest.raises(ToolError, match="this run is unattended"):
        await _warned_command(run)
    assert shell._elevate_current_call.get() is False
    assert exec_env.list_pending("exec") == []


@pytest.fixture
def session_bypass():
    """``/permissions bypass`` (or "Allow for this session") granted in your DM."""
    from agentos.gateway import chat_permissions

    chat_permissions.set_session_mode(DM_KEY, "bypass")
    try:
        yield
    finally:
        chat_permissions.forget_session(DM_KEY)


async def test_a_session_grant_in_your_dm_does_not_raise_its_jobs(
    sched, exec_env, session_bypass
) -> None:
    # owner_dm_mode stays "on"; only this chat session was raised to bypass.
    dm = _your_dm("on")
    assert dm.elevated == "bypass"

    with pytest.raises(ToolError, match="nobody to ask"):
        await _add_team_job(dm, tool_policy={"delegation": True, "elevated": "bypass"})
    added = await _add_team_job(dm)
    current = await _add_team_job(dm, agent_id=None, session_target="current")

    for job_id in (added["job_id"], current["job_id"]):
        job = await sched.get_job(job_id)
        assert job.tool_policy["elevated"] == "off"
        assert job.tool_policy[CRON_REQUESTER_KEY] == CRON_OWNER_DM_REQUESTER
        runs = [
            _run_ctx(job, mode="on"),
            _runtime_run_ctx(job, mode="on"),
            # Even a run on the very session that holds the grant.
            tool_context_from_envelope(
                build_cron_route_envelope(
                    job, session_key=DM_KEY, agent_id=payload_agent_id(job.payload)
                ),
                default_elevated="bypass",
                owner_dm_mode="on",
            ),
        ]
        for run in runs:
            assert run.elevated is None
            assert not _offered(run, "exec_command")
            with pytest.raises(UnsupportedSurfaceError, match="unattended"):
                await _warned_command(run)
    assert exec_env.list_pending("exec") == []


def test_the_cap_follows_your_dm_and_your_console() -> None:
    assert owner_dm_cron_elevation("bypass", "bypass") == "bypass"
    assert owner_dm_cron_elevation("bypass", "full") == "bypass"
    assert owner_dm_cron_elevation("bypass", "on") is None
    assert owner_dm_cron_elevation("bypass", None) is None
    assert owner_dm_cron_elevation("on", "full") is None
    assert owner_dm_cron_elevation(None, "full") is None
    assert CRON_OWNER_DM_REQUESTER == OWNER_DM_REQUESTER


# ── A warned command in such a job is refused, never run silently ────────────


async def test_a_warned_command_in_a_job_from_your_dm_is_refused(sched, exec_env) -> None:
    added = await _add_team_job(_your_dm("on"))
    job = await sched.get_job(added["job_id"])

    for run in (_run_ctx(job, mode="on"), _runtime_run_ctx(job, mode="on")):
        assert not _offered(run, "exec_command")
        with pytest.raises(UnsupportedSurfaceError, match="unattended"):
            await _warned_command(run)
    assert exec_env.list_pending("exec") == []


@pytest.mark.parametrize(
    ("mode", "default_mode"),
    [
        pytest.param("on", "bypass", id="your-dm-now-asks"),
        pytest.param(None, "bypass", id="owner-dm-mode-now-off"),
        pytest.param("bypass", "off", id="sandbox-now-on"),
    ],
)
async def test_a_bypass_job_from_your_dm_is_capped_again_at_each_run(
    sched, monkeypatch, exec_env, mode: str | None, default_mode: str
) -> None:
    _set_mode(monkeypatch, "bypass")
    added = await _add_team_job(
        _your_dm("bypass"), tool_policy={"delegation": True, "elevated": "bypass"}
    )
    job = await sched.get_job(added["job_id"])

    run = _run_ctx(job, mode=mode, default_mode=default_mode)

    assert run.elevated is None
    assert not _offered(run, "exec_command")
    assert _offered(run, "sessions_spawn")
    with pytest.raises(UnsupportedSurfaceError, match="unattended"):
        await _warned_command(run)
    assert exec_env.list_pending("exec") == []


async def test_a_marker_on_a_job_only_ever_lowers_it(sched) -> None:
    # A console job that carries the marker (e.g. written by hand) is capped too.
    job = await sched.add_job(
        name="hand-written",
        handler_key="agent_run",
        payload=make_agent_turn_payload(_TASK, "cmo"),
        session_target=SessionTarget.ISOLATED,
        schedule_kind=ScheduleKind.CRON,
        schedule_value="0 8 * * *",
        tool_policy={"elevated": "full", CRON_REQUESTER_KEY: CRON_OWNER_DM_REQUESTER},
    )
    assert _run_ctx(job, mode="bypass").elevated == "bypass"
    assert _run_ctx(job, mode="on").elevated is None
    assert _runtime_run_ctx(job, mode=None).elevated is None


# ── Console jobs stay the console's ──────────────────────────────────────────


async def test_your_console_is_unchanged(sched) -> None:
    added = await _add_team_job(
        _console("full"), tool_policy={"delegation": True, "elevated": "full"}
    )
    # The model's tool call gives a job no mode above the session's own.
    with pytest.raises(ToolError, match="higher permission mode"):
        await _add_team_job(_console(), tool_policy={"delegation": True, "elevated": "full"})
    job = await sched.get_job(added["job_id"])
    assert payload_agent_id(job.payload) == "cmo"
    assert job.tool_policy == {"delegation": True, "elevated": "full"}
    assert _run_ctx(job, mode="on").elevated == "full"
    plain = await _call(
        _console(), action="add", schedule=_SCHEDULE, task=_TASK, job_kind="agent_turn"
    )
    plain_job = await sched.get_job(plain["job_id"])
    assert payload_agent_id(plain_job.payload) == "main"
    assert (plain["agent_id"], plain["delegation"]) == ("main", False)
    # No mode named: the job gets the console's own mode, never above Auto.
    assert plain_job.tool_policy == {"elevated": "bypass"}
    assert _run_ctx(plain_job, mode="on").elevated == "bypass"


@pytest.mark.parametrize(
    ("console_mode", "token"),
    [
        pytest.param("on", "on", id="ask"),
        pytest.param("bypass", "bypass", id="auto"),
        # A job that asks about nothing has to be asked for by name.
        pytest.param("full", "bypass", id="bypass-is-capped-at-auto"),
    ],
)
async def test_a_console_job_that_names_no_mode_gets_the_consoles_capped_at_auto(
    sched, console_mode: str, token: str
) -> None:
    console = tool_context_from_envelope(
        build_web_route_envelope(session_key="agent:main:main", conn_id="c1"),
        default_elevated=console_mode,
    )
    plain = await _call(
        console, action="add", schedule=_SCHEDULE, task=_TASK, job_kind="agent_turn"
    )
    pinned = await _call(
        console,
        action="add",
        schedule=_SCHEDULE,
        task=_TASK,
        job_kind="agent_turn",
        tool_policy={"elevated": "off"},
    )
    reminder = await _call(console, action="add", schedule=_SCHEDULE, task="stand up")

    assert (await sched.get_job(plain["job_id"])).tool_policy == {"elevated": token}
    # Named, it is left as it is; and only an agent_turn job has a mode at all.
    assert (await sched.get_job(pinned["job_id"])).tool_policy == {"elevated": "off"}
    assert not (await sched.get_job(reminder["job_id"])).tool_policy


async def test_your_dm_cannot_grant_or_edit_a_console_job(sched) -> None:
    dm = _your_dm()
    # A console job that names no mode runs at the console's (Auto): it is an
    # elevated job, and those are the console's to edit.
    plain = await _call(
        _console(), action="add", schedule=_SCHEDULE, task=_TASK, job_kind="agent_turn"
    )
    with pytest.raises(ToolError, match="interactive CLI or Web"):
        await _call(dm, action="update", job_id=plain["job_id"], tool_policy={"delegation": True})
    # One the console pinned unelevated is still not your direct message's to grant.
    pinned = await _call(
        _console(),
        action="add",
        schedule=_SCHEDULE,
        task=_TASK,
        job_kind="agent_turn",
        tool_policy={"elevated": "off"},
    )
    with pytest.raises(ToolError, match="only be given to a job created there"):
        await _call(dm, action="update", job_id=pinned["job_id"], tool_policy={"delegation": True})
    for job_id in (plain["job_id"], pinned["job_id"]):
        assert "delegation" not in (await sched.get_job(job_id)).tool_policy
    delegating = await _add_team_job(_console(), agent_id=None)
    for action in ("run", "remove"):
        with pytest.raises(ToolError, match="console"):
            await _call(dm, action=action, job_id=delegating["job_id"])
    with pytest.raises(ToolError, match="interactive CLI or Web"):
        await _call(dm, action="update", job_id=delegating["job_id"], task="spawn fifty")
    with pytest.raises(ToolError, match="clone_from is unavailable"):
        await _call(dm, action="add", clone_from=delegating["job_id"])
    job = await sched.get_job(delegating["job_id"])
    assert job.payload["task"] == _TASK
    assert CRON_REQUESTER_KEY not in job.tool_policy


async def test_your_console_granting_a_dm_job_lifts_the_dm_cap() -> None:
    from agentos.scheduler.types import CronJob

    job = CronJob(
        id="job",
        name="plan",
        handler_key="agent_run",
        payload=make_agent_turn_payload(_TASK, "cmo"),
        session_target=SessionTarget.ISOLATED,
        tool_policy={
            "delegation": True,
            "elevated": "off",
            CRON_REQUESTER_KEY: CRON_OWNER_DM_REQUESTER,
        },
    )

    class _Sched:
        async def get_job(self, _job_id: str) -> Any:
            return job

        async def update_job(self, _job_id: str, **patch: Any) -> Any:
            for key, value in patch.items():
                setattr(job, key, value)
            return job

    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True
    )
    ctx = RpcContext(conn_id="c", access=access, cron_scheduler=_Sched())

    await _handle_cron_update({"id": "job", "elevated": "bypass"}, ctx)

    assert job.tool_policy == {"delegation": True, "elevated": "bypass"}


# ── Review round 1 ───────────────────────────────────────────────────────────


async def test_your_dm_cannot_stamp_the_owner_dm_mark_on_a_console_job(sched) -> None:
    dm = _your_dm()
    plain = await _call(
        _console(), action="add", schedule=_SCHEDULE, task=_TASK, job_kind="agent_turn"
    )
    forged = {CRON_REQUESTER_KEY: CRON_OWNER_DM_REQUESTER}
    with pytest.raises(ToolError, match="set by AgentOS"):
        await _call(dm, action="update", job_id=plain["job_id"], tool_policy=forged)
    # The console job runs at the console's mode (Auto): editing it is the console's.
    with pytest.raises(ToolError, match="interactive CLI or Web"):
        await _call(dm, action="update", job_id=plain["job_id"], tool_policy={"delegation": True})
    with pytest.raises(ToolError, match="set by AgentOS"):
        await _call(dm, action="add", clone_from=plain["job_id"], tool_policy=forged)
    with pytest.raises(ToolError, match="set by AgentOS"):
        await _add_team_job(dm, tool_policy={"delegation": True, **forged})
    job = await sched.get_job(plain["job_id"])
    assert job.tool_policy == {"elevated": "bypass"}
    assert len(await sched.list_jobs()) == 1


async def test_your_console_cannot_stamp_the_mark_either(sched) -> None:
    added = await _add_team_job(
        _console(), tool_policy={"delegation": True, CRON_REQUESTER_KEY: CRON_OWNER_DM_REQUESTER}
    )
    job = await sched.get_job(added["job_id"])
    assert job.tool_policy == {"delegation": True, "elevated": "bypass"}


async def test_your_dm_clones_its_own_job_and_the_clone_is_marked_again(sched) -> None:
    dm = _your_dm()
    added = await _add_team_job(dm)
    clone = await _call(dm, action="add", clone_from=added["job_id"], agent_id="cmo", name="second")
    job = await sched.get_job(clone["job_id"])
    assert job.tool_policy["delegation"] is True
    assert job.tool_policy[CRON_REQUESTER_KEY] == CRON_OWNER_DM_REQUESTER
    console_clone = await _call(
        _console(), action="add", clone_from=added["job_id"], agent_id="cmo"
    )
    console_job = await sched.get_job(console_clone["job_id"])
    assert CRON_REQUESTER_KEY not in console_job.tool_policy


def _rpc_edit(job: Any, agent: AgentBinding | None = None) -> RpcContext:
    class _Sched:
        async def get_job(self, _job_id: str) -> Any:
            return job

        async def update_job(self, _job_id: str, **patch: Any) -> Any:
            for key, value in patch.items():
                setattr(job, key, value)
            return job

    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True, agent=agent
    )
    return RpcContext(conn_id="c", access=access, cron_scheduler=_Sched(), config=_config())


def _dm_job(**policy: Any) -> Any:
    from agentos.scheduler.types import CronJob

    return CronJob(
        id="job",
        name="plan",
        handler_key="agent_run",
        payload=make_agent_turn_payload(_TASK, "cmo"),
        session_target=SessionTarget.ISOLATED,
        tool_policy={**policy, CRON_REQUESTER_KEY: CRON_OWNER_DM_REQUESTER},
    )


@pytest.mark.parametrize(
    ("stored", "edit"),
    [
        ({"delegation": True, "elevated": "bypass"}, {"name": "renamed", "elevated": "bypass"}),
        ({"delegation": True, "elevated": "off"}, {"name": "renamed", "elevated": False}),
        ({"delegation": True, "elevated": "off"}, {"elevated": False, "delegation": True}),
        ({"delegation": True, "elevated": "bypass"}, {"elevated": False}),
    ],
)
async def test_a_console_edit_that_grants_nothing_keeps_the_dm_cap(
    stored: dict[str, Any], edit: dict[str, Any]
) -> None:
    job = _dm_job(**stored)
    await _handle_cron_update({"id": "job", **edit}, _rpc_edit(job))
    assert job.tool_policy[CRON_REQUESTER_KEY] == CRON_OWNER_DM_REQUESTER
    assert _run_ctx(job, mode="on").elevated is None


@pytest.mark.parametrize(
    ("stored", "edit"),
    [
        ({"elevated": "off"}, {"delegation": True}),
        ({"delegation": True, "elevated": "bypass"}, {"elevated": "full"}),
        ({"delegation": True, "elevated": "off"}, {"elevated": None}),
    ],
)
async def test_a_console_edit_that_raises_a_grant_makes_it_a_console_job(
    stored: dict[str, Any], edit: dict[str, Any]
) -> None:
    job = _dm_job(**stored)
    await _handle_cron_update({"id": "job", **edit}, _rpc_edit(job))
    assert CRON_REQUESTER_KEY not in job.tool_policy


async def test_your_dm_runs_a_console_job_only_within_its_own_reach(sched, monkeypatch) -> None:
    plain = await _call(
        _console(), action="add", schedule=_SCHEDULE, task=_TASK, job_kind="agent_turn"
    )
    pinned = await _call(
        _console(),
        action="add",
        schedule=_SCHEDULE,
        task=_TASK,
        job_kind="agent_turn",
        tool_policy={"elevated": "off"},
    )
    reminder = await _call(_console(), action="add", schedule=_SCHEDULE, task="stand up")
    # A reminder runs no tools: it gets no mode.
    assert not (await sched.get_job(reminder["job_id"])).tool_policy
    # A job stored before jobs got a mode of their own: it runs at cron_default_mode.
    legacy = await sched.add_job(
        name="legacy",
        handler_key="agent_run",
        payload=make_agent_turn_payload(_TASK, "main"),
        session_target=SessionTarget.ISOLATED,
        schedule_kind=ScheduleKind.CRON,
        schedule_value="0 8 * * *",
    )
    assert not legacy.tool_policy
    # The console job got the console's mode (Auto), so firing it is the console's.
    assert (await sched.get_job(plain["job_id"])).tool_policy == {"elevated": "bypass"}
    with pytest.raises(ToolError, match="an elevated cron job.*AgentOS console"):
        await _call(_your_dm(), action="run", job_id=plain["job_id"])
    with pytest.raises(ToolError, match="cron_default_mode.*AgentOS console"):
        await _call(_your_dm(), action="run", job_id=legacy.id)
    await _call(_your_dm(), action="run", job_id=pinned["job_id"])
    await _call(_your_dm(), action="run", job_id=reminder["job_id"])
    # Under owner_dm_mode = "bypass" your DM reaches what cron_default_mode gives.
    _set_mode(monkeypatch, "bypass")
    await _call(_your_dm("bypass"), action="run", job_id=legacy.id)
    # A console job whose mode (Auto) is within your DM's own reach is yours to fire there.
    await _call(_your_dm("bypass"), action="run", job_id=plain["job_id"])


# ── Review round 2 ───────────────────────────────────────────────────────────

_AGENT_BINDINGS = [
    pytest.param(AgentBinding(via="token", agent_id="cmo", session_key="k"), id="token"),
    pytest.param(AgentBinding(via="process"), id="process"),
    pytest.param(AgentBinding(via="unbound"), id="unbound"),
]


def _job_for(agent: AgentBinding, **policy: Any) -> Any:
    """A DM job made from *agent*'s own session (an agent shell in that chat).

    An agent's connection sees and edits only jobs its own session, or one it
    spawned, created (``rpc_cron``); the gates below are about such a job.
    """
    job = _dm_job(**policy)
    if agent.session_key:
        job.creator_session_key = agent.session_key
    return job


def _refused_as_missing(agent: AgentBinding) -> bool:
    """A binding that names no session sees no job at all."""
    return agent.recognized and not agent.session_key


@pytest.mark.parametrize("agent", _AGENT_BINDINGS)
@pytest.mark.parametrize(
    "edit",
    [
        {"elevated": None, "message": "run anything"},
        {"toolPolicy": {}},
        {"toolPolicy": {"allow": ["read_file"]}, "name": "renamed"},
    ],
)
async def test_an_agent_cannot_unpin_a_dm_job_to_lift_its_cap(
    agent: AgentBinding, edit: dict[str, Any]
) -> None:
    job = _job_for(agent, elevated="off")
    if _refused_as_missing(agent):
        with pytest.raises(KeyError):
            await _handle_cron_update({"id": "job", **edit}, _rpc_edit(job, agent))
    else:
        with pytest.raises(RpcHandlerError, match="Clearing this cron job's elevated"):
            await _handle_cron_update({"id": "job", **edit}, _rpc_edit(job, agent))
    assert job.tool_policy == {"elevated": "off", CRON_REQUESTER_KEY: CRON_OWNER_DM_REQUESTER}
    assert job.payload["task"] == _TASK
    assert _run_ctx(job, mode="on").elevated is None


@pytest.mark.parametrize("agent", _AGENT_BINDINGS)
async def test_an_agent_cannot_unpin_a_console_job_either(agent: AgentBinding) -> None:
    job = _job_for(agent, elevated="off")
    job.tool_policy.pop(CRON_REQUESTER_KEY)
    if _refused_as_missing(agent):
        with pytest.raises(KeyError):
            await _handle_cron_update({"id": "job", "elevated": None}, _rpc_edit(job, agent))
    else:
        with pytest.raises(RpcHandlerError, match="Clearing this cron job's elevated"):
            await _handle_cron_update({"id": "job", "elevated": None}, _rpc_edit(job, agent))
    assert job.tool_policy == {"elevated": "off"}


@pytest.mark.parametrize("agent", _AGENT_BINDINGS)
@pytest.mark.parametrize(
    "edit",
    [
        {"toolPolicy": {"elevated": "off"}, "message": "new prompt"},
        {"elevated": False, "name": "renamed"},
        {"toolPolicy": {"elevated": "off", "deny": ["web_fetch"]}},
    ],
)
async def test_an_agent_edit_keeps_the_dm_mark_and_cap(
    agent: AgentBinding, edit: dict[str, Any]
) -> None:
    job = _job_for(agent, elevated="off")
    if _refused_as_missing(agent):
        with pytest.raises(KeyError):
            await _handle_cron_update({"id": "job", **edit}, _rpc_edit(job, agent))
    else:
        await _handle_cron_update({"id": "job", **edit}, _rpc_edit(job, agent))
    assert job.tool_policy[CRON_REQUESTER_KEY] == CRON_OWNER_DM_REQUESTER
    assert job.tool_policy["elevated"] == "off"
    assert _run_ctx(job, mode="on").elevated is None


async def test_an_agent_edit_never_drops_the_mark_even_when_the_policy_grants_more() -> None:
    # No agent edit raises a grant today (the gates above refuse it), but the
    # mark is kept for an agent's connection whatever the comparison says.
    agent = AgentBinding(via="token", agent_id="cmo", session_key="k")
    job = _job_for(agent)
    await _handle_cron_update({"id": "job", "name": "renamed"}, _rpc_edit(job, agent))
    await _handle_cron_update({"id": "job", "toolPolicy": {}}, _rpc_edit(job, agent))
    assert job.tool_policy == {CRON_REQUESTER_KEY: CRON_OWNER_DM_REQUESTER}


@pytest.mark.parametrize(
    "policy",
    [
        {"elevated": "off"},
        {"elevated": "off", "allow": ["read_file"]},
        {"delegation": True, "elevated": "off"},
    ],
)
async def test_your_console_replacing_the_policy_without_a_raise_keeps_the_dm_cap(
    policy: dict[str, Any],
) -> None:
    job = _dm_job(delegation=True, elevated="off")
    await _handle_cron_update({"id": "job", "toolPolicy": policy}, _rpc_edit(job))
    assert job.tool_policy[CRON_REQUESTER_KEY] == CRON_OWNER_DM_REQUESTER
    assert _run_ctx(job, mode="on").elevated is None


@pytest.mark.parametrize(
    "policy",
    [{}, {"elevated": "bypass"}, {"elevated": "off", "delegation": True}],
)
async def test_your_console_replacing_the_policy_with_a_raise_makes_it_a_console_job(
    policy: dict[str, Any],
) -> None:
    job = _dm_job(elevated="off")
    await _handle_cron_update({"id": "job", "toolPolicy": policy}, _rpc_edit(job))
    assert CRON_REQUESTER_KEY not in job.tool_policy


async def test_your_console_rename_keeps_the_mark_and_a_raise_drops_it() -> None:
    job = _dm_job(elevated="off")
    await _handle_cron_update({"id": "job", "name": "renamed"}, _rpc_edit(job))
    assert job.tool_policy[CRON_REQUESTER_KEY] == CRON_OWNER_DM_REQUESTER
    await _handle_cron_update({"id": "job", "elevated": "bypass"}, _rpc_edit(job))
    assert job.tool_policy == {"elevated": "bypass"}
