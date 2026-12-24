// Generated from src/agentos/gateway/contract/methods/nodes.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type NodeId = {
  id: string
}

export type OnlineNode = {
  id: string
  connectedAt: number
  caps: string[]
  commands: string[]
  permissions: Record<string, boolean>
  deviceId: string | null
  approval: NodeApproval
}

/** What the operator approved for a node's device. A record: it grants nothing. */
export type NodeApproval = {
  state: 'none' | 'pending' | 'approved' | 'rejected' | 'locked'
  commands: string[]
  caps: string[]
  permissions: Record<string, boolean>
  scope: 'pairing' | 'write' | 'admin' | null
  decidedAt: number | null
}

/** Params of a method that reads none (any object is accepted). */
export type NoParams = Record<string, unknown>

export type NodeList = {
  nodes: OnlineNode[]
}

export type NodeApproveParams = {
  id: string
  dangerous?: string[] | null
}

export type RecordedApprovals = {
  approvals: RecordedApproval[]
}

export type RecordedApproval = {
  deviceId: string
  state: 'approved' | 'rejected'
  commands: string[]
  caps: string[]
  permissions: Record<string, boolean>
  scope: 'pairing' | 'write' | 'admin' | null
  decidedAt: number
}

export type NodeDeviceId = {
  deviceId: string
}

export type NodeApprovalRemoved = {
  removed: boolean
}

/** The methods `contract/methods/nodes.py` specifies. */
export type NodesMethods = {
  'node.describe': { params: NodeId; result: OnlineNode }
  'node.list': { params: NoParams; result: NodeList }
  'node.pair.approve': { params: NodeApproveParams; result: OnlineNode }
  'node.pair.list': { params: NoParams; result: RecordedApprovals }
  'node.pair.reject': { params: NodeId; result: OnlineNode }
  'node.pair.remove': { params: NodeDeviceId; result: NodeApprovalRemoved }
}
