import '@/test/web'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useOperatorStanding } from '@/lib/operator-standing'
import { usePendingQuestions } from '@/lib/pending-questions'
import { renderShell, resetShellState, sessionRow, shellRpc } from '@/test/web-shell'

beforeEach(() => {
  resetShellState()
  usePendingQuestions.getState().reset()
})

type User = ReturnType<typeof userEvent.setup>

const A = 'agent:main:webchat:a'
const B = 'agent:main:webchat:b'
const GHOST = 'agent:ghost:webchat:g'

function main() {
  return screen.getByRole('main')
}

/** Handlers the chat route needs once a test navigates into a session. */
function withChat<T extends ReturnType<typeof shellRpc>>(rpc: T): T {
  return rpc
    .handle('chat.history', { messages: [] })
    .handle('sessions.messages.subscribe', { subscribed: true })
    .handle('sessions.messages.unsubscribe', null)
}

// ── Sessions ────────────────────────────────────────────────────────────────

function sessionsRpc() {
  return shellRpc([
    sessionRow(A, { display_name: 'Alpha chat', message_count: 3 }),
    sessionRow(B, { display_name: 'Beta chat', message_count: 4 }),
    sessionRow(GHOST, { display_name: 'Ghost chat' }),
  ])
}

async function table() {
  return within(await within(main()).findByRole('region', { name: 'Sessions table' }))
}

/** The summary line under the title. */
function summary() {
  return within(main()).getByRole('list', { name: 'Summary' })
}

/** Opens a toolbar filter menu and picks an option. */
async function pickFilter(user: User, label: string, option: RegExp) {
  await user.click(within(main()).getByRole('button', { name: new RegExp(`^${label}:`) }))
  await user.click(await screen.findByRole('menuitemradio', { name: option }))
}

describe('Sessions page', () => {
  it('lists sessions with a summary line, chat links and an orphan flag', async () => {
    renderShell('/sessions', sessionsRpc())
    const rows = await table()
    expect(rows.getByRole('link', { name: 'Alpha chat' })).toHaveAttribute(
      'href',
      '/chat/main/webchat/a',
    )
    const ghost = rows.getByRole('link', { name: 'Ghost chat' }).closest('tr')!
    await waitFor(() => expect(within(ghost).getByText('Agent missing')).toBeInTheDocument())
    const alpha = rows.getByRole('link', { name: 'Alpha chat' }).closest('tr')!
    expect(within(alpha).queryByText('Agent missing')).toBeNull()
    expect(summary()).toHaveTextContent('3 sessions')
    expect(within(main()).getByText('7 messages')).toBeInTheDocument()
  })

  it('filters by agent from the filter menus', async () => {
    const user = userEvent.setup()
    renderShell('/sessions', sessionsRpc())
    const rows = await table()
    await pickFilter(user, 'Agent', /^ghost/)
    expect(rows.getByRole('link', { name: 'Ghost chat' })).toBeInTheDocument()
    expect(rows.queryByRole('link', { name: 'Beta chat' })).toBeNull()
    await user.click(within(main()).getByRole('button', { name: 'Clear filters' }))
    expect(rows.getByRole('link', { name: 'Alpha chat' })).toBeInTheDocument()
    expect(within(main()).getByRole('button', { name: 'Agent: All agents' })).toBeInTheDocument()
  })

  it('opens filtered to the agent the URL names, as the Usage page links it', async () => {
    const user = userEvent.setup()
    renderShell('/sessions?agent=ghost', sessionsRpc())
    const rows = await table()
    expect(rows.getByRole('link', { name: 'Ghost chat' })).toBeInTheDocument()
    expect(rows.queryByRole('link', { name: 'Alpha chat' })).toBeNull()
    expect(within(main()).getByRole('button', { name: /^Agent: ghost/ })).toBeInTheDocument()
    await user.click(within(main()).getByRole('button', { name: 'Clear filters' }))
    expect(rows.getByRole('link', { name: 'Alpha chat' })).toBeInTheDocument()
  })

  it('ignores an agent in the URL that no agent or session has', async () => {
    renderShell('/sessions?agent=nobody', sessionsRpc())
    const rows = await table()
    expect(rows.getByRole('link', { name: 'Alpha chat' })).toBeInTheDocument()
    expect(rows.getByRole('link', { name: 'Ghost chat' })).toBeInTheDocument()
    expect(within(main()).getByRole('button', { name: 'Agent: All agents' })).toBeInTheDocument()
    expect(within(main()).queryByRole('button', { name: 'Clear filters' })).toBeNull()
  })

  it('filters by status, and each option says how many it matches', async () => {
    const user = userEvent.setup()
    renderShell(
      '/sessions',
      shellRpc([
        sessionRow(A, { display_name: 'Open one', status: 'running' }),
        sessionRow(B, { display_name: 'Done one', status: 'done' }),
      ]),
    )
    const rows = await table()
    await user.click(within(main()).getByRole('button', { name: /^Status:/ }))
    const menu = await screen.findByRole('menu')
    expect(within(menu).getByRole('menuitemradio', { name: /^Completed/ })).toHaveTextContent(
      'Completed1',
    )
    await user.click(within(menu).getByRole('menuitemradio', { name: /^Completed/ }))
    expect(rows.queryByRole('link', { name: 'Open one' })).toBeNull()
    expect(rows.getByRole('link', { name: 'Done one' })).toBeInTheDocument()
  })

  it('renames a session inline', async () => {
    const user = userEvent.setup()
    const rpc = sessionsRpc().handle('sessions.rename', (p: Record<string, unknown>) => p)
    renderShell('/sessions', rpc)
    const rows = await table()
    await user.click(rows.getByRole('button', { name: 'Rename Alpha chat' }))
    const input = rows.getByRole('textbox', { name: 'Session name' })
    await user.clear(input)
    await user.type(input, 'Morning brief{Enter}')
    await waitFor(() =>
      expect(rpc.callsTo('sessions.rename')).toEqual([{ key: A, name: 'Morning brief' }]),
    )
  })

  it('a row menu opens the chat in a new tab, like the sidebar menu', async () => {
    const user = userEvent.setup()
    const opened = { opener: window as Window | null }
    const open = vi.spyOn(window, 'open').mockReturnValue(opened as unknown as Window)
    renderShell('/sessions', sessionsRpc())
    const rows = await table()
    await user.click(rows.getByRole('button', { name: 'Actions for Alpha chat' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Open in new tab' }))
    expect(open).toHaveBeenCalledWith('/chat/main/webchat/a', '_blank')
    expect(opened.opener).toBeNull()
    open.mockRestore()
  })

  it('bulk-deletes the selected sessions after confirming', async () => {
    const user = userEvent.setup()
    const rpc = sessionsRpc().handle('sessions.delete', { deleted: [A, B], errors: [] })
    renderShell('/sessions', rpc)
    const rows = await table()
    await user.click(rows.getByRole('checkbox', { name: 'Select Alpha chat' }))
    await user.click(rows.getByRole('checkbox', { name: 'Select Beta chat' }))
    const bulk = within(main()).getByRole('region', { name: 'Selected sessions' })
    expect(bulk).toHaveTextContent('2 sessions selected')
    await user.click(within(bulk).getByRole('button', { name: 'Delete selected' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Delete 2 sessions?')
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(rpc.callsTo('sessions.delete')).toEqual([{ keys: [A, B] }]))
  })

  it('reports a partial bulk delete', async () => {
    const user = userEvent.setup()
    const rpc = sessionsRpc().handle('sessions.delete', {
      deleted: [A],
      errors: [{ key: B, message: 'busy' }],
    })
    renderShell('/sessions', rpc)
    const rows = await table()
    await user.click(rows.getByRole('checkbox', { name: 'Select all shown sessions' }))
    await user.click(within(main()).getByRole('button', { name: 'Delete selected' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
    )
    expect(await within(main()).findByRole('alert')).toHaveTextContent(
      '1 deleted, 1 could not be deleted.',
    )
  })

  it('creates an agent from the new-session dialog, then opens the session', async () => {
    const user = userEvent.setup()
    const rpc = withChat(sessionsRpc())
      .handle('agents.create', { ok: true })
      .handle('sessions.create', { key: 'agent:scout:webchat:n1' })
    const { router } = renderShell('/sessions', rpc)
    await table()
    await user.click(within(main()).getByRole('button', { name: 'New session' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByRole('combobox', { name: /project/i })).toBeNull()
    expect(rpc.callsTo('projects.list')).toEqual([])
    await user.selectOptions(
      within(dialog).getByRole('combobox', { name: 'Agent' }),
      'Create a new agent…',
    )
    await user.type(within(dialog).getByRole('textbox', { name: 'New agent id' }), 'scout')
    await user.click(within(dialog).getByRole('button', { name: 'Create agent and start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/scout/webchat/n1'))
    expect(rpc.callsTo('agents.create')).toEqual([{ id: 'scout', name: 'scout' }])
    expect(rpc.callsTo('sessions.create')).toEqual([{ agentId: 'scout' }])
  })

  it('does not create an agent from a console that has not unlocked approvals', async () => {
    const user = userEvent.setup()
    const rpc = withChat(sessionsRpc()).handle('agents.create', { ok: true })
    useOperatorStanding.setState({ known: true, proved: false, via: 'unbound', presented: false })
    renderShell('/sessions', rpc)
    await table()
    await user.click(within(main()).getByRole('button', { name: 'New session' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByRole('combobox', { name: /project/i })).toBeNull()
    expect(rpc.callsTo('projects.list')).toEqual([])
    await user.selectOptions(
      within(dialog).getByRole('combobox', { name: 'Agent' }),
      'Create a new agent…',
    )
    await user.type(within(dialog).getByRole('textbox', { name: 'New agent id' }), 'scout')
    expect(within(dialog).getByRole('button', { name: 'Create agent and start' })).toBeDisabled()
    expect(dialog).toHaveTextContent('Unlock approvals to edit agents')
    expect(rpc.callsTo('agents.create')).toEqual([])
    // An existing agent still starts a session.
    await user.selectOptions(within(dialog).getByRole('combobox', { name: 'Agent' }), 'main')
    expect(within(dialog).getByRole('button', { name: /start/i })).toBeEnabled()
    useOperatorStanding.setState({ known: false })
  })

  it('offers New session in the empty state', async () => {
    renderShell('/sessions', shellRpc([]))
    expect(await within(main()).findByText('No sessions yet')).toBeInTheDocument()
    expect(within(main()).getAllByRole('button', { name: 'New session' }).length).toBe(2)
  })
})

describe('Sessions page: status, totals and failures', () => {
  it('shows each row’s lifecycle, the open/done/aborted breakdown and what is executing', async () => {
    renderShell(
      '/sessions',
      shellRpc([
        sessionRow(A, {
          display_name: 'Working',
          status: 'running',
          active_task: { status: 'running' },
        }),
        sessionRow(B, { display_name: 'Finished', status: 'done' }),
        sessionRow('agent:main:webchat:c', {
          display_name: 'Stopped',
          status: 'done',
          last_task: { status: 'cancelled' },
        }),
      ]),
    )
    const rows = await table()
    const row = (name: string) => rows.getByRole('link', { name }).closest('tr')!
    expect(row('Working').querySelector('[data-lifecycle]')).toHaveTextContent('Open')
    expect(within(row('Working')).getByText('Task running')).toBeInTheDocument()
    expect(row('Finished').querySelector('[data-lifecycle]')).toHaveTextContent('Completed')
    expect(row('Stopped').querySelector('[data-lifecycle]')).toHaveTextContent('Aborted')
    expect(within(main()).getByRole('status')).toHaveTextContent('1 session executing now')
    const line = within(summary())
    for (const text of ['1 open', '1 completed', '0 failed', '1 aborted']) {
      expect(line.getByText(text)).toBeInTheDocument()
    }
    expect(line.getByText('0 failed')).toHaveAttribute('title', 'Failed or timed out')
  })

  it('says the list is the newest 500 of the real total', { timeout: 15_000 }, async () => {
    const many = Array.from({ length: 500 }, (_, i) =>
      sessionRow(`agent:main:webchat:s${i}`, { display_name: `Chat ${i}` }),
    )
    const rpc = shellRpc().handle('sessions.list', { sessions: many, total: 812 })
    renderShell('/sessions', rpc)
    await within(main()).findByRole('region', { name: 'Sessions table' }, { timeout: 5000 })
    expect(await within(main()).findByRole('note', {}, { timeout: 5000 })).toHaveTextContent(
      'Showing the newest 500 of 812 sessions.',
    )
    expect(summary()).toHaveTextContent('812 sessions')
    // The total rides along with the list; no one-row count call is made.
    expect(rpc.callsTo('sessions.list').filter((p) => p.limit === 1)).toEqual([])
  })

  it('reports a single delete the gateway refused, and keeps the row', async () => {
    const user = userEvent.setup()
    const rpc = sessionsRpc().handle('sessions.delete', {
      deleted: [],
      errors: [`${A}: session is busy`],
    })
    renderShell('/sessions', rpc)
    const rows = await table()
    await user.click(rows.getByRole('button', { name: 'Actions for Alpha chat' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Delete' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
    )
    expect(await within(main()).findByRole('alert')).toHaveTextContent(
      `Couldn’t delete: ${A}: session is busy`,
    )
    expect(rpc.callsTo('sessions.delete')).toEqual([{ key: A }])
    expect(rows.getByRole('link', { name: 'Alpha chat' })).toBeInTheDocument()
  })

  it('reports a delete that throws', async () => {
    const user = userEvent.setup()
    const rpc = sessionsRpc().handle('sessions.delete', () => {
      throw new Error('gateway went away')
    })
    renderShell('/sessions', rpc)
    const rows = await table()
    await user.click(rows.getByRole('button', { name: 'Actions for Alpha chat' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Delete' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
    )
    expect(await within(main()).findByRole('alert')).toHaveTextContent(
      'Couldn’t delete: gateway went away',
    )
  })

  it('clears a pending question when its session is deleted', async () => {
    const user = userEvent.setup()
    usePendingQuestions.getState().present({
      id: `question:${A}`,
      sessionKey: A,
      questions: [{ question: 'Ship it?', options: [{ label: 'yes' }], multiSelect: false }],
      toolUseId: 't1',
      presentedAt: Date.now() + 60_000,
    })
    const rpc = sessionsRpc().handle('sessions.delete', { deleted: [A], errors: [] })
    renderShell('/sessions', rpc)
    const rows = await table()
    await user.click(rows.getByRole('button', { name: 'Actions for Alpha chat' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Delete' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete' }),
    )
    await waitFor(() => expect(usePendingQuestions.getState().items).toEqual([]))
  })

  it('keeps the rename open with the error when the rename fails', async () => {
    const user = userEvent.setup()
    const rpc = sessionsRpc().handle('sessions.rename', () => {
      throw new Error('name too long')
    })
    renderShell('/sessions', rpc)
    const rows = await table()
    await user.click(rows.getByRole('button', { name: 'Rename Alpha chat' }))
    const input = rows.getByRole('textbox', { name: 'Session name' })
    await user.clear(input)
    await user.type(input, 'Brief{Enter}')
    expect(await rows.findByRole('alert')).toHaveTextContent('Couldn’t rename: name too long')
    expect(rows.getByRole('textbox', { name: 'Session name' })).toHaveValue('Brief')
    expect(rows.getByRole('textbox', { name: 'Session name' })).toHaveAttribute(
      'aria-invalid',
      'true',
    )
  })
})
