import { describe, expect, it } from 'vitest'
import { isDockRoute } from './dock-route'

describe('isDockRoute', () => {
  it('is the keyless home and every Chat-mode session', () => {
    expect(isDockRoute('/')).toBe(true)
    expect(isDockRoute('/sessions')).toBe(true)
    expect(isDockRoute('/sessions/')).toBe(true)
    expect(isDockRoute(`/sessions/${encodeURIComponent('agent:main:webchat:a1')}`)).toBe(true)
    expect(isDockRoute(`/sessions/${encodeURIComponent('agent:research:webchat:r1')}`)).toBe(true)
  })

  it('is not the desk, nor a page without a conversation', () => {
    expect(isDockRoute(`/sessions/${encodeURIComponent('agent:trading:webchat:t1')}`)).toBe(false)
    expect(isDockRoute('/flows')).toBe(false)
    expect(isDockRoute('/flows/flw_1')).toBe(false)
    expect(isDockRoute('/projects/p1')).toBe(false)
    expect(isDockRoute('/trading')).toBe(false)
  })

  it('survives a key that does not decode', () => {
    expect(isDockRoute('/sessions/%E0%A4%A')).toBe(true)
  })
})
