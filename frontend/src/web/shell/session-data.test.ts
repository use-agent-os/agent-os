import { afterEach, describe, expect, it, vi } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { onSessionsChanged, SESSIONS_CHANGED_THROTTLE_MS } from './session-data'

afterEach(() => vi.useRealTimers())

describe('onSessionsChanged', () => {
  it('runs once for a burst of events, a moment after the first', () => {
    vi.useFakeTimers()
    const rpc = new FakeRpc()
    const run = vi.fn()
    onSessionsChanged(rpc.asClient(), run)
    for (let i = 0; i < 40; i += 1) {
      rpc.emit('sessions.changed', { key: `agent:main:subagent:${i}` })
      vi.advanceTimersByTime(20)
    }
    expect(run).not.toHaveBeenCalled()
    vi.advanceTimersByTime(SESSIONS_CHANGED_THROTTLE_MS)
    expect(run).toHaveBeenCalledTimes(1)
    // The next event starts a new window.
    rpc.emit('sessions.changed', {})
    vi.advanceTimersByTime(SESSIONS_CHANGED_THROTTLE_MS)
    expect(run).toHaveBeenCalledTimes(2)
  })

  it('drops a pending run when it is unsubscribed', () => {
    vi.useFakeTimers()
    const rpc = new FakeRpc()
    const run = vi.fn()
    const off = onSessionsChanged(rpc.asClient(), run)
    rpc.emit('sessions.changed', {})
    off()
    vi.advanceTimersByTime(SESSIONS_CHANGED_THROTTLE_MS * 2)
    expect(run).not.toHaveBeenCalled()
    expect(rpc.listenerCount('sessions.changed')).toBe(0)
  })
})
