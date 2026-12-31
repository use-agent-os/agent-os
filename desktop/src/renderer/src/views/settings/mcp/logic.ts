import {
  createServerDraft,
  normalizeWorkspace,
  serverFromDraft,
  serverPresentation,
  type McpConfigResponse,
  type McpRetry,
  type McpServerConfig,
  type McpServerDraft,
  type McpServerStatus,
} from '@/views/mcp/logic'
import type { SettingsSnapshot } from '@/views/settings/snapshot'
import { moreEdit, moreOf, type McpMore } from './more'

export type { McpRetry }

/**
 * Settings › MCP: what is staged, what a save writes and what the running
 * gateway is asked to do after it. Pure: the pane owns the calls.
 */

/** A server as the gateway holds it. Keys not named here travel along untouched. */
export interface McpServer extends McpServerConfig {
  /** Missing on a gateway older than the switch, where every server is on. */
  enabled?: boolean
}

export interface McpStatus extends McpServerStatus {
  /** Registered name -> the server's own name for the tool. */
  toolMap?: Record<string, string>
  /** Why the last sign-in did not succeed. An older gateway does not say. */
  signInError?: 'refused' | 'expired' | 'failed' | null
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
  /** Server name -> the keys the form changed, a new name among them. */
  edits: Record<string, Partial<McpServer>>
  added: McpServer[]
  removed: string[]
  /** The revision the first change was made on. */
  revision: string | null
}

export const EMPTY_DRAFT: McpDraft = {
  enabled: null,
  switches: {},
  edits: {},
  added: [],
  removed: [],
  revision: null,
}

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b)
}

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
  const edits: McpDraft['edits'] = {}
  for (const [name, edit] of Object.entries(draft.edits)) {
    const server = byName.get(name)
    if (!server || removed.includes(name)) continue
    const next = withEdit(server, edit)
    const left = Object.entries(edit).filter(
      ([key]) => !same(server[key as never], next[key as never]),
    )
    if (left.length > 0) edits[name] = Object.fromEntries(left)
  }
  const enabled = draft.enabled === saved.enabled ? null : draft.enabled
  const next = { ...draft, enabled, switches, edits, removed }
  return isDirty(next) ? next : EMPTY_DRAFT
}

export function isDirty(draft: McpDraft): boolean {
  return draft.enabled !== null || changesServers(draft)
}

function changesServers(draft: McpDraft): boolean {
  return (
    draft.removed.length > 0 ||
    draft.added.length > 0 ||
    Object.keys(draft.switches).length > 0 ||
    Object.keys(draft.edits).length > 0
  )
}

/**
 * *server* with the keys of *edit*. The two lists of a tool filter are edited
 * apart, so a change to one does not undo what someone else did to the other.
 */
export function withEdit<T extends Partial<McpServer>>(server: T, edit: Partial<McpServer>): T {
  const next = { ...server, ...edit }
  if (edit.tool_filter) next.tool_filter = { ...server.tool_filter, ...edit.tool_filter }
  return next
}

/** A saved server with what is staged for it. */
export function stagedServer(server: McpServer, draft: McpDraft): McpServer {
  const edit = draft.edits[server.name]
  const on = draft.switches[server.name]
  if (!edit && on === undefined) return server
  return { ...withEdit(server, edit ?? {}), ...(on === undefined ? {} : { enabled: on }) }
}

export function applyDraft(saved: McpSettings, draft: McpDraft): McpSettings {
  return {
    enabled: draft.enabled ?? saved.enabled,
    servers: [
      ...saved.servers
        .filter((s) => !draft.removed.includes(s.name))
        .map((s) => stagedServer(s, draft)),
      ...draft.added,
    ],
  }
}

/**
 * What a form changed: compared with the entry it was opened on, so it can be
 * put on top of a newer one. Opened and applied as it was, nothing.
 */
export function editFromForm(
  form: McpServerDraft,
  more: McpMore = moreOf(form.source),
): Partial<McpServer> {
  const before = serverFromDraft(createServerDraft(form.source))
  const edit = Object.fromEntries(
    Object.entries(serverFromDraft(form)).filter(
      ([key, value]) => !same(before[key as keyof McpServerConfig], value),
    ),
  )
  return { ...edit, ...moreEdit(more, form) }
}

/** The whole entry a form holds, for a server that is not saved yet. */
export function serverFromForm(form: McpServerDraft, more: McpMore): McpServer {
  return withEdit<McpServer>(serverFromDraft(form), moreEdit(more, form))
}

/** The saved servers whose name the draft changes. */
export function renamed(draft: McpDraft): string[] {
  return Object.keys(draft.edits).filter((name) => draft.edits[name]?.name !== undefined)
}

/**
 * Why a draft cannot be written as it is. Entries are told apart by name, so
 * one save does not both remove a server and rename another, and a new name is
 * one that no saved server has, not even one that is given up in the same save.
 */
export function draftProblem(saved: McpSettings, draft: McpDraft): 'mixed' | 'name' | null {
  const renames = renamed(draft)
  if (renames.length > 0 && draft.removed.length > 0) return 'mixed'
  const names = [
    ...renames.map((name) => draft.edits[name]!.name!),
    ...draft.added.map((s) => s.name),
  ]
  const taken = new Set(saved.servers.map((s) => s.name))
  return new Set(names).size !== names.length || names.some((name) => taken.has(name))
    ? 'name'
    : null
}

/**
 * The `config.patch` of a draft: only the keys it changed. `mcp.servers` is
 * written as a whole, every entry as it was read except for what was changed
 * in it, so a filter, a header or an argument survives (the gateway puts masked
 * values back by server name).
 */
export function draftPatches(saved: McpSettings, draft: McpDraft): Record<string, unknown> {
  const next = applyDraft(saved, draft)
  return {
    ...(draft.enabled === null ? {} : { 'mcp.enabled': next.enabled }),
    ...(changesServers(draft) ? { 'mcp.servers': next.servers } : {}),
  }
}

/**
 * What the running gateway does not do by itself once a draft is saved: it
 * reads the servers at its start only.
 */
export function followUps(
  saved: McpSettings,
  draft: McpDraft,
): { disconnect: string[]; connect: string[]; forget: Record<string, string> } {
  const next = applyDraft(saved, draft)
  const before = saved.servers.filter((s) => saved.enabled && isEnabled(s)).map((s) => s.name)
  const after = next.servers.filter((s) => next.enabled && isEnabled(s)).map((s) => s.name)
  // Under its new name where it has one: that is what the gateway knows it by then.
  const edited = Object.entries(draft.edits).map(([name, edit]) => edit.name ?? name)
  const stale = before.filter((name) => draft.edits[name] || !after.includes(name))
  // The old URLs of servers that are removed, renamed or given another URL: a
  // sign-in is stored by name and URL, so what was saved for them is of no use.
  const forget: Record<string, string> = {}
  for (const { name, url } of saved.servers) {
    const edit = draft.edits[name]
    const moved = edit?.name !== undefined || (edit !== undefined && 'url' in edit)
    if (url && (moved || draft.removed.includes(name))) forget[name] = url
  }
  return {
    // A removed server is let go of even where it should have been off already.
    disconnect: [...new Set([...stale, ...draft.removed, ...Object.keys(forget)])],
    connect: after.filter((name) => !before.includes(name) || edited.includes(name)),
    forget,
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
