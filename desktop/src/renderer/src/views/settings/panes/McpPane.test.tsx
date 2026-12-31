import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { useConnection } from '@/stores/connection'
import { useGateway } from '~/stores/gateway'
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
  retry: Record<string, object>
  flags: Record<string, unknown>
}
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
        config: { mcp: { enabled: gateway.enabled, servers: gateway.servers } },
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
        })),
      }
    case 'mcp.connect':
      gateway.up.add(name)
      return { connected: true }
    case 'mcp.oauth.clear':
      if (!params?.url) throw new Error(`MCP server not found: ${name}`)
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
    retry: {},
    flags: {},
  }
  failing = {}
  rpcCall.mockReset()
  rpcCall.mockImplementation(fake)
  openExternal.mockReset()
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

  it('says where to add a server when there is none', async () => {
    gateway.servers = []
    renderPane()
    expect(await screen.findByText('No MCP servers yet')).toBeInTheDocument()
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
    click(docs.getByRole('button', { name: 'Sign in to docs in the web console' }))
    expect(openExternal).toHaveBeenCalledTimes(1)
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
