import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useSlow } from './use-slow'

beforeEach(() => void vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

it('is slow after ten seconds, and starts over with the next request', () => {
  const { result, rerender } = renderHook(({ busy }) => useSlow(busy), {
    initialProps: { busy: false },
  })
  const pass = (ms: number) => act(() => void vi.advanceTimersByTime(ms))
  pass(60_000)
  expect(result.current).toBe(false)
  for (const request of ['the first', 'the next']) {
    rerender({ busy: true })
    expect(result.current, request).toBe(false)
    pass(9_999)
    expect(result.current, request).toBe(false)
    pass(1)
    expect(result.current, request).toBe(true)
    rerender({ busy: false })
    expect(result.current, request).toBe(false)
  }
})
