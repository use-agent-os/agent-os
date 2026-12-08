// @vitest-environment node
import { EventEmitter } from 'node:events'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { APP_UPDATE_CHECK_INTERVAL_MS } from '@shared/updates'
import { startAutoCheck } from './auto-check'

describe('startAutoCheck', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  function harness(check = vi.fn(async () => {})) {
    const focusListeners = new Set<() => void>()
    const stop = startAutoCheck({
      check,
      onFocus: (listener) => {
        focusListeners.add(listener)
        return () => focusListeners.delete(listener)
      },
      initialDelayMs: 1000,
      intervalMs: 10_000,
      focusDebounceMs: 3000,
    })
    const focus = () => focusListeners.forEach((fn) => fn())
    return { check, stop, focus, focusListeners }
  }

  it('checks after the launch delay, then on every tick', async () => {
    const { check, stop } = harness()
    expect(check).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1000)
    expect(check).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(20_000)
    expect(check).toHaveBeenCalledTimes(3)
    stop()
    await vi.advanceTimersByTimeAsync(50_000)
    expect(check).toHaveBeenCalledTimes(3)
  })

  it('checks on focus, but not twice within the debounce window', async () => {
    const { check, focus } = harness()
    focus()
    expect(check).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(500)
    focus()
    expect(check).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(3000)
    focus()
    expect(check).toHaveBeenCalledTimes(2)
  })

  it('never overlaps two checks and survives a rejected one', async () => {
    let release: () => void = () => {}
    const check = vi
      .fn<() => Promise<void>>()
      .mockImplementationOnce(() => new Promise<void>((resolve) => (release = resolve)))
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue(undefined)
    const { focus, stop } = harness(check)
    await vi.advanceTimersByTimeAsync(1000)
    expect(check).toHaveBeenCalledTimes(1)
    // A tick while the first check is still in flight is dropped.
    await vi.advanceTimersByTimeAsync(10_000)
    expect(check).toHaveBeenCalledTimes(1)
    release()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(check).toHaveBeenCalledTimes(2)
    // The rejection is swallowed; the scheduler keeps going.
    await vi.advanceTimersByTimeAsync(10_000)
    expect(check).toHaveBeenCalledTimes(3)
    stop()
    focus()
    expect(check).toHaveBeenCalledTimes(3)
  })

  it('by default checks 15 s after launch, on focus at most once a minute, and hourly', async () => {
    expect(APP_UPDATE_CHECK_INTERVAL_MS).toBe(60 * 60 * 1000)
    const check = vi.fn(async () => {})
    const focusListeners = new Set<() => void>()
    const stop = startAutoCheck({
      check,
      onFocus: (listener) => {
        focusListeners.add(listener)
        return () => focusListeners.delete(listener)
      },
    })
    const focus = () => focusListeners.forEach((fn) => fn())
    await vi.advanceTimersByTimeAsync(15_000)
    expect(check).toHaveBeenCalledTimes(1)
    // Focus 59 s after that check collapses into it; at 60 s it checks again.
    await vi.advanceTimersByTimeAsync(59_000)
    focus()
    expect(check).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1_000)
    focus()
    expect(check).toHaveBeenCalledTimes(2)
    // An idle hour: no tick until 60 minutes after launch.
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000 - 75_000 - 1)
    expect(check).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1)
    expect(check).toHaveBeenCalledTimes(3)
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000)
    expect(check).toHaveBeenCalledTimes(4)
    stop()
  })

  it('checks on wake from sleep through the focus debounce, once for a wake that also focuses', async () => {
    const check = vi.fn(async () => {})
    const powerMonitor = new EventEmitter()
    const focusListeners = new Set<() => void>()
    const stop = startAutoCheck({
      check,
      onFocus: (listener) => {
        focusListeners.add(listener)
        return () => focusListeners.delete(listener)
      },
      onResume: (listener) => {
        powerMonitor.on('resume', listener)
        return () => powerMonitor.removeListener('resume', listener)
      },
    })
    await vi.advanceTimersByTimeAsync(15_000)
    expect(check).toHaveBeenCalledTimes(1)
    // Woken 30 s after the launch check: inside the debounce, nothing.
    await vi.advanceTimersByTimeAsync(30_000)
    powerMonitor.emit('resume')
    expect(check).toHaveBeenCalledTimes(1)
    // A wake long before the hourly tick checks at once.
    await vi.advanceTimersByTimeAsync(20 * 60 * 1000)
    powerMonitor.emit('resume')
    expect(check).toHaveBeenCalledTimes(2)
    // The window regaining focus right after that wake does not check again.
    focusListeners.forEach((fn) => fn())
    expect(check).toHaveBeenCalledTimes(2)
    stop()
    expect(powerMonitor.listenerCount('resume')).toBe(0)
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000)
    powerMonitor.emit('resume')
    expect(check).toHaveBeenCalledTimes(2)
  })

  it('unsubscribes from focus on stop', () => {
    const { stop, focusListeners } = harness()
    expect(focusListeners.size).toBe(1)
    stop()
    expect(focusListeners.size).toBe(0)
  })
})
