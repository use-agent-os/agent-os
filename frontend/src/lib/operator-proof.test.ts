import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import {
  noteOperatorGranted,
  noteOperatorHello,
  unlockState,
  useOperatorStanding,
} from './operator-standing'
import {
  operatorAuthFor,
  proofAllowedFor,
  readOperatorProof,
  readOperatorSecret,
  storeOperatorProof,
  storeOperatorSecret,
} from './operator-proof'
import { connectUnlocked, redeemUnlockNonce, takeUnlockNonce } from './operator-fragment'

const PAGE = { protocol: 'http:', host: '127.0.0.1:18791' }

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  history.replaceState(null, '', '/control/')
  noteOperatorHello(undefined)
  useOperatorStanding.setState({ linkInvalid: false, linkUnusable: false })
})
afterEach(() => history.replaceState(null, '', '/'))

describe('what this tab holds', () => {
  it('keeps the secret per tab and the remembered proof across tabs and restarts', () => {
    storeOperatorSecret('s3cret')
    storeOperatorProof('proof-1')
    expect(sessionStorage.getItem('agentos.operatorSecret')).toBe('s3cret')
    expect(localStorage.getItem('agentos.operatorProof')).toBe('proof-1')
    // The rotating secret never reaches durable storage; the proof never sits in the tab's.
    expect(JSON.stringify({ ...localStorage })).not.toContain('s3cret')
    expect(JSON.stringify({ ...sessionStorage })).not.toContain('proof-1')
    expect(operatorAuthFor('ws://127.0.0.1:18791/ws', PAGE)).toEqual({
      operatorSecret: 's3cret',
      operatorProof: 'proof-1',
    })
    storeOperatorSecret(null)
    storeOperatorProof(null)
    expect(readOperatorSecret()).toBeNull()
    expect(operatorAuthFor('ws://127.0.0.1:18791/ws', PAGE)).toBeNull()
  })
})

describe('where a proof may be sent', () => {
  it('only to a loopback or wss gateway that is the console’s own origin', () => {
    const ok = (url: string, page = PAGE) => proofAllowedFor(url, page)
    expect(ok('ws://127.0.0.1:18791/ws')).toBe(true)
    expect(ok('ws://localhost:18791/ws', { protocol: 'http:', host: 'localhost:18791' })).toBe(true)
    expect(ok('ws://[::1]:18791/ws', { protocol: 'http:', host: '[::1]:18791' })).toBe(true)
    expect(ok('wss://gw.example.com/ws', { protocol: 'https:', host: 'gw.example.com' })).toBe(true)
    // A user-configured remote or cleartext gateway: never.
    expect(ok('ws://10.0.0.5:18791/ws')).toBe(false)
    expect(ok('ws://gw.example.com/ws', { protocol: 'http:', host: 'gw.example.com' })).toBe(false)
    expect(ok('wss://evil.example/ws', { protocol: 'https:', host: 'gw.example.com' })).toBe(false)
    // Loopback but not the page's own origin (another port, another local service).
    expect(ok('ws://127.0.0.1:9999/ws')).toBe(false)
    expect(ok('ws://localhost:18791/ws')).toBe(false)
    expect(ok('')).toBe(false)
    expect(ok('not a url')).toBe(false)
  })

  it('hands nothing to a URL it must not, even with a secret and a proof stored', () => {
    storeOperatorSecret('s3cret')
    storeOperatorProof('proof-1')
    expect(operatorAuthFor('ws://10.0.0.5:18791/ws', PAGE)).toBeNull()
    expect(operatorAuthFor('wss://other.example/ws', PAGE)).toBeNull()
  })
})

describe('the unlock link', () => {
  it('takes #unlock=<nonce>, never stores it, and cleans the address bar', () => {
    history.replaceState(null, '', '/control/inbox?x=1#unlock=ab%2Bcd_9')
    expect(takeUnlockNonce()).toBe('ab+cd_9')
    expect(location.hash).toBe('')
    expect(location.pathname + location.search).toBe('/control/inbox?x=1')
    expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain('ab+cd_9')
  })

  it('leaves other fragments alone, and keeps the rest of a mixed one', () => {
    history.replaceState(null, '', '/control/#section')
    expect(takeUnlockNonce()).toBeNull()
    expect(location.hash).toBe('#section')
    history.replaceState(null, '', '/control/#a=1&unlock=zz')
    expect(takeUnlockNonce()).toBe('zz')
    expect(location.hash).toBe('#a=1')
  })

  const rpcFor = (url: string, answer: () => unknown) => {
    const calls: unknown[] = []
    return {
      calls,
      currentUrl: url,
      call: async (method: string, params: unknown) => {
        calls.push([method, params])
        return answer()
      },
    }
  }

  it('redeems the nonce on the console’s own socket and keeps the session proof, not the nonce', async () => {
    const rpc = rpcFor(`ws://${location.host}/ws`, () => ({ proof: 'tab-proof' }))
    const hello = { auth: { operator: { proved: false, via: 'unbound', presented: false } } }
    expect(await redeemUnlockNonce(rpc as never, 'nonce-1', hello)).toBe(true)
    expect(rpc.calls).toEqual([
      ['operator.unlock.redeem', { nonce: 'nonce-1', label: expect.stringMatching(/\S/) }],
    ])
    expect(readOperatorProof()).toBe('tab-proof')
    expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain('nonce-1')
    expect(unlockState(useOperatorStanding.getState())).toBe('proved')
    // A late listener re-reading the same hello must not undo the grant.
    noteOperatorHello(hello)
    expect(unlockState(useOperatorStanding.getState())).toBe('proved')
    // A new connection's hello is the gateway's word again.
    noteOperatorHello({ auth: { operator: { proved: false, via: 'unbound', presented: true } } })
    expect(unlockState(useOperatorStanding.getState())).toBe('rejected')
  })

  it('never sends a nonce to a gateway that is not the console’s own', async () => {
    const rpc = rpcFor('ws://10.0.0.5:18791/ws', () => ({ proof: 'x' }))
    expect(await redeemUnlockNonce(rpc as never, 'nonce-1')).toBe(false)
    // ...and says so, rather than dropping the link silently.
    expect(useOperatorStanding.getState().linkUnusable).toBe(true)
    expect(useOperatorStanding.getState().linkInvalid).toBe(false)
    expect(rpc.calls).toEqual([])
    expect(readOperatorProof()).toBeNull()
  })

  it('says the link is spent when the gateway refuses it, and stores nothing', async () => {
    const rpc = rpcFor(`ws://${location.host}/ws`, () => {
      throw Object.assign(new Error('used'), { code: 'operator.unlock_invalid' })
    })
    expect(await redeemUnlockNonce(rpc as never, 'old')).toBe(false)
    expect(useOperatorStanding.getState().linkInvalid).toBe(true)
    expect(readOperatorProof()).toBeNull()
    expect(unlockState(useOperatorStanding.getState())).not.toBe('proved')
    // A later successful grant clears the notice.
    noteOperatorGranted()
    expect(useOperatorStanding.getState().linkInvalid).toBe(false)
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

describe('connectUnlocked', () => {
  it('redeems on the hello of the connection it opened, not a stale one', () => {
    history.replaceState(null, '', '/control/#unlock=n1')
    const url = `ws://${location.host}/ws`
    const handlers: ((hello: unknown) => void)[] = []
    const calls: unknown[] = []
    const rpc = {
      currentUrl: '',
      on: (_e: string, h: (hello: unknown) => void) => {
        handlers.push(h)
        return () => handlers.splice(handlers.indexOf(h), 1)
      },
      connect: (u: string) => {
        rpc.currentUrl = u
      },
      call: async (method: string, params: unknown) => {
        calls.push([method, params])
        return { proof: 'p' }
      },
    }
    connectUnlocked(rpc as never, url, null)
    // A hello while the rpc still points at another gateway is ignored and keeps waiting.
    rpc.currentUrl = 'ws://elsewhere/ws'
    handlers[0]?.({})
    expect(calls).toEqual([])
    expect(handlers).toHaveLength(1)
    rpc.currentUrl = url
    handlers[0]?.({})
    expect(calls).toEqual([['operator.unlock.redeem', { nonce: 'n1', label: expect.any(String) }]])
    expect(handlers).toHaveLength(0)
  })
})
