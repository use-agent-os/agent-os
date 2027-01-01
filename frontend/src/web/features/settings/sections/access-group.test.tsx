import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useApprovals } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { answersFree } from '@/test/render-web'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'

// Settings › Channels, Agents, Approvals and Environment (overhaul-control-ui
// 7.4, 7.5, 7.7, 7.14).

beforeEach(resetShellState)
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

const OFFLINE = 'The gateway is offline. Reconnect to use this.'

function channelsRpc() {
  return shellRpc()
    .handle('channels.status', {
      channels: [{ name: 'tg', type: 'telegram', status: 'running', connected: true }],
    })
    .handle('channels.pairing.list', {
      channels: [{ name: 'tg', pending: [{ sender_id: 42, username: 'alice' }], paired: [] }],
    })
    .handle('config.snapshot', {
      revision: 'r1',
      config: { channels: { channels: [{ name: 'tg', type: 'telegram' }] } },
      catalog: {
        channels: [
          {
            type: 'telegram',
            label: 'Telegram',
            fields: [
              { name: 'name', label: 'Name', required: true },
              { name: 'bot_token', label: 'Bot token', secret: true, required: true },
            ],
          },
        ],
      },
    })
    .handle('channels.pairing.approve', {})
}

function envRpc() {
  return shellRpc()
    .handle('env.list', {
      envFilePath: '~/.agentos/.env',
      setCount: 1,
      totalCount: 1,
      shadowedCount: 0,
      vars: [
        {
          name: 'OPENROUTER_API_KEY',
          isSet: true,
          source: 'home_file',
          masked: 'sk-or-…7f2a',
          secret: true,
          description: 'OpenRouter API key',
          url: '',
          category: 'provider',
          owner: '',
          required: false,
          writable: true,
          restartRequired: false,
          missing: false,
        },
      ],
    })
    .handle('env.reveal', { value: 'sk-or-v1-plaintext' })
}

describe('Channels', () => {
  it('lists a pending Telegram pairing request with Approve and Deny, and approves it', async () => {
    const rpc = channelsRpc()
    renderShell('/settings/channels', rpc)
    const card = await screen.findByRole('article', { name: 'Channel tg' })
    await within(card).findByText('@alice')
    expect(within(card).getByRole('button', { name: 'Deny' })).toBeEnabled()
    await answersFree()
    await userEvent.setup().click(within(card).getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(rpc.callsTo('channels.pairing.approve')).toEqual([{ channel: 'tg', senderId: '42' }]),
    )
  })

  it.each([
    ['dc', 'discord'],
    ['sl', 'slack'],
    ['teams', 'msteams'],
  ])(
    'lists a pending %s (%s) pairing request next to Telegram and approves it',
    async (name, type) => {
      const rpc = shellRpc()
        .handle('channels.status', {
          channels: [
            { name: 'tg', type: 'telegram', status: 'running', connected: true },
            { name, type, status: 'running', connected: true },
          ],
        })
        .handle('channels.pairing.list', {
          channels: [
            { name: 'tg', type: 'telegram', pending: [], paired: [{ sender_id: 7 }] },
            { name, type, pending: [{ sender_id: 'U99', display_name: 'Bob' }], paired: [] },
          ],
        })
        .handle('config.snapshot', { revision: 'r1', config: {}, catalog: { channels: [] } })
        .handle('channels.pairing.approve', {})
      renderShell('/settings/channels', rpc)
      const card = await screen.findByRole('article', { name: `Channel ${name}` })
      await within(card).findByText('Bob')
      expect(within(card).getByText(/must pair first/)).toBeInTheDocument()
      expect(within(card).queryByText(/Group messaging/)).toBeNull()
      const telegram = await screen.findByRole('article', { name: 'Channel tg' })
      expect(within(telegram).getByRole('heading', { name: 'Pairing' })).toBeInTheDocument()
      await answersFree()
      await userEvent.setup().click(within(card).getByRole('button', { name: 'Approve' }))
      await waitFor(() =>
        expect(rpc.callsTo('channels.pairing.approve')).toEqual([
          { channel: name, senderId: 'U99' },
        ]),
      )
    },
  )

  it('reads the list again when the gateway says a channel changed state', async () => {
    const rpc = channelsRpc()
    renderShell('/settings/channels', rpc)
    const card = await screen.findByRole('article', { name: 'Channel tg' })
    expect(within(card).getByText('running')).toBeInTheDocument()
    rpc.handle('channels.status', {
      channels: [{ name: 'tg', type: 'telegram', status: 'restarting', connected: false }],
    })
    act(() => rpc.emit('channel.status', { name: 'tg', state: 'retrying' }))
    expect(await within(card).findByText('restarting')).toBeInTheDocument()
  })

  it('shows no pairing panel for a channel the gateway does not pair', async () => {
    const rpc = shellRpc()
      .handle('channels.status', {
        channels: [{ name: 'mail', type: 'email', status: 'running', connected: true }],
      })
      .handle('channels.pairing.list', {
        channels: [{ name: 'mail', type: 'email', pending: [{ sender_id: 1 }], paired: [] }],
      })
      .handle('config.snapshot', { revision: 'r1', config: {}, catalog: { channels: [] } })
    renderShell('/settings/channels', rpc)
    const card = await screen.findByRole('article', { name: 'Channel mail' })
    expect(within(card).queryByRole('heading', { name: 'Pairing' })).toBeNull()
  })

  it('opens the setup dialog from ?setup=1', async () => {
    renderShell('/settings/channels?setup=1', channelsRpc())
    const dialog = await screen.findByRole('dialog', { name: 'Add a channel' })
    expect(await within(dialog).findByRole('radio', { name: /Telegram/ })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    expect(within(dialog).getByLabelText(/Bot token/)).toHaveAttribute('type', 'password')
  })
})

describe('Environment', () => {
  it('asks before revealing OPENROUTER_API_KEY, then masks it again after thirty seconds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const rpc = envRpc()
    renderShell('/settings/environment', rpc)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await user.click(await screen.findByRole('button', { name: 'Reveal OPENROUTER_API_KEY' }))
    // One click must not put the secret on screen.
    const confirm = await screen.findByRole('alertdialog', { name: 'Reveal OPENROUTER_API_KEY?' })
    expect(rpc.callsTo('env.reveal')).toEqual([])
    await user.click(within(confirm).getByRole('button', { name: 'Reveal' }))
    expect(await screen.findByText('sk-or-v1-plaintext')).toBeInTheDocument()
    expect(rpc.callsTo('env.reveal')).toEqual([{ name: 'OPENROUTER_API_KEY' }])

    act(() => {
      vi.advanceTimersByTime(15_000)
    })
    expect(screen.getByText('sk-or-v1-plaintext')).toBeInTheDocument()
    act(() => {
      vi.advanceTimersByTime(15_000)
    })
    await waitFor(() => expect(screen.queryByText('sk-or-v1-plaintext')).not.toBeInTheDocument())
    expect(screen.getByText('sk-or-…7f2a')).toBeInTheDocument()
  })

  it('cancelling the reveal confirmation fetches nothing', async () => {
    const rpc = envRpc()
    renderShell('/settings/environment', rpc)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Reveal OPENROUTER_API_KEY' }))
    const confirm = await screen.findByRole('alertdialog', { name: 'Reveal OPENROUTER_API_KEY?' })
    await user.click(within(confirm).getByRole('button', { name: 'Cancel' }))
    expect(rpc.callsTo('env.reveal')).toEqual([])
    expect(screen.queryByText('sk-or-v1-plaintext')).not.toBeInTheDocument()
  })

  it('disables Set with the offline reason once the gateway has been gone for the grace period', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    renderShell('/settings/environment', envRpc())
    const change = await screen.findByRole('button', { name: 'Change OPENROUTER_API_KEY' })
    expect(change).toBeEnabled()

    act(() => useConnection.getState().setState('disconnected'))
    act(() => {
      vi.advanceTimersByTime(2_100)
    })
    await waitFor(() => expect(change).toBeDisabled())
    const row = change.closest('li') as HTMLElement
    expect(within(row).getByText(OFFLINE)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add variable' })).toBeDisabled()
  })
})

describe('Offline', () => {
  it('disables pairing Approve with the offline reason', async () => {
    useConnection.getState().setState('disconnected')
    renderShell('/settings/channels', channelsRpc())
    const card = await screen.findByRole('article', { name: 'Channel tg' })
    expect(await within(card).findByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(within(card).getByText(OFFLINE)).toBeInTheDocument()
  })
})

describe('Agents', () => {
  it('customizes a built-in with multiple tools and advanced paths in one create', async () => {
    const rpc = shellRpc()
      .handle('agents.list', {
        agents: [
          { id: 'main', name: 'Main Agent', description: 'Primary agent', type: 'builtin' },
          { id: 'main-copy', type: 'custom' },
        ],
      })
      .handle('agents.create', {})
    renderShell('/settings/agents', rpc)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Customize' }))
    const form = within(await screen.findByRole('dialog'))
    expect(form.getByLabelText('Agent ID')).toHaveValue('main-copy-2')
    expect(form.getByLabelText('Display name')).toHaveValue('Main Agent (copy)')
    expect(form.getByLabelText('Description')).toHaveValue('Primary agent')
    await user.clear(form.getByLabelText('Description'))
    await user.type(form.getByLabelText('Description'), ' Reads papers ')
    await user.type(form.getByLabelText('Provider'), 'ollama')
    await user.type(form.getByLabelText('Model'), 'qwen3:8b')
    await user.type(form.getByLabelText('Tools'), 'web_search, , read_file ')
    await user.click(form.getByRole('switch', { name: 'Enabled' }))
    expect(form.getByLabelText('Workspace')).not.toBeVisible()
    await user.click(form.getByText('Advanced'))
    await user.type(form.getByLabelText('Workspace'), ' ~/work/research ')
    await user.type(form.getByLabelText('Agent directory'), '~/agents/research')
    await user.click(form.getByRole('button', { name: 'Create' }))
    await waitFor(() =>
      expect(rpc.callsTo('agents.create')).toEqual([
        {
          id: 'main-copy-2',
          name: 'Main Agent (copy)',
          description: 'Reads papers',
          provider: 'ollama',
          model: 'qwen3:8b',
          tools: ['web_search', 'read_file'],
          enabled: false,
          workspace: '~/work/research',
          agentDir: '~/agents/research',
        },
      ]),
    )
    expect(rpc.callsTo('agents.update')).toEqual([])
  })

  it('keeps a new draft after a duplicate ID and leaves blank fields to the gateway', async () => {
    const rpc = shellRpc()
      .handle('agents.list', { agents: [{ id: 'main', type: 'builtin' }] })
      .handle('agents.create', {})
    renderShell('/settings/agents', rpc)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'New agent' }))
    const form = within(await screen.findByRole('dialog'))
    const id = form.getByLabelText('Agent ID')
    await user.type(id, 'MAIN')
    await user.click(form.getByRole('button', { name: 'Create' }))
    expect(form.getByRole('alert')).toHaveTextContent('already exists')
    expect(rpc.callsTo('agents.create')).toEqual([])
    await user.clear(id)
    await user.type(id, 'scout')
    await user.click(form.getByRole('button', { name: 'Cancel' }))
    await user.click(await screen.findByRole('button', { name: 'Keep editing' }))
    await user.click(form.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(rpc.callsTo('agents.create')).toEqual([{ id: 'scout' }]))
  })

  it('sends only changed fields when editing a custom agent', async () => {
    const rpc = shellRpc()
      .handle('agents.list', {
        agents: [{ id: 'scout', tools: ['web_search'], workspace: '~/work' }],
      })
      .handle('agents.update', {})
    renderShell('/settings/agents', rpc)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Edit' }))
    const form = within(await screen.findByRole('dialog'))
    expect(form.getByLabelText('Agent ID')).toBeDisabled()
    await user.type(form.getByLabelText('Tools'), ', read_file')
    await user.click(form.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('agents.update')).toEqual([
        { id: 'scout', tools: ['web_search', 'read_file'] },
      ]),
    )
  })

  it('sets how many subagents run at once and keeps the rest of the block as it is now', async () => {
    const before = { allow_agents: ['writer'], cascade_on_parent_kill: false }
    // Changed by someone else while the form is open.
    const since = { ...before, allow_agents: ['writer', 'critic'], delegation_mode: 'prefer' }
    let subagents: Record<string, unknown> = before
    const rpc = shellRpc()
      .handle('agents.list', () => ({ agents: [{ id: 'lead', subagents }] }))
      .handle('agents.update', {})
    renderShell('/settings/agents', rpc)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Edit' }))
    const form = within(await screen.findByRole('dialog'))
    const field = form.getByLabelText('Subagents at once')
    expect(field).toHaveValue('')
    for (const bad of ['0', '1.5', '-2', 'two']) {
      await user.clear(field)
      await user.type(field, bad)
      await user.click(form.getByRole('button', { name: 'Save' }))
      expect(form.getByRole('alert')).toHaveTextContent('whole number from 1')
    }
    expect(rpc.callsTo('agents.update')).toEqual([])
    await user.click(form.getByRole('button', { name: 'Cancel' }))
    await user.click(await screen.findByRole('button', { name: 'Keep editing' }))
    subagents = since
    await user.clear(field)
    await user.type(field, '4')
    await user.click(form.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('agents.update')).toEqual([
        { id: 'lead', subagents: { ...since, max_concurrent_children: 4 } },
      ]),
    )
  })

  it('clears the limit back to the gateway default without touching the other settings', async () => {
    const rpc = shellRpc()
      .handle('agents.list', {
        agents: [{ id: 'lead', subagents: { allow_agents: [], max_concurrent_children: 5 } }],
      })
      .handle('agents.update', {})
    renderShell('/settings/agents', rpc)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Edit' }))
    const form = within(await screen.findByRole('dialog'))
    const field = form.getByLabelText('Subagents at once')
    expect(field).toHaveValue('5')
    await user.click(form.getByRole('button', { name: 'Save' }))
    expect(form.getByRole('status')).toHaveTextContent('Nothing to save')
    await user.clear(field)
    await user.click(form.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('agents.update')).toEqual([
        { id: 'lead', subagents: { allow_agents: [] } },
      ]),
    )
  })

  it('creates an agent with its own limit', async () => {
    const rpc = shellRpc().handle('agents.list', { agents: [] }).handle('agents.create', {})
    renderShell('/settings/agents', rpc)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'New agent' }))
    const form = within(await screen.findByRole('dialog'))
    await user.type(form.getByLabelText('Agent ID'), 'lead')
    await user.type(form.getByLabelText('Subagents at once'), ' 3 ')
    await user.click(form.getByRole('button', { name: 'Create' }))
    await waitFor(() =>
      expect(rpc.callsTo('agents.create')).toEqual([
        { id: 'lead', subagents: { max_concurrent_children: 3 } },
      ]),
    )
  })

  it('locks built-ins and deletes a custom agent after confirmation', async () => {
    const rpc = shellRpc()
      .handle('agents.list', {
        agents: [
          { id: 'main', name: 'main', type: 'builtin' },
          { id: 'research', name: 'Research', type: 'custom' },
        ],
      })
      .handle('agents.delete', {})
    renderShell('/settings/agents', rpc)
    const user = userEvent.setup()
    const builtin = await screen.findByRole('article', { name: 'Agent main' })
    expect(within(builtin).getByRole('button', { name: 'Customize' })).toBeEnabled()
    expect(within(builtin).queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()

    const custom = screen.getByRole('article', { name: 'Agent research' })
    await user.click(within(custom).getByRole('button', { name: 'Delete' }))
    const confirm = await screen.findByRole('alertdialog', { name: 'Delete research?' })
    await user.click(within(confirm).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(rpc.callsTo('agents.delete')).toEqual([{ id: 'research' }]))
  })
})

describe('Approvals', () => {
  it('shows the permission mode and a pending request with its full arguments', async () => {
    const pending = {
      id: 'a1',
      toolName: 'bash',
      sessionKey: 'agent:main:web:1',
      args: { command: 'rm -rf build', cwd: '/srv/app' },
    }
    // The approval monitor backfills from GET /api/approvals on entry.
    vi.spyOn(globalThis, 'fetch').mockImplementation(
      async () => new Response(JSON.stringify({ pending: [pending], mode: 'prompt' })),
    )
    useApprovals.getState().upsert(pending)
    const rpc = shellRpc().handle('config.snapshot', {
      revision: 'r1',
      config: { permissions: { mode: 'ask' } },
    })
    renderShell('/settings/approvals', rpc)
    const group = await screen.findByRole('radiogroup', { name: 'Permission mode' })
    // Exactly the three modes, and none of the controls they replaced.
    expect(within(group).getAllByRole('radio')).toHaveLength(3)
    await waitFor(() => expect(within(group).getByRole('radio', { name: /^Ask/ })).toBeChecked())
    expect(within(group).getByRole('radio', { name: /^Auto/ })).toBeEnabled()
    expect(within(group).getByRole('radio', { name: /^Bypass permissions/ })).not.toBeChecked()
    expect(screen.queryByText(/elevated/i)).not.toBeInTheDocument()
    expect(screen.queryByText('Approval strategy')).not.toBeInTheDocument()
    expect(screen.queryByText(/Automations permission mode/)).not.toBeInTheDocument()
    await userEvent.setup().click(screen.getByText('Full arguments'))
    expect(screen.getByText(/"cwd": "\/srv\/app"/)).toBeVisible()
    // Its answers never move by an animation: what they are in only fades, and the
    // section opened first comes in with the page.
    const pane = screen.getByRole('region', { name: 'Approvals settings' })
    const around: string[] = []
    for (let el = screen.getByText('Full arguments').parentElement!; el !== pane;) {
      around.push(el.className)
      el = el.parentElement!
    }
    expect(around.at(-1)).toContain('max-w-[52rem]')
    expect(around.join(' ')).not.toMatch(/anim-(?!fade-in)/)
  })

  it('warns on Bypass permissions and saves the choice as permissions.mode', async () => {
    const user = userEvent.setup()
    vi.spyOn(globalThis, 'fetch').mockImplementation(
      async () => new Response(JSON.stringify({ pending: [], mode: 'prompt' })),
    )
    // An older config: no `mode`, so the legacy default_mode (the token
    // `bypass`) reads as Auto.
    const rpc = shellRpc().handle('config.snapshot', {
      revision: 'r1',
      config: { permissions: { mode: null, default_mode: 'bypass' } },
    })
    renderShell('/settings/approvals', rpc)
    const group = await screen.findByRole('radiogroup', { name: 'Permission mode' })
    await waitFor(() => expect(within(group).getByRole('radio', { name: /^Auto/ })).toBeChecked())
    expect(screen.queryByText(/delete files, run any command/)).not.toBeInTheDocument()

    await user.click(within(group).getByRole('radio', { name: /^Bypass permissions/ }))
    expect(await screen.findByText(/delete files, run any command/)).toBeVisible()

    await user.click(await screen.findByRole('button', { name: /^Save/ }))
    await waitFor(() =>
      expect(rpc.calls.some((c) => JSON.stringify(c).includes('"permissions.mode":"bypass"'))).toBe(
        true,
      ),
    )
  })

  it('re-reads the pending queue when Refresh is pressed', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.fn<typeof fetch>(
      async () => new Response(JSON.stringify({ pending: [], mode: 'prompt' }), { status: 200 }),
    )
    vi.stubGlobal('fetch', fetchMock)
    renderShell('/settings/approvals')
    const refresh = await screen.findByRole('button', { name: 'Refresh' })
    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    const before = fetchMock.mock.calls.length
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          pending: [{ id: 'r1', namespace: 'exec', toolName: 'bash', command: 'make deploy' }],
          mode: 'prompt',
        }),
        { status: 200 },
      ),
    )
    await user.click(refresh)
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(before))
    expect(String(fetchMock.mock.calls.at(-1)?.[0])).toContain('/api/approvals')
    expect(await screen.findByRole('heading', { name: '1 pending request' })).toBeInTheDocument()
    vi.unstubAllGlobals()
  })
})
