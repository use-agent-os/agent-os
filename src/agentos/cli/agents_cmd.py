"""CLI: agentos agents list/add/delete/bind/unbind/bindings."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from agentos.agents.registry import AgentRegistry
from agentos.gateway.bindings import UnknownBindingAgentError, describe_match
from agentos.gateway.config import BindingMatch
from agentos.onboarding.config_store import default_config_path, load_config, persist_config
from agentos.session.keys import normalize_agent_id

agents_app = typer.Typer(help="Manage durable agents.")


def _print_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False, default=str))


def _print_restart_notice() -> None:
    typer.secho(
        "Agent changes require restarting the gateway to take effect.",
        fg=typer.colors.YELLOW,
    )


def _print_routing_restart_notice() -> None:
    typer.secho(
        "Routing changes require restarting the gateway to take effect.",
        fg=typer.colors.YELLOW,
    )


def _match_text(summary: dict[str, Any]) -> str:
    return describe_match(BindingMatch(**_snake_match(summary["match"])))


def _snake_match(match: dict[str, Any]) -> dict[str, Any]:
    names = {
        "peerKind": "peer_kind",
        "peerId": "peer_id",
        "guildId": "guild_id",
        "teamId": "team_id",
    }
    return {names.get(key, key): value for key, value in match.items()}


def _parse_bind_spec(spec: str) -> BindingMatch:
    """``TYPE[:ACCOUNT][:group=ID|:direct=ID]`` -> a binding match.

    Only the first ``group=`` / ``direct=`` part is structural: the peer id is
    everything after its ``=``, so it may itself contain ``:``.
    """
    usage = f"Invalid --bind {spec!r}: use TYPE[:ACCOUNT][:group=ID|:direct=ID]"
    head, peer_kind, peer = spec, None, None
    found = re.search(r"(?:^|:)\s*(group|direct)\s*=", spec)
    if found is not None:
        head, peer_kind, peer = spec[: found.start()], found.group(1), spec[found.end() :]
        if not peer.strip():
            raise ValueError(f"Invalid --bind {spec!r}: the peer part is group=ID or direct=ID")
    parts = [part.strip() for part in head.split(":")]
    if not parts[0] or len(parts) > 2:
        raise ValueError(usage)
    if len(parts) == 2 and "=" in parts[1]:
        raise ValueError(f"Invalid --bind {spec!r}: the peer part is group=ID or direct=ID")
    fields: dict[str, Any] = {"channel": parts[0]}
    if len(parts) == 2 and parts[1]:
        fields["account"] = parts[1]
    if peer_kind is not None:
        fields["peer_kind"] = peer_kind
        fields["peer_id"] = str(peer).strip()
    return BindingMatch(**fields)


def _match_from_options(
    *,
    channel: str | None,
    account: str | None,
    peer_kind: str | None,
    peer: str | None,
    guild: str | None,
    team: str | None,
) -> BindingMatch:
    if not channel:
        raise ValueError("--channel is required")
    if peer_kind is not None and peer_kind.strip().lower() not in {"direct", "group"}:
        raise ValueError("--peer-kind must be direct or group")
    return BindingMatch.model_validate(
        {
            "channel": channel,
            "account": account,
            "peer_kind": peer_kind,
            "peer_id": peer,
            "guild_id": guild,
            "team_id": team,
        }
    )


def _agent_warning(cfg: Any, agent_id: str) -> str | None:
    if agent_id == "main":
        return None
    entry = next((a for a in cfg.agents if a.id == agent_id), None)
    if entry is None:
        return (
            f'Warning: agent "{agent_id}" does not exist yet; until you add it (agentos '
            "agents add) the matched chats stay with the channel entry's agent_id."
        )
    if not entry.enabled:
        return (
            f'Warning: agent "{agent_id}" is disabled; while it is, the matched chats stay '
            "with the channel entry's agent_id."
        )
    return None


def _load_registry(config_path: Path | None) -> tuple[Path, Any, AgentRegistry]:
    target = config_path or default_config_path()
    cfg = load_config(target)
    return target, cfg, AgentRegistry(cfg, config_path=target, persist_changes=False)


def _fail(exc: Exception) -> None:
    typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=2) from exc


def _persist_agents_config(cfg: Any, target: Path, *, quiet: bool) -> Any:
    if not quiet:
        return persist_config(cfg, path=target, restart_required=True)
    with redirect_stdout(StringIO()):
        return persist_config(cfg, path=target, restart_required=True)


@agents_app.command("list")
def agents_list(
    show_bindings: bool = typer.Option(
        False, "--bindings", help="Also show the routing bindings of each agent."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    config_path: Path | None = typer.Option(None, "--config"),
) -> None:
    """List configured agents."""
    target, _, registry = _load_registry(config_path)
    agents = asyncio.run(registry.list_agents(include_builtin=True))
    if show_bindings:
        bindings = asyncio.run(registry.list_bindings())
        for agent in agents:
            agent["bindings"] = [b for b in bindings if b["agentId"] == agent.get("id")]

    if json_output:
        _print_json(agents)
        return

    console = Console(width=200, force_terminal=False)
    table = Table(title=f"Agents in {target}")
    table.add_column("id", no_wrap=True)
    table.add_column("name", no_wrap=True)
    table.add_column("type", no_wrap=True)
    table.add_column("enabled", no_wrap=True)
    table.add_column("model", no_wrap=True)
    table.add_column("workspace")
    if show_bindings:
        table.add_column("bindings")
    for agent in agents:
        row = [
            str(agent.get("id", "")),
            str(agent.get("name", "")),
            str(agent.get("type", "")),
            str(agent.get("enabled", True)),
            str(agent.get("model") or ""),
            str(agent.get("workspace") or ""),
        ]
        if show_bindings:
            row.append("\n".join(_match_text(b) for b in agent["bindings"]))
        table.add_row(*row)
    console.print(table)


@agents_app.command("add")
def agents_add(
    agent_id: str = typer.Argument(..., help="Agent id to add."),
    model: str | None = typer.Option(None, "--model", help="Default model for this agent."),
    workspace: Path | None = typer.Option(None, "--workspace", help="Workspace directory."),
    name: str | None = typer.Option(None, "--name", help="Display name."),
    description: str | None = typer.Option(None, "--description", help="Agent description."),
    bind: list[str] | None = typer.Option(
        None,
        "--bind",
        help="Route a channel to this agent: TYPE[:ACCOUNT][:group=ID|:direct=ID]. Repeatable.",
    ),
    skills: str | None = typer.Option(
        None,
        "--skills",
        help='Comma-separated skills this agent is offered (default: all); "" for none.',
    ),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    config_path: Path | None = typer.Option(None, "--config"),
) -> None:
    """Add a durable agent entry to config."""
    target, cfg, registry = _load_registry(config_path)
    try:
        matches = [_parse_bind_spec(spec) for spec in bind or []]
        agent = asyncio.run(
            registry.create_agent(
                agent_id=agent_id,
                name=name,
                description=description,
                model=model,
                workspace=str(workspace) if workspace is not None else None,
                skills=None if skills is None else skills.split(","),
            )
        )
        bindings = [
            asyncio.run(registry.add_binding(agent_id=agent["id"], match=match))
            for match in matches
        ]
    except (ValueError, KeyError) as exc:
        _fail(exc)
    if bindings:
        agent["bindings"] = bindings

    persist = _persist_agents_config(cfg, target, quiet=json_output)
    if json_output:
        _print_json(agent)
        return

    typer.echo(f"Agent saved: {agent['id']}")
    for binding in bindings:
        typer.echo(f"Bound: {_match_text(binding)} -> {agent['id']}")
    typer.echo(f"Config: {persist.path}")
    if persist.backup_path:
        typer.echo(f"Backup: {persist.backup_path}")
    _print_restart_notice()


@agents_app.command("delete")
def agents_delete(
    agent_id: str = typer.Argument(..., help="Agent id to delete."),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation."),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    config_path: Path | None = typer.Option(None, "--config"),
) -> None:
    """Delete a durable agent entry from config."""
    target, cfg, registry = _load_registry(config_path)
    if not force:
        typer.confirm(f"Delete agent {agent_id!r} from config?", abort=True)

    try:
        asyncio.run(registry.delete_agent(agent_id))
    except (ValueError, KeyError) as exc:
        _fail(exc)

    persist = _persist_agents_config(cfg, target, quiet=json_output)
    payload = {
        "id": normalize_agent_id(agent_id),
        "deleted": True,
        "workspaceDeleted": False,
        "stateDeleted": False,
    }
    if json_output:
        _print_json(payload)
        return

    typer.echo(f"Agent deleted: {agent_id}")
    typer.echo(f"Config: {persist.path}")
    typer.echo("Workspace and state were left untouched.")
    _print_restart_notice()


@agents_app.command("bindings")
def agents_bindings(
    agent_id: str | None = typer.Option(None, "--agent", help="Only this agent's bindings."),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    config_path: Path | None = typer.Option(None, "--config"),
) -> None:
    """List routing bindings in the order they are tried."""
    from agentos.gateway.bindings import BINDING_TIERS

    target, _, registry = _load_registry(config_path)
    bindings = asyncio.run(registry.list_bindings(agent_id=agent_id))
    if json_output:
        _print_json(bindings)
        return
    if not bindings:
        typer.echo("No bindings: every channel answers as its entry's agent_id.")
        return
    ordered = sorted(bindings, key=lambda b: (BINDING_TIERS.index(b["tier"]), b["index"]))
    console = Console(width=200, force_terminal=False)
    table = Table(title=f"Bindings in {target} (tried top to bottom)")
    table.add_column("#", no_wrap=True)
    table.add_column("agent", no_wrap=True)
    table.add_column("tier", no_wrap=True)
    table.add_column("match")
    table.add_column("comment")
    for binding in ordered:
        table.add_row(
            str(binding["index"]),
            str(binding["agentId"]),
            str(binding["tier"]),
            _match_text(binding),
            str(binding.get("comment") or ""),
        )
    console.print(table)


@agents_app.command("bind")
def agents_bind(
    agent_id: str = typer.Option(..., "--agent", help="Agent that answers the matched chats."),
    channel: str = typer.Option(..., "--channel", help="Channel type, e.g. telegram or slack."),
    account: str | None = typer.Option(
        None, "--account", help="Channel entry name; omit for every entry of that type."
    ),
    peer_kind: str | None = typer.Option(None, "--peer-kind", help="direct or group."),
    peer: str | None = typer.Option(
        None, "--peer", help="Group/channel id, or a DM sender id (needs --peer-kind)."
    ),
    guild: str | None = typer.Option(None, "--guild", help="Discord guild id."),
    team: str | None = typer.Option(None, "--team", help="Slack workspace (team) id."),
    comment: str | None = typer.Option(None, "--comment", help="Note stored with the rule."),
    force: bool = typer.Option(
        False, "--force", help="Write the rule even if no [[agents]] entry defines --agent yet."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    config_path: Path | None = typer.Option(None, "--config"),
) -> None:
    """Route matching inbound channel messages to an agent."""
    target, cfg, registry = _load_registry(config_path)
    try:
        match = _match_from_options(
            channel=channel,
            account=account,
            peer_kind=peer_kind,
            peer=peer,
            guild=guild,
            team=team,
        )
        binding = asyncio.run(
            registry.add_binding(agent_id=agent_id, match=match, comment=comment, force=force)
        )
    except UnknownBindingAgentError as exc:
        _fail(ValueError(f"{exc} with --force"))
    except (ValueError, KeyError) as exc:
        _fail(exc)

    warning = _agent_warning(cfg, binding["agentId"])
    persist = _persist_agents_config(cfg, target, quiet=json_output)
    if json_output:
        _print_json({**binding, "warnings": [warning] if warning else []})
        return
    typer.echo(f"Bound: {_match_text(binding)} -> {binding['agentId']} ({binding['tier']} tier)")
    if warning:
        typer.secho(warning, fg=typer.colors.YELLOW)
    typer.echo(f"Config: {persist.path}")
    if persist.backup_path:
        typer.echo(f"Backup: {persist.backup_path}")
    _print_routing_restart_notice()


@agents_app.command("unbind")
def agents_unbind(
    agent_id: str | None = typer.Option(None, "--agent", help="Agent whose binding to remove."),
    channel: str | None = typer.Option(None, "--channel", help="Channel type of the rule."),
    account: str | None = typer.Option(None, "--account", help="Channel entry name."),
    peer_kind: str | None = typer.Option(None, "--peer-kind", help="direct or group."),
    peer: str | None = typer.Option(None, "--peer", help="Group/channel id or DM sender id."),
    guild: str | None = typer.Option(None, "--guild", help="Discord guild id."),
    team: str | None = typer.Option(None, "--team", help="Slack workspace (team) id."),
    index: int | None = typer.Option(
        None,
        "--index",
        help=(
            "Remove only the rule with this # (agentos agents bindings); --agent and the "
            "match flags, when given, must be that rule's."
        ),
    ),
    remove_all: bool = typer.Option(
        False, "--all", help="Remove every binding of --agent instead of one rule."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    config_path: Path | None = typer.Option(None, "--config"),
) -> None:
    """Remove a routing binding (the rule with exactly these match fields)."""
    target, cfg, registry = _load_registry(config_path)
    match_flags = {
        "--account": account,
        "--peer-kind": peer_kind,
        "--peer": peer,
        "--guild": guild,
        "--team": team,
    }
    try:
        if remove_all:
            if not agent_id:
                raise ValueError("--all needs --agent")
            if index is not None:
                raise ValueError("--all and --index cannot be combined")
            given = [flag for flag, value in {"--channel": channel, **match_flags}.items() if value]
            if given:
                raise ValueError(f"--all removes every binding of --agent; drop {', '.join(given)}")
            match = None
        elif channel is None and index is not None:
            given = [flag for flag, value in match_flags.items() if value]
            if given:
                raise ValueError(f"{', '.join(given)} needs --channel")
            match = None
        else:
            match = _match_from_options(
                channel=channel,
                account=account,
                peer_kind=peer_kind,
                peer=peer,
                guild=guild,
                team=team,
            )
        if index is not None:
            removed = [
                asyncio.run(registry.remove_binding_at(index, agent_id=agent_id, match=match))
            ]
        else:
            removed = asyncio.run(registry.remove_bindings(agent_id=agent_id, match=match))
    except KeyError as exc:
        detail = exc.args[0] if exc.args and index is not None else "No binding matches"
        _fail(ValueError(f"{detail}; see `agentos agents bindings`"))
    except ValueError as exc:
        _fail(exc)

    persist = _persist_agents_config(cfg, target, quiet=json_output)
    if json_output:
        _print_json({"removed": removed})
        return
    for binding in removed:
        typer.echo(f"Unbound: {_match_text(binding)} -> {binding['agentId']}")
    typer.echo(f"Config: {persist.path}")
    _print_routing_restart_notice()
