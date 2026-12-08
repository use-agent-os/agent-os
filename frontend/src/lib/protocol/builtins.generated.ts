// Generated from src/agentos/gateway/contract/methods/builtins.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type ConfigGetParams = {
  path?: string | null
}

/** Params of a method that reads none (any object is accepted). */
export type NoParams = Record<string, unknown>

export type GatewayIdentityResult = {
  machine_name: string
  version: string
  conn_id: string
}

export type HealthResult = {
  status: string
  uptime_ms: number
}

/** The last heartbeat run's status, or only ``ts`` before any ran. */
export type LastHeartbeatResult = {
  ts: number
  status?: string | null
  reason?: string | null
  session_key?: string | null
}

export type SessionsGetParams = {
  key: string
}

export type SessionsGetResult = {
  session_key: string
  session_id: string
  status: string
  agent_id: string | null
  created_at: number
  updated_at: number
}

export type StatusResult = {
  status: string
  version: string
  uptime_ms: number
  provider: string | null
  active_sessions: number
}

/** The methods `contract/methods/builtins.py` specifies. */
export type BuiltinsMethods = {
  'config.get': { params: ConfigGetParams; result: unknown }
  'gateway.identity.get': { params: NoParams; result: GatewayIdentityResult }
  health: { params: NoParams; result: HealthResult }
  'last-heartbeat': { params: NoParams; result: LastHeartbeatResult }
  'sessions.get': { params: SessionsGetParams; result: SessionsGetResult }
  status: { params: NoParams; result: StatusResult }
}
