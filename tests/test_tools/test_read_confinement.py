"""Which paths the reading tools take, from whom, and what a refusal gives away.

One table for every tool that reads by path: a turn confined to its workspace is
held there whatever the path looks like, and work the owner started reads where
the owner does, without a new question. Everything goes through the real tool
dispatcher.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.channels.types import IncomingMessage
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.gateway.routing import (
    build_channel_route_envelope,
    build_cli_route_envelope,
    build_cron_route_envelope,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tool_boundary import ToolCall, ToolResult
from agentos.tools.authority import authority_from_context
from agentos.tools.builtin import filesystem
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import get_default_registry
from agentos.tools.types import CallerKind, InteractionMode, OperatorOrigin, ToolContext

Call = Callable[..., Awaitable[ToolResult]]

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the paths are POSIX paths and links")


@pytest.fixture(autouse=True)
def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    config = tmp_path / "owner.gitconfig"
    config.write_text("[user]\n\tname = t\n\temail = t@example.com\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(tmp_path / "no-such-gitconfig"))
    configure_runtime(SandboxSettings(sandbox=False), workspace=tmp_path)
    reset_approval_queue()
    try:
        yield
    finally:
        reset_approval_queue()
        reset_runtime()


def _fill(folder: Path, word: str) -> None:
    """A folder every reading tool has something to say about, *word* included."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{word}.txt").write_text(f"{word}-text\n", encoding="utf-8")
    (folder / "table.csv").write_text(f"name\n{word}-cell\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", f"{word}-commit"]):
        subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)
    (folder / f"{word}.txt").write_text(f"{word}-text\n{word}-change\n", encoding="utf-8")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """A workspace, and beside it a folder that is somebody else's."""
    workspace = tmp_path / "home" / "ws"
    _fill(workspace / "mine", "mine")
    _fill(tmp_path / "home" / "theirs", "theirs")
    return workspace


#: tool -> its arguments for a folder as :func:`_fill` made it.
TOOLS: dict[str, Callable[[str, str], tuple[str, dict[str, object]]]] = {
    "read_file": lambda at, word: ("read_file", {"path": f"{at}/{word}.txt"}),
    "read_spreadsheet": lambda at, word: ("read_spreadsheet", {"path": f"{at}/table.csv"}),
    "list_dir": lambda at, word: ("list_dir", {"path": at}),
    "glob_search": lambda at, word: ("glob_search", {"pattern": "*.txt", "path": at}),
    "glob_search pattern": lambda at, word: ("glob_search", {"pattern": f"{at}/*.txt"}),
    "grep_search": lambda at, word: ("grep_search", {"pattern": word, "path": at}),
    "git_status": lambda at, word: ("git_status", {"workdir": at}),
    "git_diff": lambda at, word: ("git_diff", {"workdir": at}),
    "git_diff path": lambda at, word: ("git_diff", {"path": f"{at}/{word}.txt"}),
    "git_log": lambda at, word: ("git_log", {"workdir": at}),
}
FORMS = ("absolute", "dotdot", "link", "alias")


def _named(ws: Path, folder: str, form: str) -> str:
    """The folder *folder* beside or in the workspace, written as *form*."""
    target = ws / folder if folder == "mine" else ws.parent / folder
    if form == "absolute":
        return str(target)
    if form == "dotdot":
        return f"mine/../{folder}" if folder == "mine" else f"mine/../../{folder}"
    if form == "link":
        link = ws / f"link-to-{folder}"
        if not link.is_symlink():
            os.symlink(target, link)
        return link.name
    return f"/workspace/{folder}" if folder == "mine" else f"/workspace/../{folder}"


def _confined(ws: Path) -> ToolContext:
    return ToolContext(
        caller_kind=CallerKind.CHANNEL,
        interaction_mode=InteractionMode.UNATTENDED,
        workspace_dir=str(ws),
        workspace_strict=True,
    )


def _owner(ws: Path) -> ToolContext:
    return ToolContext(caller_kind=CallerKind.CLI, workspace_dir=str(ws), elevated="bypass")


def _caller(ctx: ToolContext) -> Call:
    handler = build_tool_handler(get_default_registry(), ctx)

    async def call(name: str, **arguments: object) -> ToolResult:
        return await handler(ToolCall(tool_use_id="1", tool_name=name, arguments=arguments))

    return call


def _skip_unwritten(tool: str, form: str) -> None:
    if form == "alias" and Path("/workspace").exists():
        pytest.skip("/workspace is a real folder on this machine")
    if tool == "glob_search pattern" and form in {"absolute", "alias"}:
        pytest.skip("a pattern starts at the folder searched, never at the root")


# ── The table ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_confined_turn_reads_nothing_outside(ws: Path, tool: str, form: str) -> None:
    _skip_unwritten(tool, form)
    given = _named(ws, "theirs", form)
    name, arguments = TOOLS[tool](given, "theirs")

    result = await _caller(_confined(ws))(name, **arguments)
    assert result.is_error
    said = result.content
    assert "outside active read roots" in said
    # Neither what is there nor where a link leads: only what was asked.
    for value in arguments.values():
        said = said.replace(str(value), "")
    for word in ("theirs-", "table.csv", str(ws.parent / "theirs")):
        assert word not in said


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_confined_turn_reads_its_workspace(ws: Path, tool: str, form: str) -> None:
    _skip_unwritten(tool, form)
    if tool == "git_diff path":
        pytest.skip("the workspace itself is no repository here")
    name, arguments = TOOLS[tool](_named(ws, "mine", form), "mine")

    result = await _caller(_confined(ws))(name, **arguments)
    assert not result.is_error, result.content
    assert "mine" in result.content


@pytest.mark.parametrize("form", ["absolute", "dotdot", "link"])
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_owner_reads_anywhere(ws: Path, tool: str, form: str) -> None:
    _skip_unwritten(tool, form)
    if tool == "git_diff path":
        pytest.skip("git itself takes no path outside the repository")
    name, arguments = TOOLS[tool](_named(ws, "theirs", form), "theirs")

    result = await _caller(_owner(ws))(name, **arguments)
    assert not result.is_error, result.content
    assert "theirs" in result.content


# ── Who the owner is ────────────────────────────────────────────────────────


def _console() -> ToolContext:
    envelope = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    envelope.runtime_state.operator_origin = OperatorOrigin(surface="console", via="proof")
    return tool_context_from_envelope(envelope, workspace_strict=None, default_elevated="bypass")


def _desktop() -> ToolContext:
    envelope = build_web_route_envelope(session_key="agent:main:desktop", conn_id="c2")
    envelope.runtime_state.operator_origin = OperatorOrigin(surface="desktop", via="proof")
    return tool_context_from_envelope(envelope, workspace_strict=None, default_elevated="bypass")


def _command_line() -> ToolContext:
    envelope = build_cli_route_envelope(session_key="agent:main:cli", elevated="bypass")
    return tool_context_from_envelope(envelope, workspace_strict=None)


def _direct_message() -> ToolContext:
    message = IncomingMessage(sender_id="me", channel_id="me", content="hi", metadata={})
    envelope = build_channel_route_envelope(
        message, session_key="agent:main:tg:direct:me", session_prefix="tg"
    )
    envelope.runtime_state.operator_origin = OperatorOrigin(
        surface="channel_dm", channel="tg", sender_id="me", verified_sender=True
    )
    return tool_context_from_envelope(
        envelope, workspace_strict=None, default_elevated="bypass", owner_dm_mode="on"
    )


def _child(agent_id: str) -> ToolContext:
    root = _console()
    root.task_id = "task-root"
    envelope = build_subagent_route_envelope(
        session_key=f"agent:{agent_id}:subagent:1",
        parent_session_key="agent:main:main",
        agent_id=agent_id,
        authority=authority_from_context(root),
    )
    return tool_context_from_envelope(envelope, workspace_strict=None)


def _scheduled_job() -> ToolContext:
    job = SimpleNamespace(
        id="j1", name="job", handler_key="agent_run", tool_policy={"elevated": "bypass"}
    )
    envelope = build_cron_route_envelope(job, session_key="agent:main:cron:j1")
    return tool_context_from_envelope(envelope, workspace_strict=None)


OWNERS: dict[str, Callable[[], ToolContext]] = {
    "console": _console,
    "desktop": _desktop,
    "command line": _command_line,
    "direct message": _direct_message,
    "subagent": lambda: _child("main"),
    "team member": lambda: _child("researcher"),
    "scheduled job": _scheduled_job,
}


@pytest.mark.parametrize("who", OWNERS)
async def test_work_the_owner_started_is_not_confined(ws: Path, who: str) -> None:
    """Any folder, an absolute path and a link, and nobody is asked anything."""
    ctx = OWNERS[who]()
    assert not ctx.workspace_strict
    ctx.workspace_dir = str(ws)
    call = _caller(ctx)

    for tool, arguments in TOOLS.items():
        if tool in {"glob_search pattern", "git_diff path"}:
            continue
        for form in ("absolute", "link"):
            name, given = arguments(_named(ws, "theirs", form), "theirs")
            result = await call(name, **given)
            assert not result.is_error, (tool, form, result.content)
            assert "theirs" in result.content, (tool, form)
    found = await call("glob_search", pattern="../theirs/*.txt")
    assert "theirs.txt" in found.content
    assert get_approval_queue().list_pending() == []


# ── What a refusal and a search say ─────────────────────────────────────────


READERS = {
    "read_file": {},
    "read_spreadsheet": {},
    "list_dir": {},
    "glob_search": {"pattern": "*"},
    "grep_search": {"pattern": "x"},
    "pdf": {},
}


@pytest.mark.parametrize("tool", READERS)
async def test_a_refusal_never_says_where_a_link_leads(ws: Path, tool: str) -> None:
    secret = ws.parent / "client-merger"
    secret.mkdir()
    for link, target in {
        "folder": secret,
        "missing": secret / "not-there",
        "key": Path.home() / ".ssh" / "id_rsa",
        "system": Path("/etc/shadow"),
        "process": Path("/proc/self/environ"),
    }.items():
        os.symlink(target, ws / link)
        result = await _caller(_confined(ws))(tool, path=link, **READERS[tool])
        assert result.is_error
        assert link in result.content
        for word in ("client-merger", "not-there", ".ssh", "/etc", "/proc", "environ"):
            assert word not in result.content, (link, result.content)


async def test_a_refused_write_never_says_where_a_link_leads(ws: Path) -> None:
    secret = ws.parent / "client-merger"
    secret.mkdir()
    os.symlink(secret / "plan.txt", ws / "plan")
    ctx = _confined(ws)
    ctx.workspace_lockdown = True
    patch = "*** Begin Patch\n*** Add File: plan\n+x\n*** End Patch"
    for name, arguments in (
        ("write_file", {"path": "plan", "content": "x"}),
        ("edit_file", {"path": "plan", "old_text": "a", "new_text": "b"}),
        ("apply_patch", {"patch": patch}),
    ):
        result = await _caller(ctx)(name, **arguments)
        assert result.is_error
        assert "client-merger" not in result.content

    # Without the lockdown such a write asks, and what the turn is told is the same.
    ctx = _confined(ws)
    ctx.interaction_mode = InteractionMode.INTERACTIVE
    asked = await _caller(ctx)("write_file", path="plan", content="x")
    assert "approval" in asked.content
    assert "client-merger" not in asked.content
    assert not (secret / "plan.txt").exists()


@pytest.mark.skipif(not Path("/proc/self/cwd").exists(), reason="needs /proc")
@pytest.mark.parametrize("tool", READERS)
async def test_views_of_the_running_system_are_refused_as_written(ws: Path, tool: str) -> None:
    """Also when they lead into the workspace: that a process works there is news too."""
    sleeper = subprocess.Popen(["sleep", "30"], cwd=ws)
    try:
        for path in (
            f"/proc/{sleeper.pid}/cwd",
            f"//proc/{sleeper.pid}/cwd/mine",
            f"mine/{'../' * 30}proc/{sleeper.pid}/cwd",
            "/dev/fd/0",
        ):
            result = await _caller(_confined(ws))(tool, path=path, **READERS[tool])
            assert result.is_error
            assert path in result.content
            assert "outside active read roots" in result.content
    finally:
        sleeper.kill()
        sleeper.wait()


async def test_a_glob_names_nothing_outside(ws: Path) -> None:
    os.symlink(ws.parent / "theirs", ws / "out")
    os.symlink("/", ws / "root")
    call = _caller(_confined(ws))

    for pattern in (
        "../*",
        "../theirs/*",
        "../theirs/**/*",
        "mine/../../theirs/*",
        "out/*",
        "out/theirs.txt",
        "*/theirs.txt",
        "*/*",
        "*/**/*.txt",
        "*/../../theirs/*",
        "**/*",
    ):
        for include_ignored in (False, True):
            result = await call("glob_search", pattern=pattern, include_ignored=include_ignored)
            said = result.content.replace(pattern, "")
            assert "theirs" not in said, pattern
            assert "etc" not in said, pattern
    # A link is the workspace's own, and is named as one that is not followed.
    listed = (await call("glob_search", pattern="o*")).content
    assert listed == (f"[blocked] {ws}/out: outside active read roots ({ws})")


@pytest.mark.parametrize("tool", ["glob_search", "grep_search", "list_dir"])
async def test_a_search_does_not_say_whether_a_target_exists(ws: Path, tool: str) -> None:
    """The same answer for a link to a file, to a folder and to nothing."""
    (ws / ".gitignore").write_text("probe/\n", encoding="utf-8")
    (ws / "node").mkdir()
    (ws / "node" / "z.txt").write_text("text\n", encoding="utf-8")
    answers = set()
    for target in ("theirs/theirs.txt", "theirs", "nothing"):
        for link in (ws / "probe", ws / "node" / "node_modules"):
            link.unlink(missing_ok=True)
            os.symlink(ws.parent / target, link)
        for arguments in {
            "glob_search": (
                {"pattern": "probe"},
                {"pattern": "*"},
                {"pattern": "*/node_modules"},
                {"pattern": "p*/"},
                {"pattern": "**/*"},
            ),
            "grep_search": ({"pattern": "text"}, {"pattern": "absent"}),
            "list_dir": ({"path": "."}, {"path": "node"}),
        }[tool]:
            result = await _caller(_confined(ws))(tool, **arguments)
            answers.add((target, str(arguments), result.content))
    assert len({answer[1:] for answer in answers}) == len(answers) / 3


@pytest.mark.parametrize("tool", ["glob_search", "grep_search"])
async def test_an_ignore_file_from_outside_is_not_read(ws: Path, tool: str) -> None:
    """What a search leaves out would show what the lines of that file are."""
    lines = ws.parent / "private-list"
    lines.write_text("mine\n", encoding="utf-8")
    (ws.parent / ".git").mkdir()
    (ws.parent / ".gitignore").write_text("mine\n", encoding="utf-8")
    call = _caller(_confined(ws))
    arguments = {"pattern": "**/mine.txt"} if tool == "glob_search" else {"pattern": "mine-text"}
    assert "mine.txt" in (await call(tool, **arguments)).content

    os.symlink(lines, ws / ".gitignore")
    assert "mine/mine.txt" in (await call(tool, **arguments)).content


async def test_a_large_folder_is_listed_in_part(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = ws / "many"
    folder.mkdir()
    for number in range(11):
        (folder / f"file-{number:02}.txt").touch()
    (folder / "sub").mkdir()
    call = _caller(_confined(ws))
    assert filesystem.LIST_DIR_MAX_ENTRIES == 5000
    assert (await call("list_dir", path="many")).content.count("[file]") == 11

    monkeypatch.setattr(filesystem, "LIST_DIR_MAX_ENTRIES", 12)
    listed = (await call("list_dir", path="many")).content.splitlines()
    assert len(listed) == 12 and listed[11] == "[file] file-10.txt (0 bytes)"

    monkeypatch.setattr(filesystem, "LIST_DIR_MAX_ENTRIES", 10)
    listed = (await call("list_dir", path="many")).content.splitlines()
    assert listed[0] == "[dir]  sub/"
    assert listed[9] == "[file] file-08.txt (0 bytes)"
    assert listed[10].startswith("(Looked at the first 10 entries, folders and then files by name;")
