// The reader of the waiting GitHub tickets does not load (a redeploy while the tab is
// open): that is a read that failed, not a list that is on its way, and not an empty one.
import '@/test/web'
import { act, render, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { AppProviders } from '@/app/providers'
import { readState, refreshAttention, useAttentionReads } from '@/lib/attention-reads'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import type { FakeRpc } from '@/test/fake-rpc'
import { shellRpc } from '@/test/web-shell'

const socket = vi.hoisted(() => ({ rpc: null as unknown, loads: 0 }))
vi.mock('@/lib/ws-rpc', async (original) => ({
  ...(await original<typeof import('@/lib/ws-rpc')>()),
  WsRpcClient: class {
    constructor() {
      return socket.rpc as object
    }
  },
}))
vi.mock('@/lib/waiting-tickets-sync', () => {
  socket.loads++
  throw new Error('Failed to fetch dynamically imported module')
})

let rpc: FakeRpc
beforeEach(() => {
  useAttentionReads.setState({}, true)
  rpc = shellRpc()
  rpc.state = 'disconnected'
  Object.assign(rpc, { setRequestSigner: () => {} })
  socket.rpc = rpc
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })),
  )
})
afterEach(() => vi.unstubAllGlobals())

it('counts as a failed read, and Refresh tries to load it again', async () => {
  const { unmount } = render(<AppProviders>{null}</AppProviders>)
  await act(async () => {
    rpc.setState('connected')
    rpc.emit('_hello', { protocol: 3, features: {} })
  })
  const state = () =>
    readState(useAttentionReads.getState().github, useRuntimeSignals.getState().connectedAt)
  await waitFor(() => expect(state()).toBe('failed'))
  const before = socket.loads
  await act(async () => refreshAttention())
  await waitFor(() => expect(socket.loads).toBeGreaterThan(before))
  expect(state()).toBe('failed')
  unmount()
})
