import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext, ConnectionSurface
from agentos.gateway.rpc import RpcContext, RpcHandlerError
from agentos.gateway.rpc_cron import (
    _build_payload,
    _handle_cron_add,
    _handle_cron_update,
    _job_to_wire,
    _resolve_origin_session_key,
    _resolve_session_target,
    _resolve_target_session_key,
)
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import (
    _resolve_session_key,
    make_agent_run_handler,
    make_static_message_handler,
)
from agentos.scheduler.payloads import AGENT_TURN_KIND, REMINDER_KIND, SYSTEM_EVENT_KIND
from agentos.scheduler.types import (
    CronJob,
    DeliveryConfig,
    DeliveryMode,
    JobStatus,
    ReplyTargetSnapshot,
    SessionTarget,
)

SESSION_KEY = "agent:main:webchat:abc123"
CRON_SESSION_KEY = "cron:drink:run:def456"


class _FakeScheduler:
    def __init__(self, job: CronJob | None = None) -> None:
        self.added = None
        self.updated = None
        self.job = job

    async def add_job(self, **kwargs) -> CronJob:
        self.added = kwargs
        return CronJob(
            id="drink",
            name=kwargs["name"],
            cron_expr=kwargs.get("schedule_value") or kwargs.get("schedule_raw", ""),
            schedule_raw=kwargs.get("schedule_value") or kwargs.get("schedule_raw", ""),
            handler_key=kwargs["handler_key"],
            payload=kwargs["payload"],
            session_target=kwargs["session_target"],
            session_key=kwargs["session_key"],
            origin_session_key=kwargs["origin_session_key"],
            delivery=kwargs.get("delivery") or DeliveryConfig(),
            tool_policy=kwargs.get("tool_policy") or {},
        )

    async def update_job(self, job_id, **patch) -> CronJob:
        self.updated = patch
        if self.job is None:
            return CronJob(id=job_id, **patch)
        for key, value in patch.items():
            setattr(self.job, key, value)
        return self.job

    async def get_job(self, job_id) -> CronJob | None:
        if self.job is not None and self.job.id == job_id:
            return self.job
        return None

    async def pause_job(self, job_id) -> CronJob | None:
        if self.job is not None:
            self.job.status = JobStatus.PAUSED
        return self.job

    async def resume_job(self, job_id) -> CronJob | None:
        if self.job is not None:
            self.job.status = JobStatus.PENDING
        return self.job


class _FakeSessionManager:
    def __init__(self) -> None:
        self.created = []
        self.rows = {}

    async def get_or_create(self, **kwargs):
        self.created.append(kwargs)
        return kwargs

    async def append_message(self, session_key, role, content):
        row = {"role": role, "content": content}
        self.rows.setdefault(session_key, []).append(row)
        return SimpleNamespace(role=role, content=content)

    async def read_transcript(self, session_key):
        return list(self.rows.get(session_key, []))


class _FakeTurnRunner:
    def __init__(self, session_manager: _FakeSessionManager, text: str = "drink logged") -> None:
        self.session_manager = session_manager
        self.text = text
        self.calls = []

    def run(self, **kwargs):
        self.calls.append(kwargs)

        async def events():
            await self.session_manager.append_message(
                kwargs["session_key"],
                role="assistant",
                content=self.text,
            )
            yield SimpleNamespace(kind="message", text=self.text)
            yield SimpleNamespace(kind="done")

        return events()


class _FakeTaskRuntime:
    def __init__(self, record) -> None:
        self.record = record
        self.enqueued = []

    async def enqueue(self, route_envelope, task, *, mode, run_kind):
        self.enqueued.append(
            {
                "route_envelope": route_envelope,
                "task": task,
                "mode": mode,
                "run_kind": run_kind,
            }
        )
        return SimpleNamespace(task_id="task-1")

    async def wait(self, task_id, *, timeout):
        assert task_id == "task-1"
        return self.record


class _RecordingDeliveryChain:
    def __init__(self) -> None:
        self.deliveries = []

    async def notify_start(self, job, task) -> None:
        return None

    async def deliver(self, job, **kwargs):
        kwargs["job"] = job
        self.deliveries.append(kwargs)
        return SimpleNamespace(
            channel_status="skipped",
            ws_status="skipped",
            session_status="skipped",
        )


class _FailingChannelAdapter:
    async def send(self, _msg) -> None:
        raise RuntimeError("channel down")


class _RecordingChannelAdapter:
    def __init__(self) -> None:
        self.sent = []

    async def send(self, msg) -> None:
        self.sent.append(msg)


class _FakeChannelManager:
    def get(self, _name: str):
        return _FailingChannelAdapter()


class _RecordingChannelManager:
    def __init__(self) -> None:
        self.adapter = _RecordingChannelAdapter()

    def get(self, _name: str):
        return self.adapter


def test_rpc_current_session_params_bind_target_and_origin_session() -> None:
    params = {
        "payloadKind": AGENT_TURN_KIND,
        "sessionTarget": "current",
        "sessionKey": SESSION_KEY,
        "text": "drink water",
        "agentId": "main",
    }

    session_target = _resolve_session_target(params)
    kind, payload = _build_payload(params, session_target)

    assert session_target == SessionTarget.CURRENT
    assert _resolve_target_session_key(params, session_target) == SESSION_KEY
    assert _resolve_origin_session_key(params, session_target) == SESSION_KEY
    assert kind == AGENT_TURN_KIND
    assert payload == {
        "kind": AGENT_TURN_KIND,
        "task": "drink water",
        "agent_id": "main",
    }


@pytest.mark.asyncio
async def test_rpc_create_current_session_job_passes_session_binding_to_scheduler() -> None:
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        {
            "name": "Drink",
            "expression": "*/5 * * * *",
            "payloadKind": AGENT_TURN_KIND,
            "sessionTarget": "current",
            "sessionKey": SESSION_KEY,
            "originSessionKey": SESSION_KEY,
            "text": "drink water",
            "agentId": "main",
        },
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.added["session_target"] == SessionTarget.CURRENT
    assert scheduler.added["session_key"] == SESSION_KEY
    assert scheduler.added["origin_session_key"] == SESSION_KEY
    assert scheduler.added["handler_key"] == "agent_run"
    assert "creator_is_owner" not in scheduler.added
    assert result["sessionTarget"] == "current"
    assert result["targetSessionKey"] == SESSION_KEY
    assert result["originSessionKey"] == SESSION_KEY


@pytest.mark.asyncio
async def test_rpc_create_job_round_trips_tool_policy() -> None:
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        {
            "name": "Drink",
            "expression": "*/5 * * * *",
            "payloadKind": AGENT_TURN_KIND,
            "text": "drink water",
            "agentId": "main",
            "toolPolicy": {
                "profile": "minimal",
                "alsoAllow": ["memory_search"],
                "deny": ["web_fetch"],
            },
        },
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    # No mode named: the job also gets the owner's (Auto by default).
    assert scheduler.added["tool_policy"] == {
        "profile": "minimal",
        "also_allow": ["memory_search"],
        "deny": ["web_fetch"],
        "elevated": "bypass",
    }
    assert result["toolPolicy"] == {
        "profile": "minimal",
        "allow": [],
        "alsoAllow": ["memory_search"],
        "deny": ["web_fetch"],
        "elevated": "bypass",
    }


@pytest.mark.asyncio
async def test_rpc_update_current_session_job_preserves_existing_binding() -> None:
    current_job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        session_target=SessionTarget.CURRENT,
        session_key=SESSION_KEY,
        origin_session_key=SESSION_KEY,
    )
    scheduler = _FakeScheduler(job=current_job)

    result = await _handle_cron_update(
        {
            "id": "drink",
            "text": "drink more water",
        },
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.updated["session_target"] == SessionTarget.CURRENT
    assert scheduler.updated["session_key"] == SESSION_KEY
    assert scheduler.updated["origin_session_key"] == SESSION_KEY
    assert result["sessionTarget"] == "current"
    assert result["targetSessionKey"] == SESSION_KEY
    assert result["originSessionKey"] == SESSION_KEY
    assert result["prompt"] == "drink more water"


@pytest.mark.asyncio
async def test_rpc_update_job_round_trips_tool_policy() -> None:
    current_job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
    )
    scheduler = _FakeScheduler(job=current_job)

    result = await _handle_cron_update(
        {
            "id": "drink",
            "toolPolicy": {
                "profile": "minimal",
                "alsoAllow": ["memory_search"],
                "deny": ["web_fetch"],
            },
        },
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.updated["tool_policy"] == {
        "profile": "minimal",
        "also_allow": ["memory_search"],
        "deny": ["web_fetch"],
    }
    assert current_job.tool_policy == scheduler.updated["tool_policy"]
    assert result["toolPolicy"]["alsoAllow"] == ["memory_search"]
    assert result["toolPolicy"]["deny"] == ["web_fetch"]


async def test_rpc_create_job_round_trips_elevated() -> None:
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        {
            "name": "LP check",
            "expression": "*/5 * * * *",
            "payloadKind": AGENT_TURN_KIND,
            "text": "check my LP",
            "agentId": "main",
            "elevated": True,
        },
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.added["tool_policy"] == {"elevated": "bypass"}
    assert result["elevated"] == "bypass"
    assert result["toolPolicy"]["elevated"] == "bypass"


async def test_rpc_unelevated_job_keeps_the_four_key_policy_shape() -> None:
    """Existing clients read a fixed toolPolicy shape; elevation must not
    appear in it unless the job actually has it."""
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        {
            "name": "Drink",
            "expression": "*/5 * * * *",
            "payloadKind": REMINDER_KIND,
            "text": "drink water",
            "agentId": "main",
        },
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert not scheduler.added["tool_policy"]
    assert result["toolPolicy"] == {
        "profile": None,
        "allow": [],
        "alsoAllow": [],
        "deny": [],
    }
    assert result["elevated"] is None
    assert result["permissionMode"] is None


# ── The permission mode of a job (ask | auto | bypass) ───────────────────────


def _mode_config(**permissions: Any) -> SimpleNamespace:
    return SimpleNamespace(permissions=SimpleNamespace(**permissions))


def _agent_turn(**extra: Any) -> dict[str, Any]:
    return {
        "name": "Drink",
        "expression": "*/5 * * * *",
        "payloadKind": AGENT_TURN_KIND,
        "text": "drink water",
        "agentId": "main",
        **extra,
    }


@pytest.mark.parametrize(
    ("permissions", "token", "public"),
    [
        pytest.param({}, "bypass", "auto", id="default-is-auto"),
        pytest.param({"mode": "ask"}, "on", "ask", id="ask"),
        pytest.param({"mode": "auto"}, "bypass", "auto", id="auto"),
        # A job that asks about nothing has to be asked for by name.
        pytest.param({"mode": "bypass"}, "bypass", "auto", id="bypass-is-capped-at-auto"),
        pytest.param({"default_mode": "full"}, "bypass", "auto", id="legacy-full-is-capped"),
    ],
)
@pytest.mark.parametrize("named", [None, "default", ""])
async def test_rpc_add_without_a_mode_uses_the_owners_capped_at_auto(
    permissions: dict[str, Any], token: str, public: str, named: str | None
) -> None:
    scheduler = _FakeScheduler()
    params = _agent_turn() if named is None else _agent_turn(permissionMode=named)

    result = await _handle_cron_add(
        params,
        RpcContext(conn_id="test", cron_scheduler=scheduler, config=_mode_config(**permissions)),
    )

    assert scheduler.added["tool_policy"] == {"elevated": token}
    assert result["elevated"] == result["effectiveElevated"] == token
    assert result["permissionMode"] == public


async def test_rpc_add_under_the_legacy_sandbox_posture_gets_no_mode() -> None:
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        _agent_turn(),
        RpcContext(
            conn_id="test", cron_scheduler=scheduler, config=_mode_config(default_mode="off")
        ),
    )

    assert not scheduler.added["tool_policy"]
    assert result["elevated"] is None
    assert result["permissionMode"] is None


@pytest.mark.parametrize(
    ("public", "token"), [("ask", "on"), ("auto", "bypass"), ("bypass", "full")]
)
async def test_rpc_add_takes_permission_mode_by_its_public_name(public: str, token: str) -> None:
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        _agent_turn(permissionMode=public),
        # The owner's own mode does not matter once the job names one.
        RpcContext(conn_id="test", cron_scheduler=scheduler, config=_mode_config(mode="ask")),
    )

    assert scheduler.added["tool_policy"] == {"elevated": token}
    assert result["elevated"] == token
    assert result["permissionMode"] == public


async def test_rpc_add_rejects_an_unknown_permission_mode() -> None:
    scheduler = _FakeScheduler()

    with pytest.raises(ValueError, match="ask, auto, bypass"):
        await _handle_cron_add(
            _agent_turn(permissionMode="sudo"),
            RpcContext(conn_id="test", cron_scheduler=scheduler),
        )
    assert scheduler.added is None


async def test_rpc_add_keeps_an_explicitly_unelevated_job_unelevated() -> None:
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        _agent_turn(elevated=False),
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.added["tool_policy"] == {"elevated": "off"}
    assert result["elevated"] is None
    assert result["permissionMode"] is None


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"payloadKind": REMINDER_KIND, "text": "drink water"}, id="reminder"),
        pytest.param({"payloadKind": "script", "script": "watch.sh"}, id="script"),
        pytest.param(
            {"payloadKind": SYSTEM_EVENT_KIND, "sessionTarget": "main", "text": "wake"},
            id="system-event",
        ),
    ],
)
async def test_rpc_add_gives_only_agent_turn_jobs_a_default_mode(params: dict[str, Any]) -> None:
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        {"name": "Drink", "expression": "*/5 * * * *", **params},
        RpcContext(conn_id="test", cron_scheduler=scheduler, config=_mode_config(mode="bypass")),
    )

    assert "elevated" not in (scheduler.added["tool_policy"] or {})
    assert result["elevated"] is None
    assert result["permissionMode"] is None


@pytest.mark.parametrize("via", ["token", "process", "unbound"])
async def test_rpc_add_over_an_agents_connection_gets_no_default_mode(via: str) -> None:
    """The owner's mode is the owner's: an agent's own connection never inherits it."""
    scheduler = _FakeScheduler()
    binding = (
        AgentBinding(via="token", agent_id="main", session_key="k")
        if via == "token"
        else AgentBinding(via=via)
    )
    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True, agent=binding
    )
    ctx = RpcContext(
        conn_id="test", access=access, cron_scheduler=scheduler, config=_mode_config(mode="bypass")
    )

    if via in ("process", "window"):
        # A binding that names no session schedules nothing at all: whose
        # agent it is, and so whose job, is unknown.
        with pytest.raises(RpcHandlerError) as refused:
            await _handle_cron_add(_agent_turn(), ctx)
        assert refused.value.code == "FORBIDDEN"
        assert refused.value.details["code"] == "cron.agent_scope"
        assert scheduler.added is None
        return

    result = await _handle_cron_add(_agent_turn(), ctx)

    assert not scheduler.added["tool_policy"]
    assert result["permissionMode"] is None
    # And it cannot name one either.
    for named in ({"permissionMode": "auto"}, {"permissionMode": "ask"}, {"elevated": "on"}):
        with pytest.raises(RpcHandlerError) as refused:
            await _handle_cron_add(_agent_turn(**named), ctx)
        assert refused.value.code == "cron.operator_required"


def _stored_job(tool_policy: dict[str, Any] | None = None) -> CronJob:
    return CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        tool_policy=tool_policy or {},
    )


@pytest.mark.parametrize(
    ("public", "token"), [("ask", "on"), ("auto", "bypass"), ("bypass", "full")]
)
async def test_rpc_update_takes_permission_mode_and_keeps_the_lists(
    public: str, token: str
) -> None:
    scheduler = _FakeScheduler(job=_stored_job({"deny": ["web_fetch"], "elevated": "off"}))

    result = await _handle_cron_update(
        {"id": "drink", "permissionMode": public},
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.updated["tool_policy"] == {"deny": ["web_fetch"], "elevated": token}
    assert result["permissionMode"] == public


@pytest.mark.parametrize(
    ("permissions", "token"),
    [
        pytest.param({}, "bypass", id="default-is-auto"),
        pytest.param({"mode": "ask"}, "on", id="ask"),
        pytest.param({"mode": "bypass"}, "bypass", id="bypass-is-capped-at-auto"),
        pytest.param({"default_mode": "off"}, "off", id="legacy-sandbox-posture"),
    ],
)
async def test_rpc_update_permission_mode_default_sets_the_job_back_to_the_owners(
    permissions: dict[str, Any], token: str
) -> None:
    scheduler = _FakeScheduler(job=_stored_job({"deny": ["web_fetch"], "elevated": "full"}))

    await _handle_cron_update(
        {"id": "drink", "permissionMode": "default"},
        RpcContext(conn_id="test", cron_scheduler=scheduler, config=_mode_config(**permissions)),
    )

    assert scheduler.updated["tool_policy"] == {"deny": ["web_fetch"], "elevated": token}


async def test_rpc_update_without_a_mode_leaves_the_stored_one_alone() -> None:
    scheduler = _FakeScheduler(job=_stored_job({"elevated": "on"}))

    await _handle_cron_update(
        {"id": "drink", "name": "Drink more"},
        RpcContext(conn_id="test", cron_scheduler=scheduler, config=_mode_config(mode="bypass")),
    )

    assert "tool_policy" not in scheduler.updated


@pytest.mark.parametrize("named", ["auto", "ask", "bypass"])
async def test_rpc_update_over_an_agents_connection_cannot_set_a_mode(named: str) -> None:
    scheduler = _FakeScheduler(job=_stored_job())
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        agent=AgentBinding(via="process"),
    )

    with pytest.raises(RpcHandlerError) as refused:
        await _handle_cron_update(
            {"id": "drink", "permissionMode": named},
            RpcContext(conn_id="test", access=access, cron_scheduler=scheduler),
        )

    assert refused.value.code == "cron.operator_required"
    assert scheduler.updated is None


@pytest.mark.parametrize(
    ("tool_policy", "public"),
    [
        ({"elevated": "on"}, "ask"),
        ({"elevated": "bypass"}, "auto"),
        ({"elevated": "full"}, "bypass"),
        ({"elevated": "off"}, None),
        ({}, None),
    ],
)
def test_job_wire_names_the_permission_mode(
    tool_policy: dict[str, Any], public: str | None
) -> None:
    assert _job_to_wire(_stored_job(tool_policy))["permissionMode"] == public


async def test_rpc_update_elevated_does_not_clobber_existing_tool_policy() -> None:
    """Toggling elevation on its own must leave the allow/deny lists alone."""
    current_job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        tool_policy={"profile": "minimal", "deny": ["web_fetch"]},
    )
    scheduler = _FakeScheduler(job=current_job)

    await _handle_cron_update(
        {"id": "drink", "elevated": True},
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.updated["tool_policy"] == {
        "profile": "minimal",
        "deny": ["web_fetch"],
        "elevated": "bypass",
    }


async def test_rpc_update_can_clear_elevation_without_touching_the_lists() -> None:
    current_job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        tool_policy={"deny": ["web_fetch"], "elevated": "bypass"},
    )
    scheduler = _FakeScheduler(job=current_job)

    await _handle_cron_update(
        {"id": "drink", "elevated": False},
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.updated["tool_policy"] == {"deny": ["web_fetch"], "elevated": "off"}


async def test_rpc_update_applies_other_fields_to_a_paused_job() -> None:
    """The WebUI's save always carries `enabled`, so a paused job used to hit
    the pause/resume branch and return before any other field was applied."""
    current_job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        status=JobStatus.PAUSED,
    )
    scheduler = _FakeScheduler(job=current_job)

    await _handle_cron_update(
        {"id": "drink", "enabled": False, "elevated": True, "name": "Drink more"},
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.updated is not None, "the patch was dropped by the pause branch"
    assert scheduler.updated["tool_policy"] == {"elevated": "bypass"}
    assert scheduler.updated["name"] == "Drink more"
    assert scheduler.updated["enabled"] is False


async def test_rpc_update_resumes_and_still_applies_the_rest_of_the_patch() -> None:
    current_job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        status=JobStatus.PAUSED,
    )
    scheduler = _FakeScheduler(job=current_job)

    await _handle_cron_update(
        {"id": "drink", "enabled": True, "elevated": True},
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert current_job.status is JobStatus.PENDING
    assert scheduler.updated["tool_policy"] == {"elevated": "bypass"}
    assert scheduler.updated["enabled"] is True


@pytest.mark.parametrize("spelling", ["on", "ask"])
async def test_rpc_accepts_elevated_on_as_the_ask_mode(spelling: str) -> None:
    """``on`` is Ask: what the job asks about goes to the owner's approval queue."""
    scheduler = _FakeScheduler()

    result = await _handle_cron_add(
        {
            "name": "LP check",
            "expression": "*/5 * * * *",
            "payloadKind": AGENT_TURN_KIND,
            "text": "check my LP",
            "agentId": "main",
            "elevated": spelling,
        },
        RpcContext(conn_id="test", cron_scheduler=scheduler),
    )

    assert scheduler.added["tool_policy"] == {"elevated": "on"}
    assert result["elevated"] == "on"
    assert result["permissionMode"] == "ask"


async def test_rpc_rejects_an_unknown_elevation() -> None:
    scheduler = _FakeScheduler()

    with pytest.raises(ValueError, match="bypass"):
        await _handle_cron_add(
            {
                "name": "LP check",
                "expression": "*/5 * * * *",
                "payloadKind": AGENT_TURN_KIND,
                "text": "check my LP",
                "agentId": "main",
                "elevated": "sudo",
            },
            RpcContext(conn_id="test", cron_scheduler=scheduler),
        )
    assert scheduler.added is None


def test_rpc_keeps_system_event_main_only() -> None:
    params = {
        "payloadKind": SYSTEM_EVENT_KIND,
        "sessionTarget": "current",
        "sessionKey": SESSION_KEY,
        "text": "drink water",
    }

    with pytest.raises(ValueError, match="system_event.*main"):
        _build_payload(params, SessionTarget.CURRENT)


def test_rpc_rejects_agent_turn_on_main_session() -> None:
    params = {
        "payloadKind": AGENT_TURN_KIND,
        "sessionTarget": "main",
        "text": "drink water",
    }

    with pytest.raises(ValueError, match="agent_turn.*main"):
        _build_payload(params, SessionTarget.MAIN)


def test_rpc_defaults_non_main_payload_to_static_reminder() -> None:
    kind, payload = _build_payload({"text": "drink water"}, SessionTarget.ISOLATED)

    assert kind == REMINDER_KIND
    assert payload == {
        "kind": REMINDER_KIND,
        "text": "drink water",
        "agent_id": "main",
    }


def test_rpc_rejects_reminder_on_main_session() -> None:
    params = {
        "payloadKind": REMINDER_KIND,
        "sessionTarget": "main",
        "text": "drink water",
    }

    with pytest.raises(ValueError, match="reminder.*main"):
        _build_payload(params, SessionTarget.MAIN)


def test_scheduler_current_session_resolves_bound_session_key() -> None:
    job = CronJob(
        id="drink",
        name="Drink",
        session_target=SessionTarget.CURRENT,
        session_key=SESSION_KEY,
    )

    assert _resolve_session_key(job) == SESSION_KEY


def test_scheduler_current_session_falls_back_to_origin_session_key() -> None:
    job = CronJob(
        id="drink",
        name="Drink",
        session_target=SessionTarget.CURRENT,
        origin_session_key=SESSION_KEY,
    )

    assert _resolve_session_key(job) == SESSION_KEY


def test_scheduler_current_session_requires_a_bound_key() -> None:
    job = CronJob(id="drink", name="Drink", session_target=SessionTarget.CURRENT)

    with pytest.raises(ValueError, match="CURRENT target requires"):
        _resolve_session_key(job)


def test_delivery_skips_same_session_forward_for_current_session_jobs() -> None:
    calls = []

    async def forwarder(**kwargs) -> None:
        calls.append(kwargs)

    job = CronJob(
        id="drink",
        name="Drink",
        session_target=SessionTarget.CURRENT,
        session_key=SESSION_KEY,
        origin_session_key=SESSION_KEY,
    )
    chain = DeliveryChain(session_forwarder=forwarder)

    status = asyncio.run(chain._forward_to_session(job, "done", SESSION_KEY))

    assert status == "skipped"
    assert calls == []


def test_delivery_forwards_isolated_job_results_to_origin_session() -> None:
    calls = []

    async def forwarder(**kwargs) -> None:
        calls.append(kwargs)

    job = CronJob(
        id="drink",
        name="Drink",
        session_target=SessionTarget.ISOLATED,
        session_key=CRON_SESSION_KEY,
        origin_session_key=SESSION_KEY,
    )
    chain = DeliveryChain(session_forwarder=forwarder)

    status = asyncio.run(chain._forward_to_session(job, "done", CRON_SESSION_KEY))

    assert status == "delivered"
    assert calls == [
        {
            "origin_session_key": SESSION_KEY,
            "text": "done",
            "provenance": {
                "kind": "cron",
                "source_session_key": CRON_SESSION_KEY,
                "source_tool": "cron:drink",
            },
        }
    ]
    assert job.delivery.mode == DeliveryMode.NONE


def test_delivery_sanitizes_reply_directives_across_cron_outputs() -> None:
    forward_calls = []
    ws_events = []

    async def forwarder(**kwargs) -> None:
        forward_calls.append(kwargs)

    async def ws_emitter(topic, event, payload) -> int:
        ws_events.append((topic, event, payload))
        return 1

    cm = _RecordingChannelManager()
    job = CronJob(
        id="poem",
        name="Poem",
        session_target=SessionTarget.ISOLATED,
        session_key=CRON_SESSION_KEY,
        origin_session_key=SESSION_KEY,
        delivery=DeliveryConfig(
            mode=DeliveryMode.CHANNEL,
            channel_name="feishu",
            channel_id="oc_chat",
            ws_topic="cron:poem",
        ),
    )
    chain = DeliveryChain(
        channel_manager_ref=lambda: cm,
        ws_emitter=ws_emitter,
        session_forwarder=forwarder,
    )

    report = asyncio.run(
        chain.deliver(
            job,
            result_text="[[reply_to_current]]Here is the scheduled reply",
            success=True,
            summary="[[reply_to_current]]Here is the scheduled reply",
            session_key=CRON_SESSION_KEY,
        )
    )

    assert report.channel_status == "delivered"
    # The WS event waits until the run is recorded (publish_run_finished).
    assert report.ws_status == "queued"
    assert ws_events == []
    assert report.session_status == "skipped"
    assert cm.adapter.sent[0].content == "Here is the scheduled reply"
    assert forward_calls == []

    from agentos.scheduler.types import JobExecution

    published = asyncio.run(
        chain.publish_run_finished(
            job,
            JobExecution(
                job_id=job.id,
                success=True,
                summary="[[reply_to_current]]Here is the scheduled reply",
                session_key=CRON_SESSION_KEY,
            ),
        )
    )
    assert published == "delivered"
    assert ws_events[0][:2] == ("cron:poem", "cron.run.finished")
    assert ws_events[0][2]["summary"] == "Here is the scheduled reply"

    forward_job = CronJob(
        id="forward-poem",
        name="Forward Poem",
        session_target=SessionTarget.ISOLATED,
        session_key=CRON_SESSION_KEY,
        origin_session_key=SESSION_KEY,
        delivery=DeliveryConfig(mode=DeliveryMode.NONE),
    )
    forward_status = asyncio.run(
        chain._forward_to_session(
            forward_job,
            "[[reply_to_current]]Here is the scheduled reply",
            CRON_SESSION_KEY,
        )
    )

    assert forward_status == "delivered"
    assert forward_calls[0]["text"] == "Here is the scheduled reply"


@pytest.mark.asyncio
async def test_current_session_agent_run_uses_bound_session_transcript_without_forwarding() -> None:
    session_manager = _FakeSessionManager()
    turn_runner = _FakeTurnRunner(session_manager)
    forward_calls = []

    async def forwarder(**kwargs) -> None:
        forward_calls.append(kwargs)

    job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        session_target=SessionTarget.CURRENT,
        session_key=SESSION_KEY,
        origin_session_key=SESSION_KEY,
        tool_policy={
            "profile": "minimal",
            "also_allow": ["memory_search", "exec_command"],
            "deny": ["web_fetch"],
        },
    )
    handler = make_agent_run_handler(
        DeliveryChain(session_forwarder=forwarder),
        turn_runner_ref=lambda: turn_runner,
        session_manager_ref=lambda: session_manager,
    )

    result = await handler(job)

    assert result.session_key == SESSION_KEY
    assert result.summary == "drink logged"
    assert result.delivery_status == "skipped|ws:skipped|fwd:skipped"
    assert session_manager.created == [
        {
            "session_key": SESSION_KEY,
            "agent_id": "main",
            "display_name": "Cron: Drink",
        }
    ]
    assert turn_runner.calls[0]["session_key"] == SESSION_KEY
    assert turn_runner.calls[0]["run_kind"] == "cron_turn"
    assert turn_runner.calls[0]["input_provenance"] == {
        "kind": "cron_job",
        "job_id": "drink",
    }
    tool_context = turn_runner.calls[0]["tool_context"]
    assert tool_context.allowed_tools == {"session_status"}
    assert "exec_command" in tool_context.denied_tools
    assert "web_fetch" in tool_context.denied_tools
    assert await session_manager.read_transcript(SESSION_KEY) == [
        {"role": "user", "content": "drink water"},
        {"role": "assistant", "content": "drink logged"},
    ]
    assert forward_calls == []


@pytest.mark.asyncio
async def test_agent_run_handler_sanitizes_reply_directive_from_summary() -> None:
    session_manager = _FakeSessionManager()
    turn_runner = _FakeTurnRunner(
        session_manager,
        text="[[reply_to_current]]Here is the scheduled reply",
    )
    job = CronJob(
        id="poem",
        name="Poem",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "write poems", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        delivery=DeliveryConfig(best_effort=True),
    )
    handler = make_agent_run_handler(
        DeliveryChain(),
        turn_runner_ref=lambda: turn_runner,
        session_manager_ref=lambda: session_manager,
    )

    result = await handler(job)

    assert result.summary == "Here is the scheduled reply"


@pytest.mark.asyncio
async def test_current_webchat_agent_run_treats_same_session_transcript_as_delivery() -> None:
    session_manager = _FakeSessionManager()
    turn_runner = _FakeTurnRunner(session_manager)
    job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        session_target=SessionTarget.CURRENT,
        session_key=SESSION_KEY,
        origin_session_key=SESSION_KEY,
        delivery=DeliveryConfig(
            mode=DeliveryMode.ORIGIN,
            channel_name="webchat",
            channel_id=f"webchat:{SESSION_KEY}",
            originating_reply_target=ReplyTargetSnapshot(
                channel_name="webchat",
                channel_type="webchat",
                to=f"webchat:{SESSION_KEY}",
            ),
        ),
    )
    handler = make_agent_run_handler(
        DeliveryChain(channel_manager_ref=lambda: _FakeChannelManager()),
        turn_runner_ref=lambda: turn_runner,
        session_manager_ref=lambda: session_manager,
    )

    result = await handler(job)

    assert result.session_key == SESSION_KEY
    assert result.summary == "drink logged"
    assert result.delivery_status == "delivered|ws:skipped|fwd:skipped"
    assert await session_manager.read_transcript(SESSION_KEY) == [
        {"role": "user", "content": "drink water"},
        {"role": "assistant", "content": "drink logged"},
    ]


@pytest.mark.asyncio
async def test_static_webchat_reminder_delivers_without_turn_runner() -> None:
    forward_calls = []

    async def forwarder(**kwargs) -> None:
        forward_calls.append(kwargs)

    job = CronJob(
        id="drink",
        name="Drink",
        handler_key="static_message",
        payload={"kind": REMINDER_KIND, "text": "drink water", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        origin_session_key=SESSION_KEY,
        delivery=DeliveryConfig(
            mode=DeliveryMode.ORIGIN,
            channel_name="webchat",
            channel_id=f"webchat:{SESSION_KEY}",
            originating_reply_target=ReplyTargetSnapshot(
                channel_name="webchat",
                channel_type="webchat",
                to=f"webchat:{SESSION_KEY}",
            ),
        ),
    )
    handler = make_static_message_handler(
        DeliveryChain(
            channel_manager_ref=lambda: _FakeChannelManager(),
            session_forwarder=forwarder,
        )
    )

    result = await handler(job)

    assert result.summary == "drink water"
    assert result.delivery_status == "delivered|ws:skipped|fwd:skipped"
    assert result.session_key.startswith("cron:drink:run:")
    assert forward_calls == [
        {
            "origin_session_key": SESSION_KEY,
            "text": "drink water",
            "provenance": {
                "kind": "cron",
                "source_session_key": result.session_key,
                "source_tool": "cron:drink",
            },
        }
    ]


@pytest.mark.asyncio
async def test_static_reminder_delivery_failure_fails_job_by_default() -> None:
    job = CronJob(
        id="drink",
        name="Drink",
        handler_key="static_message",
        payload={"kind": REMINDER_KIND, "text": "drink water", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        delivery=DeliveryConfig(
            mode=DeliveryMode.CHANNEL,
            channel_name="feishu",
            channel_id="chat-1",
        ),
    )
    handler = make_static_message_handler(
        DeliveryChain(channel_manager_ref=lambda: _FakeChannelManager())
    )

    # The message is what `agentos cron runs` shows for the failed run, so it
    # names the destination and the adapter's own reason, not just "failed".
    with pytest.raises(RuntimeError, match="delivery to feishu failed: channel down"):
        await handler(job)


@pytest.mark.asyncio
async def test_static_reminder_best_effort_delivery_failure_does_not_fail_job() -> None:
    job = CronJob(
        id="drink",
        name="Drink",
        handler_key="static_message",
        payload={"kind": REMINDER_KIND, "text": "drink water", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        delivery=DeliveryConfig(
            mode=DeliveryMode.CHANNEL,
            channel_name="feishu",
            channel_id="chat-1",
            best_effort=True,
        ),
    )
    handler = make_static_message_handler(
        DeliveryChain(channel_manager_ref=lambda: _FakeChannelManager())
    )

    result = await handler(job)

    assert result.delivery_status == "delivery_failed|ws:skipped|fwd:skipped"


@pytest.mark.asyncio
async def test_agent_run_task_runtime_context_exhaustion_delivers_controlled_message() -> None:
    raw_error = (
        "Context overflow is in the current turn's recent tool calls or "
        "reasoning tail; history compaction cannot reduce it."
    )
    task_runtime = _FakeTaskRuntime(
        SimpleNamespace(
            status="failed",
            terminal_reason="error",
            error_class="current_turn_context_exhausted",
            error_message=raw_error,
        )
    )
    delivery_chain = _RecordingDeliveryChain()
    job = CronJob(
        id="research",
        name="Research",
        handler_key="agent_run",
        payload={
            "kind": AGENT_TURN_KIND,
            "task": "research three agent papers",
            "agent_id": "main",
        },
        session_target=SessionTarget.ISOLATED,
    )
    handler = make_agent_run_handler(
        delivery_chain,  # type: ignore[arg-type]
        task_runtime_ref=lambda: task_runtime,
        session_manager_ref=lambda: _FakeSessionManager(),
    )

    with pytest.raises(RuntimeError) as exc_info:
        await handler(job)

    assert raw_error not in str(exc_info.value)
    assert "current_turn_context_exhausted" not in str(exc_info.value)
    assert delivery_chain.deliveries
    delivered_text = delivery_chain.deliveries[-1]["result_text"]
    assert "too large" in delivered_text.lower()
    assert raw_error not in delivered_text
    assert "current_turn_context_exhausted" not in delivered_text


@pytest.mark.asyncio
async def test_agent_run_runtime_context_exception_delivers_controlled_message() -> None:
    raw_error = (
        "Context overflow is in the current turn's recent tool calls or "
        "reasoning tail; history compaction cannot reduce it."
    )

    class RaisingTaskRuntime:
        async def enqueue(self, *args, **kwargs):
            raise RuntimeError(raw_error)

    delivery_chain = _RecordingDeliveryChain()
    job = CronJob(
        id="research",
        name="Research",
        handler_key="agent_run",
        payload={
            "kind": AGENT_TURN_KIND,
            "task": "research three agent papers",
            "agent_id": "main",
        },
        session_target=SessionTarget.ISOLATED,
    )
    handler = make_agent_run_handler(
        delivery_chain,  # type: ignore[arg-type]
        task_runtime_ref=lambda: RaisingTaskRuntime(),
        session_manager_ref=lambda: _FakeSessionManager(),
    )

    with pytest.raises(RuntimeError) as exc_info:
        await handler(job)

    assert raw_error not in str(exc_info.value)
    assert "history compaction cannot reduce it" not in str(exc_info.value)
    assert delivery_chain.deliveries
    delivered_text = delivery_chain.deliveries[-1]["result_text"]
    assert "too large" in delivered_text.lower()
    assert raw_error not in delivered_text
    assert "history compaction cannot reduce it" not in delivered_text


@pytest.mark.asyncio
async def test_current_session_agent_run_keeps_cron_tool_boundary() -> None:
    session_manager = _FakeSessionManager()
    turn_runner = _FakeTurnRunner(session_manager)

    job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        session_target=SessionTarget.CURRENT,
        session_key=SESSION_KEY,
        origin_session_key=SESSION_KEY,
        tool_policy={
            "profile": "minimal",
            "also_allow": ["memory_search", "exec_command"],
            "deny": ["web_fetch"],
        },
    )
    handler = make_agent_run_handler(
        DeliveryChain(session_forwarder=None),
        turn_runner_ref=lambda: turn_runner,
        session_manager_ref=lambda: session_manager,
    )

    await handler(job)

    tool_context = turn_runner.calls[0]["tool_context"]
    assert tool_context.allowed_tools == {"session_status"}
    assert tool_context.tool_policy == job.tool_policy
    assert "exec_command" in tool_context.denied_tools


@pytest.mark.asyncio
async def test_agent_run_delivery_failure_fails_job_by_default() -> None:
    session_manager = _FakeSessionManager()
    turn_runner = _FakeTurnRunner(session_manager)
    job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        delivery=DeliveryConfig(
            mode=DeliveryMode.CHANNEL,
            channel_name="feishu",
            channel_id="chat-1",
        ),
    )
    handler = make_agent_run_handler(
        DeliveryChain(channel_manager_ref=lambda: _FakeChannelManager()),
        turn_runner_ref=lambda: turn_runner,
        session_manager_ref=lambda: session_manager,
    )

    with pytest.raises(RuntimeError, match="delivery to feishu failed: channel down"):
        await handler(job)


@pytest.mark.asyncio
async def test_agent_run_best_effort_delivery_failure_does_not_fail_job() -> None:
    session_manager = _FakeSessionManager()
    turn_runner = _FakeTurnRunner(session_manager)
    job = CronJob(
        id="drink",
        name="Drink",
        handler_key="agent_run",
        payload={"kind": AGENT_TURN_KIND, "task": "drink water", "agent_id": "main"},
        session_target=SessionTarget.ISOLATED,
        delivery=DeliveryConfig(
            mode=DeliveryMode.CHANNEL,
            channel_name="feishu",
            channel_id="chat-1",
            best_effort=True,
        ),
    )
    handler = make_agent_run_handler(
        DeliveryChain(channel_manager_ref=lambda: _FakeChannelManager()),
        turn_runner_ref=lambda: turn_runner,
        session_manager_ref=lambda: session_manager,
    )

    result = await handler(job)

    assert result.delivery_status == "delivery_failed|ws:skipped|fwd:skipped"
