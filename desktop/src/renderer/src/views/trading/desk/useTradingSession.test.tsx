import { act, renderHook } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useOperatorStanding } from '@/lib/operator-standing'
import { useTradingSession } from './useTradingSession'

const rpcCall = vi.fn()
vi.mock('@/app/providers', () => ({
  useRpc: () => ({ call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }),
}))

function wrapper({ children }: { children: ReactNode }) {
  return <MemoryRouter>{children}</MemoryRouter>
}

async function flush() {
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
  })
}

describe('useTradingSession agent registry write', () => {
  const writes = () =>
    rpcCall.mock.calls.map(([m]) => m).filter((m) => String(m).startsWith('agents.'))

  beforeEach(() => {
    localStorage.clear() // no version stamp: the desk wants to write its agent
    rpcCall.mockReset()
    rpcCall.mockImplementation(async (method: string) =>
      method === 'agents.list' ? { agents: [] } : {},
    )
  })
  afterEach(() => {
    useOperatorStanding.setState({ known: false, proved: false, via: null, presented: false })
  })

  it('leaves the registry alone when this app is not the gateway’s operator', async () => {
    useOperatorStanding.setState({ known: true, proved: false, via: 'unbound', presented: false })
    renderHook(() => useTradingSession(), { wrapper })
    await flush()
    expect(writes()).toEqual([])
  })

  it('writes it when this app is the operator', async () => {
    useOperatorStanding.setState({ known: true, proved: true, via: null, presented: true })
    renderHook(() => useTradingSession(), { wrapper })
    await flush()
    await flush()
    expect(writes()).toContain('agents.create')
  })
})
