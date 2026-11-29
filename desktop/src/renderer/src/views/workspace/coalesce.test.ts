import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { coalesce, coalesceByKey } from './coalesce'

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

describe('coalesce', () => {
  it('runs the first call at once and folds a burst into one run at the end of the window', () => {
    const fn = vi.fn()
    const c = coalesce(fn, 500)
    c.call()
    expect(fn).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(100)
    c.call()
    c.call()
    c.call()
    expect(fn).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(399)
    expect(fn).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(1)
    expect(fn).toHaveBeenCalledTimes(2)
  })

  it('never runs twice inside one window', () => {
    const runs: number[] = []
    const c = coalesce(() => runs.push(Date.now()), 500)
    const start = Date.now()
    for (let t = 0; t < 2000; t += 50) {
      c.call()
      vi.advanceTimersByTime(50)
    }
    // 2 s of calls every 50 ms: the first at once, then one per 500 ms, the
    // last one carrying the calls of the final window.
    expect(runs.map((at) => at - start)).toEqual([0, 500, 1000, 1500, 2000])
  })

  it('runs at once again after a quiet window, and cancel drops a pending run', () => {
    const fn = vi.fn()
    const c = coalesce(fn, 500)
    c.call()
    vi.advanceTimersByTime(600)
    c.call()
    expect(fn).toHaveBeenCalledTimes(2)
    c.call()
    c.cancel()
    vi.advanceTimersByTime(1000)
    expect(fn).toHaveBeenCalledTimes(2)
  })
})

describe('coalesce flush', () => {
  it('runs a pending run at once and nothing when none is pending', () => {
    const fn = vi.fn()
    const c = coalesce(fn, 500)
    c.flush()
    expect(fn).not.toHaveBeenCalled()
    c.call()
    c.call()
    c.flush()
    expect(fn).toHaveBeenCalledTimes(2)
    vi.advanceTimersByTime(1000)
    expect(fn).toHaveBeenCalledTimes(2)
  })
})

describe('coalesceByKey', () => {
  it('keeps one window per key, and a queued run with the key it was queued for', () => {
    const runs: string[] = []
    const c = coalesceByKey((key) => runs.push(key), 500)
    c.call('research')
    vi.advanceTimersByTime(100)
    c.call('research')
    // Another key does not wait on research's window, nor take its queued run.
    c.call('ops')
    expect(runs).toEqual(['research', 'ops'])
    vi.advanceTimersByTime(400)
    expect(runs).toEqual(['research', 'ops', 'research'])
  })

  it('flushes every pending key', () => {
    const runs: string[] = []
    const c = coalesceByKey((key) => runs.push(key), 500)
    c.call('a')
    c.call('a')
    c.call('b')
    c.call('b')
    c.flush()
    expect(runs.sort()).toEqual(['a', 'a', 'b', 'b'])
  })
})
