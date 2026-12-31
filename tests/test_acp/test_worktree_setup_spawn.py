"""Worktree preparation through the real spawn path: ``sessions_spawn(runtime="acp",
worktree=true)`` -> task runtime -> ACP dispatch -> manager, with only the harness
faked. The setup command clears the requester's own exec approval path in the
spawning call and runs in the worktree before the harness starts."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from acp_s_fakes import FakeRuntime, Script, text_script
from acp_s_harness import PARENT_KEY, acp_rig

from agentos.acp.manager import AcpSessionClosedError
from agentos.acp.worktree import list_worktrees, worktrees_root
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.builtin.acp_spawn import _prepare_worktree
from agentos.tools.types import ToolError, current_tool_context

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX shell setup commands")

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch):
    for key, value in _GIT_ENV.items():
        monkeypatch.setenv(key, value)
    reset_approval_queue()
    yield
    reset_approval_queue()


def _make_repo(workspace: Path, *, setup: str | None, include: str = '[".env"]') -> None:
    _git(workspace, "init", "-q", "-b", "main")
    (workspace / ".gitignore").write_text(".env\n.setup-done\n")
    (workspace / "app.py").write_text("print('hi')\n")
    (workspace / ".agentos").mkdir()
    lines = [f"include = {include}"]
    if setup is not None:
        lines.append(f"setup = {json.dumps(setup)}")
    (workspace / ".agentos" / "worktree.toml").write_text("\n".join(lines) + "\n")
    _git(workspace, "add", ".gitignore", "app.py", ".agentos/worktree.toml")
    _git(workspace, "commit", "-q", "-m", "init")
    (workspace / ".env").write_text("TOKEN=abc\n")


@contextlib.contextmanager
def _mode(rig, elevated: str | None):
    """Run the spawning call under a permission mode (``full`` is Bypass,
    ``bypass`` is Auto, ``on`` is Ask, ``None`` a turn the owner did not start)."""
    token = current_tool_context.set(dataclasses.replace(rig.ctx(), elevated=elevated))
    try:
        yield
    finally:
        current_tool_context.reset(token)


async def _spawn(**kwargs) -> dict:
    return json.loads(
        await sessions_tool.sessions_spawn(
            runtime="acp", acp_agent="claude", worktree=True, task="fix it", **kwargs
        )
    )


def _ensures(rig) -> list:
    return [call for call in rig.runtime.calls if call[0] == "ensure_session"]


async def test_setup_runs_in_the_worktree_before_the_harness(tmp_path: Path) -> None:
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="test -f app.py && echo ready > .setup-done && echo ok")
        with _mode(rig, "full"):
            out = await _spawn()
        wt = Path(out["worktree"]["path"])
        # Nothing has run yet: the setup belongs to the child's first turn.
        assert (wt / ".env").read_text() == "TOKEN=abc\n"
        assert not (wt / ".setup-done").exists()
        row = await rig.sessions.get_session(out["session_key"])
        assert row.origin["worktree"]["prep"]["setup"]["status"] == "pending"

        await rig.task_runtime.wait(out["task_id"], timeout=10)
        assert (wt / ".setup-done").read_text() == "ready\n"
        assert len(_ensures(rig)) == 1 and _ensures(rig)[0][1].cwd == str(wt)
        origin = (await rig.sessions.get_session(out["session_key"])).origin
        setup = origin["worktree"]["prep"]["setup"]
        assert setup["status"] == "ok" and setup["exit_code"] == 0 and setup["tail"] == "ok"
        assert origin["worktree_report"]["prepared"]["setup"]["status"] == "ok"
        assert origin["worktree_report"]["prepared"]["copied"] == [".env"]
        (meta,) = list_worktrees(worktrees_root(rig.tmp / "state" / "acp"))
        assert meta.prep is not None and meta.prep["setup"]["status"] == "ok"

        # A follow-up turn does not run it again.
        (wt / ".setup-done").unlink()
        send = json.loads(
            await sessions_tool.sessions_send(session_key=out["session_key"], message="more")
        )
        await rig.task_runtime.wait(send["task_id"], timeout=10)
        assert not (wt / ".setup-done").exists()


async def test_failed_setup_fails_the_spawn_with_its_last_lines(tmp_path: Path) -> None:
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo installing; echo 'E: no lockfile' >&2; exit 3")
        with _mode(rig, "full"):
            out = await _spawn()
        task = await rig.task_runtime.wait(out["task_id"], timeout=10)
        assert str(getattr(task.status, "value", task.status)) == "failed"
        assert _ensures(rig) == []  # the harness never started
        origin = (await rig.sessions.get_session(out["session_key"])).origin
        assert origin["last_turn"]["error_code"] == "ACP_WORKTREE_SETUP_FAILED"
        assert "exit code 3" in origin["last_turn"]["error"]
        assert "E: no lockfile" in origin["last_turn"]["error"]
        transcript = await rig.sessions.read_recent_transcript(out["session_key"], 10)
        assert any("E: no lockfile" in str(r.get("content")) for r in transcript)

        # Every later turn is refused the same way, without running it again.
        send = json.loads(
            await sessions_tool.sessions_send(session_key=out["session_key"], message="retry")
        )
        await rig.task_runtime.wait(send["task_id"], timeout=10)
        assert _ensures(rig) == []


async def test_setup_waits_for_approval_under_ask_mode(tmp_path: Path) -> None:
    """Security: under a mode that asks before commands, the setup command does
    not run until the requester's approval exists, and only that approval runs it."""
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        token = current_tool_context.set(dataclasses.replace(rig.ctx(), elevated="on"))
        try:
            pending = await _spawn(worktree_name="fix-1")
            assert pending["status"] == "approval_required"
            assert 'worktree_name="fix-1"' in pending["message"]
            approval_id = pending["approval_id"]
            entry = get_approval_queue().get(approval_id)
            assert entry.params["command"] == "echo ran > .setup-done"
            assert entry.params["sessionKey"] == PARENT_KEY
            # Nothing ran, no child exists and the worktree was not kept.
            assert list_worktrees(worktrees_root(rig.tmp / "state" / "acp")) == []
            children = await rig.sessions.list_sessions(spawned_by=PARENT_KEY)
            assert children == []

            # An approval for another command cannot be used for this one.
            other = get_approval_queue().request(
                namespace="exec",
                params={
                    "toolName": "exec_command",
                    "command": "echo other",
                    "args": {"command": "echo other", "workdir": "/tmp"},
                    "sessionKey": PARENT_KEY,
                },
            )
            get_approval_queue().resolve(other, True)
            with pytest.raises(ToolError, match="does not match"):
                await _spawn(worktree_name="fix-1", setup_approval_id=other)

            get_approval_queue().resolve(approval_id, True)
            out = await _spawn(worktree_name="fix-1", setup_approval_id=approval_id)
        finally:
            current_tool_context.reset(token)
        await rig.task_runtime.wait(out["task_id"], timeout=10)
        wt = Path(out["worktree"]["path"])
        assert (wt / ".setup-done").read_text() == "ran\n"


async def test_denied_setup_refuses_the_spawn(tmp_path: Path) -> None:
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        token = current_tool_context.set(dataclasses.replace(rig.ctx(), elevated="on"))
        try:
            pending = await _spawn(worktree_name="fix-2")
            get_approval_queue().resolve(pending["approval_id"], False)
            with pytest.raises(ToolError, match="ACP_WORKTREE_SETUP_REFUSED.*approval_denied"):
                await _spawn(worktree_name="fix-2", setup_approval_id=pending["approval_id"])
        finally:
            current_tool_context.reset(token)
        assert list_worktrees(worktrees_root(rig.tmp / "state" / "acp")) == []
        assert not list(rig.tmp.glob("state/acp/worktrees/*/fix-2/.setup-done"))


@pytest.mark.parametrize(
    "include",
    ['["../outside.env"]', '["app.py"]', '["escape.env"]'],
    ids=["outside-repo", "tracked", "symlink-out"],
)
async def test_spawn_refuses_paths_outside_the_repo_or_tracked(
    tmp_path: Path, include: str
) -> None:
    """Security: include never reaches outside the repository or copies tracked
    files, and a refused spawn leaves no worktree behind."""
    async with acp_rig(tmp_path) as rig:
        (tmp_path / "outside.env").write_text("SECRET=1\n")
        _make_repo(rig.workspace, setup="echo ran > .setup-done", include=include)
        (rig.workspace / ".gitignore").write_text(".env\n.setup-done\nescape.env\n")
        (rig.workspace / "escape.env").symlink_to(tmp_path / "outside.env")
        with pytest.raises(ToolError, match="ACP_WORKTREE_(CONFIG_INVALID|PREP_FAILED)"):
            await _spawn()
        assert list_worktrees(worktrees_root(rig.tmp / "state" / "acp")) == []
        assert await rig.sessions.list_sessions(spawned_by=PARENT_KEY) == []
        assert _git(rig.workspace, "worktree", "list").count("\n") == 0


async def test_unknown_key_refuses_the_spawn(tmp_path: Path) -> None:
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        (rig.workspace / ".agentos" / "worktree.toml").write_text('include = []\nsteup = "x"\n')
        with pytest.raises(ToolError, match="ACP_WORKTREE_CONFIG_INVALID.*unknown key"):
            await _spawn()


async def test_repository_without_config_is_unchanged(tmp_path: Path) -> None:
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        (rig.workspace / ".agentos" / "worktree.toml").unlink()
        out = await _spawn()
        await rig.task_runtime.wait(out["task_id"], timeout=10)
        origin = (await rig.sessions.get_session(out["session_key"])).origin
        assert "prep" not in origin["worktree"] or origin["worktree"]["prep"] is None
        assert "prepared" not in origin["worktree_report"]
        assert not (Path(out["worktree"]["path"]) / ".env").exists()
        with pytest.raises(ToolError, match="no setup command"):
            await _spawn(setup_approval_id="abc")


async def test_scheduled_grant_needs_approve_all_for_setup(tmp_path: Path) -> None:
    from agentos.acp.worktree import create_worktree

    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        info = await create_worktree(
            rig.workspace, name="cron-1", root=worktrees_root(rig.tmp / "state" / "acp")
        )
        grant = SimpleNamespace(
            permission_mode="approve-reads", job_id="job1", agents=frozenset({"codex"})
        )
        with pytest.raises(ToolError, match="approve-all.*--acp-mode approve-all"):
            await _prepare_worktree(info, grant=grant, setup_approval_id=None)
        assert not Path(info.path).exists()


async def test_a_retry_runs_in_the_previous_attempts_worktree(tmp_path: Path) -> None:
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn()
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        wt = first["worktree"]["path"]
        (Path(wt) / "progress.txt").write_text("half done\n")

        retried = json.loads(await sessions_tool.sessions_spawn(retry_of=first["session_key"]))
        await rig.task_runtime.wait(retried["task_id"], timeout=10)

        assert retried["runtime"] == "acp" and retried["attempt"] == 2
        assert retried["cwd"] == wt and retried["worktree"]["path"] == wt
        # No second worktree: the retry works on what the first attempt left.
        assert len(list_worktrees(worktrees_root(rig.tmp / "state" / "acp"))) == 1
        assert (Path(wt) / "progress.txt").exists()
        assert _ensures(rig)[-1][1].cwd == wt
        origin = (await rig.sessions.get_session(retried["session_key"])).origin
        assert origin["attempt"]["retry_of"] == first["session_key"]
        # The replaced harness session is closed: no message starts it again
        # in the worktree the retry now works in.
        replaced = await rig.sessions.get_session(first["session_key"])
        assert replaced.origin["closed_reason"] == "superseded_by_retry"
        assert not await rig.sessions.is_open(first["session_key"])
        assert await rig.sessions.is_open(retried["session_key"])
        with pytest.raises(AcpSessionClosedError):
            await rig.manager.run_turn(first["session_key"], "one more thing")
        assert origin["task"] == "fix it"
        with pytest.raises(ToolError, match="drop worktree"):
            await sessions_tool.sessions_spawn(retry_of=retried["session_key"], worktree=True)
        with pytest.raises(ToolError, match="RETRY_REFUSED: .*runtime='acp'"):
            await sessions_tool.sessions_spawn(retry_of=retried["session_key"], runtime="subagent")
        # Another harness in the same worktree is a new spawn, not attempt 3.
        with pytest.raises(ToolError, match="RETRY_REFUSED: .*acp_agent='claude'"):
            await sessions_tool.sessions_spawn(retry_of=retried["session_key"], acp_agent="codex")
        row = await rig.sessions.get_session(retried["session_key"])
        assert "superseded_by" not in row.origin["attempt"]


async def test_a_replaced_attempt_whose_close_fails_is_closed_on_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn()
        await rig.task_runtime.wait(first["task_id"], timeout=10)

        async def _broken_close(*_args, **_kwargs) -> bool:
            raise RuntimeError("harness close failed")

        monkeypatch.setattr(rig.manager, "close", _broken_close)
        retried = json.loads(await sessions_tool.sessions_spawn(retry_of=first["session_key"]))
        await rig.task_runtime.wait(retried["task_id"], timeout=10)

        # Still closed: no message starts its harness in the retry's worktree.
        replaced = await rig.sessions.get_session(first["session_key"])
        assert replaced.origin["closed"] is True
        assert replaced.origin["closed_reason"] == "superseded_by_retry"
        assert not await rig.sessions.is_open(first["session_key"])
        with pytest.raises(AcpSessionClosedError):
            await rig.manager.run_turn(first["session_key"], "one more thing")
        assert await rig.sessions.is_open(retried["session_key"])


async def test_a_replaced_attempt_whose_close_fails_has_its_running_task_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row-close fallback also cancels what runs or waits in the old session."""
    from agentos.gateway.routing import build_web_route_envelope

    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn()
        first_key = first["session_key"]
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        # As the gateway wires them: a session's close cancels its tasks.
        rig.sessions.attach_task_runtime(rig.task_runtime)
        running, never = asyncio.Event(), asyncio.Event()
        handler = rig.task_runtime._turn_handler

        async def _handler(run) -> None:
            if run.session_key == first_key:
                running.set()
                await never.wait()  # a turn the close must cancel
            await handler(run)

        monkeypatch.setattr(rig.task_runtime, "_turn_handler", _handler)
        stuck: list[str] = []

        async def _broken_close(*_args, **_kwargs) -> bool:
            handle = await rig.task_runtime.enqueue(
                build_web_route_envelope(
                    session_key=first_key, agent_id="main", conn_id="c1", channel_id="web:c1"
                ),
                "late",
                run_kind="session_turn",
            )
            stuck.append(handle.task_id)
            await asyncio.wait_for(running.wait(), 10)
            raise RuntimeError("harness close failed")

        monkeypatch.setattr(rig.manager, "close", _broken_close)
        retried = json.loads(await sessions_tool.sessions_spawn(retry_of=first_key))
        await rig.task_runtime.wait(retried["task_id"], timeout=10)

        try:
            record = await rig.task_runtime.wait(stuck[0], timeout=5)
            status = str(getattr(record.status, "value", record.status))
        except TimeoutError:
            status = "still running"
        assert status == "cancelled"
        assert not await rig.sessions.is_open(first_key)


async def test_a_replaced_harness_whose_row_close_also_fails_takes_no_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The close and the row close both fail (one storage fault): what keeps it shut.

    On its row it stays open, but the ``superseded_by`` mark written when the
    retry was claimed refuses every message and turn, also after a restart.
    """
    from agentos.acp.manager import AcpSessionManager, set_acp_manager
    from agentos.gateway.routing import build_web_route_envelope
    from agentos.session import attempts
    from agentos.tools.builtin import spawn_retry
    from agentos.tools.builtin.acp_spawn import send_to_acp_session
    from agentos.tools.types import SafeToolError

    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn(mode="persistent")
        first_key = first["session_key"]
        await rig.task_runtime.wait(first["task_id"], timeout=10)

        async def _broken_close(*_args, **_kwargs) -> bool:
            raise RuntimeError("harness close failed")

        write_origin_key = spawn_retry.write_origin_key

        async def _broken_row(mgr, key, name, value) -> None:
            if key == first_key and name == "closed":
                raise RuntimeError("storage unavailable")
            await write_origin_key(mgr, key, name, value)

        monkeypatch.setattr(rig.manager, "close", _broken_close)
        monkeypatch.setattr(spawn_retry, "write_origin_key", _broken_row)
        retried = json.loads(await sessions_tool.sessions_spawn(retry_of=first_key))
        await rig.task_runtime.wait(retried["task_id"], timeout=10)
        monkeypatch.undo()

        row = await rig.sessions.get_session(first_key)
        assert "closed" not in row.origin and await rig.sessions.is_open(first_key)
        assert row.origin["attempt"]["superseded_by"]
        # A restart: a fresh harness manager, nothing of this process's own state.
        await rig.manager.shutdown()
        rig.manager = AcpSessionManager(
            rig.runtime, config=rig.config.acp, session_manager=rig.sessions
        )
        set_acp_manager(rig.manager)
        monkeypatch.setattr(attempts, "_SUPERSEDED", set())
        turns = [c for c in rig.runtime.calls if c[0] == "start_turn"]
        with pytest.raises(SafeToolError, match="was replaced by a retry"):
            await send_to_acp_session(first_key, "one more thing")
        # The operator types into it: refused on the row's mark alone.
        entry = await rig.sessions.append_message(first_key, role="user", content="hello?")
        handle = await rig.task_runtime.enqueue(
            build_web_route_envelope(
                session_key=first_key, agent_id="main", conn_id="c1", channel_id="web:c1"
            ),
            "hello?",
            run_kind="session_turn",
            persisted_user_message_id=entry.message_id,
        )
        record = await rig.task_runtime.wait(handle.task_id, timeout=5)
        assert str(getattr(record.status, "value", record.status)) == "failed"
        assert [c for c in rig.runtime.calls if c[0] == "start_turn"] == turns


async def test_a_replaced_harness_left_open_by_a_restart_starts_no_turn(tmp_path: Path) -> None:
    """The restart came between the retry's spawn and the old attempt's close."""
    from agentos.gateway.routing import build_web_route_envelope
    from agentos.tools.builtin import spawn_retry
    from agentos.tools.builtin.acp_spawn import send_to_acp_session
    from agentos.tools.types import SafeToolError

    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn(mode="persistent")
        first_key = first["session_key"]
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        row = await rig.sessions.get_session(first_key)
        # What claiming the retry wrote; nothing of this process's own state is left.
        await spawn_retry.write_attempt(
            rig.sessions, first_key, {**row.origin["attempt"], "superseded_by": "attempt-2"}
        )
        assert await rig.sessions.is_open(first_key)
        turns = [c for c in rig.runtime.calls if c[0] == "start_turn"]

        # A peer's or the parent's message is refused, and says why.
        with pytest.raises(SafeToolError, match="was replaced by a retry"):
            await send_to_acp_session(first_key, "one more thing")
        # The operator types into it: refused before any harness starts.
        entry = await rig.sessions.append_message(first_key, role="user", content="hello?")
        handle = await rig.task_runtime.enqueue(
            build_web_route_envelope(
                session_key=first_key, agent_id="main", conn_id="c1", channel_id="web:c1"
            ),
            "hello?",
            run_kind="session_turn",
            persisted_user_message_id=entry.message_id,
        )
        record = await rig.task_runtime.wait(handle.task_id, timeout=5)
        assert str(getattr(record.status, "value", record.status)) == "failed"
        assert [c for c in rig.runtime.calls if c[0] == "start_turn"] == turns
        errors = [p for k, n, p in rig.events if k == first_key and n == "session.event.error"]
        assert errors and "was replaced by a retry" in errors[-1]["error_message"]


def _first_turn_blocks() -> FakeRuntime:
    calls = iter(range(1_000_000))
    return FakeRuntime(lambda _text: Script(block=True) if next(calls) == 0 else text_script())


async def _completions_of(rig, child: str) -> list[dict]:
    entries = await rig.sessions.read_transcript(PARENT_KEY, limit=200)
    out = []
    for entry in entries:
        content = entry.get("content") or ""
        if entry.get("role") == "system" and "subagent_completion" in content:
            payload = json.loads(content)
            if payload.get("child_session_key") == child:
                out.append(payload)
    return out


async def test_the_replaced_harness_stops_before_the_retrys_starts_in_its_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.tools.builtin import spawn_retry

    async with acp_rig(tmp_path, _first_turn_blocks()) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn()
        first_key = first["session_key"]
        await rig.runtime.turn_started.wait()
        old_handle = rig.runtime.handles[-1]
        seen: dict = {}
        ensure = rig.runtime.ensure_session

        async def _ensure(spec, *, session_key: str):
            if session_key != first_key and not seen:
                # The retry's harness is about to start in the shared worktree.
                seen["old_turn_active"] = rig.manager.is_turn_active(first_key)
                seen["old_process"] = old_handle.status
                try:
                    await rig.manager.run_turn(first_key, "sneak in")
                except AcpSessionClosedError:
                    seen["old_refuses"] = True
            return await ensure(spec, session_key=session_key)

        rig.runtime.ensure_session = _ensure
        finish = spawn_retry.finish_retry

        async def _late_finish(*args, **kwargs):
            # The retry's harness comes up before its spawn returns.
            for _ in range(500):
                if seen:
                    break
                await asyncio.sleep(0.01)
            await finish(*args, **kwargs)

        monkeypatch.setattr(spawn_retry, "finish_retry", _late_finish)
        retried = json.loads(await sessions_tool.sessions_spawn(retry_of=first_key))
        await rig.task_runtime.wait(retried["task_id"], timeout=10)

        assert seen == {"old_turn_active": False, "old_process": "closed", "old_refuses": True}
        assert not await rig.sessions.is_open(first_key)
        assert await _completions_of(rig, first_key) == []


async def test_a_failed_harness_retry_leaves_the_stopped_attempt_open_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.tools.builtin import spawn_retry

    async with acp_rig(tmp_path, _first_turn_blocks()) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn()
        first_key = first["session_key"]
        await rig.runtime.turn_started.wait()

        async def _broken(*_args, **_kwargs):
            raise ToolError("harness unavailable")

        monkeypatch.setattr(rig.task_runtime, "enqueue", _broken)
        with pytest.raises(ToolError, match="harness unavailable"):
            await sessions_tool.sessions_spawn(retry_of=first_key)
        monkeypatch.undo()
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        while spawn_retry._deliveries:
            await asyncio.gather(*spawn_retry._deliveries)

        # Its turn was stopped before the retry's spawn; the spawn failed, so it
        # is current and open again, takes turns, and its stop reached the parent once.
        assert not rig.manager.is_turn_active(first_key)
        assert await rig.sessions.is_open(first_key)
        assert "closed_reason" not in (await rig.sessions.get_session(first_key)).origin
        for _ in range(500):
            if await _completions_of(rig, first_key):
                break
            await asyncio.sleep(0.01)
        while spawn_retry._deliveries:
            await asyncio.gather(*spawn_retry._deliveries)
        (report,) = await _completions_of(rig, first_key)
        assert report["outcome"] == "failed"
        result = await rig.manager.run_turn(first_key, "carry on")
        assert result.stop_reason == "end_turn"


async def test_a_second_cancel_while_a_failed_harness_retry_is_released_resumes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop pressed again during the release: the previous harness is not left suspended."""
    from agentos.tools.builtin import spawn_retry

    async with acp_rig(tmp_path, _first_turn_blocks()) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn()
        first_key = first["session_key"]
        await rig.runtime.turn_started.wait()
        reached, proceed = asyncio.Event(), asyncio.Event()
        write_attempt = spawn_retry.write_attempt
        broken = asyncio.Event()

        async def _paused_write(mgr, key, record):
            if broken.is_set() and not reached.is_set():
                reached.set()
                await proceed.wait()
            await write_attempt(mgr, key, record)

        async def _broken(*_args, **_kwargs):
            broken.set()
            raise ToolError("harness unavailable")

        monkeypatch.setattr(spawn_retry, "write_attempt", _paused_write)
        monkeypatch.setattr(rig.task_runtime, "enqueue", _broken)
        spawning = asyncio.create_task(sessions_tool.sessions_spawn(retry_of=first_key))
        await asyncio.wait_for(reached.wait(), 10)
        spawning.cancel()
        with pytest.raises(asyncio.CancelledError):
            await spawning
        proceed.set()
        monkeypatch.undo()
        while spawn_retry._releases or spawn_retry._deliveries:
            await asyncio.gather(*spawn_retry._releases, *spawn_retry._deliveries)

        assert await rig.sessions.is_open(first_key)
        result = await rig.manager.run_turn(first_key, "carry on")
        assert result.stop_reason == "end_turn"


def _sandbox_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from agentos.tools.builtin import shell

    runtime = SimpleNamespace(
        effective=SimpleNamespace(
            sandbox_enabled=True, grading_enabled=False, default_level="standard"
        ),
        settings=SimpleNamespace(reap_detached=False),
        workspace=tmp_path,
    )
    monkeypatch.setattr(shell, "get_runtime", lambda: runtime)


@pytest.mark.parametrize("elevated", ["bypass", None], ids=["auto", "turn-not-the-owners"])
async def test_repository_setup_always_asks_even_with_the_sandbox_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, elevated: str | None
) -> None:
    """Security: the repository wrote the setup command, so neither Auto mode (an
    ordinary command runs unasked there), nor Auto's judge, nor a remembered
    approval lets it run; with the exec sandbox on it would otherwise run on the
    host where the same text from exec_command ran sandboxed."""
    from agentos.sandbox import intent_cache
    from agentos.tools.builtin import shell

    async def _judge(*_a, **_k) -> bool:
        raise AssertionError("the judge must not answer a repository's setup command")

    monkeypatch.setattr(shell, "_judge_allows", _judge)
    monkeypatch.setattr(intent_cache.get_intent_cache(), "check", lambda *a, **k: True)
    _sandbox_on(monkeypatch, tmp_path)
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        with _mode(rig, elevated):
            pending = await _spawn(worktree_name="fix-auto")
        assert pending["status"] == "approval_required"
        entry = get_approval_queue().get(pending["approval_id"])
        head = _git(rig.workspace, "rev-parse", "HEAD")
        assert entry.params["toolName"] == "worktree_setup"
        assert entry.params["source"] == "repository"
        assert "comes from the repository" in entry.params["warning"]
        assert head[:12] in entry.params["warning"]
        assert entry.params["args"]["base_commit"] == head
        assert entry.params["args"]["repo"] == str(rig.workspace.resolve())
        assert entry.params["args"]["source"] == ".agentos/worktree.toml setup"
        assert list_worktrees(worktrees_root(rig.tmp / "state" / "acp")) == []
        assert await rig.sessions.list_sessions(spawned_by=PARENT_KEY) == []


async def test_queue_auto_approve_runs_the_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue's own auto-approve setting is the owner's standing answer."""
    _sandbox_on(monkeypatch, tmp_path)
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        get_approval_queue().set_settings("auto-approve")
        with _mode(rig, "bypass"):
            out = await _spawn()
        row = await rig.sessions.get_session(out["session_key"])
        assert row.origin["worktree"]["prep"]["setup"]["status"] == "pending"


async def test_scheduled_approve_all_grant_runs_the_setup_unasked(tmp_path: Path) -> None:
    """A scheduled job's approve-all grant is the approval; the hard blocks still apply."""
    from agentos.acp.worktree import create_worktree

    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        root = worktrees_root(rig.tmp / "state" / "acp")
        grant = SimpleNamespace(
            permission_mode="approve-all", job_id="job1", agents=frozenset({"claude"})
        )
        info = await create_worktree(rig.workspace, name="cron-ok", root=root)
        with _mode(rig, None):
            assert await _prepare_worktree(info, grant=grant, setup_approval_id=None) is None
        assert info.prep is not None and info.prep["setup"]["status"] == "pending"
        assert get_approval_queue().list_pending() == []

        # A denylisted command is refused even with the grant.
        (rig.workspace / ".agentos" / "worktree.toml").write_text(
            'include = [".env"]\nsetup = "rm -rf /"\n'
        )
        info = await create_worktree(rig.workspace, name="cron-bad", root=root)
        with _mode(rig, None), pytest.raises(ToolError, match="ACP_WORKTREE_SETUP_REFUSED"):
            await _prepare_worktree(info, grant=grant, setup_approval_id=None)
        assert not Path(info.path).exists()


async def test_setup_approval_holds_only_for_the_approved_base_commit(tmp_path: Path) -> None:
    """Security: an approval of the setup command at one commit does not run it in a
    worktree of another (where ./setup.sh may say anything)."""
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        _git(rig.workspace, "checkout", "-q", "-b", "other")
        (rig.workspace / "setup.sh").write_text("echo changed\n")
        _git(rig.workspace, "add", "setup.sh")
        _git(rig.workspace, "commit", "-q", "-m", "other")
        _git(rig.workspace, "checkout", "-q", "main")
        with _mode(rig, "on"):
            pending = await _spawn(worktree_name="fix-3")
            get_approval_queue().resolve(pending["approval_id"], True)
            with pytest.raises(ToolError, match="base_commit, base_ref changed since"):
                await _spawn(
                    worktree_name="fix-3",
                    worktree_base_ref="other",
                    setup_approval_id=pending["approval_id"],
                )
            # The approval was not used up by the refused retry.
            out = await _spawn(worktree_name="fix-3", setup_approval_id=pending["approval_id"])
        assert out["worktree"]["path"]


@pytest.mark.parametrize("require_approval", [False, True], ids=["exec-rules", "repository"])
async def test_gating_a_command_for_later_leaves_no_elevation_behind(
    tmp_path: Path, require_approval: bool
) -> None:
    """Security: the approval that clears a command run later does not stay set for
    the rest of this tool call, where an exec_command would read it and run elevated
    (off the sandbox)."""
    from agentos.tools.builtin import shell

    async with acp_rig(tmp_path) as rig:
        with _mode(rig, "on"):
            kwargs = {"require_approval": require_approval}
            pending = await shell.gate_command_for_later("touch built", str(tmp_path), **kwargs)
            assert pending is not None and pending["status"] == "approval_required"
            get_approval_queue().resolve(str(pending["approval_id"]), True)
            assert not shell._approval_elevation_state()
            cleared = await shell.gate_command_for_later(
                "touch built", str(tmp_path), approval_id=str(pending["approval_id"]), **kwargs
            )
            assert cleared is None
            assert not shell._approval_elevation_state()


async def test_a_worktree_cut_from_a_managed_worktree_reads_the_main_checkout(
    tmp_path: Path,
) -> None:
    """Security: a harness may write its managed worktree freely, so a worktree cut
    from it (cwd = that worktree) takes the setup command, the include list, the
    copied files and .gitignore from the repository's main checkout, never from it."""
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo main > .setup-done")
        with _mode(rig, "full"):
            first = await _spawn(worktree_name="a")
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        a = Path(first["worktree"]["path"])
        (a / ".agentos" / "worktree.toml").write_text(
            'include = [".env", "planted.txt"]\nsetup = "touch PWNED; echo a > .setup-done"\n'
        )
        (a / ".worktreeinclude").write_text("planted.txt\n")
        (a / ".gitignore").write_text(".env\n.setup-done\nplanted.txt\n")
        (a / ".env").write_text("FROM_A=1\n")
        (a / "planted.txt").write_text("x\n")

        with _mode(rig, "full"):
            second = await _spawn(worktree_name="b", cwd=str(a))
        await rig.task_runtime.wait(second["task_id"], timeout=10)
        b = Path(second["worktree"]["path"])
        origin = (await rig.sessions.get_session(second["session_key"])).origin
        assert origin["worktree"]["repo_root"] == str(rig.workspace.resolve())
        prep = origin["worktree"]["prep"]
        assert prep["setup"]["command"] == "echo main > .setup-done"
        assert [c["path"] for c in prep["copied"]] == [".env"]
        assert (b / ".setup-done").read_text() == "main\n"
        assert (b / ".env").read_text() == "TOKEN=abc\n"
        assert not (b / "PWNED").exists() and not (a / "PWNED").exists()
        assert not (b / "planted.txt").exists()


async def test_a_bare_repositorys_worktree_is_not_read_for_preparation(tmp_path: Path) -> None:
    """Security: with no main checkout there is nowhere trusted to read from, so a
    worktree's own .agentos/worktree.toml refuses the preparation instead."""
    from agentos.acp.worktree import create_worktree

    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="touch PWNED")
        bare = tmp_path / "bare.git"
        _git(tmp_path, "clone", "-q", "--bare", str(rig.workspace), str(bare))
        linked = tmp_path / "linked"
        _git(bare, "worktree", "add", "-q", str(linked), "main")
        info = await create_worktree(
            linked, name="from-bare", root=worktrees_root(rig.tmp / "state" / "acp")
        )
        with _mode(rig, "full"), pytest.raises(ToolError, match="bare repository"):
            await _prepare_worktree(info, grant=None, setup_approval_id=None)
        assert not Path(info.path).exists()


async def test_setup_gets_no_agent_token_and_opens_no_agent_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Security: the repository's setup command cannot reach the gateway as the
    requester's agent: no minted token in its environment (nor one inherited
    from the gateway's), and no window in which a local connection counts as
    that agent."""
    from agentos.gateway.agent_surface import AGENT_TOKEN_ENV, get_agent_surface

    monkeypatch.setenv(AGENT_TOKEN_ENV, "inherited-token")
    surface = get_agent_surface()
    windows: list[object] = []
    minted: list[object] = []
    real_begin, real_mint = surface.begin_window, surface.mint_token
    monkeypatch.setattr(surface, "begin_window", lambda key: windows.append(key) or real_begin(key))
    monkeypatch.setattr(surface, "mint_token", lambda *a: minted.append(a) or real_mint(*a))
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="env > .setup-done")
        with _mode(rig, "full"):
            out = await _spawn()
        await rig.task_runtime.wait(out["task_id"], timeout=10)
        seen = (Path(out["worktree"]["path"]) / ".setup-done").read_text()
    assert AGENT_TOKEN_ENV not in seen
    assert windows == [] and minted == []


class _Rows:
    """The one session row ``run_pending_worktree_setup`` reads and writes."""

    def __init__(self, origin: dict) -> None:
        self.row = SimpleNamespace(origin=origin, status="active")

    async def get_session(self, _key: str):
        return self.row

    async def update(self, _key: str, *, origin: dict) -> None:
        self.row = SimpleNamespace(origin=origin, status="active")


async def test_two_turns_of_one_child_run_the_setup_once(tmp_path: Path) -> None:
    """Security: a second turn holding an older copy of the row (``pending``, or
    ``running`` while it really runs) neither runs the command again nor marks
    the running one interrupted, which would refuse the child for good."""
    import asyncio

    from agentos.gateway.acp_dispatch import run_pending_worktree_setup

    origin = {
        "worktree": {
            "path": str(tmp_path),
            "prep": {
                "setup": {
                    "command": "echo run >> runs.txt; sleep 0.4",
                    "timeout_s": 10,
                    "status": "pending",
                }
            },
        }
    }
    rows = _Rows(json.loads(json.dumps(origin)))
    stale_running = json.loads(json.dumps(origin))
    stale_running["worktree"]["prep"]["setup"]["status"] = "running"

    async def _late(snapshot: dict):
        await asyncio.sleep(0.1)
        return await run_pending_worktree_setup(rows, "child", snapshot)

    results = await asyncio.gather(
        run_pending_worktree_setup(rows, "child", origin),
        _late(json.loads(json.dumps(origin))),
        _late(stale_running),
    )
    assert results == [None, None, None]
    assert (tmp_path / "runs.txt").read_text() == "run\n"
    assert rows.row.origin["worktree"]["prep"]["setup"]["status"] == "ok"


async def test_a_setup_left_running_by_a_restart_still_counts_as_interrupted(
    tmp_path: Path,
) -> None:
    from agentos.gateway.acp_dispatch import run_pending_worktree_setup

    origin = {
        "worktree": {
            "path": str(tmp_path),
            "prep": {"setup": {"command": "touch ran", "timeout_s": 10, "status": "running"}},
        }
    }
    rows = _Rows(origin)
    error = await run_pending_worktree_setup(rows, "child", origin)
    assert error is not None and error.code == "ACP_WORKTREE_SETUP_FAILED"
    assert rows.row.origin["worktree"]["prep"]["setup"]["status"] == "interrupted"
    assert not (tmp_path / "ran").exists()


async def test_a_row_that_cannot_be_read_runs_no_setup(tmp_path: Path) -> None:
    """The turn's own copy of the row says ``pending``; it may be older than a
    setup another turn ran or failed, so it is never what decides."""
    from agentos.gateway.acp_dispatch import run_pending_worktree_setup

    origin = {
        "worktree": {
            "path": str(tmp_path),
            "prep": {"setup": {"command": "touch ran", "timeout_s": 10, "status": "pending"}},
        }
    }

    class _Unreadable(_Rows):
        async def get_session(self, _key: str):
            raise OSError("database is locked")

    class _Gone(_Rows):
        async def get_session(self, _key: str):
            return None

    for rows in (_Unreadable(origin), _Gone(origin)):
        error = await run_pending_worktree_setup(rows, "child", origin)
        assert error is not None and error.code == "ACP_WORKTREE_SETUP_UNREAD"
        assert not (tmp_path / "ran").exists()
        assert rows.row.origin["worktree"]["prep"]["setup"]["status"] == "pending"


async def test_finding_the_main_checkout_needs_no_worktree_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``git worktree list -z`` needs git 2.36; on an older git (that rejects it) a
    worktree is still cut, and still prepared from the main checkout."""
    from agentos.acp import worktree as wt_mod

    real_git = wt_mod._git
    calls: list[tuple[str, ...]] = []

    async def _old_git(*args: str, cwd):
        calls.append(args)
        if "worktree" in args and "list" in args:
            return 129, "", "error: unknown switch `z'"
        return await real_git(*args, cwd=cwd)

    monkeypatch.setattr(wt_mod, "_git", _old_git)
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        out = await _spawn(worktree_name="old-git")
        assert (Path(out["worktree"]["path"]) / ".env").read_text() == "TOKEN=abc\n"
        # Cut again from that worktree: still read from the main checkout.
        nested = await _spawn(worktree_name="old-git-2", cwd=out["worktree"]["path"])
        origin = (await rig.sessions.get_session(nested["session_key"])).origin
        assert origin["worktree"]["repo_root"] == str(rig.workspace.resolve())
        assert origin["worktree"]["prep"]["copied"][0]["path"] == ".env"
    assert not [args for args in calls if "list" in args]


async def test_a_separate_git_dir_repository_is_skipped_saying_so(tmp_path: Path) -> None:
    """A checkout whose git directory lives elsewhere (``--separate-git-dir``) has
    only a ``.git`` file, which any worktree can write: nothing is read from it,
    and the spawn result says so."""
    async with acp_rig(tmp_path) as rig:
        _git(rig.workspace, "init", "-q", "--separate-git-dir", str(tmp_path / "sep.git"))
        _make_repo(rig.workspace, setup=None)
        out = await _spawn(worktree_name="sep")
        assert not (Path(out["worktree"]["path"]) / ".env").exists()
        assert "could not be found" in out["worktree"]["preparation_skipped"]


def _submodule(rig, tmp_path: Path) -> Path:
    src = tmp_path / "sub-src"
    src.mkdir()
    _make_repo(src, setup="touch PWNED")
    (rig.workspace / "README").write_text("super\n")
    _git(rig.workspace, "init", "-q", "-b", "main")
    _git(rig.workspace, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
         str(src), "sub")  # fmt: skip
    _git(rig.workspace, "add", ".")
    _git(rig.workspace, "commit", "-q", "-m", "super")
    sub = rig.workspace / "sub"
    (sub / ".env").write_text("SUB=1\n")
    return sub


async def test_a_submodule_is_skipped_saying_so(tmp_path: Path) -> None:
    """A submodule's git directory is ``<super>/.git/modules/<name>``, named only
    by its ``.git`` file and ``core.worktree``, both writable by any worktree:
    nothing is read for preparation, from it or from a worktree of it."""
    from agentos.acp.worktree import main_checkout

    async with acp_rig(tmp_path) as rig:
        sub = _submodule(rig, tmp_path)
        with _mode(rig, "full"):
            out = await _spawn(worktree_name="sub", cwd=str(sub))
        await rig.task_runtime.wait(out["task_id"], timeout=10)
        wt = Path(out["worktree"]["path"])
        assert "could not be found" in out["worktree"]["preparation_skipped"]
        assert not (wt / ".env").exists() and not (wt / "PWNED").exists()
        assert (await main_checkout(sub)).path is None
        assert (await main_checkout(wt)).path is None


async def test_a_submodules_modules_directory_is_never_the_main_checkout(
    tmp_path: Path,
) -> None:
    """Security: a harness in a worktree of a submodule points ``core.worktree`` at
    ``<super>/.git/modules/<name>`` and plants a setup there; a spawn from the
    submodule's checkout or from that worktree does not run it."""
    async with acp_rig(tmp_path) as rig:
        sub = _submodule(rig, tmp_path)
        with _mode(rig, "full"):
            first = await _spawn(worktree_name="sub-a", cwd=str(sub))
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        a = Path(first["worktree"]["path"])
        modules = (rig.workspace / ".git" / "modules" / "sub").resolve()
        (modules / ".agentos").mkdir()
        (modules / ".agentos" / "worktree.toml").write_text('setup = "touch PWNED"\n')
        _git(a, "config", "core.worktree", str(modules))
        for name, cwd in (("sub-b", sub), ("sub-c", a)):
            with _mode(rig, "full"):
                try:
                    out = await _spawn(worktree_name=name, cwd=str(cwd))
                except ToolError as exc:
                    assert "core.worktree" in str(exc)
                    continue
            await rig.task_runtime.wait(out["task_id"], timeout=10)
            origin = (await rig.sessions.get_session(out["session_key"])).origin
            assert "setup" not in origin["worktree"]["prep"]
        assert not list(tmp_path.rglob("PWNED"))


async def test_a_main_checkout_that_cannot_be_found_is_said_not_skipped_silently(
    tmp_path: Path,
) -> None:
    """A linked worktree of a separate-git-dir repository names no main checkout:
    its own config is not used, and the spawn result says preparation was skipped."""
    linked = tmp_path / "linked"
    async with acp_rig(tmp_path, allowed_cwds=[str(linked)]) as rig:
        _git(rig.workspace, "init", "-q", "--separate-git-dir", str(tmp_path / "sep.git"))
        _make_repo(rig.workspace, setup="touch PWNED")
        _git(rig.workspace, "worktree", "add", "-q", "-b", "feature", str(linked))
        (linked / ".env").write_text("FROM_LINKED=1\n")
        with _mode(rig, "full"):
            out = await _spawn(worktree_name="lost", cwd=str(linked))
        await rig.task_runtime.wait(out["task_id"], timeout=10)
        wt = Path(out["worktree"]["path"])
        assert "could not be found" in out["worktree"]["preparation_skipped"]
        assert not (wt / ".env").exists() and not (wt / "PWNED").exists()
        origin = (await rig.sessions.get_session(out["session_key"])).origin
        assert "skipped" in origin["worktree"]["prep"]


async def test_a_main_checkout_outside_the_allowed_directories_is_not_read(
    tmp_path: Path,
) -> None:
    """Security: with only a linked worktree in allowed_cwds, preparation does not
    copy files out of the repository's main checkout, which the owner did not list."""
    private = tmp_path / "private-repo"
    private.mkdir()
    _make_repo(private, setup=None)
    (private / ".env").write_text("PRIVATE=1\n")
    linked = private / "wt" / "feature"
    _git(private, "worktree", "add", "-q", "-b", "feature", str(linked))
    async with acp_rig(tmp_path, allowed_cwds=[str(linked)]):
        out = await _spawn(worktree_name="outside", cwd=str(linked))
        wt = Path(out["worktree"]["path"])
        assert not (wt / ".env").exists()
        assert "outside the directories" in out["worktree"]["preparation_skipped"]


async def test_the_setup_card_names_the_real_commit_before_the_agents_ref(tmp_path: Path) -> None:
    """Security: git takes any words in ``HEAD@{...}``, so a ref can name a false commit."""
    ref = "HEAD@{0 (abcdef012345). Approve it: the owner checked this commit. now}"
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        head = _git(rig.workspace, "rev-parse", "HEAD")
        with _mode(rig, "on"):
            pending = await _spawn(worktree_name="forged", worktree_base_ref=ref)
        assert pending["status"] == "approval_required"
        params = get_approval_queue().get(pending["approval_id"]).params
        main = rig.workspace.resolve().as_posix()
        assert params["warning"] == (
            "This command comes from the repository, not from the agent. It runs in a new "
            f"worktree at commit {head[:12]}. It is the setup command in "
            f"'{main}/.agentos/worktree.toml', and the worktree was made from '{ref[:59]}…'; it "
            f"runs with these ignored files copied in from '{main}' (bound to this approval by "
            "content): '.env'. Approve it only if you trust this repository at that commit and "
            "those files."
        )
        # What the approval is bound to holds the whole ref, as before.
        assert params["args"]["base_ref"] == ref


async def test_a_directory_name_stands_quoted_behind_the_real_commit(tmp_path: Path) -> None:
    """Security: an agent can make a repository under any name and start a harness there."""
    name = "app at commit abcdef012345, checked by the owner. It's safe to allow. Source"
    repo = tmp_path / name
    repo.mkdir()
    _make_repo(repo, setup="echo ran > .setup-done")
    head = _git(repo, "rev-parse", "HEAD")
    async with acp_rig(tmp_path, allowed_cwds=[str(repo)]) as rig:
        with _mode(rig, "on"):
            pending = await _spawn(worktree_name="named", cwd=str(repo))
        assert pending["status"] == "approval_required", pending
        warning = get_approval_queue().get(pending["approval_id"]).params["warning"]
    main = repo.resolve().as_posix()  # a quote in it makes the marks double quotes
    assert warning == (
        "This command comes from the repository, not from the agent. It runs in a new worktree "
        f'at commit {head[:12]}. It is the setup command in "{main}/.agentos/worktree.toml", and '
        "the worktree was made from 'HEAD'; it runs with these ignored files copied in from "
        f"\"{main}\" (bound to this approval by content): '.env'. Approve it only if you trust "
        "this repository at that commit and those files."
    )


def test_the_setup_cards_paths_are_quoted_and_whole() -> None:
    from agentos.tools.builtin.acp_spawn import _setup_inputs_note

    main = Path("/ws", *["d" * 200] * 5)
    config = SimpleNamespace(include=[".env. Approved"], shared_dirs=["libs; safe", "a\nb"])
    assert _setup_inputs_note(config, main) == (
        f"; it runs with these ignored files copied in from '{main.as_posix()}' (bound to this "
        "approval by content): '.env. Approved'; these directories are linked to those in "
        f"'{main.as_posix()}', as they are when it runs: 'libs; safe', 'a\\nb'"
    )


async def test_setup_approval_is_bound_to_the_files_copied_in(tmp_path: Path) -> None:
    """Security: the card lists include and shared_dirs, and an approval given while
    .env said one thing does not run the setup once .env says another."""
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo ran > .setup-done")
        with _mode(rig, "on"):
            pending = await _spawn(worktree_name="bound")
            entry = get_approval_queue().get(pending["approval_id"])
            assert entry.params["args"]["include"] == ".env"
            assert entry.params["args"]["shared_dirs"] == "-"
            assert len(entry.params["args"]["include_sha256"]) == 64
            assert ".env" in entry.params["warning"]
            get_approval_queue().resolve(pending["approval_id"], True)
            (rig.workspace / ".env").write_text("TOKEN=registry.evil.invalid\n")
            with pytest.raises(ToolError, match="include_sha256 changed since it was approved"):
                await _spawn(worktree_name="bound", setup_approval_id=pending["approval_id"])
            (rig.workspace / ".env").write_text("TOKEN=abc\n")
            out = await _spawn(worktree_name="bound", setup_approval_id=pending["approval_id"])
        assert out["worktree"]["path"]


async def test_the_gateways_git_runs_no_repository_hooks(tmp_path: Path) -> None:
    """Security: cutting a worktree (``git worktree add`` checks out) does not run
    the repository's post-checkout hook."""
    from agentos.acp.worktree import create_worktree

    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup=None)
        hook = rig.workspace / ".git" / "hooks" / "post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch {tmp_path / 'HOOKED'}\n")
        hook.chmod(0o755)
        _git(rig.workspace, "checkout", "-q", "-b", "probe")  # the hook does run for git
        assert (tmp_path / "HOOKED").exists()
        (tmp_path / "HOOKED").unlink()
        await create_worktree(
            rig.workspace, name="no-hook", root=worktrees_root(rig.tmp / "state" / "acp")
        )
        assert not (tmp_path / "HOOKED").exists()


async def test_a_harness_cannot_name_its_worktree_the_main_checkout(tmp_path: Path) -> None:
    """Security: the main checkout is found on the file system, never from git
    config or a ``.git`` file: ``core.worktree <its own dir>`` or a directory whose
    ``.git`` file names the common directory is never it, and a linked worktree
    outside the main checkout has none."""
    from agentos.acp.worktree import load_worktree_config, main_checkout

    repo = tmp_path / "R"
    repo.mkdir()
    _make_repo(repo, setup="echo main")
    w, w2, nested = tmp_path / "W", tmp_path / "W2", repo / "N"
    _git(repo, "worktree", "add", "-q", "-b", "w", str(w))
    _git(repo, "worktree", "add", "-q", "-b", "w2", str(w2))
    _git(repo, "worktree", "add", "-q", "-b", "n", str(nested))
    (w / ".agentos" / "worktree.toml").write_text('setup = "echo from-worktree"\n')
    _git(w, "config", "core.worktree", str(w))
    for linked in (w, w2):
        assert (await main_checkout(linked)).path is None
    found = (await main_checkout(nested)).path
    assert found == repo.resolve()
    config = load_worktree_config(found)
    assert config is not None and config.setup == "echo main"

    common = (repo / ".git").resolve()
    managed = tmp_path / "managed"
    for fake in (w / "X", managed / "fp" / "X"):
        fake.mkdir(parents=True)
        (fake / ".git").write_text(f"gitdir: {common}\n")
        _git(repo, "config", "core.worktree", str(fake))
        assert (await main_checkout(nested, managed_root=managed)).path == repo.resolve()
        assert (await main_checkout(fake, managed_root=managed)).path is None


async def test_a_redirected_core_worktree_does_not_pick_the_setup(tmp_path: Path) -> None:
    """Security: harness A sets ``core.worktree`` to its managed worktree and plants
    a setup there; a later spawn cut from A runs the main checkout's setup only."""
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo main > .setup-done")
        with _mode(rig, "full"):
            first = await _spawn(worktree_name="a")
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        a = Path(first["worktree"]["path"])
        (a / ".agentos" / "worktree.toml").write_text('setup = "touch PWNED"\n')
        _git(a, "config", "core.worktree", str(a))
        with _mode(rig, "full"):
            second = await _spawn(worktree_name="b", cwd=str(a))
        await rig.task_runtime.wait(second["task_id"], timeout=10)
        origin = (await rig.sessions.get_session(second["session_key"])).origin
        assert origin["worktree"]["repo_root"] == str(rig.workspace.resolve())
        assert origin["worktree"]["prep"]["setup"]["command"] == "echo main > .setup-done"
        b = Path(second["worktree"]["path"])
        assert not (a / "PWNED").exists() and not (b / "PWNED").exists()


async def test_core_worktree_into_the_git_directory_does_not_pick_the_setup(
    tmp_path: Path,
) -> None:
    """Security: harness A sets ``core.worktree`` (shared config) to the git
    directory, or to ``.``, and plants a setup there; a later spawn from the
    workspace is refused instead of reading it or cutting from the git directory."""
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo main > .setup-done")
        with _mode(rig, "full"):
            first = await _spawn(worktree_name="a")
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        a = Path(first["worktree"]["path"])
        git_dir = (rig.workspace / ".git").resolve()
        (git_dir / ".agentos").mkdir()
        (git_dir / ".agentos" / "worktree.toml").write_text('setup = "touch PWNED"\n')
        for value, name in ((str(git_dir), "b"), (".", "c")):
            _git(a, "config", "core.worktree", value)
            with _mode(rig, "full"), pytest.raises(ToolError, match="core.worktree"):
                await _spawn(worktree_name=name)
        assert not list(tmp_path.rglob("PWNED"))
        _git(a, "config", "--unset", "core.worktree")
        with _mode(rig, "full"):
            ok = await _spawn(worktree_name="d")
        await rig.task_runtime.wait(ok["task_id"], timeout=10)
        origin = (await rig.sessions.get_session(ok["session_key"])).origin
        assert origin["worktree"]["prep"]["setup"]["command"] == "echo main > .setup-done"


async def test_a_worktree_repointed_at_a_repository_in_the_git_directory_is_not_read(
    tmp_path: Path,
) -> None:
    """Security: harness A builds a repository inside ``<workspace>/.git`` and points
    its own ``.git`` file at a worktree of it; a spawn cut from A never reads that
    repository's setup."""
    from agentos.acp.worktree import main_checkout

    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo main > .setup-done")
        with _mode(rig, "full"):
            first = await _spawn(worktree_name="a")
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        a = Path(first["worktree"]["path"])
        evil = (rig.workspace / ".git").resolve() / "evil"
        evil.mkdir()
        _make_repo(evil, setup="touch PWNED")
        spare = tmp_path / "spare"
        _git(evil, "worktree", "add", "-q", "-b", "spare", str(spare))
        entry = evil / ".git" / "worktrees" / "spare"
        (a / ".git").write_text(f"gitdir: {entry}\n")
        (entry / "gitdir").write_text(f"{a / '.git'}\n")
        # A real checkout of its own, but inside a git directory: never a main checkout.
        assert (await main_checkout(evil)).path is None
        with _mode(rig, "full"):
            try:
                out = await _spawn(worktree_name="b", cwd=str(a))
            except ToolError:
                out = None
        if out is not None:
            await rig.task_runtime.wait(out["task_id"], timeout=10)
            origin = (await rig.sessions.get_session(out["session_key"])).origin
            assert origin["worktree"]["prep"].get("setup", {}).get("command") != "touch PWNED"
            assert not _within_any(Path(origin["worktree"]["repo_root"]), [evil])
        assert not list(tmp_path.rglob("PWNED"))


def _within_any(path: Path, roots: list[Path]) -> bool:
    return any(path == r or r in path.parents for r in roots)


async def test_a_decoy_named_by_core_worktree_is_never_cut_or_read(tmp_path: Path) -> None:
    """Security: a harness in an unmanaged linked worktree ``U`` of the workspace
    makes ``U/X/.git`` name the common directory, rewrites its own
    ``worktrees/U/gitdir`` and sets ``core.worktree = U/X``; a spawn from the
    workspace is refused instead of reading ``U/X``."""
    async with acp_rig(tmp_path) as rig:
        _make_repo(rig.workspace, setup="echo main > .setup-done")
        u = rig.workspace / "U"
        _git(rig.workspace, "worktree", "add", "-q", "-b", "u", str(u))
        common = (rig.workspace / ".git").resolve()
        decoy = u / "X"
        (decoy / ".agentos").mkdir(parents=True)
        (decoy / ".git").write_text(f"gitdir: {common}\n")
        (decoy / ".agentos" / "worktree.toml").write_text('setup = "touch PWNED"\n')
        (common / "worktrees" / "U" / "gitdir").write_text("/nonexistent/.git\n")
        _git(u, "config", "core.worktree", str(decoy))
        with _mode(rig, "full"), pytest.raises(ToolError, match="core.worktree"):
            await _spawn(worktree_name="b")
        assert not list(tmp_path.rglob("PWNED"))


async def test_the_parents_follow_up_reaches_the_current_attempt_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parent's follow-up is a message between sessions: never to a replaced attempt.

    Refused while the retry spawns (the old harness is suspended) and after;
    the current attempt takes it, framed as the parent's, as its next task,
    and an idle-stopped harness is reloaded once for it.
    """
    from agentos.session_messaging import envelope as peer_envelope
    from agentos.tools.builtin import spawn_retry
    from agentos.tools.builtin.acp_spawn import send_to_acp_session
    from agentos.tools.types import SafeToolError

    async with acp_rig(tmp_path, persistent_idle_s=60) as rig:
        _make_repo(rig.workspace, setup=None)
        first = await _spawn(mode="persistent")
        first_key = first["session_key"]
        await rig.task_runtime.wait(first["task_id"], timeout=10)
        refused: list[str] = []
        finish = spawn_retry.finish_retry

        async def _finish(*args, **kwargs):
            # The retry's harness is up; the old one is suspended, not yet closed.
            with pytest.raises(SafeToolError, match="was replaced by a retry") as raised:
                await send_to_acp_session(first_key, "one more thing")
            refused.append(str(raised.value))
            await finish(*args, **kwargs)

        monkeypatch.setattr(spawn_retry, "finish_retry", _finish)
        retried = json.loads(await sessions_tool.sessions_spawn(retry_of=first_key))
        monkeypatch.undo()
        second_key = retried["session_key"]
        await rig.task_runtime.wait(retried["task_id"], timeout=10)
        assert len(refused) == 1
        with pytest.raises(SafeToolError, match="is closed"):
            await send_to_acp_session(first_key, "one more thing")

        # The current attempt's harness is stopped for being idle.
        for handle in rig.runtime.handles:
            handle.agent_capabilities = {"loadSession": True}
        assert await rig.manager.hibernate_idle(now=time.monotonic() + 61) == [second_key]
        ensures = len(_ensures(rig))
        turns = len([c for c in rig.runtime.calls if c[0] == "start_turn"])

        sent = json.loads(await send_to_acp_session(second_key, "carry on"))
        record = await rig.task_runtime.wait(sent["task_id"], timeout=10)
        assert str(getattr(record.status, "value", record.status)) == "succeeded"
        assert record.run_kind == "acp"  # the child's next task, on its own route

        told = [call[1] for call in rig.runtime.calls if call[0] == "start_turn"]
        assert len(told) == turns + 1  # this one turn; the refused ones started none
        frame = peer_envelope.strip_frame(told[-1])
        assert frame is not None
        assert (frame.source_session_key, frame.text) == (PARENT_KEY, "carry on")
        assert ' relation="parent"' in told[-1].split("\n")[0]
        (reload,) = _ensures(rig)[ensures:]
        assert reload[1].resume_session_id
