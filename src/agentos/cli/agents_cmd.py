"""CLI: agentos agents list/add/delete/bind/unbind/bindings/team."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.tree import Tree

from agentos.agents import roles as agent_roles
from agentos.agents.registry import AgentRegistry
from agentos.cli.gateway_rpc import confirm_or_exit
from agentos.gateway.bindings import UnknownBindingAgentError, describe_match
from agentos.gateway.config import BindingMatch
from agentos.onboarding.config_store import (
    ConfigChangedError,
    config_file_bytes,
    default_config_path,
    load_config,
    persist_config_unchanged_since,
)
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


def _agents_tree(agents: list[dict[str, Any]], title: str) -> Tree:
    """Agents as a tree: a delegating agent with the agents it created beside it.

    An edge is an ``allow_agents`` entry naming an agent written by the same
    template (same ``createdBy``), so a hand-written allow list does not
    reshape the tree. Everything else is a root.
    """
    by_id = {str(a.get("id")): a for a in agents}
    parent_of: dict[str, str] = {}
    for agent in agents:
        group = agent.get("createdBy")
        allowed = (agent.get("subagents") or {}).get("allow_agents") or []
        for child_id in allowed:
            child = by_id.get(str(child_id))
            if (
                group
                and child is not None
                and child.get("createdBy") == group
                and child_id != agent.get("id")
                and child_id not in parent_of
            ):
                parent_of[str(child_id)] = str(agent.get("id"))

    def _label(agent: dict[str, Any]) -> str:
        text = f"{agent.get('id')}  ({agent.get('name') or agent.get('id')})"
        if agent.get("createdBy"):
            text += f"  [{agent.get('createdVia', 'template')}: {agent['createdBy']}]"
        return escape(text)

    def _attach(node: Tree, agent_id: str, seen: set[str]) -> None:
        for child_id, parent in parent_of.items():
            if parent == agent_id and child_id not in seen:
                seen.add(child_id)
                _attach(node.add(_label(by_id[child_id])), child_id, seen)

    root = Tree(title)
    seen: set[str] = set()
    for agent in agents:
        agent_id = str(agent.get("id"))
        if agent_id in parent_of or agent_id in seen:
            continue
        seen.add(agent_id)
        _attach(root.add(_label(agent)), agent_id, seen)
    for agent in agents:  # a delegation cycle leaves no root; show its members anyway
        agent_id = str(agent.get("id"))
        if agent_id not in seen:
            seen.add(agent_id)
            _attach(root.add(_label(agent)), agent_id, seen)
    return root


def _refuse_agent_session(action: str) -> None:
    """Agents are the operator's to define: refuse from inside an agent's own session.

    The CLI writes the config file directly, so the gateway's RPC gate never
    sees it; this is the same check ``gateway_client`` uses to decide that a
    process is an agent's (its session variables, or a running gateway among
    its ancestors).
    """
    from agentos.cli.gateway_client import agent_session_marker

    if agent_session_marker() is not None:
        _fail(
            ValueError(
                f"{action} is the user's to do; an agent cannot change agent definitions. "
                "Ask the user to run it in their own terminal."
            )
        )


def _load_registry(config_path: Path | None) -> tuple[Path, Any, AgentRegistry]:
    target = config_path or default_config_path()
    cfg = load_config(target)
    return target, cfg, AgentRegistry(cfg, config_path=target, persist_changes=False)


def _load_for_write(config_path: Path | None) -> tuple[Path, Any, AgentRegistry, bytes | None]:
    """:func:`_load_registry` plus the file as read, for :func:`_persist_agents_config`.

    The bytes are read first: a write that lands while the config is being
    parsed then differs from them, and the save refuses it.
    """
    base = config_file_bytes(config_path or default_config_path())
    target, cfg, registry = _load_registry(config_path)
    return target, cfg, registry, base


def _fail(exc: Exception) -> None:
    typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=2) from exc


def _persist_agents_config(cfg: Any, target: Path, base: bytes | None, *, quiet: bool) -> Any:
    """Write *cfg*, refusing when the file is no longer *base*: another run wrote it."""
    try:
        if not quiet:
            return persist_config_unchanged_since(cfg, base, path=target, restart_required=True)
        with redirect_stdout(StringIO()):
            return persist_config_unchanged_since(cfg, base, path=target, restart_required=True)
    except (ConfigChangedError, OSError) as exc:
        _fail(exc)


@agents_app.command("list")
def agents_list(
    show_bindings: bool = typer.Option(
        False, "--bindings", help="Also show the routing bindings of each agent."
    ),
    tree: bool = typer.Option(
        False,
        "--tree",
        help=(
            "Show template-made agents under the agent that delegates to them "
            "(ignores --bindings; --json takes precedence)."
        ),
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
    if tree:
        console.print(_agents_tree(agents, f"Agents in {target}"))
        return
    table = Table(title=f"Agents in {target}")
    table.add_column("id", no_wrap=True)
    table.add_column("name", no_wrap=True)
    table.add_column("type", no_wrap=True)
    table.add_column("enabled", no_wrap=True)
    table.add_column("provider", no_wrap=True)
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
            str(agent.get("provider") or ""),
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
    provider: str | None = typer.Option(
        None, "--provider", help="Override the gateway provider. Requires --model."
    ),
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
    role: str | None = typer.Option(
        None,
        "--role",
        help=f"Seed a bundled role into the workspace ({', '.join(agent_roles.ROLE_NAMES)}).",
    ),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    config_path: Path | None = typer.Option(None, "--config"),
) -> None:
    """Add a durable agent entry to config."""
    _refuse_agent_session("Adding an agent")
    target, cfg, registry, base = _load_for_write(config_path)
    application: agent_roles.RoleApplication | None = None
    try:
        matches = [_parse_bind_spec(spec) for spec in bind or []]
        template = agent_roles.load_role(role) if role else None
        agent = asyncio.run(
            registry.create_agent(
                agent_id=agent_id,
                name=name or (template.title if template else None),
                description=description or (template.description if template else None),
                model=model,
                provider=provider,
                workspace=str(workspace) if workspace is not None else None,
                skills=None if skills is None else skills.split(","),
                created_via="template" if template else "operator",
                created_by=template.name if template else None,
            )
        )
        bindings = [
            asyncio.run(registry.add_binding(agent_id=agent["id"], match=match))
            for match in matches
        ]
        if template is not None:
            application = agent_roles.apply_role(
                registry.get_agent_workspace(agent["id"]), template
            )
    except (ValueError, KeyError) as exc:
        _fail(exc)
    if bindings:
        agent["bindings"] = bindings
    if application is not None:
        agent["role"] = {
            "name": role,
            "written": list(application.written),
            "kept": list(application.kept),
        }

    try:
        persist = _persist_agents_config(cfg, target, base, quiet=json_output)
    except BaseException:
        if application is not None:
            agent_roles.rollback_role(application)
        raise
    if json_output:
        _print_json(agent)
        return

    typer.echo(f"Agent saved: {agent['id']}")
    if application is not None:
        typer.echo(f"Role {role}: wrote {', '.join(application.written) or 'nothing'}")
        if application.kept:
            typer.echo(f"Kept existing: {', '.join(application.kept)}")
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
    _refuse_agent_session("Deleting an agent")
    confirm_or_exit(
        f"Delete agent {agent_id!r} from config?",
        yes=force,
        json_output=json_output,
        flag="--force",
    )
    # Read after the prompt: a write while it waited is not a change under us.
    target, cfg, registry, base = _load_for_write(config_path)

    pruned: list[str] = []
    try:
        pruned = asyncio.run(registry.delete_agent(agent_id))
    except (ValueError, KeyError) as exc:
        _fail(exc)

    persist = _persist_agents_config(cfg, target, base, quiet=json_output)
    payload = {
        "id": normalize_agent_id(agent_id),
        "deleted": True,
        "workspaceDeleted": False,
        "stateDeleted": False,
        "removedFromAllowAgents": pruned,
    }
    if json_output:
        _print_json(payload)
        return

    typer.echo(f"Agent deleted: {agent_id}")
    if pruned:
        typer.echo(f"Removed from allow_agents of: {', '.join(pruned)}")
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
    _refuse_agent_session("Binding a channel to an agent")
    target, cfg, registry, base = _load_for_write(config_path)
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
    persist = _persist_agents_config(cfg, target, base, quiet=json_output)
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
    _refuse_agent_session("Removing a routing binding")
    target, cfg, registry, base = _load_for_write(config_path)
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

    persist = _persist_agents_config(cfg, target, base, quiet=json_output)
    if json_output:
        _print_json({"removed": removed})
        return
    for binding in removed:
        typer.echo(f"Unbound: {_match_text(binding)} -> {binding['agentId']}")
    typer.echo(f"Config: {persist.path}")
    _print_routing_restart_notice()


team_app = typer.Typer(
    help="Set up a coordinator with researcher, writer and reviewer agents, or your own roles."
)
agents_app.add_typer(team_app, name="team")


def _custom_team_members(
    roles_file: Path,
    cfg: Any,
    prefix: str | None,
    coordinator: str | None,
    root: Path | None,
    default_workspace: Callable[[str], Path],
) -> list[agent_roles.TeamMember]:
    """The members a ``--roles`` file describes, checked as ``team.create`` from chat is."""
    import tomllib

    from agentos.agents.setup_ops import (
        SetupOperationError,
        custom_roles,
        parse_team_roles,
        unknown_skills,
    )

    try:
        data = tomllib.loads(roles_file.expanduser().read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"Cannot read {roles_file}: {exc}") from exc
    extra = sorted(set(data) - {"roles", "coordinator"})
    if extra:
        raise ValueError(f"{roles_file}: unsupported key(s) {', '.join(extra)}; use [[roles]]")
    try:
        roles = parse_team_roles(data.get("roles"))
    except SetupOperationError as exc:
        raise ValueError(f"{roles_file}: {exc}") from exc
    lead = coordinator or data.get("coordinator")
    if lead is not None and not isinstance(lead, str):
        raise ValueError(f"{roles_file}: coordinator must be a role id")
    operation = {"op": "team.create", "roles": roles}
    installed = _installed_skill_names(cfg)
    missing = unknown_skills([operation], installed) if installed is not None else []
    if missing:
        raise ValueError(
            f"Unknown skill(s) {', '.join(missing)}: no installed skill has that name "
            "(see `agentos skills list`)"
        )
    return agent_roles.plan_custom_team(
        custom_roles(operation),
        prefix=prefix,
        coordinator=lead,
        workspace_root=root,
        default_workspace=default_workspace,
    )


def _installed_skill_names(cfg: Any) -> list[str] | None:
    """Every skill the gateway would load, or ``None`` when they cannot be listed."""
    try:
        from agentos.cli.doctor_cmd import _local_skill_loader

        return [skill.name for skill in _local_skill_loader(cfg).load_all()]
    except Exception:  # noqa: BLE001 - no list: the doctor reports unknown names later
        return None


def _team_parallelism_lines(
    coordinator_id: str, parallelism: agent_roles.TeamParallelism
) -> list[str]:
    """How many specialists the coordinator runs at once, and what holds it back."""
    source = (
        "subagents.max_concurrent_children"
        if parallelism.setting is not None
        else f"the default lane, {parallelism.default_key}"
    )
    lines = [
        f"{coordinator_id} runs up to {parallelism.limit} specialist"
        f"{'' if parallelism.limit == 1 else 's'} at once ({source})."
    ]
    note = parallelism.note(coordinator_id)
    if note:
        lines.append(f"Note: {note}. Raise them to run the whole team at once.")
    return lines


@team_app.command("create")
def team_create(
    prefix: str | None = typer.Option(
        None, "--prefix", help="Prefix the ids: --prefix editorial -> editorial-coordinator, ..."
    ),
    coordinator: str | None = typer.Option(
        None,
        "--coordinator",
        help="Id of the coordinator (default: coordinator; with --roles, the first role).",
    ),
    roles_file: Path | None = typer.Option(
        None,
        "--roles",
        help="TOML file of custom roles ([[roles]] with id, name, description, persona, "
        "instructions, skills, model, avatar; at most 12).",
    ),
    workspace_root: Path | None = typer.Option(
        None,
        "--workspace-root",
        help="Directory holding one workspace per agent, as <dir>/<id> (default: each agent's "
        "own default workspace, <workspace>-<id> beside the main one).",
    ),
    non_interactive: bool = typer.Option(
        False, "--non-interactive", help="Do not ask for confirmation."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
    config_path: Path | None = typer.Option(None, "--config"),
) -> None:
    """Create a coordinator, researcher, writer and reviewer in one config write.

    With --roles, create your own roles instead: the coordinator (the first
    role, or --coordinator) may hand work to every other one. Every id is
    checked before anything is written; if any step fails nothing is left
    behind, neither config nor workspaces.
    """
    from agentos.agents.scope import resolve_agent_workspace_dir

    _refuse_agent_session("Creating a team")

    target, cfg, registry, base = _load_for_write(config_path)
    applications: list[agent_roles.RoleApplication] = []
    try:

        def default_workspace(agent_id: str) -> Path:
            return resolve_agent_workspace_dir(agent_id, cfg)

        if roles_file is not None:
            members = _custom_team_members(
                roles_file, cfg, prefix, coordinator, workspace_root, default_workspace
            )
        else:
            ids = agent_roles.team_ids(prefix, coordinator)
            members = agent_roles.plan_team(
                ids, workspace_root=workspace_root, default_workspace=default_workspace
            )
        taken = [m.agent_id for m in members if any(a.id == m.agent_id for a in cfg.agents)]
        if taken:
            raise ValueError(
                f"Agent id(s) already exist: {', '.join(taken)}. Nothing was changed; "
                "choose another --prefix or --coordinator."
            )
        for member in members:
            agent_roles.check_workspace(member.workspace)
    except (ValueError, KeyError) as exc:
        _fail(exc)

    coordinator_id = next(m.agent_id for m in members if m.is_coordinator)
    parallelism = agent_roles.team_parallelism(len(members) - 1, cfg)
    at_once = _team_parallelism_lines(coordinator_id, parallelism)
    if not (non_interactive or json_output):
        typer.echo("This will create:")
        for member in members:
            typer.echo(f"  {member.agent_id:<24} {member.role:<11} {member.workspace}")
        for line in at_once:
            typer.echo(line)
        confirm_or_exit("Create these agents?", yes=False, flag="--non-interactive")

    try:
        for member in members:
            template = agent_roles.member_template(member, members)
            applications.append(agent_roles.apply_role(member.workspace, template))
        created = asyncio.run(
            registry.create_agents(agent_roles.team_entries(members, parallelism=parallelism))
        )
        persist = _persist_agents_config(cfg, target, base, quiet=json_output)
    except BaseException as exc:
        for application in reversed(applications):
            agent_roles.rollback_role(application)
        if isinstance(exc, ValueError | KeyError | OSError):
            _fail(exc)
        raise

    hint_message = "Research our top three competitors and draft a one-page summary."
    hints = {
        "talk": f'agentos agent --agent {coordinator_id} --message "{hint_message}"',
        "bind": f"agentos agents bind --agent {coordinator_id} --channel <type> [--account NAME]",
    }
    if json_output:
        _print_json(
            {
                "coordinator": coordinator_id,
                "agents": created,
                "kept": {
                    member.agent_id: list(application.kept)
                    for member, application in zip(members, applications, strict=True)
                    if application.kept
                },
                "specialistsAtOnce": parallelism.limit,
                "concurrencyNote": parallelism.note(coordinator_id),
                "config": str(persist.path),
                "hints": hints,
                "restartRequired": True,
            }
        )
        return

    typer.echo(f"Team created: {len(created)} agents")
    for member in members:
        typer.echo(f"  {member.agent_id:<24} {member.role:<11} {member.workspace}")
    for member, application in zip(members, applications, strict=True):
        if application.kept:
            typer.echo(f"Kept existing in {member.agent_id}: {', '.join(application.kept)}")
    for line in at_once:
        typer.echo(line)
    typer.echo(f"Config: {persist.path}")
    if persist.backup_path:
        typer.echo(f"Backup: {persist.backup_path}")
    typer.echo("")
    typer.echo(f"Talk to the coordinator:\n  {hints['talk']}")
    typer.echo(f"Route a channel to it:\n  {hints['bind']}")
    _print_restart_notice()
