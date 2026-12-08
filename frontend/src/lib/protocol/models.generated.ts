// Generated from src/agentos/gateway/contract/methods/models.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type ModelsListParams = {
  provider?: string | null
  capabilities?: string[] | null
}

export type ModelInfo = {
  id: string
  name: string
  provider: string
  contextWindow: number
  capabilities: string[]
  pricing: ModelPricing
}

export type ModelPricing = {
  inputPer1k: number
  outputPer1k: number
}

/** The methods `contract/methods/models.py` specifies. */
export type ModelsMethods = {
  'models.list': { params: ModelsListParams; result: ModelInfo[] }
}
