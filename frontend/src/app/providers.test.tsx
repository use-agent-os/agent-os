import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AppProviders } from './providers'
import { operatorAuthFor } from '@/lib/operator-proof'

// Class instance methods delegate to shared spies so tests can assert on
// connect regardless of which WsRpcClient instance AppProviders creates.
const connectMock = vi.fn()
const onMock = vi.fn<(event: string, handler: (...args: unknown[]) => void) => () => void>(
  () => () => {},
)
const callMock = vi.fn().mockResolvedValue({})
vi.mock('@/lib/ws-rpc', () => ({
  WsRpcClient: class {
    connect = connectMock
    disconnect = vi.fn()
    on = onMock
    call = callMock
    setRequestSigner = vi.fn()
    currentUrl = 'ws://127.0.0.1:18791/ws'
    methods = null
    state = 'connected'
  },
}))

// The approval monitor is a global service wired at app boot onto the app's WS
// client (pushed approval events + a REST backfill on connect). Mock the
// singleton so we can assert start-on-mount / stop-on-unmount without running
// real fetches in the provider tests. vi.mock is hoisted above module init, so
// the spies must be created via vi.hoisted to exist in time.
const { startMock, stopMock } = vi.hoisted(() => ({
  startMock: vi.fn(),
  stopMock: vi.fn(),
}))
vi.mock('@/services/approval-monitor', () => ({
  approvalMonitor: { start: startMock, stop: stopMock },
}))

const BOOTSTRAP = {
  version: '1',
  ws_url: 'ws://127.0.0.1:18791/ws',
  auth_mode: 'token',
  base_path: '/control',
  features: { diagnostics: true },
}

function stubFetchOk() {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => BOOTSTRAP }))
}

function renderProviders() {
  return render(
    <AppProviders>
      <div>child</div>
    </AppProviders>,
  )
}

function setLocation(href: string) {
  const url = new URL(href)
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: {
      href: url.href,
      protocol: url.protocol,
      host: url.host,
      hash: url.hash,
      pathname: url.pathname,
      search: url.search,
    },
  })
}

/** What the last `connect()` presents at its handshake. */
const presented = () => {
  const [url, , auth] = connectMock.mock.calls.at(-1)!
  return auth(url)
}

describe('AppProviders connection settings', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
    sessionStorage.clear()
    connectMock.mockClear()
    callMock.mockReset()
    callMock.mockResolvedValue({})
    onMock.mockClear()
    setLocation('http://localhost:3000/')
  })

  it('reads the auth token from sessionStorage, not localStorage', async () => {
    stubFetchOk()
    sessionStorage.setItem('agentos.wsToken', 'session-tok')
    // A token in localStorage must be ignored — legacy never read that tier.
    localStorage.setItem('agentos.wsToken', 'stale-local-tok')
    renderProviders()
    await waitFor(() =>
      expect(connectMock).toHaveBeenCalledWith(
        'ws://127.0.0.1:18791/ws',
        'session-tok',
        operatorAuthFor,
      ),
    )
  })

  it('connects without a token when sessionStorage has none', async () => {
    stubFetchOk()
    localStorage.setItem('agentos.wsToken', 'stale-local-tok')
    renderProviders()
    await waitFor(() =>
      expect(connectMock).toHaveBeenCalledWith(
        'ws://127.0.0.1:18791/ws',
        undefined,
        operatorAuthFor,
      ),
    )
  })

  it('prefers the stored wsUrl override over bootstrap ws_url', async () => {
    stubFetchOk()
    localStorage.setItem('agentos.wsUrl', 'ws://10.0.0.5:19999/ws')
    renderProviders()
    await waitFor(() =>
      expect(connectMock).toHaveBeenCalledWith(
        'ws://10.0.0.5:19999/ws',
        undefined,
        operatorAuthFor,
      ),
    )
  })

  it('renders the shell and connects with the location default when bootstrap fetch rejects', async () => {
    // Legacy bootstrap was server-inlined and could not fail; the shell always
    // rendered and autoConnect used the location-derived default WS URL.
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
    renderProviders()
    await waitFor(() => expect(screen.getByText('child')).toBeInTheDocument())
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    expect(connectMock).toHaveBeenCalledWith(
      `${proto}//${location.host}/ws`,
      undefined,
      operatorAuthFor,
    )
  })

  it('connects with the location-derived wss default when bootstrap ws_url downgrades a same-host https page to ws://', async () => {
    // Proxy dropped x-forwarded-proto → server emitted ws:// for an https page.
    setLocation('https://console.example.com/control/')
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ ...BOOTSTRAP, ws_url: 'ws://console.example.com/ws' }),
      }),
    )
    renderProviders()
    await waitFor(() =>
      expect(connectMock).toHaveBeenCalledWith(
        'wss://console.example.com/ws',
        undefined,
        operatorAuthFor,
      ),
    )
  })

  it('sends the operator proof to the console’s own loopback gateway, and only there', async () => {
    stubFetchOk()
    localStorage.setItem('agentos.operatorProof', 'tab-proof')
    sessionStorage.setItem('agentos.operatorSecret', 's3cret')
    setLocation('http://127.0.0.1:18791/control/')
    const own = renderProviders()
    await waitFor(() =>
      expect(connectMock).toHaveBeenCalledWith(
        'ws://127.0.0.1:18791/ws',
        undefined,
        operatorAuthFor,
      ),
    )
    expect(presented()).toEqual({ operatorSecret: 's3cret', operatorProof: 'tab-proof' })
    own.unmount()
    connectMock.mockClear()
    // A gateway the user configured elsewhere gets neither.
    localStorage.setItem('agentos.wsUrl', 'ws://10.0.0.5:19999/ws')
    renderProviders()
    await waitFor(() =>
      expect(connectMock).toHaveBeenCalledWith(
        'ws://10.0.0.5:19999/ws',
        undefined,
        operatorAuthFor,
      ),
    )
    expect(presented()).toBeNull()
  })

  it('does not send the proof when the page is not the gateway’s own origin', async () => {
    stubFetchOk() // ws://127.0.0.1:18791 while the page is localhost:3000 (a dev server)
    localStorage.setItem('agentos.operatorProof', 'tab-proof')
    renderProviders()
    await waitFor(() =>
      expect(connectMock).toHaveBeenCalledWith(
        'ws://127.0.0.1:18791/ws',
        undefined,
        operatorAuthFor,
      ),
    )
    expect(presented()).toBeNull()
  })

  it('redeems an unlock link’s nonce after the first hello and removes it from the address', async () => {
    stubFetchOk()
    setLocation('http://127.0.0.1:18791/control/#unlock=one-shot')
    window.history.replaceState = vi.fn()
    callMock.mockResolvedValue({ proof: 'tab-proof' })
    renderProviders()
    await waitFor(() => expect(connectMock).toHaveBeenCalled())
    // Nothing is sent before a hello; the nonce is never part of the handshake.
    expect(callMock).not.toHaveBeenCalledWith('operator.unlock.redeem', expect.anything())
    expect(JSON.stringify(connectMock.mock.calls)).not.toContain('one-shot')
    const hello = onMock.mock.calls.filter(([event]) => event === '_hello').map(([, h]) => h)
    hello.forEach((handler) => handler({ auth: { operator: { proved: false, via: 'unbound' } } }))
    await waitFor(() =>
      expect(callMock).toHaveBeenCalledWith('operator.unlock.redeem', {
        nonce: 'one-shot',
        label: expect.any(String),
      }),
    )
    await waitFor(() => expect(localStorage.getItem('agentos.operatorProof')).toBe('tab-proof'))
    expect(
      callMock.mock.calls.filter(([method]) => method === 'operator.unlock.redeem'),
    ).toHaveLength(1)
  })

  it('renders the shell and connects when bootstrap responds non-ok', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 503 }))
    renderProviders()
    await waitFor(() => expect(screen.getByText('child')).toBeInTheDocument())
    expect(connectMock).toHaveBeenCalledTimes(1)
  })
})

// approval_monitor.js — the global approval monitor starts at app boot on the
// app's WS client and is torn down with the app tree.
describe('AppProviders approval monitor wiring', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    startMock.mockClear()
    stopMock.mockClear()
  })

  it('starts the approval monitor on mount with the app rpc client and stops it on unmount', async () => {
    stubFetchOk()
    const view = renderProviders()
    await waitFor(() => expect(screen.getByText('child')).toBeInTheDocument())
    expect(startMock).toHaveBeenCalledTimes(1)
    // The same client the app connects: approval events arrive on it.
    expect(startMock).toHaveBeenCalledWith(expect.objectContaining({ connect: connectMock }))
    expect(stopMock).not.toHaveBeenCalled()
    view.unmount()
    expect(stopMock).toHaveBeenCalledTimes(1)
  })
})

describe('AppProviders inbox sources wiring', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    onMock.mockClear()
    callMock.mockClear()
  })

  /** Every handler the app registered for `event`, called with `args`. */
  function emit(event: string, ...args: unknown[]) {
    for (const [name, handler] of onMock.mock.calls) if (name === event) handler(...args)
  }

  const methodsCalled = () => callMock.mock.calls.map(([method]) => method as string)

  it('reads pairing requests and MCP sign-ins on hello, and pairing again on activity.changed', async () => {
    stubFetchOk()
    renderProviders()
    await waitFor(() => expect(screen.getByText('child')).toBeInTheDocument())

    emit('_hello', {})
    await waitFor(() => expect(methodsCalled()).toContain('channels.pairing.list'))
    expect(methodsCalled()).toContain('mcp.status')

    const reads = () => methodsCalled().filter((m) => m === 'channels.pairing.list').length
    const before = reads()
    emit('activity.changed', { reasons: ['pairing'] })
    await waitFor(() => expect(reads()).toBe(before + 1))
  })
})
