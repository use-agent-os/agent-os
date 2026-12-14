import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { useConnection } from '@/stores/connection'
import { useOperatorStanding } from '@/lib/operator-standing'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import { ChatView } from './ChatView'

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
const rpc = {
  waitForConnection: vi.fn(async () => {}),
  call: vi.fn(async (method: string) => answers[method] ?? {}),
  on: vi.fn(() => () => {}),
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('@/views/chat/RoutePicker', () => ({ RoutePicker: () => null }))

function Where() {
  const { pathname } = useLocation()
  return <output data-testid="where">{decodeURIComponent(pathname)}</output>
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
        row('agent:research:webchat:old', { updated_at: NOW - 3_600_000 }),
        row('agent:research:webchat:newest', { updated_at: NOW - 60_000 }),
        // A child, an archived chat and a newer chat of an agent that does not exist: none counts.
        row('agent:research:subagent:child', { updated_at: NOW, spawnedBy: KEY }),
        row('agent:research:webchat:archived', { updated_at: NOW, lifecycle: 'archived' }),
      ],
    },
  }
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

  it('names a chat age through the locale', async () => {
    mount()
    await openSwitcher()
    expect(options()[1]).toHaveTextContent('1m ago')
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
