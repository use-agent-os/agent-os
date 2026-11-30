"""AgentOS CLI — Typer app with sub-commands."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import typer

from agentos import safe_python
from agentos.env import load_env, warn_if_proxy_ignored

if TYPE_CHECKING:
    from rich.console import Console
    from rich.text import Text


class _CurrentStderr:
    """A file-like that resolves ``sys.stderr`` on every write.

    Handing structlog ``sys.stderr`` directly would freeze whichever object is
    installed at import time. Anything that replaces the stream afterwards —
    pytest's capture, a TUI taking over the terminal, a caller redirecting for
    one command — would then be writing past the replacement, and the logs
    would surface somewhere nobody is looking.
    """

    def write(self, message: str) -> int:
        import sys

        return sys.stderr.write(message)

    def flush(self) -> None:
        import sys

        sys.stderr.flush()


#: What the CLI shows on stderr unless ``AGENTOS_LOG_LEVEL`` says otherwise.
#: Debug events are diagnostics for the gateway log, not terminal output for
#: a command someone ran to read its result.
_CLI_DEFAULT_LOG_LEVEL = "INFO"
#: The stdlib's own level names. ``logging.getLevelName`` also answers names a
#: library registered with ``addLevelName`` (uvicorn adds ``TRACE`` = 5 when it
#: configures logging), so what counted as unknown depended on what the
#: process had already imported.
_STDLIB_LOG_LEVEL_NAMES = frozenset(
    {"CRITICAL", "FATAL", "ERROR", "WARNING", "WARN", "INFO", "DEBUG", "NOTSET"}
)


def _cli_log_level() -> int:
    """The structlog threshold for a CLI process, from ``AGENTOS_LOG_LEVEL``.

    Same variable the gateway and the chat REPL honour, so one setting
    controls all three; an unknown name falls back to the default rather
    than to "everything".
    """
    import logging
    import os

    name = (os.environ.get("AGENTOS_LOG_LEVEL") or _CLI_DEFAULT_LOG_LEVEL).strip().upper()
    if name not in _STDLIB_LOG_LEVEL_NAMES:
        return logging.INFO
    return int(getattr(logging, name))


def _route_logs_to_stderr() -> None:
    """Send structlog output to stderr before anything can log, above a level.

    structlog's unconfigured default prints to stdout, and the first thing the
    CLI does is load .env files — which log. That put log lines in front of
    every ``--json`` payload the moment a user had a populated .env, so
    ``agentos <anything> --json | jq`` failed on a real install while working
    in a clean one. Logs are diagnostics; stdout belongs to the command's
    output.

    The level filter is the other half of that: with none, every
    ``log.debug`` in the code a command happens to touch reaches the terminal.
    ``agentos context`` resolves five tool profiles and got ~190
    ``tool_filtered`` lines on top of its tables (#2896). The gateway raises
    the threshold back to its own configured level when it boots.
    """
    from typing import TextIO, cast

    import structlog

    # PrintLogger only ever calls write() and flush() on this, which is the
    # whole contract _CurrentStderr implements — the annotation asks for a full
    # TextIO that structlog does not actually use.
    stream = cast("TextIO", _CurrentStderr())
    structlog.configure(
        logger_factory=structlog.PrintLoggerFactory(file=stream),
        wrapper_class=structlog.make_filtering_bound_logger(_cli_log_level()),
    )


_route_logs_to_stderr()

# Record the PYTHON* variables this process was launched with before the
# .env files below can add any, so a re-exec or a spawned gateway gets the same
# interpreter environment as this launch (agentos.safe_python.launch_env).
safe_python.capture_launch_env()

# Populate os.environ from .env files before any submodule import reads keys.
# Precedence: os.environ > $CWD/.env > $CWD/.env.test > ~/.agentos/.env.
load_env()
warn_if_proxy_ignored()

from agentos.cli.acp_cmd import app as acp_app  # noqa: E402
from agentos.cli.agent_cmd import run_agent_command  # noqa: E402
from agentos.cli.agents_cmd import agents_app  # noqa: E402
from agentos.cli.auth_cmd import auth_app  # noqa: E402
from agentos.cli.channels_cmd import channels_app  # noqa: E402
from agentos.cli.checkpoints_cmd import app as checkpoints_app  # noqa: E402
from agentos.cli.config_cmd import app as config_app  # noqa: E402
from agentos.cli.context_cmd import app as context_app  # noqa: E402
from agentos.cli.cost_cmd import app as cost_app  # noqa: E402
from agentos.cli.cron_cmd import cron_app  # noqa: E402
from agentos.cli.diagnostics_cmd import diagnostics_app  # noqa: E402
from agentos.cli.dist_cmd import app as dist_app  # noqa: E402
from agentos.cli.doctor_cmd import doctor_command  # noqa: E402
from agentos.cli.env_cmd import env_app  # noqa: E402
from agentos.cli.flows_cmd import flows_app  # noqa: E402
from agentos.cli.init_cmd import init_command  # noqa: E402
from agentos.cli.mcp_cmd import app as mcp_app  # noqa: E402
from agentos.cli.mcp_server_cmd import app as mcp_server_app  # noqa: E402
from agentos.cli.migrate_cmd import migrate_app  # noqa: E402
from agentos.cli.models_cmd import app as models_app  # noqa: E402
from agentos.cli.onboard_cmd import configure_command, onboard_app  # noqa: E402
from agentos.cli.projects_cmd import app as projects_app  # noqa: E402
from agentos.cli.providers_cmd import providers_app  # noqa: E402
from agentos.cli.replay import replay_app  # noqa: E402
from agentos.cli.sandbox_cmd import sandbox_app  # noqa: E402
from agentos.cli.search_cmd import search_app  # noqa: E402
from agentos.cli.sessions_cmd import app as sessions_app  # noqa: E402
from agentos.cli.skills_cmd import skills_app  # noqa: E402
from agentos.cli.trade_cmd import app as trade_app  # noqa: E402
from agentos.cli.upgrade_cmd import upgrade_command  # noqa: E402
from agentos.cli.wallet_cmd import app as wallet_app  # noqa: E402

app = typer.Typer(
    name="agentos",
    help="AgentOS - Python agent runtime with multi-channel support.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)


# ── Sub-apps ─────────────────────────────────────────────────────────────────

app.add_typer(acp_app, name="acp")
app.add_typer(auth_app, name="auth")
app.add_typer(channels_app, name="channels")
app.add_typer(checkpoints_app, name="checkpoints")
app.add_typer(agents_app, name="agents")
app.add_typer(config_app, name="config")
app.add_typer(context_app, name="context")
app.add_typer(cost_app, name="cost")
app.add_typer(diagnostics_app, name="diagnostics")
app.add_typer(env_app, name="env")
app.add_typer(cron_app, name="cron")
app.add_typer(flows_app, name="flows")
app.add_typer(dist_app, name="dist")
app.add_typer(mcp_app, name="mcp")
app.add_typer(mcp_server_app, name="mcp-server")
app.add_typer(migrate_app, name="migrate")
app.add_typer(models_app, name="models")
app.add_typer(projects_app, name="projects")
app.add_typer(providers_app, name="providers")
app.add_typer(sandbox_app, name="sandbox")
app.add_typer(search_app, name="search")
app.add_typer(sessions_app, name="sessions")
app.add_typer(skills_app, name="skills")
app.add_typer(trade_app, name="trade")
app.add_typer(wallet_app, name="wallet")


def _version_callback(value: bool) -> None:
    """Print the installed version and exit, before any command runs.

    Eager so ``agentos --version`` answers without Typer demanding a
    subcommand, which is what ``no_args_is_help`` would otherwise do.
    """
    if not value:
        return
    from agentos import __version__

    typer.echo(__version__)
    raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Show the installed AgentOS version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """AgentOS - Python agent runtime with multi-channel support."""
    # A human is at this terminal, so any approval this process queues has a
    # surface here (standalone chat prompts inline, ``agentos agent`` prints
    # the envelope). That is what lets a CLI share ~/.agentos with a running
    # gateway; a library caller without this claim is refused instead.
    from agentos.gateway.approval_queue import claim_local_approval_surface

    claim_local_approval_surface()


from agentos.cli.console_cmd import console_command  # noqa: E402

app.command("console")(console_command)
app.command("init")(init_command)
app.command("doctor")(doctor_command)
app.command("upgrade")(upgrade_command)
app.add_typer(onboard_app, name="onboard")
app.command("configure")(configure_command)


# ── memory sub-app ────────────────────────────────────────────────────────────

memory_app = typer.Typer(help="Memory subsystem commands.")
app.add_typer(memory_app, name="memory")
raw_fallbacks_app = typer.Typer(help="Raw fallback receipt commands.")
memory_app.add_typer(raw_fallbacks_app, name="raw-fallbacks")


def _print_stored_text(console: Console, text: str) -> None:
    """Print memory text exactly as it is stored.

    Rich reads ``[...]`` as markup and ``:name:`` as an emoji code, so a
    Markdown checkbox ``- [x]``, a link label ``[docs](url)`` or a type such
    as ``list[int]`` lost its brackets, ``[/]`` raised ``MarkupError``, and a
    non-terminal stdout hard-wrapped long lines at 80 columns.
    """
    console.print(text, markup=False, emoji=False, soft_wrap=True)


def _stored_cell(value: object) -> Text:
    """A table cell holding stored text, rendered without markup or emoji codes."""
    from rich.text import Text

    return Text(str(value))


@memory_app.command("status")
def memory_status_cmd(
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    deep: bool = typer.Option(False, "--deep", help="Include detailed retrieval health"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    config_path: Path | None = typer.Option(None, "--config", help="Override config path."),
) -> None:
    """Show read-only memory backend status from the running gateway."""

    from rich.table import Table

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        params: dict[str, object] = {"agentId": agent_id}
        if deep:
            params["deep"] = True
        return await client.call("doctor.memory.status", params)

    payload = run_gateway_sync(_run, json_output=json_output, config_path=config_path)
    if json_output:
        print_json(payload)
        return

    table = Table(title=f"Memory status — agent={agent_id}", show_header=True)
    table.add_column("Backend")
    table.add_column("Status")
    table.add_column("Entries", justify="right")
    table.add_column("Size bytes", justify="right")
    table.add_column("Sources")
    table.add_column("Error")
    source_counts = payload.get("sourceCounts") or {}
    source_summary = ", ".join(
        f"{source} {counts.get('files', 0)} files/{counts.get('chunks', 0)} chunks"
        for source, counts in sorted(source_counts.items())
        if isinstance(counts, dict)
    )
    table.add_row(
        str(payload.get("backend") or ""),
        str(payload.get("status") or ""),
        "" if payload.get("entryCount") is None else str(payload.get("entryCount")),
        "" if payload.get("sizeBytes") is None else str(payload.get("sizeBytes")),
        source_summary,
        str(payload.get("error") or ""),
    )
    console.print(table)

    curated = payload.get("curated") or {}
    if curated:
        curated_table = Table(title="Curated memory (MEMORY.md / USER.md)", show_header=True)
        curated_table.add_column("Store")
        curated_table.add_column("Entries", justify="right")
        curated_table.add_column("Usage")
        for store_name in ("memory", "user"):
            store_status = curated.get(store_name) or {}
            if not store_status:
                continue
            curated_table.add_row(
                "MEMORY.md" if store_name == "memory" else "USER.md",
                str(store_status.get("entries", "")),
                str(store_status.get("usage", "")),
            )
        console.print(curated_table)


@memory_app.command("index")
def memory_index_cmd(
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    force: bool = typer.Option(False, "--force", help="Rebuild index rows and rescan sources"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Sync or force-rebuild the memory search index through the gateway."""

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call("memory.index", {"agentId": agent_id, "force": force})

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return
    console.print(
        f"memory index agent={payload.get('agentId', agent_id)} force={bool(payload.get('force'))}"
    )


curated_app = typer.Typer(help="Curated memory commands (MEMORY.md / USER.md).")
memory_app.add_typer(curated_app, name="curated")


@curated_app.command("get")
def memory_curated_get_cmd(
    target: str = typer.Option("memory", "--target", "-t", help="Target: memory or user"),
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Get curated memory entries and usage."""

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call("memory.curated.get", {"agentId": agent_id, "target": target})

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return

    console.print(f"[bold]{target.upper()}.md[/bold] ({payload.get('usage', '')})")
    for i, entry in enumerate(payload.get("entries", []), 1):
        _print_stored_text(console, f"  {i}. {entry}")


@curated_app.command("add")
def memory_curated_add_cmd(
    content: str = typer.Argument(..., help="Content to add to curated memory"),
    target: str = typer.Option("memory", "--target", "-t", help="Target: memory or user"),
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Add an entry to curated memory."""

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call(
            "memory.curated.add", {"agentId": agent_id, "target": target, "content": content}
        )

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return
    console.print(f"[green]{payload.get('message', 'Entry added.')}[/green]")


@curated_app.command("remove")
def memory_curated_remove_cmd(
    old_text: str = typer.Argument(..., help="Text of the entry to remove"),
    target: str = typer.Option("memory", "--target", "-t", help="Target: memory or user"),
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Remove an entry from curated memory."""

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call(
            "memory.curated.remove", {"agentId": agent_id, "target": target, "oldText": old_text}
        )

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return
    console.print(f"[green]{payload.get('message', 'Entry removed.')}[/green]")


recall_app = typer.Typer(help="Proactive recall: status, and pause/resume per session.")
memory_app.add_typer(recall_app, name="recall")


@recall_app.command("status")
def memory_recall_status_cmd(
    session: str = typer.Option(
        "", "--session", "-s", help="Session key (default: recent turns across sessions)"
    ),
    show_block: bool = typer.Option(False, "--show-block", help="Print the injected block"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Show proactive recall config and what it injected recently."""

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    params: dict[str, str] = {"sessionKey": session} if session else {}

    async def _run(client):
        return await client.call("memory.recall.status", params)

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return

    config = payload.get("config", {})
    console.print(f"[bold]recall[/bold] enabled={config.get('enabled')} mode={config.get('mode')}")
    paused = payload.get("pausedSessions") or []
    if paused:
        console.print(f"paused sessions: {', '.join(paused)}")
    if session:
        info = payload.get("session") or {}
        console.print(f"session {session}: paused={info.get('paused')}")
        records: list[dict] = [info["last"]] if info.get("last") else []
    else:
        records = [record for record in payload.get("recent") or [] if record]
    if not records:
        console.print("no recall recorded yet")
        return
    for record in records:
        reason = f" ({record.get('reason')})" if record.get("reason") else ""
        _print_stored_text(
            console,
            f"  {record.get('sessionKey')}: {record.get('status')} "
            f"decision={record.get('decision') or '-'} "
            f"hits={record.get('triggerHits', 0)}+{record.get('deepHits', 0)} "
            f"{record.get('elapsedMs', 0)}ms {record.get('injectedChars', 0)} chars{reason}",
        )
        if record.get("deepModel"):
            _print_stored_text(
                console,
                f"    deep model: {record['deepModel']} via {record.get('deepProvider') or '-'} "
                f"(rule: {record.get('deepModelRule') or '-'})",
            )
        if show_block and record.get("block"):
            _print_stored_text(console, record["block"])


def _set_recall_enabled(session: str, enabled: bool, json_output: bool) -> None:
    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call("memory.recall.set", {"sessionKey": session, "enabled": enabled})

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return
    state = "paused" if payload.get("paused") else "resumed"
    console.print(f"[green]Proactive recall {state} for {session}.[/green]")


@recall_app.command("pause")
def memory_recall_pause_cmd(
    session: str = typer.Option(..., "--session", "-s", help="Session key to pause"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Pause proactive recall for one session (until resumed or gateway restart)."""
    _set_recall_enabled(session, False, json_output)


@recall_app.command("resume")
def memory_recall_resume_cmd(
    session: str = typer.Option(..., "--session", "-s", help="Session key to resume"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Resume proactive recall for a paused session."""
    _set_recall_enabled(session, True, json_output)


@memory_app.command("forget")
def memory_forget_cmd(
    sessions: list[str] = typer.Option(
        ...,
        "--session",
        "-s",
        help="Full session id or full session key to forget (repeatable; no prefixes).",
    ),
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would be removed and change nothing"
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Remove what the selected sessions taught the agent.

    Removes curated entries those sessions wrote, note blocks only they
    wrote (edited or shared ones are reported, not removed) and their
    session index documents, and keeps the sessions out of future indexing.
    Transcripts are not deleted (use `agentos sessions delete`).
    """

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call(
            "memory.forget",
            {"agentId": agent_id, "sessions": list(sessions), "dryRun": dry_run},
        )

    payload = run_gateway_sync(_run, json_output=json_output)
    errors = payload.get("errors") or []
    if json_output:
        print_json(payload)
    else:
        _print_forget_report(console, payload)
    if errors:
        raise typer.Exit(1)


def _print_forget_report(console: Console, payload: dict) -> None:
    dry_run = bool(payload.get("dryRun"))
    verb = "would remove" if dry_run else "removed"
    for session in payload.get("sessions") or []:
        _print_stored_text(
            console,
            f"session {session.get('selector')} (by {session.get('matchedBy')}; "
            f"key {session.get('sessionKey') or '-'}; "
            f"ids {', '.join(session.get('sessionIds') or []) or '-'})"
            + (" — already forgotten" if session.get("alreadyForgotten") else ""),
        )
    curated = payload.get("curated") or []
    _print_stored_text(console, f"curated entries {verb}: {len(curated)}")
    for row in curated:
        mixed = " [mixed: also from other sessions]" if row.get("mixed") else ""
        _print_stored_text(console, f"  {row.get('target')}: {row.get('entry')}{mixed}")
    notes = payload.get("notes") or []
    _print_stored_text(console, f"note blocks {verb}: {len(notes)}")
    for row in notes:
        _print_stored_text(
            console,
            f"  {row.get('path')} ({row.get('chars')} chars, x{row.get('occurrences')})",
        )
    for row in payload.get("unmatched") or []:
        detail = f" ({row['detail']})" if row.get("detail") else ""
        _print_stored_text(
            console,
            f"  unmatched {row.get('path')}: {row.get('reason')}{detail} (left unchanged)",
        )
    documents = payload.get("sessionDocuments") or []
    _print_stored_text(console, f"session index documents {verb}: {len(documents)}")
    untracked = payload.get("untracked") or {}
    if untracked:
        _print_stored_text(
            console,
            "untracked entries kept: "
            + ", ".join(f"{target} {count}" for target, count in sorted(untracked.items())),
        )
    for error in payload.get("errors") or []:
        _print_stored_text(
            console, f"error ({error.get('stage')} {error.get('target')}): {error.get('message')}"
        )
    _print_stored_text(console, str(payload.get("notCovered") or ""))
    if dry_run:
        _print_stored_text(console, "Dry run: nothing was changed.")


@memory_app.command("ingest")
def memory_ingest_cmd(
    path: str = typer.Argument(
        ..., help="Path to a document file or folder to ingest into knowledge base"
    ),
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    recursive: bool = typer.Option(
        True, "--recursive/--no-recursive", help="Recursively ingest directories"
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Ingest a document file or folder into the agent's knowledge base."""

    from rich.table import Table

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call(
            "memory.knowledge_base.ingest",
            {"path": path, "agentId": agent_id, "recursive": recursive},
        )

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return

    results = payload.get("results", [])
    table = Table(title=f"Ingested documents — agent={agent_id}", show_header=True)
    table.add_column("Path")
    table.add_column("Chunks", justify="right")
    table.add_column("Size bytes", justify="right")
    table.add_column("Status")
    table.add_column("Error")
    for r in results:
        table.add_row(
            _stored_cell(r.get("path") or ""),
            str(r.get("chunksIndexed") or 0),
            str(r.get("sizeBytes") or 0),
            str(r.get("status") or ""),
            _stored_cell(r.get("error") or ""),
        )
    console.print(table)


@memory_app.command("list")
def memory_list_cmd(
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    source: str | None = typer.Option(
        None, "--source", help="Filter source: memory, knowledge_base, sessions, or all"
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """List durable memory source files from the running gateway."""

    from rich.table import Table

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        params: dict[str, object] = {"agentId": agent_id}
        if source:
            params["source"] = source
        return await client.call("memory.list", params)

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return

    table = Table(title=f"Memory sources - agent={agent_id}", show_header=True)
    table.add_column("Path")
    table.add_column("Source")
    table.add_column("Lines", justify="right")
    table.add_column("Size bytes", justify="right")
    table.add_column("Modified")
    for row in payload.get("files", []):
        table.add_row(
            _stored_cell(row.get("path") or ""),
            str(row.get("source") or "memory"),
            "" if row.get("lineCount") is None else str(row.get("lineCount")),
            "" if row.get("sizeBytes") is None else str(row.get("sizeBytes")),
            str(row.get("modifiedAt") or ""),
        )
    console.print(table)


@memory_app.command("search")
def memory_search_cmd(
    query: str = typer.Argument(..., help="Search query"),
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    limit: int = typer.Option(10, "--limit", "-n", help="Maximum results"),
    source: str = typer.Option(
        "memory",
        "--source",
        help="Search source: memory, knowledge_base, sessions, or all",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Search durable memory from the running gateway."""

    from rich.table import Table

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call(
            "memory.search",
            {"query": query, "agentId": agent_id, "limit": limit, "source": source},
        )

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return

    table = Table(title=f"Memory search - agent={agent_id}", show_header=True)
    table.add_column("Source")
    table.add_column("Path")
    table.add_column("Lines")
    table.add_column("Score", justify="right")
    table.add_column("Snippet")
    for row in payload.get("results", []):
        table.add_row(
            str(row.get("source") or "memory"),
            _stored_cell(row.get("path") or ""),
            f"{row.get('startLine', '')}-{row.get('endLine', '')}",
            f"{float(row.get('score') or 0.0):.3f}",
            _stored_cell(str(row.get("snippet") or "")[:120]),
        )
    console.print(table)


@memory_app.command("show")
def memory_show_cmd(
    path: str = typer.Argument(..., help="Memory source path"),
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    from_line: int | None = typer.Option(None, "--from-line", help="Start line, 1-indexed"),
    lines: int | None = typer.Option(None, "--lines", help="Number of lines to return"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Show one durable memory source from the running gateway."""

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        params: dict[str, object] = {"path": path, "agentId": agent_id}
        if from_line is not None:
            params["fromLine"] = from_line
        if lines is not None:
            params["lines"] = lines
        return await client.call("memory.show", params)

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return
    _print_stored_text(console, str(payload.get("content") or ""))
    if payload.get("truncated"):
        console.print("[dim]... truncated[/dim]")


@memory_app.command("embedding-download")
def memory_embedding_download_cmd(
    model: str = typer.Option(
        "google/embeddinggemma-300m",
        "--model",
        help="Embedding model id to download",
    ),
) -> None:
    """Download a local embedding model's ONNX export to the models dir.

    This is a local filesystem operation (no running gateway required): it
    fetches the model files directly from Hugging Face into
    ``~/.agentos/models/embeddings/<target-dir>``.
    """

    import asyncio

    from agentos.cli.ui import console
    from agentos.memory.model_download import (
        EMBEDDING_MODEL_MANIFESTS,
        download_embedding_model,
    )

    if model not in EMBEDDING_MODEL_MANIFESTS:
        console.print(f"[red]Unknown embedding model id: {model}[/red]")
        raise typer.Exit(code=1)

    manifest = EMBEDDING_MODEL_MANIFESTS[model]
    target_dir = None

    def _progress(name: str, done: int, total: int | None) -> None:
        if total:
            pct = 100 * done // total
            console.print(f"  {name}: {done}/{total} bytes ({pct}%)")
        else:
            console.print(f"  {name}: {done} bytes")

    console.print(
        f"Downloading {model} (~{manifest.approx_total_mb} MB) to {manifest.target_dirname}/"
    )

    async def _run() -> Path:
        return await download_embedding_model(model, progress=_progress)

    try:
        target_dir = asyncio.run(_run())
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Downloaded to {target_dir}[/green]")
    console.print(
        "Restart the gateway (or stop/start it) to pick up the new model; "
        "reindexing then happens automatically on the next sync."
    )


@raw_fallbacks_app.command("list")
def memory_raw_fallbacks_list_cmd(
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """List raw fallback receipts from the running gateway."""

    from rich.table import Table

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        return await client.call("memory.raw_fallbacks.list", {"agentId": agent_id})

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return

    table = Table(title=f"Raw memory fallbacks - agent={agent_id}", show_header=True)
    table.add_column("Path")
    table.add_column("Size bytes", justify="right")
    table.add_column("Reason")
    table.add_column("Modified")
    for row in payload.get("files", []):
        table.add_row(
            _stored_cell(row.get("path") or ""),
            "" if row.get("sizeBytes") is None else str(row.get("sizeBytes")),
            _stored_cell(row.get("reason") or ""),
            str(row.get("modifiedAt") or ""),
        )
    console.print(table)


@raw_fallbacks_app.command("show")
def memory_raw_fallbacks_show_cmd(
    path: str = typer.Argument(..., help="Raw fallback path"),
    agent_id: str = typer.Option("main", "--agent", help="Agent id (default: main)"),
    from_line: int | None = typer.Option(None, "--from-line", help="Start line, 1-indexed"),
    lines: int | None = typer.Option(None, "--lines", help="Number of lines to return"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Show one raw fallback receipt from the running gateway."""

    from agentos.cli.gateway_rpc import run_gateway_sync
    from agentos.cli.output import print_json
    from agentos.cli.ui import console

    async def _run(client):
        params: dict[str, object] = {"path": path, "agentId": agent_id}
        if from_line is not None:
            params["fromLine"] = from_line
        if lines is not None:
            params["lines"] = lines
        return await client.call("memory.raw_fallbacks.show", params)

    payload = run_gateway_sync(_run, json_output=json_output)
    if json_output:
        print_json(payload)
        return
    _print_stored_text(console, str(payload.get("content") or ""))
    if payload.get("truncated"):
        console.print("[dim]... truncated[/dim]")


# ── gateway sub-app ───────────────────────────────────────────────────────────

gateway_app = typer.Typer(help="Gateway server commands.")
app.add_typer(gateway_app, name="gateway")


@gateway_app.command("run")
def gateway_run(
    port: int | None = typer.Option(
        None,
        "--port",
        "-p",
        help="Port to bind (default: config port, usually 18791)",
    ),
    bind: str | None = typer.Option(
        None,
        "--bind",
        "-b",
        help="Host to bind (default: config host, usually 127.0.0.1)",
    ),
    listen: str = typer.Option(
        "",
        "--listen",
        help="Host to bind (alias of --bind; wins over --bind when both supplied)",
    ),
    debug: bool = typer.Option(False, "--debug", help="Enable debug mode"),
    config_path: str | None = typer.Option(None, "--config", help="Override config path."),
    bind_mode: str | None = typer.Option(
        None,
        "--bind-mode",
        help="loopback | lan | tailnet | custom (overrides [gateway] bind)",
    ),
) -> None:
    """Start the ASGI gateway server.

    Precedence for the bind address: --listen > --bind > --bind-mode >
    AGENTOS_LISTEN > AGENTOS_GATEWAY_HOST > [gateway] bind > host > default
    (127.0.0.1). Binding to 0.0.0.0 or :: is opt-in only — the gateway's
    default auth assumes loopback scope.
    """
    from agentos.cli.gateway_cmd import run_gateway

    run_gateway(
        port=port,
        bind=bind,
        listen=listen,
        debug=debug,
        config_path=config_path,
        bind_mode=bind_mode,
    )


@gateway_app.command("start")
def gateway_start(
    port: int | None = typer.Option(
        None,
        "--port",
        "-p",
        help="Port to bind (default: config port, usually 18791)",
    ),
    bind: str | None = typer.Option(
        None,
        "--bind",
        "-b",
        help="Host to bind (default: config host, usually 127.0.0.1)",
    ),
    listen: str = typer.Option("", "--listen", help="Host to bind (wins over --bind)"),
    config_path: str | None = typer.Option(None, "--config", help="Override config path."),
    health_timeout: float = typer.Option(60.0, "--timeout", help="Readiness wait timeout"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    bind_mode: str | None = typer.Option(
        None,
        "--bind-mode",
        help="loopback | lan | tailnet | custom (overrides [gateway] bind)",
    ),
) -> None:
    """Start the gateway in the background and wait for readiness."""
    from agentos.cli.gateway_cmd import start_gateway

    start_gateway(
        port=port,
        bind=bind,
        listen=listen,
        config_path=config_path,
        health_timeout=health_timeout,
        json_output=json_output,
        bind_mode=bind_mode,
    )


@gateway_app.command("status")
def gateway_status(
    port: int | None = typer.Option(
        None,
        "--port",
        "-p",
        help="Port to inspect (default: config port, usually 18791)",
    ),
    bind: str | None = typer.Option(
        None,
        "--bind",
        "-b",
        help="Host to inspect (default: config host, usually 127.0.0.1)",
    ),
    listen: str = typer.Option("", "--listen", help="Host to inspect (wins over --bind)"),
    config_path: str | None = typer.Option(None, "--config", help="Override config path."),
    gateway_url: str | None = typer.Option(
        None,
        "--gateway",
        help="Remote gateway URL to inspect instead of local lifecycle state.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    deep: bool = typer.Option(
        False,
        "--deep",
        help="Also report the installed launchd/systemd service (agentos gateway install).",
    ),
    bind_mode: str | None = typer.Option(
        None,
        "--bind-mode",
        help="loopback | lan | tailnet | custom (default: what gateway start recorded)",
    ),
) -> None:
    """Inspect the managed gateway process without mutating state."""
    from agentos.cli.gateway_cmd import status_gateway

    status_gateway(
        port=port,
        bind=bind,
        listen=listen,
        config_path=config_path,
        gateway_url=gateway_url,
        json_output=json_output,
        deep=deep,
        bind_mode=bind_mode,
    )


@gateway_app.command("install")
def gateway_install(
    port: int | None = typer.Option(
        None,
        "--port",
        "-p",
        help="Port the service binds (default: config port, usually 18791)",
    ),
    config_path: str | None = typer.Option(
        None, "--config", help="Config file the service runs with (made absolute)."
    ),
    no_start: bool = typer.Option(
        False, "--no-start", help="Write the unit file but do not load or start it."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Run the gateway as a user service that restarts it when it dies.

    macOS: a LaunchAgent (dev.useagentos.gateway). Linux: a systemd user
    unit (agentos-gateway.service). Not supported on Windows. Refuses when a
    different unit with the same name exists; installing the same unit again
    is a no-op.
    """
    from agentos.cli.gateway_service import install_gateway

    install_gateway(port=port, config_path=config_path, start=not no_start, json_output=json_output)


@gateway_app.command("uninstall")
def gateway_uninstall(
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Stop and remove the service 'agentos gateway install' created (no-op if none)."""
    from agentos.cli.gateway_service import uninstall_gateway

    uninstall_gateway(json_output=json_output)


@gateway_app.command("stop")
def gateway_stop(
    port: int | None = typer.Option(
        None,
        "--port",
        "-p",
        help="Port to stop (default: config port, usually 18791)",
    ),
    bind: str | None = typer.Option(
        None,
        "--bind",
        "-b",
        help="Host to stop (default: config host, usually 127.0.0.1)",
    ),
    listen: str = typer.Option("", "--listen", help="Host to stop (wins over --bind)"),
    config_path: str | None = typer.Option(None, "--config", help="Override config path."),
    shutdown_timeout: float = typer.Option(10.0, "--timeout", help="Shutdown wait timeout"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    bind_mode: str | None = typer.Option(
        None,
        "--bind-mode",
        help="loopback | lan | tailnet | custom (default: what gateway start recorded)",
    ),
) -> None:
    """Stop the recorded gateway process."""
    from agentos.cli.gateway_cmd import stop_gateway

    stop_gateway(
        port=port,
        bind=bind,
        listen=listen,
        config_path=config_path,
        shutdown_timeout=shutdown_timeout,
        json_output=json_output,
        bind_mode=bind_mode,
    )


@gateway_app.command("restart")
def gateway_restart(
    port: int | None = typer.Option(
        None,
        "--port",
        "-p",
        help="Port to restart (default: config port, usually 18791)",
    ),
    bind: str | None = typer.Option(
        None,
        "--bind",
        "-b",
        help="Host to restart (default: config host, usually 127.0.0.1)",
    ),
    listen: str = typer.Option("", "--listen", help="Host to restart (wins over --bind)"),
    config_path: str | None = typer.Option(None, "--config", help="Override config path."),
    health_timeout: float = typer.Option(60.0, "--timeout", help="Readiness wait timeout"),
    shutdown_timeout: float = typer.Option(
        10.0, "--shutdown-timeout", help="Shutdown wait timeout"
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="In-place restart only: cancel active turns instead of draining them",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    bind_mode: str | None = typer.Option(
        None,
        "--bind-mode",
        help="loopback | lan | tailnet | custom (default: what gateway start recorded)",
    ),
) -> None:
    """Restart the gateway: the recorded process, or a healthy unmanaged one in place."""
    from agentos.cli.gateway_cmd import restart_gateway

    restart_gateway(
        port=port,
        bind=bind,
        listen=listen,
        config_path=config_path,
        health_timeout=health_timeout,
        shutdown_timeout=shutdown_timeout,
        force=force,
        json_output=json_output,
        bind_mode=bind_mode,
    )


# ── replay sub-app ────────────────────────────────────────────────────────────

app.add_typer(replay_app, name="replay")


# ── top-level commands ────────────────────────────────────────────────────────


@app.command("agent")
def agent(
    message: str = typer.Option(..., "--message", "-m", help="Message to send"),
    agent_id: str = typer.Option("main", "--agent", help="Agent identifier"),
    session_id: str = typer.Option("", "--session-id", help="Session key/id to use"),
    model: str = typer.Option("", "--model", help="Model override"),
    workspace: str = typer.Option("", "--workspace", help="Workspace root for this run"),
    workspace_strict: bool | None = typer.Option(
        None,
        "--workspace-strict/--no-workspace-strict",
        help="Restrict read-side file tools to --workspace",
    ),
    workspace_lockdown: bool = typer.Option(
        False,
        "--workspace-lockdown",
        help=(
            "Opt in to automation write containment: writes must stay under "
            "--workspace or --scratch-dir."
        ),
    ),
    scratch_dir: str = typer.Option(
        "",
        "--scratch-dir",
        help="Directory for temporary scripts, logs, debug output, and candidate patches.",
    ),
    timeout: float | None = typer.Option(
        None, "--timeout", "-T", help="Total agent timeout in seconds (0=unlimited)"
    ),
    max_iterations: int | None = typer.Option(
        None,
        "--max-iterations",
        min=0,
        help="Maximum agent model/tool loop iterations (0=unlimited)",
    ),
    iteration_timeout_seconds: float | None = typer.Option(
        None,
        "--iteration-timeout-seconds",
        help="Per-iteration timeout in seconds (one LLM call + its tool executions)",
    ),
    tool_timeout_seconds: float | None = typer.Option(
        None,
        "--tool-timeout-seconds",
        help="Per-tool execution timeout in seconds",
    ),
    request_timeout_seconds: float | None = typer.Option(
        None,
        "--request-timeout-seconds",
        help="Single LLM HTTP/streaming request timeout in seconds",
    ),
    max_provider_retries: int | None = typer.Option(
        None,
        "--max-provider-retries",
        min=0,
        help="Maximum provider-level retries for transient errors",
    ),
    length_capped_continuations: int | None = typer.Option(
        None,
        "--length-capped-continuations",
        min=1,
        help="Maximum automatic continuations after provider output reaches its length limit",
    ),
    thinking: str = typer.Option(
        "",
        "--thinking",
        help="Thinking level override: off|minimal|low|medium|high|xhigh|adaptive",
    ),
    transcript_path: str = typer.Option(
        "", "--transcript-path", help="Write benchmark-compatible JSONL transcript"
    ),
    usage_path: str = typer.Option("", "--usage-path", help="Write usage JSON to this file"),
    session_db_path: str = typer.Option(
        ":memory:",
        "--session-db-path",
        help="Persistent session SQLite path for cross-invocation replay",
    ),
    no_memory_capture: bool = typer.Option(
        False,
        "--no-memory-capture",
        help="Do not write this invocation to durable searchable memory",
    ),
    file_paths: list[str] = typer.Option(
        [],
        "--file",
        "-f",
        help="Attach a local file; repeat for multiple files",
    ),
    unattended: bool = typer.Option(
        True,
        "--unattended/--interactive",
        help=(
            "Run without a live approval surface. Unattended is the default for "
            "single-shot automation."
        ),
    ),
    stateless: bool = typer.Option(
        False,
        "--stateless/--no-stateless",
        help="Use clean-room prompt bootstrap; does not change --unattended semantics.",
    ),
    clean_room: bool = typer.Option(
        False,
        "--clean-room",
        help="Alias for --stateless.",
    ),
    stateless_keep_project_rules: bool = typer.Option(
        False,
        "--stateless-keep-project-rules",
        help="With clean-room bootstrap, keep AGENTS.md project rules only.",
    ),
    permissions: str | None = typer.Option(
        None,
        "--permissions",
        help=(
            "Permission profile for single-shot runs: restricted, bypass, or full. "
            "Defaults to AGENTOS_AGENT_PERMISSIONS, then permissions.default_mode."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Run a single agent turn for automation."""
    run_agent_command(
        message=message,
        agent_id=agent_id,
        session_id=session_id,
        model=model,
        workspace=workspace,
        workspace_strict=workspace_strict,
        workspace_lockdown=workspace_lockdown,
        scratch_dir=scratch_dir,
        thinking=thinking,
        timeout=timeout,
        max_iterations=max_iterations,
        iteration_timeout_seconds=iteration_timeout_seconds,
        tool_timeout_seconds=tool_timeout_seconds,
        request_timeout_seconds=request_timeout_seconds,
        max_provider_retries=max_provider_retries,
        length_capped_continuations=length_capped_continuations,
        transcript_path=transcript_path,
        usage_path=usage_path,
        session_db_path=session_db_path,
        no_memory_capture=no_memory_capture,
        file_paths=file_paths,
        unattended=unattended,
        stateless=stateless,
        clean_room=clean_room,
        stateless_keep_project_rules=stateless_keep_project_rules,
        permissions=permissions,
        json_output=json_output,
    )


@app.command("chat")
def chat(
    model: str = typer.Option("", "--model", "-m", help="Model override"),
    session_id: str = typer.Option("", "--session", "-s", help="Resume session"),
    standalone: bool = typer.Option(False, "--standalone", help="Direct Agent without gateway"),
    workspace: str = typer.Option("", "--workspace", help="Workspace root for standalone tools"),
    workspace_strict: bool | None = typer.Option(
        None,
        "--workspace-strict/--no-workspace-strict",
        help="Restrict read-side file tools to --workspace in standalone mode",
    ),
    timeout: float | None = typer.Option(
        None, "--timeout", "-T", help="Total agent timeout in seconds (0=unlimited)"
    ),
) -> None:
    """Start interactive chat mode."""
    from agentos.cli.chat_cmd import run_chat

    run_chat(
        model=model,
        session_id=session_id,
        standalone=standalone,
        workspace=workspace,
        workspace_strict=workspace_strict,
        timeout=timeout,
    )


@app.command("reset")
def reset_cmd(
    key: str = typer.Option(..., "--key", help="Session key to reset."),
    gateway_url: str = typer.Option(
        "http://localhost:18791", "--gateway", envvar="AGENTOS_GATEWAY_URL"
    ),
) -> None:
    """Reset a session, rotating it to a fresh transcript.

    Exit codes: 0 on success, 1 when the gateway refuses the reset
    (session preserved).
    """
    import asyncio

    from agentos.cli.gateway_client import GatewayClient, GatewayRPCError
    from agentos.cli.url_utils import normalize_gateway_url

    async def _go():
        client = GatewayClient()
        try:
            await client.connect(normalize_gateway_url(gateway_url))
            return await client.reset_session(key)
        finally:
            await client.close()

    try:
        result = asyncio.run(_go())
    except GatewayRPCError as exc:
        data = exc.data or {}
        typer.secho(f"\u2717 Reset aborted: {exc.message}", fg=typer.colors.RED)
        typer.echo(f"  Session preserved: {data.get('session_id', '?')}")
        raise typer.Exit(1)

    payload = result
    typer.secho(
        f"\u2713 Session reset ({payload.get('previous_session_id', '?')} \u2192 "
        f"{payload.get('session_id', '?')}).",
        fg=typer.colors.GREEN,
    )
    if payload.get("reset_mode") == "archive_only":
        typer.echo(f"  Archived {payload.get('message_count', 0)} message(s) before rotating.")


if __name__ == "__main__":
    app()
