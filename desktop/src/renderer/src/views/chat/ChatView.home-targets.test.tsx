import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createRef } from 'react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useConnection } from '@/stores/connection'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import type { DeskProps } from '~/views/trading/desk/useDeskInstruments'
import { ChatView } from './ChatView'
const AGENTS = [
  { id: 'main', name: 'Main' },
  { id: 'research', name: 'Research' },
  { id: 'trading', name: 'Trading desk' },
]
async function answer(method: string): Promise<unknown> {
  if (method === 'agents.list') return { agents: AGENTS }
  return {}
}
const rpc = {
  waitForConnection: vi.fn(async () => {}),
  call: vi.fn(answer),
  on: vi.fn(() => () => {}),
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('@/views/chat/RoutePicker', () => ({ RoutePicker: () => null }))

// The transcript hook is keyed by session: the key it was last given is the
// chat a send would go to.
const transcript = { send: vi.fn(), key: '' }
vi.mock('@/views/chat/useTranscript', () => ({
  useTranscript: (opts: { sessionKey: string }) => {
    transcript.key = opts.sessionKey
    return {
      containerRef: createRef(),
      routerFxDockRef: createRef(),
      send: transcript.send,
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

function Where() {
  const { pathname } = useLocation()
  return <output data-testid="where">{decodeURIComponent(pathname)}</output>
}

function mount(path = '/sessions', desk: DeskProps | null = null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={client}>
        <Routes>
          <Route
            path="/sessions/:key?"
            element={
              <>
                <ChatView desk={desk} />
                <Where />
              </>
            }
          />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const where = () => screen.getByTestId('where').textContent
const targets = () => within(screen.getByRole('group', { name: 'New chat options' }))
const patches = () =>
  rpc.call.mock.calls
    .filter(([method]) => method === 'sessions.patch')
    .map((call) => (call as unknown[])[1])

async function listed() {
  await waitFor(() => expect(targets().getByRole('button', { name: 'Agent: Main' })).toBeTruthy())
}

async function pick(chip: RegExp, item: string) {
  fireEvent.click(targets().getByRole('button', { name: chip }))
  const menu = within(screen.getByRole('menu'))
  await act(async () => {
    fireEvent.click(menu.getByRole('menuitemradio', { name: new RegExp(`^${item}`) }))
  })
}

async function typeAndSend(text: string) {
  const ta = screen.getByRole('textbox')
  fireEvent.change(ta, { target: { value: text } })
  await act(async () => {
    fireEvent.keyDown(ta, { key: 'Enter' })
  })
}

beforeEach(() => {
  transcript.send.mockReset()
  transcript.key = ''
  rpc.call.mockClear()
  useConnection.getState().setState('connected')
  useGateway.setState({ status: { state: 'running', pid: 1, url: 'http://x', error: null } })
  useUi.setState({ settingsOpen: false })
})

describe('ChatView · the home’s agent', () => {
  it('starts under the default agent', async () => {
    mount()
    await listed()
    expect(transcript.key).toMatch(/^agent:main:webchat:/)

    expect(targets().queryByRole('button', { name: /project/i })).toBeNull()
    expect(rpc.call.mock.calls.some(([method]) => method.startsWith('projects.'))).toBe(false)
    await typeAndSend('hello')
    expect(transcript.send).toHaveBeenCalledWith('hello', [], null)
    expect(patches()).toEqual([])
    expect(where()).toBe(`/sessions/${transcript.key}`)
    // Once the chat has started the chips are gone: its header takes over.
    expect(screen.queryByRole('group', { name: 'New chat options' })).toBeNull()
  })

  it('lists the agents, without the Trading desk’s own', async () => {
    mount()
    await listed()
    fireEvent.click(targets().getByRole('button', { name: 'Agent: Main' }))
    const menu = within(screen.getByRole('menu', { name: 'Agent' }))
    expect(menu.getAllByRole('menuitemradio').map((item) => item.textContent)).toEqual([
      'Main',
      'Research',
    ])
    expect(menu.getByRole('menuitemradio', { name: /^Main/ })).toHaveAttribute(
      'aria-checked',
      'true',
    )
  })

  it('runs the new chat under the agent that was picked', async () => {
    mount()
    await listed()
    await pick(/^Agent: Main$/, 'Research')
    expect(targets().getByRole('button', { name: 'Agent: Research' })).toBeTruthy()
    expect(transcript.key).toMatch(/^agent:research:webchat:/)

    await typeAndSend('find the paper')
    expect(transcript.send).toHaveBeenCalledWith('find the paper', [], null)
    expect(where()).toMatch(/^\/sessions\/agent:research:webchat:/)
    expect(patches()).toEqual([])
  })

  it('opens Settings on Agents from the agent menu', async () => {
    mount()
    await listed()
    fireEvent.click(targets().getByRole('button', { name: 'Agent: Main' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Manage agents…' }))
    expect(useUi.getState().settingsOpen).toBe(true)
    expect(useUi.getState().settingsSection).toBe('agents')
  })

  it('shows no chips on a chat that already exists, or at the desk', () => {
    const { unmount } = mount(`/sessions/${encodeURIComponent('agent:main:webchat:existing')}`)
    expect(screen.queryByRole('group', { name: 'New chat options' })).toBeNull()
    unmount()

    // The desk's chat has its own agent.
    const desk = { entering: false, onStartFresh: vi.fn() }
    mount('/sessions', desk as unknown as DeskProps)
    expect(screen.queryByRole('group', { name: 'New chat options' })).toBeNull()
  })
})
