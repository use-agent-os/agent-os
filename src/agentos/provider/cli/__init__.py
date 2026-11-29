"""Subscription CLI providers: ``claude_cli`` and ``codex_cli``.

Each runs AgentOS turns on a vendor CLI the user has installed and logged in
(Claude Code, Codex CLI), so a turn is covered by that subscription instead
of an API key. See ``docs/providers-and-models.md``.
"""

from __future__ import annotations

from .provider import CLI_PROVIDER_IDS, CliProvider, backend_for, resolve_command
from .runs import live_run_count, shutdown_all_runs
from .settings import CliProviderSettings, configure_cli_providers, settings_for

__all__ = [
    "CLI_PROVIDER_IDS",
    "CliProvider",
    "CliProviderSettings",
    "backend_for",
    "configure_cli_providers",
    "live_run_count",
    "resolve_command",
    "settings_for",
    "shutdown_all_runs",
]
