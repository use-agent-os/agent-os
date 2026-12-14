import { describe, expect, it } from 'vitest'
import { toSessionRow } from '~/stores/sessions'
import {
  buildSwitcherAgents,
  groupSwitcherAgents,
  newestSessionFor,
  type RegistryAgent,
} from './agent-switcher-logic'

const row = (key: string, updated_at: number, extra: Record<string, unknown> = {}) =>
  toSessionRow({ key, updated_at, ...extra })

describe('newestSessionFor', () => {
  it('takes the newest open top-level chat of the agent, on any channel', () => {
    const rows = [
      row('agent:research:webchat:a', 1_000_000_000_000),
      row('agent:research:telegram:b', 2_000_000_000_000),
      row('agent:research:subagent:c', 3_000_000_000_000, { spawnedBy: 'agent:main:webchat:x' }),
      row('agent:research:webchat:d', 4_000_000_000_000, { parent_session_key: 'agent:main:x' }),
      row('agent:research:webchat:e', 5_000_000_000_000, { lifecycle: 'archived' }),
      row('agent:writer:webchat:f', 6_000_000_000_000),
    ]
    expect(newestSessionFor(rows, 'research')?.key).toBe('agent:research:telegram:b')
    expect(newestSessionFor(rows, 'writer')?.key).toBe('agent:writer:webchat:f')
    expect(newestSessionFor(rows, 'nobody')).toBeNull()
  })
})

describe('groupSwitcherAgents', () => {
  const registry: RegistryAgent[] = [
    { id: 'main', name: 'Main' },
    { id: 'alpha', name: 'Alpha' },
    { id: 'beta', name: 'Beta', description: 'Reads papers' },
    { id: 'gamma', name: 'Gamma' },
    { id: 'off', name: 'Off', enabled: false },
  ]
  const rows = [
    row('agent:main:webchat:1', 5_000_000_000_000),
    row('agent:gamma:webchat:1', 4_000_000_000_000),
    row('agent:alpha:webchat:1', 3_000_000_000_000),
    row('agent:beta:webchat:1', 2_000_000_000_000),
    row('agent:off:webchat:1', 6_000_000_000_000),
  ]
  const ids = (q = '', list = registry) =>
    groupSwitcherAgents(buildSwitcherAgents(list, rows, 'main'), q).map((g) => [
      g.key,
      g.agents.map((a) => a.id),
    ])

  it('leads with the three most recent enabled agents from five agents on', () => {
    expect(ids()).toEqual([
      ['recent', ['main', 'gamma', 'alpha']],
      ['all', ['beta', 'off']],
    ])
  })

  it('has no Recent group below five agents, and no group while searching', () => {
    expect(ids('', registry.slice(0, 4))).toEqual([['all', ['alpha', 'beta', 'gamma', 'main']]])
    expect(ids('papers')).toEqual([['all', ['beta']]])
  })

  it('does not read a chat stamped 0 as "no chats yet"', () => {
    const [main] = buildSwitcherAgents(
      [{ id: 'main', name: 'Main' }],
      [row('agent:main:webchat:z', 0)],
      'main',
    )
    expect(main?.newestKey).toBe('agent:main:webchat:z')
    expect(main?.lastActive).toBe(0)
  })

  it('keeps the chat’s own agent listed when the registry does not know it', () => {
    const agents = buildSwitcherAgents([{ id: 'main', name: 'Main' }], [], 'ghost')
    expect(agents.map((a) => a.id)).toEqual(['ghost', 'main'])
  })
})
