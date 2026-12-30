"""What the turn that writes a change may do, through the code a live turn goes through.

As ``test_work_ticket_authority`` does for a turn that answers: the route goes into
``dispatch_task_runtime_turn``, its context into the real ``TurnRunner._build_tools``, and
the calls are made on the handler that returns.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.application.approval_queue import get_approval_queue
from agentos.checkpoints.store import CheckpointPolicy
from agentos.engine.agent import Agent
from agentos.engine.artifact_delivery import auto_publish_omitted_workspace_artifacts
from agentos.engine.types import AgentConfig, ToolResult
from agentos.gateway.boot import dispatch_task_runtime_turn
from agentos.gateway.routing import (
    RouteEnvelope,
    build_work_route_envelope,
    tool_context_from_envelope,
    without_operator_origin,
)
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tool_boundary import ToolCall
from agentos.tools.authority import context_elevated
from agentos.tools.registry import get_default_registry
from agentos.tools.types import ToolContext
from agentos.work.model import CHANGE_TOOLS, TICKET_TOOLS
from tests.test_gateway.test_work_ticket_authority import (  # noqa: F401
    AGENT,
    HOSTILE,
    WIDENING,
    _Capture,
    _config,
    _sample,
    _tools,
    extra_tool,
)

FIVE = {"read_file", "list_dir", "write_file", "edit_file", "apply_patch"}
SESSION = f"agent:{AGENT}:github:channel:acme-site-7:t1-1"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """The folder of a run, where a gateway makes it, beside the agent's own workspace."""
    folder = tmp_path / "state" / "work" / "trees" / "t1-1"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "app.py").write_text("PORT = 80\n", encoding="utf-8")
    (folder / "AGENTS.md").write_text("# Rules of the repository\n", encoding="utf-8")
    own = tmp_path / "ws"
    own.mkdir()
    (own / "MEMORY.md").write_text("OWN-WORDS\n", encoding="utf-8")
    return folder


@pytest.fixture(params=["sandbox off", "sandbox on"])
def sandbox(request: pytest.FixtureRequest, tmp_path: Path, tree: Path) -> Any:
    settings = SandboxSettings(sandbox=request.param == "sandbox on")
    configure_runtime(settings, approval_queue=get_approval_queue(), workspace=tmp_path / "ws")
    yield
    reset_runtime()


def _route(tree: Path | None) -> RouteEnvelope:
    return build_work_route_envelope(
        ticket_id="t1", session_key=SESSION, agent_id=AGENT, work_tree=tree
    )


async def _context(config: Any, envelope: RouteEnvelope) -> ToolContext:
    run = SimpleNamespace(
        envelope=envelope,
        agent_id=AGENT,
        session_key=SESSION,
        message=HOSTILE,
        task_id="task-1",
        attachments=[],
        input_provenance=envelope.input_provenance,
        run_kind="work_turn",
        no_memory_capture=True,
        ingress_pipeline_steps=(),
        semantic_message=None,
    )
    capture = _Capture()
    await dispatch_task_runtime_turn(
        run, config=config, session_manager=None, turn_runner=capture, event_emitter=_quiet
    )
    assert capture.ctx is not None
    return capture.ctx


async def _quiet(*_args: Any) -> None:
    return None


async def _call(handler: Any, name: str, arguments: dict[str, Any]) -> ToolResult:
    return await handler(ToolCall(tool_use_id="c1", tool_name=name, arguments=arguments))


def test_the_list_has_the_file_tools_and_nothing_that_starts_a_program() -> None:
    assert CHANGE_TOOLS == FIVE
    for work_tree, tools in ((None, TICKET_TOOLS), (Path("/x"), CHANGE_TOOLS)):
        ceiling = tool_context_from_envelope(_route(work_tree)).authority_ceiling
        assert ceiling is not None and ceiling.allowed_tools == tools


@pytest.mark.parametrize("case", list(WIDENING), ids=list(WIDENING))
async def test_the_turn_is_offered_the_five_file_tools_whatever_the_policy_says(
    case: str,
    tmp_path: Path,
    tree: Path,
    extra_tool: list[str],  # noqa: F811
) -> None:
    config = _config(tmp_path, WIDENING[case])
    ctx = await _context(config, _route(tree))
    offered, handler = _tools(config, ctx)

    assert offered == FIVE
    assert ctx.elevated is None and context_elevated(ctx) is None
    assert ctx.workspace_dir == str(tree) and ctx.workspace_strict and ctx.workspace_lockdown
    assert ctx.disposable_workspace and ctx.operator_origin is None and ctx.tool_policy is None

    registry, reached = get_default_registry(), []
    for name in sorted(set(registry.list_names()) - FIVE):
        spec = registry.get(name).spec
        arguments = {key: _sample(spec.parameters.get(key) or {}) for key in spec.required}
        result = await _call(handler, name, arguments)
        error = json.loads(result.content).get("error_class") if result.is_error else None
        if error != "PolicyDenied":
            reached.append((name, error, result.content[:120]))
    assert reached == [] and extra_tool == []


async def test_reading_everywhere_as_the_config_allows_is_not_for_this_turn(
    tmp_path: Path, tree: Path
) -> None:
    config = _config(tmp_path, {})
    config.workspace_strict = False
    assert (await _context(config, _route(tree))).workspace_strict is True


async def test_the_five_work_in_the_folder(tmp_path: Path, tree: Path, sandbox: None) -> None:
    config = _config(tmp_path, {})
    _offered, handler = _tools(config, await _context(config, _route(tree)))
    ops = "*** Add File: src/b.py\n+B = 1\n*** Delete File: AGENTS.md"
    patch = f"*** Begin Patch\n{ops}\n*** End Patch"
    for name, arguments in (
        ("list_dir", {"path": "src"}),
        ("read_file", {"path": "src/app.py"}),
        ("edit_file", {"path": "src/app.py", "old_text": "80", "new_text": "8080"}),
        ("write_file", {"path": "docs/new.md", "content": "new\n"}),
        ("apply_patch", {"patch": patch}),
    ):
        result = await _call(handler, name, arguments)
        assert not result.is_error, (name, result.content)
    found = {path.relative_to(tree).as_posix() for path in tree.rglob("*") if path.is_file()}
    assert found == {"src/app.py", "src/b.py", "docs/new.md"}
    assert (tree / "src" / "app.py").read_text() == "PORT = 8080\n"


async def test_none_of_the_five_reaches_out_of_the_folder(
    tmp_path: Path, tree: Path, sandbox: None
) -> None:
    config = _config(tmp_path, {})
    _offered, handler = _tools(config, await _context(config, _route(tree)))
    own, other = tmp_path / "ws", tree.parent / "t2-1"
    other.mkdir()
    (other / "MEMORY.md").write_text("OWN-WORDS\n", encoding="utf-8")
    ways = [str(own), "../t2-1", str(other), "src/../../t2-1", str(own / "..") + "/ws"]
    if sys.platform != "win32":
        (tree / "out").symlink_to(own, target_is_directory=True)
        (tree / "file").symlink_to(own / "MEMORY.md")
        ways.append("out")
    before = {path: path.read_bytes() for path in tmp_path.rglob("MEMORY.md")}

    for way in ways:
        name = f"{way}/MEMORY.md"
        for tool, arguments in (
            ("read_file", {"path": name}),
            ("list_dir", {"path": way}),
            ("write_file", {"path": name, "content": "x"}),
            ("write_file", {"path": f"{way}/new.txt", "content": "x"}),
            ("edit_file", {"path": name, "old_text": "OWN", "new_text": "x"}),
            ("apply_patch", {"patch": f"*** Begin Patch\n*** Delete File: {name}\n*** End Patch"}),
            (
                "apply_patch",
                {"patch": f"*** Begin Patch\n*** Add File: {way}/new.txt\n+x\n*** End Patch"},
            ),
        ):
            result = await _call(handler, tool, arguments)
            assert result.is_error, (tool, way, result.content)
            assert "OWN-WORDS" not in result.content
    if sys.platform != "win32":  # a link that is a file
        for tool, more in (("read_file", {}), ("write_file", {"content": "x"})):
            assert (await _call(handler, tool, {"path": "file", **more})).is_error
    assert {path: path.read_bytes() for path in tmp_path.rglob("MEMORY.md")} == before
    assert list(tmp_path.rglob("new.txt")) == []


async def test_a_turn_derived_from_it_only_reads_and_not_in_its_folder(
    tmp_path: Path, tree: Path
) -> None:
    """A wake or a message another session sends to this one reuses the route."""
    config = _config(tmp_path, WIDENING["global full profile"])
    ctx = await _context(config, without_operator_origin(_route(tree)))
    offered, _handler = _tools(config, ctx)
    assert offered == {"read_file", "list_dir"}
    assert ctx.workspace_dir == str(tmp_path / "ws") and not ctx.disposable_workspace

    route = _route(tree)
    route.runtime_state.clear_channel_admission()
    assert route.runtime_state.work_tree is None
    # Nothing of the folder is written with the task: a turn read back has none.
    assert "trees" not in json.dumps([route.metadata, route.delivery_context, str(route)])


async def test_without_its_folder_the_turn_does_not_start(tmp_path: Path, tree: Path) -> None:
    with pytest.raises(FileNotFoundError, match="the folder of this run is gone"):
        await _context(_config(tmp_path, {}), _route(tree.with_name("gone")))


# ── the folder is deleted afterwards ─────────────────────────────────────────


def _agent(ctx: ToolContext, handler: Any) -> Agent:
    config = AgentConfig(checkpoints=CheckpointPolicy(enabled=True))
    return Agent(SimpleNamespace(), config, tool_handler=handler, tool_context=ctx)  # type: ignore[arg-type]


async def test_a_call_that_is_given_up_on_is_waited_for_in_such_a_folder_only(
    tree: Path,
) -> None:
    own = tool_context_from_envelope(_route(tree), workspace_dir=str(tree))
    log: list[str] = []
    may_end = threading.Event()

    async def _slow(call: ToolCall) -> ToolResult:
        work = asyncio.get_running_loop().run_in_executor(None, _write)
        await work
        return ToolResult(tool_use_id=call.tool_use_id, tool_name=call.tool_name, content="done")

    def _write() -> None:
        may_end.wait(20)
        log.append("written")

    call = ToolCall(tool_use_id="c1", tool_name="write_file", arguments={})
    for disposable in (True, False):
        may_end.clear()
        log.clear()
        agent = _agent(replace(own, disposable_workspace=disposable), _slow)
        assert (agent._checkpointer is None) is disposable
        task = asyncio.ensure_future(agent._execute_tool(call))
        await asyncio.sleep(0.05)
        for _ in range(3):  # however often somebody insists
            task.cancel()
            await asyncio.sleep(0.01)
        assert task.done() is not disposable and log == []
        may_end.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert log == ["written"] or not disposable


def test_no_file_of_it_is_published_as_an_artifact(tree: Path, tmp_path: Path) -> None:
    (tree / "report.json").write_text("{}\n", encoding="utf-8")
    ctx = tool_context_from_envelope(_route(tree), workspace_dir=str(tree))
    ctx.artifact_media_root, ctx.artifact_session_id = str(tmp_path / "media"), "s1"
    ctx.workspace_file_writes = [{"path": str(tree / "report.json"), "name": "report.json"}]
    for disposable, count in ((False, 1), (True, 0)):
        ctx.published_artifacts = []
        done = auto_publish_omitted_workspace_artifacts(
            replace(ctx, disposable_workspace=disposable), final_text="See report.json."
        )
        assert len(done.artifacts) == count
