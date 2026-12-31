import {
  normalizeWorkspace,
  serverPresentation,
  type McpConfigResponse,
  type McpServerConfig,
  type McpServerStatus,
} from '@/views/mcp/logic'
import type { SettingsSnapshot } from '@/views/settings/snapshot'

/**
 * Settings › MCP: what is staged, what a save writes and what the running
 * gateway is asked to do after it. Pure: the pane owns the calls.
 */

/** A server as the gateway holds it. Keys not named here travel along untouched. */
export interface McpServer extends McpServerConfig {
  /** Missing on a gateway older than the switch, where every server is on. */
  enabled?: boolean
}

export interface McpRetry {
  reason?: string
  attempts?: number
  lastError?: string | null
  /** Unix seconds. */
  nextRetryAt?: number | null
}

export interface McpStatus extends McpServerStatus {
  /** Registered name -> the server's own name for the tool. */
  toolMap?: Record<string, string>
  retry?: McpRetry | null
}

export interface McpSettings {
  enabled: boolean
  servers: McpServer[]
}

/**
 * What the user changed, not a copy of the list: it can be shown on top of a
 * newer configuration without undoing what someone else wrote there.
 */
export interface McpDraft {
  enabled: boolean | null
  /** Server name -> its new switch. */
  switches: Record<string, boolean>
  removed: string[]
  /** The revision the first change was made on. */
  revision: string | null
}

export const EMPTY_DRAFT: McpDraft = { enabled: null, switches: {}, removed: [], revision: null }

export function savedSettings(snapshot: SettingsSnapshot | undefined): McpSettings {
  const { enabled, servers } = normalizeWorkspace(snapshot?.config as McpConfigResponse, null)
  return { enabled, servers: servers as McpServer[] }
}

export function isEnabled(server: McpServer): boolean {
  return server.enabled !== false
}

/** The draft without the changes that *saved* already has; empty when none is left. */
export function pruneDraft(saved: McpSettings, draft: McpDraft): McpDraft {
  const byName = new Map(saved.servers.map((s) => [s.name, s]))
  const removed = draft.removed.filter((name) => byName.has(name))
  const switches = Object.fromEntries(
    Object.entries(draft.switches).filter(([name, on]) => {
      const server = byName.get(name)
      return server && !removed.includes(name) && isEnabled(server) !== on
    }),
  )
  const enabled = draft.enabled === saved.enabled ? null : draft.enabled
  if (enabled === null && removed.length === 0 && Object.keys(switches).length === 0) {
    return EMPTY_DRAFT
  }
  return { enabled, switches, removed, revision: draft.revision }
}

export function isDirty(draft: McpDraft): boolean {
  return (
    draft.enabled !== null || draft.removed.length > 0 || Object.keys(draft.switches).length > 0
  )
}

export function applyDraft(saved: McpSettings, draft: McpDraft): McpSettings {
  return {
    enabled: draft.enabled ?? saved.enabled,
    servers: saved.servers
      .filter((s) => !draft.removed.includes(s.name))
      .map((s) => {
        const on = draft.switches[s.name]
        return on === undefined ? s : { ...s, enabled: on }
      }),
  }
}

/**
 * The `config.patch` of a draft: only the keys it changed. `mcp.servers` is
 * written as a whole, every entry as it was read except for its switch, so a
 * filter, a header or an argument survives (the gateway puts masked values
 * back by server name).
 */
export function draftPatches(saved: McpSettings, draft: McpDraft): Record<string, unknown> {
  const next = applyDraft(saved, draft)
  return {
    ...(draft.enabled === null ? {} : { 'mcp.enabled': next.enabled }),
    ...(draft.removed.length === 0 && Object.keys(draft.switches).length === 0
      ? {}
      : { 'mcp.servers': next.servers }),
  }
}

/**
 * What the running gateway does not do by itself once a draft is saved: it
 * reads the servers at its start only.
 */
export function followUps(
  saved: McpSettings,
  draft: McpDraft,
): { disconnect: string[]; connect: string[]; forget: Record<string, string | null> } {
  const next = applyDraft(saved, draft)
  const before = saved.servers.filter((s) => saved.enabled && isEnabled(s)).map((s) => s.name)
  const after = next.servers.filter((s) => next.enabled && isEnabled(s)).map((s) => s.name)
  return {
    // A removed server is let go of even where it should have been off already.
    disconnect: [...new Set([...before.filter((name) => !after.includes(name)), ...draft.removed])],
    connect: after.filter((name) => !before.includes(name)),
    // The URLs of removed servers: a sign-in is stored by name and URL.
    forget: Object.fromEntries(
      saved.servers.filter((s) => draft.removed.includes(s.name)).map((s) => [s.name, s.url]),
    ),
  }
}

/** Entries are told apart by name; with a name used twice an edit could reach the wrong one. */
export function hasDuplicateNames(servers: readonly McpServer[]): boolean {
  return new Set(servers.map((s) => s.name)).size !== servers.length
}

export type McpState =
  'connected' | 'disabled' | 'paused' | 'signIn' | 'retrying' | 'disconnected' | 'unknown'

/** What a server is doing, by the saved settings and the gateway's last answer. */
export function serverState(
  server: McpServer,
  status: McpStatus | undefined,
  { runtimeOn, statusKnown }: { runtimeOn: boolean; statusKnown: boolean },
): McpState {
  const { tone } = serverPresentation(server, status, runtimeOn, statusKnown)
  // A server that is still up is said to be, whatever the settings are by now.
  if (statusKnown && status?.connected) return 'connected'
  if (tone === 'paused') return 'paused'
  if (!isEnabled(server)) return 'disabled'
  if (tone === 'unavailable') return 'unknown'
  if (tone === 'authorization') return 'signIn'
  return status?.retry ? 'retrying' : 'disconnected'
}

/**
 * Where a server is, without what may be a secret: a URL loses its query and
 * credentials, a command shows how many arguments it has instead of them.
 */
export function serverTarget(server: McpServer): { text: string; args: number } | null {
  if (server.transport === 'stdio') {
    return server.command ? { text: server.command, args: server.args?.length ?? 0 } : null
  }
  try {
    const url = new URL(server.url ?? '')
    return { text: `${url.origin}${url.pathname}`, args: 0 }
  } catch {
    return null
  }
}

/** The registered tools with the server's own names, by registered name. */
export function toolRows(status: McpStatus | undefined): { name: string; original: string }[] {
  const map = status?.toolMap ?? {}
  return (status?.tools ?? [])
    .map((name) => ({ name, original: map[name] ?? '' }))
    .sort((a, b) => a.name.localeCompare(b.name))
}
