import { describe, expect, it, vi } from 'vitest'
import { loadOnHello } from './load-on-hello'

function helloSource() {
  const handlers = new Set<(...args: unknown[]) => void>()
  return {
    on(_event: string, handler: (...args: unknown[]) => void) {
      handlers.add(handler)
      return () => handlers.delete(handler)
    },
    hello(frame: unknown) {
      for (const handler of [...handlers]) handler(frame)
    },
    get listening() {
      return handlers.size
    },
  }
}

describe('loadOnHello', () => {
  it('tries again on the next hello when the module fails to load', async () => {
    const rpc = helloSource()
    const load = vi
      .fn<() => Promise<string>>()
      .mockRejectedValueOnce(new Error('chunk gone'))
      .mockResolvedValue('module')
    const ready = vi.fn()
    loadOnHello(rpc, load, ready)

    rpc.hello({ n: 1 })
    await vi.waitFor(() => expect(load).toHaveBeenCalledTimes(1))
    await Promise.resolve()
    expect(ready).not.toHaveBeenCalled()
    expect(rpc.listening).toBe(1)

    rpc.hello({ n: 2 })
    await vi.waitFor(() => expect(ready).toHaveBeenCalledWith('module', { n: 2 }))
    expect(rpc.listening).toBe(0)
    rpc.hello({ n: 3 })
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('hands a failed load a way to try before the next hello', async () => {
    const rpc = helloSource()
    const load = vi
      .fn<() => Promise<string>>()
      .mockRejectedValueOnce(new Error('chunk gone'))
      .mockResolvedValue('module')
    const ready = vi.fn()
    const failed = vi.fn<(retry: () => void) => void>()
    loadOnHello(rpc, load, ready, failed)

    rpc.hello({ n: 1 })
    await vi.waitFor(() => expect(failed).toHaveBeenCalledTimes(1))
    const [retry] = failed.mock.calls[0]!
    retry()
    await vi.waitFor(() => expect(ready).toHaveBeenCalledWith('module', { n: 1 }))
    // Done: neither a late retry nor a later hello loads it again.
    retry()
    rpc.hello({ n: 2 })
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('loads once while a load is in flight', async () => {
    const rpc = helloSource()
    let finish: (value: string) => void = () => {}
    const load = vi.fn(() => new Promise<string>((resolve) => (finish = resolve)))
    const ready = vi.fn()
    loadOnHello(rpc, load, ready)

    rpc.hello({})
    rpc.hello({})
    finish('module')
    await vi.waitFor(() => expect(ready).toHaveBeenCalledTimes(1))
    expect(load).toHaveBeenCalledTimes(1)
  })
})
