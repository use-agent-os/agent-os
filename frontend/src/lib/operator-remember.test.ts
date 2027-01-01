import { beforeEach, describe, expect, it } from 'vitest'
import {
  browserLabel,
  forgetRemembered,
  listRemembered,
  rememberThisBrowser,
  type RememberedBrowser,
} from './operator-remember'
import {
  readOperatorProof,
  readOperatorSecret,
  storeOperatorProof,
  storeOperatorSecret,
} from './operator-proof'

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
})

const rpcWith = (answers: Record<string, unknown>) => {
  const calls: Array<[string, unknown]> = []
  return {
    calls,
    call: async (method: string, params: unknown) => {
      calls.push([method, params])
      const answer = answers[method]
      if (answer instanceof Error) throw answer
      return answer
    },
  }
}

describe('browserLabel', () => {
  it.each([
    [
      'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36',
      'Chrome on Linux',
    ],
    [
      'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) Version/17.5 Safari/605.1.15',
      'Safari on macOS',
    ],
    [
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Gecko/20100101 Firefox/127.0',
      'Firefox on Windows',
    ],
    ['Mozilla/5.0 (Windows NT 10.0) Chrome/126 Safari/537 Edg/126', 'Edge on Windows'],
    ['curl/8', 'Browser'],
  ])('%s -> %s', (ua, label) => {
    expect(browserLabel(ua)).toBe(label)
  })
})

describe('remembering a browser unlocked with the pasted secret', () => {
  it('trades the secret for a remembered proof and drops the secret', async () => {
    storeOperatorSecret('s3cret')
    const rpc = rpcWith({ 'operator.session.remember': { proof: 'p-1', rememberedDays: 30 } })
    expect(await rememberThisBrowser(rpc as never)).toBe(true)
    expect(readOperatorProof()).toBe('p-1')
    expect(readOperatorSecret()).toBeNull()
    expect(rpc.calls[0]?.[0]).toBe('operator.session.remember')
  })

  it('does nothing without a pasted secret', async () => {
    storeOperatorProof('held')
    const rpc = rpcWith({ 'operator.session.remember': { proof: 'p-1' } })
    expect(await rememberThisBrowser(rpc as never)).toBe(false)
    expect(rpc.calls).toEqual([])
    expect(readOperatorProof()).toBe('held')
  })

  it('replaces a proof that is already held, and has the gateway forget that one', async () => {
    storeOperatorSecret('s3cret')
    storeOperatorProof('held')
    const rpc = rpcWith({
      'operator.session.remember': { proof: 'p-1' },
      'operator.session.revoke': new Error('unknown proof'),
    })
    expect(await rememberThisBrowser(rpc as never)).toBe(true)
    expect(readOperatorProof()).toBe('p-1')
    expect(readOperatorSecret()).toBeNull()
    expect(rpc.calls.at(-1)).toEqual(['operator.session.revoke', { proof: 'held' }])
  })

  it('keeps the secret for this tab, and the older proof, when the gateway refuses', async () => {
    storeOperatorSecret('s3cret')
    storeOperatorProof('held')
    const rpc = rpcWith({ 'operator.session.remember': new Error('no') })
    expect(await rememberThisBrowser(rpc as never)).toBe(false)
    expect(readOperatorSecret()).toBe('s3cret')
    expect(readOperatorProof()).toBe('held')
  })
})

describe('the list and forgetting', () => {
  const mine: RememberedBrowser = {
    id: 'op_1',
    label: 'Chrome on Linux',
    createdAt: 1,
    lastUsedAt: 2,
    expiresAt: 3,
    current: true,
  }

  it('asks with its own proof so the gateway can mark it, and defaults the lifetime', async () => {
    storeOperatorProof('mine')
    const rpc = rpcWith({ 'operator.session.list': { sessions: [mine] } })
    expect(await listRemembered(rpc as never)).toEqual({ sessions: [mine], lifetimeDays: 30 })
    expect(rpc.calls[0]).toEqual(['operator.session.list', { proof: 'mine' }])
  })

  it('forgetting this browser drops its stored proof; another one leaves it', async () => {
    storeOperatorProof('mine')
    // From a trade that failed: it would unlock the browser again.
    storeOperatorSecret('s3cret')
    const rpc = rpcWith({ 'operator.session.forget': { forgotten: true } })
    await forgetRemembered(rpc as never, { ...mine, id: 'op_2', current: false })
    expect(readOperatorProof()).toBe('mine')
    expect(readOperatorSecret()).toBe('s3cret')
    await forgetRemembered(rpc as never, mine)
    expect(readOperatorProof()).toBeNull()
    expect(readOperatorSecret()).toBeNull()
    expect(rpc.calls.map((c) => c[1])).toEqual([{ id: 'op_2' }, { id: 'op_1' }])
  })
})
