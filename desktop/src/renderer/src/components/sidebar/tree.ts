// The sidebar's sessions as a tree: a subagent's session sits under the
// session that spawned it. The nesting itself is the rule the web console
// follows (`@/lib/session-tree`); this is how the sidebar's own rows, view
// menu, marks and search feed it. Pure, apart from the context the rows read.

import { createContext } from 'react'
import { sessionProjectId } from '@/views/projects/logic'
import { filterSessions } from '@/views/sessions/logic'
import {
  sessionParent,
  sessionRowLabel,
  type ListedSession,
} from '@/lib/session-panel/session-rows'
import {
  buildSessionTree,
  compareSpawned,
  filterSessionTree,
  pruneSessionTree,
  type TreeAccess,
  type TreeNode,
} from '@/lib/session-tree'
import type { SessionMarks } from '~/stores/session-marks'
import { isPinned, type SessionRow } from '~/stores/sessions'
import { matchesView, orderRows, type SessionView } from './logic'

export type SessionNode = TreeNode<SessionRow>

/** Each step of nesting moves a row this far in (px). */
export const TREE_INDENT = 12

const listed = (row: SessionRow) => row.raw as ListedSession

/**
 * A subagent's session: its row names the session that spawned it. So
 * wherever the row is drawn (under its parent, under Pinned, in another
 * project's folder, or alone when the parent is not loaded), it reads as one.
 */
export function isSubagentRow(row: SessionRow): boolean {
  return sessionParent(listed(row)) !== null
}

/**
 * What a subagent's row is called: the subagent's label, by the rule the Session
 * tab names it with; the row's own title when the gateway's row gives none.
 */
export function childLabel(row: SessionRow): string {
  return sessionRowLabel(listed(row)) ?? row.title
}

/**
 * How the tree reads a sidebar row. A child the user pinned, or filed in a
 * project other than its parent's, is shown where they put it and not under
 * the parent: nothing is drawn in two places because of the tree.
 */
export function sessionTreeAccess(liveIds: ReadonlySet<string>): TreeAccess<SessionRow> {
  return {
    key: (row) => row.key,
    parent: (row) => sessionParent(listed(row)),
    running: (row) => row.live || liveIds.has(row.key),
    // The view menu orders the sessions; a session's subagents keep the
    // order they were spawned in, the Session tab's.
    compareChildren: (a, b) => compareSpawned(listed(a), listed(b)),
    linked: (child, parent) => {
      if (isPinned(child)) return false
      const project = sessionProjectId(child.raw)
      return !project || project === sessionProjectId(parent.raw)
    },
  }
}

/** The search: what the flat list matched, and a subagent's label, which is what its row shows. */
export function matchesQuery(row: SessionRow, query: string): boolean {
  if (filterSessions([row.raw], query).length > 0) return true
  if (!isSubagentRow(row)) return false
  return (sessionRowLabel(listed(row)) ?? '').toLowerCase().includes(query.trim().toLowerCase())
}

/** Whether any of these rows, or any row under them, is among `keys`. */
export function treeHolds(nodes: readonly SessionNode[], keys: ReadonlySet<string>): boolean {
  return nodes.some((node) => keys.has(node.row.key) || treeHolds(node.children, keys))
}

function size(nodes: readonly SessionNode[]): number {
  return nodes.reduce((n, node) => n + 1 + size(node.children), 0)
}

export interface SidebarTree {
  /** Every loaded row, nested: where a session's ancestors are read from. */
  full: SessionNode[]
  /** What the view menu and the search leave, in the view's order. */
  shown: SessionNode[]
  /** How many rows the view's filters leave, before the search. */
  narrowed: number
  /**
   * Parents held open: one kept only to carry a match, and, while
   * searching, every parent of a match.
   */
  forced: ReadonlySet<string>
}

/**
 * The rows nested, then narrowed. An archived session goes with everything
 * under it. A row the filters or the search let through stays under its
 * parent, which is kept to carry it even when it does not match itself.
 */
export function buildSidebarTree(
  rows: SessionRow[],
  view: SessionView,
  marks: Pick<SessionMarks, 'archived' | 'unread'>,
  liveIds: ReadonlySet<string>,
  query: string,
): SidebarTree {
  const access = sessionTreeAccess(liveIds)
  const full = buildSessionTree(orderRows(rows, view, marks), access)
  const kept = view.archived
    ? full
    : pruneSessionTree(full, (row) => marks.archived.has(row.key), access)
  const inView = (row: SessionRow) => matchesView(row, view, liveIds.has(row.key))
  const filtering = view.status !== 'all' || view.agent !== null || view.project !== null
  const narrowed = filtering ? filterSessionTree(kept, inView, access) : kept
  const q = query.trim()
  const shown = q
    ? filterSessionTree(narrowed, (row) => inView(row) && matchesQuery(row, q), access)
    : narrowed
  const forced = new Set<string>()
  const walk = (nodes: readonly SessionNode[]): void => {
    for (const node of nodes) {
      if (node.children.length === 0) continue
      if (q || (filtering && !inView(node.row))) forced.add(node.row.key)
      walk(node.children)
    }
  }
  walk(shown)
  return { full, shown, narrowed: size(narrowed), forced }
}

/** What a row needs to know about the tree it is drawn in. */
export interface SidebarTreeContextValue {
  byKey: ReadonlyMap<string, SessionNode>
  forced: ReadonlySet<string>
}

/** Absent outside the sidebar's list: a row drawn alone is a plain row. */
export const SidebarTreeContext = createContext<SidebarTreeContextValue | null>(null)
