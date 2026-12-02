"""Work you start runs without stops; work you did not start is held as before.

Same rig as ``test_team_ops``: the real spawn tools, the real ``TaskRuntime``
with ``dispatch_task_runtime_turn``, the real announce, the real file, patch and
shell tools, the real approval queue and channel relay, and ``cron run`` through
the real cron handler. Only the model (a plan per agent) and the harness process
are scripted. A test calls a tool as a chain's member with ``acting``, on the
context that member's own turn got from the route.

Every cell that runs for a chain you started (console, or your own direct
message) has its twin for a stranger's direct message, an OpenAI-compatible API
turn, an agent's connection and a scheduled run you did not elevate, where the
same call is refused with the text it had before.
"""

# ruff: noqa: F811 - the rig's fixtures are imported by name

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_team_ops import (  # noqa: F401 - fixtures
    DM_KEY,
    OWNER,
    SCHEDULE,
    STRANGER,
    TOOLS,
    Ops,
    _chain_you_did_not_start,
    _fast_inline_wait,
    acting,
    call,
    console,
    direct_message,
    ok,
    ops,
)

from agentos.application import approval_delivery
from agentos.application.approval_queue import get_approval_queue, reset_approval_queue
from agentos.gateway.approval_channel_relay import ChannelApprovalRelay
from agentos.gateway.routing import build_subagent_route_envelope, tool_context_from_envelope
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tools.authority import (
    authority_from_context,
    inherited_elevation,
    stored_metadata,
)
from agentos.tools.builtin import filesystem, patch, shell
from agentos.tools.types import ToolContext

TOOLS.update(
    {
        "exec_command": shell.exec_command,
        "write_file": filesystem.write_file,
        "edit_file": filesystem.edit_file,
        "apply_patch": patch.apply_patch,
    }
)

UNATTENDED = "requires human approval, but this run is unattended"
NOT_YOU = ["a-strangers-dm", "a-scheduled-run", "an-api-turn", "an-agents-connection"]


@pytest.fixture(autouse=True)
def _gateway_defaults(tmp_path: Path) -> Any:
    """A fresh approval queue and the default sandbox runtime (off), as at boot."""
    reset_approval_queue()
    configure_runtime(SandboxSettings(sandbox=False), workspace=tmp_path / "workspace")
    yield
    reset_runtime()
    reset_approval_queue()


def _project(ops: Ops, *, elsewhere: bool = False) -> Path:
    """Your project: the main agent's workspace, outside every role folder.

    *elsewhere*: a directory outside every agent's workspace instead (the
    subagent of a scheduled run is the job's own agent, here ``main``)."""
    project = ops.rig.tmp / "elsewhere" if elsewhere else ops.rig.workspace
    project.mkdir(exist_ok=True)
    (project / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (project / "old.log").write_text("x\n", encoding="utf-8")
    return project


def _add_file_patch(path: Path) -> str:
    return f"*** Begin Patch\n*** Add File: {path}\n+patched\n*** End Patch\n"


async def _dev_work(project: Path) -> dict[str, str]:
    """What a specialist does to fix a bug in the project, one tool each."""
    return {
        "write_file": await call(
            "write_file", path=str(project / "test_calc.py"), content="assert True\n"
        ),
        "edit_file": await call(
            "edit_file", path=str(project / "calc.py"), old_text="a - b", new_text="a + b"
        ),
        "apply_patch": await call("apply_patch", patch=_add_file_patch(project / "notes.txt")),
        "rm": await call("exec_command", command="rm -f old.log", workdir=str(project)),
    }


def _done(project: Path) -> dict[str, bool]:
    return {
        "write_file": (project / "test_calc.py").exists(),
        "edit_file": "a + b" in (project / "calc.py").read_text(encoding="utf-8"),
        "apply_patch": (project / "notes.txt").exists(),
        "rm": not (project / "old.log").exists(),
    }


# ── 1. A subagent runs at its chain's elevation ──────────────────────────────


async def test_a_specialist_you_started_edits_the_project_and_runs_warned_commands(
    ops: Ops,
) -> None:
    project = _project(ops)
    coordinator, researcher = await ops.start(console(ops), "coordinator", "researcher")

    assert coordinator.elevated == researcher.elevated == "bypass"
    assert Path(str(researcher.workspace_dir)) != project
    with acting(researcher):
        results = await _dev_work(project)

    assert not any(out.startswith("ERROR") for out in results.values()), results
    assert _done(project) == dict.fromkeys(results, True)
    assert get_approval_queue().list_pending("exec") == []


@pytest.mark.parametrize("who", NOT_YOU)
async def test_a_chain_you_did_not_start_is_refused_the_same_work(
    ops: Ops, who: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(ops, elsewhere=True)
    child = await _chain_you_did_not_start(ops, who, monkeypatch)

    assert child.elevated is None and inherited_elevation(child) is None
    with acting(child):
        results = await _dev_work(project)

    assert UNATTENDED in results["write_file"] and UNATTENDED in results["edit_file"]
    assert UNATTENDED in results["rm"]
    # A scheduled run's surface never had apply_patch; the others are refused the path.
    refused_patch = "not offered" if who == "a-scheduled-run" else "resolves outside patch root"
    assert refused_patch in results["apply_patch"]
    assert _done(project) == dict.fromkeys(results, False)
    assert get_approval_queue().list_pending("exec") == []


async def test_full_at_the_console_reaches_a_subagent_as_bypass(ops: Ops, tmp_path: Path) -> None:
    (researcher,) = await ops.start(console(ops, elevated="full"), "researcher")

    assert researcher.authority_ceiling is not None
    assert researcher.authority_ceiling.elevated == "full"
    # The sensitive-path block is what "full" turns off: a subagent keeps it.
    assert researcher.elevated == "bypass"
    with acting(researcher):
        out = json.loads(
            await call("write_file", path=str(Path.home() / ".ssh" / "authorized_keys"), content="")
        )
    assert out["status"] == "blocked"


async def test_lockdown_and_deny_globs_still_bind_an_elevated_subagent(ops: Ops) -> None:
    project = _project(ops)
    (locked,) = await ops.start(console(ops, workspace_lockdown=True), "researcher")
    assert locked.elevated == "bypass" and locked.workspace_lockdown

    with acting(locked):
        out = await call("write_file", path=str(project / "x.txt"), content="x")
    assert "blocked by workspace lockdown" in out and not (project / "x.txt").exists()


async def test_a_sandboxed_console_turn_gives_its_subagent_no_elevation(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentos.tools.authority._sandbox_on", lambda: True)
    root = console(ops)
    root.elevated = None  # the sandbox is on: ``permissions.default_mode`` is off

    (researcher,) = await ops.start(root, "researcher")

    assert researcher.authority_ceiling is not None and researcher.authority_ceiling.sandboxed
    assert researcher.elevated is None


async def test_after_a_restart_a_subagent_has_no_elevation(ops: Ops) -> None:
    (researcher,) = await ops.start(console(ops), "researcher")
    envelope = build_subagent_route_envelope(
        session_key=str(researcher.session_key),
        parent_session_key="agent:main:main",
        agent_id="researcher",
        authority=authority_from_context(console(ops)),
    )
    live = tool_context_from_envelope(envelope, workspace_dir=str(ops.rig.workspace))
    assert live.elevated == "bypass"

    # What the task ledger keeps has no token, and a restart forgets every root.
    stored = stored_metadata(envelope.metadata)
    assert "root_token" not in stored["caller_authority"]
    envelope.metadata["caller_authority"] = {
        k: v for k, v in stored["caller_authority"].items() if k != "root_ref"
    }
    after = tool_context_from_envelope(envelope, workspace_dir=str(ops.rig.workspace))
    assert after.authority_ceiling is not None and after.authority_ceiling.elevated == "bypass"
    assert after.elevated is None


# ── Your own direct message asks first: so does its team ─────────────────────


async def _exec_row() -> dict[str, Any]:
    for _ in range(1000):
        rows = get_approval_queue().list_pending("exec")
        if rows:
            return rows[0]
        await asyncio.sleep(0.005)
    raise AssertionError("no exec approval reached the queue")


async def test_a_warned_command_from_your_dms_team_asks_you_there_and_runs_once_allowed(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(ops)
    dm_sent: list[Any] = []

    class _Telegram:
        name = "tg"
        capability_profile = SimpleNamespace(channel_type="telegram")

        async def send(self, message: Any) -> None:
            dm_sent.append(message)

    approval_delivery.set_lineage_resolver(lambda key: [ops.parents.get(key, "")])
    relay = ChannelApprovalRelay(
        lambda: SimpleNamespace(get=lambda name: _Telegram() if name == "tg" else None),
        index_ref=lambda: SimpleNamespace(  # type: ignore[arg-type,return-value]
            route=lambda key: SimpleNamespace(channel="tg", to=OWNER) if key == DM_KEY else None
        ),
    )
    approval_delivery.register_listener(relay)
    try:
        dm = await direct_message(ops, OWNER, monkeypatch)
        assert dm.owner_dm and dm.elevated == "on"
        (researcher,) = await ops.start(dm, "researcher")
        assert researcher.elevated == "on"

        with acting(researcher):
            running = asyncio.ensure_future(
                call("exec_command", command="rm -f old.log", workdir=str(project))
            )
            row = await _exec_row()
            # Nothing ran yet; the request names the subagent's session and went to
            # the queue (the console) and to your direct message with buttons.
            assert (project / "old.log").exists()
            assert row["params"]["sessionKey"] == researcher.session_key
            assert row["params"]["command"] == "rm -f old.log"
            await ops.settle(lambda: bool(dm_sent))
            buttons = dm_sent[0].metadata["reply_markup"]["inline_keyboard"][0]
            assert [b["callback_data"] for b in buttons] == [
                f"approve:{row['id']}",
                f"deny:{row['id']}",
            ]
            assert dm_sent[0].metadata["chat_id"] == OWNER
            get_approval_queue().resolve(row["id"], True, resolved_by="operator")
            out = await running

        assert not out.startswith("ERROR") and not (project / "old.log").exists()
    finally:
        approval_delivery.unregister_listener(relay)
        approval_delivery.set_lineage_resolver(None)


async def test_denying_it_in_your_dm_stops_the_command(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(ops)
    dm = await direct_message(ops, OWNER, monkeypatch)
    (researcher,) = await ops.start(dm, "researcher")

    with acting(researcher):
        running = asyncio.ensure_future(
            call("exec_command", command="rm -f old.log", workdir=str(project))
        )
        row = await _exec_row()
        get_approval_queue().resolve(row["id"], False, resolved_by="operator")
        out = json.loads(await running)

    assert out["status"] == "approval_denied" and (project / "old.log").exists()


async def test_bypass_in_your_dm_runs_its_teams_warned_commands_unasked(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(ops)
    dm = await direct_message(ops, OWNER, monkeypatch)
    dm.elevated = "bypass"  # permissions.owner_dm_mode = "bypass"
    (researcher,) = await ops.start(dm, "researcher")

    with acting(researcher):
        results = await _dev_work(project)

    assert _done(project) == dict.fromkeys(results, True)
    assert get_approval_queue().list_pending("exec") == []


async def test_a_strangers_team_is_never_asked_about(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(ops)
    child = await _chain_you_did_not_start(ops, "a-strangers-dm", monkeypatch)

    with acting(child):
        out = await call("exec_command", command="rm -f old.log", workdir=str(project))

    assert UNATTENDED in out and (project / "old.log").exists()
    assert get_approval_queue().list_pending("exec") == []


# ── A scheduled job you elevated: its subagents run at its elevation ─────────


async def _run_job(ops: Ops, tool_policy: dict[str, Any], project: Path) -> dict[str, Any]:
    """Create a job at the console, run it through the real cron handler; what
    the job's subagent got from the same work."""
    seen: dict[str, Any] = {}

    async def _job(ctx: ToolContext) -> str:
        seen["job"] = ctx
        spawned = await call("sessions_spawn", agent_id="main", task="clean up")
        if spawned.startswith("ERROR"):
            return spawned
        return await call("sessions_yield")

    async def _helper(ctx: ToolContext) -> str:
        seen["helper"] = ctx
        seen["results"] = await _dev_work(project)
        return "done"

    ops.turns.plans["cron"] = _job
    ops.turns.plans["main"] = _helper
    with acting(console(ops)):
        added = ok(
            await call(
                "cron",
                action="add",
                schedule=SCHEDULE,
                task="nightly",
                job_kind="agent_turn",
                tool_policy=tool_policy,
                delivery={"mode": "none"},
            )
        )
        ok(await call("cron", action="run", job_id=added["job_id"]))
    return seen


async def test_the_subagent_of_a_job_you_elevated_runs_at_the_jobs_elevation(ops: Ops) -> None:
    project = _project(ops, elsewhere=True)

    seen = await _run_job(ops, {"elevated": "bypass", "delegation": True}, project)

    assert seen["job"].elevated == "bypass" and seen["helper"].elevated == "bypass"
    # An elevated job's surface is a shell and file writes (no apply_patch).
    results = {k: v for k, v in seen["results"].items() if k != "apply_patch"}
    assert not any(out.startswith("ERROR") for out in results.values()), results
    assert _done(project) == {**dict.fromkeys(results, True), "apply_patch": False}
    # Once the run is over its token is dead: a late turn there is not elevated.
    assert inherited_elevation(seen["helper"]) is None


async def test_the_subagent_of_a_job_you_did_not_elevate_is_refused(ops: Ops) -> None:
    project = _project(ops, elsewhere=True)

    seen = await _run_job(ops, {"delegation": True}, project)

    assert seen["job"].elevated is None and seen["helper"].elevated is None
    results = seen["results"]
    # A delegating job without elevation has no shell or file tools to hand on.
    assert all(out.startswith("ERROR") for out in results.values()), results
    assert _done(project) == dict.fromkeys(results, False)
