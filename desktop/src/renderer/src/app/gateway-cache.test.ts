import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { clearGatewayLists, clearGitHubWork } from '~/app/gateway-cache'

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
    expect(fetchSessions).not.toHaveBeenCalled()
    unsubscribe()
  })

  it("leaves a session's own queries under the sessions prefix alone", () => {
    const qc = client()
    qc.setQueryData(['sessions'], { sessions: [] })
    qc.setQueryData(['sessions', 'deleted', 'agent:main:a'], true)

    clearGatewayLists(qc)

    expect(qc.getQueryData(['sessions', 'deleted', 'agent:main:a'])).toBe(true)
  })
})

describe('clearGitHubWork', () => {
  it('drops every answer about GitHub work without asking for it again', async () => {
    const qc = client()
    const read = vi.fn(async () => ({ rows: ['new'] }))
    qc.setQueryData(['github-work', 'tickets', 'running'], { rows: ['old'] })
    const observer = new QueryObserver(qc, {
      queryKey: ['github-work', 'tickets', 'running'],
      queryFn: read,
      staleTime: Infinity,
    })
    const seen: unknown[] = []
    const unsubscribe = observer.subscribe((result) => seen.push(result.data))
    qc.setQueryData(['github-work-patch', 't7'], 'lines')
    qc.setQueryData(['sessions'], { sessions: [] })

    // On screen, so `resetQueries` would send a request at once, to whoever answers next.
    clearGitHubWork(qc)
    await new Promise((done) => setTimeout(done))

    expect(observer.getCurrentResult().data).toBeUndefined()
    expect(seen.at(-1)).toBeUndefined()
    expect(read).not.toHaveBeenCalled()
    expect(qc.getQueryData(['github-work-patch', 't7'])).toBeUndefined()
    expect(qc.getQueryData(['sessions'])).toEqual({ sessions: [] })
    unsubscribe()
  })

  it('is part of what goes when the gateway stops', () => {
    const qc = client()
    qc.setQueryData(['github-work', 'status'], { state: 'ready' })
    clearGatewayLists(qc)
    expect(qc.getQueryData(['github-work', 'status'])).toBeUndefined()
  })
})
