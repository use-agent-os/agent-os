import { describe, expect, it } from 'vitest'
import type { AgentOption } from '@/web/shell/session-data'
import type { SessionRow } from '@/web/shell/session-list'
import { agentLastActive, agentMatches, groupAgents, newestSessionFor, relativeAge } from './logic'

const row = (key: string, updated_at: number, extra: Record<string, unknown> = {}): SessionRow => ({
  key,
  updated_at,
  ...extra,
})

describe('newestSessionFor', () => {
  const rows = [
    row('agent:research:webchat:old', 1_000),
    row('agent:research:webchat:new', 3_000),
    row('agent:research:webchat:child', 9_000, {
      parent_session_key: 'agent:research:webchat:new',
    }),
    row('agent:research:cron:spawned', 8_000, { spawnedBy: 'agent:main:webchat:x' }),
    row('agent:research:webchat:shelved', 7_000, { lifecycle: 'archived' }),
    row('agent:writer:telegram:t', 2_000, { lifecycle: 'open' }),
  ]

  it('picks the newest top-level open session of the agent, on any channel', () => {
    expect(newestSessionFor(rows, 'research')?.key).toBe('agent:research:webchat:new')
    expect(newestSessionFor(rows, 'writer')?.key).toBe('agent:writer:telegram:t')
  })

  it('finds nothing for an agent without a loaded session', () => {
    expect(newestSessionFor(rows, 'reviewer')).toBeUndefined()
  })

  it('leaves out child, spawned and archived sessions', () => {
    const only = rows.filter((r) => /child|spawned|shelved/.test(r.key))
    expect(newestSessionFor(only, 'research')).toBeUndefined()
  })

  it('reports when an agent was last used, from top-level sessions', () => {
    expect(agentLastActive(rows, 'research')).toBe(7_000_000)
    expect(agentLastActive(rows, 'reviewer')).toBeNull()
  })
})

describe('groupAgents', () => {
  const agent = (id: string, extra: Partial<AgentOption> = {}): AgentOption => ({
    id,
    name: id,
    ...extra,
  })
  const used: Record<string, number> = { a: 5, b: 4, c: 3, d: 2, e: 1 }

  it('has no Recent group below five agents', () => {
    const { recent, all } = groupAgents(
      [agent('b'), agent('a'), agent('c')],
      (id) => used[id] ?? null,
    )
    expect(recent).toEqual([])
    expect(all.map((a) => a.id)).toEqual(['a', 'b', 'c'])
  })

  it('lists the three used last, once, and switched-off agents at the end', () => {
    const agents = ['e', 'd', 'c', 'b', 'a'].map((id) => agent(id))
    agents.push(agent('off', { enabled: false }))
    const { recent, all } = groupAgents(agents, (id) => used[id] ?? 9)
    expect(recent.map((a) => a.id)).toEqual(['a', 'b', 'c'])
    expect(all.map((a) => a.id)).toEqual(['d', 'e', 'off'])
  })
})

describe('agentMatches', () => {
  const agent: AgentOption = {
    id: 'writer',
    name: 'Ghost',
    description: 'Drafts posts',
    model: 'sonnet',
  }

  it('matches name, id, description and model, ignoring case', () => {
    for (const q of ['gho', 'WRIT', 'posts', 'sonn', '']) expect(agentMatches(agent, q)).toBe(true)
    expect(agentMatches(agent, 'zzz')).toBe(false)
  })
})

describe('relativeAge', () => {
  it('reads as now, minutes, hours and days', () => {
    const now = 1_700_000_000_000
    expect(relativeAge(now - 5_000, now)).toBe('now')
    expect(relativeAge(now - 5 * 60_000, now)).toMatch(/5 min/)
    expect(relativeAge(now - 3 * 3_600_000, now)).toMatch(/3 hr/)
    expect(relativeAge(now - 2 * 86_400_000, now)).toMatch(/2 days/)
  })
})
