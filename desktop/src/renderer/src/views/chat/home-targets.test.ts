import { describe, expect, it } from 'vitest'
import type { RawProject } from '@/views/projects/logic'
import {
  agentLabel,
  DEFAULT_AGENT,
  findProject,
  freshSessionKey,
  homeProjects,
  homeProjectFromState,
  homeProjectState,
  projectAgent,
} from './home-targets'

const AGENTS = [{ id: 'main', name: 'Main' }, { id: 'research', name: 'Research' }, { id: 'ops' }]
const PAPERS: RawProject = { project_id: 'p1', name: 'Papers', agent_id: 'research' }
const NOTES: RawProject = { project_id: 'p2', name: 'Notes', agent_id: 'main' }
const DESK: RawProject = { project_id: 'desk', name: 'Trading desk', agent_id: 'trading' }
const ORPHAN: RawProject = { project_id: 'p3', name: 'Old', agent_id: 'gone' }

describe('freshSessionKey', () => {
  it('mints a webchat key under the agent, a new one each time', () => {
    const key = freshSessionKey('research')
    expect(key).toMatch(/^agent:research:webchat:[a-z0-9]+$/)
    expect(freshSessionKey('research')).not.toBe(key)
    expect(freshSessionKey('')).toMatch(/^agent:main:webchat:/)
  })
})

describe('homeProjects', () => {
  it('leaves the Trading desk’s own project to the desk', () => {
    expect(homeProjects([PAPERS, DESK, NOTES])).toEqual([PAPERS, NOTES])
    expect(findProject([PAPERS, DESK], 'desk')).toBeUndefined()
    expect(findProject([PAPERS, DESK], 'p1')).toBe(PAPERS)
    expect(findProject([PAPERS, DESK], '')).toBeUndefined()
  })
})

describe('projectAgent', () => {
  it('is the project’s own agent while it is registered', () => {
    expect(projectAgent(PAPERS, AGENTS)).toBe('research')
    expect(projectAgent(NOTES, AGENTS)).toBe('main')
  })

  it('falls back to the default for no project, a removed agent or the desk’s', () => {
    expect(projectAgent(undefined, AGENTS)).toBe(DEFAULT_AGENT)
    expect(projectAgent(ORPHAN, AGENTS)).toBe(DEFAULT_AGENT)
    expect(projectAgent(DESK, AGENTS)).toBe(DEFAULT_AGENT)
  })

  it('trusts the project while the registry has not answered', () => {
    expect(projectAgent(PAPERS, [])).toBe('research')
  })
})

describe('agentLabel', () => {
  it('is the registry’s name, else the id', () => {
    expect(agentLabel('research', AGENTS)).toBe('Research')
    expect(agentLabel('ops', AGENTS)).toBe('ops')
    expect(agentLabel('main', [])).toBe('main')
  })
})

describe('homeProjectState / homeProjectFromState', () => {
  it('round-trips a project and its agent through router state', () => {
    const state = homeProjectState({ id: 'p1', name: 'Papers' }, 'research')
    expect(homeProjectFromState(state)).toEqual({
      project: { id: 'p1', name: 'Papers' },
      agentId: 'research',
    })
  })

  it('ignores state that asks for no project, and defaults a missing agent', () => {
    expect(homeProjectFromState(null)).toBeNull()
    expect(homeProjectFromState(undefined)).toBeNull()
    expect(homeProjectFromState({ homeProject: 'p1' })).toBeNull()
    expect(homeProjectFromState({ homeProject: { id: '' } })).toBeNull()
    expect(homeProjectFromState({ homeProject: { id: 'p1' } })).toEqual({
      project: { id: 'p1', name: 'p1' },
      agentId: DEFAULT_AGENT,
    })
  })
})
