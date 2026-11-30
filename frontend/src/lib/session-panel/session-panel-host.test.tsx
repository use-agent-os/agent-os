import '@/test/web'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RpcContext } from '@/app/providers'
import { FakeRpc } from '@/test/fake-rpc'
import type { ListedSession } from './session-rows'
import {
  ambientSessionsSubscription,
  EVENT_SETTLE_MS,
  heldSessionsSubscription,
  useSessionChildren,
  type SessionListSource,
  type SessionPanelHost,
  type SessionsSubscription,
} from './use-session-children'

const PARENT = 'agent:main:webchat:parent'
const CHILD = 'agent:main:subagent:c1'

afterEach(() => vi.useRealTimers())

function listSource(over: Partial<SessionListSource> = {}): SessionListSource {
  return {
    rows: [],
    isPending: false,
    failed: false,
    error: null,
    isFetching: false,
    refetch: () => undefined,
    queryKey: ['a-client', 'sessions'],
    ...over,
  }
}

function setup(rpc: FakeRpc, host: SessionPanelHost) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <RpcContext.Provider value={rpc.asClient()}>
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    </RpcContext.Provider>
  )
  const hook = renderHook(
    ({ active, host: h }: { active: boolean; host: SessionPanelHost }) =>
      useSessionChildren(PARENT, active, h),
    { wrapper, initialProps: { active: true, host } },
  )
  return { ...hook, queryClient }
}

const flush = () => act(() => Promise.resolve().then(() => Promise.resolve()))
const subscriptionCalls = (rpc: FakeRpc) =>
  rpc.calls.map((c) => c.method).filter((m) => m.endsWith('subscribe'))

function gateway(): FakeRpc {
  const rpc = new FakeRpc()
  rpc
    .handle('sessions.children', { key: PARENT, children: [], total: 0, has_more: false })
    .handle('sessions.subscribe', null)
    .handle('sessions.unsubscribe', null)
  return rpc
}

describe('the sessions subscription a client passes in', () => {
  it('held (the web console): subscribes while on screen, unsubscribes when it hides', async () => {
    const rpc = gateway()
    const host = { list: listSource(), subscription: heldSessionsSubscription }
    const { rerender } = setup(rpc, host)
    await flush()
    await flush()
    expect(subscriptionCalls(rpc)).toEqual(['sessions.subscribe'])
    rerender({ active: false, host })
    await flush()
    await flush()
    expect(subscriptionCalls(rpc)).toEqual(['sessions.subscribe', 'sessions.unsubscribe'])
  })

  it('ambient (the desktop app): never subscribes and never unsubscribes, yet hears the events', async () => {
    vi.useFakeTimers()
    const rpc = gateway()
    const host = { list: listSource(), subscription: ambientSessionsSubscription }
    const { rerender, unmount } = setup(rpc, host)
    await flush()
    await flush()
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)

    // A child's event (the app's own subscription delivers it) still refreshes the list.
    act(() => rpc.emit('sessions.changed', { key: CHILD, parent_session_key: PARENT }))
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 10))
    expect(rpc.callsTo('sessions.children')).toHaveLength(2)

    // Hidden, shown again, a reconnect, then gone: the app's subscription is not touched.
    rerender({ active: false, host })
    await flush()
    rerender({ active: true, host })
    act(() => rpc.emit('_hello', {}))
    await flush()
    unmount()
    await flush()
    await flush()
    expect(subscriptionCalls(rpc)).toEqual([])
  })

  it('holds the strategy only while the tab is on screen, and lets go exactly once', async () => {
    const rpc = gateway()
    const release = vi.fn()
    const subscription: SessionsSubscription = { retain: vi.fn(() => release) }
    const host = { list: listSource(), subscription }
    const { rerender, unmount } = setup(rpc, host)
    await flush()
    expect(subscription.retain).toHaveBeenCalledTimes(1)
    expect(subscription.retain).toHaveBeenCalledWith(rpc.asClient())
    expect(release).not.toHaveBeenCalled()
    rerender({ active: false, host })
    expect(release).toHaveBeenCalledTimes(1)
    unmount()
    expect(release).toHaveBeenCalledTimes(1)
  })

  it('does not ask a strategy to subscribe on a gateway without sessions.subscribe', async () => {
    const rpc = gateway()
    rpc.methods = ['sessions.children', 'sessions.list']
    const subscription: SessionsSubscription = { retain: vi.fn(() => () => undefined) }
    setup(rpc, { list: listSource(), subscription })
    await flush()
    expect(subscription.retain).not.toHaveBeenCalled()
  })
})

describe("the client's session list, on a gateway without sessions.children", () => {
  const rows: ListedSession[] = [
    { key: CHILD, parent_session_key: PARENT, display_name: 'Survey the docs', created_at: 2 },
    { key: 'agent:main:webchat:other', display_name: 'Unrelated' },
  ]

  it('lists the children from the rows it is given, and never calls sessions.children', async () => {
    const rpc = gateway()
    rpc.methods = ['sessions.list', 'sessions.subscribe']
    const { result } = setup(rpc, {
      list: listSource({ rows }),
      subscription: ambientSessionsSubscription,
    })
    await flush()
    expect(result.current.source).toBe('list')
    expect(result.current.children.map((child) => child.label)).toEqual(['Survey the docs'])
    expect(rpc.callsTo('sessions.children')).toEqual([])
  })

  it("follows the client's list: pending, failed, Retry, and its key on a child event", async () => {
    vi.useFakeTimers()
    const rpc = gateway()
    rpc.methods = ['sessions.list', 'sessions.subscribe']
    const refetch = vi.fn()
    const pending = {
      list: listSource({ isPending: true }),
      subscription: ambientSessionsSubscription,
    }
    const { result, rerender, queryClient } = setup(rpc, pending)
    expect(result.current.phase).toBe('loading')

    const error = new Error('list failed')
    rerender({
      active: true,
      host: { ...pending, list: listSource({ failed: true, error, refetch }) },
    })
    expect(result.current.phase).toBe('error')
    expect(result.current.error).toBe(error)
    act(() => result.current.retry())
    expect(refetch).toHaveBeenCalledTimes(1)

    rerender({ active: true, host: { ...pending, list: listSource({ rows }) } })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    act(() => rpc.emit('sessions.changed', { key: CHILD, parent_session_key: PARENT }))
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 10))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['a-client', 'sessions'] })
  })
})
