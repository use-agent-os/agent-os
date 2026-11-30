import { describe, expect, it } from 'vitest'
import { childFromSessionRow } from '@/lib/session-panel/children'
import type { ListedSession } from '@/lib/session-panel/session-rows'
import type { SessionRow } from '~/stores/sessions'
import { DEFAULT_VIEW, type SessionView } from './logic'
import { buildSidebarTree, childLabel, matchesQuery, type SessionNode } from './tree'

const NOW = Date.parse('2026-09-12T12:00:00')
const MIN = 60_000

function row(
  key: string,
  raw: Record<string, unknown> = {},
  extra: Partial<SessionRow> = {},
): SessionRow {
  return {
    key,
    title: extra.title ?? `Chat ${key}`,
    updatedAt: extra.updatedAt ?? NOW,
    live: extra.live ?? false,
    raw: { key, ...raw },
  }
}

const child = (key: string, parent: string, raw: Record<string, unknown> = {}, extra = {}) =>
  row(key, { parent_session_key: parent, ...raw }, extra)

/** The tree as text: one key per node, children in brackets. */
function shape(nodes: readonly SessionNode[]): string {
  return nodes
    .map((n) => (n.children.length ? `${n.row.key}[${shape(n.children)}]` : n.row.key))
    .join(' ')
}

const NONE = { archived: new Set<string>(), unread: new Set<string>() }

function build(
  rows: SessionRow[],
  {
    view = {},
    archived = [],
    live = [],
    query = '',
  }: { view?: Partial<SessionView>; archived?: string[]; live?: string[]; query?: string } = {},
) {
  return buildSidebarTree(
    rows,
    { ...DEFAULT_VIEW, ...view },
    { ...NONE, archived: new Set(archived) },
    new Set(live),
    query,
  )
}

describe('the sidebar as a tree', () => {
  it('nests a subagent under the session that spawned it, grandchildren too', () => {
    const tree = build([
      row('p', {}, { updatedAt: NOW }),
      child('c1', 'p', {}, { updatedAt: NOW - MIN }),
      child('g1', 'c1', {}, { updatedAt: NOW - 2 * MIN }),
      row('q', {}, { updatedAt: NOW - 3 * MIN }),
    ])
    expect(shape(tree.shown)).toBe('p[c1[g1]] q')
    expect(tree.shown[0]!.childCount).toBe(2)
    expect(tree.forced.size).toBe(0)
  })

  it('stays flat, in the view’s order, when no row names a parent', () => {
    const rows = [
      row('a', {}, { updatedAt: NOW - 2 * MIN }),
      row('b', {}, { updatedAt: NOW }),
      row('c', {}, { updatedAt: NOW - MIN }),
    ]
    const tree = build(rows)
    expect(shape(tree.shown)).toBe('b c a')
    expect(tree.shown.every((n) => n.children.length === 0)).toBe(true)
    expect(shape(build(rows, { view: { ordering: 'oldest' } }).shown)).toBe('a c b')
  })

  it('keeps a child top-level when its parent is outside the loaded window', () => {
    expect(shape(build([row('a'), child('orphan', 'not-loaded')]).shown)).toBe('a orphan')
  })

  it('keeps a session’s subagents in spawn order, whatever the view menu sorts the sessions by', () => {
    const rows = [
      row('p', {}, { updatedAt: NOW - 2 * MIN, title: 'beta' }),
      row('q', {}, { updatedAt: NOW - MIN, title: 'gamma' }),
      // Spawned first, second, third; last active in another order, named in a third.
      child('s1', 'p', { created_at: NOW - 30 * MIN }, { updatedAt: NOW - 5 * MIN, title: 'mu' }),
      child('s2', 'p', { created_at: NOW - 20 * MIN }, { updatedAt: NOW - 9 * MIN, title: 'zeta' }),
      child('s3', 'p', { created_at: NOW - 10 * MIN }, { updatedAt: NOW - MIN, title: 'alpha' }),
    ]
    expect(shape(build(rows).shown)).toBe('q p[s1 s2 s3]')
    expect(shape(build(rows, { view: { ordering: 'oldest' } }).shown)).toBe('p[s1 s2 s3] q')
    expect(shape(build(rows, { view: { ordering: 'name' } }).shown)).toBe('p[s1 s2 s3] q')
    // Unread first is for the sessions too, not for the subagents under one.
    const inbox = buildSidebarTree(
      rows,
      { ...DEFAULT_VIEW, inbox: true },
      { archived: new Set(), unread: new Set(['p', 's3']) },
      new Set(),
      '',
    )
    expect(shape(inbox.shown)).toBe('p[s1 s2 s3] q')
  })

  it('rolls a running subagent up to its ancestors: the row’s own flag, or a turn seen locally', () => {
    const rows = [
      row('p'),
      child('c', 'p'),
      child('g', 'c', {}, { live: true }),
      row('q'),
      child('k', 'q'),
    ]
    const [p, q] = build(rows, { view: { ordering: 'name' } }).shown
    expect(p!.childRunning).toBe(true)
    expect(p!.children[0]!.childRunning).toBe(true)
    expect(q!.childRunning).toBe(false)
    const local = build(rows, { view: { ordering: 'name' }, live: ['k'] }).shown
    expect(local[1]!.childRunning).toBe(true)
  })

  it('shows a pinned subagent where pins go, not under its parent', () => {
    const tree = build([row('p'), child('c1', 'p'), child('c2', 'p', { pinned: true })], {
      view: { ordering: 'name' },
    })
    expect(shape(tree.shown)).toBe('c2 p[c1]')
    expect(tree.shown[1]!.childCount).toBe(1)
  })

  it('shows a subagent filed in another project there; one with no project stays with its parent', () => {
    const tree = build(
      [
        row('p', { project_id: 'p1' }),
        child('same', 'p', { project_id: 'p1' }),
        child('none', 'p'),
        child('moved', 'p', { project_id: 'p2' }),
      ],
      { view: { ordering: 'name' } },
    )
    expect(shape(tree.shown)).toBe('moved p[none same]')
  })

  it('takes an archived session out with everything under it', () => {
    const rows = [row('p'), child('c', 'p'), child('g', 'c'), row('q'), child('k', 'q')]
    const view = { ordering: 'name' as const }
    expect(shape(build(rows, { view, archived: ['p'] }).shown)).toBe('q[k]')
    expect(shape(build(rows, { view, archived: ['c'] }).shown)).toBe('p q[k]')
    expect(shape(build(rows, { view: { ...view, archived: true }, archived: ['p'] }).shown)).toBe(
      'p[c[g]] q[k]',
    )
  })
})

describe('filters and search', () => {
  const rows = [
    row('p', { display_name: 'Launch plan' }, { title: 'Launch plan' }),
    child('c1', 'p', { origin: { task: 'Draft the migration guide' } }, { live: true }),
    child('c2', 'p', { origin: { task: 'Compare pricing tiers' } }),
    child('g1', 'c1', { origin: { task: 'Check the samples in the guide' } }),
    row('q', { display_name: 'Trip notes' }, { title: 'Trip notes' }),
  ]
  const view = { ordering: 'name' as const }

  it('keeps a match under its parent, the parent kept to carry it and held open', () => {
    const tree = build(rows, { view, query: 'guide' })
    expect(shape(tree.shown)).toBe('p[c1[g1]]')
    expect([...tree.forced].sort()).toEqual(['c1', 'p'])
    expect(tree.shown[0]!.childCount).toBe(2)
  })

  it('finds a subagent by the label its row shows, not only by its key', () => {
    expect(matchesQuery(rows[2]!, 'pricing')).toBe(true)
    expect(matchesQuery(rows[2]!, 'PRICING')).toBe(true)
    expect(matchesQuery(rows[2]!, 'c2')).toBe(true)
    expect(matchesQuery(rows[2]!, 'nothing')).toBe(false)
    // A top-level row is searched as it always was: its task text is not its title.
    expect(matchesQuery(row('t', { origin: { task: 'secret words' } }), 'secret')).toBe(false)
    expect(shape(build(rows, { view, query: 'pricing' }).shown)).toBe('p[c2]')
  })

  it('drops the children that do not match from a parent that does', () => {
    const tree = build(rows, { view, query: 'launch' })
    expect(shape(tree.shown)).toBe('p')
    expect(tree.forced.size).toBe(0)
  })

  it('a status filter keeps a running subagent under its idle parent, opened', () => {
    const tree = build(rows, { view: { ...view, status: 'running' } })
    expect(shape(tree.shown)).toBe('p[c1]')
    expect([...tree.forced]).toEqual(['p'])
    expect(tree.narrowed).toBe(2)
  })

  it('a filter does not force open a parent that matches by itself', () => {
    const tree = build(rows, { view: { ...view, status: 'idle' } })
    expect(shape(tree.shown)).toBe('p[c1[g1] c2] q')
    // c1 is running: kept only for g1, so it is held open; p matches and keeps its own state.
    expect([...tree.forced]).toEqual(['c1'])
  })

  it('counts what the filters leave before the search, for the "n hidden" hint', () => {
    expect(build(rows, { view }).narrowed).toBe(5)
    expect(build(rows, { view, query: 'guide' }).narrowed).toBe(5)
    expect(build(rows, { view: { ...view, status: 'running' }, query: 'zzz' }).narrowed).toBe(2)
    expect(build(rows, { view, archived: ['p'] }).narrowed).toBe(1)
  })

  it('reads ancestors from every loaded row, whatever the filters hide', () => {
    const tree = build(rows, { view, query: 'trip' })
    expect(shape(tree.shown)).toBe('q')
    expect(shape(tree.full)).toBe('p[c1[g1] c2] q')
  })
})

describe('a nested row’s label', () => {
  const key = 'agent:main:subagent:7f3a'

  it('is the label the Session tab gives the same row', () => {
    for (const raw of [
      { display_name: 'Named by hand' },
      { origin: { task: 'Summarise the thread\nwith quotes' } },
      { origin: { label: 'researcher' } },
    ]) {
      const r = row(key, raw)
      expect(childLabel(r)).toBe(childFromSessionRow(r.raw as ListedSession).label)
    }
    expect(childLabel(row(key, { origin: { task: 'Summarise the thread\nwith quotes' } }))).toBe(
      'Summarise the thread',
    )
  })

  it('falls back to the row’s own title when the gateway’s row gives no label', () => {
    expect(childLabel(row(key, {}, { title: 'Untitled chat' }))).toBe('Untitled chat')
  })
})
