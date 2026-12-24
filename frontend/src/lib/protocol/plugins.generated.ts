// Generated from src/agentos/gateway/contract/methods/plugins.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

/** Params of a method that reads none (any object is accepted). */
export type NoParams = Record<string, unknown>

export type PluginsResult = {
  plugins: Plugin[]
}

export type Plugin = {
  name: string
  status: 'discovered' | 'duplicate' | 'invalid' | 'missing'
  enabled?: boolean
  loaded?: boolean
  tools?: string[]
  error?: string | null
}

/** The methods `contract/methods/plugins.py` specifies. */
export type PluginsMethods = {
  'plugins.list': { params: NoParams; result: PluginsResult }
}
