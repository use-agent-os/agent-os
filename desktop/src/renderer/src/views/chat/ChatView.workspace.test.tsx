import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createRef, useEffect } from 'react'
import { MemoryRouter, Route, Routes, useNavigate, type NavigateFunction } from 'react-router'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BrowserOpen, WorkspacePathOpen } from '@/views/chat/transcript/tools'
import { useConnection } from '@/stores/connection'
import { useGateway } from '~/stores/gateway'
import { resetWorkspacePanelForTests, useWorkspacePanel } from '~/stores/workspace-panel'
import { ChatView } from './ChatView'

// The chat hands the shared transcript three callbacks for the workspace
// panel: "Open in Files" and "Open in Browser" on tool rows, and a signal
// when a write tool finishes. It also binds the panel to its session.
const KEY = 'agent:research:webchat:ws-test'
let methods: readonly string[] | null = null
const resolveReply: { current: unknown } = { current: { path: 'report/q3.md' } }
const rpc = {
  waitForConnection: vi.fn(async () => {}),
  call: vi.fn(async (method: string) => {
    if (method === 'workspace.files.resolve') return resolveReply.current
    return {}
  }),
  on: vi.fn(() => () => {}),
  get methods() {
    return methods
  },
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('@/views/chat/RoutePicker', () => ({ RoutePicker: () => null }))

type Seen = {
  onOpenWorkspacePath?: WorkspacePathOpen | null
  onOpenBrowser?: BrowserOpen | null
  onWorkspaceWrite?: (() => void) | null
}
const seen: Seen = {}

vi.mock('@/views/chat/useTranscript', () => ({
  useTranscript: (opts: Seen) => {
    seen.onOpenWorkspacePath = opts.onOpenWorkspacePath
    seen.onOpenBrowser = opts.onOpenBrowser
    seen.onWorkspaceWrite = opts.onWorkspaceWrite
    return {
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
    }
  },
}))

let client: QueryClient
const router: { navigate: NavigateFunction | null } = { navigate: null }

function Navigator() {
  const navigate = useNavigate()
  useEffect(() => {
    router.navigate = navigate
  }, [navigate])
  return null
}
const navigate = (to: string) => router.navigate!(to)

function mount(key = KEY) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={[`/sessions/${encodeURIComponent(key)}`]}>
      <QueryClientProvider client={client}>
        <Navigator />
        <Routes>
          <Route path="/sessions/:key?" element={<ChatView desk={null} />} />
          <Route path="/flows" element={null} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const panel = () => useWorkspacePanel.getState()
const chip = () => {
  const button = document.createElement('button')
  document.body.appendChild(button)
  return button
}

beforeEach(() => {
  resetWorkspacePanelForTests()
  methods = null
  resolveReply.current = { path: 'report/q3.md' }
  rpc.call.mockClear()
  useConnection.getState().setState('connected')
  useGateway.setState({ status: { state: 'running', pid: 1, url: 'http://x', error: null } })
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('ChatView · workspace panel', () => {
  it('binds the panel to its session and agent, and unbinds on unmount', () => {
    const { unmount } = mount()
    expect(panel()).toMatchObject({ sessionKey: KEY, agentId: 'research' })
    unmount()
    expect(panel()).toMatchObject({ sessionKey: null, agentId: 'main' })
  })

  it('binds a new conversation that has not been sent yet, in the main agent', () => {
    client = new QueryClient()
    render(
      <MemoryRouter initialEntries={['/sessions']}>
        <QueryClientProvider client={client}>
          <Routes>
            <Route path="/sessions/:key?" element={<ChatView desk={null} />} />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(panel().sessionKey).toMatch(/^agent:main:webchat:/)
    expect(panel().agentId).toBe('main')
  })

  it('Open in Files: resolves the path for the agent, then shows it in Files', async () => {
    methods = ['workspace.files.resolve', 'workspace.files.list', 'workspace.files.read']
    mount()
    const opener = chip()
    act(() => seen.onOpenWorkspacePath!('/home/node/.agentos/research/report/q3.md', opener))
    await waitFor(() => expect(panel().reveal?.path).toBe('report/q3.md'))
    expect(rpc.call).toHaveBeenCalledWith('workspace.files.resolve', {
      path: '/home/node/.agentos/research/report/q3.md',
      agentId: 'research',
    })
    expect(panel()).toMatchObject({ open: true, tab: 'files', opener })
  })

  it('Open in Files on an engine without the resolver opens a plain relative path', async () => {
    methods = ['workspace.files.list', 'workspace.files.read']
    mount()
    act(() => seen.onOpenWorkspacePath!('notes/a.md', chip()))
    await waitFor(() => expect(panel().reveal?.path).toBe('notes/a.md'))
    expect(rpc.call).not.toHaveBeenCalledWith('workspace.files.resolve', expect.anything())
  })

  it('a path outside the workspace says so and leaves Files as it was', async () => {
    const info = vi.spyOn(toast, 'info')
    resolveReply.current = { path: null, reason: 'outside' }
    mount()
    act(() => seen.onOpenWorkspacePath!('/etc/hosts', chip()))
    await waitFor(() => expect(info).toHaveBeenCalledWith('/etc/hosts is outside the workspace'))
    expect(panel()).toMatchObject({ open: false, reveal: null })
  })

  it('a hidden path says it is not shown in Files', async () => {
    const info = vi.spyOn(toast, 'info')
    resolveReply.current = { path: null, reason: 'denied' }
    mount()
    act(() => seen.onOpenWorkspacePath!('.env', chip()))
    await waitFor(() =>
      expect(info).toHaveBeenCalledWith('.env is a hidden path and is not shown in Files'),
    )
    expect(panel().open).toBe(false)
  })

  it('Open in Browser opens the panel on Browser', () => {
    mount()
    const opener = chip()
    act(() => seen.onOpenBrowser!(opener))
    expect(panel()).toMatchObject({ open: true, tab: 'browser', opener })
  })

  it('a write refreshes the bound agent’s files at most once per 500 ms', () => {
    vi.useFakeTimers()
    mount()
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    act(() => {
      seen.onWorkspaceWrite!()
      seen.onWorkspaceWrite!()
      seen.onWorkspaceWrite!()
    })
    expect(invalidate).toHaveBeenCalledTimes(1)
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['workspace-files', 'research'] })
    act(() => {
      vi.advanceTimersByTime(499)
    })
    expect(invalidate).toHaveBeenCalledTimes(1)
    act(() => {
      vi.advanceTimersByTime(1)
    })
    // The writes inside the window are not lost: one more refresh at its end.
    expect(invalidate).toHaveBeenCalledTimes(2)
  })

  it('a queued write refresh goes to the agent that wrote, after a switch to another agent', () => {
    vi.useFakeTimers()
    mount()
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    act(() => seen.onWorkspaceWrite!())
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['workspace-files', 'research'] })
    act(() => {
      vi.advanceTimersByTime(100)
      seen.onWorkspaceWrite!()
    })
    expect(invalidate).toHaveBeenCalledTimes(1)

    act(() => {
      void navigate(`/sessions/${encodeURIComponent('agent:ops:webchat:o1')}`)
    })
    expect(panel().agentId).toBe('ops')
    invalidate.mockClear()
    act(() => {
      vi.advanceTimersByTime(400)
    })
    // research's second write lands on research's cache, not on ops'.
    expect(invalidate.mock.calls).toEqual([[{ queryKey: ['workspace-files', 'research'] }]])

    // A write in the new session is the new agent's, with its own window.
    invalidate.mockClear()
    act(() => seen.onWorkspaceWrite!())
    expect(invalidate.mock.calls).toEqual([[{ queryKey: ['workspace-files', 'ops'] }]])
  })

  it('a queued write refresh still lands when the chat goes away first', () => {
    vi.useFakeTimers()
    mount()
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    act(() => {
      seen.onWorkspaceWrite!()
      vi.advanceTimersByTime(100)
      seen.onWorkspaceWrite!()
    })
    expect(invalidate).toHaveBeenCalledTimes(1)
    act(() => {
      void navigate('/flows')
    })
    act(() => {
      vi.advanceTimersByTime(1000)
    })
    expect(invalidate).toHaveBeenCalledTimes(2)
    expect(invalidate).toHaveBeenLastCalledWith({ queryKey: ['workspace-files', 'research'] })
  })

  it('puts the panel toggle last among the session actions', () => {
    const { container } = mount()
    const group = within(container).getByRole('group', { name: 'Chat session controls' })
    const buttons = within(group).getAllByRole('button')
    const toggle = buttons.at(-1)!
    expect(toggle).toHaveAccessibleName('Show workspace panel')
    expect(toggle).toHaveClass('chat-desktop-actions__panel')
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(toggle).toHaveAttribute('aria-controls', 'workspace-panel')
    fireEvent.click(toggle)
    expect(panel().open).toBe(true)
    expect(screen.getByRole('button', { name: 'Hide workspace panel' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  })
})
