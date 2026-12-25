"""RPC handlers for the agents domain."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any, cast

from agentos.agents.scope import resolve_agent_workspace_dir
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    RpcUnavailableError,
    get_dispatcher,
)
from agentos.identity.bootstrap import (
    CORE_BOOTSTRAP_TEMPLATE_FILENAMES,
    ONE_SHOT_BOOTSTRAP_FILENAME,
    ensure_agent_workspace,
)
from agentos.session.keys import normalize_agent_id

_d = get_dispatcher()

_ALLOWED_FILE_EXTENSIONS = frozenset({".md", ".txt", ".yaml", ".yml", ".j2"})
_WORKSPACE_AGENT_FILE_NAMES = (
    *CORE_BOOTSTRAP_TEMPLATE_FILENAMES,
    ONE_SHOT_BOOTSTRAP_FILENAME,
    "MEMORY.md",
    "memory.md",
)
_WORKSPACE_AGENT_FILE_NAME_SET = frozenset(_WORKSPACE_AGENT_FILE_NAMES)


def _slugify(name: str) -> str:
    """Generate a slug-based ID from a name."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "agent"


def _get_agent_registry(ctx: RpcContext):
    agent_registry = getattr(ctx, "agent_registry", None)
    if agent_registry is None:
        raise RpcUnavailableError("Agent registry not available")
    return agent_registry


def _refuse_agent_caller(ctx: RpcContext, action: str, *, root: str = "agents") -> None:
    """Agent definitions are the operator's: an agent cannot add or rewrite one.

    The same holds for ``bindings`` (which agent answers which chat; *root*).
    ``agents`` is refused to an agent's config RPC writes
    (``agentos.config_roots.AGENT_REFUSED_CONFIG_ROOTS``); these RPCs write it
    through the registry rather than ``commit_config``, so they apply the same
    gate themselves. Any agent binding is refused, ``unbound`` included: the
    console that proved no operator is read-only for these, so a setup
    proposal cannot be walked around. The operator and a console that proved
    the operator file (``operatorSecret``) are not.
    """
    from agentos.gateway.agent_surface import agent_binding
    from agentos.gateway.config_commit import refuse_agent_operator_only_change

    try:
        refuse_agent_operator_only_change(ctx, {root})
    except ValueError as exc:
        binding = agent_binding(ctx)
        raise RpcHandlerError(
            "agent.operator_required",
            f"{action} is the user's to do; an agent cannot change agent definitions or routing, "
            "and a console that has not unlocked approvals cannot either. Ask the user to do it "
            "in the app or with `agentos agents`, or to unlock the console.",
            details=binding.to_dict() if binding is not None else None,
        ) from exc


def _get_identity_service(ctx: RpcContext):
    identity_service = getattr(ctx, "identity_service", None)
    if identity_service is None:
        raise RpcUnavailableError("Agent identity service not available")
    return identity_service


def _workspace_file_root(ctx: RpcContext, agent_id: str) -> Path | None:
    config = getattr(ctx, "config", None)
    if not getattr(config, "workspace_dir", None):
        return None
    return ensure_agent_workspace(resolve_agent_workspace_dir(agent_id, config)).workspace_dir


def _validate_workspace_file_name(name: str) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError("params.name is required")
    if name != Path(name).name or "/" in name or "\\" in name:
        raise ValueError("workspace file name must not contain path separators")
    if name not in _WORKSPACE_AGENT_FILE_NAME_SET:
        raise ValueError(f"Unsupported workspace agent file: {name}")
    return name


def _workspace_file_entry(root: Path, name: str) -> dict[str, Any]:
    path = root / name
    entry: dict[str, Any] = {
        "name": name,
        "path": name,
        "exists": False,
        "missing": True,
        "status": "missing",
    }
    try:
        file_stat = path.lstat()
    except FileNotFoundError:
        return entry
    entry.update({"exists": True, "missing": False})
    if stat.S_ISLNK(file_stat.st_mode):
        entry.update({"status": "unsafe", "unsafeReason": "symlink"})
        return entry
    if not stat.S_ISREG(file_stat.st_mode):
        entry.update({"status": "unsafe", "unsafeReason": "not-regular-file"})
        return entry
    if getattr(file_stat, "st_nlink", 1) > 1:
        entry.update({"status": "unsafe", "unsafeReason": "hardlink"})
        return entry
    entry.update({"status": "present", "size": file_stat.st_size})
    return entry


def _list_workspace_agent_files(root: Path) -> list[dict[str, Any]]:
    return [_workspace_file_entry(root, name) for name in _WORKSPACE_AGENT_FILE_NAMES]


def _resolve_workspace_agent_file(root: Path, name: str) -> tuple[str, Path]:
    safe_name = _validate_workspace_file_name(name)
    path = root / safe_name
    try:
        path.resolve(strict=False).relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("workspace file escapes workspace root") from exc
    return safe_name, path


def _validate_safe_file_stat(file_stat: os.stat_result) -> None:
    if not stat.S_ISREG(file_stat.st_mode):
        raise ValueError("workspace agent file must be a regular file")
    if getattr(file_stat, "st_nlink", 1) > 1:
        raise ValueError("workspace agent file must not be hardlinked")


def _read_workspace_agent_file(root: Path, name: str) -> tuple[str, str]:
    safe_name, path = _resolve_workspace_agent_file(root, name)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, os.O_RDONLY | nofollow)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ValueError("workspace agent file must not be a symlink") from exc

    try:
        _validate_safe_file_stat(os.fstat(fd))
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            content = handle.read()
    finally:
        if fd != -1:
            os.close(fd)
    return safe_name, content


def _open_workspace_agent_file_for_write(path: Path) -> int:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        file_stat = path.lstat()
    except FileNotFoundError:
        try:
            return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
        except FileExistsError:
            file_stat = path.lstat()
    if stat.S_ISLNK(file_stat.st_mode):
        raise ValueError("workspace agent file must not be a symlink")
    _validate_safe_file_stat(file_stat)
    try:
        return os.open(path, os.O_WRONLY | nofollow)
    except OSError as exc:
        raise ValueError("workspace agent file must not be a symlink") from exc


def _write_workspace_agent_file(root: Path, name: str, content: Any) -> dict[str, Any]:
    safe_name, path = _resolve_workspace_agent_file(root, name)
    text = content if isinstance(content, str) else str(content)
    data = text.encode("utf-8")
    fd = _open_workspace_agent_file_for_write(path)
    try:
        _validate_safe_file_stat(os.fstat(fd))
        os.ftruncate(fd, 0)
        os.write(fd, data)
    finally:
        os.close(fd)
    return {"name": safe_name, "path": safe_name, "size": len(data)}


@_d.method("agents.list")
async def _handle_agents_list(params: dict | None, ctx: RpcContext) -> dict:
    include_builtin = (params or {}).get("includeBuiltin", True)

    agent_registry = getattr(ctx, "agent_registry", None)
    if agent_registry is not None:
        agents = await agent_registry.list_agents(include_builtin=include_builtin)
        if (params or {}).get("includeBindings"):
            bindings = await agent_registry.list_bindings()
            for agent in agents:
                agent["bindings"] = [b for b in bindings if b["agentId"] == agent.get("id")]
        return {"agents": agents}

    return {"agents": []}


#: Wire spellings of a binding's ``match`` fields -> config field names.
_BINDING_MATCH_FIELDS: dict[str, str] = {
    "channel": "channel",
    "account": "account",
    "peerKind": "peer_kind",
    "peer_kind": "peer_kind",
    "peerId": "peer_id",
    "peer_id": "peer_id",
    "guildId": "guild_id",
    "guild_id": "guild_id",
    "teamId": "team_id",
    "team_id": "team_id",
}


def _binding_match_param(params: dict) -> dict[str, Any]:
    raw = params.get("match")
    if not isinstance(raw, dict):
        raise ValueError("params.match must be an object with at least match.channel")
    unknown = sorted(set(raw) - set(_BINDING_MATCH_FIELDS))
    if unknown:
        raise ValueError(f"Unknown binding match field(s): {', '.join(unknown)}")
    return {_BINDING_MATCH_FIELDS[key]: value for key, value in raw.items()}


def _binding_agent_param(params: dict) -> str | None:
    raw = params.get("agentId") or params.get("agent_id")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("params.agentId must be a non-empty string")
    return normalize_agent_id(raw)


def _binding_warnings(ctx: RpcContext, agent_id: str) -> list[str]:
    config = getattr(ctx, "config", None)
    if agent_id == "main" or config is None:
        return []
    entry = next((a for a in getattr(config, "agents", []) or [] if a.id == agent_id), None)
    if entry is None:
        return [
            f'Agent "{agent_id}" does not exist yet; until it is added the matched chats stay '
            "with the channel entry's agent_id."
        ]
    if not entry.enabled:
        return [
            f'Agent "{agent_id}" is disabled; while it is, the matched chats stay with the '
            "channel entry's agent_id."
        ]
    return []


@_d.method("agents.bindings.list")
async def _handle_agents_bindings_list(params: dict | None, ctx: RpcContext) -> dict:
    if params is not None and not isinstance(params, dict):
        raise ValueError("params must be an object")
    agent_id = _binding_agent_param(params or {})
    agent_registry = _get_agent_registry(ctx)
    return {"bindings": await agent_registry.list_bindings(agent_id=agent_id)}


@_d.method("agents.bindings.add")
async def _handle_agents_bindings_add(params: dict | None, ctx: RpcContext) -> dict:
    if not isinstance(params, dict):
        raise ValueError("params required: agentId, match")
    agent_id = _binding_agent_param(params)
    if agent_id is None:
        raise ValueError("params.agentId is required")
    match = _binding_match_param(params)
    comment = params.get("comment")
    if comment is not None and not isinstance(comment, str):
        raise ValueError("params.comment must be a string")
    force = params.get("force", False)
    if not isinstance(force, bool):
        raise ValueError("params.force must be a boolean")
    _refuse_agent_caller(ctx, "Routing a channel to an agent", root="bindings")

    from agentos.gateway.bindings import BindingExistsError, UnknownBindingAgentError

    agent_registry = _get_agent_registry(ctx)
    try:
        binding = await agent_registry.add_binding(
            agent_id=agent_id, match=match, comment=comment, force=force
        )
    except BindingExistsError as exc:
        raise RpcHandlerError("agent.binding_exists", str(exc)) from exc
    except UnknownBindingAgentError as exc:
        raise RpcHandlerError(
            "agent.not_found",
            f"{exc} (force: true)",
            details={"agentId": agent_id},
        ) from exc
    return {
        "binding": binding,
        "restartRequired": True,
        "warnings": _binding_warnings(ctx, agent_id),
    }


@_d.method("agents.bindings.remove")
async def _handle_agents_bindings_remove(params: dict | None, ctx: RpcContext) -> dict:
    if not isinstance(params, dict):
        raise ValueError("params required: agentId and/or match")
    agent_id = _binding_agent_param(params)
    match = _binding_match_param(params) if "match" in params else None
    index = params.get("index")
    if index is not None and (isinstance(index, bool) or not isinstance(index, int)):
        raise ValueError("params.index must be an integer")
    if agent_id is None and match is None and index is None:
        raise ValueError("params.agentId, params.match or params.index is required")
    _refuse_agent_caller(ctx, "Changing agent routing", root="bindings")

    agent_registry = _get_agent_registry(ctx)
    try:
        if index is not None:
            # agentId / match, when sent, must be the indexed rule's.
            removed = [
                await agent_registry.remove_binding_at(index, agent_id=agent_id, match=match)
            ]
        else:
            removed = await agent_registry.remove_bindings(agent_id=agent_id, match=match)
    except KeyError as exc:
        raise RpcHandlerError(
            "agent.binding_not_found",
            "No binding matches",
            details={"agentId": agent_id, "match": params.get("match"), "index": index},
        ) from exc
    return {"removed": removed, "restartRequired": True}


_UPDATE_FIELD_MAP: tuple[tuple[str, ...], ...] = (
    ("name",),
    ("description",),
    ("model",),
    ("provider",),
    ("systemPrompt", "system_prompt"),
    ("tools",),
    ("workspace",),
    ("agentDir", "agent_dir"),
    ("enabled",),
    ("skills",),
    ("subagents",),
)


@_d.method("agents.create")
async def _handle_agents_create(params: dict | None, ctx: RpcContext) -> dict:
    if not isinstance(params, dict):
        raise ValueError("params.id or params.name is required")

    name = params.get("name")
    raw_agent_id = params.get("id") or params.get("agentId") or (_slugify(name) if name else None)
    if not raw_agent_id:
        raise ValueError("params.id or params.name is required")
    agent_id = normalize_agent_id(raw_agent_id)
    _refuse_agent_caller(ctx, "Creating an agent")

    agent_registry = _get_agent_registry(ctx)
    try:
        result = await agent_registry.create_agent(
            agent_id=agent_id,
            name=name or agent_id,
            description=params.get("description"),
            model=params.get("model"),
            provider=params.get("provider"),
            workspace=params.get("workspace"),
            agent_dir=params.get("agentDir") or params.get("agent_dir"),
            enabled=params.get("enabled", True),
            system_prompt=params.get("systemPrompt"),
            tools=params.get("tools"),
            skills=params.get("skills"),
            subagents=params.get("subagents"),
            created_via="operator",
        )
    except ValueError as exc:
        msg = str(exc)
        if "already exists" in msg:
            raise RpcHandlerError("agent.exists", msg, details={"agentId": agent_id}) from exc
        if agent_id == "main" or "builtin" in msg.lower():
            raise RpcHandlerError(
                "agent.builtin_immutable", msg, details={"agentId": agent_id}
            ) from exc
        raise
    return cast(dict, result)


@_d.method("agents.update")
async def _handle_agents_update(params: dict | None, ctx: RpcContext) -> dict:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")

    agent_id = normalize_agent_id(params["id"])
    updated_fields: list[str] = []
    for aliases in _UPDATE_FIELD_MAP:
        if any(alias in params for alias in aliases):
            updated_fields.append(aliases[0])

    if not updated_fields:
        raise ValueError("No fields to update")
    _refuse_agent_caller(ctx, "Changing an agent")

    agent_registry = _get_agent_registry(ctx)
    try:
        result = await agent_registry.update_agent(agent_id, **{**params, "id": agent_id})
    except ValueError as exc:
        msg = str(exc)
        if "builtin" in msg.lower() or agent_id == "main":
            raise RpcHandlerError(
                "agent.builtin_immutable", msg, details={"agentId": agent_id}
            ) from exc
        raise
    except KeyError as exc:
        raise RpcHandlerError(
            "agent.not_found",
            f"Agent '{agent_id}' does not exist",
            details={"agentId": agent_id},
        ) from exc
    return cast(dict, result)


@_d.method("agents.delete")
async def _handle_agents_delete(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    if not isinstance(params, dict) or "id" not in params:
        raise ValueError("params.id is required")

    agent_id = normalize_agent_id(params["id"])
    _refuse_agent_caller(ctx, "Deleting an agent")

    # Refuse to delete builtin agents
    if agent_id == "main":
        raise RpcHandlerError(
            "agent.builtin_immutable",
            "Cannot delete builtin agent: main",
            details={"agentId": agent_id},
        )

    agent_registry = _get_agent_registry(ctx)
    try:
        pruned = await agent_registry.delete_agent(agent_id)
    except KeyError as exc:
        raise RpcHandlerError(
            "agent.not_found",
            f"Agent '{agent_id}' does not exist",
            details={"agentId": agent_id},
        ) from exc
    # The agents whose ``allow_agents`` named it, as ``agents delete --json`` reports.
    return {"removedFromAllowAgents": pruned}


@_d.method("agents.files.list")
async def _handle_agents_files_list(params: dict | None, ctx: RpcContext) -> dict:
    if not isinstance(params, dict) or "agentId" not in params:
        raise ValueError("params.agentId is required")

    agent_id = normalize_agent_id(params["agentId"])

    agent_registry = getattr(ctx, "agent_registry", None)
    if agent_registry is None:
        root = _workspace_file_root(ctx, agent_id)
        if root is None:
            raise RpcUnavailableError("Agent registry not available")
        return {"files": _list_workspace_agent_files(root)}
    files = await agent_registry.list_agent_files(agent_id)
    return {"files": files}


@_d.method("agents.files.get")
async def _handle_agents_files_get(params: dict | None, ctx: RpcContext) -> dict:
    if not isinstance(params, dict):
        raise ValueError("params required: agentId, name")
    if "agentId" not in params:
        raise ValueError("params.agentId is required")
    if "name" not in params:
        raise ValueError("params.name is required")

    agent_id = normalize_agent_id(params["agentId"])
    name = _validate_workspace_file_name(params["name"])

    agent_registry = getattr(ctx, "agent_registry", None)
    if agent_registry is None:
        root = _workspace_file_root(ctx, agent_id)
        if root is None:
            raise RpcUnavailableError("Agent registry not available")
        safe_name, content = _read_workspace_agent_file(root, name)
        return {"name": safe_name, "content": content}
    content = await agent_registry.get_agent_file(agent_id, name)
    return cast(dict, content)


def _refuse_foreign_agent_files(ctx: RpcContext, agent_id: str) -> None:
    """An agent binding may write its own definition files only.

    The files (``AGENTS.md``, ``SOUL.md``, ...) are another agent's system
    prompt; rewriting them is the same widening as ``agents.update``. Any
    binding other than the target agent itself is refused, ``unbound``
    (a console that proved no operator) included: it has no agent of its own.
    The operator is not refused.
    """
    from agentos.gateway.agent_surface import agent_binding

    binding = agent_binding(ctx)
    if binding is None:
        return
    if binding.agent_id and normalize_agent_id(binding.agent_id) == agent_id:
        return
    raise RpcHandlerError(
        "agent.operator_required",
        "Writing another agent's files is the user's to do; an agent cannot, and a console "
        "that has not unlocked approvals cannot either. Ask the user to do it in the app, or "
        "to unlock the console.",
        details=binding.to_dict(),
    )


@_d.method("agents.files.set")
async def _handle_agents_files_set(params: dict | None, ctx: RpcContext) -> dict:
    if not isinstance(params, dict):
        raise ValueError("params required: agentId, name, content")
    if "agentId" not in params:
        raise ValueError("params.agentId is required")
    if "name" not in params:
        raise ValueError("params.name is required")
    if "content" not in params:
        raise ValueError("params.content is required")

    name = _validate_workspace_file_name(params["name"])
    # Validate file extension
    ext = "." + name.rsplit(".", 1)[-1] if "." in name else ""
    if ext not in _ALLOWED_FILE_EXTENSIONS:
        raise ValueError(
            f"File extension not allowed: {ext}. Allowed: {sorted(_ALLOWED_FILE_EXTENSIONS)}"
        )

    content = params["content"]
    _refuse_foreign_agent_files(ctx, normalize_agent_id(params["agentId"]))

    agent_registry = getattr(ctx, "agent_registry", None)
    if agent_registry is None:
        agent_id = normalize_agent_id(params["agentId"])
        root = _workspace_file_root(ctx, agent_id)
        if root is None:
            raise RpcUnavailableError("Agent registry not available")
        return _write_workspace_agent_file(root, name, content)
    result = await agent_registry.set_agent_file(
        normalize_agent_id(params["agentId"]),
        name,
        content,
    )
    return cast(dict, result)


@_d.method("agent.identity.get")
async def _handle_agent_identity_get(params: dict | None, ctx: RpcContext) -> dict:
    agent_id = normalize_agent_id((params or {}).get("agentId", "main"))

    identity_service = _get_identity_service(ctx)
    identity = await identity_service.get_identity(agent_id)
    return cast(dict, identity)
