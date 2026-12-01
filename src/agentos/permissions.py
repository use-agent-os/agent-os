"""Shared permission posture helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

ELEVATED_PERMISSION_MODES = frozenset({"on", "bypass", "full"})
PERMISSION_MODES = frozenset({"off", *ELEVATED_PERMISSION_MODES})

# A cron turn has no human behind it, so only the two approval-free modes make
# sense. "on" is excluded deliberately rather than by omission: it skips the
# sandbox but has no branch in the exec approval path, so the first warned
# command would raise UnsupportedSurfaceError and kill the run.
CRON_ELEVATED_MODES = frozenset({"bypass", "full"})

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

    Returns the stored mode, or None when the job is not elevated. ``True`` is
    the ergonomic spelling every surface offers and means "bypass"; "full" has
    to be asked for by name because it also disables the sensitive-path block.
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
    if mode == "on":
        raise ValueError(
            "cron elevation cannot use 'on': it requires a human approver and "
            "every cron run is unattended. Use 'bypass'."
        )
    if mode in CRON_ELEVATED_MODES:
        return mode
    allowed = ", ".join(sorted(CRON_ELEVATED_MODES))
    raise ValueError(f"cron elevation must be one of: {allowed} (or off)")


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

    if owner_dm_mode != "bypass" or default_elevated not in CRON_ELEVATED_MODES:
        return None
    return "bypass"


def configured_default_elevated(config: Any) -> str | None:
    permissions = getattr(config, "permissions", None)
    mode = normalize_permission_mode(
        getattr(permissions, "default_mode", None),
        default="off",
    )
    return mode if mode in ELEVATED_PERMISSION_MODES else None


def configured_cron_default_elevated(config: Any) -> str | None:
    permissions = getattr(config, "permissions", None)
    if permissions is None:
        return "bypass"
    cron_default_mode = getattr(permissions, "cron_default_mode", "bypass")
    mode = normalize_permission_mode(cron_default_mode, default="bypass")
    return mode if mode in CRON_ELEVATED_MODES else None


def configured_owner_dm_mode(config: Any) -> str | None:
    """The elevation of a turn you start in your own direct message, or None when off.

    Only a config that actually carries ``permissions.owner_dm_mode`` turns it on (the
    real ``GatewayConfig`` always does, defaulting to ``"on"``). A missing config, a
    missing ``permissions`` section or field, or an unknown value reads as off: this
    widens a chat turn, so it fails closed.
    """
    permissions = getattr(config, "permissions", None)
    mode = str(getattr(permissions, "owner_dm_mode", None) or "").strip().lower()
    return mode if mode in OWNER_DM_ELEVATED_MODES else None
