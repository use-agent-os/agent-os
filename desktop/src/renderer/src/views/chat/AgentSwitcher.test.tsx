import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { useConnection } from '@/stores/connection'
import { useOperatorStanding } from '@/lib/operator-standing'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import { ChatView } from './ChatView'

// The catalog's copy can be swapped per test, to tell a label read from it
// from one written into the component.
const copy = vi.hoisted(() => ({ swap: {} as Record<string, string> }))
vi.mock('~/i18n', async (orig) => {
  const real = await orig<typeof import('~/i18n')>()
  return { ...real, t: (key: Parameters<typeof real.t>[0]) => copy.swap[key] ?? real.t(key) }
})

const KEY = 'agent:main:webchat:current'
const NOW = Date.now()
const row = (key: string, extra: Record<string, unknown> = {}) => ({
  key,
  updated_at: NOW,
  ...extra,
})
const AGENTS = [
  { id: 'main', name: 'Main', description: 'The default agent' },
  { id: 'research', name: 'Research', description: 'Digs up sources', model: 'gpt-5' },
  { id: 'writer', name: 'Writer', model: 'sonnet' },
  { id: 'ops', name: 'Ops', enabled: false },
  { id: 'trading', name: 'Trading desk' },
]
let answers: Record<string, unknown>
// What `sessions.list {agentId}` answers; unset, the gateway ignores the param (the old behaviour).
let forAgent: ((params: { agentId: string; limit: number }) => Promise<unknown>) | undefined
const rpc = {
  waitForConnection: vi.fn(async () => {}),
  call: vi.fn(async (method: string, params?: { agentId?: string; limit: number }) =>
    method === 'sessions.list' && params?.agentId && forAgent
      ? forAgent(params as { agentId: string; limit: number })
      : (answers[method] ?? {}),
  ),
  on: vi.fn(() => () => {}),
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('@/views/chat/RoutePicker', () => ({ RoutePicker: () => null }))

function Where() {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  return (
    <>
      <output data-testid="where">{decodeURIComponent(pathname)}</output>
      <button
        type="button"
        data-testid="elsewhere"
        onClick={() => navigate('/sessions/agent:research:webchat:old')}
      />
      <button
        type="button"
        data-testid="elsewhere-main"
        onClick={() => navigate('/sessions/agent:main:webchat:other')}
      />
    </>
  )
}

let slot: HTMLDivElement
function mount(path = `/sessions/${encodeURIComponent(KEY)}`) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={client}>
        <KeyboardShortcutProvider>
          <Routes>
            <Route
              path="/sessions/:key?"
              element={
                <>
                  <ChatView actionsSlot={slot} />
                  <Where />
                </>
              }
            />
          </Routes>
        </KeyboardShortcutProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const where = () => screen.getByTestId('where').textContent
const chip = () => within(slot).findByTestId('chat-agent-chip')
const popover = () => screen.getByRole('dialog', { name: 'Switch agent' })
const search = () => within(popover()).getByRole('combobox')
const options = () => within(popover()).getAllByRole('option')
const names = () => options().map((o) => o.querySelector('.asw-row__name')?.textContent)
const callsTo = (method: string) => rpc.call.mock.calls.filter(([m]) => m === method)

async function openSwitcher() {
  fireEvent.click(await chip())
  await waitFor(() => expect(popover()).toBeTruthy())
}
const key = (init: KeyboardEventInit) =>
  act(() => void document.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, ...init })))

beforeEach(() => {
  answers = {
    'agents.list': { agents: AGENTS },
    'sessions.list': {
      sessions: [
        row(KEY),
        row('agent:main:webchat:other', { updated_at: NOW - 5_000 }),
        row('agent:research:webchat:old', { updated_at: NOW - 3_600_000 }),
        row('agent:research:webchat:newest', { updated_at: NOW - 60_000 }),
        // A child, an archived chat and a newer chat of an agent that does not exist: none counts.
        row('agent:research:subagent:child', { updated_at: NOW, spawnedBy: KEY }),
        row('agent:research:webchat:archived', { updated_at: NOW, lifecycle: 'archived' }),
      ],
    },
  }
  forAgent = undefined
  copy.swap = {}
  rpc.call.mockClear()
  useConnection.getState().setState('connected')
  useGateway.setState({ status: { state: 'running', pid: 1, url: 'http://x', error: null } })
  useOperatorStanding.setState({ known: true, proved: true, via: null })
  useUi.setState({ settingsOpen: false })
  slot = document.createElement('div')
  document.body.appendChild(slot)
})

afterEach(() => {
  slot.remove()
})

describe('agent switcher', () => {
  // A1
  it('turns the header chip into the button that opens it', async () => {
    mount()
    const trigger = await chip()
    expect(trigger.tagName).toBe('BUTTON')
    expect(trigger).toHaveClass('app-no-drag')
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog')
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    expect(trigger).toHaveAccessibleName('Agent: Main. Switch agent')
    fireEvent.click(trigger)
    await waitFor(() => expect(trigger).toHaveAttribute('aria-expanded', 'true'))
    expect(popover()).toBeTruthy()
  })

  // A2
  it('lists the enabled agents with the current one marked, switched-off ones last and greyed', async () => {
    mount()
    await openSwitcher()
    // The Trading desk's own agent is not offered.
    expect(names()).toEqual(['Main', 'Research', 'Writer', 'Ops'])
    expect(options()[0]).toHaveAttribute('aria-current', 'true')
    expect(options()[1]).not.toHaveAttribute('aria-current')
    expect(options()[1]).toHaveTextContent('research · gpt-5 · 1m ago')
    expect(options()[2]).toHaveTextContent('writer · sonnet · no chats yet')
    expect(options()[3]).toHaveAttribute('aria-disabled', 'true')
    expect(options()[3]).toHaveTextContent('Switched off')
    // Fewer than five agents: no Recent group.
    expect(within(popover()).queryByRole('group', { name: 'Recent' })).toBeNull()
  })

  it('filters by name, id and description, and says when nothing matches', async () => {
    mount()
    await openSwitcher()
    fireEvent.change(search(), { target: { value: 'wri' } })
    expect(names()).toEqual(['Writer'])
    fireEvent.change(search(), { target: { value: 'sources' } })
    expect(names()).toEqual(['Research'])
    fireEvent.change(search(), { target: { value: 'zzz' } })
    expect(within(popover()).queryAllByRole('option')).toHaveLength(0)
    expect(within(popover()).getByText('No agents match “zzz”')).toBeTruthy()
  })

  it('leads with Recent once there are five agents', async () => {
    answers['agents.list'] = {
      agents: [...AGENTS, { id: 'a1', name: 'Alpha' }, { id: 'a2', name: 'Beta' }],
    }
    mount()
    await openSwitcher()
    const recent = within(popover()).getByRole('group', { name: 'Recent' })
    expect(
      within(recent)
        .getAllByRole('option')
        .map((o) => o.querySelector('.asw-row__name')?.textContent),
    ).toEqual(['Main', 'Research'])
    expect(within(popover()).getByRole('group', { name: 'All agents' })).toBeTruthy()
  })

  // A3
  it('opens with ⌘J, moves with the arrows, picks with Enter and gives focus back on Escape', async () => {
    mount()
    const trigger = await chip()
    key({ key: 'j', metaKey: true })
    await waitFor(() => expect(popover()).toBeTruthy())
    await waitFor(() => expect(document.activeElement).toBe(search()))
    expect(search()).toHaveAttribute('aria-activedescendant', options()[0]!.id)
    fireEvent.keyDown(search(), { key: 'ArrowDown' })
    expect(search()).toHaveAttribute('aria-activedescendant', options()[1]!.id)
    fireEvent.keyDown(search(), { key: 'ArrowDown' })
    fireEvent.keyDown(search(), { key: 'ArrowDown' }) // Ops is off: the keys skip it
    expect(search()).toHaveAttribute('aria-activedescendant', options()[0]!.id)

    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull())
    expect(document.activeElement).toBe(trigger)

    fireEvent.click(trigger)
    await waitFor(() => expect(popover()).toBeTruthy())
    fireEvent.keyDown(search(), { key: 'ArrowDown' })
    await act(async () => {
      fireEvent.keyDown(search(), { key: 'Enter' })
    })
    expect(where()).toBe('/sessions/agent:research:webchat:newest')
  })

  // A5
  it('opens the newest chat of the agent, or starts one when it has none, or on ⌘Enter', async () => {
    mount()
    await openSwitcher()
    fireEvent.click(options()[1]!)
    expect(where()).toBe('/sessions/agent:research:webchat:newest')
    expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull()

    await openSwitcher()
    fireEvent.click(options()[2]!)
    await waitFor(() => expect(where()).toBe('/sessions'))
    // The keyless home is a new chat under Writer: its own agent button says so.
    expect(await screen.findByRole('button', { name: 'Agent: Writer' })).toBeTruthy()
    expect(callsTo('sessions.create')).toEqual([])
  })

  it('starts a new chat from ⌘Enter, even for an agent that has chats', async () => {
    mount()
    await openSwitcher()
    fireEvent.keyDown(search(), { key: 'ArrowDown' })
    await act(async () => {
      fireEvent.keyDown(search(), { key: 'Enter', metaKey: true })
    })
    await waitFor(() => expect(where()).toBe('/sessions'))
    expect(await screen.findByRole('button', { name: 'Agent: Research' })).toBeTruthy()
  })

  it('starts a new chat from the row’s own button, in the agent already in use too', async () => {
    mount()
    await openSwitcher()
    fireEvent.click(within(popover()).getByTestId('asw-new-main'))
    await waitFor(() => expect(where()).toBe('/sessions'))
    expect(await screen.findByRole('button', { name: 'Agent: Main' })).toBeTruthy()
  })

  it('does nothing for the agent already in use, and never opens a switched-off one', async () => {
    mount()
    await openSwitcher()
    fireEvent.click(options()[0]!)
    expect(where()).toBe(`/sessions/${KEY}`)
    expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull()
    await openSwitcher()
    fireEvent.click(options()[3]!)
    expect(popover()).toBeTruthy()
    expect(where()).toBe(`/sessions/${KEY}`)
  })

  // A6
  it('opens Settings on the Agents create sheet from “New agent…”', async () => {
    mount()
    await openSwitcher()
    fireEvent.click(within(popover()).getByRole('button', { name: 'New agent…' }))
    expect(useUi.getState().settingsOpen).toBe(true)
    expect(useUi.getState().settingsSection).toBe('agents')
    expect(callsTo('agents.create')).toEqual([])
  })

  it('opens Settings on Agents from “Manage agents…”', async () => {
    mount()
    await openSwitcher()
    fireEvent.click(within(popover()).getByRole('button', { name: 'Manage agents…' }))
    expect(useUi.getState().settingsOpen).toBe(true)
    expect(useUi.getState().settingsSection).toBe('agents')
  })

  it('keeps “New agent…” shut, with the reason, in a window that is not the owner’s', async () => {
    useOperatorStanding.setState({ known: true, proved: false, via: 'unbound' })
    mount()
    await openSwitcher()
    const create = within(popover()).getByRole('button', { name: 'New agent…' })
    expect(create).toHaveAttribute('aria-disabled', 'true')
    expect(create.getAttribute('title')).toMatch(/read-only|owner|change/i)
    fireEvent.click(create)
    expect(useUi.getState().settingsOpen).toBe(false)
    expect(popover()).toBeTruthy()
    expect(callsTo('agents.create')).toEqual([])
  })

  // A7
  it('still offers a way forward when only main is registered', async () => {
    answers['agents.list'] = { agents: [{ id: 'main', name: 'Main' }] }
    mount()
    await openSwitcher()
    expect(names()).toEqual(['Main'])
    expect(within(popover()).getByText('Add an agent to work with more than one.')).toBeTruthy()
    expect(within(popover()).getByRole('button', { name: 'New agent…' })).toBeTruthy()
  })

  // The store has no loading or error state: an empty list says nothing, not "add an agent".
  it('does not claim a single agent while the registry has not answered', async () => {
    answers['agents.list'] = { agents: [] }
    mount()
    await openSwitcher()
    expect(names()).toEqual(['main'])
    expect(within(popover()).queryByText(/Add an agent/)).toBeNull()
    expect(within(popover()).getByRole('button', { name: 'New agent…' })).toBeTruthy()
  })

  it('tells a screen reader what Enter and ⌘Enter do', async () => {
    mount()
    await openSwitcher()
    expect(search()).toHaveAccessibleDescription(/newest chat.*starts a new chat/)
  })

  it('closes with a press on the chip while open, and does not reopen', async () => {
    mount()
    const trigger = await chip()
    await openSwitcher()
    // What a mouse does: press (Floating closes on it), release, click.
    fireEvent.pointerDown(trigger)
    fireEvent.mouseDown(trigger)
    fireEvent.click(trigger, { detail: 1 })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull())
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    // The next click opens it again.
    fireEvent.pointerDown(trigger)
    fireEvent.mouseDown(trigger)
    fireEvent.click(trigger, { detail: 1 })
    await waitFor(() => expect(popover()).toBeTruthy())
  })

  // A8
  it('names a chat age through the locale', async () => {
    // Swapped copy must show: a label written into the component would not follow.
    copy.swap = {
      'chat.agentSwitcher.ago': 'vor {age}',
      'chat.agentSwitcher.justNow': 'gerade eben',
      'chat.agentSwitcher.noChats': 'keine Chats',
    }
    mount()
    await openSwitcher()
    expect(options()[0]).toHaveTextContent('gerade eben')
    expect(options()[1]).toHaveTextContent('vor 1m')
    expect(options()[2]).toHaveTextContent('keine Chats')
    expect(popover()).not.toHaveTextContent(/ago|just now|No chats/)
  })

  const gone = () => expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull()
  const tick = () => act(() => new Promise<void>((r) => setTimeout(r, 5)))

  // A7
  it('opens on a click with no press behind it after a press that ended elsewhere', async () => {
    mount()
    const trigger = await chip()
    for (const end of ['pointerup', 'pointercancel'] as const) {
      await openSwitcher()
      // Press on the chip while open (Floating closes on it), then let go off the button.
      fireEvent.pointerDown(trigger)
      fireEvent.mouseDown(trigger)
      await waitFor(gone)
      fireEvent(document.body, new Event(end, { bubbles: true }))
      await tick()
      // A click that no press led to (voice control, assistive tech): detail > 0 and detail 0.
      fireEvent.click(trigger, { detail: 1 })
      await waitFor(() => expect(popover()).toBeTruthy())
      fireEvent.keyDown(document, { key: 'Escape' })
      await waitFor(gone)
      fireEvent.click(trigger, { detail: 0 })
      await waitFor(() => expect(popover()).toBeTruthy())
      fireEvent.keyDown(document, { key: 'Escape' })
      await waitFor(gone)
    }
  })

  it('keeps a press closed when it is dragged off the chip and released back on it', async () => {
    mount()
    const trigger = await chip()
    await openSwitcher()
    fireEvent.pointerDown(trigger)
    fireEvent.mouseDown(trigger)
    await waitFor(gone)
    // Out and back: leaving the button does not end the press.
    fireEvent.pointerLeave(trigger)
    fireEvent.pointerEnter(trigger)
    fireEvent.pointerUp(trigger)
    fireEvent.click(trigger, { detail: 1 })
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    await tick()
    expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull()
  })

  it('keeps a touch tap on the open chip closed', async () => {
    mount()
    const trigger = await chip()
    await openSwitcher()
    // pointerdown, pointerup, then the capture and the pointer let go before the click.
    fireEvent.pointerDown(trigger, { pointerType: 'touch' })
    fireEvent.pointerUp(trigger, { pointerType: 'touch' })
    fireEvent.lostPointerCapture(trigger, { pointerType: 'touch' })
    fireEvent.pointerLeave(trigger, { pointerType: 'touch' })
    fireEvent.mouseDown(trigger)
    fireEvent.mouseUp(trigger)
    fireEvent.click(trigger, { detail: 1 })
    await waitFor(gone)
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    await tick()
    expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull()
  })

  it('lets go of a press a tick after its release, so the next click opens', async () => {
    mount()
    const trigger = await chip()
    await openSwitcher()
    fireEvent.pointerDown(trigger)
    fireEvent.mouseDown(trigger)
    fireEvent.pointerUp(trigger)
    await tick()
    // The click of the press never came (it was on something else): this one is its own.
    fireEvent.click(trigger, { detail: 1 })
    await waitFor(() => expect(popover()).toBeTruthy())
  })

  it('lets go of a press when the window blurs, so the next click opens', async () => {
    mount()
    const trigger = await chip()
    await openSwitcher()
    // Press on the chip while open (Floating closes on it), then the window
    // loses focus before any release is seen.
    fireEvent.pointerDown(trigger)
    fireEvent.mouseDown(trigger)
    await waitFor(gone)
    fireEvent(window, new Event('blur'))
    // A click that no press led to (voice control, assistive tech) is its own.
    fireEvent.click(trigger, { detail: 1 })
    await waitFor(() => expect(popover()).toBeTruthy())
  })

  it('removes every window pointer listener it adds for a press', async () => {
    const add = vi.spyOn(window, 'addEventListener')
    const remove = vi.spyOn(window, 'removeEventListener')
    try {
      mount()
      const trigger = await chip()
      for (const end of ['pointerup', 'pointercancel'] as const) {
        await openSwitcher()
        add.mockClear()
        remove.mockClear()
        fireEvent.pointerDown(trigger)
        fireEvent.mouseDown(trigger)
        await waitFor(gone)
        fireEvent(document.body, new Event(end, { bubbles: true }))
        await tick()
        for (const type of ['pointerup', 'pointercancel'] as const) {
          const adds = add.mock.calls.filter(([t]) => t === type)
          const removes = remove.mock.calls.filter(([t]) => t === type)
          expect(adds).toHaveLength(1)
          expect(removes).toHaveLength(1)
          // The same handler, with the same capture flag it was added with.
          expect(removes[0]![1]).toBe(adds[0]![1])
          expect(removes[0]![2]).toBe(true)
        }
      }
    } finally {
      add.mockRestore()
      remove.mockRestore()
    }
  })
})

describe('agent switcher: an agent with no chat in the loaded rows', () => {
  const writerRows = [
    row('agent:writer:webchat:older', { updated_at: NOW - 9_000_000 }),
    row('agent:writer:webchat:oldest', { updated_at: NOW - 99_000_000 }),
    // None of these count: a child, a closed chat, another agent's.
    row('agent:writer:subagent:kid', {
      updated_at: NOW,
      parentSessionKey: 'agent:writer:webchat:older',
    }),
    row('agent:writer:webchat:done', { updated_at: NOW, lifecycle: 'archived' }),
    row('agent:research:webchat:newer', { updated_at: NOW }),
  ]
  const pickWriter = () => fireEvent.click(options()[2]!)
  const writerRow = () => options()[2]!
  const deferred = () => {
    let resolve!: (v: unknown) => void
    let reject!: (e: unknown) => void
    const promise = new Promise((res, rej) => {
      resolve = res
      reject = rej
    })
    return { promise, resolve, reject }
  }

  // A4
  it('asks the gateway for that agent’s own sessions and opens its newest', async () => {
    forAgent = async () => ({ sessions: writerRows })
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(where()).toBe('/sessions/agent:writer:webchat:older'))
    expect(callsTo('sessions.list').at(-1)![1]).toEqual({ agentId: 'writer', limit: 50 })
    expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull()
  })

  it('does not ask for an agent that has a chat in the loaded rows', async () => {
    forAgent = async () => ({ sessions: writerRows })
    mount()
    await openSwitcher()
    fireEvent.click(options()[1]!)
    expect(where()).toBe('/sessions/agent:research:webchat:newest')
    expect(callsTo('sessions.list').filter(([, p]) => p?.agentId)).toEqual([])
  })

  it('shows the row as pending, and ignores a second activation', async () => {
    const wait = deferred()
    forAgent = () => wait.promise
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
    expect(writerRow()).toHaveClass('is-pending')
    // Announced politely, outside the busy row.
    const status = within(popover()).getByRole('status')
    expect(status).toHaveTextContent('Opening…')
    expect(writerRow()).not.toContainElement(status)
    pickWriter()
    fireEvent.keyDown(search(), { key: 'ArrowDown' })
    fireEvent.keyDown(search(), { key: 'ArrowDown' })
    fireEvent.keyDown(search(), { key: 'Enter' })
    expect(callsTo('sessions.list').filter(([, p]) => p?.agentId)).toHaveLength(1)
    expect(popover()).toBeTruthy()
    await act(async () => wait.resolve({ sessions: writerRows }))
    await waitFor(() => expect(where()).toBe('/sessions/agent:writer:webchat:older'))
  })

  it('starts a new chat when the lookup fails or finds nothing', async () => {
    forAgent = async () => {
      throw new Error('boom')
    }
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(where()).toBe('/sessions'))
    expect(await screen.findByRole('button', { name: 'Agent: Writer' })).toBeTruthy()
  })

  it('starts a new chat when nothing of that agent is open', async () => {
    forAgent = async () => ({ sessions: writerRows.slice(2) })
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(where()).toBe('/sessions'))
    expect(await screen.findByRole('button', { name: 'Agent: Writer' })).toBeTruthy()
  })

  it('degrades to a new chat on a gateway that ignores the agentId filter', async () => {
    // forAgent unset: the gateway answers with the unfiltered list, none of it Writer's.
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(where()).toBe('/sessions'))
    expect(callsTo('sessions.list').at(-1)![1]).toEqual({ agentId: 'writer', limit: 50 })
  })

  it('drops a result that comes back after the panel closed', async () => {
    const wait = deferred()
    forAgent = () => wait.promise
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull())
    await act(async () => wait.resolve({ sessions: writerRows }))
    expect(where()).toBe(`/sessions/${KEY}`)
  })

  it('drops a result that comes back after the chat changed', async () => {
    const wait = deferred()
    forAgent = () => wait.promise
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
    // The chat moves on under the open panel (a link, history).
    act(() => screen.getByTestId('elsewhere').click())
    await waitFor(() => expect(where()).toBe('/sessions/agent:research:webchat:old'))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull())
    await act(async () => wait.resolve({ sessions: writerRows }))
    expect(where()).toBe('/sessions/agent:research:webchat:old')
  })

  it('still starts a new chat on ⌘Enter, without looking', async () => {
    forAgent = async () => ({ sessions: writerRows })
    mount()
    await openSwitcher()
    fireEvent.keyDown(search(), { key: 'ArrowDown' })
    fireEvent.keyDown(search(), { key: 'ArrowDown' })
    await act(async () => {
      fireEvent.keyDown(search(), { key: 'Enter', metaKey: true })
    })
    await waitFor(() => expect(where()).toBe('/sessions'))
    expect(callsTo('sessions.list').filter(([, p]) => p?.agentId)).toEqual([])
  })

  it('drops a result that comes back after a move to another chat of the same agent', async () => {
    const wait = deferred()
    forAgent = () => wait.promise
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
    // The agent stays main: only the chat changes.
    act(() => screen.getByTestId('elsewhere-main').click())
    await waitFor(() => expect(where()).toBe('/sessions/agent:main:webchat:other'))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull())
    await act(async () => wait.resolve({ sessions: writerRows }))
    expect(where()).toBe('/sessions/agent:main:webchat:other')
  })

  it('starts a new chat when the lookup never answers', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      forAgent = () => new Promise(() => {})
      mount()
      await openSwitcher()
      pickWriter()
      await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
      await act(async () => void vi.advanceTimersByTime(7_000))
      expect(writerRow()).toHaveAttribute('aria-busy', 'true')
      await act(async () => void vi.advanceTimersByTime(1_500))
      await waitFor(() => expect(where()).toBe('/sessions'))
    } finally {
      vi.useRealTimers()
    }
  })

  it('starts a new chat from ⌘Enter while a lookup is pending', async () => {
    const wait = deferred()
    forAgent = () => wait.promise
    mount()
    await openSwitcher()
    pickWriter()
    await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
    fireEvent.keyDown(search(), { key: 'Enter', metaKey: true })
    await waitFor(() => expect(where()).toBe('/sessions'))
    await act(async () => wait.resolve({ sessions: writerRows }))
    expect(where()).toBe('/sessions')
  })

  it('clears the lookup timer when the panel closes, unmounts, or ⌘Enter starts a new chat', async () => {
    const setTimer = vi.spyOn(globalThis, 'setTimeout')
    const clearTimer = vi.spyOn(globalThis, 'clearTimeout')
    // The 8 s lookup timeout is the only timer set with that delay.
    const lookupTimer = () => {
      let at = -1
      setTimer.mock.calls.forEach(([, ms], i) => {
        if (ms === 8_000) at = i
      })
      expect(at).toBeGreaterThanOrEqual(0)
      return setTimer.mock.results[at]!.value
    }
    try {
      const waits: ReturnType<typeof deferred>[] = []
      forAgent = () => {
        const wait = deferred()
        waits.push(wait)
        return wait.promise
      }
      const view = mount()
      await openSwitcher()
      pickWriter()
      await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
      const onClose = lookupTimer()
      fireEvent.keyDown(document, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull())
      expect(clearTimer).toHaveBeenCalledWith(onClose)

      await openSwitcher()
      pickWriter()
      await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
      const onNewChat = lookupTimer()
      fireEvent.keyDown(search(), { key: 'Enter', metaKey: true })
      await waitFor(() => expect(where()).toBe('/sessions'))
      expect(clearTimer).toHaveBeenCalledWith(onNewChat)
      // The pending result is dropped, not just its timer.
      await act(async () => waits[1]!.resolve({ sessions: writerRows }))
      expect(where()).toBe('/sessions')

      // Back on a chat with the chip, a lookup left pending at unmount is cleared too.
      act(() => screen.getByTestId('elsewhere-main').click())
      await waitFor(() => expect(where()).toBe('/sessions/agent:main:webchat:other'))
      await openSwitcher()
      pickWriter()
      await waitFor(() => expect(writerRow()).toHaveAttribute('aria-busy', 'true'))
      const onUnmount = lookupTimer()
      view.unmount()
      expect(clearTimer).toHaveBeenCalledWith(onUnmount)
    } finally {
      setTimer.mockRestore()
      clearTimer.mockRestore()
    }
  })
})

describe('agent switcher on the keyless home', () => {
  // A4
  it('re-targets the new chat with ⌘J and keeps what was typed', async () => {
    mount('/sessions')
    const typed = await screen.findByRole('textbox')
    fireEvent.change(typed, { target: { value: 'half a thought' } })
    await screen.findByRole('button', { name: 'Agent: Main' })
    key({ key: 'j', metaKey: true })
    await waitFor(() => expect(popover()).toBeTruthy())
    // On the home every pick re-targets, and ⌘Enter has nothing more to start.
    fireEvent.click(options()[1]!)
    expect(await screen.findByRole('button', { name: 'Agent: Research' })).toBeTruthy()
    expect(screen.getByRole('textbox')).toHaveValue('half a thought')
    expect(where()).toBe('/sessions')
    expect(screen.queryByRole('dialog', { name: 'Switch agent' })).toBeNull()
  })
})
