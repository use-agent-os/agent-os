import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { noteOperatorHello, unlockState, useOperatorStanding } from './operator-standing'
import { operatorAuth, readOperatorSecret, storeOperatorSecret } from './operator-proof'
import { takeUnlockFragment } from './operator-fragment'

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  history.replaceState(null, '', '/control/')
  noteOperatorHello(undefined)
})
afterEach(() => history.replaceState(null, '', '/'))

describe('the operator secret in this tab', () => {
  it('lives in sessionStorage only, and is offered to the handshake', () => {
    expect(operatorAuth()).toBeNull()
    storeOperatorSecret('s3cret')
    expect(sessionStorage.getItem('agentos.operatorSecret')).toBe('s3cret')
    expect(JSON.stringify({ ...localStorage })).not.toContain('s3cret')
    expect(operatorAuth()).toEqual({ operatorSecret: 's3cret' })
    storeOperatorSecret(null)
    expect(readOperatorSecret()).toBeNull()
  })

  it('takes #unlock=<secret> from the link, keeps it for the tab and cleans the address bar', () => {
    history.replaceState(null, '', '/control/inbox?x=1#unlock=ab%2Bcd_9')
    takeUnlockFragment()
    expect(readOperatorSecret()).toBe('ab+cd_9')
    expect(location.hash).toBe('')
    expect(location.pathname + location.search).toBe('/control/inbox?x=1')
  })

  it('leaves other fragments alone', () => {
    history.replaceState(null, '', '/control/#section')
    takeUnlockFragment()
    expect(location.hash).toBe('#section')
    expect(readOperatorSecret()).toBeNull()
  })

  it('keeps the rest of a mixed fragment', () => {
    history.replaceState(null, '', '/control/#a=1&unlock=zz')
    takeUnlockFragment()
    expect(location.hash).toBe('#a=1')
    expect(readOperatorSecret()).toBe('zz')
  })
})

describe('what the hello says', () => {
  const hello = (operator: unknown) => ({ auth: { nonce: 'n', operator } })

  it('maps the gateway standing to the prompt the console shows', () => {
    const state = () => unlockState(useOperatorStanding.getState())
    expect(state()).toBe('unknown')
    noteOperatorHello(hello({ proved: true, via: null, presented: true }))
    expect(state()).toBe('proved')
    noteOperatorHello(hello({ proved: false, via: 'unbound', presented: false }))
    expect(state()).toBe('needs-secret')
    noteOperatorHello(hello({ proved: false, via: 'unbound', presented: true }))
    expect(state()).toBe('rejected')
    noteOperatorHello(hello({ proved: false, via: 'window', presented: true }))
    expect(state()).toBe('busy')
  })

  it('treats a gateway without the field as unknown, so nothing is locked that never was', () => {
    noteOperatorHello({ auth: { nonce: 'n' } })
    expect(useOperatorStanding.getState().known).toBe(false)
  })
})
