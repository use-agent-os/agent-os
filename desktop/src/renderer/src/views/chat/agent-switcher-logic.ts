import type { WsRpcClient } from '@/lib/ws-rpc'
import { rowAgentId } from '~/components/sidebar/logic'
import { toSessionRow, type SessionRow, type SessionsList } from '~/stores/sessions'
import type { AgentEntry } from '@/views/sessions/logic'

/** What `agents.list` sends beyond the id and name the shared type declares. */
export interface RegistryAgent extends AgentEntry {
  description?: string
  model?: string | null
  enabled?: boolean
}

export interface SwitcherAgent {
  id: string
  name: string
  description: string
  model: string
  enabled: boolean
  /** Newest session of this agent (see `newestSessionFor`), epoch ms; null when it has none. */
  lastActive: number | null
  newestKey: string | null
}

/** Agents this many or more get a Recent group on top. */
export const RECENT_FROM = 5
export const RECENT_MAX = 3

/** How many of an agent's own sessions the fallback lookup asks for. */
export const AGENT_LOOKUP_LIMIT = 50

/**
 * The session a switch to `agentId` opens: its newest top-level, open one on
 * any channel. Only the rows given are looked at: the sidebar's window first,
 * and `findAgentSession` for an agent whose newest session is older than it.
 */
export function newestSessionFor(rows: readonly SessionRow[], agentId: string): SessionRow | null {
  let best: SessionRow | null = null
  for (const row of rows) {
    if (rowAgentId(row) !== agentId) continue
    const raw = row.raw
    if (raw.spawnedBy || raw.spawned_by || raw.parentSessionKey || raw.parent_session_key) continue
    if (raw.lifecycle && raw.lifecycle !== 'open') continue
    if (!best || row.updatedAt > best.updatedAt) best = row
  }
  return best
}

/**
 * The fallback for an agent with no session in the sidebar's window: ask the
 * gateway for that agent's own newest sessions and apply the same rule. A
 * gateway that predates the `agentId` filter returns every agent's rows, which
 * the rule narrows again. An error or nothing found is null (a new chat).
 */
export async function findAgentSession(
  rpc: Pick<WsRpcClient, 'call'>,
  agentId: string,
): Promise<SessionRow | null> {
  try {
    const res = await rpc.call<SessionsList>('sessions.list', {
      agentId,
      limit: AGENT_LOOKUP_LIMIT,
    })
    return newestSessionFor((res?.sessions ?? []).map(toSessionRow), agentId)
  } catch {
    return null
  }
}

/**
 * The registry's agents as switcher rows. The chat's own agent stays listed
 * even when the registry has not answered (or does not know it).
 */
export function buildSwitcherAgents(
  registry: readonly RegistryAgent[],
  rows: readonly SessionRow[],
  currentId: string,
): SwitcherAgent[] {
  const entries: RegistryAgent[] = registry.some((a) => a.id === currentId)
    ? [...registry]
    : [{ id: currentId }, ...registry]
  return entries.map((a) => {
    const id = String(a.id)
    const newest = newestSessionFor(rows, id)
    return {
      id,
      name: a.name || id,
      description: a.description || '',
      model: a.model || '',
      enabled: a.enabled !== false,
      lastActive: newest ? newest.updatedAt : null,
      newestKey: newest ? newest.key : null,
    }
  })
}

/** Name, id and description, all case-insensitive; every word must hit one of them. */
export function matchesAgent(agent: SwitcherAgent, query: string): boolean {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return true
  const hay = `${agent.name} ${agent.id} ${agent.description}`.toLowerCase()
  return words.every((w) => hay.includes(w))
}

export interface SwitcherGroup {
  key: 'recent' | 'all'
  agents: SwitcherAgent[]
}

/**
 * The popover's groups. With 5+ agents and no search, the three most recently
 * used enabled agents lead as Recent. The rest are sorted by name, switched-off
 * agents last. A search is one flat list.
 */
export function groupSwitcherAgents(
  agents: readonly SwitcherAgent[],
  query: string,
): SwitcherGroup[] {
  const searching = query.trim().length > 0
  const matched = agents.filter((a) => matchesAgent(a, query))
  const recent =
    !searching && agents.length >= RECENT_FROM
      ? matched
          .filter((a) => a.enabled && a.lastActive !== null)
          .sort((a, b) => (b.lastActive ?? 0) - (a.lastActive ?? 0))
          .slice(0, RECENT_MAX)
      : []
  const taken = new Set(recent.map((a) => a.id))
  const rest = matched
    .filter((a) => !taken.has(a.id))
    .sort(
      (a, b) =>
        Number(b.enabled) - Number(a.enabled) ||
        a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }),
    )
  const groups: SwitcherGroup[] = []
  if (recent.length) groups.push({ key: 'recent', agents: recent })
  if (rest.length) groups.push({ key: 'all', agents: rest })
  return groups
}
