import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import { pressClock } from '@/test/press-clock'
import { answersFree } from '@/test/render-web'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { oauthRedirect } from './mcp'

beforeEach(resetShellState)
afterEach(() => {
  useDeviceGate.setState({ ...NO_DEVICE_GATE })
  vi.restoreAllMocks()
  vi.useRealTimers()
})

const OFFLINE = 'The gateway is offline. Reconnect to use this.'

// ── Skills ──────────────────────────────────────────────────────────────────

const weather = {
  name: 'weather',
  description: 'Forecasts',
  status: 'needs_setup',
  eligible: false,
  missing_env: ['WEATHER_KEY'],
  acquisition: { kind: 'hub', removable: true, updatable: true, identifier: 'acme/weather' },
  availability: { offered: false, reason: 'ineligible' },
}

// Ready, but the agent is never told about it.
const digest = {
  name: 'digest',
  status: 'ready',
  eligible: true,
  availability: { offered: false, reason: 'prompt_budget', detail: 'Over the prompt budget.' },
}

function skillsRpc() {
  return shellRpc()
    .handle('skills.list', { skills: [weather, digest] })
    .handle('skills.search', {
      results: [{ name: 'notes', identifier: 'hub/notes', source: 'clawhub', installed: false }],
    })
    .handle('skills.install', { success: true, name: 'notes' })
    .handle('skills.uninstall', { success: true })
    .handle('env.set', { ok: true })
}

describe('Settings › Skills', () => {
  it.each([
    [20, 120],
    [20, 200],
    [20, 300],
    [20, 420],
    [550, 600],
  ])('ready after %i ms, a second click after %i ms installs no other', async (takes, gap) => {
    const ALL = ['alpha', 'beta', 'gamma']
    let missing = ALL
    let ready = () => {}
    const rpc = shellRpc()
      .handle('skills.list', () => ({
        skills: [
          {
            ...{ name: 'charts', status: 'needs_setup', eligible: false, missing_bins: missing },
            install: ALL.map((id) => ({ id, kind: 'npm', label: id, bins: [id] })),
          },
        ],
      }))
      .handle('skills.deps.install', (params: Record<string, unknown>) => {
        missing = missing.filter((id) => id !== params.install_id)
        return new Promise((resolve) => {
          ready = () => resolve({ success: true, missing_still: { bins: missing, env: [] } })
        })
      })
    const installed = () => rpc.callsTo('skills.deps.install').map((params) => params.install_id)
    renderShell('/settings/skills', rpc)
    fireEvent.click(await screen.findByRole('button', { name: /charts/ }))
    const option = (n: number) => screen.getAllByRole('button', { name: /^Install via/ })[n]!
    await screen.findAllByRole('button', { name: /^Install via/ })
    // What is missing is listed above, a line each, in a low window that scrolls.
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function (this: HTMLElement) {
        const at = screen.queryAllByRole('button', { name: /^Install/ }).indexOf(this)
        const above = document.querySelectorAll('code.set-key').length
        return new DOMRect(0, (above + Math.max(at, 0)) * 36, 90, 28)
      })
    const hand = pressClock()
    hand.pause()
    const place = option(0).getBoundingClientRect().y
    fireEvent.click(option(0))
    await waitFor(() => expect(installed()).toEqual(['alpha']))
    hand.pass(takes)
    ready()
    await waitFor(() => expect(option(1).getBoundingClientRect().y).toBe(place))
    hand.pass(gap - takes)
    fireEvent.click(option(1))
    await new Promise(requestAnimationFrame)
    expect(installed()).toEqual(['alpha'])
    hand.pause()
    fireEvent.click(option(1))
    await waitFor(() => expect(installed()).toEqual(['alpha', 'beta']))
    spy.mockRestore()
  })

  it('installs a community skill', async () => {
    const user = userEvent.setup()
    const rpc = skillsRpc()
    renderShell('/settings/skills', rpc)
    await user.click(await screen.findByRole('tab', { name: 'Community' }))
    const install = await screen.findByRole('button', { name: 'Install notes' })
    await answersFree()
    await user.click(install)
    await waitFor(() =>
      expect(rpc.callsTo('skills.install')).toEqual([
        { identifier: 'hub/notes', source: 'clawhub', force: false },
      ]),
    )
  })

  it('disables Install with the reason while the gateway is offline', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useConnection.getState().setState('disconnected')
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    renderShell('/settings/skills', skillsRpc())
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_100)
    })
    await user.click(await screen.findByRole('tab', { name: 'Community' }))
    const install = await screen.findByRole('button', { name: 'Install notes' })
    expect(install).toBeDisabled()
    expect(install).toHaveAccessibleDescription(OFFLINE)
    expect(screen.getByRole('button', { name: 'Install' })).toBeDisabled()
  })

  it('shows the gap between installed and offered, and uninstalls after confirming', async () => {
    const user = userEvent.setup()
    const rpc = skillsRpc()
    renderShell('/settings/skills', rpc)
    expect(
      await screen.findByText('1 ready skill is not offered to the agent. Open it to see why.'),
    ).toBeInTheDocument()
    // The row is named by its visible text, starting with the skill name (WCAG 2.5.3).
    const digest = screen.getByRole('button', { name: /^digest\b/ })
    expect(digest).not.toHaveAttribute('aria-label')
    expect(digest).toHaveAccessibleName(/^digest Ready Not offered — prompt too long/)
    await user.click(screen.getByRole('button', { name: /^weather\b/ }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Uninstall' }))
    const confirm = await screen.findByRole('alertdialog')
    expect(rpc.callsTo('skills.uninstall')).toEqual([])
    await user.click(within(confirm).getByRole('button', { name: 'Uninstall' }))
    await waitFor(() => expect(rpc.callsTo('skills.uninstall')).toEqual([{ name: 'weather' }]))
  })

  it('sets a missing env key through a masked input', async () => {
    const user = userEvent.setup()
    const rpc = skillsRpc()
    renderShell('/settings/skills', rpc)
    await user.click(await screen.findByRole('button', { name: /^weather\b/ }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Set WEATHER_KEY' }))
    const input = within(dialog).getByLabelText('Value for WEATHER_KEY')
    expect(input).toHaveAttribute('type', 'password')
    await user.type(input, 's3cret')
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('env.set')).toEqual([{ name: 'WEATHER_KEY', value: 's3cret' }]),
    )
    // Not a paired browser: sent as it always was.
    expect(rpc.signedCalls).toEqual([])
  })

  it('on a paired browser signs the key before it is sent', async () => {
    useDeviceGate.setState({
      required: true,
      enroll: false,
      sessionNotSent: false,
      via: 'device_session',
    })
    const user = userEvent.setup()
    const rpc = skillsRpc()
    renderShell('/settings/skills', rpc)
    await user.click(await screen.findByRole('button', { name: /^weather\b/ }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Set WEATHER_KEY' }))
    await user.type(within(dialog).getByLabelText('Value for WEATHER_KEY'), 's3cret')
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('env.set')).toEqual([{ name: 'WEATHER_KEY', value: 's3cret' }]),
    )
    expect(rpc.signedCalls).toEqual(['env.set'])
  })

  it('marks the tab and the status that are chosen, each row with its own mark', async () => {
    const user = userEvent.setup()
    renderShell('/settings/skills', skillsRpc())
    const filter = await screen.findByRole('group', { name: 'Filter by status' })
    const marked = (menu: HTMLElement) =>
      [...menu.querySelectorAll('.menu-mark')].map((mark) => mark.parentElement)
    expect(marked(filter)).toEqual([within(filter).getByRole('button', { name: /^All/ })])
    await user.click(within(filter).getByRole('button', { name: /^Ready/ }))
    const ready = within(filter).getByRole('button', { name: /^Ready/, pressed: true })
    expect(marked(filter)).toEqual([ready])
    expect(marked(screen.getByRole('tablist'))).toEqual([
      screen.getByRole('tab', { name: 'Installed', selected: true }),
    ])
  })

  it('shows the partner brand marks with alt text', async () => {
    const user = userEvent.setup()
    renderShell('/settings/skills', skillsRpc())
    await user.click(await screen.findByRole('tab', { name: 'Bankr' }))
    expect(await screen.findByRole('img', { name: 'Bankr logo' })).toBeInTheDocument()
  })
})

// ── MCP ─────────────────────────────────────────────────────────────────────

const remote = {
  name: 'remote',
  transport: 'streamable_http',
  url: 'https://mcp.example.com/mcp',
  command: null,
  args: [],
  env: {},
  headers: {},
  oauth: true,
  tool_timeout_seconds: 30,
}

function mcpRpc() {
  return shellRpc()
    .handle('config.snapshot', {
      config: { mcp: { enabled: true, servers: [remote] } },
      revision: 'r1',
    })
    .handle('mcp.status', {
      enabled: true,
      servers: [{ name: 'remote', oauth: true, authenticated: false, connected: false }],
    })
    .handle('mcp.oauth.start', { authorizationUrl: 'https://auth.example.com/authorize?x=1' })
}

/** As the gateway: after the save the entry is gone, so its name alone is not enough. */
function clearSignIn({ url }: Record<string, unknown>) {
  if (!url) throw new Error('MCP server not found: remote')
  return { cleared: true }
}

describe('Settings › MCP: servers first, presets in Add server', () => {
  const RISK = /act on a real brokerage account/
  const trading = {
    ...remote,
    name: 'my-broker',
    url: 'https://agent.robinhood.com/mcp/trading',
    tool_timeout_seconds: 90,
  }

  function serversRpc(servers: unknown[], status: Record<string, unknown>[] = []) {
    return mcpRpc()
      .handle('config.snapshot', { config: { mcp: { enabled: true, servers } }, revision: 'r1' })
      .handle('mcp.status', { enabled: true, servers: status })
      .handle('config.patch', {})
      .handle('mcp.connect', { authorizationRequired: true })
  }

  async function openAdd(user: ReturnType<typeof userEvent.setup>) {
    await user.click((await screen.findAllByRole('button', { name: 'Add server' }))[0]!)
    return within(await screen.findByRole('dialog', { name: 'Add MCP server' }))
  }

  it('puts the servers right under the runtime switch, with no featured card', async () => {
    renderShell('/settings/mcp', serversRpc([remote]))
    const section = await screen.findByRole('region', { name: 'Configured servers' })
    const runtime = screen.getByRole('switch', { name: /MCP runtime/ }).closest('.set-card')!
    expect(runtime.nextElementSibling).toBe(section)
    expect(within(section).getByRole('button', { name: 'Add server' })).toBeInTheDocument()
    expect(screen.queryByText(/Robinhood/)).toBeNull()
    expect(screen.queryByText(RISK)).toBeNull()
  })

  it('offers Custom and each preset as one group of choices, usable by keyboard', async () => {
    const user = userEvent.setup()
    const rpc = serversRpc([])
    renderShell('/settings/mcp', rpc)
    const dialog = await openAdd(user)
    const group = within(dialog.getByRole('group', { name: 'Start from' }))
    expect(group.getAllByRole('radio')).toHaveLength(2)
    expect(group.getByRole('radio', { name: 'Custom' })).toBeChecked()
    expect(dialog.queryByText(RISK)).toBeNull()
    await user.type(dialog.getByLabelText('Name'), 'half-typed')

    await user.click(group.getByRole('radio', { name: 'Custom' }))
    await user.keyboard('{ArrowDown}')
    expect(group.getByRole('radio', { name: 'Robinhood agentic trading' })).toBeChecked()
    expect(group.getByRole('radio', { name: 'Robinhood agentic trading' })).toHaveFocus()
    expect(dialog.getByText(RISK)).toBeInTheDocument()
    expect(dialog.getByText(/Authorization uses OAuth/)).toBeInTheDocument()
    expect(dialog.getByRole('link', { name: 'Setup guide' })).toHaveAttribute(
      'href',
      'https://robinhood.com/us/en/support/articles/agentic-trading-overview/#ConnectyourAIagent',
    )
    expect(dialog.getByLabelText('Name')).toHaveValue('robinhood-trading')

    // Looking at a preset does not lose what was typed.
    await user.click(group.getByRole('radio', { name: 'Custom' }))
    expect(dialog.getByLabelText('Name')).toHaveValue('half-typed')
    await user.click(group.getByRole('radio', { name: 'Robinhood agentic trading' }))
    await user.click(dialog.getByRole('button', { name: 'Apply' }))

    // Staged only: the warning is on the row, and nothing is saved or connected.
    const row = within((await screen.findByText('robinhood-trading')).closest('li')!)
    expect(row.getByText(RISK)).toBeInTheDocument()
    expect(rpc.callsTo('config.patch')).toEqual([])
    expect(rpc.callsTo('mcp.connect')).toEqual([])
    await user.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('config.patch')).toEqual([
        {
          patches: {
            'mcp.servers': [{ ...trading, name: 'robinhood-trading', tool_timeout_seconds: 30 }],
          },
          expectedRevision: 'r1',
        },
      ]),
    )
  })

  it('edits a renamed entry of the preset instead of adding a second one', async () => {
    const user = userEvent.setup()
    const rpc = serversRpc([remote, trading])
    renderShell('/settings/mcp', rpc)
    const dialog = await openAdd(user)
    await user.click(dialog.getByRole('radio', { name: 'Robinhood agentic trading' }))
    expect(dialog.getByRole('status')).toHaveTextContent('Already configured as my-broker.')
    expect(dialog.getByLabelText('Name')).toHaveValue('my-broker')
    const timeout = dialog.getByLabelText('Tool timeout (seconds)')
    await user.clear(timeout)
    await user.type(timeout, '60')
    await user.click(dialog.getByRole('button', { name: 'Apply' }))
    await user.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('config.patch')).toEqual([
        {
          patches: { 'mcp.servers': [remote, { ...trading, tool_timeout_seconds: 60 }] },
          expectedRevision: 'r1',
        },
      ]),
    )
  })

  it('shows the warning on the row until the server is connected, and in its editor', async () => {
    const user = userEvent.setup()
    const state = { name: 'my-broker', oauth: true, authenticated: false, connected: false }
    const { unmount } = renderShell('/settings/mcp', serversRpc([trading], [state]))
    const authorize = await screen.findByRole('button', { name: 'Authorize' })
    expect(authorize).toHaveAccessibleDescription(RISK)
    await user.click(screen.getByRole('button', { name: 'Edit my-broker' }))
    const dialog = within(await screen.findByRole('dialog', { name: 'Edit MCP server' }))
    expect(dialog.getByText(RISK)).toBeInTheDocument()
    expect(dialog.queryByRole('radio')).toBeNull()
    unmount()

    renderShell(
      '/settings/mcp',
      serversRpc([trading], [{ ...state, authenticated: true, connected: true, tools: ['a'] }]),
    )
    await screen.findByRole('button', { name: 'Disconnect' })
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()
    expect(screen.queryByText(RISK)).toBeNull()
  })

  it('clears an error of one choice when another is picked', async () => {
    const user = userEvent.setup()
    renderShell('/settings/mcp', serversRpc([]))
    const dialog = await openAdd(user)
    await user.click(dialog.getByRole('button', { name: 'Apply' }))
    expect(dialog.getAllByRole('alert')).not.toHaveLength(0)
    await user.click(dialog.getByRole('radio', { name: 'Robinhood agentic trading' }))
    expect(dialog.queryByRole('alert')).toBeNull()
  })
})

describe('Settings › MCP', () => {
  it('starts OAuth with the callback URL and hands the browser to the authorization server', async () => {
    const user = userEvent.setup()
    const assign = vi.spyOn(oauthRedirect, 'assign').mockImplementation(() => {})
    const rpc = mcpRpc()
    renderShell('/settings/mcp', rpc)
    await user.click(await screen.findByRole('button', { name: 'Authorize' }))
    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith('https://auth.example.com/authorize?x=1'),
    )
    const [params] = rpc.callsTo('mcp.oauth.start')
    expect(params?.name).toBe('remote')
    expect(String(params?.redirectUri)).toMatch(
      new RegExp(`^${window.location.origin}(/[\\w-]+)*/mcp/oauth/callback$`),
    )
  })

  it('shows the outcome the OAuth callback passes back', async () => {
    const { router } = renderShell('/settings', mcpRpc())
    await act(() => router.navigate('/settings/mcp', { state: { mcpOAuth: { ok: true } } }))
    expect(await screen.findByText(/Authorization complete/)).toBeInTheDocument()
  })

  it('shows the error the OAuth callback passes back', async () => {
    const { router } = renderShell('/settings', mcpRpc())
    await act(() =>
      router.navigate('/settings/mcp', {
        state: { mcpOAuth: { ok: false, message: 'access_denied' } },
      }),
    )
    expect(await screen.findByText('Authorization failed: access_denied')).toBeInTheDocument()
  })

  it('says why a server is down and when it is tried again, as plain text', async () => {
    const files = { ...remote, name: 'files', transport: 'stdio', url: null, oauth: false }
    const retry = {
      reason: 'exited',
      attempts: 2,
      lastError: 'refused <b>now</b> {time}',
      nextRetryAt: 1_763_300_000,
    }
    const rpc = mcpRpc()
      .handle('config.snapshot', {
        config: { mcp: { enabled: true, servers: [files, { ...files, name: 'idle' }] } },
        revision: 'r1',
      })
      .handle('mcp.status', {
        enabled: true,
        servers: [
          { name: 'files', connected: false, retry },
          { name: 'idle', connected: false, retry: null },
        ],
      })
    renderShell('/settings/mcp', rpc)
    const time = new Date(1_763_300_000_000).toLocaleTimeString()
    expect(
      await screen.findByText(
        `The server stopped. 2 failed attempts. Next attempt at ${time}. Last error: refused <b>now</b> {time}`,
      ),
    ).toBeInTheDocument()
    expect(screen.getByText('Reconnecting')).toBeInTheDocument()
    expect(screen.getByText('Disconnected')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Connect' })).toHaveLength(2)
  })

  it('stages a removal and saves it through the save bar', async () => {
    const user = userEvent.setup()
    const rpc = mcpRpc().handle('config.patch', {}).handle('mcp.oauth.clear', clearSignIn)
    renderShell('/settings/mcp', rpc)
    await user.click(await screen.findByRole('button', { name: 'Remove remote' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove' }),
    )
    expect(rpc.callsTo('config.patch')).toEqual([])
    await user.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('config.patch')).toEqual([
        { patches: { 'mcp.servers': [] }, expectedRevision: 'r1' },
      ]),
    )
    await waitFor(() =>
      expect(rpc.callsTo('mcp.oauth.clear')).toEqual([{ name: 'remote', url: remote.url }]),
    )
    expect(rpc.callsTo('mcp.disconnect')).toEqual([])
  })

  it.each([
    ['Name', 'renamed', 1],
    ['Server URL', 'https://mcp2.example.com/mcp', 1],
    ['Tool timeout (seconds)', '60', 0],
  ])('forgets the old sign-in after a save that changes %s to %s: %i', async (label, text, n) => {
    const user = userEvent.setup()
    const rpc = mcpRpc().handle('config.patch', {}).handle('mcp.oauth.clear', clearSignIn)
    rpc.handle('mcp.connect', { connected: true })
    renderShell('/settings/mcp', rpc)
    await user.click(await screen.findByRole('button', { name: 'Edit remote' }))
    const dialog = within(await screen.findByRole('dialog', { name: 'Edit MCP server' }))
    await user.clear(dialog.getByLabelText(label))
    await user.type(dialog.getByLabelText(label), text)
    await user.click(dialog.getByRole('button', { name: 'Apply' }))
    expect(rpc.callsTo('mcp.oauth.clear')).toEqual([])
    await user.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() => expect(rpc.callsTo('mcp.connect')).toHaveLength(1))
    expect(rpc.callsTo('mcp.oauth.clear')).toEqual(
      Array(n).fill({ name: 'remote', url: remote.url }),
    )
    expect(rpc.callsTo('mcp.disconnect')).toEqual([])
  })

  it('forgets no sign-in when the save fails', async () => {
    const user = userEvent.setup()
    const rpc = mcpRpc().handle('mcp.oauth.clear', clearSignIn)
    rpc.handle('config.patch', () => {
      throw new Error('disk full')
    })
    renderShell('/settings/mcp', rpc)
    await user.click(await screen.findByRole('button', { name: 'Remove remote' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove' }),
    )
    await user.click(await screen.findByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/disk full/)).toBeInTheDocument()
    expect(rpc.callsTo('mcp.oauth.clear')).toEqual([])
  })

  it('stages an added stdio server and saves the whole server list', async () => {
    const user = userEvent.setup()
    const rpc = mcpRpc().handle('config.patch', {})
    renderShell('/settings/mcp', rpc)
    await user.click(await screen.findByRole('button', { name: 'Add server' }))
    const dialog = await screen.findByRole('dialog', { name: 'Add MCP server' })
    await user.type(within(dialog).getByLabelText('Name'), 'files')
    await user.selectOptions(within(dialog).getByLabelText('Transport'), 'stdio')
    await user.type(within(dialog).getByLabelText('Command'), 'npx')
    await user.type(within(dialog).getByLabelText('Arguments'), '-y fs-server /tmp')
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }))
    await user.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('config.patch')).toEqual([
        {
          patches: {
            'mcp.servers': [
              remote,
              {
                name: 'files',
                transport: 'stdio',
                command: 'npx',
                args: ['-y', 'fs-server', '/tmp'],
                url: null,
                env: {},
                headers: {},
                oauth: false,
                tool_timeout_seconds: 30,
              },
            ],
          },
          expectedRevision: 'r1',
        },
      ]),
    )
  })

  it('keeps what the form does not show, and leaves the other servers as they were', async () => {
    const user = userEvent.setup()
    const files = {
      ...remote,
      name: 'files',
      enabled: false,
      transport: 'stdio',
      url: null,
      oauth: false,
      command: 'npx',
      args: ['fs-server', '/srv/my docs'],
      cwd: '~/work',
      env: { API_KEY: '[redacted]' },
      connect_timeout_seconds: 20,
      tool_filter: { include: ['read_*'], exclude: [] },
      defer_loading: true,
    }
    const other = { ...files, name: 'other', headers: { Authorization: '[redacted]' } }
    const rpc = mcpRpc()
      .handle('config.snapshot', {
        config: { mcp: { enabled: true, servers: [other, files] } },
        revision: 'r1',
      })
      .handle('config.patch', {})
    renderShell('/settings/mcp', rpc)
    await user.click(await screen.findByRole('button', { name: 'Edit files' }))
    const dialog = await screen.findByRole('dialog', { name: 'Edit MCP server' })
    const args = within(dialog).getByLabelText('Arguments')
    expect(args).toHaveValue('fs-server "/srv/my docs"')
    await user.type(args, ' "open')
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }))
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Close the open quote.')
    expect(args).toHaveAccessibleDescription(/Close the open quote/)
    await user.type(args, ' one"')
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }))
    await user.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('config.patch')).toEqual([
        {
          patches: {
            'mcp.servers': [other, { ...files, args: ['fs-server', '/srv/my docs', 'open one'] }],
          },
          expectedRevision: 'r1',
        },
      ]),
    )
  })

  it('stages an edit to an existing server and saves it in place', async () => {
    const user = userEvent.setup()
    const rpc = mcpRpc().handle('config.patch', {})
    renderShell('/settings/mcp', rpc)
    await user.click(await screen.findByRole('button', { name: 'Edit remote' }))
    const dialog = await screen.findByRole('dialog', { name: 'Edit MCP server' })
    const url = within(dialog).getByLabelText('Server URL')
    await user.clear(url)
    await user.type(url, 'https://mcp2.example.com/mcp')
    const timeout = within(dialog).getByLabelText('Tool timeout (seconds)')
    await user.clear(timeout)
    await user.type(timeout, '60')
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }))
    await user.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('config.patch')).toEqual([
        {
          patches: {
            'mcp.servers': [
              { ...remote, url: 'https://mcp2.example.com/mcp', tool_timeout_seconds: 60 },
            ],
          },
          expectedRevision: 'r1',
        },
      ]),
    )
  })
})

// ── Memory ──────────────────────────────────────────────────────────────────

function memoryRpc() {
  const curated = (target: string) => ({
    agentId: 'main',
    target,
    entries: target === 'memory' ? ['Prefers metric units'] : [],
    usage: '',
    charCount: 20,
    charLimit: 4000,
    loadFailed: false,
  })
  return shellRpc()
    .handle('memory.index', { chunkCount: 12, vecAvailable: true })
    .handle('memory.curated.get', (p: Record<string, unknown>) => curated(String(p.target)))
    .handle('memory.curated.add', { ok: true })
    .handle('memory.curated.remove', { ok: true })
    .handle('memory.knowledge_base.list', { documents: [] })
    .handle('memory.knowledge_base.ingest', { results: [{ chunksIndexed: 3 }] })
}

describe('Settings › Memory', () => {
  it('adds a curated entry', async () => {
    const user = userEvent.setup()
    const rpc = memoryRpc()
    renderShell('/settings/memory', rpc)
    const agent = await screen.findByRole('region', { name: 'Agent memory' })
    expect(await within(agent).findByText('Prefers metric units')).toBeInTheDocument()
    await user.click(within(agent).getByRole('button', { name: 'Add' }))
    await user.type(await screen.findByLabelText('Content'), 'Lives in Lisbon')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('memory.curated.add')).toEqual([
        { agentId: 'main', target: 'memory', content: 'Lives in Lisbon' },
      ]),
    )
  })

  it('removes a curated entry only after confirming', async () => {
    const user = userEvent.setup()
    const rpc = memoryRpc()
    renderShell('/settings/memory', rpc)
    const agent = await screen.findByRole('region', { name: 'Agent memory' })
    await user.click(await within(agent).findByRole('button', { name: 'Remove entry' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove' }),
    )
    await waitFor(() =>
      expect(rpc.callsTo('memory.curated.remove')).toEqual([
        { agentId: 'main', target: 'memory', oldText: 'Prefers metric units' },
      ]),
    )
  })

  it('saves embedding settings, writing a cleared optional value as null', async () => {
    const user = userEvent.setup()
    const rpc = memoryRpc()
      .handle('config.snapshot', {
        config: {
          memory: {
            embedding: {
              provider: 'openai',
              remote: {
                base_url: null,
                model: 'text-embedding-3-small',
                api_key: null,
                api_key_env: 'EMB_KEY',
                dimensions: null,
              },
              ollama: { base_url: null, model: null },
              local: { model: null },
            },
            retrieval_mode: 'hybrid',
            inject_limit: 6400,
            curated_memory_char_limit: 4000,
            curated_user_char_limit: 2000,
          },
        },
        revision: 'm1',
      })
      .handle('config.patch', { restartRequired: true })
    renderShell('/settings/memory', rpc)
    await user.click(await screen.findByRole('tab', { name: 'Embeddings' }))
    const model = await screen.findByRole('textbox', { name: 'Model' })
    await user.clear(model)
    await user.type(model, 'text-embedding-3-large')
    await user.clear(screen.getByRole('textbox', { name: 'API key environment variable' }))
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo('config.patch')).toEqual([
        {
          patches: {
            'memory.embedding.remote.model': 'text-embedding-3-large',
            'memory.embedding.remote.api_key_env': null,
          },
          expectedRevision: 'm1',
        },
      ]),
    )
  })

  it('ingests a URL into the knowledge base', async () => {
    const user = userEvent.setup()
    const rpc = memoryRpc()
    renderShell('/settings/memory', rpc)
    await user.click(await screen.findByRole('tab', { name: 'Knowledge base' }))
    await user.type(await screen.findByLabelText('Add a file or URL'), 'https://example.com/a.md')
    await user.click(screen.getByRole('button', { name: 'Ingest' }))
    await waitFor(() =>
      expect(rpc.callsTo('memory.knowledge_base.ingest')).toEqual([
        { agentId: 'main', path: 'https://example.com/a.md' },
      ]),
    )
  })
})
