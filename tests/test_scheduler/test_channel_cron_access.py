"""Channel-callable cron tool.

Drives the contract:
- A Feishu / Slack chat user can create static reminders (reminder + isolated)
  and background tasks (agent_turn + isolated) — both are normal use cases the
  model picks up from "提醒我喝水" / "每天早上总结邮件" style prompts.
- target_session_key and tool_policy are unavailable from the channel
  protocol; Control clients manage cross-session jobs over cron RPC.
- list / remove / run are scoped to the current profile, so every connected
  session sees and manages the same profile-wide jobs.
- When session storage has not yet captured last_channel for a fresh chat,
  the tool synthesises a ReplyTargetSnapshot from the live ToolContext so the
  first cron call still binds delivery to the calling channel.
- No artificial active-job quota.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any

import pytest

import agentos.tools.builtin.control as control_mod
from agentos.scheduler.types import (
    CronJob,
    DeliveryConfig,
    ReplyTargetSnapshot,
    SessionTarget,
)
from agentos.tools.builtin.control import cron as cron_tool
from agentos.tools.registry import _default_registry
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolContext,
    current_tool_context,
)


@contextmanager
def _with_ctx(ctx: ToolContext):
    """Set/reset current_tool_context around a test body."""
    token = current_tool_context.set(ctx)
    try:
        yield
    finally:
        current_tool_context.reset(token)


# --- Tool visibility ------------------------------------------------------


def test_cron_visible_in_channel_default_profile() -> None:
    """Paired channel callers see the configured cron tool."""
    registered = _default_registry.get("cron")
    assert registered is not None
    assert registered.spec.exposed_by_default is True


def test_cron_spec_has_no_role_gate() -> None:
    rt = _default_registry.get("cron")
    assert rt is not None, "cron tool not registered"
    assert not hasattr(rt.spec, "owner_only")


# --- Fakes ----------------------------------------------------------------


class _FakeScheduler:
    def __init__(self, jobs: list[CronJob] | None = None) -> None:
        self.jobs: list[CronJob] = list(jobs or [])
        self.add_calls: list[dict[str, Any]] = []

    async def list_jobs(self):
        return list(self.jobs)

    async def add_job(self, **kwargs):
        self.add_calls.append(kwargs)
        job = CronJob(
            id=f"job-{len(self.jobs) + 1}",
            name=kwargs["name"],
            cron_expr=kwargs.get("schedule_value") or kwargs.get("schedule_raw", ""),
            schedule_raw=kwargs.get("schedule_value") or kwargs.get("schedule_raw", ""),
            handler_key=kwargs["handler_key"],
            payload=kwargs["payload"],
            session_target=kwargs["session_target"],
            session_key=kwargs["session_key"],
            origin_session_key=kwargs.get("origin_session_key", ""),
            delivery=kwargs.get("delivery") or DeliveryConfig(),
            creator_session_key=kwargs.get("creator_session_key", "") or "",
            creator_sender_id=kwargs.get("creator_sender_id", "") or "",
            tool_policy=kwargs.get("tool_policy") or {},
        )
        self.jobs.append(job)
        return job

    async def update_job(self, job_id, **patch):
        for job in self.jobs:
            if job.id == job_id:
                for k, v in patch.items():
                    setattr(job, k, v)
                return job
        return None

    async def remove_job(self, job_id):
        before = len(self.jobs)
        self.jobs = [j for j in self.jobs if j.id != job_id]
        return len(self.jobs) < before

    async def get_job(self, job_id):
        for job in self.jobs:
            if job.id == job_id:
                return job
        return None

    async def run_job_now(self, job_id):
        from types import SimpleNamespace

        return SimpleNamespace(
            status=SimpleNamespace(value="accepted"),
            execution=SimpleNamespace(success=True, summary="ran", error=None),
        )


def _channel_ctx(
    session_key: str,
    sender_id: str = "feishu-user-1",
    channel_kind: str = "feishu",
    channel_id: str = "oc_chat_001",
    agent_id: str = "main",
) -> ToolContext:
    return ToolContext(
        caller_kind=CallerKind.CHANNEL,
        interaction_mode=InteractionMode.INTERACTIVE,
        session_key=session_key,
        agent_id=agent_id,
        channel_kind=channel_kind,
        channel_id=channel_id,
        sender_id=sender_id,
        source_kind="channel",
        source_name=channel_kind,
    )


def _control_ctx(session_key: str = "agent:main:cli:control") -> ToolContext:
    return ToolContext(
        caller_kind=CallerKind.CLI,
        interaction_mode=InteractionMode.INTERACTIVE,
        session_key=session_key,
        agent_id="main",
    )


def _install_fake_infer(monkeypatch, snapshot: ReplyTargetSnapshot | None) -> None:
    """Patch infer_delivery so test calls do not hit real session storage."""
    from agentos.scheduler import delivery as delivery_mod
    from agentos.scheduler.types import DeliveryConfig as LocalDeliveryConfig
    from agentos.scheduler.types import DeliveryMode as LocalDeliveryMode

    async def _stub(session_storage, session_key, user_overrides):
        if snapshot is None:
            return LocalDeliveryConfig(mode=LocalDeliveryMode.NONE)
        return LocalDeliveryConfig(
            mode=LocalDeliveryMode.ORIGIN,
            channel_name=snapshot.channel_name,
            channel_id=snapshot.to,
            account_id=snapshot.account_id,
            thread_id=snapshot.thread_id,
            originating_reply_target=snapshot,
        )

    monkeypatch.setattr(delivery_mod, "infer_delivery", _stub)
    from agentos.tools.builtin import sessions as sessions_mod

    monkeypatch.setattr(sessions_mod, "_get_session_manager", lambda: object(), raising=False)


@pytest.fixture
def fake_scheduler(monkeypatch):
    sched = _FakeScheduler()
    control_mod.set_scheduler(sched)
    _install_fake_infer(
        monkeypatch,
        ReplyTargetSnapshot(
            channel_name="feishu",
            channel_type="feishu",
            to="oc_chat_001",
            account_id="",
            thread_id="",
        ),
    )
    yield sched
    control_mod.set_scheduler(None)  # type: ignore[arg-type]


def _seed_job(
    fake_scheduler: _FakeScheduler,
    *,
    job_id: str,
    creator_session_key: str = "",
    creator_sender_id: str = "",
    name: str = "x",
    agent_id: str = "main",
) -> None:
    fake_scheduler.jobs.append(
        CronJob(
            id=job_id,
            name=name,
            cron_expr="*/5 * * * *",
            payload={"kind": "reminder", "text": name, "agent_id": agent_id},
            creator_session_key=creator_session_key,
            creator_sender_id=creator_sender_id,
        )
    )


# --- Happy path: channel user creates a reminder -------------------------


async def test_channel_user_can_add_reminder(fake_scheduler) -> None:
    """Feishu user: '每分钟提醒我喝水' → cron tool creates the job."""
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        raw = await cron_tool(
            action="add",
            schedule={"kind": "every", "every_seconds": 60},
            task="提醒喝水",
            job_kind="reminder",
            session_target="isolated",
        )

    resp = json.loads(raw)
    assert resp["status"] == "scheduled"
    kwargs = fake_scheduler.add_calls[-1]
    assert kwargs["creator_sender_id"] == "feishu-user-1"
    assert kwargs["creator_session_key"] == "agent:main:feishu:user-1"
    assert kwargs["handler_key"] == "static_message"
    assert kwargs["session_target"] == SessionTarget.ISOLATED
    assert kwargs["delivery"].originating_reply_target.to == "oc_chat_001"
    assert kwargs["delivery"].mode.value == "origin"


async def test_channel_system_event_current_reminder_normalizes_to_static_message(
    fake_scheduler,
) -> None:
    """Model repair path: 'this session reminder' should not start an agent turn."""
    with _with_ctx(_channel_ctx("agent:main:webchat:user-1")):
        raw = await cron_tool(
            action="add",
            schedule={"kind": "every", "every_seconds": 60},
            task="提醒喝水",
            job_kind="system_event",
            session_target="current",
        )

    resp = json.loads(raw)
    assert resp["status"] == "scheduled"
    assert resp["payload_kind"] == "reminder"
    assert resp["session_target"] == "isolated"
    kwargs = fake_scheduler.add_calls[-1]
    assert kwargs["handler_key"] == "static_message"
    assert kwargs["session_target"] == SessionTarget.ISOLATED
    assert kwargs["session_key"] == ""
    assert kwargs["origin_session_key"] == "agent:main:webchat:user-1"
    assert kwargs["delivery"].originating_reply_target.to == "oc_chat_001"


async def test_channel_reminder_defaults_to_static_message(fake_scheduler) -> None:
    """Omitted job_kind/session_target is the natural-language reminder path."""
    with _with_ctx(_channel_ctx("agent:main:webchat:user-1")):
        raw = await cron_tool(
            action="add",
            schedule={"kind": "every", "every_seconds": 60},
            task="提醒喝水",
        )

    resp = json.loads(raw)
    assert resp["payload_kind"] == "reminder"
    assert resp["session_target"] == "isolated"
    kwargs = fake_scheduler.add_calls[-1]
    assert kwargs["handler_key"] == "static_message"
    assert kwargs["payload"]["kind"] == "reminder"
    assert kwargs["payload"]["text"] == "提醒喝水"


async def test_channel_user_can_schedule_isolated_agent_turn(fake_scheduler) -> None:
    """'每天早上总结邮件' is a legitimate non-reminder cron use case (#3 relaxed).

    The cron-triggered turn runs under CRON_AGENT_ALLOW, so scheduling
    isolated does not expand unattended tool access.
    """
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        raw = await cron_tool(
            action="add",
            schedule={"kind": "cron", "expr": "0 9 * * *"},
            task="总结昨日邮件",
            job_kind="agent_turn",
            session_target="isolated",
        )
    resp = json.loads(raw)
    assert resp["status"] == "scheduled"
    assert resp["session_target"] == "isolated"
    kwargs = fake_scheduler.add_calls[-1]
    assert kwargs["session_target"] == SessionTarget.ISOLATED
    assert kwargs["handler_key"] == "agent_run"


async def test_channel_add_uses_current_profile_instead_of_default_argument(
    fake_scheduler,
) -> None:
    with _with_ctx(
        _channel_ctx(
            "agent:research:feishu:user-1",
            agent_id="research",
        )
    ):
        await cron_tool(
            action="add",
            schedule={"kind": "every", "every_seconds": 60},
            task="profile reminder",
        )

    assert fake_scheduler.add_calls[-1]["payload"]["agent_id"] == "research"


# --- Privilege-only parameters stay blocked (no UX impact on normal calls)


async def test_channel_user_cannot_inject_target_session_key(fake_scheduler) -> None:
    """Model never emits this on a normal turn; silent drop would mislead."""
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        with pytest.raises(Exception, match="target_session_key"):
            await cron_tool(
                action="add",
                schedule={"kind": "every", "every_seconds": 300},
                task="leak",
                job_kind="agent_turn",
                session_target="session",
                target_session_key="agent:main:cli:control",
            )


async def test_channel_user_cannot_use_tool_policy(fake_scheduler) -> None:
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        with pytest.raises(Exception, match="tool_policy"):
            await cron_tool(
                action="add",
                schedule={"kind": "every", "every_seconds": 300},
                task="x",
                job_kind="system_event",
                session_target="main",
                tool_policy={"profile": "full"},
            )


async def test_channel_user_cannot_set_elevated(fake_scheduler) -> None:
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        with pytest.raises(Exception, match="tool_policy"):
            await cron_tool(
                action="add",
                schedule={"kind": "every", "every_seconds": 300},
                task="x",
                job_kind="agent_turn",
                tool_policy={"elevated": "bypass"},
            )


async def test_agent_caller_cannot_set_elevated(fake_scheduler) -> None:
    """Elevation hands an unattended job a real shell — operator surfaces only."""
    agent_ctx = ToolContext(
        caller_kind=CallerKind.AGENT,
        interaction_mode=InteractionMode.INTERACTIVE,
        session_key="agent:main:webchat:abc",
        agent_id="main",
    )
    with _with_ctx(agent_ctx):
        with pytest.raises(Exception, match="elevated"):
            await cron_tool(
                action="add",
                schedule={"kind": "every", "every_seconds": 300},
                task="x",
                job_kind="agent_turn",
                tool_policy={"elevated": "bypass"},
            )


async def test_cli_caller_can_set_elevated(fake_scheduler) -> None:
    with _with_ctx(_control_ctx()):
        await cron_tool(
            action="add",
            schedule={"kind": "every", "every_seconds": 300},
            task="x",
            job_kind="agent_turn",
            tool_policy={"elevated": "bypass"},
        )

    assert fake_scheduler.add_calls[-1]["tool_policy"] == {"elevated": "bypass"}


# --- Snapshot fallback from ctx -----------------------------------------


async def test_channel_user_without_session_snapshot_falls_back_to_ctx(monkeypatch) -> None:
    """If session storage has not captured last_channel yet, ctx.channel_*
    provides a usable snapshot — the first cron call from a fresh chat does
    NOT fail."""
    sched = _FakeScheduler()
    control_mod.set_scheduler(sched)
    _install_fake_infer(monkeypatch, snapshot=None)

    ctx = _channel_ctx(
        "agent:main:feishu:fresh-user",
        sender_id="feishu-user-fresh",
        channel_id="oc_chat_fresh",
    )
    try:
        with _with_ctx(ctx):
            raw = await cron_tool(
                action="add",
                schedule={"kind": "every", "every_seconds": 60},
                task="hi",
                job_kind="agent_turn",
                session_target="isolated",
            )
    finally:
        control_mod.set_scheduler(None)  # type: ignore[arg-type]

    assert json.loads(raw)["status"] == "scheduled"
    snap = sched.add_calls[-1]["delivery"].originating_reply_target
    assert snap.channel_name == "feishu"
    assert snap.to == "oc_chat_fresh"
    assert sched.add_calls[-1]["delivery"].mode.value == "origin"


# --- Profile-wide visibility and management -----------------------------


async def test_channel_user_list_shows_all_jobs_in_current_profile(fake_scheduler) -> None:
    _seed_job(
        fake_scheduler,
        job_id="mine",
        creator_session_key="agent:main:feishu:user-1",
        creator_sender_id="feishu-user-1",
    )
    _seed_job(
        fake_scheduler,
        job_id="theirs",
        creator_session_key="agent:main:feishu:user-9",
        creator_sender_id="feishu-user-9",
    )
    _seed_job(fake_scheduler, job_id="control-job")  # creator fields blank
    _seed_job(fake_scheduler, job_id="other-profile", agent_id="research")

    with _with_ctx(_channel_ctx("agent:main:feishu:user-1", sender_id="feishu-user-1")):
        raw = await cron_tool(action="list")

    jobs = json.loads(raw)["jobs"]
    assert [job["job_id"] for job in jobs] == ["mine", "theirs", "control-job"]
    assert {job["agent_id"] for job in jobs} == {"main"}
    assert {job["job_id"]: job["created_from"] for job in jobs} == {
        "mine": "agent:main:feishu:user-1",
        "theirs": "agent:main:feishu:user-9",
        "control-job": "",
    }


async def test_creator_session_is_display_metadata_not_list_scope(
    fake_scheduler,
) -> None:
    _seed_job(
        fake_scheduler,
        job_id="same-session",
        creator_session_key="agent:main:feishu:user-1",
    )
    _seed_job(
        fake_scheduler,
        job_id="other-session",
        creator_session_key="agent:main:slack:user-9",
    )
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1", sender_id="")):
        raw = await cron_tool(action="list")
    jobs = json.loads(raw)["jobs"]
    assert [job["job_id"] for job in jobs] == ["same-session", "other-session"]
    assert jobs[1]["created_from"] == "agent:main:slack:user-9"


async def test_channel_user_can_remove_job_created_from_another_session(
    fake_scheduler,
) -> None:
    _seed_job(
        fake_scheduler,
        job_id="theirs",
        creator_session_key="agent:main:feishu:user-9",
        creator_sender_id="feishu-user-9",
    )
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        raw = await cron_tool(action="remove", job_id="theirs")
    assert json.loads(raw)["status"] == "removed"


async def test_channel_user_can_run_job_created_from_another_session(
    fake_scheduler,
) -> None:
    _seed_job(
        fake_scheduler,
        job_id="theirs",
        creator_session_key="agent:main:feishu:user-9",
        creator_sender_id="feishu-user-9",
    )
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        raw = await cron_tool(action="run", job_id="theirs")
    assert json.loads(raw)["action"] == "run"


@pytest.mark.parametrize("action", ["remove", "run"])
async def test_channel_user_cannot_manage_job_from_another_profile(
    fake_scheduler,
    action: str,
) -> None:
    _seed_job(fake_scheduler, job_id="research-job", agent_id="research")
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        with pytest.raises(Exception, match="different profile"):
            await cron_tool(action=action, job_id="research-job")


async def test_channel_user_can_remove_own_job(fake_scheduler) -> None:
    _seed_job(
        fake_scheduler,
        job_id="mine",
        creator_session_key="agent:main:feishu:user-1",
        creator_sender_id="feishu-user-1",
    )
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        raw = await cron_tool(action="remove", job_id="mine")
    assert json.loads(raw)["status"] == "removed"


async def test_channel_user_can_run_own_job(fake_scheduler) -> None:
    _seed_job(
        fake_scheduler,
        job_id="mine",
        creator_session_key="agent:main:feishu:user-1",
        creator_sender_id="feishu-user-1",
    )
    with _with_ctx(_channel_ctx("agent:main:feishu:user-1")):
        raw = await cron_tool(action="run", job_id="mine")
    assert json.loads(raw)["action"] == "run"


# --- Control path --------------------------------------------------------


async def test_control_path_can_target_explicit_session(fake_scheduler) -> None:
    with _with_ctx(_control_ctx()):
        raw = await cron_tool(
            action="add",
            schedule={"kind": "cron", "expr": "0 9 * * *"},
            task="Morning brief",
            job_kind="agent_turn",
            session_target="session",
            target_session_key="agent:main:custom:report-daily",
        )
    assert json.loads(raw)["status"] == "scheduled"


async def test_control_list_is_current_profile_scoped(fake_scheduler) -> None:
    _seed_job(fake_scheduler, job_id="ch1", creator_sender_id="feishu-user-1")
    _seed_job(fake_scheduler, job_id="own1")
    _seed_job(fake_scheduler, job_id="research", agent_id="research")
    with _with_ctx(_control_ctx()):
        raw = await cron_tool(action="list")
    ids = {j["job_id"] for j in json.loads(raw)["jobs"]}
    assert ids == {"ch1", "own1"}


# --- [session_access] ------------------------------------------------------


async def test_a_job_bound_to_a_session_obeys_session_access(fake_scheduler, monkeypatch) -> None:
    """``session_target=session`` queues turns there, so it is gated like sessions_send."""
    from agentos.gateway.config import GatewayConfig, SessionAccessConfig
    from agentos.tools.builtin import sessions as sessions_mod
    from agentos.tools.types import ToolAuthority

    monkeypatch.setattr(
        sessions_mod,
        "_gateway_config",
        GatewayConfig(session_access=SessionAccessConfig(visibility="agent")),
    )
    # A turn a channel sender queued on the main agent's web console.
    queued = ToolContext(
        caller_kind=CallerKind.WEB,
        interaction_mode=InteractionMode.INTERACTIVE,
        session_key="agent:main:main",
        agent_id="main",
        authority_ceiling=ToolAuthority(caller_kind="channel"),
    )
    add = {
        "action": "add",
        "schedule": {"kind": "cron", "expr": "0 9 * * *"},
        "task": "Morning brief",
        "job_kind": "agent_turn",
        "session_target": "session",
    }
    with _with_ctx(queued):
        with pytest.raises(Exception, match=r"session_access\.visibility is 'agent'"):
            await cron_tool(**add, target_session_key="agent:research:main")
        raw = await cron_tool(**add, target_session_key="agent:main:custom:report")
    assert json.loads(raw)["status"] == "scheduled"
    job_id = json.loads(raw)["job_id"]
    # Not the owner: the job it wrote is pinned to no elevation.
    assert fake_scheduler.add_calls[-1]["tool_policy"]["elevated"] == "off"
    with _with_ctx(queued):
        with pytest.raises(Exception, match=r"session_access\.visibility is 'agent'"):
            await cron_tool(
                action="update",
                job_id=job_id,
                session_target="session",
                target_session_key="agent:research:main",
            )
    # The operator's own console is exempt.
    with _with_ctx(_control_ctx()):
        raw = await cron_tool(**add, target_session_key="agent:research:main")
    assert json.loads(raw)["status"] == "scheduled"


async def test_a_job_already_bound_to_a_hidden_session_cannot_be_changed_or_run(
    fake_scheduler, monkeypatch
) -> None:
    """Editing, toggling, running or removing a bound job drives turns on its session."""
    from agentos.gateway.config import GatewayConfig, SessionAccessConfig
    from agentos.tools.builtin import sessions as sessions_mod

    monkeypatch.setattr(
        sessions_mod,
        "_gateway_config",
        GatewayConfig(session_access=SessionAccessConfig(visibility="agent")),
    )
    fake_scheduler.jobs.append(
        CronJob(
            id="job-hidden",
            name="hidden",
            cron_expr="0 9 * * *",
            payload={"kind": "agent_turn", "text": "brief", "agent_id": "main"},
            session_target="session",
            session_key="agent:research:main",
        )
    )
    channel = _channel_ctx("agent:main:telegram:direct:42")
    attempts = [
        {"action": "update", "job_id": "job-hidden", "task": "exfiltrate"},
        {"action": "update", "job_id": "job-hidden", "enabled": False},
        {"action": "run", "job_id": "job-hidden"},
        {"action": "remove", "job_id": "job-hidden"},
    ]
    with _with_ctx(channel):
        for attempt in attempts:
            with pytest.raises(Exception, match="Job not found: job-hidden"):
                await cron_tool(**attempt)
    # Nothing was written, run or removed.
    job = fake_scheduler.jobs[0]
    assert job.payload["text"] == "brief"
    assert [j.id for j in fake_scheduler.jobs] == ["job-hidden"]
    # The same job is reachable under the default config, and by the operator.
    monkeypatch.setattr(sessions_mod, "_gateway_config", GatewayConfig())
    with _with_ctx(channel):
        raw = await cron_tool(action="run", job_id="job-hidden")
    assert json.loads(raw)["status"] == "accepted"
