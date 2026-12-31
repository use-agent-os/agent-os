import type { McpServerDraft } from '@/views/mcp/logic'
import { t } from '~/i18n'
import type { McpServer } from './logic'

/**
 * The fields the desktop form has on top of the shared draft: environment,
 * working directory, connect timeout, deferred loading and the tool filter.
 * Each is the text of its control; one that was not touched is not written.
 */
export interface McpMore {
  /** JSON object, local programs only. */
  env: string
  cwd: string
  /** Seconds; empty takes the gateway's own. */
  connectTimeout: string
  deferLoading: 'auto' | 'true' | 'false'
  /** One pattern per line, on the server's own tool names. */
  include: string
  exclude: string
}

export type McpMoreErrors = Partial<Record<keyof McpMore, string>>

/** What the gateway sends in place of a saved secret, and takes back as "keep it". */
const MASKED = '[redacted]'

export function moreOf(source: Partial<McpServer>): McpMore {
  // A remote server's leftovers do not follow it when it becomes a local program.
  const local = source.transport === 'stdio'
  return {
    env: JSON.stringify((local && source.env) || {}, null, 2),
    cwd: (local && source.cwd) || '',
    connectTimeout: String(source.connect_timeout_seconds ?? ''),
    deferLoading: String(source.defer_loading ?? 'auto') as McpMore['deferLoading'],
    include: (source.tool_filter?.include ?? []).join('\n'),
    exclude: (source.tool_filter?.exclude ?? []).join('\n'),
  }
}

function patterns(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
}

function envProblem(text: string, saved: Record<string, string>): string | undefined {
  let env: unknown
  try {
    env = JSON.parse(text.trim() || '{}')
  } catch {
    return t('settings.mcp.field.env.json')
  }
  if (!env || typeof env !== 'object' || Array.isArray(env)) return t('settings.mcp.field.env.json')
  for (const [key, value] of Object.entries(env)) {
    if (typeof value !== 'string') return t('settings.mcp.field.env.values')
    if (!key || /[=\0]/.test(key)) return t('settings.mcp.field.env.names')
    // Only the variable it was read from has a secret behind the mask.
    if (value === MASKED && saved[key] !== MASKED) {
      return t('settings.mcp.field.env.masked').replace('{name}', () => key)
    }
  }
  return undefined
}

/** What is wrong with the changed fields. One left as it was read is the gateway's own. */
export function checkMore(more: McpMore, draft: McpServerDraft): McpMoreErrors {
  const { source, transport } = draft
  const opened = moreOf(source)
  const errors: McpMoreErrors = {}
  if (transport === 'stdio' && more.env !== opened.env) {
    const saved = source.transport === 'stdio' ? source.env : undefined
    const problem = envProblem(more.env, saved ?? {})
    if (problem) errors.env = problem
  }
  const seconds = more.connectTimeout.trim()
  if (more.connectTimeout !== opened.connectTimeout && seconds) {
    if (!(Number(seconds) > 0 && Number(seconds) <= 600)) {
      errors.connectTimeout = t('settings.mcp.field.connectTimeout.range')
    }
  }
  return errors
}

/** The keys these fields change, of a form that passed `checkMore`. */
export function moreEdit(more: McpMore, draft: McpServerDraft): Partial<McpServer> {
  const opened = moreOf(draft.source)
  const changed = (key: keyof McpMore) => more[key] !== opened[key]
  const edit: Partial<McpServer> = {}
  if (draft.transport === 'stdio') {
    if (changed('env')) edit.env = JSON.parse(more.env.trim() || '{}') as Record<string, string>
    if (changed('cwd')) edit.cwd = more.cwd.trim() || null
  }
  if (changed('connectTimeout')) {
    edit.connect_timeout_seconds = Number(more.connectTimeout) || null
  }
  if (changed('deferLoading')) {
    edit.defer_loading = more.deferLoading === 'auto' ? 'auto' : more.deferLoading === 'true'
  }
  if (changed('include') || changed('exclude')) {
    // Only the list that changed: the other one stays what the gateway has by then.
    edit.tool_filter = {
      ...(changed('include') ? { include: patterns(more.include) } : {}),
      ...(changed('exclude') ? { exclude: patterns(more.exclude) } : {}),
    }
  }
  return edit
}
