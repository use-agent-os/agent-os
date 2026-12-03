import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { clearGatewayLists } from '~/app/gateway-cache'

const clients: QueryClient[] = []

function client(): QueryClient {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  clients.push(qc)
  return qc
}

afterEach(() => {
  clients.splice(0).forEach((qc) => qc.clear())
})

describe('clearGatewayLists', () => {
  it('empties the sidebar lists a disabled (disconnected) query still holds', async () => {
    const qc = client()
    qc.setQueryData(['sessions'], { sessions: [{ key: 'agent:main:a' }] })
    qc.setQueryData(['projects'], { projects: [{ id: 'p1', name: 'AgentOS Dev Team' }] })

    // What the sidebar hooks look like once the gateway stops: the query is
    // disabled, so nothing would refetch or drop its data on its own.
    const fetchSessions = vi.fn(async () => ({ sessions: [] }))
    const observer = new QueryObserver(qc, {
      queryKey: ['sessions'],
      queryFn: fetchSessions,
      enabled: false,
    })
    const seen: unknown[] = []
    const unsubscribe = observer.subscribe((result) => seen.push(result.data))
    expect(observer.getCurrentResult().data).toEqual({ sessions: [{ key: 'agent:main:a' }] })

    clearGatewayLists(qc)
    await Promise.resolve()

    expect(observer.getCurrentResult().data).toBeUndefined()
    expect(seen.at(-1)).toBeUndefined()
    expect(qc.getQueryData(['projects'])).toBeUndefined()
    expect(fetchSessions).not.toHaveBeenCalled()
    unsubscribe()
  })

  it("leaves a session's own queries under the sessions prefix alone", () => {
    const qc = client()
    qc.setQueryData(['sessions'], { sessions: [] })
    qc.setQueryData(['sessions', 'deleted', 'agent:main:a'], true)
    qc.setQueryData(['projects', 'list', 'owners'], ['main'])

    clearGatewayLists(qc)

    expect(qc.getQueryData(['sessions', 'deleted', 'agent:main:a'])).toBe(true)
    expect(qc.getQueryData(['projects', 'list', 'owners'])).toEqual(['main'])
  })
})
