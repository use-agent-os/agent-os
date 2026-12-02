"""The root ``agentos`` group imports a subcommand's module only when it runs.

``agentos --help`` and ``--version`` must not pay for the gateway app, the
session store or the interactive prompt library, and the help they print must
be exactly what the eagerly built CLI printed.
"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
from typing import Any

import click
import pytest
import typer
from click.testing import CliRunner

from agentos.cli import main as cli_main
from agentos.cli.lazy_group import ROOT_COMMANDS, LazyRootGroup

_HEAVY_MODULES = ("agentos.gateway.app", "sqlmodel", "questionary")
# --help loads 444 modules today (Python 3.14, Linux; ~1700 before the lazy
# root). 600 leaves room for other Python versions and platforms and for small
# additions, while one more heavy import still crosses it: the gateway config
# alone takes the count to ~690, sandbox_cmd to ~710, init_cmd to ~870.
_MODULE_CEILING = 600
_ENV = {"COLUMNS": "100", "TERMINAL_WIDTH": "100", "NO_COLOR": "1"}


def _modules_after(argv: list[str]) -> dict[str, object]:
    code = (
        "import json, sys\n"
        "from agentos.cli.main import app\n"
        "try:\n"
        f"    app({argv!r}, prog_name='agentos')\n"
        "except SystemExit as exc:\n"
        "    code = exc.code\n"
        "print(json.dumps({'code': code, 'count': len(sys.modules), 'heavy': "
        f"[m for m in {_HEAVY_MODULES!r} if m in sys.modules], "
        "'gateway': [m for m in sys.modules if m.split('.')[:2] == ['agentos', 'gateway']], "
        "'commands': [m for m in sys.modules if m.startswith('agentos.cli.')"
        " and m.endswith('_cmd') and m != 'agentos.cli.agent_cmd']}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert proc.returncode == 0, proc.stderr
    payload: dict[str, object] = json.loads(proc.stdout.strip().splitlines()[-1])
    return payload


@pytest.mark.parametrize("argv", [["--help"], ["--version"], []])
def test_root_help_and_version_import_no_heavy_module(argv: list[str]) -> None:
    payload = _modules_after(argv)
    assert payload["heavy"] == []
    # Root help needs nothing from the gateway, and no command module but
    # agent_cmd (main.py defines agent/chat/reset from it).
    assert payload["gateway"] == []
    assert payload["commands"] == []
    count = payload["count"]
    assert isinstance(count, int) and count < _MODULE_CEILING


def test_gateway_config_import_leaves_the_app_and_session_store_unloaded() -> None:
    code = (
        "import sys, agentos.gateway.config\n"
        "print([m for m in ('agentos.gateway.app', 'sqlmodel') if m in sys.modules])"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    assert proc.stdout.strip() == "[]"


def _root_group() -> LazyRootGroup:
    group = typer.main.get_command(cli_main.app)
    assert isinstance(group, LazyRootGroup)
    return group


def _help(command: click.Command, args: list[str]) -> str:
    result = CliRunner().invoke(command, [*args, "--help"], prog_name="agentos", env=_ENV)
    assert result.exit_code == 0, result.output
    return result.output


def test_root_help_is_identical_once_every_command_is_loaded() -> None:
    lazy = _root_group()
    lazy_help = _help(lazy, [])

    loaded = _root_group()
    ctx = click.Context(loaded)
    for name in loaded.list_commands(ctx):
        loaded.get_command(ctx, name)
    assert not loaded._lazy

    assert lazy_help == _help(loaded, [])


def test_table_lists_every_command_main_defines_itself() -> None:
    group = _root_group()
    eager = {name for name, spec in ROOT_COMMANDS.items() if spec is None}
    assert set(group.commands) - set(group._lazy) == eager
    assert group.list_commands(click.Context(group)) == list(ROOT_COMMANDS)


def _reference_group() -> click.Group:
    """The root as ``Typer.add_typer``/``Typer.command`` used to build it."""
    reference = typer.Typer(name="agentos")
    reference.callback()(lambda: None)
    for name, spec in ROOT_COMMANDS.items():
        if spec is None:
            continue
        target = spec.load()
        if isinstance(target, typer.Typer):
            reference.add_typer(target, name=name)
        else:
            reference.command(name)(target)
    group = typer.main.get_command(reference)
    assert isinstance(group, click.Group)
    return group


def test_lazy_commands_match_the_eager_construction() -> None:
    reference = _reference_group()
    lazy = _root_group()
    ctx = click.Context(lazy)
    for name, spec in ROOT_COMMANDS.items():
        if spec is None:
            continue
        placeholder = lazy.commands[name]
        real = reference.commands[name]
        # What the root listing shows for the entry.
        assert placeholder.short_help == (real.short_help or real.help or "").split("\n\n")[0]
        assert (placeholder.hidden, placeholder.deprecated) == (real.hidden, real.deprecated)
        assert not getattr(real, "rich_help_panel", None)  # default "Commands" panel
        # What the command itself does and prints.
        built = lazy.get_command(ctx, name)
        assert type(built) is type(real)
        assert _help(lazy, [name]) == _help(reference, [name])


def test_old_module_level_names_still_resolve() -> None:
    for name, spec in ROOT_COMMANDS.items():
        if spec is None:
            continue
        alias = f"{name.replace('-', '_')}_app" if spec.attr == "app" else spec.attr
        assert getattr(cli_main, alias) is spec.load()
    with pytest.raises(AttributeError):
        _ = cli_main.no_such_command_app


def test_gateway_console_script_still_builds() -> None:
    result = CliRunner().invoke(
        typer.main.get_command(cli_main.gateway_app), ["--help"], prog_name="gateway", env=_ENV
    )
    assert result.exit_code == 0, result.output
    assert "run" in result.output


def test_build_passes_only_arguments_the_installed_typer_accepts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # _build calls private typer.main helpers (suggest_commands needs Typer
    # >= 0.20). Bind what it passes against the real signatures, so a Typer
    # that renames or drops one fails here rather than in a user's command.
    from agentos.cli import lazy_group

    calls: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []
    for name in ("get_group_from_info", "get_command_from_info"):
        real = getattr(lazy_group, name)

        def record(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
            calls.append((_real, args, kwargs))
            return _real(*args, **kwargs)

        monkeypatch.setattr(lazy_group, name, record)

    group = _root_group()
    ctx = click.Context(group)
    assert isinstance(group.get_command(ctx, "sandbox"), click.Group)
    assert group.get_command(ctx, "init") is not None
    assert {real.__name__ for real, _, _ in calls} == {
        "get_group_from_info",
        "get_command_from_info",
    }
    for real, args, kwargs in calls:
        inspect.signature(real).bind(*args, **kwargs)
