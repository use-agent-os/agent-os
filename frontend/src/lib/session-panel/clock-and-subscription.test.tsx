import '@/test/web'
import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { retainSessionsSubscription, useNow } from './use-session-children'

afterEach(() => {
  vi.useRealTimers()
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
})

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: state })
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'))
  })
}

describe('useNow', () => {
  it('reads the clock when it starts, so a value from before is never shown', () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_000_000)
    const { result, rerender } = renderHook(({ on }) => useNow(on), {
      initialProps: { on: false },
    })
    expect(result.current).toBe(1_000_000)
    act(() => {
      vi.setSystemTime(1_060_000)
    })
    rerender({ on: true })
    expect(result.current).toBe(1_060_000)
    act(() => {
      vi.advanceTimersByTime(3_000)
    })
    expect(result.current).toBe(1_063_000)
  })

  it('sets no timer while the page is hidden, and resumes (re-read) when it shows', () => {
    vi.useFakeTimers()
    vi.setSystemTime(2_000_000)
    setVisibility('hidden')
    const { result } = renderHook(() => useNow(true))
    expect(vi.getTimerCount()).toBe(0)
    act(() => {
      vi.setSystemTime(2_090_000)
      vi.advanceTimersByTime(60_000)
    })
    expect(result.current).toBe(2_000_000)
    setVisibility('visible')
    expect(vi.getTimerCount()).toBe(1)
    expect(result.current).toBe(2_150_000)
    setVisibility('hidden')
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('retainSessionsSubscription', () => {
  /** A connection that comes up when `connect()` is called. */
  function slowRpc() {
    const rpc = new FakeRpc()
    let connect: () => void = () => {}
    const up = new Promise<void>((resolve) => (connect = resolve))
    rpc.waitForConnection = () => up
    rpc.handle('sessions.subscribe', null).handle('sessions.unsubscribe', null)
    return { rpc, connect }
  }
  const order = (rpc: FakeRpc) =>
    rpc.calls.filter((c) => c.method.startsWith('sessions.')).map((c) => c.method)
  const flush = () => act(() => Promise.resolve().then(() => Promise.resolve()))

  it('sends no unsubscribe ahead of its subscribe when released before the connection is up', async () => {
    const { rpc, connect } = slowRpc()
    const release = retainSessionsSubscription(rpc.asClient())
    release()
    connect()
    await flush()
    await flush()
    // It never subscribed, so there is nothing to undo.
    expect(order(rpc)).toEqual([])
  })

  it('subscribes once when the first hello arrives while the connection comes up', async () => {
    const { rpc, connect } = slowRpc()
    const release = retainSessionsSubscription(rpc.asClient())
    connect()
    act(() => rpc.emit('_hello', {}))
    await flush()
    await flush()
    expect(order(rpc)).toEqual(['sessions.subscribe'])
    release()
    await flush()
    await flush()
    expect(order(rpc)).toEqual(['sessions.subscribe', 'sessions.unsubscribe'])
  })

  it('subscribes again after a reconnect, and keeps the order when held again at once', async () => {
    const { rpc, connect } = slowRpc()
    connect()
    const first = retainSessionsSubscription(rpc.asClient())
    await flush()
    await flush()
    act(() => rpc.emit('_hello', {}))
    await flush()
    await flush()
    first()
    const second = retainSessionsSubscription(rpc.asClient())
    await flush()
    await flush()
    await flush()
    const calls = order(rpc)
    expect(calls.slice(0, 2)).toEqual(['sessions.subscribe', 'sessions.subscribe'])
    // Whatever came after, the connection ends subscribed: the last call is a subscribe.
    expect(calls.at(-1)).toBe('sessions.subscribe')
    second()
  })
})
