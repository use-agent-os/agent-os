"""Agent scope — per-agent data directory resolution."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import structlog

from agentos.session.keys import normalize_agent_id

log = structlog.get_logger(__name__)


def default_agentos_home() -> Path:
    """Return the user-level AgentOS home directory.

    Delegates to :func:`agentos.paths.default_agentos_home` so the
    ``AGENTOS_STATE_DIR`` env override is honored uniformly.
    """
    from agentos.paths import default_agentos_home as _impl

    return _impl()


def default_state_dir() -> Path:
    """Return the default internal state directory."""
    return default_agentos_home() / "state"


def default_workspace_dir() -> Path:
    """Return the default visible agent workspace directory."""
    return default_agentos_home() / "workspace"


def _config_value(config: object | None, name: str) -> str | None:
    value = getattr(config, name, None) if config is not None else None
    return value if isinstance(value, str) and value else None


def _field_value(value: object, name: str, default: object = None) -> object:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _string_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _configured_agent_field(
    config: object | None,
    normalized_agent_id: str,
    field_name: str,
) -> object | None:
    if config is None or normalized_agent_id == "main":
        return None
    agents = getattr(config, "agents", None)
    if isinstance(agents, Mapping):
        entry = agents.get(normalized_agent_id)
        if entry is None or not bool(_field_value(entry, "enabled", True)):
            return None
        return _field_value(entry, field_name)
    if not isinstance(agents, list | tuple):
        return None
    for entry in agents:
        if normalize_agent_id(str(_field_value(entry, "id", ""))) != normalized_agent_id:
            continue
        if not bool(_field_value(entry, "enabled", True)):
            return None
        return _field_value(entry, field_name)
    return None


def any_agent_skill_allowlist(config: object | None) -> bool:
    """Whether any agent entry in *config* carries a ``skills`` list."""
    agents = getattr(config, "agents", None)
    if isinstance(agents, Mapping):
        entries: list[object] = list(agents.values())
    elif isinstance(agents, list | tuple):
        entries = list(agents)
    else:
        return False
    return any(isinstance(_field_value(e, "skills"), list | tuple) for e in entries)


def resolve_agent_skill_allowlist(config: object | None, agent_id: str | None) -> list[str] | None:
    """Skill names an agent entry restricts itself to, or ``None`` for all.

    ``main`` and unknown agents get ``None``. Unlike the other per-agent
    fields the list holds for a disabled entry too: a disabled agent can
    still be spawned unless ``subagents.enforce_disabled_agents`` is set, and
    it must not get every skill then. ``[]`` means the agent is offered no
    skills.
    """
    normalized = normalize_agent_id(agent_id)
    if config is None or normalized == "main":
        return None
    agents = getattr(config, "agents", None)
    entries: list[object] = []
    if isinstance(agents, Mapping):
        entry = agents.get(normalized)
        entries = [entry] if entry is not None else []
    elif isinstance(agents, list | tuple):
        entries = [
            entry
            for entry in agents
            if normalize_agent_id(str(_field_value(entry, "id", ""))) == normalized
        ]
    if not entries:
        return None
    skills = _field_value(entries[0], "skills")
    if not isinstance(skills, list | tuple):
        return None
    return [str(name) for name in skills]


def _configured_agent_workspace(config: object | None, normalized_agent_id: str) -> Path | None:
    workspace = _configured_agent_field(config, normalized_agent_id, "workspace")
    return Path(str(workspace)).expanduser() if workspace else None


def _configured_agent_model(config: object | None, normalized_agent_id: str) -> str | None:
    return _string_value(_configured_agent_field(config, normalized_agent_id, "model"))


def resolve_agent_state_dir(
    agent_id: str,
    config: object | None = None,
    *,
    state_dir: str | Path | None = None,
) -> Path:
    """Return the internal state directory for an agent."""
    base = state_dir or _config_value(config, "state_dir") or default_state_dir()
    return Path(base) / "agents" / normalize_agent_id(agent_id)


def resolve_agent_workspace_dir(
    agent_id: str,
    config: object | None = None,
    *,
    state_dir: str | Path | None = None,
) -> Path:
    """Return the visible workspace directory for an agent.

    When no workspace is configured, fall back to AgentOS's user-level
    workspace directory instead of internal state.
    """
    workspace = _config_value(config, "workspace_dir")
    normalized = normalize_agent_id(agent_id)
    configured = _configured_agent_workspace(config, normalized)
    if configured is not None:
        return configured
    root = Path(workspace) if workspace else default_workspace_dir()
    return root if normalized == "main" else default_agent_workspace_dir(root, normalized)


def legacy_agent_workspace_dir(root: str | Path, agent_id: str) -> Path:
    """Where an agent's default workspace used to be: inside ``main``'s.

    ``<workspace>/agents/<id>`` made every other agent's files part of the
    main agent's workspace: its checkpoints, searches, strict-read roots and
    sandbox mount all covered them. Still the layout for a workspace that is
    its own volume (see :func:`default_agent_workspace_dir`).
    """
    return Path(root) / "agents" / normalize_agent_id(agent_id)


def sibling_agent_workspace_dir(root: str | Path, agent_id: str) -> Path | None:
    """``<workspace>-<id>`` beside the main workspace, or ``None`` when it has no name."""
    base = Path(root)
    if not base.name:
        return None
    return base.with_name(f"{base.name}-{normalize_agent_id(agent_id)}")


def workspace_is_own_volume(root: str | Path) -> bool:
    """Whether the main workspace sits on a different filesystem than its parent.

    A workspace mounted as a volume of its own (a container bind mount, an
    external disk) has nothing durable beside it: a sibling directory would
    land on the parent's filesystem, off the volume. A workspace that does
    not exist yet, or cannot be read, is assumed to share its parent's.
    """
    base = Path(root).expanduser()
    try:
        return base.stat().st_dev != base.parent.stat().st_dev
    except (OSError, ValueError):
        return False


def default_agent_workspace_dir(root: str | Path, agent_id: str) -> Path:
    """The workspace of an agent that configures none, given ``main``'s *root*.

    Agents live beside the main workspace (``<workspace>-<id>``), not inside
    it. Two cases keep the earlier ``<workspace>/agents/<id>``:

    * the main workspace is its own volume, so a sibling would leave it;
    * that directory already holds the agent and nothing is at the sibling
      path yet, which is an install the gateway has not migrated
      (:mod:`agentos.agents.workspace_layout`). Reading it there keeps the
      agent's files in use until they are moved.
    """
    legacy = legacy_agent_workspace_dir(root, agent_id)
    sibling = sibling_agent_workspace_dir(root, agent_id)
    if sibling is None or workspace_is_own_volume(root):
        return legacy
    try:
        unmigrated = (
            legacy.expanduser().is_dir()
            and not legacy.expanduser().is_symlink()
            and not os.path.lexists(sibling.expanduser())
        )
    except (OSError, ValueError):
        unmigrated = False
    return legacy if unmigrated else sibling


def resolve_agent_provider(agent_id: str, config: object | None = None) -> str | None:
    """Explicit provider of an enabled custom agent, or None to use the gateway."""
    return _string_value(_configured_agent_field(config, normalize_agent_id(agent_id), "provider"))


def resolve_agent_model(
    agent_id: str,
    config: object | None = None,
    *,
    explicit_model: object | None = None,
    session_model: object | None = None,
) -> str | None:
    """Resolve the model for an agent turn.

    Precedence is explicit call override, persisted session model, then the
    durable agent registry default from ``config.agents``.
    """
    return (
        _string_value(explicit_model)
        or _string_value(session_model)
        or _configured_agent_model(config, normalize_agent_id(agent_id))
    )


def resolve_agent_memory_source_dir(
    agent_id: str,
    config: object | None = None,
    *,
    source: str = "state",
    state_dir: str | Path | None = None,
) -> Path:
    """Return the Markdown memory source root for an agent."""
    if source == "workspace":
        return resolve_agent_workspace_dir(agent_id, config, state_dir=state_dir)
    if source == "state":
        return resolve_agent_state_dir(agent_id, config, state_dir=state_dir)
    raise ValueError("memory source must be 'state' or 'workspace'")


def resolve_agent_data_dir(agent_id: str, base: str | Path | None = None) -> Path:
    """Return the data directory for an agent: {base}/agents/{normalized_id}/"""
    return resolve_agent_state_dir(agent_id, state_dir=base)


def resolve_agent_memory_db(agent_id: str, base: str | Path | None = None) -> Path:
    """Return the memory DB path for an agent."""
    return resolve_agent_data_dir(agent_id, base) / "memory.db"


def resolve_agent_memory_dir(agent_id: str, base: str | Path | None = None) -> Path:
    """Return the memory files directory for an agent."""
    return resolve_agent_data_dir(agent_id, base) / "memory"


def maybe_migrate_legacy_memory(base: str = "data") -> None:
    """One-time migration: move data/memory.db + data/memory/ → data/agents/main/."""
    legacy_db = Path(base) / "memory.db"
    target_dir = resolve_agent_data_dir("main", base)

    if not legacy_db.exists():
        return
    if (target_dir / "memory.db").exists():
        return

    target_dir.mkdir(parents=True, exist_ok=True)

    for suffix in ("", "-wal", "-shm"):
        src = Path(f"{legacy_db}{suffix}")
        if src.exists():
            src.rename(target_dir / f"memory.db{suffix}")

    legacy_dir = Path(base) / "memory"
    if legacy_dir.is_dir():
        legacy_dir.rename(target_dir / "memory")

    log.info("legacy_memory_migrated", target=str(target_dir))
