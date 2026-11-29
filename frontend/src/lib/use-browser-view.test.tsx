import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RpcContext } from '@/app/providers'
import { FakeRpc } from '@/test/fake-rpc'
import type { BrowserSnapshot, BrowserStatus } from './browser-view'
import {
  browserPhase,
  browserWatching,
  installCommandOf,
  RUNNING_PHASES,
  SNAPSHOT_BACKOFF_MAX_MS,
  SNAPSHOT_INTERVAL_MS,
  snapshotDelay,
  STATUS_INTERVAL_MS,
  useBrowserView,
  type BrowserPhaseInput,
} from './use-browser-view'

const KEY = 'agent:main:desktop:b1'

const STATUS: BrowserStatus = {
  enabled: true,
  installed: true,
  mode: 'managed',
  running: true,
  attachConfirmed: true,
  canStart: true,
}

const SNAP: BrowserSnapshot = {
  running: true,
  tabs: [{ tabId: 't1', title: 'Example', url: 'https://example.com/', active: true }],
  truncated: false,
  activeTabId: 't1',
  url: 'https://example.com/',
  title: 'Example',
  image: { mime: 'image/jpeg', data: 'AAAA' },
}

function input(patch: {
  sessionKey?: string | null
  advertised?: boolean
  status?: Partial<BrowserStatus> | null
  statusPending?: boolean
  statusError?: unknown
  snapshot?: Partial<BrowserSnapshot> | null
  snapshotError?: unknown
}): BrowserPhaseInput {
  return {
    sessionKey: patch.sessionKey === undefined ? KEY : patch.sessionKey,
    advertised: patch.advertised ?? true,
    status: {
      isPending: patch.statusPending ?? false,
      error: patch.statusError ?? null,
      data: patch.status === null ? undefined : { ...STATUS, ...patch.status },
    },
    snapshot: {
      error: patch.snapshotError ?? null,
      data: patch.snapshot === null ? undefined : { ...SNAP, ...patch.snapshot },
    },
  }
}

describe('browser phase', () => {
  it('walks the ladder in order', () => {
    expect(browserPhase(input({ sessionKey: null, advertised: false }))).toBe('no_session')
    expect(browserPhase(input({ advertised: false }))).toBe('outdated')
    expect(browserPhase(input({ statusPending: true, status: null }))).toBe('loading')
    expect(browserPhase(input({ statusError: { code: 'METHOD_NOT_FOUND' } }))).toBe('outdated')
    expect(browserPhase(input({ status: null, statusError: new Error('boom') }))).toBe('error')
    expect(browserPhase(input({ status: { enabled: false, installed: false } }))).toBe('disabled')
    expect(browserPhase(input({ status: { installed: false } }))).toBe('not_installed')
    expect(browserPhase(input({ status: { attachConfirmed: false } }))).toBe('attach_unconfirmed')
    expect(browserPhase(input({ status: { running: false } }))).toBe('not_running')
  })

  it('tells the running screens apart', () => {
    expect(browserPhase(input({}))).toBe('frame')
    expect(browserPhase(input({ snapshot: { url: 'about:blank' } }))).toBe('blank')
    expect(browserPhase(input({ snapshot: { url: '' } }))).toBe('blank')
    expect(browserPhase(input({ snapshot: { image: null, withheld: 'private' } }))).toBe('withheld')
    expect(browserPhase(input({ snapshot: null, snapshotError: new Error('x') }))).toBe(
      'frame_error',
    )
    expect(browserPhase(input({ snapshot: null }))).toBe('frame_pending')
    expect(browserPhase(input({ snapshot: { image: null } }))).toBe('frame_pending')
    // A picture on screen stays when the next read fails.
    expect(browserPhase(input({ snapshotError: new Error('x') }))).toBe('frame')
    // A snapshot that says the browser went away is not drawn.
    expect(browserPhase(input({ snapshot: { running: false } }))).toBe('frame_pending')
    for (const phase of ['blank', 'frame', 'withheld', 'frame_error', 'frame_pending'] as const) {
      expect(RUNNING_PHASES.has(phase)).toBe(true)
    }
    expect(RUNNING_PHASES.has('not_running')).toBe(false)
  })

  it('keeps a page on screen through a failed status re-read while the browser was running', () => {
    const boom = new Error('timed out')
    // The last status says running and a page is shown: the page stays.
    expect(browserPhase(input({ statusError: boom }))).toBe('frame')
    expect(browserPhase(input({ statusError: boom, snapshotError: boom }))).toBe('frame')
    expect(browserPhase(input({ statusError: boom, snapshot: { url: 'about:blank' } }))).toBe(
      'blank',
    )
    expect(
      browserPhase(input({ statusError: boom, snapshot: { image: null, withheld: 'private' } })),
    ).toBe('withheld')
    // No usable status, or nothing on screen to keep: the error screen.
    expect(browserPhase(input({ status: null, statusError: boom }))).toBe('error')
    expect(browserPhase(input({ status: { running: false }, statusError: boom }))).toBe('error')
    expect(browserPhase(input({ statusError: boom, snapshot: null }))).toBe('error')
    expect(browserPhase(input({ statusError: boom, snapshot: { running: false } }))).toBe('error')
    // An engine that lost the method is still too old.
    expect(browserPhase(input({ statusError: { code: 'METHOD_NOT_FOUND' } }))).toBe('outdated')
  })

  it('watches only an active view of a bound session on a visible page', () => {
    expect(browserWatching({ sessionKey: KEY, active: true, pageVisible: true })).toBe(true)
    expect(browserWatching({ sessionKey: KEY, active: false, pageVisible: true })).toBe(false)
    expect(browserWatching({ sessionKey: KEY, active: true, pageVisible: false })).toBe(false)
    expect(browserWatching({ sessionKey: null, active: true, pageVisible: true })).toBe(false)
  })

  it('waits longer between picture reads while they keep failing, up to a limit', () => {
    expect(snapshotDelay(0)).toBe(SNAPSHOT_INTERVAL_MS)
    expect(snapshotDelay(1)).toBe(SNAPSHOT_INTERVAL_MS * 2)
    expect(snapshotDelay(2)).toBe(SNAPSHOT_INTERVAL_MS * 4)
    expect(snapshotDelay(20)).toBe(SNAPSHOT_BACKOFF_MAX_MS)
  })

  it('reads the install command out of the hint', () => {
    expect(installCommandOf('Install with: npm i -g agent-browser')).toBe('npm i -g agent-browser')
    expect(installCommandOf(undefined)).toBeNull()
  })
})

function setup(
  rpc: FakeRpc,
  props: { sessionKey: string | null; active: boolean },
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } },
  }),
) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <RpcContext.Provider value={rpc.asClient()}>
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    </RpcContext.Provider>
  )
  return renderHook((p: { sessionKey: string | null; active: boolean }) => useBrowserView(p), {
    wrapper,
    initialProps: props,
  })
}

function browserRpc(status: Partial<BrowserStatus> = {}, snapshot: Partial<BrowserSnapshot> = {}) {
  return new FakeRpc()
    .handle('browser.status', { ...STATUS, ...status })
    .handle('browser.snapshot', { ...SNAP, ...snapshot })
    .handle('browser.navigate', { ok: true })
    .handle('browser.history', { ok: true })
    .handle('browser.tabs.select', { ok: true })
    .handle('browser.start', { ...STATUS, running: true })
}

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  document.dispatchEvent(new Event('visibilitychange'))
}

const browserCalls = (rpc: FakeRpc) => rpc.calls.filter((c) => c.method.startsWith('browser.'))

describe('useBrowserView', () => {
  afterEach(() => {
    vi.useRealTimers()
    setVisibility('visible')
  })

  it('makes no request without a session', async () => {
    const rpc = browserRpc()
    const { result } = setup(rpc, { sessionKey: null, active: true })
    expect(result.current.phase).toBe('no_session')
    expect(result.current.watching).toBe(false)
    await act(async () => {})
    expect(browserCalls(rpc)).toEqual([])
  })

  it('makes no request while not active, and starts when it is', async () => {
    const rpc = browserRpc()
    const { result, rerender } = setup(rpc, { sessionKey: KEY, active: false })
    await act(async () => {})
    expect(browserCalls(rpc)).toEqual([])
    expect(result.current.watching).toBe(false)

    rerender({ sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    expect(rpc.callsTo('browser.status')).toEqual([{ sessionKey: KEY }])
    expect(rpc.callsTo('browser.snapshot')).toEqual([{ sessionKey: KEY }])
    expect(result.current.frameSrc).toBe('data:image/jpeg;base64,AAAA')
    expect(result.current.externalUrl).toBe('https://example.com/')
  })

  it('makes no request while the page is hidden', async () => {
    setVisibility('hidden')
    const rpc = browserRpc()
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await act(async () => {})
    expect(browserCalls(rpc)).toEqual([])
    act(() => setVisibility('visible'))
    await waitFor(() => expect(result.current.phase).toBe('frame'))
  })

  it('polls the picture while watched and stops when it is not', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const rpc = browserRpc()
    const { result, rerender } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    const before = rpc.callsTo('browser.snapshot').length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_INTERVAL_MS)
    })
    expect(rpc.callsTo('browser.snapshot').length).toBe(before + 1)

    rerender({ sessionKey: KEY, active: false })
    const paused = browserCalls(rpc).length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_INTERVAL_MS * 5)
    })
    expect(browserCalls(rpc).length).toBe(paused)
    expect(result.current.watching).toBe(false)
  })

  it('checks a stopped browser for a start every few seconds, and never reads its picture', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const rpc = browserRpc({ running: false })
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('not_running'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(STATUS_INTERVAL_MS)
    })
    expect(rpc.callsTo('browser.status').length).toBe(2)
    expect(rpc.callsTo('browser.snapshot')).toEqual([])
  })

  it('reads the status again when a picture fails, and follows it off the frame', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let status: Partial<BrowserStatus> = {}
    let snapshot: () => unknown = () => ({ ...SNAP, url: 'about:blank', image: null })
    const rpc = new FakeRpc()
      .handle('browser.status', () => ({ ...STATUS, ...status }))
      .handle('browser.snapshot', () => snapshot())
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('blank'))
    expect(rpc.callsTo('browser.status')).toHaveLength(1)

    // The gateway comes back with the browser turned off.
    status = { enabled: false, running: false }
    snapshot = () => {
      throw Object.assign(new Error('browser unavailable'), { code: 'UNAVAILABLE' })
    }
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_INTERVAL_MS)
    })
    await waitFor(() => expect(result.current.phase).toBe('disabled'))
    expect(rpc.callsTo('browser.status').length).toBeGreaterThanOrEqual(2)
    const snapshots = rpc.callsTo('browser.snapshot').length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_INTERVAL_MS * 10)
    })
    expect(rpc.callsTo('browser.snapshot').length).toBe(snapshots)
  })

  it('backs off a picture that keeps failing while the browser says it runs', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let failing = false
    const rpc = new FakeRpc().handle('browser.status', STATUS).handle('browser.snapshot', () => {
      if (failing) throw new Error('page crashed')
      return SNAP
    })
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    failing = true
    const before = rpc.callsTo('browser.snapshot').length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000)
    })
    const tries = rpc.callsTo('browser.snapshot').length - before
    // Every 2 s would be 30 reads in a minute.
    expect(tries).toBeGreaterThan(0)
    expect(tries).toBeLessThanOrEqual(8)
    expect(result.current.phase).toBe('frame')
    expect(result.current.refreshError).toBe('page crashed')

    // Once a read lands, the regular pace is back.
    failing = false
    act(() => result.current.refresh())
    await waitFor(() => expect(result.current.refreshError).toBeNull())
    const after = rpc.callsTo('browser.snapshot').length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_INTERVAL_MS * 3)
    })
    expect(rpc.callsTo('browser.snapshot').length).toBe(after + 3)
  })

  it('keeps the page, not updating, when the status re-read after a failed picture fails too', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let hung = false
    const rpc = new FakeRpc()
      .handle('browser.status', () => {
        if (hung) throw new Error('status timed out')
        return STATUS
      })
      .handle('browser.snapshot', () => {
        if (hung) throw new Error('snapshot timed out')
        return SNAP
      })
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    const statusReads = rpc.callsTo('browser.status').length

    // The engine hangs on a navigation: the picture fails, then its status re-read.
    hung = true
    const before = rpc.callsTo('browser.snapshot').length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000)
    })
    expect(rpc.callsTo('browser.status').length).toBeGreaterThan(statusReads)
    expect(result.current.statusError).toBe('status timed out')
    expect(result.current.phase).toBe('frame')
    expect(result.current.frameSrc).toBe('data:image/jpeg;base64,AAAA')
    expect(result.current.refreshError).toBe('snapshot timed out')
    // Still trying, at the backed-off pace (every 2 s would be 30 reads).
    const tries = rpc.callsTo('browser.snapshot').length - before
    expect(tries).toBeGreaterThan(1)
    expect(tries).toBeLessThanOrEqual(8)

    // The engine answers again: the next picture lands and the page is live.
    hung = false
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_BACKOFF_MAX_MS)
    })
    await waitFor(() => expect(result.current.refreshError).toBeNull())
    expect(result.current.phase).toBe('frame')
  })

  it('keeps a failing picture’s backoff while the view is away a moment, and drops it with the query', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const rpc = new FakeRpc().handle('browser.status', STATUS).handle('browser.snapshot', () => {
      throw new Error('page crashed')
    })
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } },
    })
    const snapshots = () => rpc.callsTo('browser.snapshot').length
    const first = setup(rpc, { sessionKey: KEY, active: true }, client)
    await waitFor(() => expect(first.result.current.refreshError).toBe('page crashed'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000)
    })
    first.unmount()

    // Back a moment later: the next read fails too, and the slow pace holds.
    const back = setup(rpc, { sessionKey: KEY, active: true }, client)
    const before = snapshots()
    await waitFor(() => expect(snapshots()).toBe(before + 1))
    await waitFor(() => expect(back.result.current.refreshError).toBe('page crashed'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_INTERVAL_MS * 2 + 100)
    })
    expect(snapshots()).toBe(before + 1)
    back.unmount()

    // Away long enough for the query to be collected: its count goes with it.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5 * 60_000 + 1_000)
    })
    expect(client.getQueryCache().find({ queryKey: ['browser-view', KEY, 'snapshot'] })).toBe(
      undefined,
    )
    const later = setup(rpc, { sessionKey: KEY, active: true }, client)
    const start = snapshots()
    await waitFor(() => expect(snapshots()).toBe(start + 1))
    await waitFor(() => expect(later.result.current.refreshError).toBe('page crashed'))
    // One failure in a row: the next read comes after twice the interval.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_INTERVAL_MS * 2 + 100)
    })
    expect(snapshots()).toBe(start + 2)
  })

  it('says when the latest picture arrived, also when its bytes did not change', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const rpc = browserRpc()
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    const first = result.current.snapshotAt
    expect(first).not.toBeNull()
    const src = result.current.frameSrc
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SNAPSHOT_INTERVAL_MS)
    })
    await waitFor(() => expect(result.current.snapshotAt).toBeGreaterThan(first!))
    expect(result.current.frameSrc).toBe(src)
  })

  it('degrades on a gateway without the browser view, without a request', async () => {
    const rpc = browserRpc()
    rpc.methods = ['health', 'workspace.files.list']
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await act(async () => {})
    expect(result.current.phase).toBe('outdated')
    expect(browserCalls(rpc)).toEqual([])
  })

  it('reports an engine that is not installed, with its command', async () => {
    const rpc = browserRpc({
      installed: false,
      installHint: 'Install with: npm i -g agent-browser',
    })
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('not_installed'))
    expect(result.current.installCommand).toBe('npm i -g agent-browser')
  })

  it('starts a browser and shows its page', async () => {
    const rpc = browserRpc({ running: false })
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('not_running'))
    act(() => result.current.start())
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    expect(rpc.callsTo('browser.start')).toEqual([{ sessionKey: KEY }])
  })

  it('shows a failed start in place', async () => {
    const rpc = browserRpc({ running: false }).handle('browser.start', () => {
      throw new Error('no display')
    })
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('not_running'))
    act(() => result.current.start())
    await waitFor(() => expect(result.current.startError).toBe('no display'))
    expect(result.current.phase).toBe('not_running')
  })

  it('navigates through the address field, and refuses what is not an address', async () => {
    const rpc = browserRpc()
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    expect(result.current.address.value).toBe('https://example.com/')

    act(() => result.current.address.change('file:///etc/hosts'))
    expect(result.current.address.value).toBe('file:///etc/hosts')
    let sent = true
    act(() => {
      sent = result.current.address.submit()
    })
    expect(sent).toBe(false)
    expect(result.current.address.invalid).toBe(true)
    expect(result.current.address.dirty).toBe(true)
    expect(rpc.callsTo('browser.navigate')).toEqual([])

    act(() => result.current.address.revert())
    expect(result.current.address).toMatchObject({
      value: 'https://example.com/',
      invalid: false,
      dirty: false,
    })

    act(() => result.current.address.change('example.org'))
    act(() => {
      sent = result.current.address.submit()
    })
    expect(sent).toBe(true)
    await waitFor(() =>
      expect(rpc.callsTo('browser.navigate')).toEqual([
        { sessionKey: KEY, url: 'https://example.org/' },
      ]),
    )
    expect(result.current.address.dirty).toBe(false)
  })

  it('drops a draft that equals the address when the field is left', async () => {
    const rpc = browserRpc()
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    act(() => result.current.address.change('https://example.com/'))
    expect(result.current.address.dirty).toBe(true)
    act(() => result.current.address.blur())
    expect(result.current.address.dirty).toBe(false)
  })

  it('sends history steps and tab switches, then reads the picture again', async () => {
    const rpc = browserRpc()
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    const reads = rpc.callsTo('browser.snapshot').length
    act(() => result.current.history('back'))
    await waitFor(() =>
      expect(rpc.callsTo('browser.history')).toEqual([{ sessionKey: KEY, action: 'back' }]),
    )
    act(() => result.current.selectTab('t2'))
    await waitFor(() =>
      expect(rpc.callsTo('browser.tabs.select')).toEqual([{ sessionKey: KEY, tabId: 't2' }]),
    )
    await waitFor(() => expect(rpc.callsTo('browser.snapshot').length).toBeGreaterThan(reads + 1))
  })

  it('names a refused action by kind', async () => {
    const rpc = browserRpc().handle('browser.navigate', () => {
      throw Object.assign(new Error('Blocked by the allowlist'), {
        details: { code: 'browser.blocked' },
      })
    })
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    act(() => {
      result.current.navigate('https://blocked.example')
    })
    await waitFor(() =>
      expect(result.current.actionError).toEqual({
        kind: 'blocked',
        message: 'Blocked by the allowlist',
      }),
    )
    // The page stays.
    expect(result.current.phase).toBe('frame')
  })

  it('returns to "not running" when a snapshot says the browser went away', async () => {
    let running = true
    const rpc = new FakeRpc()
      .handle('browser.status', () => ({ ...STATUS, running }))
      .handle('browser.snapshot', () => ({ ...SNAP, running }))
    const { result } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    running = false
    act(() => result.current.refresh())
    await waitFor(() => expect(result.current.phase).toBe('not_running'))
  })

  it('keeps a start pending for its own session across a session switch', async () => {
    const other = 'agent:main:desktop:other'
    const release: Record<string, () => void> = {}
    const rpc = browserRpc({ running: false }).handle(
      'browser.start',
      (p: Record<string, unknown>) =>
        new Promise((resolve) => {
          release[String(p.sessionKey)] = () => resolve({ ...STATUS, running: true })
        }),
    )
    const { result, rerender } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('not_running'))
    act(() => result.current.start())
    await waitFor(() => expect(result.current.starting).toBe(true))

    rerender({ sessionKey: other, active: true })
    await waitFor(() => expect(result.current.phase).toBe('not_running'))
    expect(result.current.starting).toBe(false)
    act(() => result.current.start())
    await waitFor(() => expect(result.current.starting).toBe(true))

    // Back on the first session while both starts are still in flight.
    rerender({ sessionKey: KEY, active: true })
    expect(result.current.starting).toBe(true)
    await act(async () => {
      release[other]?.()
      await Promise.resolve()
    })
    expect(result.current.starting).toBe(true)
    await act(async () => {
      release[KEY]?.()
      await Promise.resolve()
    })
    await waitFor(() => expect(result.current.starting).toBe(false))
  })

  it('keeps one session’s failed action when another session’s request fails later', async () => {
    const other = 'agent:main:desktop:other'
    const fail: Record<string, () => void> = {}
    const rpc = browserRpc().handle(
      'browser.navigate',
      (p: Record<string, unknown>) =>
        new Promise((_resolve, reject) => {
          fail[String(p.sessionKey)] = () => reject(new Error(`failed for ${String(p.sessionKey)}`))
        }),
    )
    const { result, rerender } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    act(() => {
      result.current.navigate('https://a.example')
    })
    await waitFor(() => expect(result.current.actionPending).toBe(true))

    rerender({ sessionKey: other, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    expect(result.current.actionPending).toBe(false)
    act(() => {
      result.current.navigate('https://b.example')
    })
    await waitFor(() => expect(fail[other]).toBeDefined())
    await act(async () => {
      fail[other]?.()
      await Promise.resolve()
    })
    await waitFor(() => expect(result.current.actionError?.message).toBe(`failed for ${other}`))

    // The first session's request fails afterwards: this session's error stays.
    await act(async () => {
      fail[KEY]?.()
      await Promise.resolve()
    })
    expect(result.current.actionError?.message).toBe(`failed for ${other}`)
    rerender({ sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.actionError?.message).toBe(`failed for ${KEY}`))
  })

  it('shows a failed action and a failed start to a view mounted again for that session', async () => {
    // A console may mount one view per session: the view that sent a request
    // can be gone when it settles, and the next view of the session shows it.
    const fail: Record<string, () => void> = {}
    const rpc = browserRpc()
      .handle(
        'browser.navigate',
        () =>
          new Promise((_resolve, reject) => {
            fail.navigate = () => reject(new Error('navigation timed out'))
          }),
      )
      .handle(
        'browser.start',
        () =>
          new Promise((_resolve, reject) => {
            fail.start = () => reject(new Error('no display'))
          }),
      )
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } },
    })
    const first = setup(rpc, { sessionKey: KEY, active: true }, client)
    await waitFor(() => expect(first.result.current.phase).toBe('frame'))
    act(() => {
      first.result.current.navigate('https://a.example')
      first.result.current.start()
    })
    await waitFor(() => expect(fail.navigate && fail.start).toBeDefined())
    first.unmount()
    await act(async () => {
      fail.navigate?.()
      fail.start?.()
      await Promise.resolve()
    })

    const again = setup(rpc, { sessionKey: KEY, active: true }, client)
    await waitFor(() =>
      expect(again.result.current.actionError).toEqual({
        kind: 'failed',
        message: 'navigation timed out',
      }),
    )
    expect(again.result.current.startError).toBe('no display')
    expect(again.result.current.actionPending).toBe(false)
    // One object per failure, so a view can tell a dismissed one apart.
    const seen = again.result.current.actionError
    again.rerender({ sessionKey: KEY, active: true })
    expect(again.result.current.actionError).toBe(seen)
    // Another session's view sees none of it.
    const other = setup(rpc, { sessionKey: 'agent:main:desktop:other', active: true }, client)
    await waitFor(() => expect(other.result.current.phase).toBe('frame'))
    expect(other.result.current.actionError).toBeNull()
    expect(other.result.current.startError).toBeNull()
  })

  it('never shows one session’s page for another', async () => {
    const rpc = new FakeRpc()
      .handle('browser.status', (p: Record<string, unknown>) => ({
        ...STATUS,
        running: p.sessionKey === KEY,
      }))
      .handle('browser.snapshot', SNAP)
    const { result, rerender } = setup(rpc, { sessionKey: KEY, active: true })
    await waitFor(() => expect(result.current.phase).toBe('frame'))
    rerender({ sessionKey: 'agent:main:desktop:other', active: true })
    expect(result.current.snapshot).toBeUndefined()
    await waitFor(() => expect(result.current.phase).toBe('not_running'))
    expect(result.current.frameSrc).toBeNull()
  })
})
