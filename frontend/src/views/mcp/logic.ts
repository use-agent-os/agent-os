import { t, tPlural } from '@/i18n'
import '@/i18n/en/mcp'

export const ROBINHOOD_MCP_URL = 'https://agent.robinhood.com/mcp/trading'
export const ROBINHOOD_HELP_URL =
  'https://robinhood.com/us/en/support/articles/agentic-trading-overview/#ConnectyourAIagent'

export type McpTransport = 'streamable_http' | 'sse' | 'stdio'

export interface McpServerConfig {
  name: string
  transport: McpTransport
  url: string | null
  command: string | null
  args: string[]
  env: Record<string, string>
  headers: Record<string, string>
  oauth: boolean
  tool_timeout_seconds: number
  // Set in the config file or with the CLI; the editor has no field for them.
  enabled?: boolean
  cwd?: string | null
  connect_timeout_seconds?: number | null
  tool_filter?: { include?: string[]; exclude?: string[] }
  defer_loading?: 'auto' | boolean
}

export interface McpServerStatus {
  name: string
  transport?: McpTransport
  url?: string | null
  oauth?: boolean
  authenticated?: boolean
  connected?: boolean
  tools?: string[]
}

export interface McpConfigResponse {
  mcp?: {
    enabled?: boolean
    servers?: McpServerConfig[]
  }
}

export interface McpStatusResponse {
  enabled?: boolean
  servers?: McpServerStatus[]
}

export interface McpWorkspace {
  enabled: boolean
  servers: McpServerConfig[]
  statusByName: Record<string, McpServerStatus>
}

export interface McpServerDraft {
  originalName: string | null
  /** What the draft was opened from, whole: it carries what the form does not show. */
  source: Partial<McpServerConfig>
  name: string
  transport: McpTransport
  url: string
  command: string
  args: string
  headers: string
  oauth: boolean
  timeout: string
}

export interface McpDraftErrors {
  name?: string
  url?: string
  command?: string
  args?: string
  headers?: string
  timeout?: string
}

export type McpServerTone = 'connected' | 'authorization' | 'paused' | 'offline' | 'unavailable'

export interface McpServerPresentation {
  tone: McpServerTone
  label: string
  detail: string
  toolCount: number
}

export interface RobinhoodPresentation {
  tone: 'connected' | 'authorization' | 'paused' | 'ready' | 'unavailable'
  label: string
  detail: string
  tools: string
  action: string
}

export function normalizeWorkspace(
  config: McpConfigResponse | null | undefined,
  status: McpStatusResponse | null | undefined,
): McpWorkspace {
  const servers = Array.isArray(config?.mcp?.servers) ? config.mcp.servers : []
  const statusByName = Object.fromEntries(
    (Array.isArray(status?.servers) ? status.servers : []).map((entry) => [entry.name, entry]),
  )
  return {
    enabled: Boolean(config?.mcp?.enabled),
    servers,
    statusByName,
  }
}

/** One editable line for an argument list; `parseArgs` reads back the same list. */
export function formatArgs(args: string[]): string {
  return args
    .map((arg) => {
      if (/^[^\s'"]+$/.test(arg)) return arg
      if (!arg.includes('"')) return `"${arg}"`
      if (!arg.includes("'")) return `'${arg}'`
      return `"${arg.replaceAll('"', `"'"'"`)}"`
    })
    .join(' ')
}

/**
 * Split on whitespace outside single or double quotes. A backslash is an
 * ordinary character, so Windows paths need no escaping. `null`: an open quote.
 */
export function parseArgs(text: string): string[] | null {
  const args: string[] = []
  let arg: string | null = null
  let quote = ''
  for (const char of text) {
    if (quote) {
      if (char === quote) quote = ''
      else arg = (arg ?? '') + char
    } else if (char === '"' || char === "'") {
      quote = char
      arg ??= ''
    } else if (/\s/.test(char)) {
      if (arg !== null) args.push(arg)
      arg = null
    } else {
      arg = (arg ?? '') + char
    }
  }
  if (quote) return null
  if (arg !== null) args.push(arg)
  return args
}

export function createServerDraft(
  server?: Partial<McpServerConfig> & { originalName?: string | null },
): McpServerDraft {
  const { originalName = null, ...source } = server ?? {}
  return {
    originalName,
    source,
    name: server?.name ?? '',
    transport: server?.transport ?? 'streamable_http',
    url: server?.url ?? '',
    command: server?.command ?? '',
    args: formatArgs(server?.args ?? []),
    headers: JSON.stringify(server?.headers ?? {}, null, 2),
    oauth: Boolean(server?.oauth),
    timeout: String(server?.tool_timeout_seconds ?? 30),
  }
}

export function validateServerDraft(
  draft: McpServerDraft,
  servers: McpServerConfig[],
): McpDraftErrors {
  const errors: McpDraftErrors = {}
  const name = draft.name.trim()
  if (!name) errors.name = t('mcp.errorName')
  else if (!/^[a-zA-Z0-9._-]+$/.test(name)) {
    errors.name = t('mcp.errorNameCharset')
  } else if (servers.some((server) => server.name === name && server.name !== draft.originalName)) {
    errors.name = t('mcp.errorNameTaken')
  }

  if (draft.transport === 'stdio') {
    if (!draft.command.trim()) errors.command = t('mcp.errorCommand')
    if (parseArgs(draft.args) === null) errors.args = t('mcp.errorArgs')
  } else {
    try {
      const url = new URL(draft.url.trim())
      if (!['http:', 'https:'].includes(url.protocol)) {
        errors.url = t('mcp.errorUrlScheme')
      }
    } catch {
      errors.url = t('mcp.errorUrl')
    }
  }

  try {
    const headers = JSON.parse(draft.headers || '{}') as unknown
    if (!headers || Array.isArray(headers) || typeof headers !== 'object') {
      errors.headers = t('mcp.errorHeadersObject')
    } else if (Object.values(headers).some((value) => typeof value !== 'string')) {
      errors.headers = t('mcp.errorHeaderValues')
    }
  } catch {
    errors.headers = t('mcp.errorHeadersJson')
  }

  const timeout = Number(draft.timeout)
  if (!Number.isFinite(timeout) || timeout < 1 || timeout > 600) {
    errors.timeout = t('mcp.errorTimeout')
  }
  return errors
}

/**
 * The entry a draft saves: the one it was opened from, with the form's values.
 * What the form does not show is kept, known to this console or not. Changing
 * between a local process and HTTP drops the fields only the other one uses.
 */
export function serverFromDraft(draft: McpServerDraft): McpServerConfig {
  const { source } = draft
  const stdio = draft.transport === 'stdio'
  const sameKind = (source.transport === 'stdio') === stdio
  const kept: Partial<McpServerConfig> = sameKind ? source : {}
  return {
    ...source,
    ...(source.cwd && !sameKind ? { cwd: null } : {}),
    name: draft.name.trim(),
    transport: draft.transport,
    command: stdio ? draft.command.trim() : (kept.command ?? null),
    args: stdio ? (parseArgs(draft.args) ?? []) : (kept.args ?? []),
    url: stdio ? (kept.url ?? null) : draft.url.trim(),
    env: kept.env ?? {},
    headers: stdio
      ? (kept.headers ?? {})
      : (JSON.parse(draft.headers || '{}') as Record<string, string>),
    oauth:
      draft.transport === 'streamable_http'
        ? draft.oauth
        : source.transport === draft.transport && Boolean(source.oauth),
    tool_timeout_seconds: Number(draft.timeout) || 30,
  }
}

export function transportLabel(transport: McpTransport): string {
  if (transport === 'streamable_http') return t('mcp.transportStreamableHttp')
  if (transport === 'sse') return t('mcp.transportSse')
  return t('mcp.transportStdio')
}

export function serverDetail(server: McpServerConfig): string {
  if (server.transport !== 'stdio') return server.url || t('mcp.detailIncomplete')
  return [server.command, ...server.args].filter(Boolean).join(' ') || t('mcp.detailIncomplete')
}

export function serverPresentation(
  server: McpServerConfig,
  status: McpServerStatus | undefined,
  enabled: boolean,
  statusAvailable = true,
): McpServerPresentation {
  const toolCount = status?.tools?.length ?? 0
  if (!enabled)
    return {
      tone: 'paused',
      label: t('mcp.statePaused'),
      detail: t('mcp.statePausedDetail'),
      toolCount,
    }
  if (!statusAvailable) {
    return {
      tone: 'unavailable',
      label: t('mcp.stateUnavailable'),
      detail: t('mcp.stateUnavailableDetail'),
      toolCount,
    }
  }
  if (status?.connected) {
    return {
      tone: 'connected',
      label: t('mcp.stateConnected'),
      detail: tPlural('mcp.stateConnectedDetail', toolCount),
      toolCount,
    }
  }
  if (server.oauth && !status?.authenticated) {
    return {
      tone: 'authorization',
      label: t('mcp.stateAuthorization'),
      detail: t('mcp.stateAuthorizationDetail'),
      toolCount,
    }
  }
  return {
    tone: 'offline',
    label: t('mcp.stateOffline'),
    detail: t('mcp.stateOfflineDetail'),
    toolCount,
  }
}

export function robinhoodPresentation(
  servers: McpServerConfig[],
  statusByName: Record<string, McpServerStatus>,
  enabled: boolean,
  statusAvailable = true,
): RobinhoodPresentation {
  const server = servers.find((entry) => entry.url === ROBINHOOD_MCP_URL)
  if (!server) {
    return {
      tone: 'ready',
      label: t('mcp.rhReady'),
      detail: t('mcp.rhReadyDetail'),
      tools: t('mcp.rhReadyTools'),
      action: t('mcp.rhReadyAction'),
    }
  }
  const status = statusByName[server.name]
  const toolCount = status?.tools?.length ?? 0
  if (!enabled) {
    return {
      tone: 'paused',
      label: t('mcp.rhPaused'),
      detail: t('mcp.rhPausedDetail'),
      tools: t('mcp.rhPausedTools'),
      action: t('mcp.rhReviewAction'),
    }
  }
  if (!statusAvailable) {
    return {
      tone: 'unavailable',
      label: t('mcp.rhUnavailable'),
      detail: t('mcp.rhUnavailableDetail'),
      tools: t('mcp.rhUnavailableTools'),
      action: t('mcp.rhReviewAction'),
    }
  }
  if (status?.connected) {
    return {
      tone: 'connected',
      label: t('mcp.rhConnected'),
      detail: tPlural('mcp.rhConnectedDetail', toolCount),
      tools: t('mcp.rhConnectedTools', { count: toolCount }),
      action: t('mcp.rhManageAction'),
    }
  }
  if (server.oauth && !status?.authenticated) {
    return {
      tone: 'authorization',
      label: t('mcp.rhOauthRequired'),
      detail: t('mcp.rhOauthDetail'),
      tools: t('mcp.rhOauthTools'),
      action: t('mcp.rhAuthorizeAction'),
    }
  }
  return {
    tone: 'ready',
    label: t('mcp.rhReady'),
    detail: t('mcp.rhSavedDetail'),
    tools: t('mcp.rhReadyTools'),
    action: t('mcp.rhReviewAction'),
  }
}
