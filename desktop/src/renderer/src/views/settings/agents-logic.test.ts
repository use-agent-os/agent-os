import { describe, expect, it } from 'vitest'
import type { AgentForm, RawAgent } from '@/views/agents/logic'
import {
  agentCounts,
  agentOwner,
  buildCreatePayload,
  copySeed,
  EMPTY_FORM,
  filterAgents,
  idTaken,
  withTools,
} from './agents-logic'

const MAIN: RawAgent = {
  id: 'main',
  name: 'Main',
  description: 'Primary AgentOS agent',
  isBuiltin: true,
  type: 'builtin',
  tools: [],
}
const RESEARCH: RawAgent = {
  id: 'research',
  name: 'Research',
  description: 'Reads papers and summarises them',
  type: 'custom',
  tools: ['web_search', 'read_file'],
}
const DESK: RawAgent = { id: 'trading', name: 'Trading desk', type: 'custom', tools: ['swap'] }
const PAUSED: RawAgent = { id: 'ops', name: 'Ops', type: 'custom', enabled: false }
const ALL = [MAIN, RESEARCH, DESK, PAUSED]

function form(patch: Partial<AgentForm>): AgentForm {
  return { ...EMPTY_FORM, ...patch }
}

describe('agentOwner', () => {
  it('tells the gateway’s agent, the desk’s agent and yours apart', () => {
    expect(agentOwner(MAIN)).toBe('builtin')
    expect(agentOwner(DESK)).toBe('desk')
    expect(agentOwner(RESEARCH)).toBe('custom')
  })
})

describe('filterAgents', () => {
  it('keeps every agent for an empty query', () => {
    expect(filterAgents(ALL, '  ')).toEqual(ALL)
  })

  it('matches every word against the id, name and description', () => {
    expect(filterAgents(ALL, 'papers')).toEqual([RESEARCH])
    expect(filterAgents(ALL, 'RESEARCH reads')).toEqual([RESEARCH])
    expect(filterAgents(ALL, 'trading')).toEqual([DESK])
    expect(filterAgents(ALL, 'research swap')).toEqual([])
  })
})

describe('agentCounts', () => {
  it('counts the agents, the ones that are yours and the ones switched off', () => {
    expect(agentCounts(ALL)).toEqual({ total: 4, custom: 3, disabled: 1 })
    expect(agentCounts([])).toEqual({ total: 0, custom: 0, disabled: 0 })
  })
})

describe('copySeed', () => {
  it('seeds a copy under a free id', () => {
    expect(copySeed(MAIN, ALL)).toEqual(
      form({ id: 'main-copy', name: 'Main (copy)', description: 'Primary AgentOS agent' }),
    )
  })

  it('counts up when the copy id is taken', () => {
    const taken = [...ALL, { id: 'main-copy' }, { id: 'main-copy-2' }]
    expect(copySeed(MAIN, taken).id).toBe('main-copy-3')
  })
})

describe('buildCreatePayload', () => {
  it('sends only the id when nothing else was filled in', () => {
    expect(buildCreatePayload(form({ id: '  research ' }))).toEqual({ id: 'research' })
  })

  it('sends what was filled in, trimmed', () => {
    const filled = withTools(
      form({
        id: 'research',
        name: ' Research ',
        description: ' Reads papers ',
        workspace: ' ~/work/research ',
        agentDir: ' ~/agents/research ',
        enabled: false,
      }),
      'web_search, , read_file ',
    )
    expect(buildCreatePayload(filled)).toEqual({
      id: 'research',
      name: 'Research',
      description: 'Reads papers',
      tools: ['web_search', 'read_file'],
      workspace: '~/work/research',
      agentDir: '~/agents/research',
      enabled: false,
    })
  })
})

describe('idTaken', () => {
  it('answers for an id the listing already holds, whatever its case', () => {
    expect(idTaken(' Research ', ALL)).toBe(true)
    expect(idTaken('writer', ALL)).toBe(false)
    expect(idTaken('', ALL)).toBe(false)
  })
})
