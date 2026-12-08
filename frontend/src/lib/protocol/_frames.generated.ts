// Generated from agentos.gateway.protocol: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

/** The protocol version this gateway speaks, and the oldest it accepts. */
export const PROTOCOL_VERSION = 3
export const MIN_PROTOCOL_VERSION = 3

/** `ErrorShape.code`. */
export type ErrorCode =
  | 'INVALID_REQUEST'
  | 'UNAUTHORIZED'
  | 'FORBIDDEN'
  | 'NOT_FOUND'
  | 'METHOD_NOT_FOUND'
  | 'UNAVAILABLE'
  | 'RATE_LIMITED'
  | 'INTERNAL_ERROR'
  | 'NOT_LINKED'
  | 'NOT_PAIRED'
  | 'AGENT_TIMEOUT'
  | 'APPROVAL_NOT_FOUND'

/** `ErrorShape.details.code`, when the gateway says more than `code`. */
export type ErrorDetailCode =
  | 'PROTOCOL_MISMATCH'
  | 'AUTH_RATE_LIMITED'
  | 'DEVICE_REQUIRED'
  | 'REQUEST_START_TIMEOUT'
  | 'QUEUE_FULL'
  | 'GATEWAY_RESTARTING'
  | 'SLOW_CONSUMER'
  | 'REQUEST_CONFLICT'
  | 'ABORT_INCOMPLETE'
  | 'STARTUP_SIDECARS'
  | 'INVALID_FRAME'
  | 'INVALID_CONNECT_PARAMS'
  | 'PAYLOAD_TOO_LARGE'
  | 'METHOD_NOT_ALLOWED_OVER_HTTP'
  | 'POLICY_DENIED'
  | 'APPROVAL_REQUIRED'
  | 'TOOL_TIMEOUT'
  | 'FANOUT_LIMIT'
  | 'INTEGRITY_ERROR'
  | 'UNSUPPORTED_MEDIA_TYPE'
  | 'CONTRACT_VIOLATION'

/** RPC request frame sent by client. */
export type ReqFrame = {
  type?: 'req'
  id: string
  method: string
  params?: unknown
}

/** RPC response frame sent by server. */
export type ResFrame = {
  type?: 'res'
  id: string
  ok: boolean
  payload?: unknown
  error?: ErrorShape | null
}

export type ErrorShape = {
  code: string
  message: string
  details?: unknown
  retryable?: boolean | null
  retry_after_ms?: number | null
}

/** Server-pushed event frame. */
export type EventFrame = {
  type?: 'event'
  event: string
  payload?: unknown
  meta?: Record<string, unknown> | null
  seq?: number | null
  state_version?: StateVersion | null
}

export type StateVersion = {
  presence?: number
  health?: number
}

export type PingFrame = {
  type?: 'ping'
}

export type PongFrame = {
  type?: 'pong'
}

/** ``params`` of the ``connect`` request (camelCase on the wire). */
export type ConnectParams = {
  minProtocol?: number
  min_protocol?: number
  maxProtocol?: number
  max_protocol?: number
  client?: ClientInfo | null
  caps?: string[] | null
  commands?: string[] | null
  permissions?: Record<string, boolean> | null
  pathEnv?: string | null
  path_env?: string | null
  clientKind?: string
  client_kind?: string
  auth?: Record<string, unknown> | null
  locale?: string | null
  userAgent?: string | null
  user_agent?: string | null
}

/**
 * Who is connecting. Informational: admission never depends on it.
 *
 * Every field is optional so an older client keeps connecting, and ``name``
 * is accepted for ``id`` (the web console sent ``{name: "agentos-web"}``
 * before the block was specified). Types are strict: a non-string value is
 * a malformed handshake.
 */
export type ClientInfo = {
  id?: string | null
  name?: string | null
  displayName?: string | null
  display_name?: string | null
  version?: string | null
  platform?: string | null
  deviceFamily?: string | null
  device_family?: string | null
  modelIdentifier?: string | null
  model_identifier?: string | null
  mode?: string | null
  instanceId?: string | null
  instance_id?: string | null
}

export type HelloOk = {
  type?: 'hello-ok'
  protocol: number
  server: ServerInfo
  features: FeaturesInfo
  snapshot: SnapshotInfo
  policy: PolicyInfo
  auth?: Record<string, unknown> | null
}

export type FeaturesInfo = {
  methods: string[]
  events: string[]
  capabilities?: string[]
}

export type PolicyInfo = {
  max_payload?: number
  max_buffered_bytes?: number
  tick_interval_ms?: number
  agent_stream_heartbeat_interval_ms?: number
  agent_stream_idle_timeout_ms?: number
  webui_stream_idle_grace_ms?: number
  client_ws_keepalive_timeout_ms?: number
}

export type ServerInfo = {
  version: string
  conn_id: string
}

export type SnapshotInfo = {
  presence?: unknown[]
  health?: unknown
  state_version?: StateVersion
  uptime_ms?: number
  config_path?: string | null
  state_dir?: string | null
  auth_mode?: string | null
}
