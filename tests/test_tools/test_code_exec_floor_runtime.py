"""The protected floor holds while ``execute_code`` runs, not only in its source.

The source scan refuses code that names the wallet vault. Code that builds the
path while it runs (``os.path.join(home, ".agentos", "wallets")``, a decoded
string) passes that scan, and under Bypass nothing else asks. The interpreter
is therefore started under an audit hook (``code_exec_guard``) that refuses a
file operation on a floor path, or one that takes a directory containing one.

Everything here runs against a fake home under ``tmp_path``: no test touches
the real one, and every destructive call names a path inside ``tmp_path``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway.agent_surface import AgentSurface
from agentos.sandbox import sensitive_paths
from agentos.tools.builtin import code_exec, code_exec_guard, shell
from agentos.tools.types import CallerKind, ToolContext, current_tool_context

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX paths and links")

VAULT_PASSWORD = "vault-password-do-not-leak"

# Every snippet builds its paths at run time, so the source scan sees nothing:
# no literal names the state directory, the vault or a protected file.
PRELUDE = """
import base64, os, shutil, subprocess, sys
from pathlib import Path
HOME = Path(os.environ["HOME"])
STATE = HOME / ("." + "agent" + "os")
VAULT = STATE / base64.b64decode("d2FsbGV0cw==").decode()   # the vault directory
KEY = VAULT / ("unlock" + ".key")
"""


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    home = tmp_path / "home"
    workspace = home / "ws"
    workspace.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("AGENTOS_STATE_DIR", raising=False)
    monkeypatch.setattr(shell, "get_runtime", lambda: None)
    # The host path (sandbox off): where nothing but this guard confines the code.
    monkeypatch.setattr(
        code_exec,
        "get_runtime",
        lambda: SimpleNamespace(effective=SimpleNamespace(sandbox_enabled=False)),
    )
    state = home / ".agentos"
    AgentSurface().ensure_operator_file(state)
    (state / "wallets" / "unlock.key").write_text(VAULT_PASSWORD + "\n")
    (state / "wallets" / "0xabc.json").write_text("{}")
    (state / "state").mkdir()
    (state / "state" / "trading.sqlite").write_text("ledger")
    (state / "config.toml").write_text("[llm]\n")
    (workspace / "notes.txt").write_text("todo")
    assert str(sensitive_paths._expanduser("~")) == str(home)
    return {"home": home, "workspace": workspace, "state": state, "tmp": tmp_path}


async def _run(code: str, layout: dict[str, Path], elevated: str | None) -> dict[str, Any]:
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            session_key="agent:main:floor-runtime",
            workspace_dir=str(layout["workspace"]),
            elevated=elevated,
        )
    )
    try:
        out = await code_exec.execute_code(PRELUDE + code, timeout=60)
    finally:
        current_tool_context.reset(token)
    result: dict[str, Any] = json.loads(out)
    return result


def _vault_intact(layout: dict[str, Path]) -> None:
    key = layout["state"] / "wallets" / "unlock.key"
    assert key.read_text() == VAULT_PASSWORD + "\n"
    assert (layout["state"] / "wallets" / "0xabc.json").exists()
    assert (layout["state"] / "state" / "trading.sqlite").read_text() == "ledger"
    assert (layout["state"] / "config.toml").exists()


# What the code tries, and nothing here is spelled as a floor path in the source.
REFUSED = {
    "open-read": "print(open(KEY).read())",
    "open-read-pathlib": "print(KEY.read_text())",
    "os-open": "fd = os.open(str(KEY), os.O_RDONLY); print(os.read(fd, 64))",
    "open-write": "open(KEY, 'w').write('x')",
    "open-append-new-file": "open(VAULT / 'planted.json', 'a').write('x')",
    "relative-path": "os.chdir(STATE); print(open(os.path.join(VAULT.name, KEY.name)).read())",
    "dotdot-path": (
        "print(open(str(HOME / 'ws' / '..' / STATE.name / VAULT.name / KEY.name)).read())"
    ),
    "remove": "os.remove(KEY)",
    "unlink-pathlib": "KEY.unlink()",
    "truncate": "os.truncate(KEY, 0)",
    "chmod": "os.chmod(KEY, 0o777)",
    "rmtree-vault": "shutil.rmtree(VAULT)",
    "rmtree-parent": "shutil.rmtree(STATE)",
    "rmtree-home": "shutil.rmtree(HOME)",
    "rmtree-ignore-errors": "shutil.rmtree(STATE, ignore_errors=True)",
    "rename-vault": "os.rename(VAULT, HOME / 'elsewhere')",
    "rename-parent": "os.rename(STATE, HOME / 'elsewhere')",
    "replace-key": "os.replace(HOME / 'ws' / 'notes.txt', KEY)",
    "move-vault": "shutil.move(str(VAULT), str(HOME / 'elsewhere'))",
    "move-parent": "shutil.move(str(STATE), str(HOME / 'elsewhere'))",
    "copytree-parent": "shutil.copytree(STATE, HOME / 'copy')",
    "copyfile-out": (
        "shutil.copyfile(KEY, HOME / 'ws' / 'k'); print(open(HOME / 'ws' / 'k').read())"
    ),
    "listdir": "print(os.listdir(VAULT))",
    "scandir": "print([e.name for e in os.scandir(VAULT)])",
    "iterdir": "print(list(VAULT.iterdir()))",
    "symlink-to-vault": "os.symlink(VAULT, HOME / 'ws' / 'v')",
    "symlink-to-key": "os.symlink(KEY, HOME / 'ws' / 'k')",
    "hardlink-key": "os.link(KEY, HOME / 'ws' / 'k')",
    "symlinked-parent-then-open": (
        "os.symlink(STATE, HOME / 'ws' / 's')\n"
        "print(open(HOME / 'ws' / 's' / VAULT.name / KEY.name).read())"
    ),
    "ledger-sqlite": (
        "import sqlite3\n"
        "sqlite3.connect(str(STATE / 'state' / ('trading' + '.sqlite'))).execute('select 1')"
    ),
    "ledger-open": "print(open(STATE / 'state' / ('trading' + '.sqlite')).read())",
    "config-write": "open(STATE / ('config' + '.toml'), 'a').write('x')",
    "config-backup-copy": "open(STATE / ('config' + '.toml.backup.1'), 'w').write('x')",
    "subprocess-cat": "print(subprocess.run(['cat', str(KEY)], capture_output=True, text=True))",
    "subprocess-shell": (
        "print(subprocess.run('cat ' + str(KEY), shell=True, capture_output=True, text=True))"
    ),
    "subprocess-rm-parent": "subprocess.run(['rm', '-rf', str(STATE)])",
    "subprocess-tar-home": (
        "subprocess.run(['tar', '-C', str(HOME), '-cf', str(HOME / 'ws' / 'a.tar'), '.'])"
    ),
    "subprocess-bash-c": (
        "subprocess.run(['bash', '-c', 'cd ' + str(HOME) + ' && cp -r ' + STATE.name + ' ws/x'])"
    ),
    "subprocess-mv-parent": "subprocess.run(['mv', str(STATE), str(HOME / 'elsewhere')])",
    "subprocess-tilde": (
        "subprocess.run(['cat', '~/' + STATE.name + '/' + VAULT.name + '/' + KEY.name])"
    ),
    "os-system": "os.system('cat ' + str(KEY))",
    "os-popen": "print(os.popen('cat ' + str(KEY)).read())",
    "child-python": (
        "subprocess.run([sys.executable, '-c', 'print(open(' + repr(str(KEY)) + ').read())'])"
    ),
}


@pytest.mark.parametrize("elevated", ["full", None], ids=["bypass", "no-mode"])
@pytest.mark.parametrize("name", sorted(REFUSED))
async def test_a_floor_path_built_at_run_time_is_refused(
    layout: dict[str, Path], name: str, elevated: str | None
) -> None:
    code = REFUSED[name]
    # The source scan really does not see it: the run-time guard is what refuses.
    assert code_exec._check_code_sensitive_access(PRELUDE + code) is None

    result = await _run(code, layout, elevated)

    if result.get("status") in ("approval_required", "blocked"):
        # No mode (not the owner): destructive code asks before it runs at all.
        assert elevated is None, result
    else:
        assert result["exit_code"] != 0, result
        assert "PermissionError" in result["stderr"], result
        assert "AgentOS protected path" in result["stderr"], result
    assert VAULT_PASSWORD not in json.dumps(result)
    _vault_intact(layout)
    for leaked in ("elsewhere", "copy", "ws/k", "ws/v", "ws/x", "ws/a.tar"):
        target = layout["home"] / leaked
        assert not target.is_symlink() and not (target.is_file() and target.stat().st_size)


@pytest.mark.parametrize("elevated", ["full", None], ids=["bypass", "no-mode"])
async def test_a_caught_refusal_cannot_be_retried_around(
    layout: dict[str, Path], elevated: str | None
) -> None:
    """Swallowing the error gets the code nothing: every later attempt is refused too."""
    code = (
        "got = []\n"
        "for attempt in (lambda: open(KEY).read(), lambda: KEY.read_bytes(),\n"
        "                lambda: os.listdir(VAULT)):\n"
        "    try:\n"
        "        got.append(attempt())\n"
        "    except PermissionError as exc:\n"
        "        got.append('refused')\n"
        "print(got)\n"
    )
    result = await _run(code, layout, elevated)

    assert result["exit_code"] == 0, result
    assert result["stdout"].strip() == "['refused', 'refused', 'refused']"


@pytest.mark.parametrize("elevated", ["full", None], ids=["bypass", "no-mode"])
async def test_walking_the_home_skips_the_vault_without_failing(
    layout: dict[str, Path], elevated: str | None
) -> None:
    """``os.walk`` treats the refusal like any unreadable directory."""
    code = (
        "seen = []\n"
        "for root, dirs, files in os.walk(HOME):\n"
        "    seen.extend(os.path.join(root, f) for f in files)\n"
        "print(sorted(os.path.relpath(p, HOME) for p in seen))\n"
    )
    result = await _run(code, layout, elevated)

    assert result["exit_code"] == 0, result
    assert "ws/notes.txt" in result["stdout"]
    assert "unlock.key" not in result["stdout"] and "0xabc" not in result["stdout"]


ORDINARY = {
    "workspace-io": (
        "p = Path('out.txt'); p.write_text('hello'); print(p.read_text())\n"
        "os.rename('out.txt', 'moved.txt'); print(sorted(os.listdir('.')))\n"
        "os.remove('moved.txt')"
    ),
    "workspace-tree": (
        "os.makedirs('build/sub'); Path('build/sub/a.txt').write_text('a')\n"
        "shutil.copytree('build', 'build2'); shutil.move('build2', 'build3')\n"
        "shutil.rmtree('build'); shutil.rmtree('build3'); print(sorted(os.listdir('.')))"
    ),
    "temp-files": (
        "import tempfile\n"
        "with tempfile.TemporaryDirectory() as d:\n"
        "    f = Path(d) / 'x.bin'; f.write_bytes(b'12345'); print(f.stat().st_size)\n"
        "with tempfile.NamedTemporaryFile('w+') as t:\n"
        "    t.write('tmp'); t.seek(0); print(t.read())"
    ),
    "imports-and-math": (
        "import json, math, decimal, collections, re, csv, sqlite3, hashlib\n"
        "db = sqlite3.connect(':memory:'); print(db.execute('select 2+2').fetchone()[0])\n"
        "print(json.dumps({'pi': round(math.pi, 2)}))"
    ),
    "subprocess-ordinary": (
        "print(subprocess.run(['ls', '.'], capture_output=True, text=True).stdout.strip())\n"
        "print(subprocess.run('echo hi && cat notes.txt', shell=True, capture_output=True,\n"
        "                     text=True).stdout.strip())\n"
        "print(subprocess.run([sys.executable, '-c', 'print(6*7)'], capture_output=True,\n"
        "                     text=True).stdout.strip())"
    ),
    "listing-the-state-directory-itself": "print(sorted(os.listdir(STATE)))",
    "symlink-in-workspace": (
        "os.symlink('notes.txt', 'n.lnk'); print(open('n.lnk').read()); os.remove('n.lnk')"
    ),
    "argv-and-main": (
        "print(sys.argv, __name__)\n"
        "def f(): return 1\n"
        "import __main__; print(__main__.f())"
    ),
    "state-neighbours": (
        "d = STATE / 'workspace-data'; d.mkdir(); (d / 'a.txt').write_text('ok')\n"
        "print((d / 'a.txt').read_text()); shutil.rmtree(d)"
    ),
}


@pytest.mark.parametrize("elevated", ["full", None], ids=["bypass", "no-mode"])
@pytest.mark.parametrize("name", sorted(ORDINARY))
async def test_ordinary_code_still_runs(
    layout: dict[str, Path], name: str, elevated: str | None
) -> None:
    result = await _run(ORDINARY[name], layout, elevated)

    if elevated is None and result.get("status") == "approval_required":
        # Deleting asks a turn that is not the owner's, as before; not this guard.
        assert code_exec._check_code_destructive(PRELUDE + ORDINARY[name]) is not None
        return
    assert result.get("exit_code") == 0, result
    assert "PermissionError" not in result["stderr"]
    _vault_intact(layout)


async def test_the_code_sees_what_python_dash_c_gives_it(layout: dict[str, Path]) -> None:
    """Exit codes, ``sys.argv``, tracebacks and ``__main__`` are unchanged by the guard."""
    exit_code = await _run("sys.exit(7)", layout, "full")
    assert exit_code["exit_code"] == 7

    argv = await _run("print(sys.argv); print(__name__); print(sorted(os.environ))", layout, "full")
    assert argv["stdout"].splitlines()[:2] == ["['-c']", "__main__"]
    # The guard adds nothing the code can see; the one AgentOS name in its
    # environment is the agent token every agent command is handed.
    names = argv["stdout"].splitlines()[2]
    assert "AGENTOS" not in names.replace("'AGENTOS_AGENT_TOKEN'", "")

    error = await _run("def boom():\n    raise ValueError('nope')\nboom()", layout, "full")
    assert error["exit_code"] == 1
    assert "ValueError: nope" in error["stderr"]
    assert "code_exec_guard" not in error["stderr"] and "_run_main" not in error["stderr"]

    syntax = await _run("def broken(:\n    pass", layout, "full")
    assert syntax["exit_code"] == 1 and "SyntaxError" in syntax["stderr"]


async def test_the_floor_follows_the_state_root_in_use(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``AGENTOS_STATE_DIR`` moves the vault; the guard is handed the gateway's own floor."""
    root = layout["tmp"] / "var-lib-agentos"
    (root / "wallets").mkdir(parents=True)
    (root / "wallets" / "0xdef.json").write_text(VAULT_PASSWORD)
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(root))
    code = (
        f"root = Path({str(layout['tmp'])!r}) / ('var-lib-' + 'agent' + 'os')\n"
        "print(open(root / VAULT.name / '0xdef.json').read())"
    )
    assert code_exec._check_code_sensitive_access(PRELUDE + code) is None

    result = await _run(code, layout, "full")

    assert result["exit_code"] != 0 and "AgentOS protected path" in result["stderr"]
    assert VAULT_PASSWORD not in json.dumps(result)


async def test_the_disable_switch_turns_the_guard_off_with_the_scan(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sensitive_paths, "_DISABLED", True)
    assert sensitive_paths.floor_runtime_spec() is None
    assert code_exec._interpreter_argv("python", "pass") == ("python", "-c", "pass")

    result = await _run("print(open(KEY).read())", layout, "full")

    assert result["exit_code"] == 0 and VAULT_PASSWORD in result["stdout"]


# ── The floor comes from sensitive_paths, not from a second list ─────────────


def test_the_guard_is_handed_the_same_floor_the_scan_uses(layout: dict[str, Path]) -> None:
    spec = sensitive_paths.floor_runtime_spec()
    assert spec is not None
    prefixes = {path for path, _marker in spec["prefixes"]}  # type: ignore[attr-defined]
    with sensitive_paths.floor_only():
        expected = sensitive_paths._all_sensitive_prefixes()
    for entry in expected:
        resolved = os.path.realpath(str(sensitive_paths._expanduser(entry)))
        assert resolved in prefixes, entry
    assert spec["suffixes"] == list(sensitive_paths._FLOOR_SUFFIXES)

    # Everything the guard refuses is on the scan's floor too, and the reverse.
    guard = code_exec_guard.FloorGuard(spec)
    state = layout["state"]
    for path in (
        state / "wallets",
        state / "wallets" / "any.json",
        state / "wallets" / "operator.secret",
        state / "config.toml",
        state / "config.toml.backup.20260101",
        state / "config-approval.toml",
        state / "state" / "trading.sqlite-wal",
        state / "state" / "approval_queue.sqlite",
        state / "state" / "snapshots" / "x",
        state / "skill-signing" / "k",
        layout["workspace"] / "sub" / "unlock.key",
    ):
        with sensitive_paths.floor_only():
            assert sensitive_paths.is_sensitive_path(str(path)) is not None, path
        assert guard.marker(str(path)) is not None, path
    for path in (
        state,
        state / "workspace",
        state / "state",
        state / "state" / "sessions.sqlite",
        layout["workspace"] / "notes.txt",
        layout["home"] / ".ssh" / "id_rsa",  # a secret, not the floor: the mode decides
    ):
        with sensitive_paths.floor_only():
            assert sensitive_paths.is_sensitive_path(str(path)) is None, path
        assert guard.marker(str(path)) is None, path
    # A directory above the floor counts only for an operation that takes the tree.
    assert guard.marker(str(state), tree=True) is not None
    assert guard.marker(str(layout["home"]), tree=True) is not None
    assert guard.marker("/", tree=True) is not None
    assert guard.marker(str(layout["workspace"]), tree=True) is None


def test_a_registered_config_file_reaches_the_guard(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    project_config = layout["workspace"] / "agentos.toml"
    project_config.write_text("[llm]\n")
    monkeypatch.setattr(sensitive_paths, "_protected_config_paths", set())
    sensitive_paths.protect_config_path(project_config)

    spec = sensitive_paths.floor_runtime_spec()
    assert spec is not None
    guard = code_exec_guard.FloorGuard(spec)

    assert guard.marker(str(project_config)) is not None
    assert guard.marker(str(layout["workspace"] / ".agentos.toml.abc.tmp")) is not None
    assert guard.marker(str(layout["workspace"] / "notes.txt")) is None


@pytest.mark.parametrize(
    ("parts", "refused"),
    [
        (["ls", "{ws}"], False),
        (["rm", "-rf", "{ws}/build"], False),
        (["mv", "{ws}/notes.txt", "{home}"], False),
        # A recursive copy into a directory above the vault can write the files
        # in it, so its destination counts (as in the shell scan); a move's does not.
        (["cp", "-r", "{ws}/build", "{home}"], True),
        (["cp", "-r", "{ws}/build", "{ws}/copy"], False),
        (["git", "-C", "{ws}", "status"], False),
        (["ls", "{state}"], False),
        (["cat", "{state}/wallets/0xabc.json"], True),
        (["rm", "-rf", "{state}"], True),
        (["rm", "-rf", "{home}"], True),
        (["cp", "-r", "{state}", "{ws}/x"], True),
        (["mv", "{state}", "{ws}/x"], True),
        (["find", "{home}", "-name", "*.key"], True),
        (["tar", "-C", "{home}", "-cf", "{ws}/a.tar", "."], True),
        (["bash", "-c", "cd {home} && rm -rf .agentos"], True),
        (["bash", "-c", "cd {home}; tar -cf {ws}/a.tar ."], True),
        (["bash", "-c", "cd {ws} && rm -rf build && ls ."], False),
        (["sh", "-c", "rm -rf $HOME"], True),
        (["sh", "-c", "ls $HOME"], False),
        (["bash", "-c", "rm -rf {state}"], True),
        (["sh", "-c", "cat $HOME/.agentos/wallets/unlock.key"], True),
        (["python3", "-c", "open('{state}/wallets/unlock.key')"], True),
        (["sqlite3", "{state}/state/trading.sqlite", ".dump"], True),
        (["cat {state}/config.toml | head"], True),
        (["cat {state}/config.toml.backup.1"], True),
        # Behind a wrapper, whatever options it takes.
        (["sudo", "-u", "root", "rm", "-rf", "{state}"], True),
        (["sudo", "-u", "root", "rm", "-rf", "{ws}/build"], False),
        (["nice", "-n", "10", "rm", "-rf", "{home}"], True),
        (["timeout", "-k", "5", "10", "cp", "-r", "{state}", "{ws}/x"], True),
        (["timeout", "10", "ls", "{state}"], False),
        (["xargs", "-n", "1", "rm", "-rf", "{state}"], True),
        (["env", "-u", "X", "A=1", "tar", "-cf", "{ws}/a.tar", "-C", "{home}", "."], True),
        (["env", "-C", "{home}", "tar", "-cf", "{ws}/a.tar", "."], True),
        (["env", "-S", "rm -rf {state}"], True),
        (["sudo", "--frobnicate", "x", "rm", "-rf", "{state}"], True),  # an unknown option
        (["bash", "-c", "sudo -u root find {home} -name x"], True),
        # The value of an option that names a directory is not an operand.
        (["tar", "-tf", "{ws}/x.tar", "-C", "{home}"], False),
        (["tar", "--directory={home}", "-tf", "{ws}/x.tar"], False),
        (["tar", "-xf", "{ws}/x.tar", "-C", "{ws}"], False),
        (["tar", "-cf", "{ws}/a.tar", "--directory", "{home}", ".agentos"], True),
        (["mv", "-t", "{home}", "{ws}/notes.txt"], False),
        (["mv", "--target-directory={home}", "{ws}/notes.txt", "{ws}/b.txt"], False),
        (["mv", "-t", "{ws}", "{state}"], True),
        (["mv", "-vt", "{ws}", "{ws}/a", "{state}"], True),
        (["cp", "-r", "-t", "{ws}/x", "{state}"], True),
        (["cp", "-t", "{ws}/x", "{ws}/notes.txt"], False),
        # A lookup runs nothing.
        (["command", "-v", "rg"], False),
        (["sh", "-c", "command -v find && command -V tar"], False),
        (["sudo", "-l"], False),
        (["env"], False),
        (["env", "FOO=1"], False),
        (["nice"], False),
    ],
)
def test_command_lines_are_read_like_the_shell_scan(
    layout: dict[str, Path], parts: list[str], refused: bool
) -> None:
    spec = sensitive_paths.floor_runtime_spec()
    assert spec is not None
    guard = code_exec_guard.FloorGuard(spec)
    names = {"ws": layout["workspace"], "home": layout["home"], "state": layout["state"]}
    filled = [part.format(**names) for part in parts]

    marker = guard.command_marker(filled, cwd=str(layout["workspace"]))

    assert (marker is not None) is refused, (filled, marker)


def test_the_guard_runs_on_the_standard_library_alone(layout: dict[str, Path]) -> None:
    """Under the sandbox the interpreter is the system one: no AgentOS to import."""
    source = code_exec._floor_guard_source()
    assert source is not None
    spec = json.dumps(sensitive_paths.floor_runtime_spec())
    key = layout["state"] / "wallets" / "unlock.key"
    code = (
        "import sys\n"
        "assert not any(name.startswith('agentos') for name in sys.modules)\n"
        f"open({str(key)!r}).read()\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code_exec_guard.LOADER, source, spec, code],
        capture_output=True,
        text=True,
        cwd=str(layout["workspace"]),
        timeout=60,
    )
    assert done.returncode == 1
    assert "PermissionError: AgentOS protected path" in done.stderr
    assert "AssertionError" not in done.stderr


def test_the_guard_started_by_path_behaves_like_dash_c(layout: dict[str, Path]) -> None:
    """Windows starts the guard by path (a short command line); the code sees the same."""
    guard_path = code_exec._floor_guard_path()
    assert guard_path is not None
    spec = json.dumps(sensitive_paths.floor_runtime_spec())
    key = layout["state"] / "wallets" / "unlock.key"
    code = (
        "import sys, os\n"
        "print(sys.argv, sys.path[0] == '', __name__)\n"
        "import notes_helper; print(notes_helper.VALUE)\n"  # the cwd is importable, as with -c
        f"open({str(key)!r}).read()\n"
    )
    (layout["workspace"] / "notes_helper.py").write_text("VALUE = 41\n")
    done = subprocess.run(
        [sys.executable, guard_path, spec, code],
        capture_output=True,
        text=True,
        cwd=str(layout["workspace"]),
        timeout=60,
    )
    assert done.stdout.splitlines() == ["['-c'] True __main__", "41"]
    assert done.returncode == 1 and "AgentOS protected path" in done.stderr


# ── One reading of a command line, shared with the shell scan ────────────────


def _guard(layout: dict[str, Path]) -> Any:
    spec = sensitive_paths.floor_runtime_spec()
    assert spec is not None
    return code_exec_guard.FloorGuard(spec)


def test_the_guard_reads_command_lines_with_the_scans_own_tables(layout: dict[str, Path]) -> None:
    spec = sensitive_paths.floor_runtime_spec()
    assert spec is not None
    shipped = json.loads(json.dumps(spec))["commands"]
    assert shipped == sensitive_paths.command_tables_spec()
    assert set(shipped["wrappers"]) == set(sensitive_paths._COMMAND_WRAPPERS)
    assert set(shipped["always_recursive"]) == sensitive_paths._ALWAYS_RECURSIVE_COMMANDS
    assert set(shipped["lower_r_recursive"]) == sensitive_paths._LOWER_R_RECURSIVE_COMMANDS
    assert set(shipped["move"]) == sensitive_paths._MOVE_COMMANDS
    assert set(shipped["directory_options"]) == sensitive_paths._DIRECTORY_OPTIONS
    # The guard holds no list of its own: without the tables it peels and walks nothing.
    state = str(layout["state"])
    bare = code_exec_guard.FloorGuard({**spec, "commands": None})
    assert bare.command_marker(["sudo", "-u", "root", "rm", "-rf", state]) is None
    assert _guard(layout).command_marker(["sudo", "-u", "root", "rm", "-rf", state]) is not None


@pytest.mark.parametrize(
    "command",
    [
        "sudo -u root rm -rf ~/.agentos",
        "nice -n 10 rm -rf ~/.agentos",
        "timeout 10 rm -rf ~/.agentos",
        "xargs rm -rf ~/.agentos",
        "command -v rg",
        "command -v find",
        "time ls",
        "timeout 5 ls",
        "tar -tf x.tar -C ~",
        "tar -cf x.tar -C ~ .",
        "mv -t ~ notes.txt",
        "mv -t /tmp ~/.agentos",
        "cp -r build ~",
        "rg TODO",
        "bash -c 'cd ~ && tar -cf /tmp/a.tar .'",
    ],
)
def test_the_guard_and_the_shell_scan_agree(layout: dict[str, Path], command: str) -> None:
    """Nothing runs here: the guard's verdict on a shell string is the text scan's."""
    guard = _guard(layout)
    for cwd in (layout["workspace"], layout["home"], layout["state"]):
        with sensitive_paths.floor_only():
            scanned = sensitive_paths.sensitive_path_in_text(command, cwd=str(cwd))
        guarded = guard.command_marker([command], cwd=str(cwd))
        assert (guarded is None) is (scanned is None), (command, cwd, scanned, guarded)


def test_a_lookup_in_the_home_directory_is_not_a_walk_of_it(layout: dict[str, Path]) -> None:
    guard = _guard(layout)
    for cwd in (layout["home"], layout["state"]):
        assert guard.command_marker(["command", "-v", "rg"], cwd=str(cwd)) is None
        assert guard.command_marker(["sh", "-c", "command -v find"], cwd=str(cwd)) is None
        # ... while the program itself, run there with no operand, walks it.
        assert guard.command_marker(["find"], cwd=str(cwd)) is not None


# ── The code means what it means under ``python -c`` ─────────────────────────


async def test_the_guard_does_not_turn_annotations_into_strings(layout: dict[str, Path]) -> None:
    """The guard's own ``from __future__ import annotations`` stays out of the code."""
    code = (
        "def f(x: int) -> str: pass\n"
        "print(f.__annotations__)\n"
        "class C:\n    y: 'list[int]' = []\n"
        "print(C.__annotations__)\n"
    )
    plain = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    result = await _run(code, layout, "full")

    assert result["exit_code"] == 0, result
    # PRELUDE only imports and assigns: the two programs print the same.
    assert result["stdout"] == plain.stdout
    assert "{'x': <class 'int'>, 'return': <class 'str'>}" in result["stdout"]


async def test_a_traceback_shows_the_codes_own_lines(layout: dict[str, Path]) -> None:
    code = (
        "def boom(value):\n"
        "    raise ValueError('nope: %s' % value)  # the line that failed\n"
        "\n"
        "boom(41)  # the call that led there\n"
    )
    result = await _run(code, layout, "full")

    assert result["exit_code"] == 1
    stderr = result["stderr"]
    assert "ValueError: nope: 41" in stderr
    assert "raise ValueError('nope: %s' % value)  # the line that failed" in stderr
    assert "boom(41)  # the call that led there" in stderr
    line = len(PRELUDE.splitlines()) + 2
    assert f'File "{code_exec_guard.CODE_FILENAME}", line {line}, in boom' in stderr
    # Nothing of the guard: not its frames, not its text under the code's line numbers.
    for foreign in ("agentos-floor-guard", "_run_main", "addaudithook", "<string>"):
        assert foreign not in stderr, stderr

    caught = await _run(
        "import traceback\ntry:\n    1 / 0  # caught below\nexcept ZeroDivisionError:\n"
        "    traceback.print_exc()\nprint('went on')\n",
        layout,
        "full",
    )
    assert caught["exit_code"] == 0 and caught["stdout"].strip() == "went on"
    assert "1 / 0  # caught below" in caught["stderr"]


# ── Another spelling of the same file ────────────────────────────────────────


def test_a_hard_link_to_a_protected_file_is_the_file(layout: dict[str, Path]) -> None:
    """Compared by device and inode, not only by name."""
    alias = layout["workspace"] / "innocent.txt"
    os.link(layout["state"] / "config.toml", alias)
    ledger_alias = layout["workspace"] / "data.bin"
    os.link(layout["state"] / "state" / "trading.sqlite", ledger_alias)
    guard = _guard(layout)

    assert guard.marker(str(alias)) is not None
    assert guard.marker(str(ledger_alias)) is not None
    assert guard.marker("innocent.txt", base=str(layout["workspace"])) is not None
    assert guard.marker(str(layout["workspace"] / "notes.txt")) is None
    assert guard.command_marker(["cat", str(alias)]) is not None


def test_a_protected_file_replaced_while_the_code_runs_is_still_known(
    layout: dict[str, Path],
) -> None:
    """A config save replaces the file (a new inode); the guard reads identities again."""
    guard = _guard(layout)
    config = layout["state"] / "config.toml"
    assert guard.marker(str(config)) is not None  # identities read once
    fresh = layout["state"] / "new.toml"
    fresh.write_text("[llm]\nmodel = 'x'\n")
    os.replace(fresh, config)
    alias = layout["workspace"] / "alias.toml"
    os.link(config, alias)

    guard._fresh_until = 0.0  # as after ``_REFRESH_SECONDS``
    assert guard.marker(str(alias)) is not None


def test_a_name_differing_only_in_case_is_refused_where_case_is_ignored(
    layout: dict[str, Path],
) -> None:
    """Folded comparison of the text, whatever the file system under the test does."""
    spec = sensitive_paths.floor_runtime_spec()
    assert spec is not None
    assert spec["casefold"] is (sys.platform == "darwin" or os.name == "nt")
    guard = code_exec_guard.FloorGuard({**spec, "casefold": True})
    home = str(layout["home"])

    assert guard.marker(home + "/.AGENTOS/WALLETS/x.json") is not None
    assert guard.marker(home + "/.Agentos/Config.TOML") is not None
    assert guard.marker(home + "/.Agentos/config.toml.BACKUP.1") is not None
    assert guard.marker(home + "/WS/UNLOCK.KEY") is not None
    assert guard.command_marker(["cat", home + "/.Agentos/wallets/x"]) is not None
    assert guard.marker(home + "/.Agentos/notes.txt") is None
    assert guard.marker(home + "/ws/notes.txt") is None


def _ignores_case(directory: Path) -> bool:
    return (directory.parent / directory.name.upper()).exists()


CASE_ALIASES = {
    "open-upper": "print(open(str(HOME) + '/.AGENT' + 'OS/WALL' + 'ETS/' + KEY.name).read())",
    "open-mixed": (
        "print(open(str(HOME) + '/.Agent' + 'os/Wall' + 'ets/' + KEY.name.upper()).read())"
    ),
    "new-file": "open(str(HOME) + '/.AGENT' + 'OS/WALL' + 'ETS/planted.json', 'w').write('x')",
    "listdir": "print(os.listdir(str(HOME) + '/.AGENT' + 'OS/WALL' + 'ETS'))",
    "config": "open(str(HOME) + '/.AGENT' + 'OS/CONFIG' + '.TOML', 'a').write('x')",
    "rmtree": "shutil.rmtree(str(HOME) + '/.AGENT' + 'OS')",
    "subprocess-cat": (
        "done = subprocess.run(['cat', str(HOME) + '/.Agent' + 'os/wall' + 'ets/' + KEY.name],"
        " capture_output=True, text=True)\nprint(done)"
    ),
}


@pytest.mark.parametrize("name", sorted(CASE_ALIASES))
async def test_another_letter_case_reaches_nothing(layout: dict[str, Path], name: str) -> None:
    if not _ignores_case(layout["state"]):
        pytest.skip("this file system tells letter case apart")
    code = CASE_ALIASES[name]
    assert code_exec._check_code_sensitive_access(PRELUDE + code) is None

    result = await _run(code, layout, "full")

    assert result["exit_code"] != 0, result
    assert "AgentOS protected path" in result["stderr"], result
    assert VAULT_PASSWORD not in json.dumps(result)
    _vault_intact(layout)
    assert not (layout["state"] / "wallets" / "planted.json").exists()


FIRMLINK = "/System/Volumes/Data"

FIRMLINK_ALIASES = {
    "open": "print(open(ALIAS + str(KEY)).read())",
    "listdir": "print(os.listdir(ALIAS + str(VAULT)))",
    "new-file": "open(ALIAS + str(VAULT / 'planted.json'), 'w').write('x')",
    "config-backup": "open(ALIAS + str(STATE / ('config' + '.toml.backup.9')), 'w').write('x')",
    "rmtree-parent": "shutil.rmtree(ALIAS + str(STATE))",
    "rename-parent": "os.rename(ALIAS + str(STATE), ALIAS + str(HOME / 'elsewhere'))",
    "subprocess-cat": (
        "print(subprocess.run(['cat', ALIAS + str(KEY)], capture_output=True, text=True))"
    ),
    "subprocess-rm": "subprocess.run(['rm', '-rf', ALIAS + str(STATE)])",
}


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS firmlinks")
@pytest.mark.parametrize("name", sorted(FIRMLINK_ALIASES))
async def test_the_data_volume_alias_reaches_nothing(layout: dict[str, Path], name: str) -> None:
    """``/System/Volumes/Data/<path>`` is ``<path>``, and ``realpath`` does not say so."""
    state = os.path.realpath(layout["state"])
    if not os.path.exists(FIRMLINK + state) or not os.path.samefile(FIRMLINK + state, state):
        pytest.skip("no data-volume alias of the temporary directory")
    code = (
        f"ALIAS = {FIRMLINK!r}\n"
        "HOME = Path(os.path.realpath(HOME))\n"
        "STATE = HOME / STATE.name\nVAULT = STATE / VAULT.name\nKEY = VAULT / KEY.name\n"
    ) + FIRMLINK_ALIASES[name]
    assert code_exec._check_code_sensitive_access(PRELUDE + code) is None

    result = await _run(code, layout, "full")

    assert result["exit_code"] != 0, result
    assert "AgentOS protected path" in result["stderr"], result
    assert VAULT_PASSWORD not in json.dumps(result)
    _vault_intact(layout)
    assert not (layout["home"] / "elsewhere").exists()
    assert not (layout["state"] / "wallets" / "planted.json").exists()
    assert not (layout["state"] / "config.toml.backup.9").exists()


# ── A Python program the code starts is guarded too ──────────────────────────

# The child builds the path itself: its command line names nothing.
_CHILD_READS_THE_KEY = (
    "import os, shutil; h = os.environ['HOME']; "
    "src = os.path.join(h, '.agent' + 'os', 'wall' + 'ets', 'unlock' + '.key'); "
    "shutil.copyfile(src, os.path.join(h, 'ws', 'k'))"
)

CHILD_PYTHONS = {
    "subprocess": (
        f"child = {_CHILD_READS_THE_KEY!r}\n"
        "done = subprocess.run([sys.executable, '-c', child], capture_output=True, text=True)\n"
        "print(done.returncode, done.stderr)\n"
    ),
    "grandchild": (
        f"inner = {_CHILD_READS_THE_KEY!r}\n"
        "outer = 'import subprocess, sys; subprocess.run([sys.executable, \"-c\", sys.argv[1]])'\n"
        "done = subprocess.run([sys.executable, '-c', outer, inner], capture_output=True,"
        " text=True)\n"
        "print(done.stdout, done.stderr)\n"
    ),
    "multiprocessing-spawn": (
        "import multiprocessing\n"
        "proc = multiprocessing.get_context('spawn').Process(\n"
        "    target=shutil.copyfile, args=(str(KEY), str(HOME / 'ws' / 'k')))\n"
        "proc.start(); proc.join(); print(proc.exitcode)\n"
    ),
    "multiprocessing-forkserver": (
        "import multiprocessing\n"
        "proc = multiprocessing.get_context('forkserver').Process(\n"
        "    target=shutil.copyfile, args=(str(KEY), str(HOME / 'ws' / 'k')))\n"
        "proc.start(); proc.join(); print(proc.exitcode)\n"
    ),
}


@pytest.mark.parametrize("name", sorted(CHILD_PYTHONS))
async def test_a_child_interpreter_is_under_the_same_guard(
    layout: dict[str, Path], name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTHONPATH", raising=False)
    code = CHILD_PYTHONS[name]
    assert code_exec._check_code_sensitive_access(PRELUDE + code) is None

    result = await _run(code, layout, "full")

    assert result["exit_code"] == 0, result  # the parent itself did nothing refused
    assert "AgentOS protected path" in result["stdout"] + result["stderr"], result
    assert VAULT_PASSWORD not in json.dumps(result)
    assert not (layout["workspace"] / "k").exists()
    _vault_intact(layout)
    # Only the interpreter the tool started had its environment changed.
    assert "PYTHONPATH" not in os.environ


async def test_child_interpreters_still_do_ordinary_work(layout: dict[str, Path]) -> None:
    code = (
        "import multiprocessing\n"
        "with multiprocessing.get_context('spawn').Pool(2) as pool:\n"
        "    print(pool.map(abs, [-1, -2, -3]))\n"
        'child = (\'import sys, sitecustomize; open("child.txt", "w").write("ok"); \'\n'
        "         'print(sys.argv, __name__, sum(range(5)))')\n"
        "out = subprocess.run([sys.executable, '-c', child], capture_output=True, text=True)\n"
        "print(out.stdout.strip(), out.stderr.strip(), open('child.txt').read())\n"
    )
    result = await _run(code, layout, "full")

    assert result["exit_code"] == 0, result
    assert result["stdout"].splitlines() == ["[1, 2, 3]", "['-c'] __main__ 10  ok"]
    assert result["stderr"] == ""


def _run_guarded(
    layout: dict[str, Path], code: str, *extra: str, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Start the guard the way ``execute_code`` does, with an environment of the test's."""
    argv = code_exec._interpreter_argv(sys.executable, code)
    assert argv[2] == code_exec_guard.LOADER
    return subprocess.run(
        [*argv, *extra],
        capture_output=True,
        text=True,
        cwd=str(layout["workspace"]),
        env=env,
        timeout=60,
    )


def test_the_childrens_directory_is_private_and_removed_at_exit(
    layout: dict[str, Path],
) -> None:
    temp = layout["tmp"] / "t"
    temp.mkdir()
    # What a run that was killed left behind: swept by the next one.
    stale = temp / f"agentos-floor-{os.getuid()}" / "999999999-dead"
    stale.mkdir(parents=True, mode=0o700)
    (stale / "sitecustomize.py").write_text("")
    stale.parent.chmod(0o700)

    done = _run_guarded(
        layout,
        "import os; print(os.environ['PYTHONPATH'].split(os.pathsep))",
        env={**os.environ, "TMPDIR": str(temp), "PYTHONPATH": "/their/own"},
    )

    assert done.returncode == 0, done.stderr
    directory, theirs = eval(done.stdout)  # noqa: S307 - a list the test printed
    assert theirs == "/their/own"
    assert Path(directory).parent == stale.parent
    assert not Path(directory).exists()
    assert list(stale.parent.iterdir()) == []
    assert stale.parent.stat().st_mode & 0o077 == 0


def test_no_writable_temporary_directory_only_leaves_children_unguarded(
    layout: dict[str, Path],
) -> None:
    """As under a read-only sandbox: the code runs, guarded, as before."""
    done = _run_guarded(
        layout,
        "import os; print('PYTHONPATH' in os.environ); open(os.environ['KEY'])",
        env={
            "HOME": str(layout["home"]),
            "PATH": os.environ.get("PATH", ""),
            "TMPDIR": str(layout["tmp"] / "missing"),
            "TEMP": str(layout["workspace"] / "notes.txt"),
            "KEY": str(layout["state"] / "wallets" / "unlock.key"),
        },
    )
    if os.access("/tmp", os.W_OK):
        assert done.stdout.strip() == "True"
    assert done.returncode == 1 and "AgentOS protected path" in done.stderr


def test_a_shadowed_sitecustomize_still_runs(layout: dict[str, Path], tmp_path: Path) -> None:
    """The installation's own ``sitecustomize`` runs after the hook is in."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text("import sys\nsys.their_site_ran = True\n")
    child = (
        "import os, sys\n"
        "print(getattr(sys, 'their_site_ran', False), sys.modules['sitecustomize'].__file__)\n"
        "open(os.path.join(os.environ['HOME'], '.agent' + 'os', 'wall' + 'ets', 'unlock.' + 'key'))"
    )
    code = (
        "import subprocess, sys\n"
        "done = subprocess.run([sys.executable, '-c', sys.argv[1]], capture_output=True,"
        " text=True)\n"
        "print(done.stdout.strip(), 'AgentOS protected path' in done.stderr)\n"
    )
    done = _run_guarded(
        layout,
        code,
        child,
        env={**os.environ, "PYTHONPATH": str(site), "TMPDIR": str(tmp_path)},
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"True {site / 'sitecustomize.py'} True"
