// Pure Sessions-list derivations (overhaul-control-ui D6, shell spec "Session
// list rows", "Child sessions nest", "Session grouping", "Session filters",
// "Pinned sessions"). Rendering and RPC live in SessionList.tsx.
import type { RawSession } from '@/views/sessions/logic'
import type { SessionFilters } from './session-filters'
import {
  keyLabel,
  sessionAgent,
  sessionIsRunning,
  sessionParent,
  sessionRowLabel,
  sessionUpdatedMs,
} from '@/lib/session-panel/session-rows'
import type { TreeNode } from '@/lib/session-tree'

export { NO_FILTERS, hasActiveFilters, type SessionFilters } from './session-filters'
// Shared with the desktop app's Session tab, which reads the same rows.
export { keyLabel, sessionAgent, sessionParent }
export { sessionIsRunning, sessionUpdatedMs }

export interface SessionRow extends RawSession {
  key: string
  channel?: string | null
  last_channel?: string | null
  lastChannel?: string | null
  parent_session_key?: string | null
  parentSessionKey?: string | null
  updatedAt?: string | number
  /** Set on a row this tab created that the gateway has not listed yet. */
  provisional?: boolean
}

// ── Row fields ───────────────────────────────────────────────────────────────

/** Title precedence: display name, then derived title, then the key label. */
export function sessionTitle(row: SessionRow): string {
  const display = String(row.display_name || row.displayName || '').trim()
  if (display) return display
  const derived = String(row.derived_title || row.derivedTitle || '').trim()
  if (derived) return derived
  return keyLabel(row.key)
}

/** The source channel: the row's channel, else the key's channel segment. */
export function sessionChannel(row: SessionRow): string {
  const explicit = row.channel || row.last_channel || row.lastChannel
  if (explicit) return String(explicit).toLowerCase()
  const parts = row.key.split(':')
  const segment = parts[0] === 'agent' ? parts[2] : parts[0]
  return (segment || 'webchat').toLowerCase()
}

export function sessionProject(row: SessionRow): string | null {
  const project = row.project_id ?? row.projectId
  return project ? String(project) : null
}

// ── Filters ──────────────────────────────────────────────────────────────────

export function matchesFilters(row: SessionRow, filters: SessionFilters): boolean {
  const q = filters.text.trim().toLowerCase()
  if (q) {
    const haystack = [
      sessionTitle(row),
      String(row.derived_title || row.derivedTitle || ''),
      row.key,
      // A nested row is shown by its label, so the label is searchable too.
      (sessionParent(row) && sessionRowLabel(row)) || '',
    ]
    if (!haystack.some((value) => value.toLowerCase().includes(q))) return false
  }
  if (filters.agent && sessionAgent(row) !== filters.agent) return false
  if (filters.channel && sessionChannel(row) !== filters.channel) return false
  if (filters.project && sessionProject(row) !== filters.project) return false
  return true
}

// ── Nesting ──────────────────────────────────────────────────────────────────

// The nesting itself is `nestSessions` in `@/lib/session-tree`, shared with the
// desktop app's sidebar; the list component imports it, so it loads with the list.
export type SessionNode = TreeNode<SessionRow>

// ── Pins ─────────────────────────────────────────────────────────────────────
//
// Which sessions are pinned is the gateway's (`sessions.pin`, the row's
// `pinned`), so the desktop app, the CLI and the agent's `session_pin` tool
// all see the same set. This browser keeps only the order the user arranged
// them in, under the key that used to hold the pins themselves.

export const PINS_KEY = 'agentos.ui.pinnedSessions'
/** Set once this browser's pre-gateway pins have been handed over. */
export const PINS_ADOPTED_KEY = 'agentos.ui.pinnedSessions.adopted'

export function sessionPinned(row: SessionRow): boolean {
  return row.pinned === true
}

function sessionPinnedMs(row: SessionRow): number {
  const raw = row.pinned_at ?? row.pinnedAt
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : 0
}

/**
 * The pinned keys in display order: the ones this browser has arranged, in
 * that order, then any pinned elsewhere since (another client, the agent),
 * oldest pin first. A stored key the gateway no longer has pinned is skipped.
 */
export function orderPins(rows: readonly SessionRow[], order: readonly string[]): string[] {
  const pinned = new Map(rows.filter(sessionPinned).map((row) => [row.key, row]))
  const arranged = [...new Set(order)].filter((key) => pinned.has(key))
  const seen = new Set(arranged)
  const rest = [...pinned.values()]
    .filter((row) => !seen.has(row.key))
    .sort((a, b) => sessionPinnedMs(a) - sessionPinnedMs(b) || a.key.localeCompare(b.key))
    .map((row) => row.key)
  return [...arranged, ...rest]
}

export function togglePin(pins: readonly string[], key: string): string[] {
  return pins.includes(key) ? pins.filter((k) => k !== key) : [...pins, key]
}

/** Move a pinned key by `delta` places (keyboard reordering). */
export function movePin(pins: readonly string[], key: string, delta: number): string[] {
  const from = pins.indexOf(key)
  if (from < 0) return [...pins]
  const to = Math.max(0, Math.min(pins.length - 1, from + delta))
  return reorderPins(pins, from, to)
}

/** Move the pin at `from` to index `to` (drag reordering). */
export function reorderPins(pins: readonly string[], from: number, to: number): string[] {
  const next = [...pins]
  const [moved] = next.splice(from, 1)
  if (moved === undefined) return [...pins]
  next.splice(Math.max(0, Math.min(next.length, to)), 0, moved)
  return next
}

export function parsePins(raw: string | null): string[] {
  if (!raw) return []
  try {
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed.filter((k): k is string => typeof k === 'string') : []
  } catch {
    return []
  }
}

// ── Grouping ─────────────────────────────────────────────────────────────────

export type SessionGrouping = 'date' | 'project'
export const GROUPING_KEY = 'agentos.ui.sessionGrouping'

export type SectionId = 'pinned' | 'today' | 'yesterday' | 'previous7' | 'older' | 'no-project'

export interface SessionSection {
  /** A fixed section id, or `project:<id>`. */
  id: SectionId | `project:${string}`
  /** Project name for project sections; fixed sections are labelled by id. */
  label?: string
  nodes: SessionNode[]
}

const DAY_MS = 86_400_000

function startOfDay(ms: number): number {
  const d = new Date(ms)
  d.setHours(0, 0, 0, 0)
  return d.getTime()
}

export function dateBucket(updatedMs: number, now: number): SectionId {
  const today = startOfDay(now)
  if (updatedMs >= today) return 'today'
  if (updatedMs >= today - DAY_MS) return 'yesterday'
  if (updatedMs >= today - 7 * DAY_MS) return 'previous7'
  return 'older'
}

export interface GroupOptions {
  grouping: SessionGrouping
  pins: readonly string[]
  /** Project id -> name, for project sections. */
  projects?: ReadonlyMap<string, string>
  now?: number
}

/**
 * Sections in display order, empty ones dropped. Pinned roots come first in
 * the user's order (pins naming a missing session are skipped, not removed);
 * every other root lands in exactly one section.
 */
export function groupSessions(
  nodes: readonly SessionNode[],
  options: GroupOptions,
): SessionSection[] {
  const now = options.now ?? Date.now()
  const byKey = new Map(nodes.map((n) => [n.row.key, n]))
  const pinned = options.pins.map((k) => byKey.get(k)).filter((n): n is SessionNode => !!n)
  const pinnedKeys = new Set(pinned.map((n) => n.row.key))
  const rest = nodes.filter((n) => !pinnedKeys.has(n.row.key))
  const sections: SessionSection[] = [{ id: 'pinned', nodes: pinned }]

  if (options.grouping === 'date') {
    const buckets: Record<string, SessionNode[]> = {
      today: [],
      yesterday: [],
      previous7: [],
      older: [],
    }
    for (const node of rest) buckets[dateBucket(sessionUpdatedMs(node.row), now)]!.push(node)
    for (const id of ['today', 'yesterday', 'previous7', 'older'] as const) {
      sections.push({ id, nodes: buckets[id]! })
    }
  } else {
    const byProject = new Map<string, SessionNode[]>()
    const none: SessionNode[] = []
    for (const node of rest) {
      const project = sessionProject(node.row)
      if (!project) none.push(node)
      else byProject.set(project, [...(byProject.get(project) ?? []), node])
    }
    const name = (id: string) => options.projects?.get(id) ?? id
    const projectIds = [...byProject.keys()].sort((a, b) => name(a).localeCompare(name(b)))
    for (const id of projectIds) {
      sections.push({ id: `project:${id}`, label: name(id), nodes: byProject.get(id)! })
    }
    sections.push({ id: 'no-project', nodes: none })
  }
  return sections.filter((s) => s.nodes.length > 0)
}

/** Distinct values for the filter menu, from the loaded rows. */
export function filterOptions(rows: readonly SessionRow[]): {
  agents: string[]
  channels: string[]
  projects: string[]
} {
  const agents = new Set<string>()
  const channels = new Set<string>()
  const projects = new Set<string>()
  for (const row of rows) {
    const agent = sessionAgent(row)
    if (agent) agents.add(agent)
    channels.add(sessionChannel(row))
    const project = sessionProject(row)
    if (project) projects.add(project)
  }
  const sorted = (s: Set<string>) => [...s].sort()
  return { agents: sorted(agents), channels: sorted(channels), projects: sorted(projects) }
}
