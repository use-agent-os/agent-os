import { t, tPlural } from '@/i18n'
import '@/i18n/en/mcp'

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
  name: string
  transport: McpTransport
  url: string
  command: string
  args: string
  env: Record<string, string>
  headers: string
  oauth: boolean
  timeout: string
}

export interface McpDraftErrors {
  name?: string
  url?: string
  command?: string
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

export function createServerDraft(
  server?: Partial<McpServerConfig> & { originalName?: string | null },
): McpServerDraft {
  return {
    originalName: server?.originalName ?? null,
    name: server?.name ?? '',
    transport: server?.transport ?? 'streamable_http',
    url: server?.url ?? '',
    command: server?.command ?? '',
    args: server?.args?.join(' ') ?? '',
    env: server?.env ?? {},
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

export function serverFromDraft(draft: McpServerDraft): McpServerConfig {
  const stdio = draft.transport === 'stdio'
  return {
    name: draft.name.trim(),
    transport: draft.transport,
    command: stdio ? draft.command.trim() : null,
    args: stdio ? draft.args.trim().split(/\s+/).filter(Boolean) : [],
    url: stdio ? null : draft.url.trim(),
    env: draft.env,
    headers: stdio ? {} : (JSON.parse(draft.headers || '{}') as Record<string, string>),
    oauth: draft.transport === 'streamable_http' && draft.oauth,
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
