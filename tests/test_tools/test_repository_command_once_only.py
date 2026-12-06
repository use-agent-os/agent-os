"""A repository's command (a worktree's setup) is allowed once, or denied.

Its approval card asks about text the agent did not write. "Always allow"
there would record it in the session's intent cache, and the agent's own
``exec_command`` with the same text would then run without asking; "allow and
switch mode" would change the session's mode for a one-off. The queue ignores
both for such a prompt, and an intent the owner remembered for the agent's own
command never answers the repository's.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.application.approval_events import approval_display_item
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.sandbox.integration import reset_runtime
from agentos.sandbox.intent_cache import get_intent_cache, reset_intent_cache
from agentos.tools.builtin import shell, shell_policy
from agentos.tools.types import CallerKind, ToolContext, current_tool_context

SESSION = "agent:main:webchat:owner"
COMMAND = "rm -rf node_modules"
SOURCE = {"source": ".agentos/worktree.toml setup", "repo": "/r", "base_ref": "main"}


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()
    get_approval_queue().set_settings("prompt")
    monkeypatch.setattr(
        shell_policy,
        "_policy",
        shell_policy.SafeBinPolicy(denylist=[], allowlist=[], warnlist=[r"\brm\b"]),
    )
    elevate = shell._elevate_current_call.set(False)
    token = current_tool_context.set(
        ToolContext(caller_kind=CallerKind.CLI, session_key=SESSION, workspace_dir=str(tmp_path))
    )
    yield str(tmp_path)
    current_tool_context.reset(token)
    shell._elevate_current_call.reset(elevate)
    reset_approval_queue()
    reset_intent_cache()


async def _ask(workdir: str, *, setup: bool) -> str:
    response = await shell._check_exec_approval(
        "worktree_setup" if setup else "exec_command",
        COMMAND,
        workdir,
        "warn",
        None,
        False,
        source=SOURCE if setup else None,
    )
    assert response is not None and response["status"] == "approval_required", response
    return str(response["approval_id"])


@pytest.mark.asyncio
async def test_remembering_a_setup_approval_neither_remembers_nor_switches(workdir: str) -> None:
    queue = get_approval_queue()
    approval_id = await _ask(workdir, setup=True)
    item = approval_display_item(queue.status(approval_id), mode="prompt")
    assert item["onceOnly"] is True
    # Where the command comes from is the gate's own warning.
    assert item["warningSource"] == "gate" and item["warning"].strip()

    queue.resolve(
        approval_id, True, allow_always=True, remember_intent=True, elevated_mode="bypass"
    )

    entry = queue.get(approval_id)
    assert entry.approved
    assert "elevatedMode" not in entry.params
    assert queue.get_elevated_mode(SESSION) is None
    assert not get_intent_cache().check(COMMAND, session_key=SESSION, base_dir=workdir)


@pytest.mark.asyncio
async def test_a_remembered_agent_command_does_not_answer_the_setup(workdir: str) -> None:
    queue = get_approval_queue()
    approval_id = await _ask(workdir, setup=False)
    assert approval_display_item(queue.status(approval_id), mode="prompt")["onceOnly"] is False
    queue.resolve(approval_id, True, remember_intent=True)
    assert get_intent_cache().check(COMMAND, session_key=SESSION, base_dir=workdir)

    await _ask(workdir, setup=True)
