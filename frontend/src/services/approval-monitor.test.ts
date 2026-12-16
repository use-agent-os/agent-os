import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { toast } from 'sonner'
import { bindGatewaySocket } from '@/lib/api-origin'
import { expectDeviceSession, storeDeviceSession } from '@/lib/credentials'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import {
  ApprovalMonitor,
  ELEVATED_MODE_KEY,
  ELEVATED_MODE_VERSION_KEY,
  approvalCommand,
  approvalDetail,
  approvalFromEvent,
  approvalMeta,
  approvalsResolveUrl,
  approvalsSettingsUrl,
  approvalsUrl,
  canAlwaysAllow,
  canBypass,
  isApprovalBypassMode,
  readBrowserElevated,
  browserPermissionChoice,
  configuredPermissionMode,
  elevatedForPermissionMode,
  permissionModeOf,
  permissionSourceHint,
  setBrowserPermissionChoice,
  saveApprovalMode,
  setBrowserElevated,
  useApprovalSurface,
  useApprovals,
  type Approval,
  type ApprovalEventSource,
} from './approval-monitor'

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    warning: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}))

function okResponse(body: unknown, ok = true, status = 200) {
  return {
    ok,
    status,
    json: async () => body,
  } as Response
}

function resetStore() {
  useApprovals.setState({ pending: [], count: 0, mode: 'prompt' })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((r) => {
    resolve = r
  })
  return { promise, resolve }
}

type Handler = (...args: unknown[]) => void

// A stand-in for WsRpcClient: records subscriptions and lets a test push
// frames and connection-state transitions the way the real client emits them.
function fakeRpc(state: string = 'disconnected') {
  const handlers = new Map<string, Set<Handler>>()
  const rpc = {
    state,
    on(event: string, handler: Handler): () => void {
      if (!handlers.has(event)) handlers.set(event, new Set())
      handlers.get(event)!.add(handler)
      return () => {
        handlers.get(event)?.delete(handler)
      }
    },
    emit(event: string, ...args: unknown[]): void {
      handlers.get(event)?.forEach((h) => h(...args))
    },
    setState(next: string): void {
      rpc.state = next
      rpc.emit('_state', next)
    },
    listeners(): number {
      let n = 0
      handlers.forEach((set) => (n += set.size))
      return n
    },
  }
  return rpc
}

// Only the GET backfills (not resolve POSTs) — what the no-polling tests count.
function backfillCalls(fetchMock: ReturnType<typeof vi.fn>): number {
  return fetchMock.mock.calls.filter(([url]) => url === '/api/approvals').length
}

describe('approval-monitor service', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  // Track every monitor a test creates so a failed assertion (which skips the
  // test's own mon.stop) can never leak a live focus/visibility listener or
  // an rpc subscription into the next test.
  const live: ApprovalMonitor[] = []
  function makeMonitor(): ApprovalMonitor {
    const mon = new ApprovalMonitor()
    live.push(mon)
    return mon
  }

  beforeEach(() => {
    vi.useFakeTimers()
    resetStore()
    localStorage.clear()
    sessionStorage.clear()
    fetchMock = vi.fn().mockResolvedValue(okResponse({ pending: [], mode: 'prompt' }))
    vi.stubGlobal('fetch', fetchMock)
    vi.mocked(toast.success).mockClear()
    vi.mocked(toast.warning).mockClear()
    vi.mocked(toast.error).mockClear()
  })

  afterEach(() => {
    for (const mon of live.splice(0)) mon.stop()
    vi.clearAllTimers()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  // Drain the microtask queue so awaited fetch / json promises settle before
  // the test asserts.
  // Sending an answer is loaded on first use (`approval-answer.ts`): load it
  // here, then let the microtasks run.
  async function flush() {
    await import('./approval-answer')
    for (let i = 0; i < 12; i++) await Promise.resolve()
  }

  describe('after a switch to another gateway', () => {
    it('reads, resolves and sets approvals on the connected gateway, never the page origin', async () => {
      const calls: Array<[string, Record<string, unknown> | undefined]> = []
      const rpc = {
        ...fakeRpc('connecting'),
        currentUrl: `ws://${location.host}/ws`,
        async call<T>(method: string, params?: Record<string, unknown>): Promise<T> {
          calls.push([method, params])
          if (method === 'approval.list') {
            return { pending: [{ id: 'b1', namespace: 'exec' }], mode: 'prompt' } as T
          }
          return {} as T
        },
      }
      const unbind = bindGatewaySocket(rpc)
      try {
        sessionStorage.setItem('agentos.wsToken', 'tokA')
        const mon = makeMonitor()
        mon.start(rpc)
        rpc.setState('connected')
        await flush()
        // The page's own gateway: HTTP with its token.
        expect(fetchMock).toHaveBeenLastCalledWith(
          '/api/approvals',
          expect.objectContaining({ headers: { Authorization: 'Bearer tokA' } }),
        )
        expect(calls).toEqual([])

        // Settings > Gateway: connect to B with B's token. The console's CSP
        // blocks HTTP to B, so the socket carries the approvals.
        fetchMock.mockClear()
        rpc.currentUrl = 'ws://127.0.0.1:28812/ws'
        sessionStorage.setItem('agentos.wsToken', 'tokB')
        rpc.setState('connecting')
        rpc.setState('connected')
        await flush()
        expect(calls).toEqual([['approval.list', { display: true }]])
        expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['b1'])

        await mon.resolve({ id: 'b1', namespace: 'exec' }, 'once')
        expect(calls[1]).toEqual([
          'exec.approval.resolve',
          { id: 'b1', approved: true, allowAlways: false, rememberIntent: false },
        ])
        await saveApprovalMode('auto-deny')
        expect(calls).toContainEqual(['exec.approvals.set', { mode: 'auto-deny' }])
        // Nothing went over HTTP, so B's token reached no other origin.
        expect(fetchMock).not.toHaveBeenCalled()
      } finally {
        unbind()
      }
    })

    it('answers over the socket from a paired browser, whose answers are signed requests', async () => {
      const calls: Array<[string, Record<string, unknown> | undefined]> = []
      const rpc = {
        ...fakeRpc('connecting'),
        currentUrl: `ws://${location.host}/ws`,
        async call<T>(method: string, params?: Record<string, unknown>): Promise<T> {
          calls.push([method, params])
          if (method === 'approval.list') {
            return { pending: [{ id: 'c1', namespace: 'exec' }], mode: 'prompt' } as T
          }
          return {} as T
        },
      }
      const unbind = bindGatewaySocket(rpc)
      useDeviceGate.setState({ required: true, enroll: false, via: 'device_session' })
      try {
        const mon = makeMonitor()
        mon.start(rpc)
        rpc.setState('connected')
        await flush()
        // The page's own gateway, reachable over HTTP, and still the socket:
        // the HTTP approval routes carry no signature.
        await mon.resolve({ id: 'c1', namespace: 'exec' }, 'once')
        expect(calls).toContainEqual([
          'exec.approval.resolve',
          { id: 'c1', approved: true, allowAlways: false, rememberIntent: false },
        ])
        expect(fetchMock).not.toHaveBeenCalled()
      } finally {
        useDeviceGate.setState({ ...NO_DEVICE_GATE })
        unbind()
      }
    })

    /** A gateway that holds one prompt from `KEY`, and answers a signed yes with `answer`. */
    function unlockingGateway(answers: Array<() => unknown>, status: unknown = UNLOCK_STATUS) {
      const calls: Array<[string, Record<string, unknown> | undefined]> = []
      const signed: Array<[string, Record<string, unknown> | undefined]> = []
      const rpc = {
        ...fakeRpc('connecting'),
        currentUrl: `ws://${location.host}/ws`,
        async call<T>(method: string, params?: Record<string, unknown>): Promise<T> {
          calls.push([method, params])
          if (method === 'approval.list') {
            return {
              pending: [{ id: 'u1', namespace: 'exec', sessionKey: KEY }],
              mode: 'prompt',
            } as T
          }
          if (method === 'chat.unlock.status') {
            return (typeof status === 'function' ? status() : status) as T
          }
          return {} as T
        },
        async callSigned<T>(method: string, params?: Record<string, unknown>): Promise<T> {
          signed.push([method, params])
          return answers.shift()!() as T
        },
      }
      return { rpc, calls, signed }
    }
    const KEY = 'agent:main:web:a'
    const UNLOCK_STATUS = {
      sessionKey: KEY,
      applies: true,
      unlocked: false,
      mode: 'auto',
      idleExpiresAt: null,
      expiresAt: null,
      idleMinutes: 15,
      maxHours: 8,
      available: true,
      now: 1_000_000,
    }
    const UNLOCKED = {
      ...UNLOCK_STATUS,
      unlocked: true,
      idleExpiresAt: 1_000_000 + 15 * 60_000,
      expiresAt: 1_000_000 + 8 * 3_600_000,
    }
    const UNLOCKING = {
      id: 'u1',
      approved: true,
      allowAlways: false,
      rememberIntent: false,
      unlock: true,
      unlockMode: 'auto',
      unlockIdleMinutes: 15,
      unlockMaxHours: 8,
    }

    async function withBrowser<T>(
      rpc: Parameters<typeof bindGatewaySocket>[0],
      run: () => Promise<T>,
    ) {
      const unbind = bindGatewaySocket(rpc)
      useDeviceGate.setState({ required: true, enroll: false, via: 'device_session' })
      try {
        return await run()
      } finally {
        useDeviceGate.setState({ ...NO_DEVICE_GATE })
        unbind()
      }
    }

    it('sends a yes that unlocks the chat only signed, with the unlock terms inside the signed params', async () => {
      const { rpc, calls, signed } = unlockingGateway([() => ({ unlock: UNLOCKED })])
      await withBrowser(rpc, async () => {
        const mon = makeMonitor()
        mon.start(rpc)
        rpc.setState('connected')
        await flush()
        const unlocked = await mon.resolve(
          { id: 'u1', namespace: 'exec', sessionKey: KEY },
          'unlock',
        )
        expect(signed).toEqual([['exec.approval.resolve', UNLOCKING]])
        expect(calls).toContainEqual(['chat.unlock.status', { sessionKey: KEY }])
        expect(calls.some(([method]) => method.endsWith('.resolve'))).toBe(false)
        expect(fetchMock).not.toHaveBeenCalled()
        expect(unlocked).toMatchObject({ sessionKey: KEY, unlocked: true })
        expect(toast.success).toHaveBeenCalledWith(
          'Approval granted, chat unlocked',
          expect.anything(),
        )
      })
    })

    it('says the chat was not unlocked when the answer does not carry an unlock', async () => {
      for (const answer of [{}, { unlock: { ...UNLOCK_STATUS } }, { unlock: 'yes' }, null]) {
        vi.mocked(toast.success).mockClear()
        const { rpc } = unlockingGateway([() => answer])
        await withBrowser(rpc, async () => {
          const mon = makeMonitor()
          mon.start(rpc)
          rpc.setState('connected')
          await flush()
          const unlocked = await mon.resolve(
            { id: 'u1', namespace: 'exec', sessionKey: KEY },
            'unlock',
          )
          expect(unlocked).toBeNull()
          expect(toast.success).toHaveBeenCalledWith(
            'Approval granted; the chat was not unlocked',
            expect.anything(),
          )
          expect(toast.success).not.toHaveBeenCalledWith(
            'Approval granted, chat unlocked',
            expect.anything(),
          )
          mon.stop()
        })
      }
    })

    it('reads the terms again and shows them once more when the gateway says they changed', async () => {
      let mode = 'auto'
      const changed = () => {
        mode = 'bypass'
        throw Object.assign(new Error('terms changed'), { code: 'chat.unlock_terms_changed' })
      }
      const { rpc, signed } = unlockingGateway(
        [changed, () => ({ unlock: { ...UNLOCKED, mode: 'bypass' } }), changed],
        () => ({ ...UNLOCK_STATUS, mode }),
      )
      await withBrowser(rpc, async () => {
        const mon = makeMonitor()
        mon.start(rpc)
        rpc.setState('connected')
        await flush()
        await mon.resolve({ id: 'u1', namespace: 'exec', sessionKey: KEY }, 'unlock')
        expect(signed).toEqual([
          ['exec.approval.resolve', UNLOCKING],
          ['exec.approval.resolve', { ...UNLOCKING, unlockMode: 'bypass' }],
        ])
      })
    })

    it('tries again only once, and reports a second refusal', async () => {
      let mode = 'auto'
      const changed = () => {
        mode = mode === 'auto' ? 'bypass' : 'auto'
        throw Object.assign(new Error('terms changed'), { code: 'chat.unlock_terms_changed' })
      }
      const { rpc, signed } = unlockingGateway(
        [changed, changed, () => ({ unlock: UNLOCKED })],
        () => ({ ...UNLOCK_STATUS, mode }),
      )
      await withBrowser(rpc, async () => {
        const mon = makeMonitor()
        mon.start(rpc)
        rpc.setState('connected')
        await flush()
        await expect(
          mon.resolve({ id: 'u1', namespace: 'exec', sessionKey: KEY }, 'unlock'),
        ).rejects.toThrow('terms changed')
        expect(signed).toHaveLength(2)
      })
    })

    it('sends no unlocking yes when the gateway allows no unlock of its chat', async () => {
      const { rpc, signed } = unlockingGateway([], { ...UNLOCK_STATUS, available: false })
      await withBrowser(rpc, async () => {
        const mon = makeMonitor()
        mon.start(rpc)
        rpc.setState('connected')
        await flush()
        await expect(
          mon.resolve({ id: 'u1', namespace: 'exec', sessionKey: KEY }, 'unlock'),
        ).rejects.toThrow(/cannot be unlocked now/)
        expect(signed).toEqual([])
      })
    })

    it('sends no unlocking yes on a connection that cannot sign, nor for a once-only request', async () => {
      const calls: string[] = []
      const rpc = {
        ...fakeRpc('connected'),
        async call<T>(method: string): Promise<T> {
          calls.push(method)
          return { pending: [], mode: 'prompt' } as T
        },
      }
      const mon = makeMonitor()
      mon.start(rpc)
      await flush()
      await expect(mon.resolve({ id: 'u2', namespace: 'exec' }, 'unlock')).rejects.toThrow(
        /only be sent signed/,
      )
      expect(calls.filter((method) => method.endsWith('.resolve'))).toEqual([])
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes('resolve'))).toBe(false)
    })
  })

  describe('backfill on start + (re)connect', () => {
    it('backfills once from the root-absolute /api/approvals when started without a client', async () => {
      const mon = makeMonitor()
      mon.start()
      await flush()
      expect(fetchMock).toHaveBeenCalledTimes(1)
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/approvals',
        expect.objectContaining({ cache: 'no-store' }),
      )
    })

    it('backfills at once when the client is already connected', async () => {
      const rpc = fakeRpc('connected')
      makeMonitor().start(rpc)
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
    })

    it('backfills at once when the client does not report a state', async () => {
      const rpc = fakeRpc()
      const source: ApprovalEventSource = { on: (event, handler) => rpc.on(event, handler) }
      makeMonitor().start(source)
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
    })

    it('waits for the connection, then does exactly one GET per transition to connected', async () => {
      const rpc = fakeRpc('disconnected')
      makeMonitor().start(rpc)
      await flush()
      expect(fetchMock).not.toHaveBeenCalled()

      rpc.setState('connecting')
      await flush()
      expect(fetchMock).not.toHaveBeenCalled()

      rpc.setState('connected')
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)

      // A drop and a reconnect: events were missed meanwhile, so one more.
      rpc.setState('disconnected')
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
      rpc.setState('connected')
      await flush()
      expect(backfillCalls(fetchMock)).toBe(2)
    })

    it('never fetches on a timer: no GET fires long after start', async () => {
      const rpc = fakeRpc('connected')
      makeMonitor().start(rpc)
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
      // Well past the old 1.5s floor and the 30s backoff ceiling.
      await vi.advanceTimersByTimeAsync(10 * 60_000)
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
    })

    it('never fetches on a timer even with pending items or a failing endpoint', async () => {
      fetchMock.mockResolvedValue(okResponse({}, false, 503))
      makeMonitor().start()
      await flush()
      await vi.advanceTimersByTimeAsync(120_000)
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)

      fetchMock.mockResolvedValue(okResponse({ pending: [{ id: 'a1' }], mode: 'prompt' }))
      const rpc = fakeRpc('connected')
      const other = makeMonitor()
      other.start(rpc)
      await flush()
      await vi.advanceTimersByTimeAsync(120_000)
      await flush()
      expect(backfillCalls(fetchMock)).toBe(2)
    })

    it('start() is idempotent: a second call neither re-subscribes nor re-fetches', async () => {
      const rpc = fakeRpc('connected')
      const mon = makeMonitor()
      mon.start(rpc)
      mon.start(rpc)
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
      expect(rpc.listeners()).toBe(3)
    })

    it('stop() unsubscribes from the client and ignores later frames + reconnects', async () => {
      const rpc = fakeRpc('connected')
      const mon = makeMonitor()
      mon.start(rpc)
      await flush()
      expect(rpc.listeners()).toBe(3)
      mon.stop()
      expect(rpc.listeners()).toBe(0)
      fetchMock.mockClear()
      rpc.emit('approval.requested', { id: 'late', namespace: 'exec' })
      rpc.setState('disconnected')
      rpc.setState('connected')
      await flush()
      expect(useApprovals.getState().pending).toEqual([])
      expect(fetchMock).not.toHaveBeenCalled()
    })
  })

  describe('pushed events', () => {
    it('approval.requested with the full item adds it verbatim', async () => {
      const rpc = fakeRpc('disconnected')
      makeMonitor().start(rpc)
      const full: Approval = {
        id: 'a1',
        namespace: 'exec',
        toolName: 'bash',
        sessionKey: 'agent:main:1',
        command: 'rm -rf /tmp/x',
        warning: 'destructive',
        argv: ['rm', '-rf', '/tmp/x'],
        mode: 'prompt',
        created_at: 1700000000,
        title: 'Run a shell command',
      }
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec', approval: full })
      const state = useApprovals.getState()
      expect(state.pending).toEqual([full])
      expect(state.count).toBe(1)
      expect(fetchMock).not.toHaveBeenCalled()
    })

    it('approval.requested without the full item builds one from the summary fields', () => {
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.emit('approval.requested', {
        id: 'p1',
        namespace: 'plugin',
        session_key: 's-9',
        created_at: 1700000001,
        expires_at: 1700000301,
        summary: 'Plugin wants network access',
        tool: 'web_fetch',
        command: 'GET https://example.invalid',
      })
      expect(useApprovals.getState().pending).toEqual([
        {
          id: 'p1',
          namespace: 'plugin',
          sessionKey: 's-9',
          toolName: 'web_fetch',
          command: 'GET https://example.invalid',
          warning: 'Plugin wants network access',
          created_at: 1700000001,
        },
      ])
      expect(useApprovals.getState().count).toBe(1)
    })

    it('a duplicate frame neither duplicates the item nor toasts again', () => {
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec' })
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec' })
      expect(useApprovals.getState().pending).toEqual([{ id: 'a1', namespace: 'exec' }])
      expect(useApprovals.getState().count).toBe(1)
      expect(toast.warning).toHaveBeenCalledTimes(1)
      expect(toast.warning).toHaveBeenCalledWith(
        'Approval required',
        expect.objectContaining({ id: 'approval-required', duration: 2500 }),
      )
    })

    it('keeps arrival order; a full repeat refreshes in place, a bare repeat changes nothing', () => {
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.emit('approval.requested', {
        id: 'a1',
        namespace: 'exec',
        approval: { id: 'a1', namespace: 'exec', command: 'ls', warning: 'from queue' },
      })
      rpc.emit('approval.requested', { id: 'a2', namespace: 'acp' })
      rpc.emit('approval.requested', { id: 'a3', namespace: 'acp_elicitation' })
      // A bare summary for a known id must not clobber the richer item.
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec', summary: 'short' })
      expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['a1', 'a2', 'a3'])
      expect(useApprovals.getState().pending[0]!.warning).toBe('from queue')
      // A full item for a known id replaces it without moving it.
      rpc.emit('approval.requested', {
        id: 'a2',
        namespace: 'acp',
        approval: { id: 'a2', namespace: 'acp', toolName: 'edit' },
      })
      const pending = useApprovals.getState().pending
      expect(pending.map((p) => p.id)).toEqual(['a1', 'a2', 'a3'])
      expect(pending[1]).toEqual({ id: 'a2', namespace: 'acp', toolName: 'edit' })
      expect(toast.warning).toHaveBeenCalledTimes(3)
    })

    it('approval.resolved removes the item and updates the count', () => {
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec' })
      rpc.emit('approval.requested', { id: 'a2', namespace: 'plugin' })
      expect(useApprovals.getState().count).toBe(2)
      rpc.emit('approval.resolved', {
        id: 'a1',
        namespace: 'exec',
        decision: 'approved',
        resolved_by: 'operator',
        resolved_at: 1700000002,
      })
      expect(useApprovals.getState().pending).toEqual([{ id: 'a2', namespace: 'plugin' }])
      expect(useApprovals.getState().count).toBe(1)
      rpc.emit('approval.resolved', { id: 'a2', namespace: 'plugin', decision: 'expired' })
      expect(useApprovals.getState().pending).toEqual([])
      expect(useApprovals.getState().count).toBe(0)
    })

    it('ignores a resolved frame for an unknown id and frames without an id', () => {
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec' })
      rpc.emit('approval.resolved', { id: 'nope', namespace: 'exec', decision: 'denied' })
      rpc.emit('approval.requested', { namespace: 'exec' })
      rpc.emit('approval.requested', null)
      rpc.emit('approval.resolved', { namespace: 'exec', decision: 'denied' })
      expect(useApprovals.getState().pending).toEqual([{ id: 'a1', namespace: 'exec' }])
      expect(toast.warning).toHaveBeenCalledTimes(1)
    })
  })

  describe('backfill vs. events', () => {
    it('a backfill replaces pending wholesale', async () => {
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.emit('approval.requested', { id: 'stale', namespace: 'exec' })
      fetchMock.mockResolvedValue(
        okResponse({ pending: [{ id: 'fresh', namespace: 'exec' }], mode: 'prompt' }),
      )
      rpc.setState('connected')
      await flush()
      expect(useApprovals.getState().pending).toEqual([{ id: 'fresh', namespace: 'exec' }])
    })

    it('an item requested while a backfill is in flight survives the older snapshot', async () => {
      const gate = deferred<Response>()
      fetchMock.mockReturnValueOnce(gate.promise)
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.setState('connected')
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)

      rpc.emit('approval.requested', { id: 'new', namespace: 'acp' })
      expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['new'])

      // The snapshot was taken before 'new' was queued.
      gate.resolve(okResponse({ pending: [{ id: 'old', namespace: 'exec' }], mode: 'prompt' }))
      await flush()
      expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['old', 'new'])
      expect(useApprovals.getState().count).toBe(2)
    })

    it('an item resolved while a backfill is in flight is not brought back by it', async () => {
      const gate = deferred<Response>()
      fetchMock.mockReturnValueOnce(gate.promise)
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec' })
      rpc.setState('connected')
      await flush()

      rpc.emit('approval.requested', { id: 'a2', namespace: 'exec' })
      rpc.emit('approval.resolved', { id: 'a1', namespace: 'exec', decision: 'denied' })
      rpc.emit('approval.resolved', { id: 'a2', namespace: 'exec', decision: 'approved' })

      gate.resolve(
        okResponse({
          pending: [
            { id: 'a1', namespace: 'exec' },
            { id: 'a2', namespace: 'exec' },
            { id: 'a3', namespace: 'plugin' },
          ],
          mode: 'prompt',
        }),
      )
      await flush()
      expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['a3'])
    })

    it('the full item from a snapshot wins over the summary an event left behind', async () => {
      const gate = deferred<Response>()
      fetchMock.mockReturnValueOnce(gate.promise)
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.setState('connected')
      await flush()
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec', summary: 'short' })
      gate.resolve(
        okResponse({
          pending: [{ id: 'a1', namespace: 'exec', warning: 'full text', command: 'ls' }],
          mode: 'prompt',
        }),
      )
      await flush()
      expect(useApprovals.getState().pending).toEqual([
        { id: 'a1', namespace: 'exec', warning: 'full text', command: 'ls' },
      ])
    })

    it('a backfill asked for while one is in flight runs once more after it', async () => {
      const gate = deferred<Response>()
      fetchMock
        .mockReturnValueOnce(gate.promise)
        .mockResolvedValue(okResponse({ pending: [{ id: 'b' }], mode: 'auto-deny' }))
      const mon = makeMonitor()
      mon.start()
      await flush()
      let settled = false
      const asked = mon.pollNow().then(() => {
        settled = true
      })
      const askedAgain = mon.pollNow()
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
      expect(settled).toBe(false)

      gate.resolve(okResponse({ pending: [{ id: 'a' }], mode: 'prompt' }))
      await asked
      await askedAgain
      // Two callers during one flight coalesce into a single extra fetch.
      expect(backfillCalls(fetchMock)).toBe(2)
      expect(useApprovals.getState().pending).toEqual([{ id: 'b' }])
      expect(useApprovals.getState().mode).toBe('auto-deny')
    })

    it('a backfill that lands after stop() does not repopulate the cleared store', async () => {
      const gate = deferred<Response>()
      fetchMock.mockReturnValueOnce(gate.promise)
      const mon = makeMonitor()
      mon.start()
      await flush()
      mon.stop()
      gate.resolve(okResponse({ pending: [{ id: 'ghost' }], mode: 'prompt' }))
      await flush()
      expect(useApprovals.getState().pending).toEqual([])
      expect(useApprovals.getState().count).toBe(0)
    })
  })

  describe('store updates', () => {
    it('publishes pending + count + mode to useApprovals on a successful backfill', async () => {
      const pending: Approval[] = [
        { id: 'a1', namespace: 'exec', command: 'rm -rf /' },
        { id: 'a2', namespace: 'plugin' },
      ]
      fetchMock.mockResolvedValue(okResponse({ pending, mode: 'auto-approve' }))
      const mon = makeMonitor()
      mon.start()
      await flush()
      const state = useApprovals.getState()
      expect(state.count).toBe(2)
      expect(state.pending).toEqual(pending)
      expect(state.mode).toBe('auto-approve')
    })

    it('zeroes the badge but PRESERVES pending on a non-ok response (open prompt survives)', async () => {
      // a failed poll only calls _setBadge(0); it
      // never touches the open modal. So the badge count drops to 0 while the
      // pending item backing an open prompt stays put.
      useApprovals.getState().setFromPoll([{ id: 'x' }], 'prompt')
      fetchMock.mockResolvedValue(okResponse({}, false, 503))
      const mon = makeMonitor()
      mon.start()
      await flush()
      expect(useApprovals.getState().count).toBe(0)
      expect(useApprovals.getState().pending).toEqual([{ id: 'x' }])
    })

    it('zeroes the badge but PRESERVES pending when fetch throws', async () => {
      // the catch branch mirrors the non-ok branch.
      useApprovals.getState().setFromPoll([{ id: 'x' }], 'prompt')
      fetchMock.mockRejectedValue(new Error('offline'))
      const mon = makeMonitor()
      mon.start()
      await flush()
      expect(useApprovals.getState().count).toBe(0)
      expect(useApprovals.getState().pending).toEqual([{ id: 'x' }])
    })

    it('stop() clears the store', () => {
      useApprovals.getState().setFromPoll([{ id: 'x' }], 'prompt')
      const mon = makeMonitor()
      mon.start()
      mon.stop()
      expect(useApprovals.getState().count).toBe(0)
      expect(useApprovals.getState().pending).toEqual([])
    })

    it('zeroBadge() zeroes the count but leaves pending intact', () => {
      useApprovals.getState().setFromPoll([{ id: 'x' }, { id: 'y' }], 'prompt')
      useApprovals.getState().zeroBadge()
      expect(useApprovals.getState().count).toBe(0)
      expect(useApprovals.getState().pending).toEqual([{ id: 'x' }, { id: 'y' }])
    })

    it('upsert() appends new ids and replaces known ones in place; remove() drops by id', () => {
      const store = useApprovals.getState()
      store.upsert({ id: 'x', command: 'one' })
      store.upsert({ id: 'y' })
      store.upsert({ id: 'x', command: 'two' })
      expect(useApprovals.getState().pending).toEqual([{ id: 'x', command: 'two' }, { id: 'y' }])
      expect(useApprovals.getState().count).toBe(2)
      store.remove('x')
      expect(useApprovals.getState().pending).toEqual([{ id: 'y' }])
      expect(useApprovals.getState().count).toBe(1)
      const before = useApprovals.getState()
      store.remove('missing')
      expect(useApprovals.getState()).toBe(before)
    })
  })

  describe('toast on new pending', () => {
    it('toasts when a backfill brings a new id, and not again when it only confirms it', async () => {
      fetchMock.mockResolvedValue(
        okResponse({ pending: [{ id: 'a1', namespace: 'exec' }], mode: 'prompt' }),
      )
      const mon = makeMonitor()
      mon.start()
      await flush()
      expect(toast.warning).toHaveBeenCalledWith(
        'Approval required',
        expect.objectContaining({ id: 'approval-required', duration: 2500 }),
      )
      expect(toast.warning).toHaveBeenCalledTimes(1)
      await mon.pollNow()
      expect(toast.warning).toHaveBeenCalledTimes(1)
      // A new id joins → toast again.
      fetchMock.mockResolvedValue(
        okResponse({ pending: [{ id: 'a1' }, { id: 'a2' }], mode: 'prompt' }),
      )
      await mon.pollNow()
      expect(toast.warning).toHaveBeenCalledTimes(2)
      // Shrinking the queue is not news.
      fetchMock.mockResolvedValue(okResponse({ pending: [{ id: 'a2' }], mode: 'prompt' }))
      await mon.pollNow()
      expect(toast.warning).toHaveBeenCalledTimes(2)
    })

    it('a backfill that only confirms an item an event already brought stays quiet', async () => {
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec' })
      expect(toast.warning).toHaveBeenCalledTimes(1)
      fetchMock.mockResolvedValue(
        okResponse({ pending: [{ id: 'a1', namespace: 'exec' }], mode: 'prompt' }),
      )
      rpc.setState('connected')
      await flush()
      expect(toast.warning).toHaveBeenCalledTimes(1)
    })

    it('raises none while a surface that shows each approval itself is on screen', () => {
      const rpc = fakeRpc()
      makeMonitor().start(rpc)
      const surface = renderHook(() => useApprovalSurface())
      rpc.emit('approval.requested', { id: 'a1', namespace: 'exec' })
      expect(useApprovals.getState().count).toBe(1)
      expect(toast.warning).not.toHaveBeenCalled()
      surface.unmount()
      rpc.emit('approval.requested', { id: 'a2', namespace: 'exec' })
      expect(toast.warning).toHaveBeenCalledTimes(1)
    })
  })

  describe('focus + visibility backfill', () => {
    function setVisibility(state: 'visible' | 'hidden') {
      Object.defineProperty(document, 'visibilityState', {
        configurable: true,
        get: () => state,
      })
    }

    it('backfills exactly once on window focus, with no timer afterwards', async () => {
      const mon = makeMonitor()
      mon.start(fakeRpc('disconnected'))
      await flush()
      expect(fetchMock).not.toHaveBeenCalled()
      window.dispatchEvent(new Event('focus'))
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
      await vi.advanceTimersByTimeAsync(60_000)
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
    })

    it('backfills when the document becomes visible', async () => {
      const mon = makeMonitor()
      mon.start()
      await flush()
      fetchMock.mockClear()
      setVisibility('visible')
      document.dispatchEvent(new Event('visibilitychange'))
      await flush()
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })

    it('does not backfill when the document becomes hidden', async () => {
      const mon = makeMonitor()
      mon.start()
      await flush()
      fetchMock.mockClear()
      setVisibility('hidden')
      document.dispatchEvent(new Event('visibilitychange'))
      await flush()
      expect(fetchMock).not.toHaveBeenCalled()
      setVisibility('visible')
    })

    it('detaches focus/visibility listeners on stop()', async () => {
      const mon = makeMonitor()
      mon.start()
      await flush()
      mon.stop()
      fetchMock.mockClear()
      window.dispatchEvent(new Event('focus'))
      await flush()
      expect(fetchMock).not.toHaveBeenCalled()
    })
  })

  describe('pollNow', () => {
    it('backfills on demand', async () => {
      const mon = makeMonitor()
      // No start — pollNow works standalone (approvals view calls it).
      await mon.pollNow()
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })
  })

  describe('resolve', () => {
    const item: Approval = { id: 'a1', namespace: 'exec', command: 'ls' }

    it('POSTs approve-once and backfills', async () => {
      fetchMock
        .mockResolvedValueOnce(okResponse({ ok: true }))
        .mockResolvedValue(okResponse({ pending: [], mode: 'prompt' }))
      const mon = makeMonitor()
      await mon.resolve(item, 'once')
      const [url, opts] = fetchMock.mock.calls[0]!
      expect(url).toBe('/api/approvals/resolve')
      expect(opts.method).toBe('POST')
      const body = JSON.parse(opts.body as string)
      expect(body).toMatchObject({
        id: 'a1',
        namespace: 'exec',
        approved: true,
        allowAlways: false,
        rememberIntent: false,
      })
      expect(body.elevatedMode).toBeUndefined()
      expect(toast.success).toHaveBeenCalledWith('Approval granted', expect.anything())
      // Backfill after resolve.
      expect(fetchMock).toHaveBeenCalledTimes(2)
      expect(fetchMock.mock.calls[1]![0]).toBe('/api/approvals')
    })

    it("sends a coding agent's answers with the approval, and never with a deny", async () => {
      fetchMock.mockResolvedValue(okResponse({ ok: true, pending: [], mode: 'prompt' }))
      const question: Approval = { id: 'el1', namespace: 'acp_elicitation' }
      const mon = makeMonitor()
      await mon.resolve(question, 'once', undefined, { content: { engine: 'pg' } })
      const sent = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(sent).toMatchObject({
        id: 'el1',
        namespace: 'acp_elicitation',
        approved: true,
        payload: { content: { engine: 'pg' } },
      })
      expect(toast.success).toHaveBeenCalledWith('Answer sent', expect.anything())

      fetchMock.mockClear()
      await mon.resolve({ ...question, id: 'el2' }, 'deny', undefined, { content: { a: 1 } })
      const denied = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(denied.approved).toBe(false)
      expect(denied.payload).toBeUndefined()
      expect(toast.info).toHaveBeenCalledWith('Question declined', expect.anything())
    })

    it('offers switching to Auto only when the prompt was not raised under Auto or Bypass', () => {
      const exec: Approval = { id: 'e1', namespace: 'exec', command: 'rm -rf build' }
      expect(canBypass({ ...exec, permissionMode: 'ask' })).toBe(true)
      expect(canBypass({ ...exec, permissionMode: '' })).toBe(true)
      expect(canBypass(exec)).toBe(true)
      expect(canBypass({ ...exec, permissionMode: 'auto' })).toBe(false)
      expect(canBypass({ ...exec, permissionMode: 'bypass' })).toBe(false)
    })

    it('does not offer switching to Auto where a ceiling caps it (a locked browser chat)', () => {
      const exec: Approval = {
        id: 'e1',
        namespace: 'exec',
        command: 'touch a',
        permissionMode: 'ask',
      }
      expect(canBypass({ ...exec, noModeSwitch: true })).toBe(false)
      expect(canBypass({ ...exec, noModeSwitch: false })).toBe(true)
    })

    it('never sends "always" or an elevation for a once-only spend approval', async () => {
      fetchMock
        .mockResolvedValueOnce(okResponse({ ok: true }))
        .mockResolvedValue(okResponse({ pending: [], mode: 'prompt' }))
      const spend: Approval = { id: 'f1', namespace: 'flow', command: 'flow_run Poster' }
      expect(canBypass(spend)).toBe(false)
      expect(canAlwaysAllow(spend)).toBe(false)
      expect(canBypass(item)).toBe(true)
      await makeMonitor().resolve(spend, 'bypass')
      const body = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(body).toMatchObject({
        id: 'f1',
        namespace: 'flow',
        approved: true,
        allowAlways: false,
        rememberIntent: false,
      })
      expect(body.elevatedMode).toBeUndefined()
    })

    it('offers only allow-once or deny on a repository command (worktree setup)', async () => {
      fetchMock
        .mockResolvedValueOnce(okResponse({ ok: true }))
        .mockResolvedValue(okResponse({ pending: [], mode: 'prompt' }))
      const setup: Approval = {
        id: 's1',
        namespace: 'exec',
        toolName: 'worktree_setup',
        command: 'npm ci',
        permissionMode: 'ask',
        onceOnly: true,
      }
      expect(canBypass(setup)).toBe(false)
      expect(canAlwaysAllow(setup)).toBe(false)
      await makeMonitor().resolve(setup, 'always')
      const body = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(body).toMatchObject({
        id: 's1',
        approved: true,
        allowAlways: false,
        rememberIntent: false,
      })
      expect(body.elevatedMode).toBeUndefined()
    })

    it('drops the item from the store as soon as the POST succeeds, before the backfill lands', async () => {
      useApprovals.getState().setFromPoll([item, { id: 'a2', namespace: 'exec' }], 'prompt')
      const gate = deferred<Response>()
      fetchMock.mockResolvedValueOnce(okResponse({ ok: true })).mockReturnValueOnce(gate.promise)
      const mon = makeMonitor()
      const done = mon.resolve(item, 'once')
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
      expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['a2'])
      expect(useApprovals.getState().count).toBe(1)
      gate.resolve(okResponse({ pending: [{ id: 'a2', namespace: 'exec' }], mode: 'prompt' }))
      await done
      expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['a2'])
    })

    it('keeps the item when the POST fails', async () => {
      useApprovals.getState().setFromPoll([item], 'prompt')
      fetchMock.mockResolvedValue(okResponse({}, false, 500))
      const mon = makeMonitor()
      await expect(mon.resolve(item, 'deny')).rejects.toThrow(/HTTP 500/)
      expect(useApprovals.getState().pending).toEqual([item])
    })

    it('maps "always" to allowAlways + rememberIntent', async () => {
      fetchMock.mockResolvedValue(okResponse({ ok: true }))
      const mon = makeMonitor()
      await mon.resolve(item, 'always')
      const body = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(body.allowAlways).toBe(true)
      expect(body.rememberIntent).toBe(true)
      expect(body.approved).toBe(true)
    })

    it('maps "bypass" to elevatedMode + persists it under storage version 2', async () => {
      fetchMock.mockResolvedValue(okResponse({ ok: true }))
      const mon = makeMonitor()
      await mon.resolve(item, 'bypass')
      const body = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(body.approved).toBe(true)
      expect(body.elevatedMode).toBe('bypass')
      expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBe('bypass')
      expect(localStorage.getItem(ELEVATED_MODE_VERSION_KEY)).toBe('2')
      // bypass sets approved=true → legacy 'info'
      // tone, which the port maps to toast.success (not warning).
      expect(toast.success).toHaveBeenCalledWith('Permission mode: Auto', expect.anything())
      expect(toast.warning).not.toHaveBeenCalledWith('Permission mode: Auto', expect.anything())
    })

    it('maps "deny" to approved:false and warns', async () => {
      fetchMock.mockResolvedValue(okResponse({ ok: true }))
      const mon = makeMonitor()
      await mon.resolve(item, 'deny')
      const body = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(body.approved).toBe(false)
      expect(toast.warning).toHaveBeenCalledWith('Approval denied', expect.anything())
    })

    it('sends a deny reason as one capped line, and none on an approval', async () => {
      fetchMock.mockResolvedValue(okResponse({ ok: true }))
      const mon = makeMonitor()
      await mon.resolve(item, 'deny', '  use the\n fixture ' + 'x'.repeat(400))
      const body = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(body.approved).toBe(false)
      expect(body.reason).toBe(('use the fixture ' + 'x'.repeat(400)).slice(0, 300))
      fetchMock.mockClear()
      await mon.resolve({ id: 'a2', namespace: 'exec' }, 'once', 'ignored')
      expect(JSON.parse(fetchMock.mock.calls[0]![1].body as string).reason).toBeUndefined()
      fetchMock.mockClear()
      await mon.resolve({ id: 'a3', namespace: 'exec' }, 'deny', '   ')
      expect(JSON.parse(fetchMock.mock.calls[0]![1].body as string).reason).toBeUndefined()
    })

    it('closes a prompt another surface answered first, with a notice instead of an error', async () => {
      useApprovals.getState().upsert(item)
      fetchMock
        .mockResolvedValueOnce(
          okResponse(
            {
              error: 'already denied',
              code: 'approval.answer_conflict',
              details: { reason: 'answer_conflict', decision: 'denied' },
            },
            false,
            400,
          ),
        )
        .mockResolvedValue(okResponse({ pending: [], mode: 'prompt' }))
      const mon = makeMonitor()
      await mon.resolve(item, 'once')
      expect(useApprovals.getState().pending).toEqual([])
      expect(toast.info).toHaveBeenCalledWith('Already denied elsewhere', expect.anything())
      expect(toast.error).not.toHaveBeenCalled()
    })

    it('defaults namespace to exec when the item omits it', async () => {
      fetchMock.mockResolvedValue(okResponse({ ok: true }))
      const mon = makeMonitor()
      await mon.resolve({ id: 'x' }, 'once')
      const body = JSON.parse(fetchMock.mock.calls[0]![1].body as string)
      expect(body.namespace).toBe('exec')
    })

    it('sends a decision on a second approval while the first is still in flight', async () => {
      const other: Approval = { id: 'b1', namespace: 'exec', command: 'pwd' }
      useApprovals.getState().setFromPoll([item, other], 'prompt')
      const firstPost = deferred<Response>()
      fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
        if (init?.method !== 'POST') return okResponse({ pending: [], mode: 'prompt' })
        const body = JSON.parse(init.body as string) as { id: string }
        return body.id === 'a1' ? firstPost.promise : okResponse({ ok: true })
      })
      const mon = makeMonitor()
      const first = mon.resolve(item, 'once')
      await flush()
      await mon.resolve(other, 'deny')
      const posted = fetchMock.mock.calls
        .filter(([, init]) => (init as RequestInit | undefined)?.method === 'POST')
        .map(([, init]) => JSON.parse((init as RequestInit).body as string).id)
      expect(posted).toEqual(['a1', 'b1'])
      expect(useApprovals.getState().pending.map((p) => p.id)).not.toContain('b1')
      firstPost.resolve(okResponse({ ok: true }))
      await first
      expect(useApprovals.getState().pending).toEqual([])
    })

    it('ignores a repeated decision on the same approval while it is in flight', async () => {
      const post = deferred<Response>()
      fetchMock.mockImplementation(async (_url: string, init?: RequestInit) =>
        init?.method === 'POST' ? post.promise : okResponse({ pending: [], mode: 'prompt' }),
      )
      const mon = makeMonitor()
      const first = mon.resolve(item, 'once')
      await mon.resolve(item, 'deny')
      post.resolve(okResponse({ ok: true }))
      await first
      const posts = fetchMock.mock.calls.filter(
        ([, init]) => (init as RequestInit | undefined)?.method === 'POST',
      )
      expect(posts).toHaveLength(1)
    })

    it('releases the guard before the trailing backfill', async () => {
      const backfill = deferred<Response>()
      fetchMock
        .mockResolvedValueOnce(okResponse({ ok: true }))
        .mockReturnValueOnce(backfill.promise)
        .mockResolvedValue(okResponse({ ok: true }))
      const mon = makeMonitor()
      const first = mon.resolve(item, 'once')
      await flush()
      expect(backfillCalls(fetchMock)).toBe(1)
      // The backfill hangs; decisions made meanwhile (even on the same
      // approval, say after the gateway re-queued it) still go out.
      const second = mon.resolve({ id: 'c1', namespace: 'exec' }, 'deny')
      const third = mon.resolve(item, 'deny')
      await flush()
      const posted = fetchMock.mock.calls
        .filter(([, init]) => (init as RequestInit | undefined)?.method === 'POST')
        .map(([, init]) => JSON.parse((init as RequestInit).body as string).id)
      expect(posted).toEqual(['a1', 'c1', 'a1'])
      backfill.resolve(okResponse({ pending: [], mode: 'prompt' }))
      await Promise.all([first, second, third])
    })

    it('rejects and error-toasts on a non-ok resolve, without persisting elevated mode', async () => {
      fetchMock.mockResolvedValue(okResponse({}, false, 500))
      const mon = makeMonitor()
      await expect(mon.resolve(item, 'bypass')).rejects.toThrow(/HTTP 500/)
      expect(toast.error).toHaveBeenCalledWith(
        expect.stringContaining('Approval failed'),
        expect.anything(),
      )
      expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBeNull()
    })
  })

  describe('auth header', () => {
    it('attaches a Bearer token from sessionStorage when present', async () => {
      sessionStorage.setItem('agentos.wsToken', 'tok-123')
      const mon = makeMonitor()
      await mon.pollNow()
      const opts = fetchMock.mock.calls[0]![1]
      expect(opts.headers.Authorization).toBe('Bearer tok-123')
    })

    it('omits the Authorization header when no token is stored', async () => {
      const mon = makeMonitor()
      await mon.pollNow()
      const opts = fetchMock.mock.calls[0]![1]
      expect(opts.headers.Authorization).toBeUndefined()
    })

    it('waits for a paired device session that is on its way, and sends it', async () => {
      // The first backfill starts as the socket opens; the session a signed
      // handshake brings arrives a round trip later.
      expectDeviceSession()
      const mon = makeMonitor()
      const polled = mon.pollNow()
      await flush()
      expect(fetchMock).not.toHaveBeenCalled()
      storeDeviceSession('ds-1')
      await polled
      expect(fetchMock.mock.calls[0]![1].headers['x-agentos-device-session']).toBe('ds-1')
      storeDeviceSession(null)
    })

    it('asks without a session when none came in five seconds', async () => {
      expectDeviceSession()
      const mon = makeMonitor()
      const polled = mon.pollNow()
      await vi.advanceTimersByTimeAsync(4999)
      expect(fetchMock).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1)
      await polled
      expect(fetchMock.mock.calls[0]![1].headers['x-agentos-device-session']).toBeUndefined()
      storeDeviceSession(null)
    })
  })
})

describe('approval-monitor pure helpers', () => {
  afterEach(() => localStorage.clear())

  it('approvalsUrl / approvalsResolveUrl / approvalsSettingsUrl are root-absolute (not base-path rewritten)', () => {
    expect(approvalsUrl()).toBe('/api/approvals')
    expect(approvalsResolveUrl()).toBe('/api/approvals/resolve')
    expect(approvalsSettingsUrl()).toBe('/api/approvals/settings')
  })

  describe('saveApprovalMode', () => {
    afterEach(() => {
      sessionStorage.clear()
      vi.unstubAllGlobals()
    })
    it('POSTs { mode } to the settings endpoint with the session Bearer token', async () => {
      sessionStorage.setItem('agentos.wsToken', 'tok-9')
      const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200 } as Response)
      vi.stubGlobal('fetch', fetchMock)
      await saveApprovalMode('auto-approve')
      expect(fetchMock).toHaveBeenCalledWith('/api/approvals/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer tok-9' },
        body: JSON.stringify({ mode: 'auto-approve' }),
      })
    })
    it('throws on a non-ok response so the caller can revert', async () => {
      const fetchMock = vi.fn().mockResolvedValue({ ok: false, status: 500 } as Response)
      vi.stubGlobal('fetch', fetchMock)
      await expect(saveApprovalMode('auto-deny')).rejects.toThrow('HTTP 500')
    })
  })

  describe('approvalCommand', () => {
    it('prefers item.command', () => {
      expect(approvalCommand({ id: '1', command: 'ls -la' })).toBe('ls -la')
    })
    it('falls back to argv joined by spaces', () => {
      expect(approvalCommand({ id: '1', argv: ['git', 'push'] })).toBe('git push')
    })
    it('falls back to args.command', () => {
      expect(approvalCommand({ id: '1', args: { command: 'whoami' } })).toBe('whoami')
    })
    it('returns empty string when nothing matches', () => {
      expect(approvalCommand({ id: '1' })).toBe('')
    })
  })

  describe('approvalDetail', () => {
    it('prefers the warning text', () => {
      expect(approvalDetail({ id: '1', warning: 'danger!' })).toBe('danger!')
    })
    it('pretty-prints args as JSON', () => {
      expect(approvalDetail({ id: '1', args: { a: 1 } })).toBe('{\n  "a": 1\n}')
    })
    it('truncates long JSON at 900 chars', () => {
      const big = { s: 'x'.repeat(2000) }
      const out = approvalDetail({ id: '1', args: big })
      expect(out.length).toBe(903) // 900 + '...'
      expect(out.endsWith('...')).toBe(true)
    })
    it('returns empty string when there is nothing to show', () => {
      expect(approvalDetail({ id: '1' })).toBe('')
    })
  })

  describe('approvalMeta', () => {
    it('joins present fields with a middle dot', () => {
      expect(approvalMeta({ id: '1', namespace: 'exec', sessionKey: 's1' }, 'prompt')).toBe(
        'Namespace: exec · Mode: prompt · Session: s1',
      )
    })
    it('omits absent fields', () => {
      expect(approvalMeta({ id: '1', namespace: 'exec' }, '')).toBe('Namespace: exec')
    })
  })

  describe('canAlwaysAllow', () => {
    it('is true only for exec items with a command', () => {
      expect(canAlwaysAllow({ id: '1', namespace: 'exec', command: 'ls' })).toBe(true)
      expect(canAlwaysAllow({ id: '1', namespace: 'exec' })).toBe(false)
      expect(canAlwaysAllow({ id: '1', namespace: 'plugin', command: 'ls' })).toBe(false)
    })

    it('is false where the gateway would not read the answer back', () => {
      const exec: Approval = { id: '1', namespace: 'exec', command: 'touch a' }
      expect(canAlwaysAllow({ ...exec, noAlwaysAllow: true })).toBe(false)
      expect(canAlwaysAllow({ ...exec, noAlwaysAllow: false })).toBe(true)
    })
  })

  describe('approvalFromEvent', () => {
    it('prefers the attached queue item, filling namespace from the frame when absent', () => {
      expect(
        approvalFromEvent({ id: 'a1', namespace: 'exec', approval: { id: 'a1', command: 'ls' } }),
      ).toEqual({ id: 'a1', namespace: 'exec', command: 'ls' })
    })
    it('maps the summary fields when no queue item is attached', () => {
      expect(
        approvalFromEvent({
          id: 'a1',
          namespace: 'acp',
          session_key: 's1',
          tool: 'edit',
          command: 'patch',
          summary: 'Edit a file',
          created_at: 5,
          expires_at: 9,
        }),
      ).toEqual({
        id: 'a1',
        namespace: 'acp',
        sessionKey: 's1',
        toolName: 'edit',
        command: 'patch',
        warning: 'Edit a file',
        created_at: 5,
      })
    })
    it('keeps the audience of a child prompt, attached or from the summary fields', () => {
      const audience = ['agent:main:subagent:s1', 'agent:main:webchat:abc']
      expect(
        approvalFromEvent({
          id: 'a1',
          namespace: 'exec',
          audience_session_keys: audience,
          approval: { id: 'a1', audienceSessionKeys: audience },
        })?.audienceSessionKeys,
      ).toEqual(audience)
      expect(
        approvalFromEvent({
          id: 'a1',
          namespace: 'exec',
          session_key: audience[0],
          audience_session_keys: [...audience, 7, ''],
        }),
      ).toEqual({
        id: 'a1',
        namespace: 'exec',
        sessionKey: audience[0],
        audienceSessionKeys: audience,
      })
    })
    it('falls back to the summary fields when the attached item has no id', () => {
      expect(approvalFromEvent({ id: 'a1', namespace: 'exec', approval: {} })).toEqual({
        id: 'a1',
        namespace: 'exec',
      })
    })
    it('returns null without a usable id', () => {
      expect(approvalFromEvent(null)).toBeNull()
      expect(approvalFromEvent('a1')).toBeNull()
      expect(approvalFromEvent({ namespace: 'exec' })).toBeNull()
      expect(approvalFromEvent({ id: '' })).toBeNull()
    })
  })

  // (_isApprovalBypassMode) / approvals share the elevated-mode
  // model — bypass + full both skip approval prompts; on/'' do not.
  describe('isApprovalBypassMode', () => {
    it('is true only for bypass and full', () => {
      expect(isApprovalBypassMode('bypass')).toBe(true)
      expect(isApprovalBypassMode('full')).toBe(true)
      expect(isApprovalBypassMode('on')).toBe(false)
      expect(isApprovalBypassMode('')).toBe(false)
    })
  })

  describe('setBrowserElevated', () => {
    afterEach(() => {
      useApprovals.setState({ elevatedMode: '' })
    })
    it('persists valid modes under storage version 2 and returns the normalized value', () => {
      expect(setBrowserElevated('bypass')).toBe('bypass')
      expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBe('bypass')
      expect(localStorage.getItem(ELEVATED_MODE_VERSION_KEY)).toBe('2')
    })
    it('clears the keys for an invalid mode', () => {
      localStorage.setItem(ELEVATED_MODE_KEY, 'bypass')
      localStorage.setItem(ELEVATED_MODE_VERSION_KEY, '2')
      expect(setBrowserElevated('nonsense')).toBe('')
      expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBeNull()
      expect(localStorage.getItem(ELEVATED_MODE_VERSION_KEY)).toBeNull()
    })
    it('mirrors the normalized mode into the reactive store slice (backs the readout)', () => {
      setBrowserElevated('bypass')
      expect(useApprovals.getState().elevatedMode).toBe('bypass')
      setBrowserElevated('nonsense')
      expect(useApprovals.getState().elevatedMode).toBe('')
    })
  })

  // The public names (ask | auto | bypass) and the stored tokens they map to.
  describe('permission mode names', () => {
    afterEach(() => {
      useApprovals.setState({ elevatedMode: '' })
      localStorage.clear()
    })
    it('maps each stored token to its public name: the token bypass is Auto, full is Bypass', () => {
      expect(permissionModeOf('on')).toBe('ask')
      expect(permissionModeOf('bypass')).toBe('auto')
      expect(permissionModeOf('full')).toBe('bypass')
      expect(permissionModeOf('')).toBe('')
      expect(permissionModeOf('off')).toBe('')
    })
    it('maps each public choice back to its stored token', () => {
      expect(elevatedForPermissionMode('ask')).toBe('on')
      expect(elevatedForPermissionMode('auto')).toBe('bypass')
      expect(elevatedForPermissionMode('bypass')).toBe('full')
      expect(elevatedForPermissionMode('default')).toBe('')
      // A legacy token is not a public name.
      expect(elevatedForPermissionMode('full')).toBe('')
    })
    it('reads the configured mode: permissions.mode, else the older default_mode, else Auto', () => {
      expect(configuredPermissionMode({ mode: 'ask', default_mode: 'full' })).toBe('ask')
      expect(configuredPermissionMode({ mode: null, default_mode: 'full' })).toBe('bypass')
      expect(configuredPermissionMode({ mode: null, default_mode: 'bypass' })).toBe('auto')
      expect(configuredPermissionMode({ default_mode: 'on' })).toBe('ask')
      expect(configuredPermissionMode({ default_mode: 'off' })).toBe('ask')
      expect(configuredPermissionMode({})).toBe('auto')
      expect(configuredPermissionMode(undefined)).toBe('auto')
    })
    it("stores this browser's choice and reads it back under its public name", () => {
      expect(browserPermissionChoice()).toBe('default')
      expect(setBrowserPermissionChoice('bypass')).toBe('bypass')
      expect(useApprovals.getState().elevatedMode).toBe('full')
      expect(browserPermissionChoice()).toBe('bypass')
      expect(setBrowserPermissionChoice('default')).toBe('default')
      expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBeNull()
    })
    it('hints a chat send with permissionMode only when a choice was made here', () => {
      expect(permissionSourceHint()).toBeNull()
      setBrowserPermissionChoice('auto')
      expect(permissionSourceHint()).toEqual({ permissionMode: 'auto' })
      setBrowserPermissionChoice('ask')
      expect(permissionSourceHint()).toEqual({ permissionMode: 'ask' })
    })
  })

  describe('readBrowserElevated', () => {
    afterEach(() => localStorage.clear())
    it('downgrades a legacy full under an old storage version to bypass', () => {
      localStorage.setItem(ELEVATED_MODE_KEY, 'full')
      localStorage.setItem(ELEVATED_MODE_VERSION_KEY, '1')
      expect(readBrowserElevated()).toBe('bypass')
    })
    it('keeps full under the current storage version and returns "" when unset', () => {
      localStorage.setItem(ELEVATED_MODE_KEY, 'full')
      localStorage.setItem(ELEVATED_MODE_VERSION_KEY, '2')
      expect(readBrowserElevated()).toBe('full')
      localStorage.clear()
      expect(readBrowserElevated()).toBe('')
    })
  })
})
