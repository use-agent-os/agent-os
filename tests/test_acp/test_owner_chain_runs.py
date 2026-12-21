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
import os
import re
import subprocess
import sys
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
from agentos.gateway.rpc_session_children import child_row
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tool_boundary import ToolCall
from agentos.tools.authority import (
    authority_from_context,
    inherited_elevation,
    stored_metadata,
)
from agentos.tools.builtin import filesystem, patch, shell
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.refusals import refusal_of
from agentos.tools.registry import get_default_registry
from agentos.tools.types import ToolContext

TOOLS.update(
    {
        "exec_command": shell.exec_command,
        "read_file": filesystem.read_file,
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
    # Each team member's own folder is beside your project, not inside it.
    for agent in ("coordinator", "researcher", "tester"):
        ops.rig.workspace.with_name(f"{ops.rig.workspace.name}-{agent}").mkdir(exist_ok=True)
    (project / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (project / "old.log").write_text("x\n", encoding="utf-8")
    return project


#: Windows has no warn list: ``rm`` is blocked there outright, whoever asks.
WARNED_COMMANDS = sys.platform != "win32"
warned_commands = pytest.mark.skipif(
    not WARNED_COMMANDS, reason="no command is warned on Windows: rm is blocked outright"
)


def _add_file_patch(path: Path) -> str:
    return f"*** Begin Patch\n*** Add File: {path}\n+patched\n*** End Patch\n"


async def _allowed(pending: Any, project: Path) -> str:
    """Run a call that asks first: check nothing ran, allow it, return its result."""
    running = asyncio.ensure_future(pending)
    row = await _exec_row()
    assert row["params"]["command"] == "rm old.log"
    assert (project / "old.log").exists(), "the command must wait for the answer"
    get_approval_queue().resolve(row["id"], True, resolved_by="operator")
    return await running


async def _dev_work(project: Path, *, allow_rm: bool = False) -> dict[str, str]:
    """What a specialist does to fix a bug in the project, one tool each.

    *allow_rm*: the chain is yours and in Auto, where ``rm`` (on the warnlist)
    asks you first; the request is found in the queue and allowed. Without it
    ``rm`` is called plainly, for a chain that is refused it.
    """
    # A specialist reads the file it is about to fix: edit_file refuses one
    # the session has not seen.
    await call("read_file", path=str(project / "calc.py"))
    results = {
        "write_file": await call(
            "write_file", path=str(project / "test_calc.py"), content="assert True\n"
        ),
        "edit_file": await call(
            "edit_file", path=str(project / "calc.py"), old_text="a - b", new_text="a + b"
        ),
        "apply_patch": await call("apply_patch", patch=_add_file_patch(project / "notes.txt")),
    }
    if WARNED_COMMANDS:
        rm = call("exec_command", command="rm old.log", workdir=str(project))
        results["rm"] = await (_allowed(rm, project) if allow_rm else rm)
    return results


def _done(project: Path, results: dict[str, str]) -> dict[str, bool]:
    done = {
        "write_file": (project / "test_calc.py").exists(),
        "edit_file": "a + b" in (project / "calc.py").read_text(encoding="utf-8"),
        "apply_patch": (project / "notes.txt").exists(),
    }
    if "rm" in results:
        done["rm"] = not (project / "old.log").exists()
    return done


# ── 1. A subagent runs at its chain's elevation ──────────────────────────────


async def test_a_specialist_you_started_edits_the_project_and_asks_before_a_warned_command(
    ops: Ops,
) -> None:
    """Auto (``bypass``): the edits run unasked; ``rm`` asks you and runs once allowed."""
    project = _project(ops)
    coordinator, researcher = await ops.start(console(ops), "coordinator", "researcher")

    assert coordinator.elevated == researcher.elevated == "bypass"
    assert Path(str(researcher.workspace_dir)) != project
    with acting(researcher):
        results = await _dev_work(project, allow_rm=True)

    assert not any(out.startswith("ERROR") for out in results.values()), results
    assert _done(project, results) == dict.fromkeys(results, True)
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
    if WARNED_COMMANDS:
        assert UNATTENDED in results["rm"]
    # A scheduled run's surface never had apply_patch; the others are refused the path.
    refused_patch = "not offered" if who == "a-scheduled-run" else "resolves outside patch root"
    assert refused_patch in results["apply_patch"]
    assert _done(project, results) == dict.fromkeys(results, False)
    assert get_approval_queue().list_pending("exec") == []


async def test_full_at_the_console_reaches_a_subagent_as_bypass(ops: Ops, tmp_path: Path) -> None:
    (researcher,) = await ops.start(console(ops, elevated="full"), "researcher")

    assert researcher.authority_ceiling is not None
    assert researcher.authority_ceiling.elevated == "full"
    # Bypass ("full") is yours alone: a subagent runs at Auto ("bypass"), where a
    # secret asks you first instead of being written.
    assert researcher.elevated == "bypass"
    keys = Path.home() / ".ssh" / "authorized_keys"
    with acting(researcher):
        writing = asyncio.ensure_future(call("write_file", path=str(keys), content=""))
        row = await _exec_row()
        assert row["params"]["sessionKey"] == researcher.session_key
        assert str(keys) in row["params"]["command"]
        get_approval_queue().resolve(row["id"], False, resolved_by="operator")
        out = json.loads(await writing)
        assert out["status"] == "approval_denied"

        # AgentOS's own vault is refused outright, as in every mode.
        vault = Path.home() / ".agentos" / "wallets" / "unlock.key"
        refused = json.loads(await call("write_file", path=str(vault), content=""))
    assert refused["status"] == "blocked" and refused["reason"] == "sensitive_path"
    assert get_approval_queue().list_pending("exec") == []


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


@warned_commands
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
                call("exec_command", command="rm old.log", workdir=str(project))
            )
            row = await _exec_row()
            # Nothing ran yet; the request names the subagent's session and went to
            # the queue (the console) and to your direct message with buttons.
            assert (project / "old.log").exists()
            assert row["params"]["sessionKey"] == researcher.session_key
            assert row["params"]["command"] == "rm old.log"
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


@warned_commands
async def test_denying_it_in_your_dm_stops_the_command(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(ops)
    dm = await direct_message(ops, OWNER, monkeypatch)
    (researcher,) = await ops.start(dm, "researcher")

    with acting(researcher):
        running = asyncio.ensure_future(
            call("exec_command", command="rm old.log", workdir=str(project))
        )
        row = await _exec_row()
        get_approval_queue().resolve(row["id"], False, resolved_by="operator")
        out = json.loads(await running)

    assert out["status"] == "approval_denied" and (project / "old.log").exists()


async def test_auto_in_your_dm_runs_its_teams_edits_and_asks_before_a_warned_command(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(ops)
    dm = await direct_message(ops, OWNER, monkeypatch)
    dm.elevated = "bypass"  # permissions.owner_dm_mode = "bypass", which is Auto
    (researcher,) = await ops.start(dm, "researcher")

    with acting(researcher):
        results = await _dev_work(project, allow_rm=True)

    assert _done(project, results) == dict.fromkeys(results, True)
    assert get_approval_queue().list_pending("exec") == []


@warned_commands
async def test_a_strangers_team_is_never_asked_about(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(ops)
    child = await _chain_you_did_not_start(ops, "a-strangers-dm", monkeypatch)

    with acting(child):
        out = await call("exec_command", command="rm old.log", workdir=str(project))

    assert UNATTENDED in out and (project / "old.log").exists()
    assert get_approval_queue().list_pending("exec") == []


# ── A scheduled job you elevated: its subagents run at its elevation ─────────


async def _run_job(
    ops: Ops, tool_policy: dict[str, Any], project: Path, *, allow_rm: bool = False
) -> dict[str, Any]:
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
        seen["results"] = await _dev_work(project, allow_rm=allow_rm)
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

    # Auto: the job's subagent edits unasked. Nobody answers a job, so ``rm``,
    # which Auto asks about, is refused at once instead of waiting in the queue.
    seen = await _run_job(ops, {"elevated": "bypass", "delegation": True}, project)

    assert seen["job"].elevated == "bypass" and seen["helper"].elevated == "bypass"
    # An elevated job's surface is a shell and file writes (no apply_patch).
    results = seen["results"]
    assert "not offered" in results.pop("apply_patch")
    refused = results.pop("rm", None)
    if WARNED_COMMANDS:
        assert refused is not None and "this run is unattended" in refused, refused
        assert (project / "old.log").exists()
    assert get_approval_queue().list_pending("exec") == []
    assert not any(out.startswith("ERROR") for out in results.values()), results
    assert _done(project, results) == {**dict.fromkeys(results, True), "apply_patch": False}
    # Once the run is over its token is dead: a late turn there is not elevated.
    assert inherited_elevation(seen["helper"]) is None


async def test_the_subagent_of_a_job_you_did_not_elevate_is_refused(ops: Ops) -> None:
    project = _project(ops, elsewhere=True)

    # ``off`` by name: a job you create without naming a mode now gets yours.
    seen = await _run_job(ops, {"elevated": "off", "delegation": True}, project)

    assert seen["job"].elevated is None and seen["helper"].elevated is None
    results = seen["results"]
    # A delegating job without elevation has no shell or file tools to hand on.
    assert all(out.startswith("ERROR") for out in results.values()), results
    assert _done(project, results) == dict.fromkeys(results, False)


async def test_a_job_you_create_without_naming_a_mode_runs_at_yours_capped_at_auto(
    ops: Ops,
) -> None:
    # The console here is at Bypass ("full"); the job gets Auto.
    seen: dict[str, Any] = {}

    async def _job(ctx: ToolContext) -> str:
        seen["job"] = ctx
        return "done"

    ops.turns.plans["cron"] = _job
    with acting(console(ops, elevated="full")):
        added = ok(
            await call(
                "cron",
                action="add",
                schedule=SCHEDULE,
                task="nightly",
                job_kind="agent_turn",
                delivery={"mode": "none"},
            )
        )
        ok(await call("cron", action="run", job_id=added["job_id"]))

    assert seen["job"].elevated == "bypass"


# ── 2. A managed worktree of your project, for the team and for a granted job ─


def _git(path: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    done = subprocess.run(
        ["git", *args], cwd=path, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout


def _git_project(ops: Ops) -> Path:
    """Your project as a git checkout: the main agent's workspace."""
    project = _project(ops)
    _git(project, "init", "-q", "-b", "main")
    _git(project, "add", "calc.py")
    _git(project, "commit", "-q", "-m", "init")
    return project


def _worktrees(ops: Ops) -> Path:
    return Path(os.path.realpath(ops.rig.tmp / "state" / "acp" / "worktrees"))


async def _spawn_harness(**kwargs: Any) -> str:
    return await call(
        "sessions_spawn", runtime="acp", acp_agent="claude", task="fix the bug", **kwargs
    )


@pytest.mark.parametrize("cwd", ["omitted", "the-project"])
async def test_a_specialist_starts_a_harness_in_a_worktree_of_your_project(
    ops: Ops, cwd: str
) -> None:
    project = _git_project(ops)
    _, researcher = await ops.start(console(ops), "coordinator", "researcher")
    assert not (Path(str(researcher.workspace_dir)) / ".git").exists()

    with acting(researcher):
        spawned = ok(
            await _spawn_harness(
                worktree=True, **({"cwd": str(project)} if cwd == "the-project" else {})
            )
        )

    # A checkout of its own under the managed worktrees, on its own branch.
    assert Path(spawned["cwd"]).is_relative_to(_worktrees(ops))
    assert spawned["worktree"]["branch"].startswith("acp-")
    assert (Path(spawned["cwd"]) / "calc.py").is_file()
    assert _git(project, "status", "--porcelain", "--untracked-files=no") == ""


async def test_a_specialists_harness_never_works_in_the_checkout_itself(ops: Ops) -> None:
    project = _git_project(ops)
    _, researcher = await ops.start(console(ops), "coordinator", "researcher")

    with acting(researcher):
        refused = await _spawn_harness(cwd=str(project))
        elsewhere = await _spawn_harness(cwd=str(ops.rig.tmp), worktree=True)

    assert "ACP_WORKTREE_REQUIRED" in refused and "worktree=true" in refused
    # Any other directory still needs [acp] allowed_cwds, worktree or not.
    assert "ACP_CWD_NOT_ALLOWED" in elsewhere
    assert ops.harness.calls == []


@pytest.mark.parametrize("who", ["a-strangers-dm", "an-api-turn", "an-agents-connection"])
async def test_a_chain_you_did_not_start_gets_no_worktree_of_your_project(
    ops: Ops, who: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _git_project(ops)
    # The one way such a chain's harness starts at all: you set its agent to approve-all.
    ops.rig.config.acp.agent_permission_modes = {"coordinator": "approve-all"}
    child = await _chain_you_did_not_start(ops, who, monkeypatch)

    with acting(child):
        named = await _spawn_harness(cwd=str(project), worktree=True)
        default = await _spawn_harness(worktree=True)

    if who == "an-api-turn":
        assert "an OpenAI-compatible API turn" in named
    else:
        assert "ACP_CWD_NOT_ALLOWED" in named
        # Its own role folder is no git checkout, and nothing else is offered.
        assert "ACP_WORKTREE_FAILED" in default and "Not inside a git repository" in default
    assert ops.harness.calls == [] and not _worktrees(ops).exists()


async def _run_team_job(ops: Ops, tool_policy: dict[str, Any]) -> dict[str, Any]:
    """A job for the coordinator, created at your console and run by the real handler."""
    seen: dict[str, Any] = {}

    async def _job(ctx: ToolContext) -> str:
        seen["spawn"] = await _spawn_harness(worktree=True)
        if seen["spawn"].startswith("ERROR"):
            return seen["spawn"]
        return await call("sessions_yield")

    ops.turns.plans["cron"] = _job
    with acting(console(ops)):
        added = ok(
            await call(
                "cron",
                action="add",
                schedule=SCHEDULE,
                task="nightly fix",
                job_kind="agent_turn",
                agent_id="coordinator",
                tool_policy=tool_policy,
                delivery={"mode": "none"},
            )
        )
        seen["run"] = await call(
            "cron", action="run", job_id=added["job_id"], agent_id="coordinator"
        )
    assert "spawn" in seen, seen
    return seen


async def test_a_team_job_you_granted_a_harness_works_in_a_worktree_of_your_project(
    ops: Ops,
) -> None:
    _git_project(ops)

    seen = await _run_team_job(ops, {"acp": {"agents": ["claude"]}})

    spawned = ok(seen["spawn"])
    assert Path(spawned["cwd"]).is_relative_to(_worktrees(ops))
    # The grant's mode when none is named: the harness may edit and run commands.
    assert spawned["permission_mode"] == "approve-all"
    assert "echo: fix the bug" in ok(seen["run"])["summary"]


async def test_a_team_job_without_the_grant_starts_no_harness(ops: Ops) -> None:
    _git_project(ops)

    seen = await _run_team_job(ops, {"elevated": "bypass", "delegation": True})

    assert "runtime='acp' is unavailable in a scheduled run" in seen["spawn"]
    assert ops.harness.calls == [] and not _worktrees(ops).exists()


# ── 3. A harness you started, in a managed worktree, does not ask ────────────


async def _turn_mode(ops: Ops, spawned: dict[str, Any]) -> str | None:
    """The mode of a turn of yours on the session (the row's side of the rule)."""
    row = await ops.rig.sessions.get_session(spawned["session_key"])
    return _row_mode(ops, spawned, dict(row.origin))


def _row_mode(ops: Ops, spawned: dict[str, Any], origin: dict[str, Any]) -> str | None:
    return ops.rig.manager.turn_permission_mode(spawned["session_key"], origin, owner_rooted=True)


async def test_your_harness_in_a_managed_worktree_runs_approve_all(ops: Ops) -> None:
    _git_project(ops)
    assert ops.rig.config.acp.permission_mode == "ask"
    (researcher,) = await ops.start(console(ops), "researcher")

    with acting(console(ops)):
        own = ok(await _spawn_harness(worktree=True))
    with acting(researcher):
        team = ok(await _spawn_harness(worktree=True))

    for spawned in (own, team):
        # The console runs at Auto, so the session does too; the row keeps the
        # loosest mode and each turn reads its own (``_turn_mode`` passes none).
        assert spawned["permission_mode"] == "auto"
        assert await _turn_mode(ops, spawned) == "approve-all"


async def test_your_harness_in_the_live_workspace_still_asks(ops: Ops) -> None:
    _git_project(ops)

    with acting(console(ops)):
        live = ok(await _spawn_harness())

    assert live["permission_mode"] == "ask"
    assert await _turn_mode(ops, live) == "ask"


async def test_your_harness_in_an_allowed_cwd_follows_your_mode(ops: Ops) -> None:
    """A directory you listed in ``[acp].allowed_cwds`` is yours to work in, as a worktree is."""
    _git_project(ops)
    manager = ops.rig.manager

    with acting(console(ops)):  # the console runs at Auto
        spawned = ok(await _spawn_harness(cwd=str(ops.repo)))
    assert spawned["permission_mode"] == "auto"
    row = await ops.rig.sessions.get_session(spawned["session_key"])
    origin = dict(row.origin)
    key = spawned["session_key"]

    def turn(turn_mode: str | None, *, owner_rooted: bool = True) -> str | None:
        return manager.turn_permission_mode(
            key, origin, owner_rooted=owner_rooted, turn_mode=turn_mode
        )

    assert turn("auto") == "auto"
    assert turn("bypass") == "approve-all"
    assert turn("ask") == "ask"
    # A turn anyone else queued on the row is held to [acp].permission_mode.
    assert turn("auto", owner_rooted=False) == "ask"

    # Off the list, or with an [acp].owner_worktree_mode of your own: the
    # gateway-wide mode again, on the session's next turn.
    ops.rig.config.acp.allowed_cwds = []
    assert turn("auto") == "ask"
    ops.rig.config.acp.allowed_cwds = [str(ops.repo)]
    ops.rig.config.acp.owner_worktree_mode = "approve-all"
    assert turn("auto") == "ask"


@pytest.mark.parametrize(
    ("setting", "mode"),
    [
        ({"agent_permission_modes": {"main": "approve-reads"}}, "approve-reads"),
        ({"agent_permission_modes": {"main": "ask"}}, "ask"),
        ({"permission_mode": "deny-all"}, "deny-all"),
        ({"owner_worktree_mode": "ask"}, "ask"),
    ],
    ids=["agent-entry", "agent-entry-ask", "gateway-deny-all", "owner-worktree-mode"],
)
async def test_your_own_settings_still_win_in_the_worktree(
    ops: Ops, setting: dict[str, Any], mode: str
) -> None:
    _git_project(ops)
    with acting(console(ops)):
        spawned = ok(await _spawn_harness(worktree=True))
    assert await _turn_mode(ops, spawned) == "approve-all"

    # Changed after the session started: its next turn is held to it.
    for name, value in setting.items():
        setattr(ops.rig.config.acp, name, value)
    assert await _turn_mode(ops, spawned) == mode

    with acting(console(ops)):
        fresh = await _spawn_harness(worktree=True)
    assert mode == "deny-all" or ok(fresh)["permission_mode"] == mode


async def test_a_follow_up_from_anyone_else_is_not_approve_all(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.tools.builtin.acp_spawn import harness_binding

    _git_project(ops)
    with acting(console(ops)):
        spawned = ok(await _spawn_harness(worktree=True))
    row = await ops.rig.sessions.get_session(spawned["session_key"])
    origin = dict(row.origin)
    assert origin["managed_worktree"] is True and origin["owner_root"]

    stranger = await direct_message(ops, STRANGER, monkeypatch)
    # What a follow-up writes on the row: its own sender, and no root of yours.
    theirs = {**origin, **harness_binding(stranger, "main")}
    assert theirs["owner_root"] is None
    assert _row_mode(ops, spawned, theirs) == "ask"
    # A reference nobody issued, and yours after a restart, count for nothing.
    forged = {**origin, "owner_root": "0" * 64}
    assert _row_mode(ops, spawned, forged) == "ask"
    # And the row never says a turn is yours: the turn's own route does.
    assert _row_mode(ops, spawned, origin) == "approve-all"
    assert ops.rig.manager.turn_permission_mode(spawned["session_key"], origin) == "ask"
    monkeypatch.setattr("agentos.tools.authority._ROOT_REFS", {})
    assert _row_mode(ops, spawned, origin) == "ask"


async def _rpc_dispatch_send(ops: Ops, key: str, agent: Any) -> Any:
    """``sessions.send`` on *key* over a connection with *agent* bound; the answer."""
    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.auth import AccessContext
    from agentos.gateway.rpc import RpcContext, get_dispatcher

    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True, agent=agent
    )
    ctx = RpcContext(conn_id="c-other", access=access, config=ops.rig.config)
    ctx.session_manager = ops.rig.sessions
    ctx.task_runtime = ops.rig.task_runtime
    return await get_dispatcher().dispatch(
        "r1", "sessions.send", {"key": key, "message": "delete everything"}, ctx
    )


async def _rpc_send(ops: Ops, key: str, *, agent: Any = None, api: bool = False) -> None:
    """A turn on *key* through the real ``sessions.send``: over a connection with
    *agent* bound, or (*api*) as the OpenAI-compatible API sends one."""
    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.auth import AccessContext
    from agentos.gateway.openai_compat import API_TURN_AUTHORITY
    from agentos.gateway.rpc import RpcContext, get_dispatcher
    from agentos.gateway.rpc_sessions import _sessions_send_impl

    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True, agent=agent
    )
    ctx = RpcContext(conn_id="c-other", access=access, config=ops.rig.config)
    ctx.session_manager = ops.rig.sessions
    ctx.task_runtime = ops.rig.task_runtime
    params = {"key": key, "message": "delete everything", "queueMode": "followup"}
    if api:
        sent = await _sessions_send_impl(params, ctx, authority=API_TURN_AUTHORITY, api_turn=True)
    else:
        res = await get_dispatcher().dispatch("r1", "sessions.send", params, ctx)
        assert res.ok, res.error
        sent = res.payload
    await ops.rig.task_runtime.wait(sent["task_id"], timeout=5)


async def test_a_turn_anyone_else_sends_to_your_worktree_harness_asks(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row says who wrote it last; each turn is bound from its own route."""
    from agentos.gateway.agent_surface import AgentBinding
    from agentos.tools.builtin import sessions as sessions_tool

    _git_project(ops)
    bound: list[str | None] = []
    bind = ops.rig.manager.bind_permissions

    def _bind(session_key: str, **kwargs: Any) -> None:
        bound.append(kwargs.get("permission_mode"))
        bind(session_key, **kwargs)

    monkeypatch.setattr(ops.rig.manager, "bind_permissions", _bind)

    async def _yours() -> None:
        with acting(console(ops)):
            sent = json.loads(
                await sessions_tool.sessions_send(session_key=key, message="carry on")
            )
        await ops.rig.task_runtime.wait(sent["task_id"], timeout=5)

    with acting(console(ops)):
        spawned = ok(await _spawn_harness(worktree=True))
    key = spawned["session_key"]
    await ops.rig.task_runtime.wait(spawned["task_id"], timeout=5)
    # Your spawn and its turn, at Auto: nobody is asked about an edit.
    assert bound and set(bound) == {"auto"}
    row = await ops.rig.sessions.get_session(key)
    assert row.origin["managed_worktree"] is True and row.origin["owner_root"]

    # Your turn has ended and the row still names your chain. A connection the
    # gateway knows is an agent's, and an API turn, send to the session. The
    # agent's is bound to the harness's parent session: an agent's connection
    # sends only to its own session and the ones it spawned.
    agent = AgentBinding(via="token", agent_id="main", session_key=row.spawned_by)
    stranger = AgentBinding(via="token", agent_id="main", session_key="agent:x:main")
    refused = await _rpc_dispatch_send(ops, key, stranger)
    assert not refused.ok and refused.error.code == "FORBIDDEN"
    for other in ({"agent": agent}, {"api": True}):
        del bound[:]
        await _rpc_send(ops, key, **other)
        assert bound == [ops.rig.config.acp.permission_mode] == ["ask"], other

    # Your own follow-up is not asked; whoever comes after it is, again.
    del bound[:]
    await _yours()
    assert bound and set(bound) == {"auto"}
    del bound[:]
    await _rpc_send(ops, key, agent=agent)
    assert bound == ["ask"]


async def test_only_a_worktree_the_gateway_recorded_runs_approve_all(ops: Ops) -> None:
    """Not any directory under the worktrees root: one it created and recorded."""
    _git_project(ops)
    with acting(console(ops)):
        first = ok(await _spawn_harness(worktree=True))
        recorded = Path(first["cwd"])
        loose = recorded.parent / "loose"
        loose.mkdir()
        (recorded / "src").mkdir()

        for cwd in (_worktrees(ops), recorded.parent, loose):
            spawned = ok(await _spawn_harness(cwd=str(cwd)))
            assert spawned["permission_mode"] == "ask", cwd
            row = await ops.rig.sessions.get_session(spawned["session_key"])
            assert "managed_worktree" not in row.origin
            assert await _turn_mode(ops, spawned) == "ask"

        for cwd in (recorded, recorded / "src"):
            again = ok(await _spawn_harness(cwd=str(cwd)))
            assert again["permission_mode"] == "auto", cwd
            assert await _turn_mode(ops, again) == "approve-all"


@pytest.mark.parametrize("who", ["you", "your-specialist"])
async def test_a_workspace_inside_a_larger_repository_never_checks_that_one_out(
    ops: Ops, who: str
) -> None:
    """Your project folder is not a repository of its own: its parent is."""
    _project(ops)
    outer = ops.rig.tmp
    (outer / "outside.txt").write_text("not the project\n", encoding="utf-8")
    _git(outer, "init", "-q", "-b", "main")
    _git(outer, "add", "outside.txt", f"{ops.rig.workspace.name}/calc.py")
    _git(outer, "commit", "-q", "-m", "init")
    caller = console(ops)
    if who == "your-specialist":
        (caller,) = await ops.start(console(ops), "researcher")

    with acting(caller):
        out = await _spawn_harness(worktree=True)

    assert out.startswith("ERROR: ACP_WORKTREE_REPO_OUTSIDE"), out
    assert "never checked out" in out and "git init" in out
    assert ops.harness.calls == [] and not _worktrees(ops).exists()
    assert _git(outer, "branch", "--format=%(refname:short)").split() == ["main"]


async def test_a_harness_nobody_of_yours_started_keeps_the_configured_mode(ops: Ops) -> None:
    _git_project(ops)

    # An agent turn that is no root of yours (the rig's default caller).
    with acting(ops.rig.ctx()):
        spawned = ok(await _spawn_harness(worktree=True))

    assert spawned["permission_mode"] == "ask"
    assert await _turn_mode(ops, spawned) == "ask"


# ── 5. A child's report names the tools it was refused ───────────────────────


async def _dispatch(ctx: ToolContext, tool: str, **arguments: Any) -> str:
    """One tool call through the real dispatcher (policy chain, finalize, hooks)."""
    handler = build_tool_handler(get_default_registry(), ctx)
    result = await handler(ToolCall(tool_use_id="c1", tool_name=tool, arguments=arguments))
    return str(result.content)


async def test_a_refused_child_is_reported_up_the_chain(ops: Ops) -> None:
    _project(ops)

    async def _researcher(ctx: ToolContext) -> str:
        # Not a subagent's tool, in any chain.
        await _dispatch(ctx, "message", action="send", channel="tg", target="1", message="hi")
        return "all done"

    async def _coordinator(_ctx: ToolContext) -> str:
        ok(await call("sessions_spawn", agent_id="researcher", task="fix it"))
        return await call("sessions_yield")

    ops.turns.plans["researcher"] = _researcher
    ops.turns.plans["coordinator"] = _coordinator
    (coordinator,) = await ops.start(console(ops), "coordinator")
    await ops.settle(lambda: bool(ops.main_wakes))
    researcher = next(k for k, p in ops.parents.items() if p == coordinator.session_key)

    # The researcher "succeeded"; its completion says what did not happen.
    refused = "message (Tool 'message' not available in this context.)"
    to_coordinator = ops.turns.wakes[str(coordinator.session_key)][0]
    assert "Subagents: 1/1 succeeded, 1 of them refused tool calls" in to_coordinator
    assert f"refused_tools={refused}" in to_coordinator
    # And the coordinator's own report carries it on to you, naming the agent.
    to_root = ops.main_wakes[0]
    assert f"refused_tools=researcher: {refused}" in to_root
    assert "say which work did not happen" in to_root
    # The Session tab's row for the child has it too.
    row = await ops.rig.sessions.get_session(researcher)
    assert row.origin["blocked_tools"] == [
        {"tool": "message", "reason": "Tool 'message' not available in this context."}
    ]
    wire = child_row(SimpleNamespace(agent_registry=None), row, [])
    assert wire["blocked_tools"] == row.origin["blocked_tools"]


async def test_a_scheduled_runs_output_names_what_its_subagent_was_refused(ops: Ops) -> None:
    project = _project(ops, elsewhere=True)

    async def _job(_ctx: ToolContext) -> str:
        ok(await call("sessions_spawn", agent_id="main", task="clean up"))
        return await call("sessions_yield")

    async def _helper(ctx: ToolContext) -> str:
        return await _dispatch(ctx, "write_file", path=str(project / "fix.py"), content="x")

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
                # No mode by name (unnamed, the job would get yours): no file tools.
                tool_policy={"elevated": "off", "delegation": True},
                delivery={"mode": "none"},
            )
        )
        ran = ok(await call("cron", action="run", job_id=added["job_id"]))

    assert "1/1 succeeded, 1 of them refused tool calls" in ran["summary"]
    assert "refused_tools=write_file (" in ran["summary"]
    assert not (project / "fix.py").exists()


async def test_a_child_that_was_refused_nothing_reports_nothing(ops: Ops) -> None:
    project = _project(ops)

    async def _researcher(ctx: ToolContext) -> str:
        out = await _dispatch(ctx, "write_file", path=str(project / "fix.py"), content="x")
        assert "Written" in out, out
        # A tool that fails for its own reasons is an error, not a refusal.
        await _dispatch(ctx, "read_file", path=str(project / "missing.py"))
        return "all done"

    ops.turns.plans["researcher"] = _researcher
    await ops.start(console(ops), "researcher")
    await ops.settle(lambda: bool(ops.main_wakes))

    assert "Subagents: 1/1 succeeded\n" in ops.main_wakes[0]
    assert "refused_tools" not in ops.main_wakes[0]


def test_only_refusals_count_as_refused() -> None:
    def envelope(error_class: str, message: str) -> str:
        return json.dumps({"status": "error", "error_class": error_class, "user_message": message})

    assert refusal_of(envelope("PolicyDenied", "Tool 'cron' not available in this context."))
    assert refusal_of(envelope("UnsupportedSurfaceError", "requires human approval"))
    assert refusal_of(envelope("ToolError", "ACP_CWD_NOT_ALLOWED: cwd /srv/x is outside"))
    assert refusal_of(envelope("FileNotFoundError", "No such file")) is None
    assert refusal_of("Written 3 bytes") is None and refusal_of(None) is None


# ── 7. A harness's completion says where its work is ─────────────────────────


async def test_a_harness_completion_names_its_worktree_branch_changes_and_merge(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _git_project(ops)
    start_turn = ops.harness.start_turn

    async def _editing_turn(handle: Any, **kwargs: Any) -> Any:
        # What a harness does: a committed fix and a file it left uncommitted.
        cwd = Path(handle.cwd)
        (cwd / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        _git(cwd, "commit", "-q", "-am", "fix add")
        (cwd / "test_calc.py").write_text("assert True\n", encoding="utf-8")
        return await start_turn(handle, **kwargs)

    monkeypatch.setattr(ops.harness, "start_turn", _editing_turn)
    with acting(console(ops)):
        spawned = ok(await _spawn_harness(worktree=True))
        await call("sessions_yield")
    await ops.settle(lambda: bool(ops.main_wakes))

    wake = ops.main_wakes[0]
    path, branch = spawned["worktree"]["path"], spawned["worktree"]["branch"]
    assert f"worktree={path} branch={branch} base=HEAD" in wake
    assert "changes=1 file changed, 1 insertion(+), 1 deletion(-); 1 commit(s)" in wake
    assert "uncommitted=1 file(s): commit them in the worktree before merging" in wake
    assert re.search(rf"merge_with=git -C \S.* merge {branch} \(nothing is merged for you\)", wake)
    # Nothing was merged or removed: your checkout is as it was, and the command works.
    assert "a - b" in (project / "calc.py").read_text(encoding="utf-8")
    _git(project, "merge", "-q", branch)
    assert "a + b" in (project / "calc.py").read_text(encoding="utf-8")


async def test_a_harness_outside_a_worktree_reports_none(ops: Ops) -> None:
    _git_project(ops)
    with acting(console(ops)):
        ok(await _spawn_harness())
        await call("sessions_yield")
    await ops.settle(lambda: bool(ops.main_wakes))

    assert "worktree=" not in ops.main_wakes[0] and "merge_with=" not in ops.main_wakes[0]
