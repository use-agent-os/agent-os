import { describe, expect, it } from 'vitest'
import { childFromSessionRow, childrenFromSessionList } from './session-panel/children'
import { sessionRowLabel, type ListedSession } from './session-panel/session-rows'
import {
  buildSessionTree,
  compareSpawned,
  filterSessionTree,
  flattenSessionTree,
  indexSessionTree,
  LISTED_SESSION_ACCESS,
  nestSessions,
  pruneSessionTree,
  sessionAncestors,
  type TreeAccess,
  type TreeNode,
} from './session-tree'

const NOW = new Date(2026, 10, 9, 15, 0, 0).getTime()
const MINUTE = 60_000

function row(key: string, extra: Partial<ListedSession> = {}): ListedSession {
  return { key, updated_at: NOW - 60 * MINUTE, ...extra }
}

const RUNNING = { active_task: { status: 'running' } }

/** The tree as text: one key per node, children in brackets. */
function shape(nodes: readonly TreeNode<{ key: string }>[]): string {
  return nodes
    .map((n) => (n.children.length ? `${n.row.key}[${shape(n.children)}]` : n.row.key))
    .join(' ')
}

function size(nodes: readonly TreeNode<unknown>[]): number {
  return nodes.reduce((n, node) => n + 1 + size(node.children), 0)
}

describe('nesting', () => {
  it('nests children and grandchildren under the session that spawned them', () => {
    const tree = nestSessions([
      row('A'),
      row('B', { parentSessionKey: 'A' }),
      row('C', { parent_session_key: 'B' }),
      row('D'),
    ])
    expect(shape(tree)).toBe('A[B[C]] D')
  })

  it('counts descendants at every depth', () => {
    const [a] = nestSessions([
      row('A'),
      row('B', { parentSessionKey: 'A' }),
      row('C', { parentSessionKey: 'A' }),
      row('D', { parentSessionKey: 'B' }),
      row('E', { parentSessionKey: 'D' }),
    ])
    expect(a!.childCount).toBe(4)
    const b = a!.children.find((c) => c.row.key === 'B')!
    expect(b.childCount).toBe(2)
    expect(b.children[0]!.childCount).toBe(1)
  })

  it('rolls a running descendant up to every ancestor, and only to them', () => {
    const tree = nestSessions([
      row('A'),
      row('B', { parentSessionKey: 'A' }),
      row('C', { parentSessionKey: 'B', ...RUNNING }),
      row('D', { ...RUNNING }),
      row('E', { parentSessionKey: 'D' }),
    ])
    const { byKey } = indexSessionTree(tree, (r) => r.key)
    expect(byKey.get('A')!.childRunning).toBe(true)
    expect(byKey.get('B')!.childRunning).toBe(true)
    // Running itself is not "a child is running".
    expect(byKey.get('C')!.childRunning).toBe(false)
    expect(byKey.get('D')!.childRunning).toBe(false)
  })

  it('counts a queued child as running', () => {
    const [a] = nestSessions([
      row('A'),
      row('B', { parentSessionKey: 'A', active_task: { status: 'queued' } }),
    ])
    expect(a!.childRunning).toBe(true)
  })

  it('keeps an orphan at the top level: its parent is outside the loaded rows', () => {
    const tree = nestSessions([row('A'), row('B', { parentSessionKey: 'not-loaded' })])
    expect(shape(tree)).toBe('A B')
  })

  it('treats a row that names itself as a root', () => {
    const tree = nestSessions([row('A', { parentSessionKey: 'A' })])
    expect(shape(tree)).toBe('A')
    expect(tree[0]!.childCount).toBe(0)
  })

  it('survives parent cycles: every row once, none lost', () => {
    const two = nestSessions([
      row('X', { parentSessionKey: 'Y' }),
      row('Y', { parentSessionKey: 'X' }),
    ])
    expect(size(two)).toBe(2)
    const three = nestSessions([
      row('P', { parentSessionKey: 'R' }),
      row('Q', { parentSessionKey: 'P' }),
      row('R', { parentSessionKey: 'Q' }),
      row('S', { parentSessionKey: 'R' }),
    ])
    expect(size(three)).toBe(4)
    const keys: string[] = []
    const walk = (nodes: typeof three): void =>
      nodes.forEach((n) => {
        keys.push(n.row.key)
        walk(n.children)
      })
    walk(three)
    expect(keys.sort()).toEqual(['P', 'Q', 'R', 'S'])
  })

  it('orders roots newest first, equal ones as given', () => {
    const tree = nestSessions([
      row('old', { updated_at: NOW - 90 * MINUTE }),
      row('tie1', { updated_at: NOW - 20 * MINUTE }),
      row('new', { updated_at: NOW - 5 * MINUTE }),
      row('tie2', { updated_at: NOW - 20 * MINUTE }),
    ])
    expect(shape(tree)).toBe('new tie1 tie2 old')
  })

  it('orders a parent’s children as they were spawned, not by what moved last', () => {
    const spawned = (key: string, parent: string, createdAgo: number, updatedAgo: number) =>
      row(key, {
        parentSessionKey: parent,
        created_at: NOW - createdAgo * MINUTE,
        updated_at: NOW - updatedAgo * MINUTE,
      })
    const rows = [
      row('p', { updated_at: NOW }),
      // Listed newest first, as the gateway does: the reverse of spawn order here.
      spawned('third', 'p', 10, 1),
      spawned('second', 'p', 20, 5),
      spawned('first', 'p', 30, 9),
      spawned('g2', 'second', 12, 2),
      spawned('g1', 'second', 15, 3),
    ]
    expect(shape(nestSessions(rows))).toBe('p[first second[g1 g2] third]')
    // The first one working again does not move it.
    const busy = rows.map((r) => (r.key === 'first' ? { ...r, updated_at: NOW } : r))
    expect(shape(nestSessions(busy))).toBe('p[first second[g1 g2] third]')
    // The order the Session tab lists the same rows in.
    expect(nestSessions(rows)[0]!.children.map((n) => n.row.key)).toEqual(
      childrenFromSessionList(rows, 'p').map((c) => c.key),
    )
  })

  it('breaks a tie in spawn time by key, and reads seconds as well as milliseconds', () => {
    const at = (key: string, created_at: unknown) => row(key, { parentSessionKey: 'p', created_at })
    const tree = nestSessions([
      row('p'),
      at('b', NOW),
      at('a', NOW),
      at('secs', Math.floor(NOW / 1000) - 60),
      at('none', undefined),
    ])
    // A row that does not say when it was created sorts first, as the gateway's 0 does.
    expect(shape(tree)).toBe('p[none secs a b]')
    expect(compareSpawned(row('x', { created_at: 5 }), row('x', { created_at: 5 }))).toBe(0)
  })

  it('gives the same tree for the same rows, whatever order they arrive in', () => {
    const rows = [
      row('A', { updated_at: NOW - 1 * MINUTE }),
      row('B', { parentSessionKey: 'A', updated_at: NOW - 2 * MINUTE }),
      row('C', { parentSessionKey: 'A', updated_at: NOW - 3 * MINUTE }),
      row('D', { parentSessionKey: 'C', updated_at: NOW - 4 * MINUTE }),
      row('E', { updated_at: NOW - 5 * MINUTE }),
    ]
    const expected = shape(nestSessions(rows))
    expect(expected).toBe('A[B C[D]] E')
    expect(shape(nestSessions([...rows].reverse()))).toBe(expected)
    // A child listed before its parent nests all the same.
    expect(shape(nestSessions([rows[3]!, rows[1]!, rows[4]!, rows[2]!, rows[0]!]))).toBe(expected)
  })

  it('leaves rows without a parent link flat', () => {
    const tree = nestSessions([row('A'), row('B'), row('C')])
    expect(tree.every((n) => n.children.length === 0 && n.childCount === 0)).toBe(true)
    expect(tree).toHaveLength(3)
  })
})

describe('a list with rows of its own', () => {
  interface Item {
    id: string
    up: string | null
    busy?: boolean
    loose?: boolean
  }
  const access: TreeAccess<Item> = {
    key: (r) => r.id,
    parent: (r) => r.up,
    running: (r) => r.busy === true,
    linked: (child) => !child.loose,
  }
  const view = (nodes: readonly TreeNode<Item>[]) =>
    shape(
      nodes.map(function wrap(n): TreeNode<{ key: string }> {
        return { ...n, row: { key: n.row.id }, children: n.children.map(wrap) }
      }),
    )

  it('keeps the order given when the list sorts its own rows', () => {
    const tree = buildSessionTree<Item>(
      [
        { id: 'z', up: null },
        { id: 'k2', up: 'z' },
        { id: 'a', up: null },
        { id: 'k1', up: 'z' },
      ],
      access,
    )
    expect(view(tree)).toBe('z[k2 k1] a')
  })

  it('orders the children by the list’s own rule for them, the roots as given', () => {
    const tree = buildSessionTree<Item>(
      [
        { id: 'z', up: null },
        { id: 'k2', up: 'z' },
        { id: 'a', up: null },
        { id: 'k1', up: 'z' },
        { id: 'k0', up: 'k2' },
        { id: 'k9', up: 'k2' },
      ],
      { ...access, compareChildren: (x, y) => x.id.localeCompare(y.id) },
    )
    expect(view(tree)).toBe('z[k1 k2[k0 k9]] a')
  })

  it('lets the list keep a child out from under its parent', () => {
    const tree = buildSessionTree<Item>(
      [
        { id: 'p', up: null },
        { id: 'in', up: 'p' },
        { id: 'out', up: 'p', loose: true, busy: true },
      ],
      access,
    )
    expect(view(tree)).toBe('p[in] out')
    expect(tree[0]!.childCount).toBe(1)
    expect(tree[0]!.childRunning).toBe(false)
  })
})

describe('filtering', () => {
  const rows = [
    row('A', { updated_at: NOW - 1 * MINUTE }),
    row('B', { parentSessionKey: 'A', updated_at: NOW - 2 * MINUTE }),
    row('C', { parentSessionKey: 'A', updated_at: NOW - 3 * MINUTE, ...RUNNING }),
    row('D', { parentSessionKey: 'B', updated_at: NOW - 4 * MINUTE }),
    row('E', { updated_at: NOW - 5 * MINUTE }),
  ]
  const tree = nestSessions(rows)

  it('keeps a matching child under its parent, the parent kept to carry it', () => {
    const kept = filterSessionTree(tree, (r) => r.key === 'D', LISTED_SESSION_ACCESS)
    expect(shape(kept)).toBe('A[B[D]]')
    expect(kept[0]!.childCount).toBe(2)
    // C is filtered out, so nothing shown under A is running.
    expect(kept[0]!.childRunning).toBe(false)
  })

  it('drops the children that do not match from a parent that does', () => {
    const kept = filterSessionTree(tree, (r) => r.key === 'A', LISTED_SESSION_ACCESS)
    expect(shape(kept)).toBe('A')
    expect(kept[0]!.childCount).toBe(0)
  })

  it('leaves the tree it was given untouched', () => {
    filterSessionTree(tree, (r) => r.key === 'E', LISTED_SESSION_ACCESS)
    expect(shape(tree)).toBe('A[B[D] C] E')
    expect(tree[0]!.childCount).toBe(3)
  })

  it('prunes a row with everything under it', () => {
    const left = pruneSessionTree(tree, (r) => r.key === 'B', LISTED_SESSION_ACCESS)
    expect(shape(left)).toBe('A[C] E')
    expect(left[0]!.childCount).toBe(1)
    expect(left[0]!.childRunning).toBe(true)
    expect(shape(pruneSessionTree(tree, (r) => r.key === 'A', LISTED_SESSION_ACCESS))).toBe('E')
  })
})

describe('walking the tree', () => {
  const tree = nestSessions([
    row('A', { updated_at: NOW - 1 * MINUTE }),
    row('B', { parentSessionKey: 'A', updated_at: NOW - 2 * MINUTE }),
    row('C', { parentSessionKey: 'B', updated_at: NOW - 3 * MINUTE }),
    row('D', { updated_at: NOW - 4 * MINUTE }),
  ])
  const { parentOf } = indexSessionTree(tree, (r) => r.key)

  it('names the ancestors of a session, nearest first', () => {
    expect(sessionAncestors(parentOf, 'C')).toEqual(['B', 'A'])
    expect(sessionAncestors(parentOf, 'A')).toEqual([])
    expect(sessionAncestors(parentOf, 'unknown')).toEqual([])
  })

  it('does not loop on a parent map that cycles', () => {
    const loop = new Map([
      ['x', 'y'],
      ['y', 'x'],
    ])
    expect(sessionAncestors(loop, 'x')).toEqual(['y', 'x'])
  })

  it('lists the rows as drawn: children only under an open parent', () => {
    const drawn = (open: string[]) =>
      flattenSessionTree(tree, (r) => open.includes(r.key))
        .map((s) => `${s.row.key}@${s.depth}`)
        .join(' ')
    expect(drawn([])).toBe('A@0 D@0')
    expect(drawn(['A'])).toBe('A@0 B@1 D@0')
    expect(drawn(['A', 'B'])).toBe('A@0 B@1 C@2 D@0')
    // An open child under a closed parent stays hidden.
    expect(drawn(['B'])).toBe('A@0 D@0')
  })
})

describe('a nested row’s label', () => {
  const key = 'agent:main:subagent:7f3a'

  it('is the session name, else the task’s first line, else the origin’s label', () => {
    expect(sessionRowLabel({ key, display_name: ' Compare prices ' })).toBe('Compare prices')
    expect(
      sessionRowLabel({ key, origin: { task: '\n  Read the   changelog\nthen report' } }),
    ).toBe('Read the changelog')
    expect(sessionRowLabel({ key, origin: { label: 'researcher' } })).toBe('researcher')
  })

  it('is none when the row says nothing, so a list keeps its own title', () => {
    expect(sessionRowLabel({ key })).toBeNull()
    expect(sessionRowLabel({ key, origin: { task: '   ' } })).toBeNull()
    expect(sessionRowLabel({ key, origin: 'not an object' })).toBeNull()
  })

  it('is cut at 80 characters and carries no bidi controls', () => {
    const long = sessionRowLabel({ key, origin: { task: 'x'.repeat(200) } })!
    expect(long).toHaveLength(80)
    expect(long.endsWith('…')).toBe(true)
    expect(sessionRowLabel({ key, display_name: 'invoice‮fdp.exe' })).toBe('invoicefdp.exe')
  })

  it('is the label the Session tab shows for the same row', () => {
    const rows: ListedSession[] = [
      { key, display_name: 'Named' },
      { key, origin: { task: 'Summarise the thread\nwith quotes' } },
      { key, origin: { label: 'fallback label' } },
    ]
    for (const r of rows) expect(sessionRowLabel(r)).toBe(childFromSessionRow(r).label)
    // With nothing to go on the tab shows the key; the list keeps its title.
    expect(childFromSessionRow({ key }).label).toBe('subagent · 7f3a')
  })
})
