import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createRef, useEffect } from 'react'
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigate,
  type NavigateFunction,
} from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useConnection } from '@/stores/connection'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import type { DeskProps } from '~/views/trading/desk/useDeskInstruments'
import { ChatView } from './ChatView'
import { homeProjectState } from './home-targets'

// The home had no way to say which agent answers a new chat or which project
// it is filed in; the web console's new-session page has both. Two chips under
// the home's composer now do: the agent is the fresh key's, the project is
// filed before the first message is sent.
const AGENTS = [
  { id: 'main', name: 'Main' },
  { id: 'research', name: 'Research' },
  { id: 'trading', name: 'Trading desk' },
]
const PROJECTS = [
  { project_id: 'p1', name: 'Papers', agent_id: 'research' },
  { project_id: 'p2', name: 'Notes', agent_id: 'main' },
  { project_id: 'desk', name: 'Trading desk', agent_id: 'trading' },
]

let patchFails = false
/** What the chat did, in order: filing must come before the send. */
let order: string[] = []
async function answer(method: string): Promise<unknown> {
  if (method === 'agents.list') return { agents: AGENTS }
  if (method === 'projects.list') return { projects: PROJECTS }
  if (method === 'sessions.patch') {
    order.push('patch')
    if (patchFails) throw new Error('gateway busy')
  }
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

/** Navigates from outside the chat, as the sidebar does. */
const nav: { go: NavigateFunction } = { go: () => {} }
function Where() {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  useEffect(() => {
    nav.go = navigate
  }, [navigate])
  return <output data-testid="where">{decodeURIComponent(pathname)}</output>
}

function mount(
  path: string | { pathname: string; state: unknown } = '/sessions',
  desk: DeskProps | null = null,
) {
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
  patchFails = false
  order = []
  transcript.send.mockReset()
  transcript.send.mockImplementation(() => order.push('send'))
  transcript.key = ''
  rpc.call.mockClear()
  useConnection.getState().setState('connected')
  useGateway.setState({ status: { state: 'running', pid: 1, url: 'http://x', error: null } })
  useUi.setState({ settingsOpen: false, openFolders: new Set() })
})

describe('ChatView · the home’s agent and project', () => {
  it('starts under the default agent, in no project', async () => {
    mount()
    await listed()
    expect(transcript.key).toMatch(/^agent:main:webchat:/)
    expect(targets().getByRole('button', { name: 'Project: No project' })).toBeTruthy()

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

  it('files the chat in the picked project before its first message', async () => {
    mount()
    await listed()
    await pick(/^Project: No project$/, 'Notes')
    expect(targets().getByRole('button', { name: 'Project: Notes' })).toBeTruthy()

    await typeAndSend('hello')

    expect(patches()).toEqual([{ key: transcript.key, projectId: 'p2' }])
    expect(order).toEqual(['patch', 'send'])
    // Filing created the row, so the send must not ask the gateway for a new one.
    expect(transcript.send).toHaveBeenCalledWith('hello', [], null)
    expect(useUi.getState().openFolders.has('p2')).toBe(true)
  })

  it('a project brings its own agent, unless one was already picked', async () => {
    mount()
    await listed()
    await pick(/^Project: No project$/, 'Papers')
    expect(targets().getByRole('button', { name: 'Agent: Research' })).toBeTruthy()
    expect(transcript.key).toMatch(/^agent:research:webchat:/)

    // Back out of the project: back to the default agent.
    await pick(/^Project: Papers$/, 'No project')
    expect(targets().getByRole('button', { name: 'Agent: Main' })).toBeTruthy()

    // An agent the user chose stays whatever the project.
    await pick(/^Agent: Main$/, 'Main')
    await pick(/^Agent: Main$/, 'Research')
    await pick(/^Project: No project$/, 'Notes')
    expect(targets().getByRole('button', { name: 'Agent: Research' })).toBeTruthy()
    await typeAndSend('hello')
    expect(patches()).toEqual([{ key: transcript.key, projectId: 'p2' }])
    expect(transcript.key).toMatch(/^agent:research:webchat:/)
  })

  // A project's "+" used to create the chat at once under the project's agent,
  // which could then never be changed. It now lands here with the project and
  // its agent chosen; both chips still work, and the first send files it.
  describe('from a project’s New chat', () => {
    const PAPERS = homeProjectState({ id: 'p1', name: 'Papers' }, 'research')

    it('opens on the project and its agent, and the agent can still change', async () => {
      mount({ pathname: '/sessions', state: PAPERS })
      await waitFor(() =>
        expect(targets().getByRole('button', { name: 'Agent: Research' })).toBeTruthy(),
      )
      expect(targets().getByRole('button', { name: 'Project: Papers' })).toBeTruthy()
      expect(transcript.key).toMatch(/^agent:research:webchat:/)
      expect(rpc.call).not.toHaveBeenCalledWith('sessions.create', expect.anything())

      await pick(/^Agent: Research$/, 'Main')
      expect(targets().getByRole('button', { name: 'Project: Papers' })).toBeTruthy()
      expect(transcript.key).toMatch(/^agent:main:webchat:/)

      await typeAndSend('hello')
      expect(patches()).toEqual([{ key: transcript.key, projectId: 'p1' }])
      expect(order).toEqual(['patch', 'send'])
      expect(transcript.key).toMatch(/^agent:main:webchat:/)
    })

    it('takes it while the home is already on screen', async () => {
      mount()
      await listed()
      await act(async () => {
        void nav.go('/sessions', { state: PAPERS })
      })
      expect(targets().getByRole('button', { name: 'Agent: Research' })).toBeTruthy()
      expect(targets().getByRole('button', { name: 'Project: Papers' })).toBeTruthy()
      expect(transcript.key).toMatch(/^agent:research:webchat:/)
    })

    it('takes it from an open chat, and the next plain home starts afresh', async () => {
      mount('/sessions/agent:main:webchat:old')
      await act(async () => {
        void nav.go('/sessions', { state: PAPERS })
      })
      await waitFor(() =>
        expect(targets().getByRole('button', { name: 'Project: Papers' })).toBeTruthy(),
      )
      expect(targets().getByRole('button', { name: 'Agent: Research' })).toBeTruthy()

      // A plain New chat afterwards: no project, and the agent that only came
      // with the project goes with it.
      await act(async () => {
        void nav.go('/sessions/agent:main:webchat:old')
      })
      await act(async () => {
        void nav.go('/sessions')
      })
      expect(targets().getByRole('button', { name: 'Project: No project' })).toBeTruthy()
      expect(targets().getByRole('button', { name: 'Agent: Main' })).toBeTruthy()
    })
  })

  it('does not offer the Trading desk’s project', async () => {
    mount()
    await listed()
    fireEvent.click(targets().getByRole('button', { name: 'Project: No project' }))
    const menu = within(screen.getByRole('menu', { name: 'Project' }))
    expect(menu.getAllByRole('menuitemradio').map((item) => item.textContent)).toEqual([
      'No project',
      'Notes',
      'Papers',
    ])
  })

  it('still sends when the project refuses the chat, and says so', async () => {
    patchFails = true
    mount()
    await listed()
    await pick(/^Project: No project$/, 'Notes')
    await typeAndSend('hello')
    expect(order).toEqual(['patch', 'send'])
    expect(transcript.send).toHaveBeenCalledWith('hello', [], null)
    expect(useUi.getState().openFolders.has('p2')).toBe(false)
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

    // The desk's chat has its own agent and its own project.
    const desk = { entering: false, onFirstSend: vi.fn(), onStartFresh: vi.fn() }
    mount('/sessions', desk as unknown as DeskProps)
    expect(screen.queryByRole('group', { name: 'New chat options' })).toBeNull()
  })
})
