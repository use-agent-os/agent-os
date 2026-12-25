"""Config-backed durable agent registry."""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

from agentos.agents.scope import resolve_agent_workspace_dir
from agentos.gateway.config import (
    AgentBinding,
    AgentEntryConfig,
    AgentSubagentDefaults,
    BindingMatch,
    GatewayConfig,
    SessionAccessConfig,
)
from agentos.gateway.config_commit import assert_base_revision
from agentos.identity.bootstrap import (
    CORE_BOOTSTRAP_TEMPLATE_FILENAMES,
    ONE_SHOT_BOOTSTRAP_FILENAME,
    ensure_agent_workspace,
)
from agentos.session.keys import normalize_agent_id


def _dotted_paths(payload: Any, prefix: str) -> set[str]:
    """Recursively collect dotted paths under ``prefix`` for dict/list payloads.

    List indices become numeric path segments (``agents.0.name``) so every
    concrete leaf the config carries is named. Scalars contribute nothing beyond
    the ``prefix`` the caller already added.
    """
    paths: set[str] = set()
    if isinstance(payload, dict):
        for key, value in payload.items():
            current = f"{prefix}.{key}"
            paths.add(current)
            paths.update(_dotted_paths(value, current))
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            current = f"{prefix}.{index}"
            paths.add(current)
            paths.update(_dotted_paths(value, current))
    return paths


def _subagents_value(value: Any) -> AgentSubagentDefaults | None:
    """A ``subagents`` block from a model, a mapping or ``None`` (which clears it)."""
    if value is None or isinstance(value, AgentSubagentDefaults):
        return value
    if not isinstance(value, dict):
        raise ValueError("subagents must be an object")
    return AgentSubagentDefaults.model_validate(value)


_WORKSPACE_AGENT_FILE_NAMES = (
    *CORE_BOOTSTRAP_TEMPLATE_FILENAMES,
    ONE_SHOT_BOOTSTRAP_FILENAME,
    "MEMORY.md",
    "memory.md",
)
_WORKSPACE_AGENT_FILE_NAME_SET = frozenset(_WORKSPACE_AGENT_FILE_NAMES)
_ALLOWED_FILE_EXTENSIONS = frozenset({".md", ".txt", ".yaml", ".yml", ".j2"})
_MAIN_AGENT_NAME = "Main Agent"

#: Config roots the registry writes. None is hot-applied (see
#: ``gateway.rpc_config._has_unproven_live_change``), so each write records its
#: root as a pending restart reason (``config_commit.pending_restart_metadata``).
_RESTART_ROOTS = ("agents", "bindings", "session_access")


class _Batch:
    """Config paths written inside :meth:`AgentRegistry.batch`, persisted once at its end."""

    def __init__(self) -> None:
        self.paths: set[str] = set()


#: ``id()`` of each config an :meth:`AgentRegistry.batch` is writing right now.
_OPEN_BATCH_CONFIGS: set[int] = set()


def agent_batch_open(config: object) -> bool:
    """True while a registry batch is writing *config*; config writes wait for it."""
    return id(config) in _OPEN_BATCH_CONFIGS


class AgentRegistry:
    """Durable agent registry backed by ``GatewayConfig.agents``."""

    def __init__(
        self,
        config: GatewayConfig,
        *,
        config_path: str | Path | None = None,
        persist_changes: bool = True,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.persist_changes = persist_changes
        self._batch: _Batch | None = None

    @contextlib.asynccontextmanager
    async def batch(self, *, expected_revision: str | None = None) -> AsyncIterator[None]:
        """Make the registry writes in the block one config write: all of them or none.

        Each method still validates against the config as the earlier writes in
        the block left it, so a later write can name an agent an earlier one
        created. If the block raises, or the one write at its end fails, the
        agents, bindings and session access go back to what they were.

        With *expected_revision* the config must still be the revision the
        caller based its writes on: checked before the block changes anything,
        and again just before the write, so a write that landed in the file
        during the block fails the batch instead of being written over. While
        the batch is open :func:`agent_batch_open` is true, and the config RPCs
        refuse to write that config.

        The block must not yield to the event loop: the write guard is only
        sound while nothing else runs between the first change and the write,
        so the registry methods awaited in it may not suspend. A config write
        that does meet the open guard fails with a retryable error, never a
        silent loss.
        """
        if self._batch is not None:
            raise RuntimeError("an agent registry batch is already open")
        if expected_revision is not None:
            assert_base_revision(self.config, expected_revision)
        snapshot = self._snapshot()
        key = id(self.config)
        self._batch = batch = _Batch()
        _OPEN_BATCH_CONFIGS.add(key)
        try:
            yield
            self._batch = None
            # A block that changed no config (an ``agent.persona.set`` only writes
            # workspace files) leaves the file, and its backups, as they are.
            if batch.paths:
                await self._write(batch.paths, expected_revision=expected_revision)
        except BaseException:
            self._batch = None
            self._restore(snapshot)
            raise
        finally:
            _OPEN_BATCH_CONFIGS.discard(key)

    def _snapshot(self) -> tuple[list[AgentEntryConfig], list[AgentBinding], SessionAccessConfig]:
        return (
            list(self.config.agents),
            list(self.config.bindings),
            self.config.session_access.model_copy(deep=True),
        )

    def _restore(self, snapshot: tuple[list[AgentEntryConfig], list[AgentBinding], Any]) -> None:
        self.config.agents, self.config.bindings, self.config.session_access = snapshot

    async def list_agents(self, *, include_builtin: bool = True) -> list[dict[str, Any]]:
        agents: list[dict[str, Any]] = []
        if include_builtin:
            agents.append(self._main_agent_summary())
        agents.extend(self._entry_summary(entry) for entry in self.config.agents)
        return agents

    async def create_agent(
        self,
        *,
        agent_id: str,
        name: str | None = None,
        description: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        workspace: str | None = None,
        agent_dir: str | None = None,
        tools: dict[str, Any] | list[str] | str | None = None,
        enabled: bool = True,
        system_prompt: str | None = None,
        skills: list[str] | None = None,
        subagents: AgentSubagentDefaults | dict[str, Any] | None = None,
        created_via: Literal["operator", "template", "agent_proposal"] | None = None,
        created_by: str | None = None,
    ) -> dict[str, Any]:
        normalized = self._normalize_user_agent_id(agent_id)
        if self._find_index(normalized) >= 0:
            raise ValueError(f'Agent "{normalized}" already exists')
        entry = AgentEntryConfig(
            id=normalized,
            name=(name or normalized).strip() or normalized,
            description=description or None,
            model=model or None,
            provider=provider,
            workspace=workspace or None,
            agent_dir=agent_dir or None,
            tools=tools,
            enabled=enabled,
            system_prompt=system_prompt or None,
            skills=_coerce_skills(skills),
            subagents=_subagents_value(subagents),
            created_via=created_via,
            created_by=created_by or None,
        )
        self.config.agents.append(entry)
        await self._persist()
        return self._entry_summary(entry)

    async def create_agents(self, entries: list[AgentEntryConfig]) -> list[dict[str, Any]]:
        """Add several entries in one config write, all or none.

        Every id is checked (against the config and against each other) before
        anything changes; if persisting fails the config is left as it was.
        """
        seen: set[str] = set()
        for entry in entries:
            normalized = self._normalize_user_agent_id(entry.id)
            if normalized in seen or self._find_index(normalized) >= 0:
                raise ValueError(f'Agent "{normalized}" already exists')
            seen.add(normalized)
        previous = self.config.agents
        self.config.agents = [*previous, *entries]
        try:
            await self._persist()
        except BaseException:
            self.config.agents = previous
            raise
        return [self._entry_summary(entry) for entry in entries]

    async def update_agent(self, agent_id: str, **fields: Any) -> dict[str, Any]:
        normalized = self._normalize_user_agent_id(agent_id)
        index = self._require_index(normalized)
        entry = self.config.agents[index]
        updates: dict[str, Any] = {}
        for field in (
            "name",
            "description",
            "model",
            "provider",
            "workspace",
            "agent_dir",
            "tools",
            "enabled",
            "system_prompt",
        ):
            if field in fields:
                updates[field] = fields[field]
        if "systemPrompt" in fields:
            updates["system_prompt"] = fields["systemPrompt"]
        if "agentDir" in fields:
            updates["agent_dir"] = fields["agentDir"]
        if "skills" in fields:
            updates["skills"] = _coerce_skills(fields["skills"])
        if "subagents" in fields:
            updates["subagents"] = _subagents_value(fields["subagents"])
        if not updates:
            raise ValueError("No fields to update")
        next_entry = AgentEntryConfig.model_validate(
            {**entry.model_dump(exclude_unset=True), **updates}
        )
        self.config.agents[index] = next_entry
        await self._persist()
        return self._entry_summary(next_entry)

    async def delete_agent(self, agent_id: str, *, prune: bool = True) -> list[str]:
        """Delete the agent, and drop it from every other agent's ``allow_agents``.

        Returns the ids of the agents whose ``allow_agents`` named it. A list
        left empty stays empty (``[]``: delegate to no one), never unset, which
        could widen what that agent may reach. ``prune=False`` leaves the other
        agents as they are (an undo putting back the config from before the
        agent existed). If persisting fails the config is left as it was.
        """
        normalized = self._normalize_user_agent_id(agent_id)
        index = self._require_index(normalized)
        previous = self.config.agents
        agents = [entry for position, entry in enumerate(previous) if position != index]
        pruned: list[str] = []
        for position, entry in enumerate(agents if prune else ()):
            block = entry.subagents
            if block is None or not block.allow_agents:
                continue
            kept = [a for a in block.allow_agents if normalize_agent_id(a) != normalized]
            if len(kept) == len(block.allow_agents):
                continue
            subagents = block.model_copy(update={"allow_agents": kept})
            agents[position] = entry.model_copy(update={"subagents": subagents})
            pruned.append(entry.id)
        self.config.agents = agents
        try:
            await self._persist()
        except BaseException:
            self.config.agents = previous
            raise
        return pruned

    async def list_bindings(self, *, agent_id: str | None = None) -> list[dict[str, Any]]:
        """Bindings in config order, optionally only those routing to *agent_id*."""
        from agentos.gateway.bindings import binding_summary

        wanted = normalize_agent_id(agent_id) if agent_id else None
        return [
            binding_summary(index, binding)
            for index, binding in enumerate(self.config.bindings)
            if wanted is None or binding.agent_id == wanted
        ]

    async def add_binding(
        self,
        *,
        agent_id: str,
        match: BindingMatch | dict[str, Any],
        comment: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Append a binding. Refuses one whose match another binding already has.

        Refuses an agent no ``[[agents]]`` entry defines (a typo) unless
        *force*: a binding can be written before its agent, but then the
        gateway routes those chats to the channel entry's agent until it
        exists, and ``agentos doctor`` reports it.
        """
        from agentos.gateway.bindings import (
            BindingExistsError,
            UnknownBindingAgentError,
            binding_summary,
            describe_match,
        )

        if not isinstance(match, BindingMatch):
            match = BindingMatch(**match)
        binding = AgentBinding(agent_id=agent_id, match=match, comment=comment or None)
        for existing in self.config.bindings:
            if existing.match == binding.match:
                raise BindingExistsError(
                    f"A binding for {describe_match(binding.match)} already routes to "
                    f'"{existing.agent_id}"; remove it first'
                )
        if not force and binding.agent_id != "main" and self._find_entry(binding.agent_id) is None:
            raise UnknownBindingAgentError(
                f'No agent "{binding.agent_id}" is defined; add it first (agentos agents add) '
                "or force the binding"
            )
        await self._commit_bindings([*self.config.bindings, binding])
        return binding_summary(len(self.config.bindings) - 1, binding)

    async def remove_bindings(
        self,
        *,
        agent_id: str | None = None,
        match: BindingMatch | dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Remove the bindings with exactly *match* (and *agent_id*, when given).

        Without *match*, every binding of *agent_id* goes. Raises ``KeyError``
        when nothing matched, ``ValueError`` when neither filter is given.
        """
        from agentos.gateway.bindings import binding_summary

        if match is None and not agent_id:
            raise ValueError("Name the agent or the match of the bindings to remove")
        wanted_agent = normalize_agent_id(agent_id) if agent_id else None
        wanted_match = None
        if match is not None:
            wanted_match = match if isinstance(match, BindingMatch) else BindingMatch(**match)
        removed: list[dict[str, Any]] = []
        kept: list[AgentBinding] = []
        for index, binding in enumerate(self.config.bindings):
            if (wanted_agent is None or binding.agent_id == wanted_agent) and (
                wanted_match is None or binding.match == wanted_match
            ):
                removed.append(binding_summary(index, binding))
            else:
                kept.append(binding)
        if not removed:
            raise KeyError("No matching binding")
        await self._commit_bindings(kept)
        return removed

    async def remove_binding_at(
        self,
        index: int,
        *,
        agent_id: str | None = None,
        match: BindingMatch | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Remove the binding at config *index* (as ``list_bindings`` numbers it).

        *agent_id* and *match*, when given, must be the rule's: an index read
        before another removal shifted the list then fails instead of removing
        a different rule. Raises ``KeyError`` when no rule fits.
        """
        from agentos.gateway.bindings import binding_summary

        if not 0 <= index < len(self.config.bindings):
            raise KeyError(f"No binding #{index}")
        binding = self.config.bindings[index]
        if agent_id and binding.agent_id != normalize_agent_id(agent_id):
            raise KeyError(f"Binding #{index} does not route to {normalize_agent_id(agent_id)}")
        if match is not None:
            wanted = match if isinstance(match, BindingMatch) else BindingMatch(**match)
            if binding.match != wanted:
                raise KeyError(f"Binding #{index} has a different match")
        removed = binding_summary(index, binding)
        kept = [b for position, b in enumerate(self.config.bindings) if position != index]
        await self._commit_bindings(kept)
        return removed

    async def _commit_bindings(self, bindings: list[AgentBinding]) -> None:
        """Make *bindings* the config's, restoring the old list if persisting fails."""
        previous = self.config.bindings
        self.config.bindings = bindings
        try:
            await self._persist(self._bindings_explicit_paths())
        except BaseException:
            self.config.bindings = previous
            raise

    def agent_entry(self, agent_id: str) -> AgentEntryConfig | None:
        """The ``[[agents]]`` entry for *agent_id*, or ``None`` (``main`` has none)."""
        return self._find_entry(normalize_agent_id(agent_id))

    async def set_session_access(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Change the ``[session_access]`` fields named in *updates*; others stay.

        Raises ``ValueError`` for a field or value the model rejects.
        """
        previous = self.config.session_access
        merged = {**previous.model_dump(), **updates}
        self.config.session_access = SessionAccessConfig.model_validate(merged)
        try:
            toml = self.config.to_toml_dict() if hasattr(self.config, "to_toml_dict") else {}
            paths = {"session_access"} | _dotted_paths(toml.get("session_access"), "session_access")
            await self._persist(paths)
        except BaseException:
            self.config.session_access = previous
            raise
        return self.config.session_access.model_dump()

    def get_agent_model(self, agent_id: str) -> str | None:
        entry = self._find_entry(normalize_agent_id(agent_id))
        return entry.model if entry is not None and entry.enabled else None

    def get_agent_name(self, agent_id: str) -> str | None:
        """The display name ``list_agents`` shows; ``None`` for an unknown agent."""
        normalized = normalize_agent_id(agent_id)
        if normalized == "main":
            return _MAIN_AGENT_NAME
        entry = self._find_entry(normalized)
        return entry.name or None if entry is not None else None

    def get_agent_workspace(self, agent_id: str) -> Path:
        entry = self._find_entry(normalize_agent_id(agent_id))
        if entry is not None and entry.workspace:
            return Path(entry.workspace).expanduser()
        return resolve_agent_workspace_dir(agent_id, self.config)

    async def list_agent_files(self, agent_id: str) -> list[dict[str, Any]]:
        root = self._workspace_root(agent_id)
        return [self._workspace_file_entry(root, name) for name in _WORKSPACE_AGENT_FILE_NAMES]

    async def get_agent_file(self, agent_id: str, name: str) -> dict[str, Any]:
        root = self._workspace_root(agent_id)
        safe_name, path = self._resolve_workspace_agent_file(root, name)
        content = self._read_workspace_agent_file(path)
        return {"name": safe_name, "content": content}

    async def set_agent_file(self, agent_id: str, name: str, content: Any) -> dict[str, Any]:
        ext = "." + name.rsplit(".", 1)[-1] if "." in name else ""
        if ext not in _ALLOWED_FILE_EXTENSIONS:
            raise ValueError(
                f"File extension not allowed: {ext}. Allowed: {sorted(_ALLOWED_FILE_EXTENSIONS)}"
            )
        root = self._workspace_root(agent_id)
        safe_name, path = self._resolve_workspace_agent_file(root, name)
        text = content if isinstance(content, str) else str(content)
        data = text.encode("utf-8")
        fd = self._open_workspace_agent_file_for_write(path)
        try:
            self._validate_safe_file_stat(os.fstat(fd))
            os.ftruncate(fd, 0)
            os.write(fd, data)
        finally:
            os.close(fd)
        return {"name": safe_name, "path": safe_name, "size": len(data)}

    def _find_index(self, agent_id: str) -> int:
        for index, entry in enumerate(self.config.agents):
            if normalize_agent_id(entry.id) == agent_id:
                return index
        return -1

    def _require_index(self, agent_id: str) -> int:
        index = self._find_index(agent_id)
        if index < 0:
            raise KeyError(f'Agent "{agent_id}" not found')
        return index

    def _find_entry(self, agent_id: str) -> AgentEntryConfig | None:
        index = self._find_index(agent_id)
        return self.config.agents[index] if index >= 0 else None

    @staticmethod
    def _normalize_user_agent_id(agent_id: str) -> str:
        normalized = normalize_agent_id(agent_id)
        if normalized == "main":
            raise ValueError("Cannot modify builtin agent: main")
        return normalized

    async def _persist(self, explicit_paths: set[str] | None = None) -> None:
        paths = explicit_paths if explicit_paths is not None else self._agents_explicit_paths()
        if self._batch is not None:
            self._batch.paths.update(paths)
            return
        await self._write(paths)

    async def _write(self, paths: set[str], *, expected_revision: str | None = None) -> None:
        if self.persist_changes:
            if expected_revision is not None and getattr(self.config, "config_path", None):
                # The batch's own changes live in memory until this write, so the
                # file is what still says whether another writer got in first.
                assert_base_revision(self.config, expected_revision)
            # Route through the override-aware gateway writer (NOT the onboarding
            # writer directly) so a one-off CLI --listen/--port/--debug that
            # run_gateway injected into this in-memory config is never frozen into
            # config.toml by an agents.* mutation. The registry only ever mutates
            # ``agents``, ``bindings`` and ``session_access``, and those dotted
            # paths are the explicit paths — the runtime-override map restores
            # everything else to its on-disk original. Imported lazily to avoid an
            # import cycle.
            from agentos.gateway.config_persist import persist_config

            target = self.config_path or self.config.config_path
            if target is not None and not getattr(self.config, "config_path", None):
                self.config.config_path = str(target)
            persist_config(self.config, explicit_paths=paths)
        _record_restart_reasons(self.config, paths)

    def _agents_explicit_paths(self) -> set[str]:
        """Every dotted path under ``agents`` this registry may have changed.

        The registry mutates only ``agents``, so persisting exactly those paths
        (top-level ``agents`` plus each nested entry path) marks the agent edit
        as an explicit change that must survive, while leaving bind/auth fields
        to the runtime-override restore.
        """
        toml = self.config.to_toml_dict() if hasattr(self.config, "to_toml_dict") else {}
        agents = toml.get("agents")
        paths: set[str] = {"agents"}
        paths.update(_dotted_paths(agents, "agents"))
        return paths

    def _bindings_explicit_paths(self) -> set[str]:
        """Every dotted path under ``bindings``, as :meth:`_agents_explicit_paths`."""
        toml = self.config.to_toml_dict() if hasattr(self.config, "to_toml_dict") else {}
        paths: set[str] = {"bindings"}
        paths.update(_dotted_paths(toml.get("bindings"), "bindings"))
        return paths

    def _main_agent_summary(self) -> dict[str, Any]:
        return {
            "id": "main",
            "name": _MAIN_AGENT_NAME,
            "description": "Primary AgentOS agent",
            "model": None,
            "workspace": str(resolve_agent_workspace_dir("main", self.config)),
            "enabled": True,
            "isBuiltin": True,
            "type": "builtin",
            "tools": [],
        }

    def _entry_summary(self, entry: AgentEntryConfig) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "id": entry.id,
            "name": entry.name or entry.id,
            "description": entry.description,
            "model": entry.model,
            "workspace": entry.workspace or str(resolve_agent_workspace_dir(entry.id, self.config)),
            "agentDir": entry.agent_dir,
            "enabled": entry.enabled,
            "isBuiltin": False,
            "type": "custom",
            "tools": self._tool_summary(entry.tools),
        }
        if entry.provider:
            summary["provider"] = entry.provider
        if entry.subagents is not None:
            summary["subagents"] = entry.subagents.model_dump(exclude_none=True)
        if entry.skills is not None:
            summary["skills"] = list(entry.skills)
        if entry.created_via is not None:
            summary["createdVia"] = entry.created_via
        if entry.created_by is not None:
            summary["createdBy"] = entry.created_by
        return summary

    @staticmethod
    def _tool_summary(tools: dict[str, Any] | list[str] | str | None) -> list[str]:
        if tools is None:
            return []
        if isinstance(tools, str):
            return [tools]
        if isinstance(tools, list):
            return [str(item) for item in tools if str(item).strip()]
        allow = tools.get("allow")
        if isinstance(allow, str):
            return [allow]
        if isinstance(allow, list):
            return [str(item) for item in allow if str(item).strip()]
        return []

    def _workspace_root(self, agent_id: str) -> Path:
        normalized = normalize_agent_id(agent_id)
        return ensure_agent_workspace(self.get_agent_workspace(normalized)).workspace_dir

    @staticmethod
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

    @staticmethod
    def _validate_workspace_file_name(name: str) -> str:
        if not isinstance(name, str) or not name:
            raise ValueError("params.name is required")
        if name != Path(name).name or "/" in name or "\\" in name:
            raise ValueError("workspace file name must not contain path separators")
        if name not in _WORKSPACE_AGENT_FILE_NAME_SET:
            raise ValueError(f"Unsupported workspace agent file: {name}")
        return name

    def _resolve_workspace_agent_file(self, root: Path, name: str) -> tuple[str, Path]:
        safe_name = self._validate_workspace_file_name(name)
        path = root / safe_name
        try:
            path.resolve(strict=False).relative_to(root.resolve())
        except ValueError as exc:
            raise ValueError("workspace file escapes workspace root") from exc
        return safe_name, path

    @staticmethod
    def _validate_safe_file_stat(file_stat: os.stat_result) -> None:
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError("workspace agent file must be a regular file")
        if getattr(file_stat, "st_nlink", 1) > 1:
            raise ValueError("workspace agent file must not be hardlinked")

    def _read_workspace_agent_file(self, path: Path) -> str:
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, os.O_RDONLY | nofollow)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise ValueError("workspace agent file must not be a symlink") from exc

        try:
            self._validate_safe_file_stat(os.fstat(fd))
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                return handle.read()
        finally:
            if fd != -1:
                os.close(fd)

    def _open_workspace_agent_file_for_write(self, path: Path) -> int:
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
        self._validate_safe_file_stat(file_stat)
        try:
            return os.open(path, os.O_WRONLY | nofollow)
        except OSError as exc:
            raise ValueError("workspace agent file must not be a symlink") from exc


def _record_restart_reasons(config: GatewayConfig, paths: set[str]) -> None:
    """Note on *config* that a restart is needed for the registry roots *paths* touch.

    A running gateway keeps the bindings and agents it started with, so the
    write is not live until the restart; ``config_commit`` keeps the reason, and
    the config RPCs and ``doctor`` read it back through ``pending_restart_metadata``.
    """
    from agentos.gateway.config_commit import _record_pending_restart

    roots = {path.split(".", 1)[0] for path in paths} & set(_RESTART_ROOTS)
    if roots:
        _record_pending_restart(config, roots)


def _coerce_skills(value: Any) -> list[str] | None:
    """An agent's ``skills`` allowlist from an RPC or CLI value.

    ``None`` keeps every skill; a list names the allowed ones, trimmed and
    de-duplicated; an empty list allows none. Anything else -- a string
    included, so ``"a,b"`` or ``""`` is never guessed at -- is rejected; the
    CLI splits ``--skills a,b`` itself.
    """
    if value is None:
        return None
    if not isinstance(value, list | tuple):
        raise ValueError("skills must be a list of skill names or null")
    names: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("skills must be a list of skill names or null")
        name = item.strip()
        if name and name not in names:
            names.append(name)
    return names
