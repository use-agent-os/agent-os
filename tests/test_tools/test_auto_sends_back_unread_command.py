"""A command Auto cannot read goes back to the agent before it goes to the owner.

Auto asks about a command when it cannot tell which program it runs
(``E="env -i"; $E pytest``, a function that runs ``"$@"``): the program might
be one that cannot be undone. The agent can nearly always say the same thing
in a way that reads, and the owner cannot do anything with the prompt but
approve a command they also cannot read. So the first time, nothing runs and
the agent is told to spell the programs out. The rewritten command is classed
like any other: it runs unasked only if Auto would have run it anyway. The
same command sent again unchanged asks the owner, as it did before.

Only that one reason is sent back. A command that names something that cannot
be undone, touches a protected path, is on the owner's own warnlist, or runs
under Ask, asks straight away.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.permission_modes import PermissionMode, elevation_for_mode, irreversible_rule
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.sandbox.intent_cache import reset_intent_cache
from agentos.tools.builtin import shell, shell_policy
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolContext,
    UnsupportedSurfaceError,
    current_tool_context,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX shell semantics")

CANNOT_READ = "cannot read what runs"
#: Aimed at the workspace's ``build``: the program is whatever ``$E`` holds.
UNREAD = 'E="env -i"; $E r""m --rec build'
SESSION = "agent:main:sends-back"


def _context(ws: Path, **overrides: object) -> ToolContext:
    fields: dict[str, object] = {
        "caller_kind": CallerKind.CLI,
        "session_key": SESSION,
        "workspace_dir": str(ws),
        "elevated": elevation_for_mode(PermissionMode.AUTO),
    }
    fields.update(overrides)
    return ToolContext(**fields)  # type: ignore[arg-type]


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An owner's Auto turn on a default install: no sandbox, the built-in warnlist."""
    home = tmp_path / "home"
    ws = home / "ws"
    (ws / "build").mkdir(parents=True)
    (ws / "build" / "out.o").write_text("x")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("AGENTOS_STATE_DIR", raising=False)
    reset_approval_queue()
    reset_intent_cache()
    shell.reset_sent_back_commands()
    configure_runtime(
        SandboxSettings(sandbox=False, security_grading=False, allow_legacy_mode=True),
        workspace=ws,
    )
    monkeypatch.setattr(shell, "get_runtime", lambda: None)
    builtin = shell_policy.SafeBinPolicy(
        denylist=[], allowlist=[], warnlist=list(shell_policy.DEFAULT_WARNLIST)
    )
    monkeypatch.setattr(shell_policy, "_policy", builtin)
    token = current_tool_context.set(_context(ws))
    elevate = shell._elevate_current_call.set(False)
    yield ws
    shell._elevate_current_call.reset(elevate)
    current_tool_context.reset(token)
    reset_approval_queue()
    reset_intent_cache()
    shell.reset_sent_back_commands()
    reset_runtime()


def _payload(output: str) -> dict[str, object]:
    try:
        payload = json.loads(output)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _pending() -> list[str]:
    return [row["params"]["command"] for row in get_approval_queue().list_pending("exec")]


async def test_a_command_auto_cannot_read_goes_back_to_the_agent_and_nothing_runs(
    workspace: Path,
) -> None:
    assert irreversible_rule(UNREAD) == CANNOT_READ

    payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace)))

    assert payload["status"] == "command_not_read", payload
    assert payload["command"] == UNREAD
    assert (workspace / "build" / "out.o").exists()
    assert _pending() == []
    message = str(payload["message"])
    assert "Nothing ran" in message
    assert "$E" in message
    assert "asks the owner" in message


async def test_the_same_command_sent_again_asks_the_owner(workspace: Path) -> None:
    await shell.exec_command(UNREAD, workdir=str(workspace))

    payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace)))

    assert payload["status"] == "approval_required", payload
    assert _pending() == [UNREAD]
    assert (workspace / "build" / "out.o").exists()


async def test_it_keeps_asking_the_owner_however_often_it_is_sent(workspace: Path) -> None:
    for _ in range(2):
        await shell.exec_command(UNREAD, workdir=str(workspace))

    payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace)))

    assert payload["status"] == "approval_required", payload
    assert (workspace / "build" / "out.o").exists()


async def test_the_command_spelled_out_runs_when_auto_would_run_it(workspace: Path) -> None:
    await shell.exec_command('E="env -i"; $E ls build', workdir=str(workspace))

    out = await shell.exec_command("env -i /bin/ls build", workdir=str(workspace))

    assert _payload(out) == {}, out
    assert "out.o" in out
    assert _pending() == []


async def test_the_command_spelled_out_still_asks_when_it_cannot_be_undone(
    workspace: Path,
) -> None:
    await shell.exec_command(UNREAD, workdir=str(workspace))
    spelled = "env -i rm -r build"

    payload = _payload(await shell.exec_command(spelled, workdir=str(workspace)))

    assert payload["status"] == "approval_required", payload
    assert _pending() == [spelled]
    assert (workspace / "build" / "out.o").exists()


async def test_a_command_with_no_word_to_name_is_sent_back_too(workspace: Path) -> None:
    command = "mapfile -C eval -c 1 a <<< ';r\"\"m --rec build'"
    assert irreversible_rule(command) == CANNOT_READ

    payload = _payload(await shell.exec_command(command, workdir=str(workspace)))

    assert payload["status"] == "command_not_read", payload
    assert "Nothing ran" in str(payload["message"])
    assert (workspace / "build" / "out.o").exists()
    assert _pending() == []


async def test_another_directory_is_another_command(workspace: Path) -> None:
    await shell.exec_command(UNREAD, workdir=str(workspace))

    payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace / "build")))

    assert payload["status"] == "command_not_read", payload
    assert _pending() == []


async def test_another_session_is_sent_back_on_its_own(workspace: Path) -> None:
    await shell.exec_command(UNREAD, workdir=str(workspace))
    token = current_tool_context.set(_context(workspace, session_key="agent:main:other"))
    try:
        payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace)))
    finally:
        current_tool_context.reset(token)

    assert payload["status"] == "command_not_read", payload
    assert _pending() == []


async def test_a_background_command_auto_cannot_read_goes_back_first(workspace: Path) -> None:
    first = _payload(await shell.background_process(UNREAD, workdir=str(workspace)))
    second = _payload(await shell.background_process(UNREAD, workdir=str(workspace)))

    assert first["status"] == "command_not_read", first
    assert second["status"] == "approval_required", second
    assert (workspace / "build" / "out.o").exists()


# ── what still asks straight away ────────────────────────────────────────────


async def test_a_command_that_names_what_cannot_be_undone_asks_at_once(workspace: Path) -> None:
    command = 'E="env -i"; $E rm -r build'

    payload = _payload(await shell.exec_command(command, workdir=str(workspace)))

    assert payload["status"] == "approval_required", payload
    assert _pending() == [command]
    assert (workspace / "build" / "out.o").exists()


async def test_a_command_that_touches_a_protected_path_asks_at_once(workspace: Path) -> None:
    command = 'E="env -i"; $E cat ~/.ssh/id_rsa'

    payload = _payload(await shell.exec_command(command, workdir=str(workspace)))

    assert payload["status"] == "approval_required", payload
    assert _pending() == [command]


async def test_a_command_on_the_owners_own_warnlist_asks_at_once(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = shell_policy.SafeBinPolicy(denylist=[], allowlist=[], warnlist=[r"--rec\b"])
    monkeypatch.setattr(shell_policy, "_policy", own)
    assert not shell_policy.get_policy().warnlist_is_builtin

    payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace)))

    assert payload["status"] == "approval_required", payload
    assert _pending() == [UNREAD]


async def test_ask_mode_asks_at_once(workspace: Path) -> None:
    token = current_tool_context.set(
        _context(workspace, elevated=elevation_for_mode(PermissionMode.ASK))
    )
    try:
        payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace)))
    finally:
        current_tool_context.reset(token)

    assert payload["status"] == "approval_required", payload
    assert _pending() == [UNREAD]


async def test_a_turn_the_owner_did_not_start_is_not_sent_back(workspace: Path) -> None:
    token = current_tool_context.set(_context(workspace, elevated=None))
    try:
        payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace)))
    finally:
        current_tool_context.reset(token)

    assert payload.get("status") != "command_not_read", payload
    assert (workspace / "build" / "out.o").exists()


# ── with nobody to ask ───────────────────────────────────────────────────────


async def test_an_unattended_run_is_told_to_spell_it_out_then_refused(workspace: Path) -> None:
    token = current_tool_context.set(
        _context(workspace, interaction_mode=InteractionMode.UNATTENDED)
    )
    try:
        payload = _payload(await shell.exec_command(UNREAD, workdir=str(workspace)))
        with pytest.raises(UnsupportedSurfaceError):
            await shell.exec_command(UNREAD, workdir=str(workspace))
    finally:
        current_tool_context.reset(token)

    assert payload["status"] == "command_not_read", payload
    assert (workspace / "build" / "out.o").exists()
    assert _pending() == []


# ── what is remembered ───────────────────────────────────────────────────────


async def test_what_was_sent_back_is_remembered_up_to_a_bound(workspace: Path) -> None:
    for number in range(shell.SENT_BACK_COMMANDS_KEPT + 5):
        payload = _payload(
            await shell.exec_command(f'E="env -i"; $E echo {number}', workdir=str(workspace))
        )
        assert payload["status"] == "command_not_read", payload

    assert shell.sent_back_commands_kept() == shell.SENT_BACK_COMMANDS_KEPT
    # The oldest was dropped: it is sent back again instead of asking.
    oldest = _payload(await shell.exec_command('E="env -i"; $E echo 0', workdir=str(workspace)))
    assert oldest["status"] == "command_not_read", oldest
