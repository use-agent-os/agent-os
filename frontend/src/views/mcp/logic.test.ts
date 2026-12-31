import { describe, expect, it } from 'vitest'
import {
  createServerDraft,
  normalizeWorkspace,
  serverFromDraft,
  serverPresentation,
  validateServerDraft,
  type McpServerConfig,
} from './logic'

const HTTP_SERVER: McpServerConfig = {
  name: 'docs',
  transport: 'streamable_http',
  url: 'https://example.com/mcp',
  command: null,
  args: [],
  env: {},
  headers: {},
  oauth: true,
  tool_timeout_seconds: 30,
}

describe('editing a configured server', () => {
  /** An entry with every field the gateway knows, and one it may add later. */
  const FULL_STDIO = {
    name: 'files',
    enabled: false,
    transport: 'stdio',
    command: 'npx',
    args: ['-y', 'fs server', 'C:\\Program Files\\docs', '', 'say "it\'s"', 'two\nlines'],
    cwd: '~/work',
    url: null,
    env: { API_KEY: '[redacted]', MODE: 'ro' },
    headers: {},
    oauth: false,
    tool_timeout_seconds: 45,
    connect_timeout_seconds: 20,
    tool_filter: { include: ['read_*'], exclude: ['read_secret'] },
    defer_loading: true,
    future_field: { nested: [1, 2] },
  } satisfies McpServerConfig & { future_field: unknown }

  const FULL_HTTP = {
    ...FULL_STDIO,
    name: 'remote',
    transport: 'streamable_http',
    command: null,
    args: [],
    cwd: null,
    url: 'https://example.com/mcp',
    env: {},
    headers: { Authorization: '[redacted]', 'X-Team': 'platform' },
    oauth: true,
  } satisfies McpServerConfig & { future_field: unknown }

  const edit = (server: McpServerConfig) =>
    createServerDraft({ ...server, originalName: server.name })

  it.each([FULL_STDIO, FULL_HTTP, { ...FULL_HTTP, transport: 'sse' as const }])(
    'gives back an unedited $transport entry exactly, key order included',
    (server) => {
      expect(JSON.stringify(serverFromDraft(edit(server)))).toBe(JSON.stringify(server))
    },
  )

  it('changes only the field that was edited', () => {
    expect(serverFromDraft({ ...edit(FULL_STDIO), timeout: '90' })).toEqual({
      ...FULL_STDIO,
      tool_timeout_seconds: 90,
    })
    expect(serverFromDraft({ ...edit(FULL_HTTP), name: 'renamed' })).toEqual({
      ...FULL_HTTP,
      name: 'renamed',
    })
    expect(serverFromDraft({ ...edit(FULL_HTTP), oauth: false })).toEqual({
      ...FULL_HTTP,
      oauth: false,
    })
  })

  it('drops the fields of the old transport and keeps the rest', () => {
    const { enabled, tool_filter, defer_loading, connect_timeout_seconds, future_field } =
      FULL_STDIO
    const kept = {
      enabled,
      tool_filter,
      defer_loading,
      connect_timeout_seconds,
      future_field,
      tool_timeout_seconds: 45,
    }
    const url = 'https://example.com/mcp'
    expect(serverFromDraft({ ...edit(FULL_STDIO), transport: 'streamable_http', url })).toEqual({
      ...kept,
      name: 'files',
      transport: 'streamable_http',
      command: null,
      args: [],
      cwd: null,
      env: {},
      url,
      headers: {},
      oauth: false,
    })
    expect(serverFromDraft({ ...edit(FULL_HTTP), transport: 'stdio', command: 'npx' })).toEqual({
      ...kept,
      name: 'remote',
      transport: 'stdio',
      command: 'npx',
      args: [],
      cwd: null,
      env: {},
      url: null,
      headers: {},
      oauth: false,
    })
    // Both are HTTP: the headers still apply, OAuth does not.
    expect(serverFromDraft({ ...edit(FULL_HTTP), transport: 'sse' })).toEqual({
      ...FULL_HTTP,
      transport: 'sse',
      oauth: false,
    })
  })

  it('reads quoted arguments and refuses an open quote', () => {
    const args = (text: string) =>
      serverFromDraft({ ...createServerDraft({ transport: 'stdio' }), args: text }).args
    expect(args('  -y  "my docs" --name=\'a b\' "" C:\\tmp\n--last ')).toEqual([
      '-y',
      'my docs',
      '--name=a b',
      '',
      'C:\\tmp',
      '--last',
    ])
    const open = createServerDraft({ name: 'local', transport: 'stdio', command: 'npx' })
    open.args = '--path "my docs'
    expect(validateServerDraft(open, [])).toEqual({ args: 'Close the open quote.' })
    // The field is not on screen for a remote server, so it cannot block one.
    expect(
      validateServerDraft({ ...open, transport: 'sse', url: 'https://example.com' }, []),
    ).toEqual({})
  })
})

describe('MCP view logic', () => {
  it('normalizes missing configuration and indexes runtime status', () => {
    expect(normalizeWorkspace({}, {})).toEqual({ enabled: false, servers: [], statusByName: {} })
    expect(
      normalizeWorkspace(
        { mcp: { enabled: true, servers: [HTTP_SERVER] } },
        { servers: [{ name: 'docs', connected: true, tools: ['search'] }] },
      ),
    ).toMatchObject({
      enabled: true,
      servers: [HTTP_SERVER],
      statusByName: { docs: { connected: true, tools: ['search'] } },
    })
  })

  it('validates names, endpoints, headers, commands, and timeouts', () => {
    const invalid = createServerDraft({ name: 'bad name', url: 'ftp://example.com' })
    invalid.headers = '[]'
    invalid.timeout = '0'
    expect(validateServerDraft(invalid, [])).toEqual({
      name: 'Use letters, numbers, dots, underscores, or hyphens.',
      url: 'Use an HTTP or HTTPS URL.',
      headers: 'Headers must be a JSON object.',
      timeout: 'Choose a timeout from 1 to 600 seconds.',
    })

    const stdio = createServerDraft({ name: 'local', transport: 'stdio' })
    expect(validateServerDraft(stdio, [])).toMatchObject({ command: 'Enter a command.' })
  })

  it('builds a transport-safe server payload from the editor', () => {
    const draft = createServerDraft({ name: 'local', transport: 'stdio' })
    draft.command = 'uvx'
    draft.args = 'mcp-server --safe'
    draft.oauth = true
    expect(serverFromDraft(draft)).toMatchObject({
      name: 'local',
      command: 'uvx',
      args: ['mcp-server', '--safe'],
      url: null,
      headers: {},
      oauth: false,
    })
  })

  it('derives the connection state from live status', () => {
    expect(serverPresentation(HTTP_SERVER, undefined, false).label).toBe('Paused')
    expect(
      serverPresentation(HTTP_SERVER, { name: 'docs', authenticated: false }, true).label,
    ).toBe('Authorization required')
    expect(
      serverPresentation(
        HTTP_SERVER,
        { name: 'docs', connected: true, tools: ['one', 'two'] },
        true,
      ),
    ).toMatchObject({ tone: 'connected', toolCount: 2 })
  })

  it('says why a server is down only while the gateway tries it again', () => {
    const present = (status: object) =>
      serverPresentation(
        { ...HTTP_SERVER, oauth: false },
        { name: 'docs', connected: false, ...status },
        true,
      )
    expect(present({ retry: { reason: 'boot', attempts: 1, lastError: 'timed out' } })).toEqual({
      tone: 'offline',
      label: 'Reconnecting',
      detail: 'The server did not connect. 1 failed attempt. Last error: timed out',
      toolCount: 0,
    })
    expect(present({ retry: { reason: 'boot', attempts: 0, lastError: null } }).detail).toBe(
      'The server did not connect.',
    )
    expect(present({ retry: null }).label).toBe('Disconnected')
    expect(present({ connected: true, retry: { reason: 'boot' } }).label).toBe('Connected')
  })

  it('does not claim a connection state when live MCP status is unavailable', () => {
    expect(serverPresentation(HTTP_SERVER, undefined, true, false)).toMatchObject({
      tone: 'unavailable',
      label: 'Status unavailable',
      toolCount: 0,
    })
  })
})
