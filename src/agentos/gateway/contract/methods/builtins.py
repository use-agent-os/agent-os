"""Contract of the built-in methods ``agentos.gateway.rpc.registry`` registers."""

from __future__ import annotations

from typing import Any

from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel


class HealthResult(WireModel):
    status: str
    uptime_ms: int


class StatusResult(WireModel):
    status: str
    version: str
    uptime_ms: int
    #: Configured provider id (``openrouter``); ``None`` before one is wired.
    provider: str | None
    active_sessions: int


class ConfigGetParams(WireModel):
    #: Dotted path into the public config (``llm.provider``); the whole
    #: config when absent.
    path: str | None = None


class SessionsGetParams(WireModel):
    key: str


class SessionsGetResult(WireModel):
    session_key: str
    session_id: str
    status: str
    agent_id: str | None
    created_at: int
    updated_at: int


class GatewayIdentityResult(WireModel):
    machine_name: str
    version: str
    conn_id: str


class LastHeartbeatResult(WireModel):
    """The last heartbeat run's status, or only ``ts`` before any ran."""

    ts: int
    status: str | None = None
    reason: str | None = None
    session_key: str | None = None


SPECS: dict[str, MethodSpec] = {
    "health": MethodSpec(params=NoParams, result=HealthResult),
    "status": MethodSpec(params=NoParams, result=StatusResult),
    # The public config, or the value at ``path`` (any JSON value, or null).
    "config.get": MethodSpec(params=ConfigGetParams, result=Any),
    "sessions.get": MethodSpec(params=SessionsGetParams, result=SessionsGetResult),
    "gateway.identity.get": MethodSpec(params=NoParams, result=GatewayIdentityResult),
    "last-heartbeat": MethodSpec(params=NoParams, result=LastHeartbeatResult),
}

PENDING: frozenset[str] = frozenset()
