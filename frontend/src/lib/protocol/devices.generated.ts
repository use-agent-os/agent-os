// Generated from src/agentos/gateway/contract/methods/devices.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type PairApproveParams = {
  requestId: string
  password?: string | null
}

export type PairCode = {
  code: string
  expiresInMs: number
}

/** Params of a method that reads none (any object is accepted). */
export type NoParams = Record<string, unknown>

export type PendingDevices = {
  requests: PendingDevice[]
}

export type PendingDevice = {
  requestId: string
  deviceId: string
  label: string
  expiresInMs: number
}

export type RequestId = {
  requestId: string
}

export type PairRejected = {
  rejected: string
}

export type PairRequestParams = {
  pubkey: string
  label?: string
}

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

export type DeviceTarget = {
  deviceId: string
}

export type TokenRevoked = {
  deviceId: string
  epoch: number
}

export type TokenRotated = {
  deviceId: string
  epoch: number
  device_token: string
}

/** The methods `contract/methods/devices.py` specifies. */
export type DevicesMethods = {
  'devices.pair.approve': { params: PairApproveParams; result: PairCode }
  'devices.pair.list': { params: NoParams; result: PendingDevices }
  'devices.pair.reject': { params: RequestId; result: PairRejected }
  'devices.pair.request': { params: PairRequestParams; result: PendingDevice }
  'devices.session.create': { params: DeviceSessionParams; result: DeviceSessionResult }
  'devices.session.revoke': { params: DeviceSessionRevokeParams; result: DeviceSessionRevokeResult }
  'devices.token.revoke': { params: DeviceTarget; result: TokenRevoked }
  'devices.token.rotate': { params: DeviceTarget; result: TokenRotated }
}
