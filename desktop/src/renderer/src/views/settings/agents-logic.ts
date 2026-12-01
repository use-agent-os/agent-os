import {
  agentDisplay,
  isBuiltinAgent,
  parseToolsInput,
  type AgentForm,
  type RawAgent,
} from '@/views/agents/logic'
import { TRADING_AGENT_ID } from '~/views/trading/desk/agent'

/**
 * Pure helpers for Settings › Agents. The derivations the web console's
 * Agents screen uses (card display, form seed and diff, validation) come from
 * `@/views/agents/logic`; this holds what only the desktop's page needs.
 */

/**
 * Who owns an agent's definition: the gateway (`main`), the app (the Trading
 * desk's own agent, which the desk rewrites from its spec) or the user.
 */
export type AgentOwner = 'builtin' | 'desk' | 'custom'

export function agentOwner(agent: RawAgent): AgentOwner {
  if (isBuiltinAgent(agent)) return 'builtin'
  return agent.id === TRADING_AGENT_ID ? 'desk' : 'custom'
}

/** The list is short until it is not: the search field shows from this many. */
export const SEARCH_FROM = 6

/** Agents whose id, name or description holds every word of the query. */
export function filterAgents(agents: readonly RawAgent[], query: string): RawAgent[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (words.length === 0) return [...agents]
  return agents.filter((agent) => {
    const text = [agent.id, agent.name, agent.description].filter(Boolean).join(' ').toLowerCase()
    return words.every((word) => text.includes(word))
  })
}

export interface AgentCounts {
  total: number
  custom: number
  disabled: number
}

export function agentCounts(agents: readonly RawAgent[]): AgentCounts {
  return {
    total: agents.length,
    custom: agents.filter((a) => !isBuiltinAgent(a)).length,
    disabled: agents.filter((a) => a.enabled === false).length,
  }
}

export const EMPTY_FORM: AgentForm = {
  id: '',
  name: '',
  description: '',
  tools: [],
  workspace: '',
  agentDir: '',
  enabled: true,
}

/** Customize: a new agent seeded from a built-in one, under a free id. */
export function copySeed(agent: RawAgent, taken: readonly RawAgent[]): AgentForm {
  const d = agentDisplay(agent)
  const ids = new Set(taken.map((a) => a.id))
  const base = `${agent.id || 'main'}-copy`
  let id = base
  for (let n = 2; ids.has(id); n++) id = `${base}-${n}`
  return { ...EMPTY_FORM, id, name: `${d.name} (copy)`, description: d.description }
}

/** The form as it would be saved: the tools field is free text until then. */
export function withTools(form: AgentForm, toolsText: string): AgentForm {
  return { ...form, tools: parseToolsInput(toolsText) }
}

/**
 * The `agents.create` payload. The id always; every other field only when it
 * says something, so the gateway's own defaults (name = id, the default
 * workspace, enabled) stand for what was left alone.
 */
export function buildCreatePayload(form: AgentForm): Record<string, unknown> {
  const payload: Record<string, unknown> = { id: form.id.trim() }
  const name = form.name.trim()
  const description = form.description.trim()
  const workspace = form.workspace.trim()
  const agentDir = form.agentDir.trim()
  if (name) payload.name = name
  if (description) payload.description = description
  if (form.tools.length > 0) payload.tools = form.tools
  if (workspace) payload.workspace = workspace
  if (agentDir) payload.agentDir = agentDir
  if (!form.enabled) payload.enabled = false
  return payload
}

/** A new id that is already taken, answered before the gateway is asked. */
export function idTaken(id: string, agents: readonly RawAgent[]): boolean {
  const wanted = id.trim().toLowerCase()
  return wanted !== '' && agents.some((a) => (a.id ?? '').toLowerCase() === wanted)
}

/** `rpc_agents._refuse_agent_caller`: the write came from a window that is not the owner's. */
export const OWNER_REQUIRED = 'agent.operator_required'

export function errorCode(error: unknown): string | undefined {
  const code = (error as { code?: unknown } | null)?.code
  return typeof code === 'string' ? code : undefined
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}
