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
}

/** Params of a method that reads none (any object is accepted). */
export type NoParams = Record<string, unknown>

export type NodeList = {
  nodes: OnlineNode[]
}

/** The methods `contract/methods/nodes.py` specifies. */
export type NodesMethods = {
  'node.describe': { params: NodeId; result: OnlineNode }
  'node.list': { params: NoParams; result: NodeList }
}
