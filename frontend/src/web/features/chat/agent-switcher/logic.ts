import { getLocale } from '@/i18n'
import {
  sessionAgent,
  sessionParent,
  sessionUpdatedMs,
  type SessionRow,
} from '@/web/shell/session-list'
import type { AgentOption } from '@/web/shell/session-data'

// Pure rules of the agent switcher: which session "switching to B" opens, how
// the list is grouped and what the search matches. Rendering is in AgentSwitcher.tsx.

/** Recent shows only when there are this many agents to tell apart. */
export const RECENT_MIN_AGENTS = 5
export const RECENT_MAX = 3

/** A session a user opened themselves: not spawned by another session. */
function isTopLevel(row: SessionRow): boolean {
  return !sessionParent(row) && !(row.spawned_by ?? row.spawnedBy)
}

/**
 * The session "switch to B" opens: B's newest top-level open session, any
 * channel. Only the rows the console loaded are seen, so an older one is
 * missed and the caller starts a new chat instead.
 */
export function newestSessionFor(
  rows: readonly SessionRow[],
  agentId: string,
): SessionRow | undefined {
  let best: SessionRow | undefined
  for (const row of rows) {
    if (sessionAgent(row) !== agentId || !isTopLevel(row)) continue
    if ((row.lifecycle ?? 'open') !== 'open') continue
    if (!best || sessionUpdatedMs(row) > sessionUpdatedMs(best)) best = row
  }
  return best
}

/** When the agent was last used (epoch ms) by any top-level session, else null. */
export function agentLastActive(rows: readonly SessionRow[], agentId: string): number | null {
  let latest: number | null = null
  for (const row of rows) {
    if (sessionAgent(row) !== agentId || !isTopLevel(row)) continue
    const at = sessionUpdatedMs(row)
    if (at > 0 && (latest === null || at > latest)) latest = at
  }
  return latest
}

export interface AgentGroups {
  recent: AgentOption[]
  all: AgentOption[]
}

const byName = (a: AgentOption, b: AgentOption) =>
  a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }) || a.id.localeCompare(b.id)

export const isOff = (agent: AgentOption): boolean => agent.enabled === false

/**
 * Recent (up to 3 agents with chats, newest first; only with 5+ agents), then
 * everything else by name with switched-off agents last.
 */
export function groupAgents(
  agents: readonly AgentOption[],
  lastActive: (id: string) => number | null,
): AgentGroups {
  const recent =
    agents.length >= RECENT_MIN_AGENTS
      ? agents
          .filter((a) => !isOff(a) && lastActive(a.id) !== null)
          .sort((a, b) => (lastActive(b.id) ?? 0) - (lastActive(a.id) ?? 0))
          .slice(0, RECENT_MAX)
      : []
  const shown = new Set(recent.map((a) => a.id))
  const rest = agents.filter((a) => !shown.has(a.id))
  const all = [...rest.filter((a) => !isOff(a)).sort(byName), ...rest.filter(isOff).sort(byName)]
  return { recent, all }
}

/** What the search field matches: name, id, description and model. */
export function agentMatches(agent: AgentOption, query: string): boolean {
  const needle = query.trim().toLowerCase()
  if (!needle) return true
  return [agent.name, agent.id, agent.description, agent.model].some((text) =>
    text?.toLowerCase().includes(needle),
  )
}

/** "2 hr. ago", "now": the agent's last activity at a glance. */
export function relativeAge(ms: number, now: number): string {
  const seconds = Math.round((ms - now) / 1000)
  const format = new Intl.RelativeTimeFormat(getLocale(), { numeric: 'auto', style: 'short' })
  if (Math.abs(seconds) < 60) return format.format(0, 'second')
  const minutes = Math.round(seconds / 60)
  if (Math.abs(minutes) < 60) return format.format(minutes, 'minute')
  const hours = Math.round(minutes / 60)
  if (Math.abs(hours) < 24) return format.format(hours, 'hour')
  const days = Math.round(hours / 24)
  if (Math.abs(days) < 30) return format.format(days, 'day')
  return format.format(Math.round(days / 30), 'month')
}
