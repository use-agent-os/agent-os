"""Typed setup operations an agent proposes, and the one path that applies them.

An agent never writes config. ``propose_setup`` files a list of these
operations; once the operator approves it, :func:`apply_operations` runs them
through the same :class:`AgentRegistry` methods and team preset the CLI uses.
:func:`parse_operations` is the closed schema: an operation names one of
:data:`OPERATION_NAMES` and carries only the fields that operation accepts.
Nothing here touches the gateway; the proposal service in
``agentos.gateway.setup_proposals`` owns the store, the TTL and the decision.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from agentos.agents import roles as agent_roles
from agentos.agents.registry import AgentRegistry
from agentos.agents.scope import resolve_agent_workspace_dir
from agentos.agents.setup_schema import (
    DELEGATION_MODES,
    MATCH_FIELDS,
    MAX_OPERATIONS,
    OPERATION_FIELDS,
    OPERATION_NAMES,
    SESSION_FIELDS,
    SESSION_VISIBILITIES,
)
from agentos.gateway.config import (
    AgentBinding,
    AgentEntryConfig,
    AgentSubagentDefaults,
    BindingMatch,
    GatewayConfig,
    SessionAccessConfig,
)
from agentos.session.keys import normalize_agent_id


class SetupOperationError(ValueError):
    """An operation the schema, the config or the registry refuses; the message is for the user."""


@dataclass(frozen=True)
class Requester:
    """Who filed a proposal: the agent, its session and the kind of turn that asked."""

    agent_id: str
    session_key: str | None
    caller_kind: str | None


def parse_operations(raw: Any) -> list[dict[str, Any]]:
    """Validate the ``changes`` list and return it in normalized form.

    Each returned operation keeps only the fields that were given, with ids and
    matches normalized the way the registry stores them. Raises
    :class:`SetupOperationError` naming the first change that is wrong.
    """
    if not isinstance(raw, list) or not raw:
        raise SetupOperationError("changes must be a non-empty list of operations")
    if len(raw) > MAX_OPERATIONS:
        raise SetupOperationError(f"at most {MAX_OPERATIONS} changes in one proposal")
    return [_parse_one(index, item) for index, item in enumerate(raw)]


def _parse_one(index: int, item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise SetupOperationError(f"change {index + 1}: must be an object with an 'op'")
    op = item.get("op")
    if op not in OPERATION_NAMES:
        raise SetupOperationError(
            f"change {index + 1}: unknown op {op!r}; use one of {', '.join(OPERATION_NAMES)}"
        )
    unknown = sorted(set(item) - {"op"} - OPERATION_FIELDS[op])
    if unknown:
        raise SetupOperationError(
            f"change {index + 1} ({op}): unsupported field(s) {', '.join(unknown)}; "
            f"allowed: {', '.join(sorted(OPERATION_FIELDS[op]))}"
        )
    try:
        return _NORMALIZERS[op](item)
    except SetupOperationError as exc:
        raise SetupOperationError(f"change {index + 1} ({op}): {exc}") from exc
    except (ValueError, ValidationError) as exc:
        raise SetupOperationError(f"change {index + 1} ({op}): {_short(exc)}") from exc


def _short(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(str(err.get("msg", "invalid value")) for err in exc.errors())
    return str(exc)


#: Free text the operator reads and the config keeps. A credential does not belong in it.
FREE_TEXT_FIELDS = frozenset({"name", "description", "comment"})


def refuse_secret_text(value: str, field: str) -> None:
    """Refuse *value* when it carries a credential: the redactor would change it.

    The message names the field, never the value, so it cannot repeat the secret.
    """
    from agentos.redact import redact_sensitive_text

    if redact_sensitive_text(value, force=True) != value:
        raise SetupOperationError(
            f"{field} looks like it holds a secret or token; keep credentials out of "
            "setup proposals"
        )


def _text(item: dict[str, Any], key: str, *, required: bool = False) -> str | None:
    value = item.get(key)
    if value is None:
        if required:
            raise SetupOperationError(f"{key} is required")
        return None
    if not isinstance(value, str):
        raise SetupOperationError(f"{key} must be a string")
    text = value.strip()
    if not text:
        if required:
            raise SetupOperationError(f"{key} is required")
        return None
    if key in FREE_TEXT_FIELDS:
        refuse_secret_text(text, key)
    return text


def _string_list(item: dict[str, Any], key: str) -> list[str] | None:
    value = item.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
        raise SetupOperationError(f"{key} must be a list of strings or null")
    names: list[str] = []
    for entry in value:
        name = entry.strip()
        if name and name not in names:
            names.append(name)
    return names


def _agent_id(item: dict[str, Any], key: str = "agent_id") -> str:
    raw = _text(item, key, required=True) or ""
    return agent_roles.validate_team_id(raw)


def _match(item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("match")
    if not isinstance(raw, dict):
        raise SetupOperationError("match must be an object (channel, peer_kind, peer_id, ...)")
    unknown = sorted(set(raw) - MATCH_FIELDS)
    if unknown:
        raise SetupOperationError(f"match has unsupported field(s) {', '.join(unknown)}")
    if not raw.get("channel"):
        raise SetupOperationError("match.channel is required (telegram, slack, discord, ...)")
    return BindingMatch.model_validate(raw).model_dump(exclude_none=True)


def _normalize_create(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"op": "agent.create", "agent_id": _agent_id(item)}
    for key in ("name", "description", "model"):
        value = _text(item, key)
        if value is not None:
            out[key] = value
    role = _text(item, "role")
    if role is not None:
        if role not in agent_roles.role_names():
            raise SetupOperationError(
                f"unknown role {role!r}; use one of {', '.join(agent_roles.role_names())}"
            )
        out["role"] = role
    return out


def _normalize_team(item: dict[str, Any]) -> dict[str, Any]:
    prefix = _text(item, "prefix")
    coordinator = _text(item, "coordinator")
    # Validates the ids now, so a bad prefix is refused at proposal time.
    agent_roles.team_ids(prefix, coordinator)
    out: dict[str, Any] = {"op": "team.create"}
    if prefix is not None:
        out["prefix"] = prefix
    if coordinator is not None:
        out["coordinator"] = coordinator
    return out


def _normalize_binding_add(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "op": "binding.add",
        "agent_id": normalize_agent_id(_text(item, "agent_id", required=True) or ""),
        "match": _match(item),
    }
    comment = _text(item, "comment")
    if comment is not None:
        out["comment"] = comment
    return out


def _normalize_binding_remove(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"op": "binding.remove", "match": _match(item)}
    if item.get("agent_id") is not None:
        out["agent_id"] = normalize_agent_id(_text(item, "agent_id", required=True) or "")
    return out


def _normalize_agent_set(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"op": "agent.set", "agent_id": _agent_id(item)}
    if "skills" in item:
        out["skills"] = _string_list(item, "skills")
    if "model" in item:
        out["model"] = _text(item, "model")
    if "delegation_mode" in item:
        mode = item["delegation_mode"]
        if mode is not None and mode not in DELEGATION_MODES:
            raise SetupOperationError(f"delegation_mode must be one of {DELEGATION_MODES}")
        out["delegation_mode"] = mode
    if "allow_agents" in item:
        allowed = _string_list(item, "allow_agents")
        out["allow_agents"] = (
            None
            if allowed is None
            else [name if name == "*" else normalize_agent_id(name) for name in allowed]
        )
    if len(out) == 2:
        raise SetupOperationError("give at least one field to change (skills, model, ...)")
    return out


def _normalize_session_access(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"op": "session_access.set"}
    if "visibility" in item:
        if item["visibility"] not in SESSION_VISIBILITIES:
            raise SetupOperationError(f"visibility must be one of {SESSION_VISIBILITIES}")
        out["visibility"] = item["visibility"]
    if "agent_to_agent" in item:
        if not isinstance(item["agent_to_agent"], bool):
            raise SetupOperationError("agent_to_agent must be true or false")
        out["agent_to_agent"] = item["agent_to_agent"]
    if "allow_pairs" in item:
        pairs = item["allow_pairs"]
        if not isinstance(pairs, list):
            raise SetupOperationError("allow_pairs must be a list of [from, to] pairs")
        # The model validates each pair and normalizes the ids.
        out["allow_pairs"] = SessionAccessConfig.model_validate({"allow_pairs": pairs}).allow_pairs
    if len(out) == 1:
        raise SetupOperationError("give at least one field to change (visibility, ...)")
    return out


_NORMALIZERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "agent.create": _normalize_create,
    "team.create": _normalize_team,
    "binding.add": _normalize_binding_add,
    "binding.remove": _normalize_binding_remove,
    "agent.set": _normalize_agent_set,
    "session_access.set": _normalize_session_access,
}


# ── Describing operations ───────────────────────────────────────────────────


def _describe_match(match: dict[str, Any]) -> str:
    from agentos.gateway.bindings import describe_match

    return describe_match(BindingMatch.model_validate(match))


def team_agent_ids(operation: dict[str, Any]) -> list[str]:
    """The agent ids a ``team.create`` operation would create, coordinator first."""
    ids = agent_roles.team_ids(operation.get("prefix"), operation.get("coordinator"))
    return [
        ids[agent_roles.COORDINATOR_ROLE],
        *(ids[role] for role in agent_roles.SPECIALIST_ROLES),
    ]


def operation_summary(operation: dict[str, Any]) -> str:
    """One plain sentence for an operation, as the card and the list show it."""
    kind = operation["op"]
    if kind == "agent.create":
        role = f" ({operation['role']} role)" if operation.get("role") else ""
        return f"create agent {operation['agent_id']}{role}"
    if kind == "team.create":
        return "create team " + ", ".join(team_agent_ids(operation))
    if kind == "binding.add":
        return f"route {_describe_match(operation['match'])} to {operation['agent_id']}"
    if kind == "binding.remove":
        target = f" to {operation['agent_id']}" if operation.get("agent_id") else ""
        return f"stop routing {_describe_match(operation['match'])}{target}"
    if kind == "agent.set":
        fields = [
            key
            for key in ("skills", "model", "delegation_mode", "allow_agents")
            if key in operation
        ]
        return f"change {operation['agent_id']}: {', '.join(fields)}"
    fields = [key for key in ("visibility", "agent_to_agent", "allow_pairs") if key in operation]
    return f"set session access: {', '.join(fields)}"


def affected_agents_and_channels(operations: Iterable[dict[str, Any]]) -> dict[str, list[str]]:
    agents: set[str] = set()
    channels: set[str] = set()
    for operation in operations:
        if operation["op"] == "team.create":
            agents.update(team_agent_ids(operation))
        elif operation.get("agent_id"):
            agents.add(str(operation["agent_id"]))
        if "match" in operation:
            channels.add(str(operation["match"]["channel"]))
    return {"agents": sorted(agents), "channels": sorted(channels)}


# ── Applying ─────────────────────────────────────────────────────────────────


async def apply_operations(
    registry: AgentRegistry,
    operations: list[dict[str, Any]],
    *,
    requester: Requester,
    seeded: list[agent_roles.RoleApplication],
    dry_run: bool = False,
    workspace_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Run *operations* on *registry*, in order, and return one summary per operation.

    Call it inside ``registry.batch()`` so the config is written once or not at
    all. Every workspace a role seeds is appended to *seeded*; when the caller
    fails after this returns (the batch's own write, say), it calls
    :func:`rollback_seeded`. With *dry_run* nothing is written to a workspace;
    the registry itself decides whether it persists.
    """
    done: list[dict[str, Any]] = []
    for index, operation in enumerate(operations):
        try:
            done.append(
                await _APPLIERS[operation["op"]](
                    registry, operation, requester, dry_run, workspace_root, seeded
                )
            )
        except SetupOperationError:
            raise
        except (KeyError, ValueError, OSError) as exc:
            message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            raise SetupOperationError(f"change {index + 1} ({operation['op']}): {message}") from exc
    return done


def rollback_seeded(seeded: list[agent_roles.RoleApplication]) -> None:
    """Remove the workspace files a failed apply seeded, newest first."""
    for application in reversed(seeded):
        agent_roles.rollback_role(application)


def _require_new_agent(registry: AgentRegistry, agent_id: str) -> None:
    if registry.agent_entry(agent_id) is not None:
        raise ValueError(f'Agent "{agent_id}" already exists')


async def _apply_agent_create(
    registry: AgentRegistry,
    operation: dict[str, Any],
    requester: Requester,
    dry_run: bool,
    _root: Path | None,
    seeded: list[agent_roles.RoleApplication],
) -> dict[str, Any]:
    agent_id = str(operation["agent_id"])
    _require_new_agent(registry, agent_id)
    if operation.get("role") and not dry_run:
        workspace = resolve_agent_workspace_dir(agent_id, registry.config)
        seeded.append(agent_roles.apply_role(workspace, str(operation["role"])))
    await registry.create_agent(
        agent_id=agent_id,
        name=operation.get("name"),
        description=operation.get("description"),
        model=operation.get("model"),
        created_via="agent_proposal",
        created_by=requester.agent_id,
    )
    return {"op": "agent.create", "agentId": agent_id}


async def _apply_team_create(
    registry: AgentRegistry,
    operation: dict[str, Any],
    requester: Requester,
    dry_run: bool,
    workspace_root: Path | None,
    seeded: list[agent_roles.RoleApplication],
) -> dict[str, Any]:
    ids = agent_roles.team_ids(operation.get("prefix"), operation.get("coordinator"))
    root = workspace_root or resolve_agent_workspace_dir("team", registry.config).parent
    members = agent_roles.plan_team(ids, workspace_root=root)
    taken = [member.agent_id for member in members if registry.agent_entry(member.agent_id)]
    if taken:
        raise ValueError(f"Agent id(s) already exist: {', '.join(taken)}")
    for member in members:
        agent_roles.check_workspace(member.workspace)
    if not dry_run:
        for member in members:
            seeded.append(agent_roles.apply_role(member.workspace, member.role))
    entries = [
        entry.model_copy(update={"created_via": "agent_proposal", "created_by": requester.agent_id})
        for entry in agent_roles.team_entries(members)
    ]
    await registry.create_agents(entries)
    return {"op": "team.create", "agentIds": [member.agent_id for member in members]}


async def _apply_binding_add(
    registry: AgentRegistry,
    operation: dict[str, Any],
    _requester: Requester,
    _dry_run: bool,
    _root: Path | None,
    _seeded: list[agent_roles.RoleApplication],
) -> dict[str, Any]:
    binding = await registry.add_binding(
        agent_id=operation["agent_id"],
        match=operation["match"],
        comment=operation.get("comment"),
    )
    return {"op": "binding.add", "binding": binding}


async def _apply_binding_remove(
    registry: AgentRegistry,
    operation: dict[str, Any],
    _requester: Requester,
    _dry_run: bool,
    _root: Path | None,
    _seeded: list[agent_roles.RoleApplication],
) -> dict[str, Any]:
    removed = await registry.remove_bindings(
        agent_id=operation.get("agent_id"), match=operation["match"]
    )
    return {"op": "binding.remove", "removed": removed}


async def _apply_agent_set(
    registry: AgentRegistry,
    operation: dict[str, Any],
    _requester: Requester,
    _dry_run: bool,
    _root: Path | None,
    _seeded: list[agent_roles.RoleApplication],
) -> dict[str, Any]:
    agent_id = str(operation["agent_id"])
    entry = registry.agent_entry(agent_id)
    if entry is None:
        raise KeyError(f'Agent "{agent_id}" not found')
    fields: dict[str, Any] = {}
    if "skills" in operation:
        fields["skills"] = operation["skills"]
    if "model" in operation:
        fields["model"] = operation["model"]
    if "delegation_mode" in operation or "allow_agents" in operation:
        # ``subagents`` is replaced as a whole, so keep the fields not named here.
        updates = {
            key: operation[key] for key in ("delegation_mode", "allow_agents") if key in operation
        }
        current = entry.subagents or AgentSubagentDefaults()
        fields["subagents"] = current.model_copy(update=updates)
    await registry.update_agent(agent_id, **fields)
    return {"op": "agent.set", "agentId": agent_id, "fields": sorted(fields)}


async def _apply_session_access(
    registry: AgentRegistry,
    operation: dict[str, Any],
    _requester: Requester,
    _dry_run: bool,
    _root: Path | None,
    _seeded: list[agent_roles.RoleApplication],
) -> dict[str, Any]:
    updates = {key: operation[key] for key in SESSION_FIELDS if key in operation}
    await registry.set_session_access(updates)
    return {"op": "session_access.set", "fields": sorted(updates)}


_APPLIERS: dict[str, Any] = {
    "agent.create": _apply_agent_create,
    "team.create": _apply_team_create,
    "binding.add": _apply_binding_add,
    "binding.remove": _apply_binding_remove,
    "agent.set": _apply_agent_set,
    "session_access.set": _apply_session_access,
}


# ── Undo: the inverse of an applied diff ─────────────────────────────────────


def _agent_dumps(config: GatewayConfig) -> dict[str, dict[str, Any]]:
    return {entry.id: entry.model_dump(mode="json") for entry in config.agents}


def _rules_by_match(config: GatewayConfig) -> dict[str, AgentBinding]:
    return {_match_key(b.match.model_dump(exclude_none=True)): b for b in config.bindings}


def revert_conflicts(config: GatewayConfig, changes: list[dict[str, Any]]) -> list[str]:
    """What stops *changes* (an applied diff) being undone: every row the config left.

    A row can be undone only while the config still holds exactly its *after* value;
    when something else changed it since, undoing would overwrite that change. Each
    entry names the path and says what happened to it. Empty means it can be undone.
    """
    agents = _agent_dumps(config)
    rules = _rules_by_match(config)
    access = config.session_access.model_dump(mode="json")
    found: list[str] = []
    for row in changes:
        kind, _, rest = str(row["path"]).partition(".")
        after = row.get("after")
        if kind == "agents":
            agent_id, _, field_name = rest.partition(".")
            current = agents.get(agent_id)
            if not field_name:
                if current != after:
                    found.append(f"agents.{agent_id} was changed or removed since")
            elif current is None or current.get(field_name) != after:
                found.append(f"agents.{agent_id}.{field_name} was changed since")
        elif kind == "bindings":
            wire = after if after is not None else row.get("before")
            key = _match_key(dict((wire or {}).get("match") or {}))
            rule = rules.get(key)
            if after is None:
                if rule is not None:
                    found.append(f"bindings.{rest} was added again since")
            elif rule is None or _rule_wire(rule) != after:
                found.append(f"bindings.{rest} was changed or removed since")
        elif kind == "session_access":
            if access.get(rest) != after:
                found.append(f"session_access.{rest} was changed since")
        else:
            found.append(f"{row['path']} is not something an undo can restore")
    return found


def created_agent_ids(changes: list[dict[str, Any]]) -> list[str]:
    """Agents the diff added (``agents.<id>`` rows with no *before*), in order."""
    return [
        str(row["path"]).split(".", 1)[1]
        for row in changes
        if str(row["path"]).startswith("agents.")
        and "." not in str(row["path"]).split(".", 1)[1]
        and row.get("before") is None
    ]


async def apply_revert(registry: AgentRegistry, changes: list[dict[str, Any]]) -> list[str]:
    """Undo *changes* (an applied diff) on *registry*; returns the agent ids it removed.

    The caller checks :func:`revert_conflicts` first and runs this in a batch. Routes go
    first (the ones the change added, then the ones it removed), then agent fields and
    session access, then the agents it created. A removed agent's workspace stays on disk.
    """
    removed: list[str] = []
    for row in changes:
        if not str(row["path"]).startswith("bindings."):
            continue
        before, after = row.get("before"), row.get("after")
        if after is not None:
            await registry.remove_bindings(match=dict(after["match"]))
        if before is not None:
            await registry.add_binding(
                agent_id=before["agent_id"],
                match=dict(before["match"]),
                comment=before.get("comment"),
                force=True,
            )
    access: dict[str, Any] = {}
    for row in changes:
        kind, _, rest = str(row["path"]).partition(".")
        if kind == "session_access":
            access[rest] = row.get("before")
        elif kind == "agents" and "." in rest:
            agent_id, _, field_name = rest.partition(".")
            await registry.update_agent(agent_id, **{field_name: row.get("before")})
    if access:
        await registry.set_session_access(access)
    for agent_id in reversed(created_agent_ids(changes)):
        await registry.delete_agent(agent_id)
        removed.append(agent_id)
    return removed


def revert_requires_console(
    before: GatewayConfig, after: GatewayConfig, *, requester: Requester
) -> bool:
    """Whether undoing is itself a change only the console may decide from a chat."""
    me = requester.agent_id
    if requires_console(before, after, [], requester=requester):
        return True
    if _session_access_risks(before, after):
        return True
    old, new = _agent_dumps(before), _agent_dumps(after)
    return old.get(me) != new.get(me) and me in old


# ── Diff and risk notes ──────────────────────────────────────────────────────


def config_changes(before: GatewayConfig, after: GatewayConfig) -> list[dict[str, Any]]:
    """The exact changes from *before* to *after*, one row per changed field.

    Each row is ``{"path", "before", "after"}``; ``None`` on one side means the
    entry is absent there. Agents are keyed by id and bindings by their match,
    so a removed rule does not shift the rows of the others.
    """
    rows: list[dict[str, Any]] = []
    old_agents = {entry.id: entry.model_dump(mode="json") for entry in before.agents}
    new_agents = {entry.id: entry.model_dump(mode="json") for entry in after.agents}
    for agent_id in _ordered_union(old_agents, new_agents):
        old, new = old_agents.get(agent_id), new_agents.get(agent_id)
        if old is None or new is None:
            rows.append({"path": f"agents.{agent_id}", "before": old, "after": new})
            continue
        for field_name in _ordered_union(old, new):
            if old.get(field_name) != new.get(field_name):
                rows.append(
                    {
                        "path": f"agents.{agent_id}.{field_name}",
                        "before": old.get(field_name),
                        "after": new.get(field_name),
                    }
                )
    old_rules = {_match_key(b.match.model_dump(exclude_none=True)): b for b in before.bindings}
    new_rules = {_match_key(b.match.model_dump(exclude_none=True)): b for b in after.bindings}
    for key in _ordered_union(old_rules, new_rules):
        old_rule = old_rules.get(key)
        new_rule = new_rules.get(key)
        if old_rule is None or new_rule is None or old_rule != new_rule:
            rule = old_rule if old_rule is not None else new_rule
            assert rule is not None
            label = _describe_match(rule.match.model_dump(exclude_none=True))
            rows.append(
                {
                    "path": f"bindings.{label}",
                    "before": _rule_wire(old_rule),
                    "after": _rule_wire(new_rule),
                }
            )
    old_access = before.session_access.model_dump(mode="json")
    new_access = after.session_access.model_dump(mode="json")
    for field_name in _ordered_union(old_access, new_access):
        if old_access.get(field_name) != new_access.get(field_name):
            rows.append(
                {
                    "path": f"session_access.{field_name}",
                    "before": old_access.get(field_name),
                    "after": new_access.get(field_name),
                }
            )
    return rows


def _ordered_union(first: Iterable[str], second: Iterable[str]) -> list[str]:
    seen: dict[str, None] = dict.fromkeys(first)
    seen.update(dict.fromkeys(second))
    return list(seen)


def _match_key(match: dict[str, Any]) -> str:
    """A binding's identity: two rules with the same match are the same rule."""
    return json.dumps(match, sort_keys=True)


def _rule_wire(rule: AgentBinding | None) -> dict[str, Any] | None:
    return rule.model_dump(mode="json", exclude_none=True) if rule is not None else None


#: How much each visibility reaches, narrowest first (``self`` sees its own session).
_VISIBILITY_WIDTH = {"self": 0, "tree": 1, "agent": 2, "all": 3}


def assess_risks(
    before: GatewayConfig,
    operations: list[dict[str, Any]],
    *,
    requester: Requester,
    after: GatewayConfig,
) -> list[str]:
    """Plain-language risk notes the operator reads before deciding.

    Computed here from the operations and the config, never from the agent's
    own words. Each note names what moves or widens and for whom.
    """
    notes: list[str] = []
    old_rules = {_match_key(b.match.model_dump(exclude_none=True)): b for b in before.bindings}
    added = {_match_key(op["match"]) for op in operations if op["op"] == "binding.add"}
    for operation in operations:
        kind = operation["op"]
        if kind == "binding.add":
            match = operation["match"]
            current = old_rules.get(_match_key(match))
            if current is not None and current.agent_id != operation["agent_id"]:
                notes.append(
                    f"moves {_describe_match(match)} from {current.agent_id} "
                    f"to {operation['agent_id']}"
                )
            else:
                notes.append(
                    f"changes which agent answers {_describe_match(match)}{_scope_note(match)}"
                )
        elif kind == "binding.remove":
            # A move is a remove and an add of the same match; the add says it.
            if _match_key(operation["match"]) not in added:
                notes.append(f"stops routing {_describe_match(operation['match'])}")
        elif kind == "agent.set":
            notes.extend(_agent_set_risks(before, after, operation, requester))
        elif kind == "session_access.set":
            notes.extend(_session_access_risks(before, after))
    return list(dict.fromkeys(notes))


def requires_console(
    before: GatewayConfig,
    after: GatewayConfig,
    operations: list[dict[str, Any]],
    *,
    requester: Requester,
) -> bool:
    """Whether the operator must decide this proposal in the console, not in a chat.

    True when an operation widens ``session_access``, or when the requesting agent changes
    its own access or routing: it is the target of ``agent.set`` or of a ``binding.*``
    operation, or it is named in an ``allow_agents`` list being set. Computed from the
    operations and the configs, never from the agent's words.
    """
    me = requester.agent_id
    # A remove without an agent_id, or an add that replaces a rule, can take the
    # requester's own route; the config diff names every rule that changed hands.
    old_rules = {
        _match_key(b.match.model_dump(exclude_none=True)): b.agent_id for b in before.bindings
    }
    new_rules = {
        _match_key(b.match.model_dump(exclude_none=True)): b.agent_id for b in after.bindings
    }
    if any(
        old_rules.get(key) != new_rules.get(key) and me in (old_rules.get(key), new_rules.get(key))
        for key in old_rules.keys() | new_rules.keys()
    ):
        return True
    for operation in operations:
        kind = operation["op"]
        if kind == "session_access.set" and _session_access_risks(before, after):
            return True
        if (
            kind in ("agent.set", "binding.add", "binding.remove")
            and operation.get("agent_id") == me
        ):
            return True
        if kind == "agent.set" and me in (operation.get("allow_agents") or []):
            return True
    return False


def _scope_note(match: dict[str, Any]) -> str:
    """A route with no peer routes every message on its channel (or account)."""
    if "peer_id" in match:
        return ""
    return " (no chat named, so every message on the channel)"


def _agent_set_risks(
    before: GatewayConfig, after: GatewayConfig, operation: dict[str, Any], requester: Requester
) -> list[str]:
    agent_id = str(operation["agent_id"])
    old = next((e for e in before.agents if e.id == agent_id), None)
    new = next((e for e in after.agents if e.id == agent_id), None)
    if old is None or new is None:
        return []
    notes: list[str] = []
    if agent_id == requester.agent_id:
        notes.append(f"changes the requesting agent's own definition ({agent_id})")
    old_allow = _allow(old)
    new_allow = _allow(new)
    if new_allow != old_allow:
        if new_allow is None:
            # Unset is unrestricted for a caller with no policy narrowing: clearing a
            # list widens it. An explicit "*" already reaches every agent.
            if old_allow is not None and "*" not in old_allow:
                notes.append(f"lets {agent_id} hand work to any agent (allow_agents cleared)")
        else:
            added = [name for name in new_allow if name not in (old_allow or [])]
            if "*" in new_allow and "*" not in (old_allow or []):
                notes.append(f"lets {agent_id} hand work to any agent")
            elif added:
                notes.append(f"lets {agent_id} hand work to {', '.join(added)}")
    old_skills = old.skills
    new_skills = new.skills
    if old_skills is not None and (new_skills is None or set(new_skills) > set(old_skills)):
        notes.append(f"widens the skills {agent_id} is offered")
    if (
        old.subagents
        and new.subagents
        and old.subagents.delegation_mode != new.subagents.delegation_mode
    ):
        notes.append(
            f"changes {agent_id}'s delegation from {old.subagents.delegation_mode or 'unset'} "
            f"to {new.subagents.delegation_mode or 'unset'}"
        )
    if old.model != new.model:
        notes.append(f"changes {agent_id}'s model to {new.model or 'the default'} (cost)")
    return notes


def _allow(entry: AgentEntryConfig) -> list[str] | None:
    return entry.subagents.allow_agents if entry.subagents is not None else None


#: Stands for every agent id no config names. It can only match a ``*`` pair.
_OTHER_AGENT = "*other*"


def _reach(access: SessionAccessConfig, agents: list[str]) -> set[tuple[str, str]]:
    """The ordered agent pairs *access* lets reach each other, among *agents*.

    Empty ``allow_pairs`` means every pair (while ``agent_to_agent`` is on); a
    non-empty list allows only its pairs, ``*`` matching any agent.
    """
    if not access.agent_to_agent:
        return set()
    pairs = [tuple(pair) for pair in access.allow_pairs]
    return {
        (source, dest)
        for source in agents
        for dest in agents
        if source != dest
        and (not pairs or any(s in ("*", source) and d in ("*", dest) for s, d in pairs))
    }


def _session_access_risks(before: GatewayConfig, after: GatewayConfig) -> list[str]:
    old, new = before.session_access, after.session_access
    notes: list[str] = []
    if _VISIBILITY_WIDTH[new.visibility] > _VISIBILITY_WIDTH[old.visibility]:
        notes.append(f"widens session access: visibility {old.visibility} -> {new.visibility}")
    if new.agent_to_agent and not old.agent_to_agent:
        notes.append("lets agents reach sessions of other agents")
    # Every agent the configs name, plus one stand-in for all the others.
    named = {entry.id for entry in before.agents} | {entry.id for entry in after.agents}
    for pair in [*old.allow_pairs, *new.allow_pairs]:
        named.update(name for name in pair if name != "*")
    agents = [*sorted(named), _OTHER_AGENT]
    if _reach(new, agents) - _reach(old, agents):
        notes.append("widens which agent pairs may reach each other")
    return notes


__all__ = [
    "DELEGATION_MODES",
    "MAX_OPERATIONS",
    "OPERATION_FIELDS",
    "OPERATION_NAMES",
    "SESSION_VISIBILITIES",
    "Requester",
    "SetupOperationError",
    "affected_agents_and_channels",
    "apply_operations",
    "assess_risks",
    "config_changes",
    "operation_summary",
    "parse_operations",
    "requires_console",
    "rollback_seeded",
]
