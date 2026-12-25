import { isBuiltinAgent, type RawAgent } from '@/views/agents/logic'
import { TRADING_AGENT_ID } from '~/views/trading/desk/agent'

export { buildCreatePayload, copySeed, EMPTY_FORM, idTaken, withTools } from '@/views/agents/logic'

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

/** `rpc_agents._refuse_agent_caller`: the write came from a window that is not the owner's. */
export const OWNER_REQUIRED = 'agent.operator_required'

export function errorCode(error: unknown): string | undefined {
  const code = (error as { code?: unknown } | null)?.code
  return typeof code === 'string' ? code : undefined
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}
