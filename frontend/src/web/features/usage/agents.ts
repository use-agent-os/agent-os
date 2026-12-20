import { usageAgentId, rowVal, type UsageRow } from '@/views/usage/logic'
import type { DailyAgent } from './daily'

// The Usage page's "By agent" panel: spend and tokens summed per agent. For a
// dated range they come from `usage.daily` (`agents[]`, the gateway's per-call
// records inside the range); for All time, or a gateway that does not split
// by agent, from the sessions in range (each a lifetime total), grouped by
// the agent their key names, the way the gateway records it.

/** The id `usage.daily` gives usage recorded with no agent id. */
export const UNATTRIBUTED_AGENT = ''

export interface AgentUsage {
  agentId: string
  inputTokens: number
  outputTokens: number
  totalTokens: number
  costUsd: number
  sessions: number
  /** Percent of the grid's total spend. */
  sharePct: number
}

export interface AgentGrid {
  totalCost: number
  agents: AgentUsage[]
}

export type AgentSortColumn = 'agent' | 'tokens' | 'sessions' | 'cost'

function withShares(rows: Omit<AgentUsage, 'sharePct'>[]): AgentGrid {
  const totalCost = rows.reduce((sum, r) => sum + r.costUsd, 0)
  return {
    totalCost,
    agents: sortAgents(
      rows.map((r) => ({ ...r, sharePct: totalCost > 0 ? (r.costUsd / totalCost) * 100 : 0 })),
      'cost',
      false,
    ),
  }
}

/** The by-agent grid from the range's per-agent sums (`usage.daily` `agents[]`). */
export function dailyAgentGrid(agents: readonly DailyAgent[]): AgentGrid {
  return withShares(
    agents.map((a) => ({
      agentId: a.agentId ?? UNATTRIBUTED_AGENT,
      inputTokens: a.inputTokens,
      outputTokens: a.outputTokens,
      totalTokens: a.inputTokens + a.outputTokens,
      costUsd: a.costUsd,
      sessions: a.sessions,
    })),
  )
}

function num(row: UsageRow, ...keys: string[]): number {
  const n = Number(rowVal(row as Record<string, unknown>, ...keys) ?? 0)
  return Number.isFinite(n) ? n : 0
}

/** The by-agent grid from session rows (`usage.status`), grouped by the agent of each key. */
export function sessionAgentGrid(rows: readonly UsageRow[]): AgentGrid {
  const byAgent = new Map<string, Omit<AgentUsage, 'sharePct'>>()
  for (const row of rows) {
    const key = rowVal(row as Record<string, unknown>, 'session', 'sessionKey', 'key')
    const agentId = key ? usageAgentId(key) : UNATTRIBUTED_AGENT
    const entry = byAgent.get(agentId) ?? {
      agentId,
      inputTokens: 0,
      outputTokens: 0,
      totalTokens: 0,
      costUsd: 0,
      sessions: 0,
    }
    const input = num(row, 'input_tokens', 'inputTokens')
    const output = num(row, 'output_tokens', 'outputTokens')
    entry.inputTokens += input
    entry.outputTokens += output
    entry.totalTokens += input + output
    entry.costUsd += num(row, 'cost_usd', 'costUsd')
    entry.sessions += 1
    byAgent.set(agentId, entry)
  }
  return withShares([...byAgent.values()])
}

/**
 * Rows ordered by a column. Ties fall back to spend, then tokens, then the
 * agent id, so the order never flickers between refreshes; the unattributed
 * row sorts last by name.
 */
export function sortAgents(
  rows: readonly AgentUsage[],
  column: AgentSortColumn,
  ascending: boolean,
): AgentUsage[] {
  const byName = (a: AgentUsage, b: AgentUsage) => {
    if (a.agentId === b.agentId) return 0
    if (a.agentId === UNATTRIBUTED_AGENT) return 1
    if (b.agentId === UNATTRIBUTED_AGENT) return -1
    return a.agentId.localeCompare(b.agentId)
  }
  const primary = (a: AgentUsage, b: AgentUsage): number => {
    switch (column) {
      case 'agent':
        return byName(a, b)
      case 'tokens':
        return a.totalTokens - b.totalTokens
      case 'sessions':
        return a.sessions - b.sessions
      default:
        return a.costUsd - b.costUsd
    }
  }
  return [...rows].sort((a, b) => {
    const order = primary(a, b)
    if (order !== 0) return ascending ? order : -order
    return b.costUsd - a.costUsd || b.totalTokens - a.totalTokens || byName(a, b)
  })
}

/** Where an agent's row links: the Sessions page filtered to it; none for unattributed usage. */
export function agentSessionsPath(agentId: string): string | null {
  if (agentId === UNATTRIBUTED_AGENT) return null
  return `/sessions?agent=${encodeURIComponent(agentId)}`
}
