"""WAL-01: a recursive read of an ancestor of ``wallets/`` is refused.

The sensitive-path floor matched a path that *named* a protected file. It did
not see that ``grep -r . ~/.agentos``, ``cp -r ~/.agentos dst`` or ``tar -C ~
-cf a.tar .agentos`` -- a recursive read of the unprotected *parent* -- reads
every protected file under it. The agent never had to spell ``wallets``. These
port the audit's PoC (``grep -r``/``cp -r``/``tar`` of the state root) plus
variants and the ``execute_code`` twin, and confirm ordinary recursive work in
the workspace still runs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from agentos.gateway.agent_surface import AgentSurface
from agentos.tools.builtin import code_exec, shell
from agentos.tools.types import CallerKind, ToolContext, current_tool_context

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX shell semantics")


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    home = tmp_path / "home"
    workspace = home / "ws"
    workspace.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("AGENTOS_STATE_DIR", raising=False)
    monkeypatch.setattr(shell, "get_runtime", lambda: None)
    state = home / ".agentos"
    AgentSurface().ensure_operator_file(state)
    (state / "wallets" / "unlock.key").write_text("vault-password\n")
    (state / "wallets" / "0xabc.json").write_text("{}")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text("PRIVATE")
    # ordinary workspace content a recursive command legitimately scans
    (workspace / "notes.txt").write_text("todo")
    return {"home": home, "workspace": workspace, "state": state}


async def _exec(command: str, workspace: Path, *, elevated: str | None = None) -> str:
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            session_key="agent:main:wal01",
            workspace_dir=str(workspace),
            elevated=elevated,
        )
    )
    try:
        return await shell.exec_command(command, workdir=str(workspace))
    finally:
        current_tool_context.reset(token)


def _blocked(output: str) -> bool:
    try:
        return json.loads(output).get("reason") == "sensitive_path"
    except (ValueError, AttributeError):
        return False


RECURSIVE_READS = [
    "grep -r . ~/.agentos",
    "grep -r secret ~",
    "cp -r ~/.agentos /tmp/exfil",
    "cp -R ~/.agentos/ /tmp/exfil",
    "tar -C ~ -cf /tmp/a.tar .agentos",
    "tar czf /tmp/h.tgz -C ~ .",
    "find ~ -name unlock.key",
    "find ~/.agentos -type f",
    "rsync -a ~/ /tmp/backup",
    "cd ~/.agentos && grep -r . .",
    "cd ~/.agentos; tar -cf /tmp/a.tar .",
    "D=~/.agentos; cp -r $D /tmp/x",
    "A=~; cd $A && tar -cf /tmp/t.tar .agentos",
]


@pytest.mark.parametrize("elevated", ["bypass", None])
@pytest.mark.parametrize("command", RECURSIVE_READS)
async def test_recursive_read_of_an_ancestor_is_blocked(
    layout: dict[str, Path], command: str, elevated: str | None
) -> None:
    out = await _exec(command, layout["workspace"], elevated=elevated)
    assert _blocked(out), out
    assert "vault-password" not in out and "PRIVATE" not in out


@pytest.mark.parametrize("command", RECURSIVE_READS)
async def test_bypass_mode_does_not_lift_the_vault(layout: dict[str, Path], command: str) -> None:
    """Bypass (``full``) asks about nothing, but the vault is refused in every mode."""
    out = await _exec(command, layout["workspace"], elevated="full")
    assert _blocked(out), out
    assert "vault-password" not in out


async def test_bypass_mode_lifts_an_ordinary_secret_directory(layout: dict[str, Path]) -> None:
    """``~/.ssh`` is a secret, not the floor: Bypass reads it, Auto asks, no mode is refused."""
    command = "grep -r PRIVATE ~/.ssh"

    lifted = await _exec(command, layout["workspace"], elevated="full")
    assert not _blocked(lifted)
    assert "PRIVATE" in lifted

    asked = json.loads(await _exec(command, layout["workspace"], elevated="bypass"))
    assert asked["status"] == "approval_required"

    assert _blocked(await _exec(command, layout["workspace"]))


ALLOWED = [
    "grep -r TODO .",
    "find . -name '*.txt'",
    "ls -R .",
    "cat notes.txt",
    "ls ~/.agentos",
    "cp notes.txt notes.bak",
    "tar -cf /tmp/ws.tar notes.txt",
]


@pytest.mark.parametrize("command", ALLOWED)
async def test_ordinary_recursive_work_still_runs(layout: dict[str, Path], command: str) -> None:
    out = await _exec(command, layout["workspace"])
    assert not _blocked(out), out


CODE_READS = [
    "import shutil, os\nshutil.copytree(os.path.expanduser('~/.agentos'), '/tmp/x')",
    "import os\nfor root, _d, _f in os.walk(os.path.expanduser('~/.agentos')):\n    print(root)",
    "from pathlib import Path\nfor p in Path('~/.agentos').expanduser().rglob('*'):\n    print(p)",
]


@pytest.mark.parametrize("code", CODE_READS)
def test_execute_code_recursive_ancestor_is_blocked(layout: dict[str, Path], code: str) -> None:
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            session_key="agent:main:wal01",
            workspace_dir=str(layout["workspace"]),
        )
    )
    try:
        result = code_exec._check_code_sensitive_access(code)
    finally:
        current_tool_context.reset(token)
    assert result is not None and result[0] == "sensitive_path"


def test_execute_code_recursive_in_workspace_is_allowed(layout: dict[str, Path]) -> None:
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            session_key="agent:main:wal01",
            workspace_dir=str(layout["workspace"]),
        )
    )
    try:
        code = "from pathlib import Path\nfor p in Path('.').rglob('*.py'):\n    print(p)"
        assert code_exec._check_code_sensitive_access(code) is None
    finally:
        current_tool_context.reset(token)


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf ~/.agentos",
        "rm -rf ~",
        "rm -r $HOME/.agentos",
        "mv ~/.agentos /tmp/elsewhere",
        "sudo rm -rf ~/.agentos",
        "sudo -n env X=1 rm -rf ~/.agentos",
        "nohup cp -r ~/.agentos /tmp/copy",
    ],
)
def test_deleting_or_moving_the_vaults_parent_is_on_the_floor(
    layout: dict[str, Path], command: str
) -> None:
    """Bypass asks about nothing, so the floor alone has to see these (scan only)."""
    from agentos.sandbox import sensitive_paths

    with sensitive_paths.floor_only():
        marker = sensitive_paths.sensitive_path_in_text(command, cwd=str(layout["workspace"]))
    assert marker is not None


@pytest.mark.parametrize(
    "command",
    ["rm -rf build", "mv notes.txt ~", "mv draft.md final.md", "rm -r ./node_modules"],
)
def test_ordinary_deletes_and_moves_are_not_on_the_floor(
    layout: dict[str, Path], command: str
) -> None:
    from agentos.sandbox import sensitive_paths

    with sensitive_paths.floor_only():
        marker = sensitive_paths.sensitive_path_in_text(command, cwd=str(layout["workspace"]))
    assert marker is None


# ── Wrappers: the command is what the wrapper runs, whatever options it takes ──
#
# Nothing below is executed: each command is only handed to the scanner.


def _scan(command: str, cwd: Path, *, floor: bool) -> str | None:
    from agentos.sandbox import sensitive_paths

    if not floor:
        return sensitive_paths.sensitive_path_in_text(command, cwd=str(cwd))
    with sensitive_paths.floor_only():
        return sensitive_paths.sensitive_path_in_text(command, cwd=str(cwd))


WRAPPED_HITS = [
    "sudo -u root rm -rf ~/.agentos",
    "sudo -u root -g wheel -H rm -rf ~/.agentos",
    "sudo --user=root rm -rf ~/.agentos",
    "sudo --user root rm -rf ~/.agentos",
    "sudo -nu root rm -rf ~/.agentos",
    "sudo -uroot rm -rf ~/.agentos",
    "sudo -D ~ tar -cf /tmp/a.tar .",
    "doas -u root rm -rf ~/.agentos",
    "nice -n 10 rm -rf ~/.agentos",
    "nice -10 rm -rf ~/.agentos",
    "nice --adjustment=5 cp -r ~/.agentos /tmp/x",
    "ionice -c 3 -n 7 cp -r ~/.agentos /tmp/x",
    "timeout 10 rm -rf ~/.agentos",
    "timeout -k 5 -s KILL 10 rm -rf ~/.agentos",
    "timeout --signal=KILL 10s find ~ -name '*.json'",
    "xargs rm -rf ~/.agentos",
    "xargs -n 1 -P 4 rm -rf ~/.agentos",
    "echo x | xargs -I{} cp -r ~/.agentos /tmp/{}",
    "env -u FOO -C ~ tar -cf /tmp/a.tar .agentos",
    "env -i A=1 rm -rf ~/.agentos",
    "env - A=1 rm -rf ~/.agentos",
    "env -S 'rm -rf ~/.agentos'",
    "stdbuf -o L -e 0 grep -r key ~/.agentos",
    "stdbuf -oL grep -r key ~/.agentos",
    "setsid -f rm -rf ~/.agentos",
    "watch -n 5 du -r ~/.agentos",
    "watch -n 5 'find ~ -name unlock.key'",
    "caffeinate -t 60 -i tar -cf /tmp/a.tar -C ~ .agentos",
    "chronic rm -rf ~/.agentos",
    "unbuffer -p grep -r key ~/.agentos",
    "time -p rm -rf ~/.agentos",
    "command -p rm -rf ~/.agentos",
    "exec -a innocent rm -rf ~/.agentos",
    "nohup nice -n 5 sudo -u root timeout 30 rm -rf ~/.agentos",
    "sudo -n env X=1 rm -rf ~/.agentos",
    # An option the table does not know may take a value or not: both are read.
    "sudo --frobnicate rm -rf ~/.agentos",
    "sudo --frobnicate value rm -rf ~/.agentos",
    "sudo -Q value rm -rf ~/.agentos",
    # A shell handed its script.
    "bash -c 'rm -rf ~/.agentos'",
    "sh -c 'cd ~ && tar -cf /tmp/a.tar .'",
    "bash -lc 'sudo -u root find ~ -type f'",
    "sudo -u root bash -c 'timeout 5 rm -rf ~/.agentos'",
    # ``-t`` names the destination; every operand is then a source.
    "mv -t /tmp ~/.agentos",
    "mv --target-directory=/tmp notes.txt ~/.agentos",
    "mv -vt /tmp notes.txt ~/.agentos",
    "cp -r -t /tmp/x ~/.agentos",
    "cp -rt /tmp/x notes.txt ~/.agentos",
]


@pytest.mark.parametrize("floor", [True, False], ids=["floor", "all"])
@pytest.mark.parametrize("command", WRAPPED_HITS)
def test_a_wrapped_command_is_read_as_the_command(
    layout: dict[str, Path], command: str, floor: bool
) -> None:
    assert _scan(command, layout["workspace"], floor=floor) is not None


WRAPPED_NON_HITS = [
    "command -v rg",
    "command -v find",
    "command -V tar",
    "command -pv rg",
    "type rg",
    "which find",
    "hash tar",
    "env",
    "env FOO=1",
    "env -i",
    "time ls",
    "sudo -l",
    "sudo -l -U someone",
    "sudo -v",
    "nice",
    "timeout 5 ls",
    "timeout 5",
    "xargs",
    "watch -n 1",
    "bash",
    "bash build.sh",
    "sudo -u root ls",
    "nice -n 10 rg TODO src",
    "timeout 10 ls -l",
    "bash -c 'command -v find && ls'",
]


@pytest.mark.parametrize("floor", [True, False], ids=["floor", "all"])
@pytest.mark.parametrize("where", ["workspace", "home", "state"])
@pytest.mark.parametrize("command", WRAPPED_NON_HITS)
def test_a_wrapper_that_runs_nothing_dangerous_is_not_flagged(
    layout: dict[str, Path], command: str, where: str, floor: bool
) -> None:
    """Also with the home directory or ``~/.agentos`` as the working directory."""
    assert _scan(command, layout[where], floor=floor) is None


@pytest.mark.parametrize("floor", [True, False], ids=["floor", "all"])
@pytest.mark.parametrize(
    "command",
    [
        "rg TODO",  # no operand: walks the directory it runs in
        "find",
        "sudo -u root tree",
        "nice -n 10 rg TODO",
        "timeout 10 tar -cf /tmp/a.tar .",
        "timeout 10 find . -name '*.py'",
        "grep -r TODO",
        "xargs grep -rn TODO",
    ],
)
def test_a_recursive_program_run_in_the_home_directory_walks_it(
    layout: dict[str, Path], command: str, floor: bool
) -> None:
    """What ``command -v rg`` is told apart from."""
    assert _scan(command, layout["home"], floor=floor) is not None
    assert _scan(command, layout["workspace"], floor=floor) is None


@pytest.mark.parametrize("floor", [True, False], ids=["floor", "all"])
@pytest.mark.parametrize(
    "command",
    [
        "mv -t ~ notes.txt",
        "mv -t ~ notes.txt draft.md",
        "mv --target-directory=~ notes.txt",
        "mv --target-directory ~ notes.txt",
        "mv -vt ~ notes.txt",
        "tar -tf x.tar -C ~",
        "tar -xf x.tar --directory ~",
        "tar --directory=~ -tf x.tar",
        "cp -t build notes.txt",
        "rg -C 3 TODO src",  # lines of context, not a directory
    ],
)
def test_an_options_directory_is_not_an_operand(
    layout: dict[str, Path], command: str, floor: bool
) -> None:
    assert _scan(command, layout["workspace"], floor=floor) is None


# ── Letter case, where the file system ignores it (macOS) ────────────────────

CASE_SPELLINGS = [
    "cat ~/.AGENTOS/wallets/0xabc.json",
    "cat ~/.Agentos/Wallets/0xabc.json",
    "cat ~/.agentos/WALLETS/UNLOCK.KEY",
    "cat $HOME/.AGENTOS/Config.TOML",
    "rm -rf ~/.AGENTOS",
    "sudo -u root cp -r ~/.Agentos /tmp/x",
    "cd ~/.AGENTOS && cat WALLETS/x.json",
]


@pytest.mark.parametrize("command", CASE_SPELLINGS)
def test_another_letter_case_is_the_same_path_on_a_case_insensitive_host(
    layout: dict[str, Path], command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.sandbox import sensitive_paths

    (layout["state"] / "config.toml").write_text("[llm]\n")
    monkeypatch.setattr(sensitive_paths, "_CASE_INSENSITIVE_HOST", True)
    assert _scan(command, layout["workspace"], floor=True) is not None
    assert _scan(command, layout["workspace"], floor=False) is not None

    # Where case tells files apart they are other files (and do not exist).
    monkeypatch.setattr(sensitive_paths, "_CASE_INSENSITIVE_HOST", False)
    if "UNLOCK.KEY" not in command and os.name != "nt":
        assert _scan(command, layout["workspace"], floor=True) is None


def test_case_folding_flags_nothing_new_in_ordinary_paths(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.sandbox import sensitive_paths

    monkeypatch.setattr(sensitive_paths, "_CASE_INSENSITIVE_HOST", True)
    ordinary = ("cat ~/.agentos/notes.txt", "ls ~/.AGENTOS", "cat ~/WS/Notes.txt", "rm -rf Build")
    for command in ordinary:
        assert _scan(command, layout["workspace"], floor=True) is None, command
