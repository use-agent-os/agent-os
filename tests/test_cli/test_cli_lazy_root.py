"""The root ``agentos`` group imports a subcommand's module only when it runs.

``agentos --help`` and ``--version`` must not pay for the gateway app, the
session store or the interactive prompt library, and the help they print must
be exactly what the eagerly built CLI printed.
"""

from __future__ import annotations

import json
import subprocess
import sys

import click
import pytest
import typer
from click.testing import CliRunner

from agentos.cli import main as cli_main
from agentos.cli.lazy_group import ROOT_COMMANDS, LazyRootGroup

_HEAVY_MODULES = ("agentos.gateway.app", "sqlmodel", "questionary")
_ENV = {"COLUMNS": "100", "TERMINAL_WIDTH": "100", "NO_COLOR": "1"}


def _modules_after(argv: list[str]) -> dict[str, object]:
    code = (
        "import json, sys\n"
        "from agentos.cli.main import app\n"
        "try:\n"
        f"    app({argv!r}, prog_name='agentos')\n"
        "except SystemExit as exc:\n"
        "    code = exc.code\n"
        "print(json.dumps({'code': code, 'heavy': "
        f"[m for m in {_HEAVY_MODULES!r} if m in sys.modules]}}))\n"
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
