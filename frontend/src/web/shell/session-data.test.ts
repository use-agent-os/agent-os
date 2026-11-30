import { afterEach, describe, expect, it, vi } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { onSessionsChanged, SESSIONS_CHANGED_THROTTLE_MS } from './session-data'

afterEach(() => vi.useRealTimers())

describe('onSessionsChanged', () => {
  it('runs at once for the first event, then once more for the rest of a burst', () => {
    vi.useFakeTimers()
    const rpc = new FakeRpc()
    const run = vi.fn()
    onSessionsChanged(rpc.asClient(), run)
    rpc.emit('sessions.changed', { key: 'agent:main:subagent:0' })
    expect(run).toHaveBeenCalledTimes(1)
    for (let i = 1; i < 40; i += 1) {
      rpc.emit('sessions.changed', { key: `agent:main:subagent:${i}` })
      vi.advanceTimersByTime(20)
    }
    expect(run).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(SESSIONS_CHANGED_THROTTLE_MS)
    expect(run).toHaveBeenCalledTimes(2)
    // Quiet again: nothing more, and the next event is immediate.
    vi.advanceTimersByTime(SESSIONS_CHANGED_THROTTLE_MS * 3)
    expect(run).toHaveBeenCalledTimes(2)
    rpc.emit('sessions.changed', {})
    expect(run).toHaveBeenCalledTimes(3)
  })

  it('does not run a trailing refetch for a lone event', () => {
    vi.useFakeTimers()
    const rpc = new FakeRpc()
    const run = vi.fn()
    onSessionsChanged(rpc.asClient(), run)
    rpc.emit('sessions.changed', {})
    vi.advanceTimersByTime(SESSIONS_CHANGED_THROTTLE_MS * 2)
    expect(run).toHaveBeenCalledTimes(1)
  })

  it('drops the pending trailing run when it is unsubscribed', () => {
    vi.useFakeTimers()
    const rpc = new FakeRpc()
    const run = vi.fn()
    const off = onSessionsChanged(rpc.asClient(), run)
    rpc.emit('sessions.changed', {})
    rpc.emit('sessions.changed', {})
    expect(run).toHaveBeenCalledTimes(1)
    off()
    vi.advanceTimersByTime(SESSIONS_CHANGED_THROTTLE_MS * 2)
    expect(run).toHaveBeenCalledTimes(1)
    expect(rpc.listenerCount('sessions.changed')).toBe(0)
  })
})
