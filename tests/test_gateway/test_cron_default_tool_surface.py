"""What a scheduled agent turn may do, through the path the gateway runs.

The scheduler's ``agent_run`` handler enqueues the turn on a real ``TaskRuntime``,
and the gateway's own task-runtime handler builds its tool context. A job that
asks for no elevation gets no shell and no file writes, whatever
``permissions.cron_default_mode`` says; ``--elevated`` is what grants them.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import agentos.tools.builtin.control as control_mod
from agentos.cli.cron_cmd import cron_app
from agentos.gateway.boot import dispatch_task_runtime_turn
from agentos.gateway.config import GatewayConfig, PermissionsConfig
from agentos.gateway.rpc_cron import _job_to_wire
from agentos.gateway.task_runtime import TaskRuntime
from agentos.scheduler.delivery import DeliveryChain
from agentos.scheduler.handlers import make_agent_run_handler
from agentos.scheduler.payloads import make_agent_turn_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, SessionTarget
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.builtin.control import cron as cron_tool
from agentos.tools.types import CallerKind, ToolContext, current_tool_context

SHELL_AND_WRITES = ("exec_command", "write_file")


@pytest.fixture
async def storage(tmp_path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


class _Runner:
    """Stands in for ``TurnRunner``: records the tool context the turn was given."""

    def __init__(self) -> None:
        self.contexts: list[ToolContext] = []

    def run(self, message: str, session_key: str, **kwargs: Any) -> AsyncIterator[Any]:
        self.contexts.append(kwargs["tool_context"])

        async def _stream() -> AsyncIterator[Any]:
            return
            yield

        return _stream()


async def _run_job(
    storage: SessionStorage, tmp_path: Any, job: CronJob, config: GatewayConfig
) -> ToolContext:
    manager = SessionManager(storage, inject_time_prefix=False)
    runner = _Runner()

    async def _no_emit(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _turn(run: Any) -> None:
        await dispatch_task_runtime_turn(
            run,
            config=config,
            session_manager=manager,
            turn_runner=runner,
            event_emitter=_no_emit,
        )

    runtime = TaskRuntime(storage=storage, turn_handler=_turn, running_heartbeat_interval_s=None)
    handler = make_agent_run_handler(
        DeliveryChain(), session_manager_ref=lambda: manager, task_runtime_ref=lambda: runtime
    )
    try:
        await handler(job)
    finally:
        await runtime.shutdown()
    assert len(runner.contexts) == 1
    return runner.contexts[0]


def _job(**tool_policy: Any) -> CronJob:
    return CronJob(
        id="nightly",
        name="Nightly",
        handler_key="agent_run",
        payload=make_agent_turn_payload("tidy the notes"),
        session_target=SessionTarget.ISOLATED,
        timeout_seconds=30.0,
        tool_policy=tool_policy,
        delivery=DeliveryConfig(best_effort=True),
    )


def _config(tmp_path: Any, cron_default_mode: str = "bypass") -> GatewayConfig:
    return GatewayConfig(
        workspace_dir=str(tmp_path / "workspace"),
        permissions=PermissionsConfig(cron_default_mode=cron_default_mode),
    )


def _offered(ctx: ToolContext, tool: str) -> bool:
    allowed = ctx.allowed_tools
    return (allowed is None or tool in allowed) and tool not in (ctx.denied_tools or set())


@pytest.mark.parametrize("cron_default_mode", ["bypass", "full"])
async def test_a_plain_agent_turn_job_gets_no_shell_and_no_writes(
    storage: SessionStorage, tmp_path: Any, cron_default_mode: str
) -> None:
    ctx = await _run_job(storage, tmp_path, _job(), _config(tmp_path, cron_default_mode))

    assert ctx.elevated is None
    for tool in SHELL_AND_WRITES:
        assert not _offered(ctx, tool), tool


async def test_an_elevated_agent_turn_job_gets_the_shell_and_writes(
    storage: SessionStorage, tmp_path: Any
) -> None:
    ctx = await _run_job(storage, tmp_path, _job(elevated="bypass"), _config(tmp_path, "off"))

    assert ctx.elevated == "bypass"
    for tool in SHELL_AND_WRITES:
        assert _offered(ctx, tool), tool


class _Scheduler:
    def __init__(self, *jobs: CronJob) -> None:
        self.jobs = {job.id: job for job in jobs}

    async def list_jobs(self) -> list[CronJob]:
        return list(self.jobs.values())

    async def get_job(self, job_id: str) -> CronJob | None:
        return self.jobs.get(job_id)


async def _cron_tool(**kwargs: Any) -> dict[str, Any]:
    token = current_tool_context.set(
        ToolContext(caller_kind=CallerKind.CLI, session_key="agent:main:cli:local")
    )
    try:
        return json.loads(await cron_tool(**kwargs))
    finally:
        current_tool_context.reset(token)


async def test_listings_report_the_elevation_a_run_actually_gets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    plain = _job()
    elevated = CronJob(**{**plain.__dict__, "id": "elevated", "tool_policy": {"elevated": "full"}})
    monkeypatch.setattr(control_mod, "_scheduler", _Scheduler(plain, elevated))
    monkeypatch.setattr(control_mod, "_gateway_config", _config(tmp_path, "bypass"))

    # `agentos cron list` / the Web UI read effectiveElevated.
    assert _job_to_wire(plain)["effectiveElevated"] is None
    assert _job_to_wire(elevated)["effectiveElevated"] == "full"
    # The agent's own cron tool.
    listed = {row["job_id"]: row["elevated"] for row in (await _cron_tool(action="list"))["jobs"]}
    assert listed == {"nightly": "", "elevated": "full"}
    assert (await _cron_tool(action="get", job_id="nightly"))["job"]["elevated"] == ""


# ---------------------------------------------------------------------------
# What the docs, bundled skills and --help say about it
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[2]
SKILLS = ROOT / "src" / "agentos" / "skills" / "bundled"
SAYS_NO_SHELL = [
    ROOT / "docs" / "cli.md",
    ROOT / "docs" / "configuration.md",
    ROOT / "docs" / "approvals-and-permissions.md",
    ROOT / "agentos.toml.example",
    SKILLS / "cron" / "SKILL.md",
    SKILLS / "agentos" / "SKILL.md",
]
# What these pages used to claim: that a job with no elevation of its own runs elevated.
_RUNS_ELEVATED_BY_DEFAULT = re.compile(
    r"run(?:s)? elevated by default"
    r"|by default,? (?:scheduled |cron jobs of kind )?`?agent_turn`? jobs run elevated"
    r"|plain (?:console job|one) runs at `cron_default_mode`"
    r"|job would then run at `cron_default_mode`",
    re.IGNORECASE,
)


@pytest.mark.parametrize(
    "doc",
    [*SAYS_NO_SHELL, ROOT / "docs" / "scheduling.md", ROOT / "docs" / "tools-and-sandbox.md"],
    ids=lambda p: p.name if p.name != "SKILL.md" else f"{p.parent.name}/SKILL.md",
)
def test_no_page_says_a_plain_job_runs_elevated(doc: Path) -> None:
    text = " ".join(doc.read_text(encoding="utf-8").replace("#", " ").split())
    assert not _RUNS_ELEVATED_BY_DEFAULT.search(text), _RUNS_ELEVATED_BY_DEFAULT.search(text)


@pytest.mark.parametrize(
    "doc", SAYS_NO_SHELL, ids=lambda p: p.name if p.name != "SKILL.md" else p.parent.name
)
def test_each_page_says_a_job_needs_elevated_for_a_shell(doc: Path) -> None:
    text = " ".join(doc.read_text(encoding="utf-8").replace("#", " ").split())
    assert re.search(r"no shell|elevates no", text), doc
    assert "elevated" in text


def test_cron_add_and_update_help_say_no_shell_without_elevated() -> None:
    for command in ("add", "update"):
        result = CliRunner().invoke(cron_app, [command, "--help"], terminal_width=200)
        assert result.exit_code == 0, result.output
        help_text = " ".join(result.output.replace("│", " ").split())
        assert "gets no shell and no file writes" in help_text, (command, help_text)
