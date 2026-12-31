"""Root command group that imports a subcommand's module only when it runs.

Importing every subcommand module up front cost ``agentos --help`` most of a
second: several of them reach the gateway config, the onboarding specs or the
session store. :class:`LazyRootGroup` lists the root commands from
:data:`ROOT_COMMANDS` instead, and builds the real Click command on first
resolution, the same way ``Typer.add_typer``/``Typer.command`` would have.

Root ``--help`` renders a summary-only placeholder per lazy entry, so it
imports none of them. ``tests/test_cli/test_cli_lazy_root.py`` holds the
summaries to the real commands' help, so the listing stays byte-identical.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any

import click
import typer
from typer.core import TyperGroup
from typer.main import get_command_from_info, get_group_from_info
from typer.models import CommandInfo, TyperInfo


@dataclass(frozen=True)
class LazyCommand:
    """Where a root subcommand lives, and the line root ``--help`` shows for it."""

    module: str
    attr: str
    summary: str

    def load(self) -> Any:
        return getattr(importlib.import_module(self.module), self.attr)


#: Every root command in ``agentos --help`` order. ``None`` marks a command
#: defined in ``agentos.cli.main`` itself; the rest load on first use.
ROOT_COMMANDS: dict[str, LazyCommand | None] = {
    "console": LazyCommand(
        "agentos.cli.console_cmd",
        "console_command",
        "Print the web console link (``--unlock`` lets it approve setup proposals).",
    ),
    "init": LazyCommand("agentos.cli.init_cmd", "init_command", "Initialize a workspace."),
    "doctor": LazyCommand(
        "agentos.cli.doctor_cmd",
        "doctor_command",
        "Diagnose AgentOS readiness and print recovery steps.",
    ),
    "upgrade": LazyCommand(
        "agentos.cli.upgrade_cmd",
        "upgrade_command",
        "Upgrade AgentOS to the published release and restart the gateway to match.",
    ),
    "configure": LazyCommand(
        "agentos.cli.onboard_cmd",
        "configure_command",
        "Reconfigure provider, router, channels, search, image generation, or memory.",
    ),
    "agent": None,
    "chat": None,
    "reset": None,
    "acp": LazyCommand(
        "agentos.cli.acp_cmd",
        "app",
        "Drive external coding harnesses (Claude Code, Codex, ...) over ACP.",
    ),
    "auth": LazyCommand("agentos.cli.auth_cmd", "auth_app", "Manage provider logins (xAI OAuth)."),
    "channels": LazyCommand(
        "agentos.cli.channels_cmd", "channels_app", "Manage messaging channels."
    ),
    "checkpoints": LazyCommand(
        "agentos.cli.checkpoints_cmd",
        "app",
        "List, diff, restore and prune file checkpoints.",
    ),
    "agents": LazyCommand("agentos.cli.agents_cmd", "agents_app", "Manage durable agents."),
    "config": LazyCommand("agentos.cli.config_cmd", "app", "Manage AgentOS configuration."),
    "context": LazyCommand(
        "agentos.cli.context_cmd", "app", "Inspect the fixed per-request context cost."
    ),
    "cost": LazyCommand("agentos.cli.cost_cmd", "app", "Inspect usage and estimated cost."),
    "usage": LazyCommand(
        "agentos.cli.usage_cmd", "app", "Show subscription quota windows (Claude Code, Codex)."
    ),
    "diagnostics": LazyCommand(
        "agentos.cli.diagnostics_cmd",
        "diagnostics_app",
        "Manage runtime diagnostics logging.",
    ),
    "env": LazyCommand(
        "agentos.cli.env_cmd",
        "env_app",
        "Environment variables - list, set, unset, reveal.",
    ),
    "cron": LazyCommand(
        "agentos.cli.cron_cmd", "cron_app", "Inspect and manage scheduled AgentOS runs."
    ),
    "flows": LazyCommand(
        "agentos.cli.flows_cmd",
        "flows_app",
        "Image Flows: list, inspect and run the node-graph image workflows built in the"
        " desktop Flows editor.",
    ),
    "dist": LazyCommand(
        "agentos.cli.dist_cmd",
        "app",
        "Emit workspace-state.json - a reproducible, versioned inventory of this AgentOS install.",
    ),
    "mcp": LazyCommand(
        "agentos.cli.mcp_cmd",
        "app",
        "Manage the MCP servers AgentOS connects to (MCP client).",
    ),
    "mcp-server": LazyCommand(
        "agentos.cli.mcp_server_cmd", "app", "Run the AgentOS MCP server bridge."
    ),
    "migrate": LazyCommand(
        "agentos.cli.migrate_cmd",
        "migrate_app",
        "Migration helpers for external agent runtimes.",
    ),
    "models": LazyCommand("agentos.cli.models_cmd", "app", "Inspect available models."),
    "providers": LazyCommand(
        "agentos.cli.providers_cmd",
        "providers_app",
        "Configure and inspect LLM providers.",
    ),
    "sandbox": LazyCommand(
        "agentos.cli.sandbox_cmd",
        "sandbox_app",
        "Show or change the default sandbox posture.",
    ),
    "search": LazyCommand(
        "agentos.cli.search_cmd",
        "search_app",
        "Configure and inspect web search providers.",
    ),
    "sessions": LazyCommand("agentos.cli.sessions_cmd", "app", "Manage chat sessions."),
    "skills": LazyCommand(
        "agentos.cli.skills_cmd",
        "skills_app",
        "Skill management - list, search, install, uninstall.",
    ),
    "trade": LazyCommand(
        "agentos.cli.trade_cmd",
        "app",
        "Swap and send tokens, review and revoke allowances, decode transactions, check the"
        " network, and track orders, history and PnL.",
    ),
    "wallet": LazyCommand(
        "agentos.cli.wallet_cmd",
        "app",
        "Manage the trading wallet vault (create, import, export, unlock).",
    ),
    "devices": LazyCommand(
        "agentos.cli.devices_cmd",
        "app",
        "Pair this machine or another one with a gateway, and list or revoke paired devices.",
    ),
    "nodes": LazyCommand(
        "agentos.cli.nodes_cmd",
        "app",
        "Inspect connected nodes, manage their approvals and run their commands.",
    ),
    "onboard": LazyCommand(
        "agentos.cli.onboard_cmd",
        "onboard_app",
        "AgentOS setup cockpit for providers, Pilot Router, channels, search, images, and memory.",
    ),
    "memory": None,
    "gateway": None,
    "replay": LazyCommand(
        "agentos.cli.replay",
        "replay_app",
        "Replay a recorded turn from the decision log.",
    ),
}


_JSON_WANTED = "agentos.json_wanted"


class LazyRootGroup(TyperGroup):
    """The ``agentos`` group: lists :data:`ROOT_COMMANDS`, imports on resolution."""

    def __init__(self, *, commands: dict[str, click.Command] | None = None, **attrs: Any) -> None:
        super().__init__(commands=commands, **attrs)
        eager = dict(self.commands)
        self._lazy: dict[str, LazyCommand] = {}
        ordered: dict[str, click.Command] = {}
        for name, spec in ROOT_COMMANDS.items():
            if spec is None:
                if name in eager:
                    ordered[name] = eager.pop(name)
                continue
            self._lazy[name] = spec
            ordered[name] = click.Command(name, short_help=spec.summary)
        # A command added in main.py but missing from the table still works;
        # the table test flags it so its help position is chosen on purpose.
        ordered.update(eager)
        self.commands = ordered
        self._rendering_help = False

    def format_help(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        # The listing reads only each command's name and summary, so the
        # placeholders stand in and no subcommand module is imported.
        self._rendering_help = True
        try:
            super().format_help(ctx, formatter)
        finally:
            self._rendering_help = False

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        ctx.meta[_JSON_WANTED] = "--json" in args
        return super().parse_args(ctx, args)

    def invoke(self, ctx: click.Context) -> Any:
        """Run the command; a config that does not load is said in a line, not a traceback.

        Most commands read the config, and any of them can be the first one run
        after a slip in a hand edit. Those with an answer of their own keep it.
        """
        try:
            return super().invoke(ctx)
        except ValueError as exc:  # both the TOML and the validation error are one
            from agentos.cli.config_errors import config_error_lines
            from agentos.cli.output import emit_error

            lines = config_error_lines(exc)
            if lines is None:
                raise
            emit_error("\n".join(lines), json_output=ctx.meta[_JSON_WANTED], code="CONFIG_ERROR")
            raise typer.Exit(2) from exc

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        spec = self._lazy.get(cmd_name)
        if spec is not None and not self._rendering_help:
            self.commands[cmd_name] = self._build(cmd_name, spec)
            del self._lazy[cmd_name]
        return self.commands.get(cmd_name)

    def _build(self, name: str, spec: LazyCommand) -> click.Command:
        # Same construction as Typer's own get_group_from_info for a root
        # built with Typer defaults (``pretty_exceptions_short`` included).
        target = spec.load()
        if isinstance(target, typer.Typer):
            return get_group_from_info(
                TyperInfo(target, name=name),
                pretty_exceptions_short=True,
                rich_markup_mode=self.rich_markup_mode,
                suggest_commands=self.suggest_commands,
            )
        return get_command_from_info(
            CommandInfo(name=name, callback=target),
            pretty_exceptions_short=True,
            rich_markup_mode=self.rich_markup_mode,
        )
