// Child (subagent) sessions as a tree under the session that spawned them:
// the one rule both session lists follow (the web console's rail and the
// desktop app's sidebar, each with its own rows and components). Driven by
// the parent link a `sessions.list` row carries. Pure.
import {
  sessionIsRunning,
  sessionParent,
  sessionUpdatedMs,
  type ListedSession,
} from './session-panel/session-rows'

export interface TreeNode<T> {
  row: T
  children: TreeNode<T>[]
  /** Descendants, at any depth. */
  childCount: number
  /** Whether any descendant is running. */
  childRunning: boolean
}

/** How a list reads its own rows. */
export interface TreeAccess<T> {
  key(row: T): string
  /** The key of the session that spawned this one, if the row names it. */
  parent(row: T): string | null
  running(row: T): boolean
  /** Order of the roots; without it they keep the order given. */
  compare?(a: T, b: T): number
  /** Order of a parent's children, when it is not the roots' order. */
  compareChildren?(a: T, b: T): number
  /** A list may keep a child out from under its parent (the desktop: one pinned, or filed elsewhere). */
  linked?(child: T, parent: T): boolean
}

function recount<T>(node: TreeNode<T>, access: TreeAccess<T>): void {
  node.childCount = node.children.reduce((n, c) => n + 1 + c.childCount, 0)
  node.childRunning = node.children.some((c) => access.running(c.row) || c.childRunning)
}

/**
 * Nest each row under its listed parent. A row is a root when it names no
 * parent, names itself, names a parent that is not among `rows` (outside the
 * loaded window), or would close a cycle. Every row lands in the tree exactly
 * once; equal siblings keep the order they were given in. Roots and children
 * can be ordered differently: a list sorts its roots as its view says, and
 * its children the way the Session tab lists them.
 */
export function buildSessionTree<T>(rows: readonly T[], access: TreeAccess<T>): TreeNode<T>[] {
  const byKey = new Map<string, TreeNode<T>>()
  for (const row of rows) {
    byKey.set(access.key(row), { row, children: [], childCount: 0, childRunning: false })
  }
  /** Guards parent cycles: is `node` an ancestor of `candidate`? */
  const isAncestor = (node: TreeNode<T>, candidate: TreeNode<T>): boolean => {
    let current: TreeNode<T> | undefined = candidate
    const seen = new Set<string>()
    while (current) {
      if (current === node) return true
      const key = access.key(current.row)
      if (seen.has(key)) return true
      seen.add(key)
      const parentKey = access.parent(current.row)
      current = parentKey ? byKey.get(parentKey) : undefined
    }
    return false
  }
  const roots: TreeNode<T>[] = []
  for (const node of byKey.values()) {
    const parentKey = access.parent(node.row)
    const parent =
      parentKey && parentKey !== access.key(node.row) ? byKey.get(parentKey) : undefined
    if (parent && !isAncestor(node, parent) && (access.linked?.(node.row, parent.row) ?? true)) {
      parent.children.push(node)
    } else roots.push(node)
  }
  const onRows = (compare?: (a: T, b: T) => number) =>
    compare ? (a: TreeNode<T>, b: TreeNode<T>): number => compare(a.row, b.row) : null
  const byOrder = onRows(access.compare)
  const byChildOrder = onRows(access.compareChildren) ?? byOrder
  const finish = (node: TreeNode<T>): void => {
    if (byChildOrder) node.children.sort(byChildOrder)
    for (const child of node.children) finish(child)
    recount(node, access)
  }
  for (const root of roots) finish(root)
  return byOrder ? roots.sort(byOrder) : roots
}

/**
 * The tree with only what `keep` lets through, and the ancestors that lead
 * to it: a kept child stays under its parent even when the parent itself is
 * not kept. Counts are of what is left.
 */
export function filterSessionTree<T>(
  nodes: readonly TreeNode<T>[],
  keep: (row: T) => boolean,
  access: TreeAccess<T>,
): TreeNode<T>[] {
  const out: TreeNode<T>[] = []
  for (const node of nodes) {
    const children = filterSessionTree(node.children, keep, access)
    if (children.length === 0 && !keep(node.row)) continue
    const next = { ...node, children }
    recount(next, access)
    out.push(next)
  }
  return out
}

/** The tree without the rows `drop` names, each with everything under it. */
export function pruneSessionTree<T>(
  nodes: readonly TreeNode<T>[],
  drop: (row: T) => boolean,
  access: TreeAccess<T>,
): TreeNode<T>[] {
  const out: TreeNode<T>[] = []
  for (const node of nodes) {
    if (drop(node.row)) continue
    const next = { ...node, children: pruneSessionTree(node.children, drop, access) }
    recount(next, access)
    out.push(next)
  }
  return out
}

/** Every node of the tree by key, and each nested one's parent key. */
export function indexSessionTree<T>(
  nodes: readonly TreeNode<T>[],
  key: (row: T) => string,
): { byKey: Map<string, TreeNode<T>>; parentOf: Map<string, string> } {
  const byKey = new Map<string, TreeNode<T>>()
  const parentOf = new Map<string, string>()
  const walk = (list: readonly TreeNode<T>[], parent: string | null): void => {
    for (const node of list) {
      const k = key(node.row)
      byKey.set(k, node)
      if (parent !== null) parentOf.set(k, parent)
      walk(node.children, k)
    }
  }
  walk(nodes, null)
  return { byKey, parentOf }
}

/** The keys above `key` in the tree, nearest first; none for a root or an unknown key. */
export function sessionAncestors(parentOf: ReadonlyMap<string, string>, key: string): string[] {
  const out: string[] = []
  let current = parentOf.get(key)
  while (current !== undefined && !out.includes(current)) {
    out.push(current)
    current = parentOf.get(current)
  }
  return out
}

/** The rows as drawn, top to bottom: each node, then its children when it is open. */
export function flattenSessionTree<T>(
  nodes: readonly TreeNode<T>[],
  isOpen: (row: T) => boolean,
  depth = 0,
): { row: T; depth: number }[] {
  return nodes.flatMap((node) => [
    { row: node.row, depth },
    ...(node.children.length > 0 && isOpen(node.row)
      ? flattenSessionTree(node.children, isOpen, depth + 1)
      : []),
  ])
}

// ── `sessions.list` rows ─────────────────────────────────────────────────────

/** When the session was created, in epoch ms (rows carry seconds or ms); 0 when the row does not say. */
function sessionCreatedMs(row: ListedSession): number {
  const raw = Number(row.created_at ?? row.createdAt)
  if (!Number.isFinite(raw) || raw <= 0) return 0
  return raw < 10_000_000_000 ? raw * 1000 : raw
}

/**
 * Spawn order: oldest first, then by key. The order `sessions.children`
 * answers in, so a session's subagents read the same in a session list as
 * in its Session tab.
 */
export function compareSpawned(a: ListedSession, b: ListedSession): number {
  return sessionCreatedMs(a) - sessionCreatedMs(b) || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0)
}

/** How the tree reads a `sessions.list` row: roots newest first, children in spawn order. */
export const LISTED_SESSION_ACCESS: TreeAccess<ListedSession> = {
  key: (row) => row.key,
  parent: sessionParent,
  running: sessionIsRunning,
  compare: (a, b) => sessionUpdatedMs(b) - sessionUpdatedMs(a),
  compareChildren: compareSpawned,
}

/** Nest each row under its listed parent; rows without one are roots. */
export function nestSessions<R extends ListedSession>(rows: readonly R[]): TreeNode<R>[] {
  return buildSessionTree(rows, LISTED_SESSION_ACCESS as TreeAccess<R>)
}
