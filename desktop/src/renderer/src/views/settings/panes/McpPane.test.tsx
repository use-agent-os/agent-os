import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { useConnection } from '@/stores/connection'
import { useGateway } from '~/stores/gateway'
import { useSignIns } from '../mcp/sign-in'
import { useDraftStore } from '../memory/drafts'
import { McpPane } from './McpPane'

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() },
}))
const rpcCall = vi.fn()
vi.mock('@/app/providers', () => ({
  useRpc: () => ({ call: rpcCall, waitForConnection: async () => {} }),
}))
const openExternal = vi.fn()
vi.mock('~/lib/desktop-api', () => ({
  desktopApi: () => ({ app: { openExternal } }),
  isDesktop: () => true,
}))

const bootstrap = vi.fn()
vi.mock('@/lib/bootstrap', () => ({
  fetchBootstrap: (...at: unknown[]) => bootstrap(...at),
}))

const FILES = {
  name: 'files',
  enabled: true,
  transport: 'stdio',
  command: 'npx',
  args: ['-y', 'server', '/a folder'],
  env: { API_TOKEN: '[redacted]' },
  url: null,
  headers: {},
  oauth: false,
  tool_filter: { include: ['read_*'], exclude: ['read_secret'] },
  tool_timeout_seconds: 30,
}
const DOCS = {
  ...FILES,
  name: 'docs',
  transport: 'streamable_http',
  command: null,
  args: [],
  url: 'https://docs.example.com/mcp?key=hidden',
  oauth: true,
}
const FEED = {
  ...FILES,
  name: 'feed',
  enabled: false,
  transport: 'sse',
  url: 'https://feed.example.com/sse',
}

type Entry = Record<string, unknown> & { name: string; enabled: boolean }
let gateway: {
  revision: string
  enabled: boolean
  servers: Entry[]
  up: Set<string>
  signedIn: Set<string>
  /** What `mcp.status` says of a server's last sign-in; an older gateway says nothing. */
  signInError: Record<string, string>
  /** Sign-ins the gateway waits for: state -> server. */
  pending: Map<string, string>
  retry: Record<string, object>
  controlUi: { base_path?: unknown } | undefined
  flags: Record<string, unknown>
}
let started = 0
/** Methods that fail, with what they fail with. */
let failing: Record<string, unknown>

/** A gateway that keeps its settings and connections apart, as the real one does. */
async function fake(method: string, params?: Record<string, unknown>): Promise<unknown> {
  if (failing[method]) throw failing[method]
  const name = String(params?.name)
  switch (method) {
    case 'config.snapshot':
      return {
        revision: gateway.revision,
        config: {
          mcp: { enabled: gateway.enabled, servers: gateway.servers },
          control_ui: gateway.controlUi,
        },
        ...gateway.flags,
      }
    case 'config.patch': {
      if (params?.expectedRevision !== gateway.revision) throw new Error('stale revision')
      const patches = params.patches as Record<string, unknown>
      if ('mcp.enabled' in patches) gateway.enabled = Boolean(patches['mcp.enabled'])
      if ('mcp.servers' in patches) gateway.servers = patches['mcp.servers'] as Entry[]
      gateway.revision += '+'
      return { restartRequired: true }
    }
    case 'mcp.status':
      return {
        enabled: gateway.enabled,
        servers: gateway.servers.map((s) => ({
          name: s.name,
          connected: gateway.up.has(s.name),
          authenticated: gateway.signedIn.has(s.name),
          tools: gateway.up.has(s.name) ? ['mcp_read', `mcp_${s.name}_list`] : [],
          toolMap: gateway.up.has(s.name)
            ? { mcp_read: 'read', [`mcp_${s.name}_list`]: 'list' }
            : {},
          retry: gateway.retry[s.name] ?? null,
          signInError: gateway.signInError[s.name],
        })),
      }
    case 'mcp.connect':
      gateway.up.add(name)
      return { connected: true }
    case 'mcp.oauth.start': {
      const state = `secret-state-${++started}`
      delete gateway.signInError[name]
      gateway.pending.set(state, name)
      return {
        connected: false,
        authorizationRequired: true,
        authorizationUrl: `https://login.example.com/authorize?state=${state}`,
        state,
      }
    }
    case 'mcp.oauth.complete':
      if (!gateway.pending.delete(String(params?.state))) throw new Error('no longer pending')
      return { connected: false, authorizationRequired: true, tools: [] }
    case 'mcp.oauth.clear':
      if (!params?.url && !gateway.servers.some((s) => s.name === name)) {
        throw new Error(`MCP server not found: ${name}`)
      }
      gateway.signedIn.delete(name)
      gateway.up.delete(name)
      return { cleared: true }
    case 'mcp.disconnect':
      return { disconnected: gateway.up.delete(name) }
    default:
      throw new Error(`unexpected ${method}`)
  }
}

function calls(method: string): unknown[] {
  return rpcCall.mock.calls.filter(([m]) => m === method).map(([, params]) => params)
}
/** What changes something: everything but the two reads. */
function writes(): unknown[] {
  return rpcCall.mock.calls.filter(([m]) => m !== 'config.snapshot' && m !== 'mcp.status')
}
function renderPane() {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <div role="dialog" tabIndex={-1}>
        <McpPane />
      </div>
    </QueryClientProvider>,
  )
}
async function row(name: string) {
  await screen.findByText(name)
  const found = document.querySelector<HTMLElement>(`[data-server="${name}"]`)
  if (!found) throw new Error(`no row for ${name}`)
  return within(found)
}
const click = (el: HTMLElement) => fireEvent.click(el)
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } })
const save = () => click(screen.getByRole('button', { name: 'Save' }))
function connectTo(url: string) {
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running', url } })
}

beforeEach(() => {
  gateway = {
    revision: 'r1',
    enabled: true,
    servers: [FILES, DOCS, FEED],
    up: new Set(['files']),
    signedIn: new Set(),
    signInError: {},
    pending: new Map(),
    retry: {},
    controlUi: undefined,
    flags: {},
  }
  failing = {}
  rpcCall.mockReset()
  rpcCall.mockImplementation(fake)
  openExternal.mockReset()
  started = 0
  bootstrap.mockReset()
  bootstrap.mockResolvedValue({ base_path: '/control', auth_mode: 'none' })
  useSignIns.setState({ waits: {} })
  useDraftStore.setState({ drafts: {} })
  useConnection.setState({ state: 'connected' })
  connectTo('http://127.0.0.1:18791')
})

describe('McpPane', () => {
  it('asks for the gateway while there is none, and reads nothing', () => {
    useConnection.setState({ state: 'disconnected' })
    renderPane()
    expect(screen.getByText('Start the gateway to configure this.')).toBeInTheDocument()
    expect(rpcCall).not.toHaveBeenCalled()
  })

  it('offers to add a server when there is none', async () => {
    gateway.servers = []
    renderPane()
    expect(await screen.findByText('No MCP servers yet')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Add server' })).toHaveLength(2)
    click(screen.getByRole('button', { name: 'Open web console' }))
    expect(openExternal).toHaveBeenCalledWith('http://127.0.0.1:18791')
  })

  it('shows each server with its transport, state and tools', async () => {
    renderPane()
    const files = await row('files')
    expect(await files.findByText('Connected')).toBeInTheDocument()
    expect(files.getByText('Local process')).toBeInTheDocument()
    expect(files.getByText('3 arguments')).toBeInTheDocument()
    expect(files.getByText('2 tools')).toBeInTheDocument()
    const tools = files.getByRole('list', { name: 'Registered tools of files', hidden: true })
    expect(tools).toHaveTextContent('mcp_files_liston the server: list')
    expect(tools).toHaveTextContent('mcp_readon the server: read')

    const docs = await row('docs')
    expect(docs.getByText('Streamable HTTP')).toBeInTheDocument()
    expect(docs.getByText('Sign-in needed')).toBeInTheDocument()
    expect(docs.queryByRole('button', { name: /^Connect/ })).toBeNull()
    expect(docs.getByRole('button', { name: 'Sign in to docs in your browser' })).toBeEnabled()
    expect(document.body).not.toHaveTextContent('hidden')

    const feed = await row('feed')
    expect(feed.getByText('SSE')).toBeInTheDocument()
    expect(feed.getByText('Disabled')).toBeInTheDocument()
    expect(feed.getByText('Not connected until you enable it and save.')).toBeInTheDocument()
    expect(feed.queryByRole('button', { name: /^Connect/ })).toBeNull()
    expect(writes()).toEqual([])
  })

  it('says why and when a server is tried again', async () => {
    gateway.up.clear()
    gateway.retry.files = {
      reason: 'exited',
      attempts: 2,
      lastError: 'timed out',
      nextRetryAt: 1_763_300_000,
    }
    renderPane()
    const files = await row('files')
    expect(await files.findByText('Reconnecting')).toBeInTheDocument()
    const time = new Date(1_763_300_000_000).toLocaleTimeString()
    expect(
      files.getByText(
        `The server stopped. 2 failed attempts. Next attempt at ${time}. Last error: timed out`,
      ),
    ).toBeInTheDocument()
  })

  it('disconnects for now and connects again without touching the settings', async () => {
    renderPane()
    const files = await row('files')
    click(await files.findByRole('button', { name: 'Disconnect files' }))
    expect(await files.findByText('Disconnected for now')).toBeInTheDocument()
    expect(files.getByRole('switch', { name: 'Enable files' })).toBeChecked()
    await waitFor(() => expect(files.getByRole('button', { name: 'Connect files' })).toBeEnabled())
    click(files.getByRole('button', { name: 'Connect files' }))
    expect(await files.findByText('Connected')).toBeInTheDocument()
    expect(calls('config.patch')).toEqual([])
  })

  it('stages the switches, and Revert drops them without a call', async () => {
    renderPane()
    const files = await row('files')
    await files.findByText('Connected')
    click(files.getByRole('switch', { name: 'Enable files' }))
    click(screen.getByRole('switch', { name: /Use MCP servers/ }))
    expect(files.getByText('Will be disabled and disconnected when you save.')).toBeInTheDocument()
    // Acting on a server with a change pending would act on the old settings.
    expect(files.getByRole('button', { name: 'Disconnect files' })).toBeDisabled()
    click(screen.getByRole('button', { name: 'Revert' }))
    expect(files.getByRole('switch', { name: 'Enable files' })).toBeChecked()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(writes()).toEqual([])
  })

  it('saves whole entries on the revision that was read, then applies the difference', async () => {
    renderPane()
    const files = await row('files')
    await files.findByText('Connected')
    click(files.getByRole('switch', { name: 'Enable files' }))
    click((await row('feed')).getByRole('switch', { name: 'Enable feed' }))
    save()
    expect(await files.findByText('Disabled')).toBeInTheDocument()
    expect(await (await row('feed')).findByText('Connected')).toBeInTheDocument()
    expect(calls('config.patch')).toEqual([
      {
        patches: {
          'mcp.servers': [{ ...FILES, enabled: false }, DOCS, { ...FEED, enabled: true }],
        },
        expectedRevision: 'r1',
      },
    ])
    expect(calls('mcp.disconnect')).toEqual([{ name: 'files' }])
    expect(calls('mcp.connect')).toEqual([{ name: 'feed' }])
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
  })

  it('switches the whole client off, which lets every server go', async () => {
    renderPane()
    const files = await row('files')
    await files.findByText('Connected')
    click(screen.getByRole('switch', { name: /Use MCP servers/ }))
    save()
    expect(await files.findByText('Paused')).toBeInTheDocument()
    expect(calls('config.patch')).toEqual([
      { patches: { 'mcp.enabled': false }, expectedRevision: 'r1' },
    ])
    expect(calls('mcp.disconnect')).toEqual([{ name: 'files' }, { name: 'docs' }])
  })

  it('keeps a saved server’s failure to connect in its row', async () => {
    failing['mcp.connect'] = new Error('command not found')
    renderPane()
    const feed = await row('feed')
    click(feed.getByRole('switch', { name: 'Enable feed' }))
    save()
    expect(await feed.findByRole('alert')).toHaveTextContent('command not found')
    expect(feed.getByRole('switch', { name: 'Enable feed' })).toBeChecked()
    expect(await feed.findByText('Disconnected for now')).toBeInTheDocument()
  })

  it('removes a server only after the question and the save', async () => {
    gateway.signedIn.add('docs')
    renderPane()
    const docs = await row('docs')
    await docs.findByText('Signed in')
    const remove = () => click(docs.getByRole('button', { name: 'Remove docs' }))
    remove()
    let ask = within(screen.getByRole('alertdialog', { name: 'Remove docs?' }))
    expect(ask.getByText(/saved sign-in is deleted from the gateway too/)).toBeInTheDocument()
    click(ask.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()

    remove()
    ask = within(screen.getByRole('alertdialog', { name: 'Remove docs?' }))
    click(ask.getByRole('button', { name: 'Remove' }))
    expect(docs.getByText('Will be removed when you save.')).toBeInTheDocument()
    click(docs.getByRole('button', { name: 'Keep docs' }))
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(writes()).toEqual([])

    remove()
    click(
      within(screen.getByRole('alertdialog', { name: 'Remove docs?' })).getByRole('button', {
        name: 'Remove',
      }),
    )
    save()
    await waitFor(() => expect(screen.queryByText('docs')).toBeNull())
    expect(calls('config.patch')).toEqual([
      { patches: { 'mcp.servers': [FILES, FEED] }, expectedRevision: 'r1' },
    ])
    await waitFor(() => expect(calls('mcp.oauth.clear')).toEqual([{ name: 'docs', url: DOCS.url }]))
    expect(gateway.signedIn.size).toBe(0)
    expect(calls('mcp.disconnect')).toEqual([])
  })

  it('still disconnects a removed server on a gateway that cannot delete its sign-in', async () => {
    failing['mcp.oauth.clear'] = new Error('MCP server not found: docs')
    renderPane()
    click((await row('docs')).getByRole('button', { name: 'Remove docs' }))
    click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Remove' }))
    save()
    await waitFor(() => expect(calls('mcp.disconnect')).toEqual([{ name: 'docs' }]))
  })

  it('adds a local program, and says first that it runs on the gateway', async () => {
    renderPane()
    await row('files')
    click(screen.getByRole('button', { name: 'Add server' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Add MCP server' }))
    expect(sheet.queryByText(/runs this command as a program/)).toBeNull()
    // Headers typed before the switch to a local program do not stand in the way.
    type(sheet.getByLabelText('Headers (JSON)'), '{')
    type(sheet.getByLabelText('Transport'), 'stdio')
    expect(
      sheet.getByText(/runs this command as a program on its own computer/),
    ).toBeInTheDocument()

    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(sheet.getByText('Enter a server name.')).toBeInTheDocument()
    expect(sheet.getByText('Enter a command.')).toBeInTheDocument()
    await waitFor(() => expect(sheet.getByLabelText('Name')).toHaveFocus())
    type(sheet.getByLabelText('Name'), 'notes')
    type(sheet.getByLabelText('Command'), 'npx')
    type(sheet.getByLabelText('Arguments'), '-y "/my notes"')
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(
      screen.getByText(
        'Will be added when you save. That runs its command on the gateway’s computer.',
      ),
    ).toBeInTheDocument()
    expect(writes()).toEqual([])

    save()
    await waitFor(() => expect(calls('mcp.connect')).toEqual([{ name: 'notes' }]))
    expect(await (await row('notes')).findByText('Connected')).toBeInTheDocument()
    expect(calls('config.patch')).toEqual([
      {
        patches: {
          'mcp.servers': [
            FILES,
            DOCS,
            FEED,
            {
              name: 'notes',
              transport: 'stdio',
              command: 'npx',
              args: ['-y', '/my notes'],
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
    ])
  })

  it('adds a remote server of either kind, and can change or drop it before the save', async () => {
    renderPane()
    await row('files')
    for (const [name, transport] of [
      ['live', 'sse'],
      ['web', 'streamable_http'],
    ] as const) {
      click(screen.getByRole('button', { name: 'Add server' }))
      const sheet = within(screen.getByRole('dialog', { name: 'Add MCP server' }))
      type(sheet.getByLabelText('Transport'), transport)
      type(sheet.getByLabelText('Name'), name)
      type(sheet.getByLabelText('Server URL'), `https://${name}.example.com`)
      expect(sheet.queryByRole('switch', { name: 'Use OAuth' }) !== null).toBe(name === 'web')
      click(sheet.getByRole('button', { name: 'Apply' }))
    }
    click(screen.getByRole('button', { name: 'Edit web' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Edit web' }))
    click(sheet.getByRole('switch', { name: 'Use OAuth' }))
    click(sheet.getByRole('button', { name: 'Apply' }))
    click(screen.getByRole('button', { name: 'Remove live' }))
    expect(screen.queryByText('live')).toBeNull()
    save()
    await waitFor(() => expect(calls('config.patch')).toHaveLength(1))
    const [{ patches }] = calls('config.patch') as [{ patches: Record<string, Entry[]> }]
    expect(patches['mcp.servers']!.slice(3)).toEqual([
      expect.objectContaining({
        name: 'web',
        transport: 'streamable_http',
        url: 'https://web.example.com',
        oauth: true,
      }),
    ])
  })

  it('edits a server, keeps what the form does not show, and opens its connection again', async () => {
    gateway.servers = [{ ...FILES, cwd: '/srv', from_later: 1 }, DOCS, FEED]
    renderPane()
    const files = await row('files')
    await files.findByText('Connected')
    const open = () => {
      click(files.getByRole('button', { name: 'Edit files' }))
      return within(screen.getByRole('dialog', { name: 'Edit files' }))
    }
    let sheet = open()
    expect(sheet.getByLabelText('Arguments')).toHaveValue('-y server "/a folder"')
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()

    sheet = open()
    type(sheet.getByLabelText('Tool timeout (seconds)'), '60')
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(files.getByText(/Its new settings apply when you save/)).toBeInTheDocument()
    expect(files.getByRole('button', { name: 'Disconnect files' })).toBeDisabled()
    expect(writes()).toEqual([])
    save()
    await waitFor(() => expect(calls('mcp.connect')).toEqual([{ name: 'files' }]))
    expect(calls('config.patch')).toEqual([
      {
        patches: {
          'mcp.servers': [
            { ...FILES, cwd: '/srv', from_later: 1, tool_timeout_seconds: 60 },
            DOCS,
            FEED,
          ],
        },
        expectedRevision: 'r1',
      },
    ])
    const order = rpcCall.mock.calls.map(([m]) => m as string)
    expect(order.indexOf('mcp.disconnect')).toBeLessThan(order.indexOf('mcp.connect'))
  })

  it('keeps headers as dots until asked, and a masked one as it is', async () => {
    gateway.servers = [{ ...DOCS, headers: { Authorization: '[redacted]' } }]
    renderPane()
    click((await row('docs')).getByRole('button', { name: 'Edit docs' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Edit docs' }))
    const headers = sheet.getByLabelText('Headers (JSON)')
    expect(headers).toHaveAttribute('data-hidden', 'true')
    click(sheet.getByRole('button', { name: 'Show headers' }))
    expect(headers).not.toHaveAttribute('data-hidden')
    type(sheet.getByLabelText('Server URL'), 'https://docs.example.com/v2')
    click(sheet.getByRole('button', { name: 'Apply' }))
    save()
    await waitFor(() => expect(calls('config.patch')).toHaveLength(1))
    expect(calls('config.patch')[0]).toMatchObject({
      patches: {
        'mcp.servers': [
          { url: 'https://docs.example.com/v2', headers: { Authorization: '[redacted]' } },
        ],
      },
    })
  })

  it('edits the environment, folder, timeouts and tool filter, and writes only those', async () => {
    gateway.servers = [{ ...FILES, cwd: '/srv', connect_timeout_seconds: null }, DOCS]
    renderPane()
    const files = await row('files')
    await files.findByText('Connected')
    const open = () => {
      click(files.getByRole('button', { name: 'Edit files' }))
      return within(screen.getByRole('dialog', { name: 'Edit files' }))
    }
    let sheet = open()
    const env = sheet.getByLabelText('Environment (JSON)')
    expect(env).toHaveAttribute('data-hidden', 'true')
    click(sheet.getByRole('button', { name: 'Show environment' }))
    expect(env).not.toHaveAttribute('data-hidden')
    // The names a filter works on are the server's, not the registered ones.
    const names = sheet.getByRole('list', { name: /by the server’s names/, hidden: true })
    expect(within(names).getAllByRole('listitem', { hidden: true })).toHaveLength(2)
    expect(names).toHaveTextContent('listread')
    expect(sheet.getByText(/Empty allows every tool/)).toBeInTheDocument()
    expect(sheet.getByText(/blocked even if it is allowed too/)).toBeInTheDocument()

    type(env, '{"API_TOKEN": "[redacted]", "OTHER_TOKEN": "[redacted]"}')
    type(sheet.getByLabelText('Connect timeout (seconds)'), '601')
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(sheet.getByText(/Enter the value of OTHER_TOKEN/)).toBeInTheDocument()
    expect(sheet.getByText(/Enter up to 600 seconds/)).toBeInTheDocument()

    type(env, '{"API_TOKEN": "[redacted]", "MODE": "ro"}')
    type(sheet.getByLabelText('Connect timeout (seconds)'), '20')
    type(sheet.getByLabelText('Working directory'), '')
    type(sheet.getByLabelText('Deferred loading'), 'false')
    type(sheet.getByLabelText('Allowed tools'), 'read_*\n\n list ')
    click(sheet.getByRole('button', { name: 'Apply' }))
    // A second edit of the other list adds to the first.
    sheet = open()
    expect(sheet.getByLabelText('Allowed tools')).toHaveValue('read_*\nlist')
    type(sheet.getByLabelText('Blocked tools'), '')
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(writes()).toEqual([])

    save()
    await waitFor(() => expect(calls('mcp.connect')).toEqual([{ name: 'files' }]))
    expect(calls('config.patch')).toEqual([
      {
        patches: {
          'mcp.servers': [
            {
              ...FILES,
              cwd: null,
              env: { API_TOKEN: '[redacted]', MODE: 'ro' },
              connect_timeout_seconds: 20,
              defer_loading: false,
              tool_filter: { include: ['read_*', 'list'], exclude: [] },
            },
            DOCS,
          ],
        },
        expectedRevision: 'r1',
      },
    ])
  })

  it('shows the folder and environment for a local program only', async () => {
    renderPane()
    click((await row('docs')).getByRole('button', { name: 'Edit docs' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Edit docs' }))
    expect(sheet.queryByLabelText('Environment (JSON)')).toBeNull()
    expect(sheet.queryByLabelText('Working directory')).toBeNull()
    expect(sheet.getByLabelText('Allowed tools')).toHaveValue('read_*')
    // What a remote entry carries there is not shown as the new program's.
    type(sheet.getByLabelText('Transport'), 'stdio')
    expect(sheet.getByLabelText('Environment (JSON)')).toHaveValue('{}')
  })

  it('does not rename one server and remove another in one save', async () => {
    renderPane()
    const files = await row('files')
    const rename = (name: string) => {
      click(files.getByRole('button', { name: /^Edit / }))
      const sheet = within(screen.getByRole('dialog', { name: /^Edit / }))
      type(sheet.getByLabelText('Name'), name)
      click(sheet.getByRole('button', { name: 'Apply' }))
      return sheet
    }
    // A name a saved server has is not free, not even one that is given up.
    expect(rename('docs').getByText('This server name already exists.')).toBeInTheDocument()
    const sheet = within(screen.getByRole('dialog', { name: 'Edit files' }))
    type(sheet.getByLabelText('Name'), 'disk')
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(files.getByText('disk')).toBeInTheDocument()
    expect((await row('docs')).getByRole('button', { name: 'Remove docs' })).toBeDisabled()
    expect(screen.getByText(/Save the new name before you remove another server/)).toBeVisible()

    click(screen.getByRole('button', { name: 'Revert' }))
    click((await row('docs')).getByRole('button', { name: 'Remove docs' }))
    click(
      within(screen.getByRole('alertdialog', { name: 'Remove docs?' })).getByRole('button', {
        name: 'Remove',
      }),
    )
    expect(rename('disk').getByText(/Save the removal first/)).toBeInTheDocument()
    expect(writes()).toEqual([])
  })

  it('starts from a preset, and edits the server that already has its address', async () => {
    renderPane()
    await row('files')
    const start = () => {
      click(screen.getByRole('button', { name: 'Add server' }))
      const sheet = within(screen.getByRole('dialog', { name: 'Add MCP server' }))
      click(sheet.getByRole('radio', { name: /Robinhood agentic trading/ }))
      return sheet
    }
    let sheet = start()
    expect(sheet.getByText(/act on a real brokerage account/)).toBeInTheDocument()
    click(sheet.getByRole('button', { name: 'Setup guide' }))
    expect(openExternal).toHaveBeenCalledWith(expect.stringContaining('robinhood.com'))
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(screen.getByText('robinhood-trading')).toBeInTheDocument()

    sheet = start()
    expect(sheet.getByText(/Already set up as robinhood-trading/)).toBeInTheDocument()
    type(sheet.getByLabelText('Name'), 'broker')
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(screen.queryByText('robinhood-trading')).toBeNull()
    expect(screen.getByText('broker')).toBeInTheDocument()
    expect(writes()).toEqual([])
  })

  it('asks before it drops what was typed in the form', async () => {
    renderPane()
    await row('files')
    const sheet = () => screen.queryByRole('dialog', { name: 'Add MCP server' })
    const cancel = () => click(within(sheet()!).getByRole('button', { name: 'Cancel' }))
    click(screen.getByRole('button', { name: 'Add server' }))
    cancel()
    expect(sheet()).toBeNull()
    click(screen.getByRole('button', { name: 'Add server' }))
    type(within(sheet()!).getByLabelText('Name'), 'x')
    cancel()
    click(screen.getByRole('button', { name: 'Keep editing' }))
    expect(within(sheet()!).getByLabelText('Name')).toHaveValue('x')
    cancel()
    click(screen.getByRole('button', { name: 'Discard' }))
    expect(sheet()).toBeNull()
    expect(writes()).toEqual([])
  })

  it('takes the revision the form was opened on', async () => {
    renderPane()
    const files = await row('files')
    click(files.getByRole('button', { name: 'Edit files' }))
    const sheet = within(screen.getByRole('dialog', { name: 'Edit files' }))
    type(sheet.getByLabelText('Command'), 'bunx')
    gateway.revision = 'r2'
    act(() => void window.dispatchEvent(new Event('focus')))
    await waitFor(() => expect(calls('config.snapshot').length).toBeGreaterThan(1))
    await act(async () => {})
    click(sheet.getByRole('button', { name: 'Apply' }))
    expect(await screen.findByText(/changed after you started editing/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
  })

  it('does not write over a newer configuration, and can put the change on top of it', async () => {
    renderPane()
    const feed = await row('feed')
    click(feed.getByRole('switch', { name: 'Enable feed' }))
    // Another client saves meanwhile.
    gateway.revision = 'r2'
    gateway.servers = [{ ...FILES, args: ['newer'] }, FEED]
    save()
    expect(await screen.findByText(/changed after you started editing/)).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Could not save: stale revision')
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    expect(calls('mcp.connect')).toEqual([])

    click(screen.getByRole('button', { name: 'Keep my changes' }))
    save()
    await waitFor(() => expect(calls('config.patch')).toHaveLength(2))
    expect(calls('config.patch')[1]).toEqual({
      patches: {
        'mcp.servers': [
          { ...FILES, args: ['newer'] },
          { ...FEED, enabled: true },
        ],
      },
      expectedRevision: 'r2',
    })
  })

  it('is read-only while the gateway takes no writes, and says when a restart is due', async () => {
    gateway.flags = { writeBlocked: true }
    const first = renderPane()
    expect((await row('files')).getByRole('switch', { name: 'Enable files' })).toBeDisabled()
    expect(screen.getByText(/config.toml changed outside AgentOS/)).toBeInTheDocument()
    first.unmount()
    gateway.flags = { pendingRestart: true }
    renderPane()
    expect(await screen.findByText(/running an older configuration/)).toBeInTheDocument()
  })

  it('shows the settings when the state of the servers cannot be read', async () => {
    failing['mcp.status'] = Object.assign(new Error('no'), { code: 'METHOD_NOT_FOUND' })
    renderPane()
    expect(await screen.findByText(/does not report the state/)).toBeInTheDocument()
    const files = await row('files')
    expect(files.getByText('State unknown')).toBeInTheDocument()
    expect(files.queryByRole('button', { name: /onnect files/ })).toBeNull()
    expect(files.getByRole('switch', { name: 'Enable files' })).toBeEnabled()
  })

  it('does not let two servers of one name be changed', async () => {
    gateway.servers = [FILES, { ...FEED, name: 'files' }]
    renderPane()
    expect(await screen.findByText(/Two servers have the same name/)).toBeInTheDocument()
    for (const toggle of screen.getAllByRole('switch', { name: 'Enable files' })) {
      expect(toggle).toBeDisabled()
    }
  })

  it('reads again on Refresh and when the window comes back to the front', async () => {
    renderPane()
    await (await row('files')).findByText('Connected')
    gateway.up.clear()
    click(screen.getByRole('button', { name: 'Refresh' }))
    expect(await (await row('files')).findByText('Disconnected for now')).toBeInTheDocument()
    gateway.signedIn.add('docs')
    act(() => void window.dispatchEvent(new Event('focus')))
    expect(await (await row('docs')).findByText('Signed in')).toBeInTheDocument()
  })

  it('takes neither an edit nor a question to another gateway', async () => {
    renderPane()
    const files = await row('files')
    click(files.getByRole('switch', { name: 'Enable files' }))
    click((await row('feed')).getByRole('button', { name: 'Remove feed' }))
    gateway.servers = [FILES]
    gateway.revision = 'other'
    act(() => connectTo('http://127.0.0.1:18999'))
    await waitFor(() => expect(screen.queryByText('feed')).toBeNull())
    expect((await row('files')).getByRole('switch', { name: 'Enable files' })).toBeChecked()
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(writes()).toEqual([])
  })

  it('connects nothing on a gateway that was switched to while saving', async () => {
    let finish = () => {}
    rpcCall.mockImplementation(async (method: string, params?: Record<string, unknown>) => {
      if (method === 'config.patch') await new Promise<void>((done) => (finish = done))
      return fake(method, params)
    })
    renderPane()
    click((await row('feed')).getByRole('switch', { name: 'Enable feed' }))
    save()
    await waitFor(() => expect(calls('config.patch')).toHaveLength(1))
    act(() => connectTo('http://127.0.0.1:18999'))
    await act(async () => finish())
    await row('files')
    expect(calls('mcp.connect')).toEqual([])
    expect(useDraftStore.getState().drafts).toEqual({})
  })
})

/** What the browser does: the console on the gateway completes the sign-in. */
function browserFinishes(state: string) {
  const name = gateway.pending.get(state)
  if (!name) throw new Error('no longer pending')
  gateway.pending.delete(state)
  gateway.signedIn.add(name)
  gateway.up.add(name)
}

describe('signing in', () => {
  const start = async (name = 'docs') => {
    const server = await row(name)
    click(await server.findByRole('button', { name: `Sign in to ${name} in your browser` }))
    await server.findByRole('button', { name: `Cancel the sign-in to ${name}` })
    return server
  }
  const focusWindow = () => act(() => void window.dispatchEvent(new Event('focus')))

  it('opens the provider’s page, returns to the gateway’s console and reads the state again', async () => {
    bootstrap.mockResolvedValue({ base_path: '/console', auth_mode: 'none' })
    renderPane()
    const docs = await start()
    expect(calls('mcp.oauth.start')).toEqual([
      { name: 'docs', redirectUri: 'http://127.0.0.1:18791/console/mcp/oauth/callback' },
    ])
    expect(openExternal.mock.calls).toEqual([
      ['https://login.example.com/authorize?state=secret-state-1'],
    ])
    expect(docs.getByText(/Finish the sign-in in your browser/)).toBeInTheDocument()
    expect(docs.queryByText(/gateway’s token/)).toBeNull()
    // What it was started for does not change under it.
    for (const name of ['Edit docs', 'Remove docs']) {
      expect(docs.getByRole('button', { name })).toBeDisabled()
    }
    expect(docs.getByRole('switch', { name: 'Enable docs' })).toBeDisabled()
    expect(document.body).not.toHaveTextContent('secret-state')

    browserFinishes('secret-state-1')
    focusWindow()
    expect(await docs.findByText('Connected')).toBeInTheDocument()
    expect(docs.getByText('Signed in')).toBeInTheDocument()
    expect(toast.success).toHaveBeenCalledWith('Signed in to docs')
    expect(docs.getByRole('button', { name: 'Edit docs' })).toBeEnabled()
    // The app never completes one itself.
    expect(calls('mcp.oauth.complete')).toEqual([])
  })

  it('says when the browser may ask for the gateway’s token', async () => {
    bootstrap.mockResolvedValue({ base_path: '/control', auth_mode: 'token' })
    renderPane()
    expect((await start()).getByText(/asks for the gateway’s token/)).toBeInTheDocument()
  })

  it('reads the state while it waits, and stops when the time is up', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      renderPane()
      const docs = await start()
      const before = calls('mcp.status').length
      await act(() => vi.advanceTimersByTimeAsync(30_000))
      expect(calls('mcp.status').length).toBeGreaterThan(before + 5)
      await act(() => vi.advanceTimersByTimeAsync(600_000))
      expect(docs.getByRole('alert')).toHaveTextContent(/not finished in time/)
      expect(docs.getByRole('button', { name: 'Sign in to docs in your browser' })).toBeEnabled()
      const after = calls('mcp.status').length
      await act(() => vi.advanceTimersByTimeAsync(60_000))
      expect(calls('mcp.status')).toHaveLength(after)
    } finally {
      vi.useRealTimers()
    }
  })

  it('ends the sign-in on the gateway when it is cancelled, and can start another', async () => {
    renderPane()
    let docs = await start()
    click(docs.getByRole('button', { name: 'Cancel the sign-in to docs' }))
    await docs.findByRole('button', { name: 'Sign in to docs in your browser' })
    expect(calls('mcp.oauth.complete')).toEqual([{ state: 'secret-state-1', error: 'cancelled' }])
    await waitFor(() =>
      expect(docs.getByRole('button', { name: 'Sign in to docs in your browser' })).toBeEnabled(),
    )
    docs = await start()
    expect(() => browserFinishes('secret-state-1')).toThrow()
    expect([...gateway.pending]).toEqual([['secret-state-2', 'docs']])
  })

  it.each([
    ['refused', /was refused in the browser/],
    ['expired', /not finished in time/],
    ['failed', /could not finish the sign-in/],
    ['a newer reason', /could not finish the sign-in/],
  ])('ends the wait at once when the gateway says %s', async (reason, message) => {
    gateway.servers = [DOCS, { ...DOCS, name: 'wiki', url: 'https://wiki.example.com/mcp' }]
    renderPane()
    const docs = await start('docs')
    const wiki = await start('wiki')
    gateway.pending.delete('secret-state-1')
    gateway.signInError.docs = reason
    focusWindow()
    expect(await docs.findByRole('alert')).toHaveTextContent(message)
    expect(docs.getByRole('button', { name: 'Edit docs' })).toBeEnabled()
    // The other one still waits, and there is nothing left to call off.
    expect(wiki.getByRole('button', { name: 'Cancel the sign-in to wiki' })).toBeInTheDocument()
    expect(calls('mcp.oauth.complete')).toEqual([])

    await start('docs')
    expect(docs.queryByRole('alert')).toBeNull()
  })

  it('does not end a new sign-in on an answer that was asked for before it', async () => {
    gateway.signInError.docs = 'refused'
    renderPane()
    const docs = await row('docs')
    const held: (() => void)[] = []
    rpcCall.mockImplementation(async (method: string, params?: Record<string, unknown>) => {
      const res = await fake(method, params)
      if (method === 'mcp.status') await new Promise<void>((done) => held.push(done))
      return res
    })
    const button = await docs.findByRole('button', { name: 'Sign in to docs in your browser' })
    focusWindow()
    await waitFor(() => expect(held).toHaveLength(1))
    click(button)
    await waitFor(() => expect(openExternal).toHaveBeenCalled())
    await act(async () => held[0]?.())
    expect(Object.keys(useSignIns.getState().waits['http://127.0.0.1:18791'] ?? {})).toEqual([
      'docs',
    ])
  })

  it('keeps two servers apart, and a sign-in while the page is closed', async () => {
    gateway.servers = [DOCS, { ...DOCS, name: 'wiki', url: 'https://wiki.example.com/mcp' }]
    const first = renderPane()
    await start('docs')
    await start('wiki')
    first.unmount()
    browserFinishes('secret-state-2')
    renderPane()
    const wiki = await row('wiki')
    expect(await wiki.findByText('Connected')).toBeInTheDocument()
    const docs = await row('docs')
    expect(docs.getByText('Sign-in needed')).toBeInTheDocument()
    click(docs.getByRole('button', { name: 'Cancel the sign-in to docs' }))
    await waitFor(() =>
      expect(calls('mcp.oauth.complete')).toEqual([
        { state: 'secret-state-1', error: 'cancelled' },
      ]),
    )
  })

  it('opens nothing for a gateway that was left while it started', async () => {
    let answer = () => {}
    rpcCall.mockImplementation(async (method: string, params?: Record<string, unknown>) => {
      const res = await fake(method, params)
      if (method === 'mcp.oauth.start') await new Promise<void>((done) => (answer = done))
      return res
    })
    renderPane()
    const docs = await row('docs')
    click(await docs.findByRole('button', { name: 'Sign in to docs in your browser' }))
    await waitFor(() => expect(calls('mcp.oauth.start')).toHaveLength(1))
    act(() => connectTo('http://127.0.0.1:18999'))
    await act(async () => answer())
    expect(openExternal).not.toHaveBeenCalled()
    expect(useSignIns.getState().waits).toEqual({})
  })

  it('leaves a sign-in that waits with its own gateway', async () => {
    renderPane()
    await start()
    act(() => connectTo('http://127.0.0.1:18999'))
    const docs = await row('docs')
    expect(
      await docs.findByRole('button', { name: 'Sign in to docs in your browser' }),
    ).toBeEnabled()
    expect(calls('mcp.oauth.complete')).toEqual([])
  })

  it('finds the console where the gateway’s configuration puts it', async () => {
    gateway.controlUi = { base_path: '/ops/console' }
    bootstrap.mockImplementation(async (at?: string) => {
      if (at !== '/ops/console') throw new Error('bootstrap failed: 404')
      return { base_path: '/ops/console', auth_mode: 'none' }
    })
    renderPane()
    await start()
    expect(calls('mcp.oauth.start')).toEqual([
      { name: 'docs', redirectUri: 'http://127.0.0.1:18791/ops/console/mcp/oauth/callback' },
    ])
  })

  it.each([undefined, 7, 'https://elsewhere.example.com'])(
    'looks for the console on the gateway only (%s)',
    async (path) => {
      gateway.controlUi = { base_path: path }
      bootstrap.mockRejectedValue(new Error('bootstrap failed: 404'))
      renderPane()
      const docs = await row('docs')
      click(await docs.findByRole('button', { name: 'Sign in to docs in your browser' }))
      expect(await docs.findByRole('alert')).toHaveTextContent(/did not find it/)
      expect(bootstrap.mock.calls).toEqual([[]])
    },
  )

  it('points to the web console where the sign-in could not come back', async () => {
    bootstrap.mockRejectedValue(new Error('bootstrap failed: 404'))
    renderPane()
    const docs = await row('docs')
    click(await docs.findByRole('button', { name: 'Sign in to docs in your browser' }))
    expect(await docs.findByRole('alert')).toHaveTextContent(/Use Open web console above/)
    expect(calls('mcp.oauth.start')).toEqual([])
    expect(openExternal).not.toHaveBeenCalled()
  })

  it('does not quote the address when the browser does not open', async () => {
    openExternal.mockRejectedValue(new Error('cannot open https://x?state=secret-state-1'))
    renderPane()
    const docs = await row('docs')
    click(await docs.findByRole('button', { name: 'Sign in to docs in your browser' }))
    expect(await docs.findByRole('alert')).toHaveTextContent(/The browser did not open/)
    expect(document.body).not.toHaveTextContent('secret-state')
    expect(gateway.pending.size).toBe(0)
  })

  it('opens no address that is not a web page', async () => {
    rpcCall.mockImplementation(async (method: string, params?: Record<string, unknown>) =>
      method === 'mcp.oauth.start'
        ? { authorizationUrl: 'file:///etc/hosts', state: 'x' }
        : fake(method, params),
    )
    renderPane()
    const docs = await row('docs')
    click(await docs.findByRole('button', { name: 'Sign in to docs in your browser' }))
    expect(await docs.findByRole('alert')).toHaveTextContent(/gave no sign-in page/)
    expect(openExternal).not.toHaveBeenCalled()
  })

  it('signs out, which disconnects the server', async () => {
    gateway.signedIn.add('docs')
    gateway.up.add('docs')
    renderPane()
    const docs = await row('docs')
    click(await docs.findByRole('button', { name: 'Sign out of docs' }))
    expect(await docs.findByText('Sign-in needed')).toBeInTheDocument()
    expect(docs.getByText('Not signed in')).toBeInTheDocument()
    expect(calls('mcp.oauth.clear')).toEqual([{ name: 'docs' }])
    expect(docs.queryByRole('button', { name: 'Sign out of docs' })).toBeNull()
    expect((await row('files')).queryByRole('button', { name: /^Sign out/ })).toBeNull()
  })
})
