"""Hold scheduled runs back while their subscription window is used up.

A cron job uses a Claude Code or Codex subscription when its agent's model
runs on the ``claude_cli`` / ``codex_cli`` provider, or when its harness grant
(``--acp``) names ``claude`` / ``codex``. When the latest fresh reading of that
harness's 5-hour or weekly window (``agentos.subscription_quota``) is at or
over ``[usage] quota_defer_pct``, the timer moves the run to the window's
reset (``SchedulerTimer.set_quota_gate``). A stale or missing reading never
holds a run back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agentos.subscription_quota import QuotaDeferral, quota_deferral

from .types import CronJob

_CLI_PROVIDER_HARNESS = {"claude_cli": "claude", "codex_cli": "codex"}
#: Grant names for the same harnesses: the ``agentos.acp.registry.ALIASES``
#: that name a quota harness, copied so the scheduler does not import
#: ``agentos.acp`` (a test keeps the two in step).
_HARNESS_ALIASES = {"claude-code": "claude", "claudecode": "claude"}


def job_harnesses(job: CronJob, config: Any) -> set[str]:
    """The subscription harnesses a run of *job* would use."""
    from agentos.agents.scope import resolve_agent_model
    from agentos.permissions import cron_tool_policy_acp

    from .payloads import payload_agent_id

    found: set[str] = set()
    grant = cron_tool_policy_acp(job.tool_policy)
    for agent in (grant or {}).get("agents") or ():
        name = str(agent).strip().lower()
        found.add(_HARNESS_ALIASES.get(name, name))
    model = resolve_agent_model(payload_agent_id(job.payload, "main"), config) or ""
    provider, sep, _rest = model.partition("/")
    if not sep:
        provider = str(getattr(getattr(config, "llm", None), "provider", "") or "")
    harness = _CLI_PROVIDER_HARNESS.get(provider)
    if harness is not None:
        found.add(harness)
    return found


def make_quota_gate(config_getter: Callable[[], Any]) -> Callable[[CronJob], Any]:
    """The timer's quota gate, reading ``[usage] quota_defer_pct`` at each call."""

    async def gate(job: CronJob) -> QuotaDeferral | None:
        config = config_getter()
        usage = getattr(config, "usage", None)
        threshold = float(getattr(usage, "quota_defer_pct", 0) or 0)
        if threshold <= 0:
            return None
        harnesses = job_harnesses(job, config)
        if not harnesses:
            return None
        return quota_deferral(harnesses, threshold_pct=threshold)

    return gate
