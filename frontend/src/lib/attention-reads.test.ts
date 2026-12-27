import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  noteRead,
  noteReadError,
  onAttentionRefresh,
  readState,
  refreshAttention,
  useAttentionReads,
} from './attention-reads'

const state = (connectedAt: number | null) =>
  readState(useAttentionReads.getState().pairing, connectedAt)

beforeEach(() => useAttentionReads.setState({}, true))

describe('attention reads', () => {
  it('is pending until a read that started on this connection has ended', () => {
    expect(state(null)).toBe('pending')
    noteRead('pairing', 100)
    expect(state(100)).toBe('answered')
    // A reconnect: what was read before it no longer counts.
    expect(state(101)).toBe('pending')
    noteRead('pairing', 102)
    expect(state(101)).toBe('answered')
  })

  it('keeps the latest started read when an older one ends after it', () => {
    noteRead('pairing', 200)
    noteRead('pairing', 150, true)
    expect(state(100)).toBe('answered')
    noteRead('pairing', 201, true)
    expect(state(100)).toBe('failed')
  })

  it('counts a list the gateway does not have as answered, any other error as failed', () => {
    for (const [code, expected] of [
      ['METHOD_NOT_FOUND', 'answered'],
      ['trading.disabled', 'answered'],
      ['UNAVAILABLE', 'failed'],
      ['setup.operator_required', 'failed'],
      [undefined, 'failed'],
    ] as const) {
      useAttentionReads.setState({}, true)
      noteReadError('pairing', 1, { code })
      expect(state(0), String(code)).toBe(expected)
    }
  })

  it('refreshes through the latest registration of each source', () => {
    const [first, second, other] = [vi.fn(), vi.fn(), vi.fn()]
    const offFirst = onAttentionRefresh('pairing', first)
    const offSecond = onAttentionRefresh('pairing', second)
    const offOther = onAttentionRefresh('mcp', other)
    offFirst() // replaced already: must not remove its successor
    refreshAttention()
    expect(first).not.toHaveBeenCalled()
    expect(second).toHaveBeenCalledTimes(1)
    expect(other).toHaveBeenCalledTimes(1)
    offSecond()
    offOther()
    refreshAttention()
    expect(second).toHaveBeenCalledTimes(1)
  })
})
