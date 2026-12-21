"""Only the operator grants a cron job elevation, delegation or a script.

``cron.add`` / ``cron.update`` refuse every agent binding (a recognized agent
and an ``unbound`` connection alike) whenever the job would carry one of
those grants, or already carries one and is being changed. Plain jobs keep
today's behaviour. The in-agent ``cron`` tool asks the authority-aware owner
check, so a turn a channel sender queued on a console session is not the
owner either.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
import agentos.tools.builtin.control as control_mod
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext, ConnectionSurface
from agentos.gateway.rpc import RpcContext, RpcHandlerError
from agentos.gateway.rpc_cron import _handle_cron_add, _handle_cron_update
from agentos.scheduler.payloads import make_agent_turn_payload, make_script_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, SessionTarget
from agentos.tools.builtin.control import cron as cron_tool
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolAuthority,
    ToolContext,
    ToolError,
    current_tool_context,
)

# ---------------------------------------------------------------------------
# cron.add / cron.update
# ---------------------------------------------------------------------------


class _Scheduler:
    def __init__(self, job: CronJob | None = None) -> None:
        self.job = job
        self.added: dict[str, Any] | None = None
        self.updated: dict[str, Any] | None = None
        self.paused = False

    async def add_job(self, **kwargs: Any) -> CronJob:
        self.added = kwargs
        return CronJob(
            id="job",
            name=kwargs["name"],
            handler_key=kwargs["handler_key"],
            payload=kwargs["payload"],
            session_target=kwargs["session_target"],
            session_key=kwargs["session_key"],
            tool_policy=kwargs.get("tool_policy") or {},
        )

    async def get_job(self, job_id: str) -> CronJob | None:
        return self.job if self.job is not None and self.job.id == job_id else None

    async def pause_job(self, job_id: str) -> CronJob | None:
        self.paused = True
        return self.job

    async def update_job(self, job_id: str, **patch: Any) -> CronJob:
        self.updated = patch
        assert self.job is not None
        for key, value in patch.items():
            setattr(self.job, key, value)
        return self.job


def _ctx(scheduler: _Scheduler, via: str | None) -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        agent=AgentBinding(via=via, session_key="agent:main:main", agent_id="main")
        if via
        else None,
    )
    return RpcContext(conn_id="c", access=access, cron_scheduler=scheduler)


def _job(tool_policy: dict[str, Any] | None = None, *, script: str = "") -> CronJob:
    payload = (
        make_script_payload(script, "main", "", [])
        if script
        else make_agent_turn_payload("write the brief", "main")
    )
    return CronJob(
        id="job",
        name="brief",
        handler_key="script_run" if script else "agent_run",
        payload=payload,
        session_target=SessionTarget.ISOLATED,
        tool_policy=tool_policy or {},
        delivery=DeliveryConfig(best_effort=True),
        # Made from the agent's own session (``_ctx``): its job to see and edit;
        # a grant on it is still yours alone.
        creator_session_key="agent:main:main",
    )


_ADD = {"name": "brief", "expression": "0 7 * * *", "payloadKind": "agent_turn", "text": "go"}

_GRANTING_ADDS = {
    "delegation": {"delegation": True},
    "elevated-bypass": {"elevated": True},
    "elevated-full": {"toolPolicy": {"elevated": "full"}},
    "script": {"payloadKind": "script", "script": "watch.sh"},
    "agent-turn-collector": {"script": "collect.sh"},
}

_AGENT_BINDINGS = ("token", "process", "window", "unbound")


@pytest.mark.parametrize("via", _AGENT_BINDINGS)
@pytest.mark.parametrize("grant", sorted(_GRANTING_ADDS))
async def test_an_agent_cannot_create_a_job_with_a_grant(via: str, grant: str) -> None:
    scheduler = _Scheduler()

    with pytest.raises(RpcHandlerError) as info:
        await _handle_cron_add({**_ADD, **_GRANTING_ADDS[grant]}, _ctx(scheduler, via))

    assert info.value.code == "cron.operator_required"
    assert info.value.details["via"] == via
    assert scheduler.added is None


@pytest.mark.parametrize("grant", sorted(_GRANTING_ADDS))
async def test_the_operator_still_creates_one(grant: str) -> None:
    scheduler = _Scheduler()

    await _handle_cron_add({**_ADD, **_GRANTING_ADDS[grant]}, _ctx(scheduler, None))

    assert scheduler.added is not None


@pytest.mark.parametrize("via", _AGENT_BINDINGS)
async def test_an_agent_still_creates_and_edits_a_plain_job(via: str) -> None:
    scheduler = _Scheduler()
    await _handle_cron_add({**_ADD, "elevated": False}, _ctx(scheduler, via))
    assert scheduler.added is not None
    assert scheduler.added["tool_policy"] == {"elevated": "off"}

    scheduler.job = _job({"deny": ["pdf"]})
    await _handle_cron_update(
        {"id": "job", "text": "new prompt", "delegation": False}, _ctx(scheduler, via)
    )
    assert scheduler.updated is not None
    assert scheduler.job.payload["task"] == "new prompt"


_GRANTING_UPDATES = {
    "delegation": {"delegation": True},
    "delegation-in-policy": {"toolPolicy": {"delegation": True}},
    "elevated": {"elevated": "bypass"},
    "elevated-in-policy": {"tool_policy": {"elevated": "full"}},
    "script": {"script": "watch.sh"},
    "to-script": {"payloadKind": "script", "script": "watch.sh"},
}


@pytest.mark.parametrize("via", _AGENT_BINDINGS)
@pytest.mark.parametrize("grant", sorted(_GRANTING_UPDATES))
async def test_an_agent_cannot_grant_one_by_update(via: str, grant: str) -> None:
    scheduler = _Scheduler(_job())

    with pytest.raises(RpcHandlerError) as info:
        await _handle_cron_update(
            {"id": "job", "enabled": True, **_GRANTING_UPDATES[grant]}, _ctx(scheduler, via)
        )

    assert info.value.code == "cron.operator_required"
    assert scheduler.updated is None


_GRANTED_JOBS = {
    "delegation": lambda: _job({"delegation": True, "elevated": "off"}),
    "elevated": lambda: _job({"elevated": "bypass"}),
    "script": lambda: _job(script="watch.sh"),
}


@pytest.mark.parametrize("via", ("token", "unbound"))
@pytest.mark.parametrize("granted", sorted(_GRANTED_JOBS))
async def test_an_agent_cannot_rewrite_or_resume_a_job_that_has_one(via: str, granted: str) -> None:
    for params in (
        {"id": "job", "text": "spawn fifty"},
        {"id": "job", "delegation": False},
        {"id": "job", "enabled": True},
    ):
        scheduler = _Scheduler(_GRANTED_JOBS[granted]())
        with pytest.raises(RpcHandlerError) as info:
            await _handle_cron_update(params, _ctx(scheduler, via))
        assert info.value.code == "cron.operator_required", params
        assert scheduler.updated is None


async def test_an_agent_may_still_pause_a_job_that_has_one() -> None:
    scheduler = _Scheduler(_job({"delegation": True}))

    await _handle_cron_update({"id": "job", "enabled": False}, _ctx(scheduler, "token"))

    assert scheduler.paused


# ---------------------------------------------------------------------------
# `agentos cron add` from an agent's shell, against a real gateway
# ---------------------------------------------------------------------------

_TOKEN = "correct-horse-battery-staple-0123456789"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextlib.asynccontextmanager
async def _gateway() -> AsyncIterator[str]:
    from agentos.gateway.app import create_gateway_app
    from agentos.gateway.config import AuthConfig, GatewayConfig
    from agentos.gateway.protocol import MAX_PAYLOAD_BYTES
    from agentos.gateway.ws_transport import GatewayWebSocketProtocol

    port = _free_port()
    config = uvicorn.Config(
        create_gateway_app(GatewayConfig(auth=AuthConfig(mode="token", token=_TOKEN))),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="off",
        ws=GatewayWebSocketProtocol,
        ws_max_size=MAX_PAYLOAD_BYTES,
    )
    server = uvicorn.Server(config)
    setattr(server, "capture_signals", contextlib.nullcontext)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"ws://127.0.0.1:{port}/ws"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


def _cli(args: list[str], env: dict[str, str]) -> Any:
    from typer.testing import CliRunner

    from agentos.cli.main import app

    return CliRunner().invoke(app, args, env=env)


def _error_code(stderr: str) -> str:
    """The ``--json`` error on stderr (the in-process gateway logs there too)."""
    line = next(line for line in stderr.splitlines() if line.startswith('{"error"'))
    return str(json.loads(line)["error"]["code"])


async def test_cron_add_from_an_agent_shell_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real CLI, with what the gateway puts in an agent shell's environment."""
    from agentos.gateway.agent_surface import get_agent_surface

    for name in ("AGENTOS_AGENT_TOKEN", "AGENTOS_SESSION_KEY", "AGENTOS_AGENT"):
        monkeypatch.delenv(name, raising=False)
    surface = get_agent_surface()
    surface.reset()
    secret_file = surface.ensure_operator_file(tmp_path)
    base = {
        "AGENTOS_GATEWAY_TOKEN": _TOKEN,
        "AGENTOS_OPERATOR_SECRET_FILE": str(secret_file),
        "AGENTOS_ALLOW_VERSION_SKEW": "1",
    }
    add = ["cron", "add", "--every", "1h", "--job-kind", "agent_turn", "--text", "x", "--json"]
    try:
        async with _gateway() as url:
            env = {**base, "AGENTOS_GATEWAY_URL": url}
            agent_env = {**env, "AGENTOS_AGENT_TOKEN": "minted-for-a-shell"}
            refused = [
                await asyncio.to_thread(_cli, [*add, *flags], agent_env)
                for flags in (["--delegation"], ["--elevated"], ["--script", "watch.sh"])
            ]
            updated = await asyncio.to_thread(
                _cli, ["cron", "update", "job", "--delegation", "--json"], agent_env
            )
            # Control: the operator's own terminal passes the gate (and finds
            # no scheduler in this bare gateway).
            operator = await asyncio.to_thread(_cli, [*add, "--delegation"], env)
    finally:
        surface.reset()

    for result in [*refused, updated]:
        assert result.exit_code == 1, result.output
        assert _error_code(result.stderr) == "cron.operator_required"
    assert "cron.operator_required" not in operator.stderr
    assert operator.exit_code != 0


# ---------------------------------------------------------------------------
# The in-agent cron tool: the owner, not the envelope kind
# ---------------------------------------------------------------------------


class _ToolScheduler:
    def __init__(self, job: CronJob | None = None) -> None:
        self.jobs = [job] if job is not None else []
        self.added: list[dict[str, Any]] = []

    async def list_jobs(self) -> list[CronJob]:
        return list(self.jobs)

    async def get_job(self, job_id: str) -> CronJob | None:
        return next((job for job in self.jobs if job.id == job_id), None)

    async def add_job(self, **kwargs: Any) -> CronJob:
        self.added.append(kwargs)
        job = _job(kwargs.get("tool_policy"))
        job.id = f"job-{len(self.added)}"
        self.jobs.append(job)
        return job

    async def update_job(self, job_id: str, **patch: Any) -> CronJob | None:
        job = await self.get_job(job_id)
        for key, value in patch.items():
            setattr(job, key, value)
        return job


def _queued_on_console() -> ToolContext:
    """A turn a channel sender queued (``sessions_send``) on the web console."""
    return ToolContext(
        caller_kind=CallerKind.WEB,
        interaction_mode=InteractionMode.INTERACTIVE,
        session_key="agent:main:main",
        agent_id="main",
        authority_ceiling=ToolAuthority(caller_kind="channel", restricted=True),
    )


async def _tool(scheduler: _ToolScheduler, ctx: ToolContext, **kwargs: Any) -> Any:
    control_mod.set_scheduler(scheduler)
    token = current_tool_context.set(ctx)
    try:
        return json.loads(await cron_tool(**kwargs))
    finally:
        current_tool_context.reset(token)
        control_mod.set_scheduler(None)  # type: ignore[arg-type]


_EVERY = {"kind": "every", "every_seconds": 300}


@pytest.mark.parametrize(
    ("kwargs", "refusal"),
    [
        ({"tool_policy": {"delegation": True}}, "tool_policy.delegation requires"),
        ({"tool_policy": {"elevated": "bypass"}}, "tool_policy.elevated requires"),
        ({"script": "watch.sh"}, "scheduling a script requires"),
    ],
)
async def test_a_turn_queued_on_the_console_by_a_channel_is_not_the_owner(
    kwargs: dict[str, Any], refusal: str
) -> None:
    scheduler = _ToolScheduler()

    with pytest.raises(ToolError, match=refusal):
        await _tool(
            scheduler,
            _queued_on_console(),
            action="add",
            schedule=_EVERY,
            task="x",
            job_kind="agent_turn",
            **kwargs,
        )

    assert scheduler.added == []


_TO_A_ROOM = {"mode": "channel", "channel_name": "telegram", "channel_id": "-100123"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"action": "add", "schedule": _EVERY, "task": "x", "job_kind": "agent_turn"},
        {"action": "update", "job_id": "job"},
    ],
    ids=["add", "update"],
)
async def test_it_cannot_aim_a_job_at_a_channel_either(kwargs: dict[str, Any]) -> None:
    scheduler = _ToolScheduler(_job())
    before = scheduler.jobs[0].delivery

    with pytest.raises(ToolError, match="delivery.mode='channel' requires"):
        await _tool(
            scheduler,
            _queued_on_console(),
            session_target="isolated",
            delivery=_TO_A_ROOM,
            **kwargs,
        )

    assert scheduler.added == []
    assert scheduler.jobs[0].delivery == before


async def test_it_cannot_edit_a_delegating_job_and_what_it_writes_is_clipped() -> None:
    scheduler = _ToolScheduler(_job({"delegation": True, "elevated": "off"}))

    with pytest.raises(ToolError, match="delegating cron job requires"):
        await _tool(scheduler, _queued_on_console(), action="update", job_id="job", task="y")
    created = await _tool(
        scheduler,
        _queued_on_console(),
        action="add",
        schedule=_EVERY,
        task="x",
        job_kind="agent_turn",
    )

    assert created["status"] == "scheduled"
    assert scheduler.added[-1]["tool_policy"]["elevated"] == "off"
    assert "delegation" not in scheduler.added[-1]["tool_policy"]


async def test_the_console_itself_is_still_the_owner() -> None:
    scheduler = _ToolScheduler()
    console = ToolContext(
        caller_kind=CallerKind.WEB,
        interaction_mode=InteractionMode.INTERACTIVE,
        session_key="agent:main:main",
        agent_id="main",
    )

    created = await _tool(
        scheduler,
        console,
        action="add",
        schedule=_EVERY,
        task="x",
        job_kind="agent_turn",
        tool_policy={"delegation": True},
    )

    assert created["status"] == "scheduled"
    assert scheduler.added[-1]["tool_policy"] == {"delegation": True}
