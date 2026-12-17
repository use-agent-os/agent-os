"""Shared permission posture helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agentos.permission_modes import PermissionMode, configured_mode, elevation_for_mode

ELEVATED_PERMISSION_MODES = frozenset({"on", "bypass", "full"})
PERMISSION_MODES = frozenset({"off", *ELEVATED_PERMISSION_MODES})

# The permission mode a scheduled job runs at, as its elevation token
# (``agentos.permission_modes``): "on" is Ask, "bypass" is Auto, "full" is
# Bypass. Nobody is at the keyboard when a job fires, so what its mode asks
# about goes to the owner through the approval queue
# (``tools.authority.approval_reaches_owner``) and the run waits for the answer.
CRON_ELEVATED_MODES = frozenset({"on", "bypass", "full"})

# Your own direct message (``permissions.owner_dm_mode``): "on" asks with
# Approve / Deny buttons in the chat, "bypass" does not ask. "full" is not
# offered: a phone account is easier to take over than the console.
OWNER_DM_ELEVATED_MODES = frozenset({"on", "bypass"})


def normalize_permission_mode(value: Any, *, default: str = "off") -> str:
    mode = str(value if value is not None else default).strip().lower()
    if mode == "restricted":
        return "off"
    if mode in PERMISSION_MODES:
        return mode
    allowed = ", ".join(sorted(PERMISSION_MODES | {"restricted"}))
    raise ValueError(f"permissions must be one of: {allowed}")


def normalize_cron_elevated(value: Any) -> str | None:
    """Validate a cron job's requested elevation. Write-side, strict.

    Returns the stored elevation token, or None when the job has no mode of its
    own. ``True`` is the ergonomic spelling every surface offers and means
    "bypass" (Auto); "full" (Bypass) has to be asked for by name. The public
    names ``ask`` and ``auto`` are accepted too; ``bypass`` here stays the token
    (Auto), because stored policies already carry it with that meaning. Callers
    that take a public mode translate it first
    (``permission_modes.elevation_from_public``).
    """

    if value is None:
        return None
    if value is False:
        return "off"
    if value is True:
        return "bypass"
    mode = str(value).strip().lower()
    if mode in ("off", "false", "none"):
        return "off"
    if mode == "":
        return None
    if mode == "ask":
        return "on"
    if mode == "auto":
        return "bypass"
    if mode in CRON_ELEVATED_MODES:
        return mode
    allowed = ", ".join(sorted(CRON_ELEVATED_MODES))
    raise ValueError(f"cron elevation must be one of: {allowed} (or off)")


def default_cron_elevation(owner_elevated: str | None) -> str | None:
    """The mode a job gets when its owner creates it without naming one.

    The owner's own mode at that moment, never above Auto: a job that asks about
    nothing has to be asked for by name.
    """
    if owner_elevated == "full":
        return "bypass"
    return owner_elevated if owner_elevated in CRON_ELEVATED_MODES else None


def cron_tool_policy_elevated(tool_policy: Any) -> str | None:
    """Read the elevation out of a persisted cron tool policy. Never raises.

    The write boundaries (rpc_cron, SchedulerOps) are what reject bad values;
    a row that predates them, or one hand-edited in the database, must not be
    able to break routing. Anything unrecognised reads as "not elevated".
    """

    if not isinstance(tool_policy, Mapping):
        return None
    try:
        mode = normalize_cron_elevated(tool_policy.get("elevated"))
        return None if mode == "off" else mode
    except ValueError:
        return None


def normalize_cron_delegation(value: Any) -> bool | None:
    """Validate a cron job's delegation opt-in. Write-side, strict.

    ``True`` lets the job's turn start subagents and wait for them. ``None``
    means the key was not given. Only a real boolean is accepted: a truthy
    string must not switch on a surface the caller did not spell out.
    """

    if value is None:
        return None
    if isinstance(value, bool):
        return value
    raise ValueError("cron delegation must be true or false")


def cron_tool_policy_delegation(tool_policy: Any) -> bool:
    """Read the delegation opt-in out of a persisted cron tool policy. Never raises.

    Like :func:`cron_tool_policy_elevated`, the read side is lenient about a
    row it cannot make sense of: anything but a literal ``True`` reads as off.
    """

    return isinstance(tool_policy, Mapping) and tool_policy.get("delegation") is True


def normalize_cron_browser(value: Any) -> bool | None:
    """Validate a cron job's browser opt-in. Write-side, strict.

    ``True`` puts the ``browser`` tool on the job's turn, which a scheduled run
    does not have otherwise. ``None`` means the key was not given. Only a real
    boolean is accepted, like :func:`normalize_cron_delegation`.
    """

    if value is None:
        return None
    if isinstance(value, bool):
        return value
    raise ValueError("cron browser must be true or false")


def cron_tool_policy_browser(tool_policy: Any) -> bool:
    """Read the browser opt-in out of a persisted cron tool policy. Never raises.

    Lenient on the read side: anything but a literal ``True`` reads as off.
    """

    return isinstance(tool_policy, Mapping) and tool_policy.get("browser") is True


#: Permission modes a job's coding-harness grant may fix. ``ask`` is not one of
#: them: a scheduled run has nobody to answer a prompt.
CRON_ACP_PERMISSION_MODES = ("approve-reads", "approve-all", "deny-all")
#: A grant without a mode lets the harness edit and run commands: its work is in a
#: managed worktree or an ``allowed_cwds`` directory either way, and a run whose
#: every edit is rejected still reports success. ``approve-reads`` is the explicit
#: read-only choice.
CRON_ACP_DEFAULT_PERMISSION_MODE = "approve-all"
_CRON_ACP_KEYS = frozenset({"agents", "permission_mode", "permissionMode", "worktree"})
_CRON_ACP_AGENT_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")


def normalize_cron_acp(value: Any) -> dict[str, Any] | None:
    """Validate a cron job's coding-harness grant. Write-side, strict.

    ``{"agents": [<harness ids>], "permission_mode": ..., "worktree": true}``
    lets the job's run start those ACP harnesses, and only those, with that
    fixed permission mode, in a managed git worktree or an ``[acp]
    allowed_cwds`` directory. ``None`` / ``False`` / an empty mapping mean no
    grant. Harness ids are named one by one (no ``*``); ``ask`` is refused
    because nobody answers a scheduled run's prompts; ``worktree`` cannot be
    turned off.
    """

    if value is None or value is False:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(
            "cron acp must be an object: {agents: [<harness ids>], permission_mode, worktree}"
        )
    if not value:
        return None
    unknown = sorted(str(key) for key in value if key not in _CRON_ACP_KEYS)
    if unknown:
        raise ValueError(f"cron acp has unknown keys: {', '.join(unknown)}")
    raw_agents = value.get("agents")
    if isinstance(raw_agents, str):
        raw_agents = [part for part in raw_agents.split(",")]
    if not isinstance(raw_agents, list | tuple) or not raw_agents:
        raise ValueError("cron acp.agents must list at least one harness id (for example codex)")
    agents: list[str] = []
    for raw in raw_agents:
        agent = raw.strip().lower() if isinstance(raw, str) else ""
        if not _CRON_ACP_AGENT_ID.fullmatch(agent):
            raise ValueError(
                f"cron acp.agents: {raw!r} is not a harness id; name each harness the job may "
                "start (for example codex, claude), '*' is not accepted"
            )
        if agent not in agents:
            agents.append(agent)
    raw_mode = value.get("permission_mode", value.get("permissionMode"))
    mode = (
        CRON_ACP_DEFAULT_PERMISSION_MODE
        if raw_mode is None
        else str(raw_mode).strip().lower()
        if isinstance(raw_mode, str)
        else ""
    )
    if mode == "ask":
        raise ValueError(
            "cron acp.permission_mode cannot be 'ask': a scheduled run has nobody to answer "
            "a harness's prompts. Use approve-reads, approve-all or deny-all."
        )
    if mode not in CRON_ACP_PERMISSION_MODES:
        raise ValueError(
            "cron acp.permission_mode must be one of: " + ", ".join(CRON_ACP_PERMISSION_MODES)
        )
    worktree = value.get("worktree", True)
    if worktree is not True:
        raise ValueError(
            "cron acp.worktree must be true: a scheduled job's harness starts in a managed "
            "git worktree or under an [acp] allowed_cwds directory"
        )
    return {"agents": sorted(agents), "permission_mode": mode, "worktree": True}


def cron_dev_grants(given: Mapping[str, Any], harnesses: list[str]) -> dict[str, Any]:
    """The three grants of a "dev job", for the ones *given* does not set itself.

    ``elevated: "bypass"``, ``delegation: true`` and a coding-harness grant for
    *harnesses* (the ones installed on this gateway) with ``approve-all``. A key
    already in *given* (``elevated``, ``delegation``, ``acp``) is left to the
    caller, so ``--dev --acp codex`` names the harnesses and ``--dev
    --no-delegation`` drops one. No harness installed and none named: no ``acp``
    key. The result goes through the same checks as grants given one by one.
    """
    grants: dict[str, Any] = {}
    if "elevated" not in given:
        grants["elevated"] = "bypass"
    if "delegation" not in given:
        grants["delegation"] = True
    if "acp" not in given and harnesses:
        grants["acp"] = {
            "agents": sorted(harnesses),
            "permission_mode": "approve-all",
            "worktree": True,
        }
    return grants


def cron_missing_grants(tool_policy: Any, job_kind: str | None) -> list[dict[str, str]]:
    """What an ``agent_turn`` job cannot do with the grants it has, and the flag for each.

    A job without a grant still runs and reports success: it just never gets the
    tool. Returned by ``cron add`` / ``update`` (CLI, RPC and the ``cron`` tool) so
    whoever scheduled "run the tests every night" is told the job has no shell.
    Empty for the other job kinds, which run no tools, and for a job with all three.
    """
    if job_kind != "agent_turn":
        return []
    missing: list[dict[str, str]] = []
    if cron_tool_policy_elevated(tool_policy) is None:
        missing.append(
            {
                "grant": "elevated",
                "lacks": "no shell and no file writes (exec_command, write_file, edit_file)",
                "fix": "--mode auto",
            }
        )
    if not cron_tool_policy_delegation(tool_policy):
        missing.append(
            {
                "grant": "delegation",
                "lacks": "cannot start subagents (sessions_spawn)",
                "fix": "--delegation",
            }
        )
    acp = cron_tool_policy_acp(tool_policy)
    if acp is None:
        missing.append(
            {
                "grant": "acp",
                "lacks": "cannot start coding harnesses (sessions_spawn runtime='acp')",
                "fix": "--acp <harness ids>",
            }
        )
    elif acp.get("permission_mode") != "approve-all":
        missing.append(
            {
                "grant": "acp",
                "lacks": (
                    f"its coding harnesses run under {acp.get('permission_mode')!r}: their "
                    "edits and commands are rejected"
                ),
                "fix": "--acp-mode approve-all",
            }
        )
    return missing


def cron_tool_policy_acp(tool_policy: Any) -> dict[str, Any] | None:
    """Read the coding-harness grant out of a persisted cron tool policy. Never raises.

    Lenient like :func:`cron_tool_policy_delegation`, and fails closed: a row
    the strict normalizer would refuse reads as no grant.
    """

    if not isinstance(tool_policy, Mapping):
        return None
    try:
        return normalize_cron_acp(tool_policy.get("acp"))
    except ValueError:
        return None


_CRON_ACP_MODE_RANK = {"deny-all": 0, "approve-reads": 1, "approve-all": 2}


def cron_acp_grants_more(new: Mapping[str, Any] | None, current: Mapping[str, Any] | None) -> bool:
    """Whether coding-harness grant *new* allows something *current* does not.

    Both are normalized grants (:func:`cron_tool_policy_acp`) or ``None``: a
    harness id *current* does not name, or a looser permission mode.
    """

    if new is None:
        return False
    if current is None:
        return True
    if not set(new.get("agents") or []) <= set(current.get("agents") or []):
        return True
    return _CRON_ACP_MODE_RANK.get(str(new.get("permission_mode")), 0) > _CRON_ACP_MODE_RANK.get(
        str(current.get("permission_mode")), 0
    )


#: The cron ``tool_policy`` key that records who created the job, and the one value it
#: takes: ``"owner_dm"`` for a job your own direct message created
#: (``agentos.tools.authority.OWNER_DM_REQUESTER``). It only ever narrows: a job that
#: carries it never runs above :func:`owner_dm_cron_elevation`, whatever else its
#: policy says.
CRON_REQUESTER_KEY = "requester"
CRON_OWNER_DM_REQUESTER = "owner_dm"


def cron_tool_policy_owner_dm(tool_policy: Any) -> bool:
    """Whether a persisted cron tool policy marks a job your own direct message created."""

    return (
        isinstance(tool_policy, Mapping)
        and tool_policy.get(CRON_REQUESTER_KEY) == CRON_OWNER_DM_REQUESTER
    )


def owner_dm_cron_elevation(owner_dm_mode: str | None, default_elevated: str | None) -> str | None:
    """The most a cron job created from your own direct message may be elevated.

    A job runs unattended: nobody is there to press Approve. So it may skip the prompt
    only where your direct message itself does: ``"bypass"`` when
    ``permissions.owner_dm_mode`` is ``"bypass"`` and the console's own default is
    ``"bypass"`` or above. Under ``"on"`` your direct message asks before each warned
    command, so its jobs are not elevated at all (``None``): they get no shell, and a
    warned command is refused rather than run. ``"full"`` is never offered.
    """

    if owner_dm_mode != "bypass" or default_elevated not in ("bypass", "full"):
        return None
    return "bypass"


def owner_dm_acp_modes(owner_dm_mode: str | None, default_elevated: str | None) -> frozenset[str]:
    """The harness permission modes a cron job from your own direct message may fix.

    The job's harness runs unattended on the host, so it gets no more than your
    direct message has with nobody there to approve: every mode where your direct
    message runs commands without asking (:func:`owner_dm_cron_elevation` is
    ``"bypass"``), the read-only ones (``approve-reads``, ``deny-all``) where it
    asks first (``"on"``), and none where it is off or runs sandboxed.
    """

    if owner_dm_cron_elevation(owner_dm_mode, default_elevated) == "bypass":
        return frozenset(CRON_ACP_PERMISSION_MODES)
    if owner_dm_mode in OWNER_DM_ELEVATED_MODES and default_elevated in ELEVATED_PERMISSION_MODES:
        return frozenset(CRON_ACP_PERMISSION_MODES) - {"approve-all"}
    return frozenset()


def configured_default_elevated(config: Any) -> str | None:
    """The elevation token of the owner's permission mode (``permissions.mode``).

    ``None`` only for an older config that asked for the sandbox posture
    (``default_mode = "off"`` and no ``mode``): those turns stay under the sandbox.
    """
    permissions = getattr(config, "permissions", None)
    if not getattr(permissions, "mode", None):
        legacy = str(getattr(permissions, "default_mode", None) or "").strip().lower()
        if legacy in ("off", "restricted"):
            return None
    return elevation_for_mode(configured_mode(permissions))


#: How far each elevation token goes, lowest first (Ask < Auto < Bypass).
_ELEVATION_RANK: dict[str, int] = {"on": 1, "bypass": 2, "full": 3}


def within_owner_mode(elevated: str | None, config: Any) -> bool:
    """Whether *elevated* asks for no more than the owner's configured mode.

    The rule for a connection that may lower a turn's permission mode but
    not raise it (a browser's passkey session, unsigned): it never runs above
    ``permissions.mode``; anything at or below it is its to choose. ``None``
    (no mode of its own) is the owner's mode itself.
    """
    if elevated is None:
        return True
    rank = _ELEVATION_RANK.get(elevated)
    if rank is None:
        return False
    return rank <= _ELEVATION_RANK.get(configured_default_elevated(config) or "", 0)


def configured_cron_default_elevated(config: Any) -> str | None:
    permissions = getattr(config, "permissions", None)
    if permissions is None:
        return "bypass"
    cron_default_mode = getattr(permissions, "cron_default_mode", "bypass")
    mode = normalize_permission_mode(cron_default_mode, default="bypass")
    return mode if mode in CRON_ELEVATED_MODES else None


def configured_owner_dm_mode(config: Any) -> str | None:
    """The elevation of a turn you start in your own direct message, or None when off.

    Unset (the default), it follows ``permissions.mode`` and never runs above Auto:
    Ask asks in the chat with buttons, Auto and Bypass both run as Auto. An explicit
    ``owner_dm_mode`` from an older config is honoured, ``"off"`` included. A missing
    config or ``permissions`` section reads as off: this widens a chat turn, so it
    fails closed.
    """
    permissions = getattr(config, "permissions", None)
    if permissions is None:
        return None
    raw = getattr(permissions, "owner_dm_mode", None)
    if raw is None:
        if not hasattr(permissions, "owner_dm_mode"):
            return None
        return "on" if configured_mode(permissions) is PermissionMode.ASK else "bypass"
    mode = str(raw).strip().lower()
    return mode if mode in OWNER_DM_ELEVATED_MODES else None
