from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.permission_modes import ActionClass, PermissionMode, classify_command
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, get_runtime, reset_runtime
from agentos.sandbox.intent_cache import get_intent_cache, reset_intent_cache
from agentos.sandbox.types import DenialReason
from agentos.tools.builtin import code_exec, filesystem, shell, shell_policy
from agentos.tools.builtin.code_exec import execute_code
from agentos.tools.builtin.shell_policy import PolicyResult
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolContext,
    ToolError,
    UnsupportedSurfaceError,
    current_tool_context,
)


def _auto_action(command: str) -> ActionClass:
    """What ``exec_command`` passes for *command* under Auto (``bypass``).

    The warnlist's own verdict decides ``warned``, as in ``shell._command_action``:
    a warned command is irreversible, which Auto asks about; anything else that
    can be undone is an ordinary command, which Auto runs.
    """
    warned = bool(shell_policy.check_safe_bin(command).needs_approval)
    return classify_command(command, warned=warned, mode=PermissionMode.AUTO)


@pytest.fixture(autouse=True)
def reset_approval_state(monkeypatch: pytest.MonkeyPatch):
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()
    monkeypatch.setattr(shell, "_sandbox_effectively_off", lambda: True)
    elevate_token = shell._elevate_current_call.set(False)
    token = current_tool_context.set(
        ToolContext(caller_kind=CallerKind.CLI, session_key="agent:main:test")
    )
    yield
    current_tool_context.reset(token)
    shell._elevate_current_call.reset(elevate_token)
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()


@pytest.mark.asyncio
async def test_sandbox_off_forces_prompt_over_global_auto_approve() -> None:
    queue = get_approval_queue()
    queue.set_settings("auto-approve")

    result = await shell._check_exec_approval(
        "exec_command",
        "rm target.txt",
        None,
        "command requires approval",
        None,
        True,
    )

    assert result is not None
    assert result["status"] == "approval_required"
    assert len(queue.list_pending("exec")) == 1


@pytest.mark.asyncio
async def test_auto_asks_before_a_warned_command_and_runs_an_ordinary_one() -> None:
    """Auto (``bypass``): a warned command asks; one the warnlist does not name runs."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.elevated = "bypass"
    assert _auto_action("rm target.txt") is ActionClass.IRREVERSIBLE

    result = await shell._check_exec_approval(
        "exec_command",
        "rm target.txt",
        None,
        "command requires approval",
        None,
        True,
        action=_auto_action("rm target.txt"),
    )

    assert result is not None
    assert result["status"] == "approval_required"
    assert shell._elevate_current_call.get() is False
    assert len(get_approval_queue().list_pending("exec")) == 1

    ordinary = await shell._check_exec_approval(
        "exec_command",
        "touch target.txt",
        None,
        "command requires approval",
        None,
        True,
        action=_auto_action("touch target.txt"),
    )

    assert ordinary is None
    assert shell._elevate_current_call.get() is True
    assert len(get_approval_queue().list_pending("exec")) == 1


@pytest.mark.asyncio
async def test_sandbox_off_forces_prompt_over_cached_intent() -> None:
    get_intent_cache().record("rm target.txt")

    result = await shell._check_exec_approval(
        "exec_command",
        "rm target.txt",
        None,
        "command requires approval",
        None,
        True,
    )

    assert result is not None
    assert result["status"] == "approval_required"
    assert shell._elevate_current_call.get() is False


@pytest.mark.asyncio
async def test_cached_intent_from_another_session_does_not_skip_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The short-circuit returns before the queue is ever asked.

    So an approval leaking across sessions is not merely a stale cache entry —
    it is a delete that runs with no prompt shown anywhere.
    """
    monkeypatch.setattr(shell, "_sandbox_effectively_off", lambda: False)
    get_intent_cache().record("rm target.txt", session_key="agent:main:somebody-else")

    result = await shell._check_exec_approval(
        "exec_command",
        "rm target.txt",
        None,
        "command requires approval",
        None,
        True,
    )

    assert result is not None
    assert result["status"] == "approval_required"
    assert shell._elevate_current_call.get() is False
    assert len(get_approval_queue().list_pending("exec")) == 1


@pytest.mark.asyncio
async def test_cached_intent_from_this_session_still_skips_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The paraphrase short-circuit the cache exists for must keep working."""
    monkeypatch.setattr(shell, "_sandbox_effectively_off", lambda: False)
    ctx = current_tool_context.get()
    assert ctx is not None
    get_intent_cache().record("rm -rf target.txt", session_key=ctx.session_key)

    result = await shell._check_exec_approval(
        "exec_command",
        'shutil.rmtree("target.txt")',
        None,
        "command requires approval",
        None,
        True,
    )

    assert result is None
    assert shell._elevate_current_call.get() is True
    assert get_approval_queue().list_pending("exec") == []


@pytest.mark.asyncio
async def test_elevated_full_remains_explicit_override_when_sandbox_off() -> None:
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.elevated = "full"

    result = await shell._check_exec_approval(
        "exec_command",
        "rm target.txt",
        None,
        "command requires approval",
        None,
        True,
    )

    assert result is None
    assert shell._elevate_current_call.get() is True


def test_audit_command_preserves_long_commands_until_cap() -> None:
    command = "rm " + ("x" * 120)
    assert shell._audit_command(command) == command

    huge = "rm " + ("x" * 5000)
    audited = shell._audit_command(huge)
    assert len(audited) > 80
    assert audited.endswith("...[truncated]")


@pytest.mark.asyncio
async def test_unattended_warnlist_shell_fails_fast_without_pending_exec_approval() -> None:
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    queue = get_approval_queue()

    with pytest.raises(UnsupportedSurfaceError):
        await shell._check_exec_approval(
            "exec_command",
            "rm target.txt",
            None,
            "command requires approval",
            None,
            True,
        )

    assert len(queue.list_pending("exec")) == 0


@pytest.mark.asyncio
async def test_unattended_auto_deny_preserves_policy_denial_without_pending_approval() -> None:
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    queue = get_approval_queue()
    queue.set_settings("auto-deny")

    result = await shell._check_exec_approval(
        "exec_command",
        "rm target.txt",
        None,
        "command requires approval",
        None,
        True,
    )

    assert result is not None
    assert result["status"] == "approval_denied"
    assert len(queue.list_pending("exec")) == 0


@pytest.mark.asyncio
async def test_unattended_destructive_code_exec_fails_fast_without_pending_exec_approval() -> None:
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    queue = get_approval_queue()

    with pytest.raises(UnsupportedSurfaceError):
        await execute_code("import os\nos.remove('target.txt')")

    assert len(queue.list_pending("exec")) == 0


@pytest.mark.asyncio
async def test_unattended_auto_refuses_warnlist_shell_and_bypass_runs_it() -> None:
    """With nobody to ask, Auto (``bypass``) refuses a warned command; Bypass (``full``) runs it."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    queue = get_approval_queue()

    with pytest.raises(UnsupportedSurfaceError):
        await shell._check_exec_approval(
            "exec_command",
            "rm target.txt",
            None,
            "command requires approval",
            None,
            True,
            action=_auto_action("rm target.txt"),
        )

    assert shell._elevate_current_call.get() is False
    assert len(queue.list_pending("exec")) == 0

    ctx.elevated = "full"
    result = await shell._check_exec_approval(
        "exec_command",
        "rm target.txt",
        None,
        "command requires approval",
        None,
        True,
        action=_auto_action("rm target.txt"),
    )

    assert result is None
    assert shell._elevate_current_call.get() is True
    assert len(queue.list_pending("exec")) == 0


@pytest.mark.asyncio
async def test_auto_asks_before_destructive_code_exec() -> None:
    """Auto (``bypass``) runs ordinary code, but code that deletes asks first."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.elevated = "bypass"
    code = "import os\nos.remove('target.txt')"

    pending = json.loads(await execute_code(code))

    assert pending["status"] == "approval_required"
    assert len(get_approval_queue().list_pending("exec")) == 1

    # With nobody to answer, it is refused rather than run.
    ctx.interaction_mode = InteractionMode.UNATTENDED
    with pytest.raises(UnsupportedSurfaceError):
        await execute_code(code)


@pytest.mark.asyncio
async def test_unattended_bypass_mode_allows_destructive_code_exec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bypass (``full``) asks about nothing, deleting code included."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "full"
    ctx.workspace_dir = str(tmp_path)
    target = tmp_path / "target.txt"
    target.write_text("delete me", encoding="utf-8")
    configure_runtime(
        SandboxSettings(sandbox=False, security_grading=False, allow_legacy_mode=True),
        workspace=tmp_path,
    )
    monkeypatch.setattr(
        code_exec,
        "_resolve_python_bin",
        lambda *, sandbox_enabled: sys.executable,
    )

    result = await execute_code("import os\nos.remove('target.txt')")
    payload = json.loads(result)

    assert payload["exit_code"] == 0
    assert not target.exists()
    assert len(get_approval_queue().list_pending("exec")) == 0


@pytest.mark.asyncio
async def test_approved_destructive_code_exec_uses_host_grant_when_sandbox_enabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.workspace_dir = str(tmp_path)
    target = tmp_path / "target.txt"
    target.write_text("delete me", encoding="utf-8")
    configure_runtime(
        SandboxSettings(
            sandbox=True,
            security_grading=True,
            backend="noop",
            allow_legacy_mode=True,
        ),
        workspace=tmp_path,
    )
    monkeypatch.setattr(
        code_exec,
        "_resolve_python_bin",
        lambda *, sandbox_enabled: sys.executable,
    )

    async def fail_sandbox(*args: object, **kwargs: object) -> object:
        raise AssertionError("sandbox backend should not run after approval")

    monkeypatch.setattr(code_exec, "run_under_backend", fail_sandbox)

    code = "import os\nos.remove('target.txt')"
    pending = json.loads(await execute_code(code))
    assert pending["status"] == "approval_required"
    approval_id = str(pending["approval_id"])
    get_approval_queue().resolve(approval_id, approved=True)

    result = await execute_code(code, approval_id=approval_id)
    payload = json.loads(result)

    assert payload["exit_code"] == 0
    assert not target.exists()


@pytest.mark.asyncio
async def test_destructive_code_exec_approval_is_not_truncated(
    tmp_path: Path,
) -> None:
    """Issue #1567: the approval record stored (and shown to the human) must
    contain the full script, not just its first 200 characters. A script
    whose destructive statement lands past that boundary used to present as
    harmless imports/docstring in the approval prompt -- the human approved
    an operation they were never actually shown."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.workspace_dir = str(tmp_path)
    preamble = "# harmless-looking preamble\n" * 10
    assert len(preamble) > 200
    code = preamble + "import os\nos.remove('target.txt')"

    pending = json.loads(await execute_code(code))

    assert pending["status"] == "approval_required"
    approval_id = str(pending["approval_id"])
    entry = get_approval_queue().get(approval_id)
    assert entry.params["command"] == code
    assert "os.remove" in entry.params["command"]


@pytest.mark.asyncio
async def test_approved_background_process_uses_host_grant_when_sandbox_enabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.workspace_dir = str(tmp_path)
    target = tmp_path / "target.txt"
    target.write_text("delete me", encoding="utf-8")
    configure_runtime(
        SandboxSettings(
            sandbox=True,
            security_grading=True,
            backend="noop",
            allow_legacy_mode=True,
        ),
        workspace=tmp_path,
    )

    async def fail_sandbox(*args: object, **kwargs: object) -> object:
        raise AssertionError("sandbox background backend should not run after approval")

    monkeypatch.setattr(shell, "_spawn_sandboxed_background_process", fail_sandbox)
    monkeypatch.setattr(
        shell,
        "check_safe_bin",
        lambda command: PolicyResult(
            allowed=True,
            reason=f"command requires approval: {command}",
            needs_approval=True,
        ),
    )

    import os

    cmd = "del target.txt" if os.name == "nt" else "rm target.txt"
    pending = json.loads(await shell.background_process(cmd, workdir=str(tmp_path)))
    assert pending["status"] == "approval_required"
    approval_id = str(pending["approval_id"])
    get_approval_queue().resolve(approval_id, approved=True)

    result = await shell.background_process(
        cmd,
        workdir=str(tmp_path),
        timeout=5,
        approval_id=approval_id,
    )

    assert "status: running" in result
    session_id = result.splitlines()[0].split("=", 1)[1]
    session = shell._bg_sessions[session_id]
    assert session.collector_task is not None
    await session.collector_task
    assert not target.exists()


@pytest.mark.asyncio
async def test_unattended_bypass_allows_outside_workspace_write(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)

    write_file = filesystem.write_file.__wrapped__.__wrapped__  # type: ignore[attr-defined]
    result = await write_file(str(outside), "ok")

    assert result.startswith("Written 2 bytes to ")
    assert outside.read_text(encoding="utf-8") == "ok"
    assert len(get_approval_queue().list_pending("exec")) == 0


@pytest.mark.asyncio
async def test_workspace_lockdown_blocks_outside_workspace_write_even_with_bypass(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    write_file = filesystem.write_file.__wrapped__.__wrapped__  # type: ignore[attr-defined]
    with pytest.raises(ToolError, match="workspace lockdown"):
        await write_file(str(outside), "ok")

    assert not outside.exists()
    assert len(get_approval_queue().list_pending("exec")) == 0


@pytest.mark.asyncio
async def test_workspace_lockdown_allows_configured_scratch_dir(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    scratch = tmp_path / "scratch"
    workspace.mkdir()
    scratch.mkdir()
    target = scratch / "debug.py"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.scratch_dir = str(scratch)  # type: ignore[attr-defined]
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    write_file = filesystem.write_file.__wrapped__.__wrapped__  # type: ignore[attr-defined]
    result = await write_file(str(target), "print('ok')")

    assert result.startswith("Written 11 bytes to ")
    assert target.read_text(encoding="utf-8") == "print('ok')"


@pytest.mark.asyncio
async def test_workspace_write_deny_globs_block_file_write(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "blocked" / "generated.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_write_deny_globs = ["blocked/**"]  # type: ignore[attr-defined]

    write_file = filesystem.write_file.__wrapped__.__wrapped__  # type: ignore[attr-defined]
    with pytest.raises(ToolError, match="workspace write deny policy"):
        await write_file(str(target), "nope")

    assert not target.exists()
    assert len(get_approval_queue().list_pending("exec")) == 0


def test_tool_definitions_include_scratch_guidance_when_configured(tmp_path: Path) -> None:
    from agentos.tools.registry import get_default_registry

    scratch = tmp_path / "scratch"
    ctx = ToolContext(scratch_dir=str(scratch))

    tools = get_default_registry().to_tool_definitions(ctx)
    descriptions = {tool.name: tool.description for tool in tools}

    assert str(scratch) in descriptions["exec_command"]
    assert str(scratch) in descriptions["write_file"]


@pytest.mark.asyncio
async def test_workspace_lockdown_blocks_obvious_outside_shell_redirection(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        f"echo ok > {outside}",
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_lockdown"


@pytest.mark.parametrize(
    "command",
    [
        "echo malicious>/etc/passwd",
        "echo malicious>>/etc/passwd",
        "cmd 2>/etc/leak.txt",
        "cmd 1>>/etc/leak.txt",
        "cmd 10>/etc/leak.txt",
        ">&/etc/both.txt",
        "cmd &>/etc/both.txt",
        "cmd &>>/etc/both.txt",
        "cmd >|/etc/clobber.txt",
        "cat<input>/etc/out.txt",
        "cmd 2>&1 >/etc/out.txt",
    ],
)
def test_shell_write_targets_detects_redirection_without_whitespace(command: str) -> None:
    assert [target for target in shell._shell_write_targets(command) if target.startswith("/etc/")]


@pytest.mark.parametrize(
    "command",
    [
        "cmd 2>&1",
        "cmd >&2",
        "cmd 2>&-",
        "cmd 2>&1 | grep x",
        "ls -la",
        "grep -R needle src",
    ],
)
def test_shell_write_targets_ignores_descriptor_duplication(command: str) -> None:
    assert shell._shell_write_targets(command) == []


@pytest.mark.parametrize(
    "command",
    [
        "echo x|tee /etc/passwd",
        "echo x|tee -a /etc/passwd",
        "echo x;tee /etc/passwd",
        "echo x | tee /etc/passwd",
        "tee --append /etc/passwd",
        "tee --output-error=warn /etc/passwd",
        "tee -a -i /etc/passwd",
        "echo x | /usr/bin/tee /etc/passwd",
    ],
)
def test_shell_write_targets_detects_tee_without_whitespace_or_short_options(
    command: str,
) -> None:
    assert "/etc/passwd" in shell._shell_write_targets(command)


@pytest.mark.parametrize(
    "command",
    [
        "mytee /etc/passwd",
        "notee /etc/passwd",
        "committee /etc/passwd",
        "echo tee",
    ],
)
def test_shell_write_targets_ignores_words_ending_in_tee(command: str) -> None:
    assert shell._shell_write_targets(command) == []


# --- #1230: quoted write targets containing spaces -------------------------
#
# A quoted path with a space matched neither pattern, so ``_shell_write_targets``
# returned ``[]`` and every lockdown / deny-glob check below iterated an empty
# list and allowed the write.


@pytest.mark.parametrize(
    "template",
    [
        'echo ok > "{target}"',
        "echo ok > '{target}'",
        'echo ok>"{target}"',
        'echo ok >> "{target}"',
        'echo ok 2> "{target}"',
        'echo ok &> "{target}"',
        '>&"{target}"',
    ],
)
def test_shell_write_targets_detects_quoted_redirection_targets_with_spaces(
    template: str,
) -> None:
    target = "/tmp/my custom folder/outside.txt"
    assert shell._shell_write_targets(template.format(target=target)) == [target]


@pytest.mark.parametrize(
    "template",
    [
        'echo ok | tee "{target}"',
        "echo ok | tee '{target}'",
        'echo ok|tee "{target}"',
        'echo ok | tee -a "{target}"',
        'echo ok | tee --append "{target}"',
        'echo ok | tee --output-error=warn "{target}"',
        'echo ok | /usr/bin/tee "{target}"',
    ],
)
def test_shell_write_targets_detects_quoted_tee_targets_with_spaces(template: str) -> None:
    target = "/tmp/my custom folder/outside.txt"
    assert shell._shell_write_targets(template.format(target=target)) == [target]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("""echo ok > "/tmp/John's Notes/out.txt\"""", "/tmp/John's Notes/out.txt"),
        ("""echo ok | tee "/tmp/John's Notes/out.txt\"""", "/tmp/John's Notes/out.txt"),
        ("""echo ok > '/tmp/say "hi"/out.txt'""", '/tmp/say "hi"/out.txt'),
        ("""echo ok | tee '/tmp/say "hi"/out.txt'""", '/tmp/say "hi"/out.txt'),
    ],
)
def test_shell_write_targets_detects_quoted_targets_holding_the_other_quote(
    command: str,
    expected: str,
) -> None:
    """Only the *matching* quote ends a quoted target.

    ``~/John's Notes`` is an ordinary directory name on macOS and Windows, and a
    body that excluded both quote characters would leave exactly the reported
    fail-open in place for it: the closing ``"`` is never reached, the bare
    alternative cannot start on a quote, and the parser reports no target at all.
    """
    assert shell._shell_write_targets(command) == [expected]


@pytest.mark.parametrize(
    "command",
    [
        'echo ok > "AT&T report.txt"',
        'echo ok | tee "AT&T report.txt"',
    ],
)
def test_shell_write_targets_quoted_target_survives_the_fd_dup_prepass(command: str) -> None:
    """``_FD_DUP_PATTERN`` runs first; a quoted ``&`` must not be blanked out."""
    assert shell._shell_write_targets(command) == ["AT&T report.txt"]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # Bash redirects to the first word and passes the rest to the command:
        # ``echo ok > /tmp/John Doe/out.txt`` writes ``/tmp/John``. Truncating at
        # whitespace is correct for a bare target and must stay that way.
        ("echo ok > /tmp/John Doe/out.txt", ["/tmp/John"]),
        ("echo ok > /tmp/.env extra", ["/tmp/.env"]),
        ("echo ok > out.txt # note", ["out.txt"]),
        ("echo ok > out.txt 2>/dev/null", ["out.txt"]),
        ("echo ok | tee reports/o.txt;whoami", ["reports/o.txt"]),
        ("cat > out.txt <<'EOF'", ["out.txt"]),
        ("echo ok 2>&1", []),
        ("echo ok >&2", []),
        ("echo x|mytee foo.txt", []),
    ],
)
def test_shell_write_targets_leaves_unquoted_targets_unchanged(
    command: str,
    expected: list[str],
) -> None:
    """Pins the bare-target class to the behaviour it has on ``main``.

    The quoted body is the only thing #1230 changes. A bare target that swallowed
    whitespace would mis-model the shell *and* fail open: ``> reports/out.txt
    2>/dev/null`` would resolve as one long path that matches no deny glob.
    """
    assert shell._shell_write_targets(command) == expected


@pytest.mark.parametrize(
    "command",
    [
        "pip install requests > /dev/null",
        "pip install requests 2>/dev/null",
        "pip install requests &>/dev/null",
        "pip install requests > /dev/null 2>&1",
        "pip install requests >/dev/null 2>&1",
        "echo hi | tee /dev/null",
        "echo hi | tee -a /dev/null",
        "make build >/dev/null; make test >/dev/null",
        "dir > nul",
        "dir >> nul",
        "dir >nul",
        "python app.py 2> NUL",
        "python app.py 2>nul",
        "cmd 2>&1 > nul",
        "echo hi | tee nul",
    ],
)
def test_shell_write_targets_ignores_the_null_sink(command: str) -> None:
    """Discarding output is not a write. ``/dev/null`` and Windows ``nul`` are
    not under any lockdown root, so counting them as write targets refused a large
    share of ordinary commands under workspace lockdown."""
    assert shell._shell_write_targets(command) == []


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("cmd > out.txt 2>/dev/null", ["out.txt"]),
        ("cmd 2>/dev/null > /etc/passwd", ["/etc/passwd"]),
        ("cmd 2>/dev/null | tee /etc/passwd", ["/etc/passwd"]),
        ("cmd >/dev/null | tee -a out.log", ["out.log"]),
    ],
)
def test_shell_write_targets_keeps_real_targets_beside_a_null_sink(
    command: str,
    expected: list[str],
) -> None:
    """The null sink is dropped without over-stripping: a real target in the
    same command still has to be reported."""
    assert shell._shell_write_targets(command) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "printf hi > /dev/null",
        "printf hi 2>/dev/null",
        "printf hi &>/dev/null",
        "printf hi > /dev/null 2>&1",
        "echo hi | tee /dev/null",
        "printf hi > nul",
        "printf hi 2> NUL",
    ],
)
async def test_workspace_lockdown_allows_null_sink_redirections(
    tmp_path: Path,
    command: str,
) -> None:
    """The commands are ones the warnlist does not name, so under Auto the
    lockdown is the only thing that could stop them."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        command,
        str(workspace),
        "command requires approval",
        None,
        False,
        action=_auto_action(command),
    )

    assert result is None or result.get("reason") != "workspace_lockdown"


@pytest.mark.asyncio
async def test_workspace_lockdown_still_blocks_a_real_target_beside_a_null_sink(
    tmp_path: Path,
) -> None:
    """Guards the other direction: dropping the null sink must not smuggle a
    genuine out-of-workspace write past the lockdown."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        f'echo ok > "{outside}" 2>/dev/null',
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_lockdown"
    assert result["target"] == str(outside)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "template",
    [
        'echo ok>"{target}"',
        'echo ok>>"{target}"',
        'echo ok 2>"{target}"',
        '>&"{target}"',
        'echo ok &>"{target}"',
        'cat<in>"{target}"',
    ],
)
async def test_workspace_lockdown_blocks_redirection_without_whitespace(
    tmp_path: Path,
    template: str,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        template.format(target=outside),
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_lockdown"
    assert result["resolved_path"] == str(outside)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "template",
    [
        'echo ok|tee "{target}"',
        'echo ok|tee -a "{target}"',
        'echo ok | tee --append "{target}"',
        'echo ok | tee --output-error=warn "{target}"',
    ],
)
async def test_workspace_lockdown_blocks_tee_without_whitespace_or_long_options(
    tmp_path: Path,
    template: str,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        template.format(target=outside),
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_lockdown"
    assert result["resolved_path"] == str(outside)


@pytest.mark.asyncio
async def test_workspace_write_deny_globs_block_tee_without_whitespace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_write_deny_globs = ["reports/*.txt"]  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        "echo ok|tee --append reports/out.txt",
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_write_deny"
    assert result["matched_pattern"] == "reports/*.txt"


# --- #1230: the block decision, one layer past the parser -------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "template",
    [
        'echo ok > "{target}"',
        "echo ok > '{target}'",
        'echo ok >> "{target}"',
        'echo ok | tee "{target}"',
        "echo ok | tee -a '{target}'",
    ],
)
async def test_workspace_lockdown_blocks_quoted_targets_with_spaces(
    tmp_path: Path,
    template: str,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside_dir = tmp_path / "my custom folder"
    outside_dir.mkdir()
    outside = outside_dir / "outside.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        template.format(target=outside),
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_lockdown"
    assert result["target"] == str(outside)
    assert result["resolved_path"] == str(outside)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        'echo ok > "reports/my report.txt"',
        "echo ok > 'reports/my report.txt'",
        'echo ok | tee --append "reports/my report.txt"',
    ],
)
async def test_workspace_write_deny_globs_block_quoted_targets_with_spaces(
    tmp_path: Path,
    command: str,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_write_deny_globs = ["reports/*.txt"]  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        command,
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_write_deny"
    assert result["matched_pattern"] == "reports/*.txt"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "echo ok > reports/out.txt 2>/dev/null",
        "echo ok > reports/out.txt extra",
        "echo ok > reports/out.txt # note",
        "echo ok|tee --append reports/out.txt;whoami",
    ],
)
async def test_workspace_write_deny_globs_block_bare_target_with_a_trailing_token(
    tmp_path: Path,
    command: str,
) -> None:
    """A bare target followed by another token must stay blocked.

    This is the regression the quoted fix has to avoid re-opening: if the bare
    body swallowed whitespace, the target would resolve to
    ``reports/out.txt 2>/dev/null`` — one path that matches no deny glob — and
    ordinary, non-adversarial shell would slip past the check.
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_write_deny_globs = ["reports/*.txt"]  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        command,
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_write_deny"
    assert result["matched_pattern"] == "reports/*.txt"


@pytest.mark.asyncio
async def test_workspace_lockdown_allows_tee_inside_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        "echo ok|tee -a out.txt",
        str(workspace),
        "command requires approval",
        None,
        False,
        action=_auto_action("echo ok|tee -a out.txt"),
    )

    assert result is None


@pytest.mark.asyncio
async def test_workspace_lockdown_allows_descriptor_duplication_inside_workspace(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_lockdown = True  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        "echo ok>out.txt 2>&1",
        str(workspace),
        "command requires approval",
        None,
        False,
        action=_auto_action("echo ok>out.txt 2>&1"),
    )

    assert result is None


@pytest.mark.asyncio
async def test_workspace_write_deny_globs_block_shell_redirection(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_write_deny_globs = ["reports/*.txt"]  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        "echo ok > reports/out.txt",
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_write_deny"


@pytest.mark.asyncio
async def test_workspace_write_deny_globs_block_redirection_without_whitespace(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_write_deny_globs = ["reports/*.txt"]  # type: ignore[attr-defined]

    result = await shell._check_exec_approval(
        "exec_command",
        "echo ok>reports/out.txt",
        str(workspace),
        "command requires approval",
        None,
        False,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "workspace_write_deny"
    assert result["matched_pattern"] == "reports/*.txt"


@pytest.mark.asyncio
async def test_workspace_write_deny_globs_block_direct_shell_command(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "reports" / "out.txt"
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.elevated = "bypass"
    ctx.workspace_dir = str(workspace)
    ctx.workspace_write_deny_globs = ["reports/*.txt"]  # type: ignore[attr-defined]

    result = await shell.exec_command("echo ok > reports/out.txt", workdir=str(workspace))

    payload = json.loads(result)
    assert payload["status"] == "blocked"
    assert payload["reason"] == "workspace_write_deny"
    assert not target.exists()


@pytest.mark.asyncio
async def test_auto_asks_about_a_secret_target_and_still_refuses_the_vault() -> None:
    """Auto (``bypass``) used to hard-block ``~/.ssh``; now the owner is asked.

    AgentOS's own vault stays refused: no mode opens it. The action passed is
    the ordinary ``command`` Auto would run: the secret target is what asks.
    """
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.elevated = "bypass"

    asked = await shell._check_exec_approval(
        "exec_command",
        "rm ~/.ssh/id_rsa",
        None,
        "command requires approval",
        None,
        True,
        action=ActionClass.COMMAND,
    )

    assert asked is not None
    assert asked["status"] == "approval_required"
    assert shell._elevate_current_call.get() is False
    assert len(get_approval_queue().list_pending("exec")) == 1

    refused = await shell._check_exec_approval(
        "exec_command",
        "rm ~/.agentos/wallets/unlock.key",
        None,
        "command requires approval",
        None,
        True,
        action=ActionClass.COMMAND,
    )

    assert refused is not None
    assert refused["status"] == "blocked"
    assert refused["reason"] == "sensitive_path"
    assert shell._elevate_current_call.get() is False
    assert len(get_approval_queue().list_pending("exec")) == 1


@pytest.mark.asyncio
async def test_a_turn_the_owner_did_not_start_is_refused_a_secret_target() -> None:
    result = await shell._check_exec_approval(
        "exec_command",
        "rm ~/.ssh/id_rsa",
        None,
        "command requires approval",
        None,
        True,
    )

    assert result is not None
    assert result["status"] == "blocked"
    assert result["reason"] == "sensitive_path"
    assert shell._elevate_current_call.get() is False
    assert get_approval_queue().list_pending("exec") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "rm ~/.agentos/wallets/unlock.key",
        "rm -rf ~/.agentos/wallets",
        "rm ~/.agentos/operator.secret",
        "rm -rf /",
    ],
)
async def test_bypass_mode_is_still_refused_the_floor(command: str) -> None:
    """Bypass (``full``) lifts ordinary secrets, not AgentOS's own vault or ``/``."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.elevated = "full"

    lifted = await shell._check_exec_approval(
        "exec_command", "rm ~/.ssh/id_rsa", None, "command requires approval", None, True
    )
    assert lifted is None

    shell._elevate_current_call.set(False)
    refused = await shell._check_exec_approval(
        "exec_command", command, None, "command requires approval", None, True
    )

    assert refused is not None, command
    assert refused["status"] == "blocked"
    assert refused["reason"] == "sensitive_path"
    assert shell._elevate_current_call.get() is False


@pytest.mark.asyncio
async def test_auto_cron_is_refused_a_warned_command_and_bypass_cron_runs_it() -> None:
    """A job stored as Auto (``bypass``) is refused a warned command at once, with
    nothing queued: nobody answers a job. Only a job stored as Bypass (``full``)
    runs it."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.caller_kind = CallerKind.CRON
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.session_key = "cron:lp-check:run:1"
    ctx.elevated = "bypass"
    queue = get_approval_queue()

    with pytest.raises(UnsupportedSurfaceError, match="this run is unattended"):
        await shell._check_exec_approval(
            "exec_command",
            "rm target.txt",
            None,
            "command requires approval",
            None,
            True,
            action=_auto_action("rm target.txt"),
        )

    assert shell._elevate_current_call.get() is False
    assert queue.list_pending("exec") == []

    ctx.elevated = "full"
    result = await shell._check_exec_approval(
        "exec_command",
        "rm target.txt",
        None,
        "command requires approval",
        None,
        True,
        action=_auto_action("rm target.txt"),
    )

    assert result is None
    assert shell._elevate_current_call.get() is True
    assert queue.list_pending("exec") == []


@pytest.mark.asyncio
async def test_auto_cron_is_refused_a_secret_and_the_vault() -> None:
    """Auto (``bypass``) is not Bypass: a job clobbering ``~/.ssh`` is refused.

    Auto would ask about it, and nobody answers a job, so it is refused at once
    instead of waiting in the queue; AgentOS's own vault is blocked outright.
    """
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.caller_kind = CallerKind.CRON
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.session_key = "cron:lp-check:run:1"
    ctx.elevated = "bypass"
    queue = get_approval_queue()

    with pytest.raises(UnsupportedSurfaceError, match="this run is unattended"):
        await shell._check_exec_approval(
            "exec_command",
            "rm ~/.ssh/id_rsa",
            None,
            "command requires approval",
            None,
            True,
            action=ActionClass.COMMAND,
        )

    assert queue.list_pending("exec") == []

    refused = await shell._check_exec_approval(
        "exec_command",
        "rm ~/.agentos/wallets/unlock.key",
        None,
        "command requires approval",
        None,
        True,
        action=ActionClass.COMMAND,
    )

    assert refused is not None
    assert refused["status"] == "blocked"
    assert refused["reason"] == "sensitive_path"
    assert queue.list_pending("exec") == []


@pytest.mark.asyncio
async def test_unelevated_cron_still_fails_fast_on_a_warned_command() -> None:
    """Without the opt-in, a cron turn cannot silently park on an approval
    queue nobody is watching — it dies immediately instead."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.caller_kind = CallerKind.CRON
    ctx.interaction_mode = InteractionMode.UNATTENDED
    ctx.session_key = "cron:lp-check:run:1"
    queue = get_approval_queue()

    with pytest.raises(UnsupportedSurfaceError):
        await shell._check_exec_approval(
            "exec_command",
            "rm target.txt",
            None,
            "command requires approval",
            None,
            True,
        )

    assert len(queue.list_pending("exec")) == 0


@pytest.mark.asyncio
async def test_bypass_does_not_override_safe_bin_hard_denies() -> None:
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.elevated = "bypass"

    with pytest.raises(ToolError, match="command blocked by policy"):
        await shell.exec_command("Clear-Disk")


@pytest.mark.asyncio
async def test_root_wipe_is_hard_blocked_at_the_exec_approval_boundary() -> None:
    """Issue #563 at the real entry point: ``rm -rf /`` must never reach the
    approval prompt, and ``/elevated bypass`` must not lift the floor."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.elevated = "bypass"

    for command in ("rm -rf /", "rm -rf /*", "rm /tmp/ok && rm -rf /"):
        result = await shell._check_exec_approval(
            "exec_command",
            command,
            None,
            "command requires approval",
            None,
            True,
        )

        assert result is not None, command
        assert result["status"] == "blocked"
        assert result["reason"] == "sensitive_path"
        assert result["sensitive_path"] == "/"


@pytest.mark.asyncio
async def test_relative_delete_target_resolves_against_workdir_at_the_exec_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #1579 at the real entry point: ``exec_command`` passes both the
    workspace and the resolved workdir, which was exactly the case where the
    workdir got discarded. ``rm -rf .aws/config`` run from ``$HOME`` is a secret
    target (refused for a turn the owner did not start, asked under Auto), and
    a relative delete inside the workspace is not."""
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    workspace = tmp_path / "workspace"
    (workspace / "packages" / "app").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.workspace_dir = str(workspace)

    blocked = await shell._check_exec_approval(
        "exec_command",
        "rm -rf .aws/config",
        str(home),
        "command requires approval",
        None,
        False,
    )
    assert blocked is not None
    assert blocked["status"] == "blocked"
    assert blocked["reason"] == "sensitive_path"
    assert blocked["sensitive_path"] == "~/.aws"

    # Auto: the owner is asked about the secret even for an ordinary command.
    ctx.elevated = "bypass"
    asked = await shell._check_exec_approval(
        "exec_command",
        "rm .aws/config",
        str(home),
        "command requires approval",
        None,
        False,
        action=ActionClass.COMMAND,
    )
    assert asked is not None
    assert asked["status"] == "approval_required"

    # The same shape of command inside the workspace names no secret.
    allowed = await shell._check_exec_approval(
        "exec_command",
        "rm build/out.o",
        str(workspace / "packages" / "app"),
        "command requires approval",
        None,
        False,
        action=ActionClass.COMMAND,
    )
    assert allowed is None

    # Bypass lifts both.
    ctx.elevated = "full"
    for command, workdir in (
        ("rm -rf .aws/config", home),
        ("rm -rf build", workspace / "packages" / "app"),
    ):
        lifted = await shell._check_exec_approval(
            "exec_command", command, str(workdir), "command requires approval", None, False
        )
        assert lifted is None, command


def test_sandbox_request_for_resolves_relative_workdir(tmp_path: Path) -> None:
    """Relative workdir in _sandbox_request_for must resolve against workspace (#1562)."""
    ws = tmp_path / "ws"
    ws.mkdir()
    sub = ws / "subfolder"
    sub.mkdir()

    configure_runtime(SandboxSettings(sandbox=False), workspace=ws)
    token = current_tool_context.set(
        ToolContext(workspace_dir=str(ws), session_key="agent:main:test")
    )
    try:
        built = shell._sandbox_request_for("exec_command", "echo test", "subfolder")
        assert built is not None
        req, _, session_id = built
        assert req.cwd == sub.resolve()
        assert session_id == "agent:main:test"
    finally:
        current_tool_context.reset(token)


def test_sandbox_request_for_populates_env_and_matches_fingerprint(tmp_path: Path) -> None:
    """_sandbox_request_for must include execution environment for fingerprinting (#1562)."""
    from agentos.sandbox.governance import action_fingerprint

    ws = tmp_path / "ws"
    ws.mkdir()

    configure_runtime(SandboxSettings(sandbox=False), workspace=ws)
    token = current_tool_context.set(
        ToolContext(workspace_dir=str(ws), session_key="agent:main:test")
    )
    try:
        custom_env = {"FOO": "bar"}
        built = shell._sandbox_request_for("exec_command", "echo test", None, env=custom_env)
        assert built is not None
        req, _, _ = built
        assert "PATH" in req.env
        assert req.env.get("FOO") == "bar"

        # Fingerprint must be consistent and include PATH
        fp = action_fingerprint(req)
        assert len(fp) == 32
    finally:
        current_tool_context.reset(token)


@pytest.mark.asyncio
async def test_inline_web_approval_timeout_returns_pending_and_no_ledger_denial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #1563: inline browser approval timeout must return approval_pending
    and NOT record a HUMAN_REJECTED denial into the sandbox audit ledger."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.caller_kind = CallerKind.WEB
    ctx.workspace_dir = str(tmp_path)
    session_id = ctx.session_key or "default"

    configure_runtime(
        SandboxSettings(
            sandbox=True,
            security_grading=True,
            backend="noop",
            allow_legacy_mode=True,
        ),
        workspace=tmp_path,
    )
    runtime = get_runtime()
    assert runtime is not None

    monkeypatch.setattr(shell, "_APPROVAL_RETRY_WAIT_SECONDS", 0.05)
    if sys.platform == "win32":
        monkeypatch.setattr(
            shell_policy,
            "_policy",
            shell_policy.SafeBinPolicy(denylist=[], allowlist=[], warnlist=[r"\brm\b"]),
        )

    cmd = "rm target.txt"
    target = tmp_path / "target.txt"
    target.write_text("keep me", encoding="utf-8")

    res_json = await shell.exec_command(cmd)
    res = json.loads(res_json)

    assert res["status"] == "approval_pending"
    assert "Approval is still pending" in res["message"]
    approval_id = res["approval_id"]
    assert approval_id

    # The entry remains unresolved in the queue
    queue = get_approval_queue()
    entry = queue.get(approval_id)
    assert entry.resolved is False
    assert entry.approved is False

    # The sandbox audit ledger recorded NO denial (operator did not reject)
    assert await runtime.ledger.count_session(session_id) == 0
    _, last_reason = await runtime.ledger.last_denial(session_id)
    assert last_reason is None

    # Later operator approval still works and is consumed
    queue.resolve(approval_id, True)
    assert queue.get(approval_id).resolved is True
    assert queue.get(approval_id).approved is True

    # The retry carries the same resolved workdir exec_command requested with.
    approval_granted = await shell._check_exec_approval(
        "exec_command",
        cmd,
        str(tmp_path.resolve()),
        "warning",
        approval_id=approval_id,
        background=False,
    )
    assert approval_granted is None
    assert shell._elevate_current_call.get() is True
    assert queue.get(approval_id).consumed is True

    # Ledger still has 0 denials after approval
    assert await runtime.ledger.count_session(session_id) == 0


@pytest.mark.asyncio
async def test_inline_web_approval_explicit_denial_records_human_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit operator rejection during inline browser approval returns approval_denied
    and records exactly ONE DenialReason.HUMAN_REJECTED in the audit ledger."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.caller_kind = CallerKind.WEB
    ctx.workspace_dir = str(tmp_path)
    session_id = ctx.session_key or "default"

    configure_runtime(
        SandboxSettings(
            sandbox=True,
            security_grading=True,
            backend="noop",
            allow_legacy_mode=True,
        ),
        workspace=tmp_path,
    )
    runtime = get_runtime()
    assert runtime is not None

    monkeypatch.setattr(shell, "_APPROVAL_RETRY_WAIT_SECONDS", 0.5)
    if sys.platform == "win32":
        monkeypatch.setattr(
            shell_policy,
            "_policy",
            shell_policy.SafeBinPolicy(denylist=[], allowlist=[], warnlist=[r"\brm\b"]),
        )

    cmd = "rm target.txt"
    target = tmp_path / "target.txt"
    target.write_text("keep me", encoding="utf-8")

    async def deny_shortly():
        queue = get_approval_queue()
        for _ in range(50):
            pending = queue.list_pending("exec")
            if pending:
                queue.resolve(pending[0]["id"], False)
                return
            await asyncio.sleep(0.01)

    deny_task = asyncio.create_task(deny_shortly())
    res_json = await shell.exec_command(cmd)
    await deny_task
    res = json.loads(res_json)

    assert res["status"] == "approval_denied"
    assert "Approval was denied" in res["message"]

    # Exactly one HUMAN_REJECTED denial recorded in the audit ledger
    assert await runtime.ledger.count_session(session_id) == 1
    _, last_reason = await runtime.ledger.last_denial(session_id)
    assert last_reason == DenialReason.HUMAN_REJECTED


@pytest.mark.asyncio
async def test_retry_approval_timeout_returns_pending_and_no_ledger_denial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #1563/#1568: retry branch waiting for approval decision returns
    approval_pending on timeout and does NOT record a denial in the ledger."""
    ctx = current_tool_context.get()
    assert ctx is not None
    ctx.caller_kind = CallerKind.CLI
    ctx.workspace_dir = str(tmp_path)
    session_id = ctx.session_key or "default"

    configure_runtime(
        SandboxSettings(
            sandbox=True,
            security_grading=True,
            backend="noop",
            allow_legacy_mode=True,
        ),
        workspace=tmp_path,
    )
    runtime = get_runtime()
    assert runtime is not None

    monkeypatch.setattr(shell, "_APPROVAL_RETRY_WAIT_SECONDS", 0.05)
    if sys.platform == "win32":
        monkeypatch.setattr(
            shell_policy,
            "_policy",
            shell_policy.SafeBinPolicy(denylist=[], allowlist=[], warnlist=[r"\brm\b"]),
        )

    cmd = "rm target.txt"

    # CLI caller: initial call returns approval_required without inline waiting
    res_json = await shell.exec_command(cmd)
    res = json.loads(res_json)
    assert res["status"] == "approval_required"
    approval_id = res["approval_id"]

    # Retry call with approval_id: waits inline on the retry branch
    retry_json = await shell.exec_command(cmd, approval_id=approval_id)
    retry_res = json.loads(retry_json)

    assert retry_res["status"] == "approval_pending"
    assert "Approval is still pending" in retry_res["message"]
    assert await runtime.ledger.count_session(session_id) == 0

    entry = get_approval_queue().get(approval_id)
    assert entry.resolved is False
    assert entry.approved is False


@pytest.mark.asyncio
async def test_web_inline_approvals_of_one_batch_are_all_requested_at_once() -> None:
    """Two exec calls in one batch on the Web UI: both prompts are pending together.

    exec is ``exclusive`` and, on the Web UI, waits for its approval inside the
    tool call. Holding the exclusive slot during that wait used to keep the
    second call from even asking until the operator answered the first.
    """
    from agentos.engine.tool_batch import ToolBatchExecutor, registry_spec_lookup
    from agentos.engine.types import ToolCall, ToolResult

    queue = get_approval_queue()
    current_tool_context.set(
        ToolContext(caller_kind=CallerKind.WEB, session_key="agent:main:webchat:batch")
    )

    async def execute(call: ToolCall) -> ToolResult:
        outcome = await shell._check_exec_approval(
            "exec_command",
            call.arguments["command"],
            None,
            "command requires approval",
            None,
            False,
        )
        return ToolResult(
            tool_use_id=call.tool_use_id,
            tool_name=call.tool_name,
            content="approved" if outcome is None else json.dumps(outcome),
        )

    async def project(result: ToolResult, *, tool_call: ToolCall | None = None) -> ToolResult:
        return result

    loop = asyncio.get_running_loop()
    executor = ToolBatchExecutor(
        execute=execute,
        project=project,
        timeout_for=lambda _call: 30.0,
        # exec's real spec: exclusive, and early_approval so it may ask ahead.
        spec_for=registry_spec_lookup(None),
        deadline=loop.time() + 30.0,
        iteration_timeout=30.0,
    )
    calls = [
        ToolCall(tool_use_id=f"t{i}", tool_name="exec_command", arguments={"command": cmd})
        for i, cmd in enumerate(["rm a.txt", "rm b.txt"])
    ]
    consumer = asyncio.create_task(_drain_batch(executor, calls))

    for _ in range(400):
        if len(queue.list_pending("exec")) == 2:
            break
        await asyncio.sleep(0.005)
    pending = queue.list_pending("exec")
    assert len(pending) == 2, "the second exec never asked while the first waited"

    for entry in pending:
        queue.resolve(entry["id"], True)
    await asyncio.wait_for(consumer, timeout=5.0)

    assert [o.result.content for o in executor.outcomes] == ["approved", "approved"]


async def _drain_batch(executor, calls) -> None:
    async for _event in executor.run(calls):
        pass


def test_shell_tools_declare_early_approval() -> None:
    from agentos.tools.registry import get_default_registry

    registry = get_default_registry()
    for name in ("exec_command", "background_process"):
        registered = registry.get(name)
        assert registered is not None
        assert registered.spec.concurrency == "exclusive"
        assert registered.spec.early_approval is True


@pytest.mark.asyncio
async def test_exec_command_waits_for_its_batch_turn_before_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``early_approval`` lets the batch start exec ahead of earlier calls; it must
    not run its command until they have finished."""

    order: list[str] = []

    async def fake_turn() -> None:
        order.append("turn")

    async def fake_run(*args: object, **kwargs: object) -> str:
        order.append("run")
        return "ran"

    monkeypatch.setattr(shell, "wait_for_batch_turn", fake_turn)
    monkeypatch.setattr(shell, "_run_exec_subprocess", fake_run)
    monkeypatch.setattr(
        shell,
        "check_safe_bin",
        lambda command: PolicyResult(allowed=True, reason="", needs_approval=False),
    )

    assert await shell.exec_command("echo hi") == "ran"
    assert order == ["turn", "run"]
