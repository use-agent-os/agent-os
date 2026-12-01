"""The closed vocabulary of setup operations, with no imports from the gateway.

The ``propose_setup`` tool builds its JSON schema from these names at import
time, and the gateway package imports the tools, so this module must not pull
in the registry or the gateway (``agentos.agents.setup_ops`` does). A test
pins :data:`ROLE_NAMES` and :data:`MAX_TEAM_ROLES` to ``agentos.agents.roles``.
"""

from __future__ import annotations

MAX_OPERATIONS = 10
#: A ``team.create`` with ``roles`` is one change however many roles it has (up to this).
MAX_TEAM_ROLES = 12

OPERATION_NAMES: tuple[str, ...] = (
    "agent.create",
    "team.create",
    "binding.add",
    "binding.remove",
    "agent.set",
    "session_access.set",
    "agent.persona.set",
)
ROLE_NAMES: tuple[str, ...] = ("coordinator", "researcher", "writer", "reviewer")
DELEGATION_MODES: tuple[str, ...] = ("prefer", "suggest", "off")
SESSION_VISIBILITIES: tuple[str, ...] = ("all", "agent", "tree", "self")

MATCH_FIELDS: frozenset[str] = frozenset(
    {"channel", "account", "peer_kind", "peer_id", "guild_id", "team_id"}
)
SESSION_FIELDS: frozenset[str] = frozenset({"visibility", "agent_to_agent", "allow_pairs"})
#: Fields of one custom role in ``team.create``'s ``roles`` list.
TEAM_ROLE_FIELDS: frozenset[str] = frozenset(
    {"id", "name", "description", "persona", "instructions", "skills", "model", "avatar"}
)

#: Fields each operation accepts, besides ``op`` itself. Anything else is refused.
OPERATION_FIELDS: dict[str, frozenset[str]] = {
    "agent.create": frozenset({"agent_id", "name", "role", "description", "model"}),
    "team.create": frozenset({"prefix", "coordinator", "roles"}),
    "binding.add": frozenset({"agent_id", "match", "comment"}),
    "binding.remove": frozenset({"agent_id", "match"}),
    "agent.set": frozenset({"agent_id", "skills", "model", "delegation_mode", "allow_agents"}),
    "session_access.set": SESSION_FIELDS,
    "agent.persona.set": frozenset(
        {"agent_id", "name", "persona", "instructions", "avatar", "overwrite"}
    ),
}
