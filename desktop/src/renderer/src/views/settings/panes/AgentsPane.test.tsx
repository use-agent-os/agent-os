import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useOperatorStanding } from '@/lib/operator-standing'
import { useConnection } from '@/stores/connection'
import type { RawAgent } from '@/views/agents/logic'
import { useUi } from '~/stores/ui'
import { cancelLanding, jumpTo, LAND_MS } from '../overview/jumps'
import { AgentsPane } from './AgentsPane'

const rpcCall = vi.fn()
vi.mock('@/app/providers', () => ({
  useRpc: () => ({ call: rpcCall, waitForConnection: async () => {} }),
}))

const MAIN: RawAgent = {
  id: 'main',
  name: 'Main',
  description: 'Primary AgentOS agent',
  isBuiltin: true,
  type: 'builtin',
  enabled: true,
  tools: [],
}
const RESEARCH: RawAgent = {
  id: 'research',
  name: 'Research',
  description: 'Reads papers and summarises them',
  type: 'custom',
  enabled: true,
  model: 'openai/gpt-5',
  workspace: '/tmp/agentos-home/research',
  tools: ['web_search', 'read_file'],
  skills: ['arxiv'],
}
const DESK: RawAgent = {
  id: 'trading',
  name: 'Trading desk',
  type: 'custom',
  enabled: true,
  tools: ['swap'],
}
const PAUSED: RawAgent = { id: 'ops', name: 'Ops', type: 'custom', enabled: false, tools: [] }

let listing: RawAgent[] = []

function Where() {
  return <output data-testid="where">{useLocation().pathname}</output>
}

function renderPane(onSheetKey?: (key: string) => void) {
  render(
    <MemoryRouter initialEntries={['/sessions']}>
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        {/* Stands in for the Settings sheet: what reaches it would close it. */}
        <div role="dialog" tabIndex={-1} onKeyDown={(e) => onSheetKey?.(e.key)}>
          <div className="stg-section" data-section="agents">
            <AgentsPane />
          </div>
        </div>
        <Where />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

function row(id: string): HTMLElement {
  const found = document.querySelector<HTMLElement>(`[data-agent="${id}"]`)
  if (!found) throw new Error(`no row for ${id}`)
  return found
}

async function loaded() {
  await waitFor(() => expect(document.querySelector('[data-agent]')).not.toBeNull())
}

function calls(method: string): unknown[] {
  return rpcCall.mock.calls.filter(([name]) => name === method).map(([, params]) => params)
}

function proved(value: boolean) {
  useOperatorStanding.setState({ known: true, proved: value, via: value ? null : 'unbound' })
}

beforeEach(() => {
  listing = [MAIN, RESEARCH, DESK, PAUSED]
  rpcCall.mockReset()
  rpcCall.mockImplementation(async (method: string) => {
    if (method === 'agents.list') return { agents: listing }
    if (method === 'sessions.create') return { key: 'agent:research:webchat:new' }
    return {}
  })
  useConnection.setState({ state: 'connected' })
  proved(true)
  useUi.setState({ settingsOpen: true })
  // A jump's wish outlives its test for a moment: forget the last one.
  jumpTo('agents')
  cancelLanding()
})

describe('AgentsPane', () => {
  it('asks for the gateway when it is not running, and never lists', () => {
    useConnection.setState({ state: 'disconnected' })
    renderPane()
    expect(screen.getByRole('heading', { name: 'Agents' })).toBeInTheDocument()
    expect(screen.getByText('Start the gateway to configure this.')).toBeInTheDocument()
    expect(rpcCall).not.toHaveBeenCalled()
  })

  it('lists every agent with what it is and what can be done to it', async () => {
    renderPane()
    await loaded()

    const stats = screen.getByRole('group', { name: 'Agents summary' })
    expect(within(stats).getByText('4')).toBeInTheDocument()
    expect(within(stats).getByText('3')).toBeInTheDocument()
    expect(within(stats).getByText('1')).toBeInTheDocument()

    const research = within(row('research'))
    expect(research.getByText('Research')).toBeInTheDocument()
    expect(research.getByText('Custom')).toBeInTheDocument()
    expect(research.getByText('openai/gpt-5')).toBeInTheDocument()
    expect(research.getByText('2 tools')).toBeInTheDocument()
    expect(research.getByText('1 skill')).toBeInTheDocument()
    expect(research.getByRole('list', { name: 'Tools of research' })).toHaveTextContent(
      'web_searchread_file',
    )
    expect(research.getByRole('button', { name: 'Edit research' })).toBeEnabled()
    expect(research.getByRole('button', { name: 'Delete research' })).toBeEnabled()

    // The gateway's own agent is read-only: a copy is the way to change it.
    const main = within(row('main'))
    expect(main.getByText('Built-in')).toBeInTheDocument()
    expect(main.getByRole('button', { name: 'Customize main' })).toBeEnabled()
    expect(main.queryByRole('button', { name: 'Edit main' })).toBeNull()
    expect(main.queryByRole('button', { name: 'Delete main' })).toBeNull()

    // The desk's agent is the app's: shown, never edited or deleted here.
    const desk = within(row('trading'))
    expect(desk.getByText('Kept in step with the Trading desk by the app.')).toBeInTheDocument()
    expect(desk.queryAllByRole('button')).toEqual([])

    expect(within(row('ops')).getByText('Off')).toBeInTheDocument()
    // Four agents: not enough to need a search.
    expect(screen.queryByRole('searchbox', { name: 'Search agents' })).toBeNull()
  })

  it('offers a search once the list is long, and says when nothing matches', async () => {
    listing = [MAIN, RESEARCH, DESK, PAUSED, { id: 'writer' }, { id: 'reviewer' }]
    renderPane()
    await loaded()
    const search = screen.getByRole('searchbox', { name: 'Search agents' })
    fireEvent.change(search, { target: { value: 'papers' } })
    expect(document.querySelectorAll('[data-agent]')).toHaveLength(1)
    fireEvent.change(search, { target: { value: 'nobody' } })
    expect(screen.getByText('No agent matches this search.')).toBeInTheDocument()
  })

  it('creates an agent with what was filled in', async () => {
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'New agent' }))
    const sheet = within(screen.getByRole('dialog', { name: 'New agent' }))
    fireEvent.change(sheet.getByLabelText('Agent ID'), { target: { value: ' writer ' } })
    fireEvent.change(sheet.getByLabelText('Display name'), { target: { value: 'Writer' } })
    fireEvent.change(sheet.getByLabelText('Provider'), { target: { value: 'ollama' } })
    fireEvent.change(sheet.getByLabelText('Model'), { target: { value: 'qwen3:8b' } })
    fireEvent.change(sheet.getByLabelText('Tools'), { target: { value: 'bash, read_file' } })
    listing = [...listing, { id: 'writer', name: 'Writer', type: 'custom' }]
    fireEvent.click(sheet.getByRole('button', { name: 'Create agent' }))

    await waitFor(() =>
      expect(calls('agents.create')).toEqual([
        {
          id: 'writer',
          name: 'Writer',
          provider: 'ollama',
          model: 'qwen3:8b',
          tools: ['bash', 'read_file'],
        },
      ]),
    )
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'New agent' })).toBeNull())
    expect(await screen.findByRole('button', { name: 'Edit writer' })).toBeInTheDocument()
  })

  it('refuses a missing or taken id before the gateway is asked', async () => {
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'New agent' }))
    const sheet = within(screen.getByRole('dialog', { name: 'New agent' }))
    fireEvent.click(sheet.getByRole('button', { name: 'Create agent' }))
    expect(sheet.getByRole('alert')).toHaveTextContent('Give the agent an ID.')

    fireEvent.change(sheet.getByLabelText('Agent ID'), { target: { value: 'Research' } })
    expect(sheet.queryByRole('alert')).toBeNull()
    fireEvent.click(sheet.getByRole('button', { name: 'Create agent' }))
    expect(sheet.getByRole('alert')).toHaveTextContent(
      'An agent with the ID Research already exists.',
    )
    expect(calls('agents.create')).toEqual([])
  })

  it('keeps the sheet open with the gateway’s refusal', async () => {
    rpcCall.mockImplementation(async (method: string) => {
      if (method === 'agents.list') return { agents: listing }
      throw Object.assign(new Error('Agent "writer" already exists'), { code: 'agent.exists' })
    })
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'New agent' }))
    const sheet = within(screen.getByRole('dialog', { name: 'New agent' }))
    fireEvent.change(sheet.getByLabelText('Agent ID'), { target: { value: 'writer' } })
    fireEvent.click(sheet.getByRole('button', { name: 'Create agent' }))
    expect(await sheet.findByRole('alert')).toHaveTextContent(
      'An agent with the ID writer already exists.',
    )
    expect(sheet.getByLabelText('Agent ID')).toHaveValue('writer')
  })

  it('saves an edit as only the fields that changed', async () => {
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'Edit research' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Edit research' }))
    expect(sheet.getByLabelText('Agent ID')).toBeDisabled()
    expect(sheet.getByLabelText('Tools')).toHaveValue('web_search, read_file')
    expect(sheet.getByLabelText('Workspace')).toHaveValue('/tmp/agentos-home/research')

    // Nothing changed: no RPC, and the sheet says so.
    fireEvent.click(sheet.getByRole('button', { name: 'Save changes' }))
    expect(sheet.getByRole('status')).toHaveTextContent('Nothing to save: no field changed.')
    expect(calls('agents.update')).toEqual([])

    fireEvent.change(sheet.getByLabelText('Display name'), { target: { value: 'Researcher' } })
    fireEvent.click(sheet.getByRole('switch', { name: 'Enabled' }))
    fireEvent.click(sheet.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(calls('agents.update')).toEqual([
        { id: 'research', name: 'Researcher', enabled: false },
      ]),
    )
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Edit research' })).toBeNull())
  })

  it('saves an agent’s own subagent limit and keeps its other subagent settings', async () => {
    // Another client added a delegate after this list was read.
    const since = { allow_agents: ['research', 'ops'], archive_after_minutes: 30 }
    listing = [MAIN, { ...RESEARCH, subagents: { allow_agents: ['ops'] } }]
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'Edit research' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Edit research' }))
    const field = sheet.getByLabelText('Subagents at once')
    expect(field).toHaveValue('')
    for (const bad of ['0', '1.5', '-2', 'two']) {
      fireEvent.change(field, { target: { value: bad } })
      fireEvent.click(sheet.getByRole('button', { name: 'Save changes' }))
      expect(sheet.getByRole('alert')).toHaveTextContent('whole number from 1')
      expect(field).toHaveFocus()
    }
    expect(calls('agents.update')).toEqual([])

    listing = [MAIN, { ...RESEARCH, subagents: since }]
    fireEvent.change(field, { target: { value: '4' } })
    fireEvent.click(sheet.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(calls('agents.update')).toEqual([
        { id: 'research', subagents: { ...since, max_concurrent_children: 4 } },
      ]),
    )
  })

  it('clears the subagent limit back to the gateway default', async () => {
    listing = [MAIN, { ...RESEARCH, subagents: { allow_agents: [], max_concurrent_children: 5 } }]
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'Edit research' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Edit research' }))
    const field = sheet.getByLabelText('Subagents at once')
    expect(field).toHaveValue('5')
    fireEvent.click(sheet.getByRole('button', { name: 'Save changes' }))
    expect(sheet.getByRole('status')).toHaveTextContent('Nothing to save')
    fireEvent.change(field, { target: { value: '' } })
    fireEvent.click(sheet.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(calls('agents.update')).toEqual([{ id: 'research', subagents: { allow_agents: [] } }]),
    )
  })

  it('creates an agent with its own subagent limit', async () => {
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'New agent' }))
    const sheet = within(screen.getByRole('dialog', { name: 'New agent' }))
    fireEvent.change(sheet.getByLabelText('Agent ID'), { target: { value: 'lead' } })
    fireEvent.change(sheet.getByLabelText('Subagents at once'), { target: { value: ' 3 ' } })
    fireEvent.click(sheet.getByRole('button', { name: 'Create agent' }))
    await waitFor(() =>
      expect(calls('agents.create')).toEqual([
        { id: 'lead', subagents: { max_concurrent_children: 3 } },
      ]),
    )
  })

  it('asks before throwing away an edit, and Escape never reaches Settings', async () => {
    const sheetKeys: string[] = []
    renderPane((key) => sheetKeys.push(key))
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'Edit research' }))
    const dialog = screen.getByRole('dialog', { name: 'Edit research' })
    fireEvent.change(within(dialog).getByLabelText('Description'), { target: { value: 'New' } })
    fireEvent.keyDown(dialog, { key: 'Escape' })

    const confirm = within(screen.getByRole('alertdialog', { name: 'Discard your changes?' }))
    fireEvent.click(confirm.getByRole('button', { name: 'Keep editing' }))
    expect(screen.getByRole('dialog', { name: 'Edit research' })).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    fireEvent.click(
      within(screen.getByRole('alertdialog', { name: 'Discard your changes?' })).getByRole(
        'button',
        { name: 'Discard' },
      ),
    )
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Edit research' })).toBeNull())
    expect(calls('agents.update')).toEqual([])
    expect(sheetKeys).toEqual([])
  })

  it('customizes a built-in agent as a new one under a free id', async () => {
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'Customize main' }))
    const sheet = within(screen.getByRole('dialog', { name: 'New agent' }))
    expect(sheet.getByLabelText('Agent ID')).toHaveValue('main-copy')
    expect(sheet.getByLabelText('Agent ID')).toBeEnabled()
    expect(sheet.getByLabelText('Display name')).toHaveValue('Main (copy)')
    fireEvent.click(sheet.getByRole('button', { name: 'Create agent' }))
    await waitFor(() =>
      expect(calls('agents.create')).toEqual([
        { id: 'main-copy', name: 'Main (copy)', description: 'Primary AgentOS agent' },
      ]),
    )
  })

  it('deletes an agent only after the confirm', async () => {
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'Delete research' }))
    const confirm = within(screen.getByRole('alertdialog', { name: 'Delete research?' }))
    expect(calls('agents.delete')).toEqual([])
    fireEvent.click(confirm.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(calls('agents.delete')).toEqual([])

    fireEvent.click(screen.getByRole('button', { name: 'Delete research' }))
    listing = listing.filter((a) => a.id !== 'research')
    fireEvent.click(
      within(screen.getByRole('alertdialog', { name: 'Delete research?' })).getByRole('button', {
        name: 'Delete',
      }),
    )
    await waitFor(() => expect(calls('agents.delete')).toEqual([{ id: 'research' }]))
    await waitFor(() => expect(document.querySelector('[data-agent="research"]')).toBeNull())
  })

  it('starts a chat with an agent and leaves Settings', async () => {
    renderPane()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: 'Chat with research' }))
    await waitFor(() => expect(calls('sessions.create')).toEqual([{ agentId: 'research' }]))
    await waitFor(() =>
      expect(screen.getByTestId('where')).toHaveTextContent(
        `/sessions/${encodeURIComponent('agent:research:webchat:new')}`,
      ),
    )
    expect(useUi.getState().settingsOpen).toBe(false)
  })

  it('is read-only in a window that is not the gateway owner’s', async () => {
    proved(false)
    renderPane()
    await loaded()
    expect(screen.getByTestId('agents-readonly')).toHaveTextContent(
      'Agents are read-only in this window.',
    )
    expect(screen.getByRole('button', { name: 'New agent' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Edit research' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Delete research' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Customize main' })).toBeDisabled()
    // Reading and chatting are not writes to the registry.
    expect(screen.getByRole('button', { name: 'Chat with research' })).toBeEnabled()
  })

  // The chat's agent switcher sends "New agent…" here with the create sheet wanted.
  it('opens the create sheet when a jump from the chat asks for it', async () => {
    jumpTo('agents', 'new')
    renderPane()
    await loaded()
    expect(await screen.findByRole('dialog', { name: /new agent/i })).toBeInTheDocument()
    expect(calls('agents.create')).toEqual([])
  })

  it('opens the create sheet on a jump while the pane is already showing', async () => {
    renderPane()
    await loaded()
    expect(screen.queryByRole('dialog', { name: /new agent/i })).toBeNull()
    act(() => jumpTo('agents', 'new'))
    expect(await screen.findByRole('dialog', { name: /new agent/i })).toBeInTheDocument()
  })

  it('does not open the create sheet from a jump in a window that cannot write', async () => {
    proved(false)
    jumpTo('agents', 'new')
    renderPane()
    await loaded()
    expect(screen.queryByRole('dialog', { name: /new agent/i })).toBeNull()
    expect(calls('agents.create')).toEqual([])
  })

  it('leaves a jump from a window that cannot write alone while the pane is showing', async () => {
    proved(false)
    renderPane()
    await loaded()
    act(() => jumpTo('agents', 'new'))
    expect(screen.queryByRole('dialog', { name: /new agent/i })).toBeNull()
    expect(calls('agents.create')).toEqual([])
  })

  it('opens the create sheet once: a later visit to the pane does not reopen it', async () => {
    jumpTo('agents', 'new')
    const first = render(
      <MemoryRouter>
        <QueryClientProvider client={new QueryClient()}>
          <AgentsPane />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByRole('dialog', { name: /new agent/i })).toBeInTheDocument()
    first.unmount()
    // Within the jump's 2 s: "Manage agents…" or a section revisit.
    renderPane()
    await loaded()
    expect(screen.queryByRole('dialog', { name: /new agent/i })).toBeNull()
  })

  describe('with the real landing', () => {
    beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }))
    afterEach(() => vi.useRealTimers())

    it('keeps the keyboard in the create sheet when the jump lands', async () => {
      // The landing stays armed: it must not pull focus to the heading behind the sheet.
      act(() => jumpTo('agents', 'new'))
      renderPane()
      const sheet = screen.getByRole('dialog', { name: /new agent/i })
      const inSheet = () => sheet.contains(document.activeElement)
      expect(inSheet()).toBe(true)
      await act(async () => {
        vi.advanceTimersByTime(LAND_MS + 30)
      })
      expect(inSheet()).toBe(true)
      expect(document.activeElement?.tagName).not.toBe('H1')
    })
  })

  it('turns read-only when the gateway refuses a write because of who asks', async () => {
    // A gateway that predates the standing says nothing up front.
    useOperatorStanding.setState({ known: false, proved: false, via: null })
    rpcCall.mockImplementation(async (method: string) => {
      if (method === 'agents.list') return { agents: listing }
      throw Object.assign(new Error('refused'), { code: 'agent.operator_required' })
    })
    renderPane()
    await loaded()
    expect(screen.queryByTestId('agents-readonly')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Delete research' }))
    fireEvent.click(
      within(screen.getByRole('alertdialog', { name: 'Delete research?' })).getByRole('button', {
        name: 'Delete',
      }),
    )
    expect(await screen.findByTestId('agents-readonly')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'New agent' })).toBeDisabled()
    expect(row('research')).toBeInTheDocument()
  })

  it('says so when the listing fails, with a way to try again', async () => {
    rpcCall.mockRejectedValueOnce(new Error('gateway busy'))
    renderPane()
    expect(await screen.findByText('Agents unavailable: gateway busy')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await loaded()
    expect(row('main')).toBeInTheDocument()
  })
})
