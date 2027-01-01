import { readFileSync } from 'node:fs'
import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { isMac } from '@/components/shortcut-combo'
import { useOperatorStanding } from '@/lib/operator-standing'
import type { FakeRpc } from '@/test/fake-rpc'
import { stubMatchMedia } from '@/test/web'
import { chatRpc, CHAT_PATH, KEY, openChat, resetChatState } from '@/test/web-chat'
import { NOW, renderShell, sessionRow } from '@/test/web-shell'
import { AGENT_LOOKUP_TIMEOUT_MS } from './logic'

vi.mock('@/components/shortcut-combo', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/components/shortcut-combo')>()),
  isMac: vi.fn(() => false),
}))

beforeEach(() => {
  vi.mocked(isMac).mockReturnValue(false)
  resetChatState()
  useOperatorStanding.setState({ known: false })
})

const AGENTS = [
  { id: 'main', name: 'Main', model: null, enabled: true },
  { id: 'research', name: 'Research', description: 'Digs up sources', model: 'gpt-5' },
  { id: 'writer', name: 'Writer', model: 'sonnet' },
  { id: 'trader', name: 'Trader', enabled: false },
]

/** A chat on main, an older one on research, and nothing yet for writer. */
function rpcWith(agents: unknown[] = AGENTS): FakeRpc {
  return chatRpc()
    .handle('agents.list', { agents })
    .handle('agents.create', {})
    .handle('sessions.list', () => ({
      sessions: [
        sessionRow(KEY, { display_name: 'Test chat', agent_id: 'main' }),
        sessionRow('agent:research:webchat:r1', {
          agent_id: 'research',
          updated_at: NOW - 7_200_000,
        }),
        sessionRow('agent:research:webchat:r2', {
          agent_id: 'research',
          updated_at: NOW - 3_600_000,
        }),
        sessionRow('agent:research:webchat:kid', {
          agent_id: 'research',
          updated_at: NOW,
          parent_session_key: 'agent:research:webchat:r2',
        }),
      ],
    }))
}

const trigger = (name = /^Agent: Main\. Switch agent$/) => screen.findByRole('button', { name })

async function openSwitcher(user: ReturnType<typeof userEvent.setup>, name?: RegExp) {
  await user.click(await trigger(name))
  return screen.findByRole('combobox', { name: 'Switch agent' })
}

describe('trigger (A1)', () => {
  it('is a button in the chat header, with a popup and the agent name', async () => {
    await openChat(rpcWith())
    const button = await trigger()
    expect(button.tagName).toBe('BUTTON')
    expect(button).toHaveAttribute('aria-haspopup', 'dialog')
    expect(button).toHaveAttribute('aria-expanded', 'false')
  })

  it('is a button on /new, in place of the agent menu', async () => {
    renderShell('/new', rpcWith())
    const main = await screen.findByRole('main')
    const button = await within(main).findByRole('button', { name: /^Agent: Main\. Switch agent$/ })
    expect(button.tagName).toBe('BUTTON')
  })

  // `data-collapse` and `data-face` are what chat-stage.css draws the round,
  // avatar-filled chip of a narrow header or composer from.
  it('marks an agent avatar to fill the round chip, in the header and on /new', async () => {
    const name = /^Agent: Research\. Switch agent$/
    const header = renderShell('/chat/research/webchat/r2', rpcWith())
    const check = (button: HTMLElement) => {
      expect(button).toHaveAttribute('data-collapse')
      expect(button).toHaveAttribute('data-face', 'avatar')
      expect(button.querySelector('[data-slot="subagent-avatar"]')).not.toBeNull()
    }
    check(await trigger(name))
    header.unmount()
    renderShell('/new?agent=research', rpcWith())
    check(await trigger(name))
  })

  it('shows main as the bare mark in the chip, not a tile inside it', async () => {
    await openChat(rpcWith())
    const button = await trigger()
    expect(button).toHaveAttribute('data-face', 'mark')
    expect(button.querySelector('[data-slot="agent-mark"]')).not.toBeNull()
    expect(button.querySelector('[data-slot="agent-avatar"]')).toBeNull()
  })
})

describe('list (A2)', () => {
  it('lists every agent from agents.list, marks the current one and greys a switched-off one', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    await openSwitcher(user)
    const options = await screen.findAllByRole('option')
    expect(options.map((o) => o.getAttribute('data-value'))).toEqual([
      'main',
      'research',
      'writer',
      'trader',
    ])
    expect(screen.getByRole('option', { name: /^Main/ })).toHaveAttribute('aria-current', 'true')
    expect(screen.getByRole('option', { name: /^Research/ })).toHaveTextContent(
      /research · gpt-5 · .*ago/,
    )
    expect(screen.getByRole('option', { name: /^Writer/ })).toHaveTextContent(
      'writer · sonnet · no chats yet',
    )
    const off = screen.getByRole('option', { name: /^Trader/ })
    expect(off).toHaveAttribute('aria-disabled', 'true')
    expect(off).toHaveTextContent('Switched off')
  })

  it('filters by name, id and description, and says when nothing matches', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    const search = await openSwitcher(user)
    await user.type(search, 'wri')
    expect(screen.getAllByRole('option').map((o) => o.getAttribute('data-value'))).toEqual([
      'writer',
    ])
    await user.clear(search)
    await user.type(search, 'sources')
    expect(screen.getAllByRole('option').map((o) => o.getAttribute('data-value'))).toEqual([
      'research',
    ])
    await user.clear(search)
    await user.type(search, 'zzz')
    expect(screen.queryAllByRole('option')).toHaveLength(0)
    expect(screen.getByText('No agents match "zzz"')).toBeInTheDocument()
  })

  it('groups Recent only from five agents', async () => {
    const user = userEvent.setup()
    const many = [...AGENTS, { id: 'extra', name: 'Extra' }]
    await openChat(rpcWith(many))
    await openSwitcher(user)
    expect(await screen.findByText('Recent')).toBeInTheDocument()
    expect(screen.getByText('All agents')).toBeInTheDocument()
    const values = screen.getAllByRole('option').map((o) => o.getAttribute('data-value'))
    expect(values.filter((v) => v === 'research')).toHaveLength(1)
    expect(values.slice(0, 2)).toEqual(['main', 'research'])
  })

  it('has no Recent group below five agents', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    await openSwitcher(user)
    expect(screen.queryByText('Recent')).toBeNull()
  })
})

describe('keyboard (A3)', () => {
  it('opens with Ctrl+J, moves with the arrows, opens with Enter and closes on Escape back to the trigger', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(rpcWith())
    const button = await trigger()
    await user.keyboard('{Control>}j{/Control}')
    const search = await screen.findByRole('combobox', { name: 'Switch agent' })
    await waitFor(() => expect(search).toHaveFocus())
    expect(button).toHaveAttribute('aria-expanded', 'true')
    await user.keyboard('{ArrowDown}')
    await waitFor(() =>
      expect(screen.getByRole('option', { name: /^Research/ })).toHaveAttribute(
        'aria-selected',
        'true',
      ),
    )
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
    expect(button).toHaveFocus()

    await user.keyboard('{Control>}j{/Control}')
    await screen.findByRole('combobox', { name: 'Switch agent' })
    await user.keyboard('{ArrowDown}{Enter}')
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/research/webchat/r2'))
  })

  it('shows the open state on the trigger while the popover is open', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    const button = await trigger()
    expect(button).toHaveAttribute('aria-haspopup', 'dialog')
    expect(button).toHaveAttribute('aria-expanded', 'false')
    await user.click(button)
    await screen.findByRole('combobox', { name: 'Switch agent' })
    // The tooltip owns data-state on this button, so the styling keys on aria-expanded.
    expect(button).toHaveAttribute('aria-expanded', 'true')
    const css = readFileSync('src/web/styles/base.css', 'utf8')
    const open = /([^{}]*)\{\s*background-color: var\(--btn-soft-hover\)/.exec(css)![1]!
    expect(button.matches(open.replace(/\/\*[^]*?\*\//g, '').trim())).toBe(true)
    expect(button.querySelector('svg')).toHaveClass('group-aria-expanded/trigger:rotate-180')
  })

  it('closes on a second Ctrl+J and keeps the browser from opening Downloads', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    await user.keyboard('{Control>}j{/Control}')
    await screen.findByRole('combobox', { name: 'Switch agent' })
    let prevented = false
    const spy = (e: KeyboardEvent) => {
      // Runs after the shortcut handler (registered on document first).
      prevented = e.defaultPrevented
    }
    document.addEventListener('keydown', spy)
    await user.keyboard('{Control>}j{/Control}')
    document.removeEventListener('keydown', spy)
    expect(prevented).toBe(true)
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
  })

  it('is on the palette as "Switch agent…" and opens the switcher', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    await user.keyboard('{Control>}k{/Control}')
    await user.click(await screen.findByRole('option', { name: /^Switch agent…/ }))
    expect(await screen.findByRole('combobox', { name: 'Switch agent' })).toBeInTheDocument()
  })
})

describe('choosing an agent in a session (A5)', () => {
  it("opens the agent's newest top-level session", async () => {
    const user = userEvent.setup()
    const { router } = await openChat(rpcWith())
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Research/ }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/research/webchat/r2'))
  })

  it('starts a new chat on an agent with no session', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(rpcWith())
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Writer/ }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/new'))
    expect(router.state.location.search).toBe('?agent=writer')
  })

  it('always starts a new chat with Ctrl+Enter, even for an agent that has one', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(rpcWith())
    const search = await openSwitcher(user)
    await user.type(search, 'research')
    await user.keyboard('{Control>}{Enter}{/Control}')
    await waitFor(() => expect(router.state.location.pathname).toBe('/new'))
    expect(router.state.location.search).toBe('?agent=research')
  })

  it('starts a new chat from a row\'s "New chat" button', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(rpcWith())
    await openSwitcher(user)
    const row = screen.getByRole('option', { name: /^Research/ })
    await user.click(row.querySelector('button')!)
    await waitFor(() => expect(router.state.location.search).toBe('?agent=research'))
  })

  it('leaves the session as it is when the current agent is chosen', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(rpcWith())
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Main/ }))
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
    expect(router.state.location.pathname).toBe(CHAT_PATH)
  })

  it('does not choose a switched-off agent', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(rpcWith())
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Trader/ }))
    expect(router.state.location.pathname).toBe(CHAT_PATH)
  })

  it('does not touch the filter of the Sessions list, "Filter by agent"', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Research/ }))
    await user.click(await screen.findByRole('button', { name: 'Filter by agent' }))
    expect(await screen.findByRole('menuitemradio', { name: 'All agents' })).toBeChecked()
    expect(screen.queryByText('Switch agent')).toBeNull()
  })
})

describe('newest session beyond the loaded window (follow-up A4)', () => {
  /** Writer has no row in the loaded list; the agent-filtered call finds old ones. */
  function lookupRpc(answer: (params: Record<string, unknown>) => unknown) {
    const base = rpcWith()
    const loaded = base.handlers.get('sessions.list')!
    return base.handle('sessions.list', (params: Record<string, unknown>) =>
      params.agentId ? answer(params) : loaded(params),
    )
  }
  const old = (key: string, ago: number, extra: Record<string, unknown> = {}) =>
    sessionRow(key, { agent_id: 'writer', updated_at: NOW - ago, ...extra })

  it('asks sessions.list for the agent and opens its newest open top-level session', async () => {
    const user = userEvent.setup()
    const rpc = lookupRpc(() => ({
      sessions: [
        old('agent:writer:webchat:kid', 1_000, { parent_session_key: 'agent:writer:webchat:w1' }),
        old('agent:writer:webchat:closed', 2_000, { lifecycle: 'closed' }),
        old('agent:writer:webchat:w2', 3_000_000),
        old('agent:writer:webchat:w1', 9_000_000),
        sessionRow('agent:main:webchat:other', { agent_id: 'main', updated_at: NOW }),
      ],
    }))
    const { router } = await openChat(rpc)
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Writer/ }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/writer/webchat/w2'))
    expect(rpc.callsTo('sessions.list').filter((p) => p.agentId)).toEqual([
      { agentId: 'writer', limit: 50 },
    ])
  })

  it('does not ask when the loaded list already has one', async () => {
    const user = userEvent.setup()
    const rpc = lookupRpc(() => ({ sessions: [] }))
    await openChat(rpc)
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Research/ }))
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
    expect(rpc.callsTo('sessions.list').filter((p) => p.agentId)).toEqual([])
  })

  it('starts a new chat when the lookup finds nothing', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(lookupRpc(() => ({ sessions: [] })))
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Writer/ }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/new'))
    expect(router.state.location.search).toBe('?agent=writer')
  })

  it('starts a new chat when the lookup fails', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(
      lookupRpc(() => {
        throw new Error('down')
      }),
    )
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Writer/ }))
    await waitFor(() => expect(router.state.location.search).toBe('?agent=writer'))
  })

  it('still sorts out rows from a gateway that ignores agentId', async () => {
    const user = userEvent.setup()
    const { router } = await openChat(
      lookupRpc(() => ({
        sessions: [sessionRow('agent:main:webchat:other', { agent_id: 'main', updated_at: NOW })],
      })),
    )
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Writer/ }))
    await waitFor(() => expect(router.state.location.search).toBe('?agent=writer'))
  })

  it('shows the row as pending and ignores a second activation while waiting', async () => {
    const user = userEvent.setup()
    let release!: () => void
    const rpc = lookupRpc(
      () =>
        new Promise((resolve) => {
          release = () => resolve({ sessions: [old('agent:writer:webchat:w1', 5_000)] })
        }),
    )
    const { router } = await openChat(rpc)
    await openSwitcher(user)
    const row = screen.getByRole('option', { name: /^Writer/ })
    await user.click(row)
    // A polite live region outside the list announces it; the row itself is not busy.
    await waitFor(() =>
      expect(within(screen.getByRole('dialog')).getByRole('status')).toHaveTextContent('Opening…'),
    )
    expect(row).toHaveAttribute('data-pending', 'true')
    expect(row).not.toHaveAttribute('aria-busy')
    expect(screen.getByRole('listbox')).not.toContainElement(
      within(screen.getByRole('dialog')).getByRole('status'),
    )
    await user.click(row)
    await user.click(screen.getByRole('option', { name: /^Research/ }))
    expect(rpc.callsTo('sessions.list').filter((p) => p.agentId)).toHaveLength(1)
    expect(router.state.location.pathname).toBe(CHAT_PATH)
    release()
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/writer/webchat/w1'))
  })

  it('does not navigate when the switcher was closed before the result came', async () => {
    const user = userEvent.setup()
    let release!: () => void
    const rpc = lookupRpc(
      () =>
        new Promise((resolve) => {
          release = () => resolve({ sessions: [old('agent:writer:webchat:w1', 5_000)] })
        }),
    )
    const { router } = await openChat(rpc)
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Writer/ }))
    await waitFor(() => expect(release).toBeDefined())
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
    await act(async () => {
      release()
      await Promise.resolve()
    })
    expect(router.state.location.pathname).toBe(CHAT_PATH)
  })

  it('does not navigate when the open chat was replaced by another before the result came', async () => {
    const user = userEvent.setup()
    let release!: () => void
    const rpc = lookupRpc(
      () =>
        new Promise((resolve) => {
          release = () => resolve({ sessions: [old('agent:writer:webchat:w1', 5_000)] })
        }),
    )
    const { router } = await openChat(rpc)
    await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Writer/ }))
    await waitFor(() => expect(release).toBeDefined())
    // Another chat: the page is keyed by session, so the header and switcher are replaced.
    await act(async () => {
      await router.navigate('/chat/main/webchat/other')
    })
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
    await act(async () => {
      release()
      await new Promise((r) => setTimeout(r, 20))
    })
    expect(router.state.location.pathname).toBe('/chat/main/webchat/other')
  })

  it('starts a new chat when the gateway never answers', async () => {
    const user = userEvent.setup()
    const rpc = lookupRpc(() => new Promise(() => {}))
    const { router } = await openChat(rpc)
    await openSwitcher(user)
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      await user.click(screen.getByRole('option', { name: /^Writer/ }))
      await waitFor(() =>
        expect(within(screen.getByRole('dialog')).getByRole('status')).toHaveTextContent(
          'Opening…',
        ),
      )
      await act(async () => {
        await vi.advanceTimersByTimeAsync(AGENT_LOOKUP_TIMEOUT_MS - 1_000)
      })
      expect(router.state.location.pathname).toBe(CHAT_PATH)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1_500)
      })
    } finally {
      vi.useRealTimers()
    }
    await waitFor(() => expect(router.state.location.search).toBe('?agent=writer'))
  })

  it('starts a new chat during a pending lookup and ignores its late answer', async () => {
    const user = userEvent.setup()
    let release!: () => void
    const rpc = lookupRpc(
      () =>
        new Promise((resolve) => {
          release = () => resolve({ sessions: [old('agent:writer:webchat:w1', 5_000)] })
        }),
    )
    const { router } = await openChat(rpc)
    const search = await openSwitcher(user)
    await user.click(screen.getByRole('option', { name: /^Writer/ }))
    await waitFor(() => expect(release).toBeDefined())
    await user.type(search, 'research')
    await user.keyboard('{Control>}{Enter}{/Control}')
    await waitFor(() => expect(router.state.location.search).toBe('?agent=research'))
    await act(async () => {
      release()
      await new Promise((r) => setTimeout(r, 20))
    })
    expect(router.state.location.pathname).toBe('/new')
    expect(router.state.location.search).toBe('?agent=research')
  })

  it('opens a new chat with Ctrl+Enter without asking', async () => {
    const user = userEvent.setup()
    const rpc = lookupRpc(() => ({ sessions: [old('agent:writer:webchat:w1', 5_000)] }))
    const { router } = await openChat(rpc)
    const search = await openSwitcher(user)
    await user.type(search, 'writer')
    await user.keyboard('{Control>}{Enter}{/Control}')
    await waitFor(() => expect(router.state.location.search).toBe('?agent=writer'))
    expect(rpc.callsTo('sessions.list').filter((p) => p.agentId)).toEqual([])
  })
})

describe('on /new (A4)', () => {
  it('re-aims the chat and keeps the typed message', async () => {
    const user = userEvent.setup()
    const rpc = rpcWith().handle('sessions.create', () => ({ key: 'agent:research:webchat:n1' }))
    const { router } = renderShell('/new', rpc)
    const box = await screen.findByRole('textbox', { name: 'First message' })
    await user.type(box, 'Draft that must survive')
    await user.upload(
      document.querySelector('input[type="file"]')!,
      new File(['hello'], 'notes.txt', { type: 'text/plain' }),
    )
    await user.click(await trigger())
    await user.click(await screen.findByRole('option', { name: /^Research/ }))
    expect(router.state.location.pathname).toBe('/new')
    expect(screen.getByRole('textbox', { name: 'First message' })).toHaveValue(
      'Draft that must survive',
    )
    expect(await screen.findByText('notes.txt')).toBeInTheDocument()
    expect(
      await screen.findByRole('button', { name: /^Agent: Research\. Switch agent$/ }),
    ).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(rpc.callsTo('sessions.create')).toEqual([{ agentId: 'research' }]))
  })

  it('opens with Ctrl+J while typing', async () => {
    const user = userEvent.setup()
    renderShell('/new', rpcWith())
    await screen.findByRole('button', { name: /^Agent: Main\. Switch agent$/ })
    await user.click(screen.getByRole('textbox', { name: 'First message' }))
    await user.keyboard('{Control>}j{/Control}')
    expect(await screen.findByRole('combobox', { name: 'Switch agent' })).toBeInTheDocument()
  })
})

describe('New agent… (A6)', () => {
  it('opens the new-agent form in Settings › Agents on a console that proved the operator', async () => {
    const user = userEvent.setup()
    useOperatorStanding.setState({ known: true, proved: true, via: null, presented: true })
    const { router } = await openChat(rpcWith())
    await openSwitcher(user)
    await user.click(screen.getByRole('button', { name: 'New agent…' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/agents'))
    expect(await screen.findByRole('dialog', { name: /new agent/i })).toBeInTheDocument()
    // Closing the form spends the link.
    await user.keyboard('{Escape}')
    await waitFor(() => expect(router.state.location.search).toBe(''))
  })

  it('is disabled with the reason on an unproved console, and sends nothing', async () => {
    const user = userEvent.setup()
    const rpc = rpcWith()
    useOperatorStanding.setState({ known: true, proved: false, via: 'unbound', presented: false })
    const { router } = await openChat(rpc)
    await openSwitcher(user)
    const button = screen.getByRole('button', { name: 'New agent…' })
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).toHaveAccessibleDescription(/Unlock this browser to edit agents/)
    await user.click(button)
    expect(rpc.callsTo('agents.create')).toEqual([])
    expect(router.state.location.pathname).toBe(CHAT_PATH)
    expect(screen.getByRole('combobox', { name: 'Switch agent' })).toBeInTheDocument()
  })

  it('does not open the form from a ?new=1 link on an unproved console', async () => {
    useOperatorStanding.setState({ known: true, proved: false, via: 'unbound', presented: false })
    const rpc = rpcWith()
    const { router } = renderShell('/settings/agents?new=1', rpc)
    expect(await screen.findByRole('button', { name: 'New agent' })).toBeDisabled()
    expect(screen.queryByRole('dialog', { name: /new agent/i })).toBeNull()
    await waitFor(() => expect(router.state.location.search).toBe(''))
    expect(rpc.callsTo('agents.create')).toEqual([])
  })
})

describe('only main (A7)', () => {
  it('still shows the chip, the one agent, a hint and New agent…', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith([{ id: 'main', name: 'Main', model: null, enabled: true }]))
    await openSwitcher(user)
    expect(screen.getAllByRole('option')).toHaveLength(1)
    expect(screen.getByText('Add an agent to work with more than one.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'New agent…' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Manage agents' })).toBeInTheDocument()
  })
})

describe('states', () => {
  it('says the list failed and retries', async () => {
    const user = userEvent.setup()
    let fail = true
    const rpc = rpcWith().handle('agents.list', () => {
      if (fail) throw new Error('down')
      return { agents: AGENTS }
    })
    await openChat(rpc)
    await user.click(await screen.findByRole('button', { name: /^Agent: main\. Switch agent$/ }))
    expect(await screen.findByText("Couldn't load agents")).toBeInTheDocument()
    fail = false
    await act(async () => {
      await user.click(screen.getByRole('button', { name: 'Retry' }))
    })
    expect(await screen.findAllByRole('option')).toHaveLength(4)
  })

  it('shows a loading state while the list is on its way', async () => {
    const user = userEvent.setup()
    const rpc = rpcWith().handle('agents.list', () => new Promise(() => {}))
    await openChat(rpc)
    await user.click(await trigger(/^Agent: main\. Switch agent$/))
    expect(await screen.findByRole('status', { name: 'Loading agents…' })).toBeInTheDocument()
    expect(screen.queryAllByRole('option')).toHaveLength(0)
    expect(screen.queryByText(/No agents match/)).toBeNull()
  })
})

describe('macOS keys (follow-up A6)', () => {
  it('closes on a second physical Ctrl+J, and ⌘J still toggles', async () => {
    vi.mocked(isMac).mockReturnValue(true)
    const user = userEvent.setup()
    await openChat(rpcWith())
    await user.keyboard('{Control>}j{/Control}')
    await screen.findByRole('combobox', { name: 'Switch agent' })
    await user.keyboard('{Control>}j{/Control}')
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
    await user.keyboard('{Meta>}j{/Meta}')
    await screen.findByRole('combobox', { name: 'Switch agent' })
    await user.keyboard('{Meta>}j{/Meta}')
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
  })

  it('keeps Ctrl+N and Ctrl+P moving the list', async () => {
    vi.mocked(isMac).mockReturnValue(true)
    const user = userEvent.setup()
    await openChat(rpcWith())
    await openSwitcher(user)
    await user.keyboard('{Control>}n{/Control}')
    await waitFor(() =>
      expect(screen.getByRole('option', { name: /^Research/ })).toHaveAttribute(
        'aria-selected',
        'true',
      ),
    )
    await user.keyboard('{Control>}p{/Control}')
    await waitFor(() =>
      expect(screen.getByRole('option', { name: /^Main/ })).toHaveAttribute(
        'aria-selected',
        'true',
      ),
    )
  })

  it('off Mac, Ctrl+N does not move the list and Ctrl+J closes', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    await openSwitcher(user)
    await user.keyboard('{Control>}n{/Control}')
    expect(screen.getByRole('option', { name: /^Main/ })).toHaveAttribute('aria-selected', 'true')
    await user.keyboard('{Control>}j{/Control}')
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Switch agent' })).toBeNull())
  })
})

describe('phone sheet', () => {
  it('opens as a sheet and leaves the search unfocused on a coarse pointer', async () => {
    stubMatchMedia((q) => q.includes('max-width: 767px') || q.includes('pointer: coarse'))
    try {
      const user = userEvent.setup()
      await openChat(rpcWith())
      await user.click(await trigger())
      const search = await screen.findByRole('combobox', { name: 'Switch agent' })
      expect(screen.getByRole('dialog')).toContainElement(search)
      expect(search).not.toHaveFocus()
      expect(screen.getByRole('dialog')).toContainElement(document.activeElement as HTMLElement)
    } finally {
      stubMatchMedia(() => false)
    }
  })
})

describe('phone sheet lookup (follow-up A4)', () => {
  /**
   * jsdom has no exit animation: give the closing sheet one, so it stays mounted
   * (Radix Presence waits for animationend) until the test ends.
   */
  function stubSheetExit(): MockInstance {
    const real = window.getComputedStyle.bind(window)
    return vi.spyOn(window, 'getComputedStyle').mockImplementation((el, pseudo) => {
      const css = real(el, pseudo)
      // Radix keeps the style object: read the state when it asks, not when it got it.
      const closed = () => el instanceof HTMLElement && el.dataset.state === 'closed'
      return new Proxy(css, {
        get: (target, prop) =>
          prop === 'animationName' ? (closed() ? 'slide-out' : 'none') : Reflect.get(target, prop),
      })
    })
  }

  it('does not navigate when the sheet is dismissed and the answer comes while it slides out', async () => {
    stubMatchMedia((q) => q.includes('max-width: 767px'))
    let style: MockInstance | undefined
    try {
      const user = userEvent.setup()
      let release!: () => void
      const base = rpcWith()
      const loaded = base.handlers.get('sessions.list')!
      const rpc = base.handle('sessions.list', (params: Record<string, unknown>) =>
        params.agentId
          ? new Promise((resolve) => {
              release = () =>
                resolve({
                  sessions: [
                    sessionRow('agent:writer:webchat:w1', { agent_id: 'writer', updated_at: NOW }),
                  ],
                })
            })
          : loaded(params),
      )
      style = stubSheetExit()
      const { router } = await openChat(rpc)
      await openSwitcher(user)
      await user.click(screen.getByRole('option', { name: /^Writer/ }))
      await waitFor(() => expect(release).toBeDefined())
      await user.keyboard('{Escape}')
      const dialog = await screen.findByRole('dialog', { hidden: true })
      expect(dialog).toHaveAttribute('data-state', 'closed')
      await act(async () => {
        release()
        await new Promise((r) => setTimeout(r, 20))
      })
      expect(router.state.location.pathname).toBe(CHAT_PATH)
    } finally {
      style?.mockRestore()
      stubMatchMedia(() => false)
    }
  })

  it('starts clean when reopened mid-close, and an older answer leaves the newer lookup alone', async () => {
    stubMatchMedia((q) => q.includes('max-width: 767px'))
    let style: MockInstance | undefined
    try {
      const user = userEvent.setup()
      const release: Record<string, () => void> = {}
      const base = rpcWith([
        ...AGENTS,
        { id: 'editor', name: 'Editor' },
        { id: 'critic', name: 'Critic' },
      ])
      const loaded = base.handlers.get('sessions.list')!
      const rpc = base.handle('sessions.list', (params: Record<string, unknown>) => {
        const id = params.agentId as string | undefined
        if (!id) return loaded(params)
        return new Promise((resolve) => {
          release[id] = () =>
            resolve({
              sessions: [sessionRow(`agent:${id}:webchat:s1`, { agent_id: id, updated_at: NOW })],
            })
        })
      })
      const asked = () =>
        rpc
          .callsTo('sessions.list')
          .map((p) => p.agentId)
          .filter(Boolean)
      const settle = (id: string) =>
        act(async () => {
          release[id]!()
          await new Promise((r) => setTimeout(r, 20))
        })
      const option = (name: RegExp) => screen.getByRole('option', { name })
      style = stubSheetExit()
      const { router } = await openChat(rpc)

      const chip = await trigger()
      await user.click(chip)
      await screen.findByRole('combobox', { name: 'Switch agent' })
      await user.click(option(/^Writer/))
      await waitFor(() => expect(asked()).toEqual(['writer']))
      const sheet = screen.getByRole('dialog')
      await user.keyboard('{Escape}')
      expect(sheet).toHaveAttribute('data-state', 'closed')

      // Reopened while it slides out: the same panel, with nothing pending.
      await user.click(chip)
      await waitFor(() => expect(sheet).toHaveAttribute('data-state', 'open'))
      expect(screen.getByRole('dialog')).toBe(sheet)
      expect(option(/^Writer/)).not.toHaveAttribute('data-pending')
      expect(within(sheet).getByRole('status')).toBeEmptyDOMElement()

      // The first lookup is still out: it does not hold up a second one.
      await user.click(option(/^Editor/))
      await waitFor(() => expect(asked()).toEqual(['writer', 'editor']))
      expect(option(/^Editor/)).toHaveAttribute('data-pending', 'true')

      // The first answer changes nothing: no move, and the second still blocks a third.
      await settle('writer')
      expect(router.state.location.pathname).toBe(CHAT_PATH)
      expect(sheet).toHaveAttribute('data-state', 'open')
      expect(option(/^Editor/)).toHaveAttribute('data-pending', 'true')
      await user.click(option(/^Critic/))
      expect(asked()).toEqual(['writer', 'editor'])
      expect(option(/^Critic/)).not.toHaveAttribute('data-pending')

      await settle('editor')
      await waitFor(() => expect(router.state.location.pathname).toBe('/chat/editor/webchat/s1'))
    } finally {
      style?.mockRestore()
      stubMatchMedia(() => false)
    }
  })
})

describe('opened by keyboard on a coarse pointer (follow-up A5)', () => {
  it('focuses the search when opened with Ctrl+J', async () => {
    stubMatchMedia((q) => q.includes('pointer: coarse'))
    try {
      const user = userEvent.setup()
      await openChat(rpcWith())
      await trigger()
      await user.keyboard('{Control>}j{/Control}')
      const search = await screen.findByRole('combobox', { name: 'Switch agent' })
      await waitFor(() => expect(search).toHaveFocus())
    } finally {
      stubMatchMedia(() => false)
    }
  })

  it('focuses the search when the chip is activated with Enter, and not when it is tapped', async () => {
    stubMatchMedia((q) => q.includes('pointer: coarse'))
    try {
      const user = userEvent.setup()
      await openChat(rpcWith())
      const chip = await trigger()
      chip.focus()
      await user.keyboard('{Enter}')
      const search = await screen.findByRole('combobox', { name: 'Switch agent' })
      await waitFor(() => expect(search).toHaveFocus())
      await user.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('combobox')).toBeNull())
      await user.click(chip)
      const again = await screen.findByRole('combobox', { name: 'Switch agent' })
      expect(again).not.toHaveFocus()
    } finally {
      stubMatchMedia(() => false)
    }
  })

  it('focuses the search for an assistive-tech click (detail 0), even after a tap', async () => {
    stubMatchMedia((q) => q.includes('pointer: coarse'))
    try {
      const user = userEvent.setup()
      await openChat(rpcWith())
      const chip = await trigger()
      await user.click(chip)
      await screen.findByRole('combobox', { name: 'Switch agent' })
      await user.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('combobox')).toBeNull())
      fireEvent.click(chip, { detail: 0 })
      const search = await screen.findByRole('combobox', { name: 'Switch agent' })
      await waitFor(() => expect(search).toHaveFocus())
    } finally {
      stubMatchMedia(() => false)
    }
  })

  it('focuses the search in the phone sheet when opened with Ctrl+J', async () => {
    stubMatchMedia((q) => q.includes('max-width: 767px') || q.includes('pointer: coarse'))
    try {
      const user = userEvent.setup()
      await openChat(rpcWith())
      await trigger()
      await user.keyboard('{Control>}j{/Control}')
      const search = await screen.findByRole('combobox', { name: 'Switch agent' })
      await waitFor(() => expect(search).toHaveFocus())
    } finally {
      stubMatchMedia(() => false)
    }
  })
})

describe('tablet popover (follow-up A5)', () => {
  it('leaves the search unfocused on a coarse pointer wider than a phone', async () => {
    stubMatchMedia((q) => q.includes('pointer: coarse'))
    try {
      const user = userEvent.setup()
      await openChat(rpcWith())
      await user.click(await trigger())
      const search = await screen.findByRole('combobox', { name: 'Switch agent' })
      expect(screen.getByRole('dialog', { name: 'Switch agent' })).toContainElement(search)
      expect(search).not.toHaveFocus()
    } finally {
      stubMatchMedia(() => false)
    }
  })

  it('focuses the search on a fine pointer', async () => {
    const user = userEvent.setup()
    await openChat(rpcWith())
    const search = await openSwitcher(user)
    await waitFor(() => expect(search).toHaveFocus())
  })
})
