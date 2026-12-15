import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createRef } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useApprovals } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { useGateway } from '~/stores/gateway'
import type { DeskProps } from '~/views/trading/desk/useDeskInstruments'
import { ChatView } from './ChatView'

// Issue #3548: the console's Run modes (permission mode, Pilot Router,
// session usage) were unreachable from the desktop chat. ChatView now
// mounts the console's Toolbar behind the composer's sliders button, for the
// live session, without the Visual effects switch (the desktop never runs the
// router-fx strip).
const KEY = 'agent:main:webchat:run-modes-test'
const rpc = {
  waitForConnection: vi.fn(async () => {}),
  call: vi.fn(async (method: string): Promise<unknown> => {
    if (method === 'config.get') {
      return {
        agentos_router: { enabled: true, rollout_phase: 'full' },
        permissions: { mode: null },
      }
    }
    if (method === 'usage.status') {
      return {
        sessions: [{ sessionKey: KEY, model: 'claude-x', inputTokens: 1200, outputTokens: 340 }],
      }
    }
    if (method === 'commands.list_for_surface') return { commands: [] }
    return {}
  }),
  on: vi.fn(() => () => {}),
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('@/views/chat/RoutePicker', () => ({ RoutePicker: () => null }))
// The composer asks the gateway whether voice input is on; this file counts
// the Run modes' own HTTP calls, so that question is answered here.
vi.mock('~/lib/voice-input', async (importOriginal) => ({
  ...(await importOriginal<typeof import('~/lib/voice-input')>()),
  fetchVoiceAvailable: async () => false,
}))

vi.mock('@/views/chat/useTranscript', () => ({
  useTranscript: () => ({
    containerRef: createRef(),
    routerFxDockRef: createRef(),
    send: vi.fn(),
    abort: vi.fn(),
    busy: false,
    routerFxEnabled: false,
    setRouterFxEnabled: vi.fn(),
    history: [],
    runState: { status: 'idle', label: '' },
    pinnedToTail: true,
    scrollToTail: vi.fn(),
    isCompactInFlightForCurrentSession: () => false,
    setStreamIdlePausedForApproval: vi.fn(),
    setPendingDelegates: vi.fn(),
  }),
}))

vi.mock('~/views/trading/desk/useDeskInstruments', () => ({
  useDeskInstruments: () => ({
    region: null,
    dockAbove: null,
    seats: null,
    placeholder: undefined,
    still: false,
    modal: null,
    emptyHint: null,
    onFocusChange: () => {},
  }),
}))

function mount(desk: DeskProps | null = null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={[`/sessions/${encodeURIComponent(KEY)}`]}>
      <QueryClientProvider client={client}>
        <Routes>
          <Route path="/sessions/:key?" element={<ChatView desk={desk} />} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

function openRunModes() {
  fireEvent.click(screen.getByRole('button', { name: 'Run modes' }))
  return screen.getByRole('dialog', { name: 'Run modes' })
}

const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
  async () => new Response(JSON.stringify({ ok: true }), { status: 200 }),
)

beforeEach(() => {
  rpc.call.mockClear()
  fetchMock.mockClear()
  vi.stubGlobal('fetch', fetchMock)
  localStorage.clear()
  useApprovals.setState({ elevatedMode: '' })
  useConnection.getState().setState('connected')
  useGateway.setState({ status: { state: 'running', pid: 1, url: 'http://x', error: null } })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ChatView · Run modes', () => {
  it.each([
    ['Chat mode', null],
    [
      'Trade mode',
      { entering: false, onFirstSend: vi.fn(), onStartFresh: vi.fn() } as unknown as DeskProps,
    ],
  ])('shows the session controls without Visual effects in %s', async (_mode, desk) => {
    mount(desk)
    const popover = openRunModes()

    // One permission-mode control with the three public names; an unset
    // `permissions.mode` is Auto, and a fresh session follows it.
    const modes = within(popover).getByRole('radiogroup', { name: 'Permission mode' })
    await within(modes).findByRole('radio', { name: 'Default (Auto)' })
    expect(
      within(modes)
        .getAllByRole('radio')
        .map((r) => r.querySelector('.chat-mode-option-label')?.textContent),
    ).toEqual(['Default (Auto)', 'Ask', 'Auto', 'Bypass permissions'])
    // Each choice says what it does, as the web console's menu does.
    expect(within(modes).getByRole('radio', { name: 'Auto' })).toHaveAccessibleDescription(
      /cannot be undone/,
    )
    expect(within(modes).getByRole('radio', { name: 'Default (Auto)' })).toBeChecked()
    expect(popover).not.toHaveTextContent(/elevated|execution mode/i)
    const router = await within(popover).findByRole('checkbox', { name: 'Pilot Router' })
    await waitFor(() => expect(router).toBeChecked())
    expect(within(popover).queryByRole('checkbox', { name: /plan mode/i })).toBeNull()
    expect(within(popover).queryByRole('checkbox', { name: /visual effects/i })).toBeNull()
    expect(within(popover).queryByText(/visual effects/i)).toBeNull()

    // Usage is read for the live session, not a default one.
    await within(popover).findByText('claude-x')
    expect(rpc.call).toHaveBeenCalledWith('usage.status', { sessionKey: KEY })
    expect(rpc.call).not.toHaveBeenCalledWith('plan.mode.get', expect.anything())
  })

  it('a mode other than Bypass permissions applies at once, as permissionMode', async () => {
    mount()
    const popover = openRunModes()
    fireEvent.click(within(popover).getByRole('radio', { name: 'Ask' }))

    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    const [url, init] = fetchMock.mock.calls[0]!
    expect(String(url)).toMatch(/\/api\/elevated-mode$/)
    expect(JSON.parse(String(init?.body))).toEqual({ sessionKey: KEY, permissionMode: 'ask' })
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(within(popover).getByRole('radio', { name: 'Ask' })).toBeChecked()
  })

  it('Bypass permissions goes through the confirm and reaches /api/elevated-mode', async () => {
    mount()
    const popover = openRunModes()
    fireEvent.click(within(popover).getByRole('radio', { name: 'Bypass permissions' }))

    const confirm = await screen.findByRole('alertdialog')
    expect(fetchMock).not.toHaveBeenCalled()
    const enable = within(confirm).getByRole('button', { name: 'Bypass permissions' })
    // A real click starts with a mousedown, which lands outside the popover's
    // DOM (the confirm is portalled). It must not tear the confirm down.
    fireEvent.mouseDown(enable)
    fireEvent.click(enable)

    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    const [url, init] = fetchMock.mock.calls[0]!
    expect(String(url)).toMatch(/\/api\/elevated-mode$/)
    // The wire carries the public name; the legacy `mode` token is never sent
    // (its `bypass` means Auto).
    expect(JSON.parse(String(init?.body))).toEqual({ sessionKey: KEY, permissionMode: 'bypass' })
    expect(within(popover).getByRole('radio', { name: 'Bypass permissions' })).toBeChecked()
    expect(screen.getByRole('button', { name: 'Run modes' })).toHaveAttribute(
      'aria-expanded',
      'true',
    )
  })
})
