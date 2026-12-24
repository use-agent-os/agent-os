// Generated from src/agentos/gateway/contract/methods/devices.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type DeviceSessionParams = {
  rotate?: boolean
}

export type DeviceSessionResult = {
  session: string
  expiresAt: number
  header: string
}

export type DeviceSessionRevokeParams = {
  deviceId?: string | null
}

export type DeviceSessionRevokeResult = {
  deviceId: string
  ended: number
}

/** The methods `contract/methods/devices.py` specifies. */
export type DevicesMethods = {
  'devices.session.create': { params: DeviceSessionParams; result: DeviceSessionResult }
  'devices.session.revoke': { params: DeviceSessionRevokeParams; result: DeviceSessionRevokeResult }
}
