"""A scheduled job's coding-harness grant, while its run is live.

The gateway owner may let one cron job drive ACP coding harnesses
(``tool_policy["acp"]``, see :func:`agentos.permissions.normalize_cron_acp`).
A harness is refused in every other scheduled run, so the grant has to reach
the run's turn and the subagents under it, and nothing else.

It travels the way a root does (``authority.operator_root``): the scheduler
opens the grant when the run starts and gets a random token, which rides in
the cron turn's in-memory route metadata and in the ceiling of the subagents
it starts. The grant itself stays here, in memory. A token nobody issued
matches nothing, the task ledger never keeps one, and the scheduler closes
the grant when the run ends (finished, timed out or cancelled), so nothing
can start or drive a harness under it afterwards, and a restart leaves none.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from dataclasses import dataclass
from typing import Any

from agentos.tools.types import CallerKind, ToolContext

#: Route-metadata key of a cron turn that carries its run's grant token.
ACP_RUN_GRANT_KEY = "acp_run_grant"


@dataclass(frozen=True, slots=True)
class AcpRunGrant:
    """What one live run may do with coding harnesses."""

    #: Harness ids the job names, canonical (``acp.registry.normalize_agent_id``).
    agents: frozenset[str]
    #: The job's fixed mode: ``approve-reads``, ``approve-all`` or ``deny-all``.
    permission_mode: str
    job_id: str
    job_name: str = ""

    def allows(self, harness: str) -> bool:
        from agentos.acp.registry import normalize_agent_id

        return normalize_agent_id(harness) in self.agents


_GRANTS: dict[str, AcpRunGrant] = {}
#: grant_ref(token) -> token, for the ref a harness session row keeps.
_REFS: dict[str, str] = {}
_LOCK = threading.Lock()


def grant_ref(token: str) -> str:
    """The stored stand-in for a grant *token*: a hash, never usable as one."""
    return hashlib.sha256(token.encode()).hexdigest()


def open_run_grant(policy: dict[str, Any], *, job_id: str, job_name: str = "") -> str:
    """Open a run's grant from its job's normalized ``tool_policy["acp"]``; the token."""
    from agentos.acp.registry import normalize_agent_id

    grant = AcpRunGrant(
        agents=frozenset(normalize_agent_id(str(a)) for a in policy.get("agents") or []),
        permission_mode=str(policy.get("permission_mode") or ""),
        job_id=job_id,
        job_name=job_name,
    )
    token = secrets.token_hex(16)
    with _LOCK:
        _GRANTS[token] = grant
        _REFS[grant_ref(token)] = token
    return token


def close_run_grant(token: str | None) -> None:
    """End a run's grant: nothing starts or drives a harness under it any more."""
    if not token:
        return
    with _LOCK:
        _GRANTS.pop(token, None)
        _REFS.pop(grant_ref(token), None)


def live_grant(token: object) -> AcpRunGrant | None:
    """The grant *token* stands for while its run is live, else ``None``."""
    if not isinstance(token, str) or not token:
        return None
    with _LOCK:
        return _GRANTS.get(token)


def live_grant_by_ref(ref: object) -> AcpRunGrant | None:
    """:func:`live_grant` for the :func:`grant_ref` a harness session row keeps."""
    if not isinstance(ref, str) or not ref:
        return None
    with _LOCK:
        token = _REFS.get(ref)
        return _GRANTS.get(token) if token is not None else None


#: Route-metadata key of a cron turn that carries its elevated run's token.
JOB_RUN_KEY = "job_run"

#: token -> job id of a live run of a job you elevated.
_JOB_RUNS: dict[str, str] = {}


def open_job_run(job_id: str) -> str:
    """Mark a scheduled run live; the token its turn and its subagents carry.

    The token counts for a subagent only when the cron turn itself ran elevated
    (the route puts it on that turn's context then, and nowhere else), so a
    job you did not elevate passes nothing on.
    """
    token = secrets.token_hex(16)
    with _LOCK:
        _JOB_RUNS[token] = job_id
    return token


def close_job_run(token: str | None) -> None:
    """End a run: its subagents no longer run at the job's elevation."""
    if not token:
        return
    with _LOCK:
        _JOB_RUNS.pop(token, None)


def live_job_run(token: object) -> str | None:
    """The job id *token* stands for while its run is live, else ``None``."""
    if not isinstance(token, str) or not token:
        return None
    with _LOCK:
        return _JOB_RUNS.get(token)


def context_job_run(ctx: ToolContext | None) -> str | None:
    """The job id of the elevated scheduled run *ctx* belongs to, or ``None``.

    Only the cron turn of a live run of a job you elevated and the subagents
    under it have one. A turn someone queued on one of those sessions carries
    the sender's ceiling, so not this run's token.
    """
    if ctx is None or not ctx.scheduled_run or not ctx.job_run:
        return None
    if ctx.caller_kind not in (CallerKind.CRON, CallerKind.SUBAGENT):
        return None
    return live_job_run(ctx.job_run)


def unknown_harnesses(acp_config: Any, agents: Any) -> list[str]:
    """The harness ids in *agents* this gateway cannot launch: neither built in
    nor given a ``[acp.agents.<id>]`` entry."""
    from agentos.acp.registry import get_harness, normalize_agent_id

    configured = {
        normalize_agent_id(str(name)) for name in (getattr(acp_config, "agents", None) or {})
    }
    return [
        str(agent)
        for agent in agents or []
        if get_harness(str(agent)) is None and normalize_agent_id(str(agent)) not in configured
    ]


def installed_harnesses(gateway_config: Any) -> list[str]:
    """The harness ids this gateway can launch now, for a job's "dev" grant.

    Allowed by ``[acp].allowed_agents``, with nothing missing from ``PATH`` and
    a launcher that is there: the installed adapter, an ``[acp.agents.<id>]``
    command that resolves, or ``npx`` fetching the adapter of a harness whose
    own CLI is installed (Claude Code, Codex), unless
    ``[acp].install_missing_adapters = false``. A harness ``npx`` would
    download whole on first use is not counted. Empty with
    ``[acp].enabled = false``.
    """
    from agentos.acp.inventory import harness_rows
    from agentos.acp.registry import get_harness

    acp = getattr(gateway_config, "acp", None)
    if acp is not None and getattr(acp, "enabled", True) is False:
        return []
    try:
        rows = harness_rows(gateway_config)
    except Exception:  # noqa: BLE001 - an inventory fault grants nothing
        return []

    def launchable(row: dict[str, Any]) -> bool:
        if not row.get("allowed") or not row.get("ok") or row.get("missing_commands"):
            return False
        if row.get("adapter_installed"):
            return True
        definition = get_harness(str(row["agent_id"]))
        return (
            row.get("source") == "package-exec"
            and definition is not None
            and bool(definition.required_commands)
        )

    return sorted(str(row["agent_id"]) for row in rows if launchable(row))


def _live_mode_by_ref(ref: str) -> str | None:
    grant = live_grant_by_ref(ref)
    return grant.permission_mode if grant is not None else None


def _install_resolver() -> None:
    from agentos.acp.policy import set_job_mode_resolver, set_owner_root_resolver
    from agentos.tools.authority import live_root_ref

    set_job_mode_resolver(_live_mode_by_ref)
    # The other claim a harness row keeps by reference: its sender's root.
    set_owner_root_resolver(live_root_ref)


_install_resolver()


def context_grant(ctx: ToolContext | None) -> AcpRunGrant | None:
    """The harness grant *ctx* runs under, or ``None``.

    Only the cron turn of a live granted run and the subagents under it
    (``ToolContext.scheduled_run``) have one. A turn someone queued on one of
    those sessions carries the sender's ceiling, so not this run's token.
    """
    if ctx is None or not ctx.scheduled_run or not ctx.acp_run_grant:
        return None
    if ctx.caller_kind not in (CallerKind.CRON, CallerKind.SUBAGENT):
        return None
    return live_grant(ctx.acp_run_grant)


def context_grant_ref(ctx: ToolContext | None) -> str | None:
    """:func:`grant_ref` of the live grant *ctx* runs under, or ``None``."""
    if context_grant(ctx) is None or ctx is None or not ctx.acp_run_grant:
        return None
    return grant_ref(ctx.acp_run_grant)


__all__ = [
    "ACP_RUN_GRANT_KEY",
    "JOB_RUN_KEY",
    "AcpRunGrant",
    "close_job_run",
    "close_run_grant",
    "context_grant",
    "context_grant_ref",
    "context_job_run",
    "grant_ref",
    "installed_harnesses",
    "live_grant",
    "live_grant_by_ref",
    "live_job_run",
    "open_job_run",
    "open_run_grant",
    "unknown_harnesses",
]
