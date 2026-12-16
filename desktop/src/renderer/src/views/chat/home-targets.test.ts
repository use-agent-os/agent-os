import { describe, expect, it } from 'vitest'
import { agentLabel, freshSessionKey } from './home-targets'

const AGENTS = [{ id: 'main', name: 'Main' }, { id: 'research', name: 'Research' }, { id: 'ops' }]

describe('freshSessionKey', () => {
  it('mints a webchat key under the agent, a new one each time', () => {
    const key = freshSessionKey('research')
    expect(key).toMatch(/^agent:research:webchat:[a-z0-9]+$/)
    expect(freshSessionKey('research')).not.toBe(key)
    expect(freshSessionKey('')).toMatch(/^agent:main:webchat:/)
  })
})

describe('agentLabel', () => {
  it('is the registry’s name, else the id', () => {
    expect(agentLabel('research', AGENTS)).toBe('Research')
    expect(agentLabel('ops', AGENTS)).toBe('ops')
    expect(agentLabel('main', [])).toBe('main')
  })
})
