import { afterEach, describe, expect, it, vi } from 'vitest'

afterEach(() => {
  vi.resetModules()
  history.replaceState(null, '', '/')
  localStorage.clear()
  sessionStorage.clear()
})

function fakeRpc(url: string) {
  const listeners = new Map<string, (...a: unknown[]) => void>()
  return {
    currentUrl: url,
    connect: vi.fn(),
    call: vi.fn(async () => ({ proof: 'p' })),
    on: (event: string, handler: (...a: unknown[]) => void) => {
      listeners.set(event, handler)
      return () => listeners.delete(event)
    },
    hello: (h: unknown) => listeners.get('_hello')?.(h),
  }
}

describe('connectWithOperatorProof', () => {
  it('still redeems the nonce the page landed with after a redirect dropped the fragment', async () => {
    history.replaceState(null, '', '/control/#unlock=one-shot')
    vi.resetModules()
    const { connectWithOperatorProof } = await import('./operator-connect')
    // The router redirected `/` to the chat before the connection started.
    history.replaceState(null, '', '/control/chat/main/webchat/default')
    const rpc = fakeRpc(`ws://${location.host}/ws`)

    connectWithOperatorProof(rpc as never, rpc.currentUrl, null)
    await vi.waitFor(() => expect(rpc.connect).toHaveBeenCalled())
    rpc.hello({ auth: { operator: { proved: false, via: 'unbound', presented: false } } })

    await vi.waitFor(() =>
      expect(rpc.call).toHaveBeenCalledWith('operator.unlock.redeem', {
        nonce: 'one-shot',
        label: expect.any(String),
      }),
    )
    expect(location.hash).toBe('')
  })

  it('spends the landed nonce once: a later connect does not present it again', async () => {
    history.replaceState(null, '', '/control/#unlock=one-shot')
    vi.resetModules()
    const { connectWithOperatorProof } = await import('./operator-connect')
    history.replaceState(null, '', '/control/chat')
    const first = fakeRpc(`ws://${location.host}/ws`)
    connectWithOperatorProof(first as never, first.currentUrl, null)
    await vi.waitFor(() => expect(first.connect).toHaveBeenCalled())

    const second = fakeRpc(`ws://${location.host}/ws`)
    connectWithOperatorProof(second as never, second.currentUrl, null)
    second.hello({ auth: { operator: { proved: false, via: 'unbound', presented: false } } })

    expect(second.call).not.toHaveBeenCalled()
  })

  it('connects plainly when the page holds nothing and carries no link', () => {
    history.replaceState(null, '', '/control/chat')
    return import('./operator-connect').then(({ connectWithOperatorProof }) => {
      const rpc = fakeRpc(`ws://${location.host}/ws`)
      connectWithOperatorProof(rpc as never, rpc.currentUrl, 'tok')
      expect(rpc.connect).toHaveBeenCalledWith(rpc.currentUrl, 'tok')
    })
  })
})
