import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { coalesce } from './coalesce'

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
