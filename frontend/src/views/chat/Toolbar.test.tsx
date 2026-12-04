import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'
import { Toolbar } from './Toolbar'
import {
  approvalMonitor,
  ELEVATED_MODE_KEY,
  ELEVATED_MODE_VERSION_KEY,
  useApprovals,
} from '@/services/approval-monitor'
import { ROUTER_FX_PREF_KEY, type RouterFxPref } from './transcript/routerFx'

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() },
}))

const mockRpc = {
  waitForConnection: vi.fn().mockResolvedValue(undefined),
  call: vi.fn(),
}
vi.mock('@/app/providers', () => ({
  useRpc: () => mockRpc,
  useBootstrap: () => ({
    version: '1',
    ws_url: 'ws://127.0.0.1:18791/ws',
    auth_mode: 'none',
    base_path: '/control',
    features: {},
  }),
}))

const SESSION = 'agent:main:webchat:default'

function render(ui: React.ReactElement) {
  return rtlRender(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>,
  )
}

function configWith(overrides: Record<string, unknown> = {}) {
  return {
    agentos_router: { enabled: false, rollout_phase: 'observe' },
    permissions: { mode: null },
    ...overrides,
  }
}

function rpcRouter(config: Record<string, unknown>, usage: unknown = { sessions: [] }) {
  mockRpc.call.mockImplementation((method: string) => {
    if (method === 'config.get') return Promise.resolve(config)
    if (method === 'usage.status') return Promise.resolve(usage)
    if (method === 'config.patch.safe') return Promise.resolve({})
    return Promise.resolve({})
  })
}

function fetchOk(
  body: unknown = { mode: 'bypass', permissionMode: 'auto', resolvedPending: 0 },
  status = 200,
) {
  return vi.fn().mockResolvedValue({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response)
}

describe('Toolbar', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    useApprovals.setState({ elevatedMode: '' })
    mockRpc.call.mockReset()
    mockRpc.waitForConnection.mockReset().mockResolvedValue(undefined)
    rpcRouter(configWith())
    vi.mocked(toast.info).mockClear()
    vi.mocked(toast.warning).mockClear()
    vi.mocked(toast.error).mockClear()
    vi.mocked(toast.success).mockClear()
  })
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('offers Default, Ask, Auto and Bypass permissions, with Default chosen', async () => {
    render(<Toolbar sessionKey={SESSION} />)
    // The setting is unset in this config, so Default follows Auto.
    expect(await screen.findByRole('radio', { name: 'Default (Auto)' })).toBeChecked()
    expect(screen.getAllByRole('radio').map((pill) => pill.textContent)).toEqual([
      'Default (Auto)',
      'Ask',
      'Auto',
      'Bypass permissions',
    ])
  })

  it('picking Ask POSTs permissionMode to /api/elevated-mode without a confirm', async () => {
    sessionStorage.setItem('agentos.wsToken', 'session-token')
    const fetchSpy = fetchOk({ mode: 'on', permissionMode: 'ask', resolvedPending: 0 })
    vi.stubGlobal('fetch', fetchSpy)
    render(<Toolbar sessionKey={SESSION} />)

    fireEvent.click(await screen.findByRole('radio', { name: 'Ask' }))

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        '/api/elevated-mode',
        expect.objectContaining({
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: 'Bearer session-token',
          },
          credentials: 'same-origin',
        }),
      )
    })
    // The body carries the public name only: never a legacy `mode` token.
    const body = JSON.parse((fetchSpy.mock.calls[0]![1] as RequestInit).body as string)
    expect(body).toEqual({ sessionKey: SESSION, permissionMode: 'ask' })
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(await screen.findByRole('radio', { name: 'Ask' })).toBeChecked()
    expect(vi.mocked(toast.info)).toHaveBeenCalledWith('Permission mode: Ask', expect.anything())
  })

  it('picking Auto sends permissionMode "auto", not the legacy token of the same meaning', async () => {
    const fetchSpy = fetchOk({ mode: 'bypass', permissionMode: 'auto', resolvedPending: 0 })
    vi.stubGlobal('fetch', fetchSpy)
    render(<Toolbar sessionKey={SESSION} />)

    fireEvent.click(await screen.findByRole('radio', { name: 'Auto' }))

    await waitFor(() => expect(fetchSpy).toHaveBeenCalled())
    const body = JSON.parse((fetchSpy.mock.calls[0]![1] as RequestInit).body as string)
    expect(body).toEqual({ sessionKey: SESSION, permissionMode: 'auto' })
  })

  it('Bypass permissions is confirmed with a warning before it is sent', async () => {
    const fetchSpy = fetchOk({ mode: 'full', permissionMode: 'bypass', resolvedPending: 0 })
    vi.stubGlobal('fetch', fetchSpy)
    render(<Toolbar sessionKey={SESSION} />)

    fireEvent.click(await screen.findByRole('radio', { name: 'Bypass permissions' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/delete files, run any command/)
    expect(fetchSpy).not.toHaveBeenCalled()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Bypass permissions' }))

    await waitFor(() => expect(fetchSpy).toHaveBeenCalled())
    const body = JSON.parse((fetchSpy.mock.calls[0]![1] as RequestInit).body as string)
    expect(body).toEqual({ sessionKey: SESSION, permissionMode: 'bypass' })
    // Stored as the token Bypass permissions travels as, under version 2.
    expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBe('full')
    expect(localStorage.getItem(ELEVATED_MODE_VERSION_KEY)).toBe('2')
    const pill = await screen.findByRole('radio', { name: 'Bypass permissions' })
    expect(pill).toBeChecked()
    expect(pill).toHaveClass('is-active')
    expect(vi.mocked(toast.warning)).toHaveBeenCalledWith(
      'Permission mode: Bypass permissions',
      expect.anything(),
    )
  })

  it('cancelling the Bypass permissions confirm changes nothing', async () => {
    const fetchSpy = fetchOk()
    vi.stubGlobal('fetch', fetchSpy)
    render(<Toolbar sessionKey={SESSION} />)

    fireEvent.click(await screen.findByRole('radio', { name: 'Bypass permissions' }))
    fireEvent.click(await screen.findByRole('button', { name: /cancel/i }))

    expect(fetchSpy).not.toHaveBeenCalled()
    expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBeNull()
    expect(screen.getByRole('radio', { name: 'Default (Auto)' })).toBeChecked()
  })

  it('going back to Default POSTs permissionMode "default" and removes storage', async () => {
    // Seed an active Auto (stored as the token `bypass`) into the shared store.
    useApprovals.setState({ elevatedMode: 'bypass' })
    localStorage.setItem(ELEVATED_MODE_KEY, 'bypass')
    localStorage.setItem(ELEVATED_MODE_VERSION_KEY, '2')
    const fetchSpy = fetchOk({ mode: 'off', permissionMode: 'default', resolvedPending: 0 })
    vi.stubGlobal('fetch', fetchSpy)
    render(<Toolbar sessionKey={SESSION} />)

    // The stored token `bypass` shows as Auto, never as Bypass permissions.
    expect(await screen.findByRole('radio', { name: 'Auto' })).toBeChecked()
    fireEvent.click(screen.getByRole('radio', { name: /^Default/ }))

    await waitFor(() => {
      const body = JSON.parse((fetchSpy.mock.calls[0]![1] as RequestInit).body as string)
      expect(body).toEqual({ sessionKey: SESSION, permissionMode: 'default' })
    })
    expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBeNull()
    expect(await screen.findByRole('radio', { name: /^Default/ })).toBeChecked()
  })

  it('latches the pills disabled and clears storage when the POST returns 403', async () => {
    const fetchSpy = fetchOk({ error: 'control connection required' }, 403)
    vi.stubGlobal('fetch', fetchSpy)
    render(<Toolbar sessionKey={SESSION} />)

    fireEvent.click(await screen.findByRole('radio', { name: 'Ask' }))

    await waitFor(() =>
      expect(screen.getByRole('radio', { name: 'Ask' })).toHaveAttribute('aria-disabled', 'true'),
    )
    expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBeNull()
    expect(screen.getByRole('radio', { name: /^Default/ })).toBeChecked()
    // A latched control sends nothing more.
    fireEvent.click(screen.getByRole('radio', { name: 'Auto' }))
    expect(fetchSpy).toHaveBeenCalledTimes(1)
  })

  it('names the configured permissions.mode on the Default pill', async () => {
    rpcRouter(configWith({ permissions: { mode: 'ask' } }))
    render(<Toolbar sessionKey={SESSION} />)
    expect(await screen.findByRole('radio', { name: 'Default (Ask)' })).toBeChecked()
  })

  it('reads an older config: the legacy default_mode "full" is Bypass permissions', async () => {
    rpcRouter(configWith({ permissions: { mode: null, default_mode: 'full' } }))
    const { container } = render(<Toolbar sessionKey={SESSION} />)
    expect(await screen.findByRole('radio', { name: 'Default (Bypass permissions)' })).toBeChecked()
    // The mode in force is Bypass permissions: the toolbar shows its hazard state.
    expect(container.querySelector('.chat-toolbar')).toHaveAttribute('data-bypass', 'on')
  })

  it('loads the Pilot Router checked state from config.get (enabled + full)', async () => {
    rpcRouter(configWith({ agentos_router: { enabled: true, rollout_phase: 'full' } }))
    render(<Toolbar sessionKey={SESSION} />)
    await waitFor(() => {
      expect(screen.getByRole('checkbox', { name: /pilot router/i })).toBeChecked()
    })
  })

  it('toggling Pilot Router calls config.patch.safe with the enabled patches', async () => {
    render(<Toolbar sessionKey={SESSION} />)
    const toggle = await screen.findByRole('checkbox', { name: /pilot router/i })
    await waitFor(() => expect(toggle).not.toBeChecked())

    fireEvent.click(toggle)

    await waitFor(() => {
      expect(mockRpc.call).toHaveBeenCalledWith('config.patch.safe', {
        patches: {
          'agentos_router.enabled': true,
          'agentos_router.rollout_phase': 'full',
        },
      })
    })
  })

  it('reverts the Pilot Router toggle when config.patch.safe fails', async () => {
    mockRpc.call.mockImplementation((method: string) => {
      if (method === 'config.get') return Promise.resolve(configWith())
      if (method === 'usage.status') return Promise.resolve({ sessions: [] })
      if (method === 'config.patch.safe') return Promise.reject(new Error('boom'))
      return Promise.resolve({})
    })
    render(<Toolbar sessionKey={SESSION} />)
    const toggle = await screen.findByRole('checkbox', { name: /pilot router/i })
    await waitFor(() => expect(toggle).not.toBeChecked())

    fireEvent.click(toggle)

    await waitFor(() => expect(vi.mocked(toast.error)).toHaveBeenCalled())
    expect(toggle).not.toBeChecked()
  })

  it('re-polls approvals immediately when the mode POST reports resolvedPending', async () => {
    // resolvedPending>0 auto-approved pending items, so the
    // badge/modal must refresh now rather than on the next ~1.5s tick.
    const pollSpy = vi.spyOn(approvalMonitor, 'pollNow').mockResolvedValue(undefined)
    const fetchSpy = fetchOk({ mode: 'full', permissionMode: 'bypass', resolvedPending: 3 })
    vi.stubGlobal('fetch', fetchSpy)
    render(<Toolbar sessionKey={SESSION} />)

    fireEvent.click(await screen.findByRole('radio', { name: 'Bypass permissions' }))
    fireEvent.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: 'Bypass permissions',
      }),
    )

    await waitFor(() => expect(pollSpy).toHaveBeenCalledTimes(1))
  })

  it('does NOT re-poll approvals when resolvedPending is 0', async () => {
    const pollSpy = vi.spyOn(approvalMonitor, 'pollNow').mockResolvedValue(undefined)
    const fetchSpy = fetchOk({ mode: 'bypass', permissionMode: 'auto', resolvedPending: 0 })
    vi.stubGlobal('fetch', fetchSpy)
    render(<Toolbar sessionKey={SESSION} />)

    fireEvent.click(await screen.findByRole('radio', { name: 'Auto' }))

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        '/api/elevated-mode',
        expect.objectContaining({ method: 'POST' }),
      )
    })
    expect(pollSpy).not.toHaveBeenCalled()
  })

  it('reflects the stored Visual-effects pref (OFF) on mount', async () => {
    // hydrate the toggle from the stored `agentos-router-fx`.
    localStorage.setItem(ROUTER_FX_PREF_KEY, JSON.stringify({ enabled: false }))
    render(<Toolbar sessionKey={SESSION} />)
    const toggle = await screen.findByRole('checkbox', { name: /visual effects/i })
    expect(toggle).not.toBeChecked()
  })

  it('Visual effects defaults ON when no pref is stored', async () => {
    render(<Toolbar sessionKey={SESSION} />)
    const toggle = await screen.findByRole('checkbox', { name: /visual effects/i })
    expect(toggle).toBeChecked()
  })

  it('leaves the Visual effects row out when the host has no router-fx strip', async () => {
    render(<Toolbar sessionKey={SESSION} showVisualEffects={false} />)
    // The other switches still render; only Visual effects is gone.
    await screen.findByRole('checkbox', { name: /pilot router/i })
    expect(screen.getByRole('checkbox', { name: /plan mode/i })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: /visual effects/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/visual effects/i)).not.toBeInTheDocument()
  })

  it('toggling Visual effects OFF writes the agentos-router-fx pref shape', async () => {
    // write `{enabled}` under the exact key.
    render(<Toolbar sessionKey={SESSION} />)
    const toggle = await screen.findByRole('checkbox', { name: /visual effects/i })
    expect(toggle).toBeChecked()

    fireEvent.click(toggle)

    await waitFor(() => expect(toggle).not.toBeChecked())
    expect(JSON.parse(localStorage.getItem(ROUTER_FX_PREF_KEY)!)).toEqual({ enabled: false })
    expect(vi.mocked(toast.info)).toHaveBeenCalledWith('Visual effects: OFF')
  })

  it('delegates to the controller setter (live pref) when threaded in', async () => {
    // The controller mutates its LIVE `_routerFx` object + persists, so an
    // already-mounted engine picks up the change. Here we assert
    // the toolbar routes the toggle to that setter rather than persisting itself.
    const setEnabled = vi.fn((enabled: boolean) => {
      const pref: RouterFxPref = { enabled, variant: 'default' }
      // Mimic the controller's setRouterFxEnabled: mutate + save.
      localStorage.setItem(ROUTER_FX_PREF_KEY, JSON.stringify({ enabled: pref.enabled }))
    })
    render(<Toolbar sessionKey={SESSION} routerFxEnabled onRouterFxToggle={setEnabled} />)
    const toggle = await screen.findByRole('checkbox', { name: /visual effects/i })
    expect(toggle).toBeChecked()

    fireEvent.click(toggle)

    await waitFor(() => expect(toggle).not.toBeChecked())
    expect(setEnabled).toHaveBeenCalledWith(false)
    expect(JSON.parse(localStorage.getItem(ROUTER_FX_PREF_KEY)!)).toEqual({ enabled: false })
  })

  it('reflects the live routerFxEnabled prop on mount over localStorage', async () => {
    // the toggle mirrors the live `_routerFx.enabled`.
    localStorage.setItem(ROUTER_FX_PREF_KEY, JSON.stringify({ enabled: true }))
    render(<Toolbar sessionKey={SESSION} routerFxEnabled={false} onRouterFxToggle={vi.fn()} />)
    const toggle = await screen.findByRole('checkbox', { name: /visual effects/i })
    expect(toggle).not.toBeChecked()
  })

  it('updates the mounted Visual-effects switch when the live preference prop refreshes', async () => {
    const view = render(<Toolbar sessionKey={SESSION} routerFxEnabled onRouterFxToggle={vi.fn()} />)
    const toggle = await screen.findByRole('checkbox', { name: /visual effects/i })
    expect(toggle).toBeChecked()

    view.rerender(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <Toolbar sessionKey={SESSION} routerFxEnabled={false} onRouterFxToggle={vi.fn()} />
      </QueryClientProvider>,
    )

    await waitFor(() => expect(toggle).not.toBeChecked())
  })

  it('renders the usage readout from usage.status for the current session', async () => {
    rpcRouter(configWith(), {
      sessions: [
        {
          session: SESSION,
          input_tokens: 1200,
          output_tokens: 3400,
          cost_usd: 0.0123,
          model: 'gpt-x',
        },
      ],
    })
    render(<Toolbar sessionKey={SESSION} />)
    const readout = await screen.findByRole('group', { name: /session usage/i })
    await waitFor(() => expect(readout).toHaveTextContent(/gpt-x/))
    expect(readout).toHaveTextContent('Session usage')
    expect(readout.querySelector('.chat-toolbar-usage-model-value')).toHaveAttribute(
      'title',
      'gpt-x',
    )
    expect(readout.querySelectorAll('.chat-toolbar-usage-metric')).toHaveLength(3)
    // Input + output tokens surface in the readout.
    expect(readout).toHaveTextContent(/1,?200/)
    expect(readout).toHaveTextContent(/3,?400/)
  })
})
