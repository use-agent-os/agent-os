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

/** The methods `contract/methods/devices.py` specifies. */
export type DevicesMethods = {
  'devices.session.create': { params: DeviceSessionParams; result: DeviceSessionResult }
}
