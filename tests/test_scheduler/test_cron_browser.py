"""A cron job can use the browser tool, when its operator says so.

A scheduled run has a read-only tool allowlist, so ``browser`` is filtered out
(``tool_filtered ... reason=not_allowed``) however it is configured. An operator
opts a job in with ``tool_policy["browser"] = True`` (``--browser``).
"""

from __future__ import annotations

from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import (
    RouteEnvelope,
    build_cron_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.rpc_cron import (
    _job_grants,
    _normalize_tool_policy,
    _policy_grants_more,
    _tool_policy_from_params,
    _tool_policy_to_wire,
    _update_grants,
    _updated_tool_policy,
)
from agentos.permissions import cron_tool_policy_browser, normalize_cron_browser
from agentos.scheduler.ops import _normalized_tool_policy
from agentos.scheduler.payloads import make_agent_turn_payload
from agentos.scheduler.types import CronJob, DeliveryConfig, SessionTarget
from agentos.tools.policy import apply_tool_policy_from_config
from agentos.tools.policy_runtime import ToolSurfaceCapabilities, resolve_runtime_tool_surface
from agentos.tools.registry import get_default_registry
from agentos.tools.types import CRON_AGENT_ALLOW, CRON_BROWSER_EXTRA_ALLOW, ToolContext


def _job(tool_policy: dict[str, Any] | None = None) -> CronJob:
    return CronJob(
        id="brief",
        name="Daily brief",
        handler_key="agent_run",
        payload=make_agent_turn_payload("write the brief", "coordinator"),
        session_target=SessionTarget.ISOLATED,
        tool_policy=tool_policy or {},
        delivery=DeliveryConfig(best_effort=True),
    )


def _resolve(envelope: RouteEnvelope) -> ToolContext:
    ctx = tool_context_from_envelope(envelope)
    ctx = apply_tool_policy_from_config(
        ctx,
        available_tools=get_default_registry().list_names(),
        config=GatewayConfig(),
    )
    return resolve_runtime_tool_surface(
        ctx,
        capabilities=ToolSurfaceCapabilities(
            session_manager=True, task_runtime=True, scheduler=True, gateway_config=True
        ),
    )


def _cron_ctx(tool_policy: dict[str, Any] | None = None) -> ToolContext:
    envelope = build_cron_route_envelope(
        _job(tool_policy), session_key="cron:brief:run:1", agent_id="coordinator"
    )
    return _resolve(envelope)


def _offered(ctx: ToolContext, name: str) -> bool:
    return name not in ctx.denied_tools and (ctx.allowed_tools is None or name in ctx.allowed_tools)


def test_the_read_only_baseline_has_no_browser() -> None:
    assert "browser" not in CRON_AGENT_ALLOW
    assert CRON_BROWSER_EXTRA_ALLOW == {"browser"}


def test_a_cron_turn_has_no_browser_by_default() -> None:
    for policy in (None, {"elevated": "bypass"}, {"browser": False}, {"delegation": True}):
        assert not _offered(_cron_ctx(policy), "browser"), policy


def test_the_opt_in_offers_the_browser() -> None:
    assert _offered(_cron_ctx({"browser": True}), "browser")
    assert _offered(_cron_ctx({"browser": True, "elevated": "bypass"}), "browser")


def test_the_opt_in_offers_nothing_else() -> None:
    plain, opted = _cron_ctx(None), _cron_ctx({"browser": True})
    assert set(opted.allowed_tools or ()) - set(plain.allowed_tools or ()) == {"browser"}


def test_the_value_must_be_a_real_boolean() -> None:
    assert normalize_cron_browser(None) is None
    assert normalize_cron_browser(True) is True
    assert normalize_cron_browser(False) is False
    for bad in ("true", 1, "yes"):
        with pytest.raises(ValueError):
            normalize_cron_browser(bad)
    for stored in ("true", 1, None):
        assert cron_tool_policy_browser({"browser": stored}) is False
    assert cron_tool_policy_browser({"browser": True}) is True
    assert cron_tool_policy_browser(None) is False


def test_wire_round_trip_keeps_the_flag_and_off_stays_absent() -> None:
    assert _tool_policy_from_params({"browser": True}) == {"browser": True}
    assert _tool_policy_from_params({"browser": False}) == {}
    assert _tool_policy_to_wire({"browser": True})["browser"] is True
    assert "browser" not in _tool_policy_to_wire({})
    assert _normalize_tool_policy({"browser": True}, strict=True) == {"browser": True}


def test_only_an_agent_turn_job_may_carry_it() -> None:
    assert _normalized_tool_policy({"browser": True}, handler_key="agent_run") == {"browser": True}
    assert _normalized_tool_policy({"browser": False}, handler_key="agent_run") == {}
    with pytest.raises(ValueError, match="agent_turn"):
        _normalized_tool_policy({"browser": True}, handler_key="system_event")


def test_update_merges_without_dropping_the_rest_of_the_policy() -> None:
    current = {"deny": ["web_fetch"]}
    assert _updated_tool_policy(current, {"browser": True}) == {
        "deny": ["web_fetch"],
        "browser": True,
    }
    assert _updated_tool_policy({"browser": True, "deny": ["x"]}, {"browser": False}) == {
        "deny": ["x"]
    }
    assert _updated_tool_policy(current, {}) is None


def test_it_is_an_operator_only_grant() -> None:
    assert "browser" in _job_grants({"browser": True}, None)
    assert "browser" not in _job_grants({}, None)
    assert "browser" in _update_grants({"browser": True})
    assert "browser" in _update_grants({"toolPolicy": {"browser": True}})
    assert "browser" not in _update_grants({"browser": False})
    assert _policy_grants_more({"browser": True}, {}, GatewayConfig())
    assert not _policy_grants_more({}, {"browser": True}, GatewayConfig())
