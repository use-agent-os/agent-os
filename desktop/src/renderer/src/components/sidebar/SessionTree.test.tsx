import { readFileSync } from 'node:fs'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useEffect } from 'react'
import { MemoryRouter, useLocation, useNavigate } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { childFromSessionRow, childrenFromSessionList } from '@/lib/session-panel/children'
import type { ListedSession } from '@/lib/session-panel/session-rows'
import { avatarFor, avatarId } from '@/lib/subagent-avatar'
import { useSessionMarks } from '~/stores/session-marks'
import { useSessionSelection } from '~/stores/session-selection'
import { reloadSessionTree, useSessionTree } from '~/stores/session-tree'
import { useSessionView } from '~/stores/session-view'
import { useUi } from '~/stores/ui'
import { SubagentRow } from '~/views/session/SubagentRow'
import { DEFAULT_VIEW } from './logic'
import { SessionList } from './SessionList'
import { sessionPath } from './SessionRow'

const rpcCall = vi.fn<(...args: unknown[]) => Promise<object>>(async () => ({}))
const rpc = { call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))

const NOW = Date.now()
const MIN = 60_000

const P = 'agent:main:webchat:plan'
const C_RUN = 'agent:main:subagent:b04e55d8'
const C_DONE = 'agent:main:subagent:7f3a91c2'
const C_FAIL = 'agent:main:subagent:2ab87f60'
const C_STOP = 'agent:main:subagent:e61c03ba'
const C_WAIT = 'agent:main:subagent:4d7790af'
const G = 'agent:main:subagent:91fe2c7d'
const OTHER = 'agent:main:webchat:other'

type Raw = Record<string, unknown> & { key: string }

function sub(key: string, parent: string, task: string, status: string, ago: number): Raw {
  const live = status === 'running' || status === 'queued'
  return {
    key,
    derived_title: key.split(':').pop(),
    updated_at: NOW - ago,
    // Spawned in the order listed: the one active last was spawned first.
    created_at: NOW - 60 * MIN + ago,
    parent_session_key: parent,
    origin: { kind: 'subagent', task },
    ...(live ? { active_task: { status } } : { last_task: { status } }),
  }
}

/**
 * A session with five subagents in the five states and one grandchild, and a
 * plain session below it. Newest first, as the gateway lists them.
 */
function family(): Raw[] {
  return [
    { key: P, derived_title: 'Launch plan review', updated_at: NOW },
    sub(C_RUN, P, 'Draft the migration guide', 'running', 1 * MIN),
    sub(G, C_RUN, 'Check the samples in the guide', 'running', 2 * MIN),
    sub(C_WAIT, P, 'Collect screenshots', 'queued', 3 * MIN),
    sub(C_FAIL, P, 'Benchmark cold start', 'timeout', 4 * MIN),
    sub(C_STOP, P, 'Translate the notes', 'cancelled', 5 * MIN),
    sub(C_DONE, P, 'Compare pricing tiers\nReturn a table.', 'succeeded', 6 * MIN),
    { key: OTHER, derived_title: 'Weekly digest', updated_at: NOW - 30 * MIN },
  ]
}

/** Where the app is, and a way to go elsewhere as a notification or the history does. */
let go: (path: string) => void = () => {}
function Where() {
  const navigate = useNavigate()
  useEffect(() => {
    go = (path) => act(() => void navigate(path))
  }, [navigate])
  return <output data-testid="where">{useLocation().pathname}</output>
}

/** The list the mounted sidebar reads: set it to what the gateway would answer next. */
let listed: (sessions: Raw[]) => void = () => {}

function mount(sessions: Raw[] = family(), path = '/sessions') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity } },
  })
  listed = (next) => act(() => void client.setQueryData(['sessions'], { sessions: next }))
  client.setQueryData(['projects'], {
    projects: [{ project_id: 'p1', name: 'Roadmap', agent_id: 'main' }],
  })
  client.setQueryData(['sessions'], { sessions })
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={client}>
        <SessionList />
        <Where />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

/** A row's link by the name it shows (a nested row's title also says its state). */
function link(name: string): HTMLElement {
  return screen.getByText(name, { selector: '.mac-session-title' }).closest('a')!
}
const shown = (name: string) =>
  screen.queryByText(name, { selector: '.mac-session-title' }) !== null
const twist = (name: string, open = false) =>
  screen.getByRole('button', { name: `${open ? 'Hide' : 'Show'} subagents of ${name}` })
/** Every row on screen, top to bottom, with its depth. */
function drawn(): string[] {
  return [...document.querySelectorAll('.mac-session-item')].map((item) => {
    const title = item.querySelector('.mac-session-title')!.firstChild!.textContent
    return `${'  '.repeat(Number(item.getAttribute('data-depth') ?? 0))}${title}`
  })
}
/** Which icon a class list names; which of lucide's aliases comes first is its business. */
const shapeOf = (cls?: string | null) =>
  cls
    ? (['clock', 'ban', 'check', 'x'].find((n) => new RegExp(`lucide-${n}`).test(cls)) ?? '')
    : 'light'
const selected = () => [...useSessionSelection.getState().keys].sort()
const where = () => screen.getByTestId('where').textContent

beforeEach(() => {
  localStorage.clear()
  reloadSessionTree()
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  useUi.setState({ openFolders: new Set(['p1']), sessionQuery: '', creatingProject: false })
  useSessionView.setState({ view: { ...DEFAULT_VIEW } })
  useSessionMarks.setState({ pinned: new Set(), archived: new Set(), unread: new Set() })
  rpcCall.mockClear()
  useSessionSelection.setState({
    visible: [],
    order: [],
    keys: new Set(),
    anchor: null,
    pendingDelete: null,
  })
})

describe('nesting', () => {
  it('keeps subagents out of the list until their session is opened, with a count and a running note', () => {
    mount()
    expect(drawn()).toEqual(['Launch plan review', 'Weekly digest'])
    const parent = link('Launch plan review')
    expect(within(parent).getByText('6 subagents, running')).toBeInTheDocument()
    expect(parent.querySelector('.mac-session-kids__live')).not.toBeNull()
    expect(twist('Launch plan review')).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('group')).toBeNull()
  })

  it('opens to its subagents one step in, and theirs a step further', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    expect(drawn()).toEqual([
      'Launch plan review',
      '  Draft the migration guide',
      '  Collect screenshots',
      '  Benchmark cold start',
      '  Translate the notes',
      '  Compare pricing tiers',
      'Weekly digest',
    ])
    const button = twist('Launch plan review', true)
    expect(button).toHaveAttribute('aria-expanded', 'true')
    const group = screen.getByRole('group', { name: 'Subagents of Launch plan review' })
    expect(button).toHaveAttribute('aria-controls', group.id)
    // Open, the count gives way to the rows themselves.
    expect(link('Launch plan review').querySelector('.mac-session-kids')).toBeNull()

    fireEvent.click(twist('Draft the migration guide'))
    expect(drawn().slice(1, 3)).toEqual([
      '  Draft the migration guide',
      '    Check the samples in the guide',
    ])
    const inner = screen.getByRole('group', { name: 'Subagents of Draft the migration guide' })
    expect(group).toContainElement(inner)
    const step = (name: string) =>
      link(name).closest<HTMLElement>('.mac-session-item')!.style.getPropertyValue('--tree-indent')
    expect(step('Draft the migration guide')).toBe('12px')
    expect(step('Check the samples in the guide')).toBe('24px')
    expect(
      link('Launch plan review').closest<HTMLElement>('.mac-session-item')!.style.cssText,
    ).toBe('')
  })

  it('lists a session’s subagents in the order they were spawned, as its Session tab does', () => {
    // The gateway lists newest first; the one spawned first was active last.
    const rows = family().map((r) =>
      r.key === C_DONE ? { ...r, updated_at: NOW, created_at: NOW - 90 * MIN } : r,
    )
    mount(rows)
    fireEvent.click(twist('Launch plan review'))
    const nested = drawn().filter((t) => t.startsWith('  '))
    expect(nested).toEqual([
      '  Compare pricing tiers',
      '  Draft the migration guide',
      '  Collect screenshots',
      '  Benchmark cold start',
      '  Translate the notes',
    ])
    const inTab = childrenFromSessionList(rows as ListedSession[], P).map((c) => `  ${c.label}`)
    expect(nested).toEqual(inTab)
    // Sorting the sessions another way leaves the subagents as they are.
    act(() => useSessionView.getState().set({ ordering: 'name' }))
    expect(drawn().filter((t) => t.startsWith('  '))).toEqual(inTab)
    act(() => useSessionView.getState().set({ ordering: 'oldest' }))
    expect(drawn().filter((t) => t.startsWith('  '))).toEqual(inTab)
    expect(drawn()[0]).toBe('Weekly digest')
  })

  it('has no running note on a parent whose subagents have all finished', () => {
    mount(family().filter((r) => ![C_RUN, G, C_WAIT].includes(r.key)))
    const parent = link('Launch plan review')
    expect(within(parent).getByText('3 subagents')).toBeInTheDocument()
    expect(parent.querySelector('.mac-session-kids__live')).toBeNull()
  })

  it('draws rows without a parent link exactly as a flat list: no disclosure, no group, no avatar', () => {
    const { container } = mount([
      { key: 'k:a', derived_title: 'Alpha', updated_at: NOW },
      { key: 'k:b', derived_title: 'Beta', updated_at: NOW - MIN },
      { key: 'k:c', derived_title: 'Gamma', updated_at: NOW - 2 * MIN },
    ])
    expect(drawn()).toEqual(['Alpha', 'Beta', 'Gamma'])
    expect(container.querySelector('.mac-session-twist')).toBeNull()
    expect(container.querySelector('.mac-session-group')).toBeNull()
    expect(container.querySelector('[data-avatar]')).toBeNull()
    expect(container.querySelector('[data-depth]')).toBeNull()
    expect(container.querySelector('[data-parent]')).toBeNull()
    expect(container.querySelector('[data-subagent]')).toBeNull()
    expect(link('Gamma')).toHaveAttribute('title', 'Gamma')
  })
})

describe('a nested row', () => {
  it('shows the avatar the Session tab draws for the same subagent, and the same label', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.click(twist('Draft the migration guide'))
    const rows = family().filter((r) => r.parent_session_key)
    const inSidebar = rows.map((r) => {
      const a = document.querySelector(`a[href="${sessionPath(r.key)}"]`)!
      return [
        a.querySelector('svg.sv-avatar')?.getAttribute('data-avatar'),
        a.querySelector('.mac-session-title')!.firstChild!.textContent,
      ]
    })
    cleanup()
    const inPanel = rows.map((r) => {
      const child = childFromSessionRow(r as ListedSession)
      const { container, unmount } = render(
        <MemoryRouter>
          <SubagentRow child={child} now={NOW} />
        </MemoryRouter>,
      )
      const pair = [
        container.querySelector('svg.sv-avatar')?.getAttribute('data-avatar'),
        container.querySelector('.sv-row__label')!.textContent,
      ]
      unmount()
      return pair
    })
    expect(inSidebar).toEqual(inPanel)
    expect(inSidebar.map(([avatar]) => avatar)).toEqual(rows.map((r) => avatarId(avatarFor(r.key))))
    expect(inSidebar[0]![1]).toBe('Draft the migration guide')
  })

  it('draws the avatar small and decorative', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    const avatar = link('Compare pricing tiers').querySelector('svg.sv-avatar')!
    expect(avatar).toHaveAttribute('aria-hidden', 'true')
    expect(avatar).toHaveAttribute('width', '16')
  })

  it('gives the age’s room to the label: the age is in the tooltip, the state icon stays', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    const row = link('Compare pricing tiers')
    expect(row.querySelector('.mac-session-age')).toBeNull()
    expect(row).toHaveAttribute('title', 'Compare pricing tiers\nDone · 6m')
    expect(row.querySelector('.mac-session-status')).not.toBeNull()
    // Title, state icon: nothing else takes a column. A parent adds its count.
    expect([...row.children].map((el) => el.className)).toEqual([
      'mac-session-face',
      'mac-session-title',
      'mac-session-status',
    ])
    expect([...link('Draft the migration guide').children].map((el) => el.className)).toEqual([
      'mac-session-face',
      'mac-session-title',
      'mac-session-kids',
      'mac-session-status',
    ])
    // A session of the user's own keeps its age.
    expect(link('Weekly digest').querySelector('.mac-session-age')).toHaveTextContent('30m')
    expect(link('Launch plan review').querySelector('.mac-session-age')).toHaveTextContent('now')
  })

  it('has no age column with ages switched off either, and still says the age in the tooltip', () => {
    useSessionView.setState({ view: { ...DEFAULT_VIEW, ages: false } })
    mount()
    fireEvent.click(twist('Launch plan review'))
    expect(document.querySelector('.mac-session-age')).toBeNull()
    expect(link('Translate the notes')).toHaveAttribute(
      'title',
      'Translate the notes\nCancelled · 5m',
    )
    expect(link('Translate the notes').children).toHaveLength(3)
  })

  it('says its state in words and as a shape, not by colour alone', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    const state = (name: string) => {
      const a = link(name)
      const mark = a.querySelector('.mac-session-status')!
      return {
        words: a.querySelector('.mac-session-title .sr-only')!.textContent,
        tip: a.getAttribute('title'),
        status: mark.getAttribute('data-status'),
        shape: shapeOf(mark.querySelector('svg')?.getAttribute('class')),
      }
    }
    expect(state('Draft the migration guide')).toEqual({
      words: ', Running',
      tip: 'Draft the migration guide\nRunning · 1m',
      status: 'running',
      shape: 'light',
    })
    expect(state('Collect screenshots')).toMatchObject({
      words: ', Queued',
      shape: 'clock',
    })
    expect(state('Benchmark cold start')).toMatchObject({
      words: ', Failed (timed out)',
      status: 'failed',
      shape: 'x',
    })
    expect(state('Translate the notes')).toMatchObject({
      words: ', Cancelled',
      shape: 'ban',
    })
    expect(state('Compare pricing tiers')).toMatchObject({ words: ', Done', shape: 'check' })
    // Five states, five different marks.
    const shapes = [
      'Draft the migration guide',
      'Collect screenshots',
      'Benchmark cold start',
      'Translate the notes',
      'Compare pricing tiers',
    ].map((n) => state(n).shape)
    expect(new Set(shapes).size).toBe(5)
    expect(link('Draft the migration guide').querySelector('.mac-session-status')).toHaveAttribute(
      'aria-hidden',
      'true',
    )
  })

  it('falls back to the row’s title when the gateway’s row carries no label', () => {
    mount([
      { key: P, derived_title: 'Parent', updated_at: NOW },
      { key: C_DONE, derived_title: 'old-style title', updated_at: NOW - MIN, parentSessionKey: P },
    ])
    fireEvent.click(twist('Parent'))
    expect(drawn()).toEqual(['Parent', '  old-style title'])
  })
})

describe('a subagent drawn away from its parent', () => {
  /** What the row shows of the subagent: title, avatar, state shape, state in words. */
  const face = (row: HTMLElement) => [
    row.querySelector('.mac-session-title')!.firstChild!.textContent,
    row.querySelector('.sv-avatar')?.getAttribute('data-avatar'),
    shapeOf(row.querySelector('.mac-session-status svg')?.getAttribute('class')),
    row.querySelector('.mac-session-title .sr-only')?.textContent,
  ]
  const DONE = ['Compare pricing tiers', avatarId(avatarFor(C_DONE)), 'check', ', Done']

  it('pinned, shows the label, avatar and state it has under its parent, not its id', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    const nested = face(link('Compare pricing tiers'))
    cleanup()
    reloadSessionTree()
    mount(family().map((r) => (r.key === C_DONE ? { ...r, pinned: true } : r)))
    const pinned = screen.getByRole('region', { name: 'Pinned' })
    const row = within(pinned).getByRole('link')
    expect(face(row)).toEqual(DONE)
    expect(face(row)).toEqual(nested)
    expect(row).not.toHaveTextContent('7f3a91c2')
    // At the top level it is not stepped in.
    expect(row.closest('.mac-session-item')).not.toHaveAttribute('data-depth')
    expect(row.closest('.mac-session-item')).toHaveAttribute('data-subagent')
  })

  it('with its parent outside the loaded window, shows the same at the top level', () => {
    mount(family().filter((r) => r.key !== P))
    expect(drawn()).toContain('Compare pricing tiers')
    expect(face(link('Compare pricing tiers'))).toEqual(DONE)
    // A subagent with subagents of its own keeps its disclosure there.
    expect(twist('Draft the migration guide')).toHaveAttribute('aria-expanded', 'false')
  })

  it('is found by the label its row shows', () => {
    mount(family().map((r) => (r.key === C_DONE ? { ...r, pinned: true } : r)))
    act(() => useUi.getState().setSessionQuery('pricing'))
    expect(drawn()).toEqual(['Compare pricing tiers'])
  })

  it('leaves a session with no parent link as it was: its title, a dot, no state', () => {
    mount()
    const row = link('Weekly digest')
    expect(row.querySelector('.sv-avatar')).toBeNull()
    expect(row.querySelector('.mac-session-status')).toBeNull()
    expect(row.closest('.mac-session-item')).not.toHaveAttribute('data-subagent')
  })
})

describe('what is open', () => {
  it('remembers an opened session across a relaunch', () => {
    const first = mount()
    fireEvent.click(twist('Launch plan review'))
    expect(shown('Collect screenshots')).toBe(true)
    first.unmount()
    reloadSessionTree()
    mount()
    expect(shown('Collect screenshots')).toBe(true)
    expect(shown('Check the samples in the guide')).toBe(false)

    fireEvent.click(twist('Launch plan review', true))
    cleanup()
    reloadSessionTree()
    mount()
    expect(drawn()).toEqual(['Launch plan review', 'Weekly digest'])
  })

  it('opens the parents of the session on screen, marks it and brings it into view', () => {
    const scrolled: Element[] = []
    Element.prototype.scrollIntoView = function scrollIntoView() {
      scrolled.push(this)
    }
    mount(family(), sessionPath(G))
    expect(drawn().slice(0, 3)).toEqual([
      'Launch plan review',
      '  Draft the migration guide',
      '    Check the samples in the guide',
    ])
    const active = link('Check the samples in the guide')
    expect(active).toHaveAttribute('aria-current', 'page')
    expect(scrolled).toEqual([active])
    expect([...useSessionTree.getState().open].sort()).toEqual([C_RUN, P].sort())
  })

  it('opens the parent when a subagent is opened from elsewhere, as the Session tab does', () => {
    // The Session tab's row is a link to the child's route: the same navigation.
    function OpenChild() {
      return <SubagentRow child={childFromSessionRow(family()[5] as ListedSession)} now={NOW} />
    }
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity } },
    })
    client.setQueryData(['projects'], { projects: [] })
    client.setQueryData(['sessions'], { sessions: family() })
    render(
      <MemoryRouter initialEntries={[sessionPath(P)]}>
        <QueryClientProvider client={client}>
          <SessionList />
          <OpenChild />
          <Where />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(shown('Translate the notes')).toBe(false)
    fireEvent.click(document.querySelector('a.sv-subagent')!)
    expect(where()).toBe(sessionPath(C_STOP))
    expect(link('Translate the notes')).toHaveAttribute('aria-current', 'page')
  })

  it('lets the open child’s parent be closed again, and does not reopen it', () => {
    mount(family(), sessionPath(C_DONE))
    expect(shown('Compare pricing tiers')).toBe(true)
    fireEvent.click(twist('Launch plan review', true))
    expect(shown('Compare pricing tiers')).toBe(false)
    act(() => useUi.getState().setSessionQuery('digest'))
    act(() => useUi.getState().setSessionQuery(''))
    expect(shown('Compare pricing tiers')).toBe(false)
  })
})

describe('opening another subagent under a parent closed by hand', () => {
  it('opens the parent again for a sibling opened directly', () => {
    mount(family(), sessionPath(C_DONE))
    fireEvent.click(twist('Launch plan review', true))
    expect(drawn()).toEqual(['Launch plan review', 'Weekly digest'])
    // A notification's click, or Back: straight to the sibling's route.
    go(sessionPath(C_STOP))
    expect(shown('Translate the notes')).toBe(true)
    expect(link('Translate the notes')).toHaveAttribute('aria-current', 'page')
    // And it can be closed again, for as long as that session stays open.
    fireEvent.click(twist('Launch plan review', true))
    act(() => useUi.getState().setSessionQuery('digest'))
    act(() => useUi.getState().setSessionQuery(''))
    expect(shown('Translate the notes')).toBe(false)
  })

  it('opens every parent above a deeper one, the closed one included', () => {
    mount(family(), sessionPath(C_DONE))
    fireEvent.click(twist('Launch plan review', true))
    go(sessionPath(G))
    expect(link('Check the samples in the guide')).toHaveAttribute('aria-current', 'page')
  })

  it('does not reopen it when the app goes to a session outside it', () => {
    mount(family(), sessionPath(C_DONE))
    fireEvent.click(twist('Launch plan review', true))
    go(sessionPath(OTHER))
    expect(drawn()).toEqual(['Launch plan review', 'Weekly digest'])
  })

  it('reopens a parent closed during a search when a match under it is opened', () => {
    mount(family(), sessionPath(C_DONE))
    act(() => useUi.getState().setSessionQuery('the'))
    expect(shown('Translate the notes')).toBe(true)
    fireEvent.click(twist('Launch plan review', true))
    expect(shown('Translate the notes')).toBe(false)
    go(sessionPath(C_STOP))
    expect(link('Translate the notes')).toHaveAttribute('aria-current', 'page')
  })
})

describe('search and filters', () => {
  it('finds a subagent and shows it under its parent, which opens for the search only', () => {
    mount()
    act(() => useUi.getState().setSessionQuery('guide'))
    expect(drawn()).toEqual([
      'Launch plan review',
      '  Draft the migration guide',
      '    Check the samples in the guide',
    ])
    expect(twist('Launch plan review', true)).toHaveAttribute('aria-expanded', 'true')
    act(() => useUi.getState().setSessionQuery(''))
    expect(drawn()).toEqual(['Launch plan review', 'Weekly digest'])
    expect(useSessionTree.getState().open.size).toBe(0)
  })

  it('lets a parent held open by the search be closed, for that search', () => {
    mount()
    act(() => useUi.getState().setSessionQuery('guide'))
    fireEvent.click(twist('Launch plan review', true))
    expect(drawn()).toEqual(['Launch plan review'])
    expect(useSessionTree.getState().open.size).toBe(0)
    act(() => useUi.getState().setSessionQuery('pricing'))
    expect(drawn()).toEqual(['Launch plan review', '  Compare pricing tiers'])
  })

  it('a status filter shows the running subagents under their idle parent', () => {
    mount()
    act(() => useSessionView.getState().set({ status: 'running' }))
    // The idle parent is kept to carry them, and opened. A running subagent
    // matches by itself, so its own disclosure is left as it was: closed,
    // with its count and the running note.
    expect(drawn()).toEqual([
      'Launch plan review',
      '  Draft the migration guide',
      '  Collect screenshots',
    ])
    expect(
      within(link('Draft the migration guide')).getByText('1 subagent, running'),
    ).toBeInTheDocument()
    // Eight rows loaded, four left (the grandchild among them): the hint counts the rest.
    expect(document.querySelector('.mac-list-hint')!.textContent).toMatch(/^4 /)
  })
})

describe('keyboard', () => {
  it('Right Arrow opens a parent, then steps into it; Left Arrow steps out, then closes it', () => {
    mount()
    const parent = link('Launch plan review')
    parent.focus()
    fireEvent.keyDown(parent, { key: 'ArrowRight' })
    expect(shown('Draft the migration guide')).toBe(true)
    expect(document.activeElement).toBe(parent)
    fireEvent.keyDown(parent, { key: 'ArrowRight' })
    expect(document.activeElement).toBe(link('Draft the migration guide'))

    // On a closed child with subagents of its own: open, then in.
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' })
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' })
    expect(document.activeElement).toBe(link('Check the samples in the guide'))

    // Left on a leaf goes to its parent; Left again closes that parent.
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(link('Draft the migration guide'))
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' })
    expect(shown('Check the samples in the guide')).toBe(false)
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(parent)
    fireEvent.keyDown(parent, { key: 'ArrowLeft' })
    expect(drawn()).toEqual(['Launch plan review', 'Weekly digest'])
  })

  it('leaves the arrows alone on a row with no subagents and no parent, and with a modifier', () => {
    mount()
    const plain = link('Weekly digest')
    expect(fireEvent.keyDown(plain, { key: 'ArrowRight' })).toBe(true)
    expect(fireEvent.keyDown(plain, { key: 'ArrowLeft' })).toBe(true)
    fireEvent.keyDown(link('Launch plan review'), { key: 'ArrowRight', metaKey: true })
    expect(shown('Draft the migration guide')).toBe(false)
  })

  it('a nested row is a link like any other: Return and a click open the subagent', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    const child = link('Compare pricing tiers')
    expect(child.tagName).toBe('A')
    expect(child).toHaveAttribute('href', sessionPath(C_DONE))
    fireEvent.click(child)
    expect(where()).toBe(sessionPath(C_DONE))
    expect(link('Compare pricing tiers')).toHaveAttribute('aria-current', 'page')
  })

  it('the disclosure is a button of its own, outside the link, named for its session', () => {
    mount()
    const button = twist('Launch plan review')
    expect(button.closest('a')).toBeNull()
    expect(button.tagName).toBe('BUTTON')
    fireEvent.click(button)
    // Opening does not open the chat.
    expect(where()).toBe('/sessions')
  })

  it('Tab reaches the disclosure before the row it sits left of, at every depth', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    const stops = [...document.querySelectorAll<HTMLElement>('.mac-session-item')]
      .slice(0, 2)
      .flatMap((item) => [...item.querySelectorAll<HTMLElement>('a, button')])
      .filter((el) => el.tabIndex >= 0)
      .map(
        (el) =>
          el.getAttribute('aria-label') ??
          el.querySelector('.mac-session-title')!.firstChild!.textContent,
      )
    expect(stops).toEqual([
      'Hide subagents of Launch plan review',
      'Launch plan review',
      'Show subagents of Draft the migration guide',
      'Draft the migration guide',
    ])
  })

  it('keeps the disclosure before the field while the row is renamed', () => {
    mount()
    fireEvent.contextMenu(link('Launch plan review'))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename…' }))
    const field = screen.getByRole('textbox', { name: 'Session name' })
    const button = twist('Launch plan review')
    expect(button.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('gives the disclosure a target of at least 24 by 24, raised over the row', () => {
    const css = readFileSync('src/renderer/src/theme/tokens.css', 'utf8')
    const rule = css.match(/\n  \.mac-session-twist \{[\s\S]*?\n  \}/)?.[0] ?? ''
    expect(Number(rule.match(/\bwidth: (\d+)px;/)?.[1])).toBeGreaterThanOrEqual(24)
    expect(Number(rule.match(/\bheight: (\d+)px;/)?.[1])).toBeGreaterThanOrEqual(24)
    expect(rule).toMatch(/position: absolute;/)
    expect(rule).toMatch(/z-index: 1;/)
    // In a project folder the gutter is told from the row, not from a sibling
    // that now comes after the button.
    expect(css).not.toMatch(/~ \.mac-session-twist/)
    mount(family().map((r) => (r.key === P ? { ...r, project_id: 'p1' } : r)))
    expect(twist('Launch plan review').closest('.mac-session-item')).toHaveAttribute('data-filed')
    expect(twist('Launch plan review').closest('.proj-folder')).not.toBeNull()
  })
})

describe('selection with nested rows', () => {
  it('Shift-click ranges over the rows as drawn, the open subagents included', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.click(link('Draft the migration guide'), { metaKey: true })
    fireEvent.click(link('Benchmark cold start'), { shiftKey: true })
    expect(selected()).toEqual([C_FAIL, C_WAIT, C_RUN].sort())
    expect(link('Collect screenshots')).toHaveAttribute('data-selected', 'true')
  })

  it('a range from a parent to a row below takes the subagents between them', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.click(link('Launch plan review'), { metaKey: true })
    fireEvent.click(link('Weekly digest'), { shiftKey: true })
    expect(selected()).toEqual([P, C_RUN, C_WAIT, C_FAIL, C_STOP, C_DONE, OTHER].sort())
  })

  it('closing a parent deselects the subagents it hides; Cmd+A takes only what is on screen', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.click(link('Compare pricing tiers'), { metaKey: true })
    fireEvent.click(link('Weekly digest'), { metaKey: true })
    expect(selected()).toEqual([C_DONE, OTHER].sort())
    fireEvent.click(twist('Launch plan review', true))
    expect(selected()).toEqual([OTHER])
    fireEvent.keyDown(link('Weekly digest'), { key: 'a', metaKey: true })
    expect(selected()).toEqual([P, OTHER].sort())
  })

  it('offers the batch menu on a selection of nested rows', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.click(link('Compare pricing tiers'), { metaKey: true })
    fireEvent.click(link('Translate the notes'), { metaKey: true })
    fireEvent.contextMenu(link('Translate the notes'))
    expect(screen.getByRole('menuitem', { name: 'Delete 2 sessions…' })).toBeInTheDocument()
  })
})

describe('the row’s own actions', () => {
  it('deletes a parent alone, as before: its subagents are not sent', async () => {
    rpcCall.mockImplementation(async (method) =>
      method === 'sessions.delete' ? { deleted: [P], errors: [] } : {},
    )
    mount()
    fireEvent.contextMenu(link('Launch plan review'))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Delete…' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() =>
      expect(rpcCall.mock.calls.filter(([m]) => m === 'sessions.delete')).toEqual([
        ['sessions.delete', { key: P }],
      ]),
    )
  })

  it('gives a nested row the same menu, and renames it from the label it shows', () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.contextMenu(link('Compare pricing tiers'))
    const items = screen.getAllByRole('menuitem').map((i) => i.textContent)
    expect(items).toEqual(expect.arrayContaining(['Rename…', 'Pin', 'Delete…']))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename…' }))
    expect(screen.getByRole('textbox', { name: 'Session name' })).toHaveValue(
      'Compare pricing tiers',
    )
  })

  it('sends no rename when the field is committed as it was seeded, by Return or by leaving it', async () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    const renames = () => rpcCall.mock.calls.filter(([m]) => m === 'sessions.rename')
    const rename = (name: string) => {
      fireEvent.contextMenu(link(name))
      fireEvent.click(screen.getByRole('menuitem', { name: 'Rename…' }))
      return screen.getByRole('textbox', { name: 'Session name' })
    }
    // The label is the task's first line; the session itself has no name.
    fireEvent.keyDown(rename('Compare pricing tiers'), { key: 'Enter' })
    expect(shown('Compare pricing tiers')).toBe(true)
    fireEvent.blur(rename('Translate the notes'))
    expect(shown('Translate the notes')).toBe(true)
    // Spaces around it are not a change either.
    const field = rename('Collect screenshots')
    fireEvent.change(field, { target: { value: ' Collect screenshots ' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    await Promise.resolve()
    expect(renames()).toEqual([])
  })

  it('renames a subagent to what was typed over its label', async () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.contextMenu(link('Compare pricing tiers'))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename…' }))
    const field = screen.getByRole('textbox', { name: 'Session name' })
    fireEvent.change(field, { target: { value: 'Pricing table' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    await waitFor(() =>
      expect(rpcCall.mock.calls.filter(([m]) => m === 'sessions.rename')).toEqual([
        ['sessions.rename', { key: C_DONE, name: 'Pricing table' }],
      ]),
    )
  })

  it('pinning a subagent moves it to Pinned, out from under its parent', () => {
    const rows = family().map((r) => (r.key === C_DONE ? { ...r, pinned: true } : r))
    mount(rows)
    const pinned = screen.getByRole('region', { name: 'Pinned' })
    expect(within(pinned).getByTitle(/^Compare pricing tiers\s+Done/)).toBeInTheDocument()
    fireEvent.click(twist('Launch plan review'))
    expect(drawn()).not.toContain('  Compare pricing tiers')
    expect(drawn().filter((t) => t.trim() === 'Compare pricing tiers')).toHaveLength(1)
  })

  it('keeps the unread mark on a parent and on a nested row', () => {
    useSessionMarks.setState({ unread: new Set([P, C_DONE]) })
    mount()
    fireEvent.click(twist('Launch plan review'))
    expect(link('Launch plan review')).toHaveAttribute('data-unread', 'true')
    expect(link('Launch plan review').querySelector('.mac-session-dot')).toHaveAttribute(
      'data-unread',
      'true',
    )
    expect(link('Compare pricing tiers')).toHaveAttribute('data-unread', 'true')
  })
})

describe('unread subagents', () => {
  const unreadDot = (name: string) => link(name).querySelector('.mac-session-unread')

  it('puts the unread dot on the avatar of an unread subagent, and says so', () => {
    useSessionMarks.setState({ unread: new Set([C_DONE]) })
    mount()
    fireEvent.click(twist('Launch plan review'))
    // The avatar stands where the state dot was: the mark is drawn on it.
    const dot = unreadDot('Compare pricing tiers')
    expect(dot).not.toBeNull()
    expect(dot!.parentElement!.querySelector('.sv-avatar')).not.toBeNull()
    const said = (name: string) => link(name).querySelector('.mac-session-title')!.textContent
    expect(said('Compare pricing tiers')).toBe('Compare pricing tiers, Done, Unread')
    // The rows beside it have none.
    expect(unreadDot('Translate the notes')).toBeNull()
    expect(said('Translate the notes')).toBe('Translate the notes, Cancelled')
    // Marked read from the row's menu, the dot goes.
    fireEvent.contextMenu(link('Compare pricing tiers'))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Mark as read' }))
    expect(unreadDot('Compare pricing tiers')).toBeNull()
  })

  it('shows on the closed parent that a subagent under it is unread, at any depth', () => {
    useSessionMarks.setState({ unread: new Set([G]) })
    mount()
    const pill = (name: string) => link(name).querySelector('.mac-session-kids')
    expect(pill('Launch plan review')).toHaveAttribute('data-unread', 'true')
    expect(pill('Launch plan review')).toHaveAttribute('title', '6 subagents, running, unread')
    expect(
      within(link('Launch plan review')).getByText('6 subagents, running, unread'),
    ).toBeInTheDocument()
    // The parent itself is read: its own dot and title stay as they were.
    expect(link('Launch plan review')).toHaveAttribute('data-unread', 'false')
    // Opened, the mark moves down to the closed row that still hides it.
    fireEvent.click(twist('Launch plan review'))
    expect(pill('Launch plan review')).toBeNull()
    expect(pill('Draft the migration guide')).toHaveAttribute('data-unread', 'true')
    expect(pill('Draft the migration guide')).toHaveAttribute(
      'title',
      '1 subagent, running, unread',
    )
    // Opened in turn, it is on the unread row itself and nowhere above it.
    fireEvent.click(twist('Draft the migration guide'))
    expect(document.querySelectorAll('.mac-session-kids[data-unread="true"]')).toHaveLength(0)
    expect(unreadDot('Check the samples in the guide')).not.toBeNull()
  })

  it('has no unread mark on a closed parent whose subagents are all read', () => {
    useSessionMarks.setState({ unread: new Set([OTHER]) })
    mount()
    const pill = link('Launch plan review').querySelector('.mac-session-kids')!
    expect(pill).toHaveAttribute('data-unread', 'false')
    expect(pill).toHaveAttribute('title', '6 subagents, running')
  })

  it('draws both marks: the count on the accent’s tint, the dot on the avatar’s corner', () => {
    const css = readFileSync('src/renderer/src/theme/tokens.css', 'utf8')
    const rule = (selector: string) =>
      css.match(
        new RegExp(`\\n  ${selector.replace(/[.[\]'=]/g, '\\$&')} \\{[\\s\\S]*?\\n  \\}`),
      )?.[0] ?? ''
    expect(rule(".mac-session-kids[data-unread='true']")).toMatch(/background: .*var\(--primary\)/)
    expect(rule(".mac-session-kids[data-unread='true']")).toMatch(/font-weight: 600;/)
    const dot = css.match(/\n  \.mac-session-unread \{[\s\S]*?\n  \}/g)?.join('') ?? ''
    expect(dot).toMatch(/background: var\(--primary\);/)
    expect(dot).toMatch(/width: 6px;/)
    expect(dot).toMatch(/position: absolute;/)
  })
})

describe('a parent that goes away', () => {
  it('archived, takes the open subagent’s row with it; Archived brings both back, opened', () => {
    useSessionMarks.setState({ archived: new Set([P]) })
    mount(family(), sessionPath(C_DONE))
    // The chat stays open; the list has no row for it or for anything under the archived session.
    expect(where()).toBe(sessionPath(C_DONE))
    expect(drawn()).toEqual(['Weekly digest'])
    // Nor does a search find a subagent of an archived session.
    act(() => useUi.getState().setSessionQuery('pricing'))
    expect(drawn()).toEqual([])
    act(() => useUi.getState().setSessionQuery(''))
    // With archived sessions shown, it is back under its parent, open and marked.
    act(() => useSessionView.getState().set({ archived: true }))
    expect(drawn()).toContain('  Compare pricing tiers')
    expect(link('Compare pricing tiers')).toHaveAttribute('aria-current', 'page')
    expect(link('Launch plan review')).toHaveAttribute('data-archived', 'true')
    act(() => useUi.getState().setSessionQuery('pricing'))
    expect(drawn()).toEqual(['Launch plan review', '  Compare pricing tiers'])
  })

  it('deleted, leaves its subagents as rows of their own, still told as subagents', async () => {
    rpcCall.mockImplementation(async (method) =>
      method === 'sessions.delete' ? { deleted: [P], errors: [] } : {},
    )
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.contextMenu(link('Launch plan review'))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Delete…' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(rpcCall).toHaveBeenCalledWith('sessions.delete', { key: P }))
    // The gateway's next list: the session is gone, its subagents are not.
    listed(family().filter((r) => r.key !== P))
    await waitFor(() => expect(shown('Launch plan review')).toBe(false))
    // Top-level now, newest first like any session; the grandchild still under its own parent.
    expect(drawn()).toEqual([
      'Draft the migration guide',
      'Collect screenshots',
      'Benchmark cold start',
      'Translate the notes',
      'Compare pricing tiers',
      'Weekly digest',
    ])
    expect(document.querySelectorAll('.mac-session-item[data-subagent]')).toHaveLength(5)
    expect(document.querySelector('[data-depth]')).toBeNull()
    expect(link('Compare pricing tiers').querySelector('.sv-avatar')).not.toBeNull()
    fireEvent.click(twist('Draft the migration guide'))
    expect(drawn()).toContain('  Check the samples in the guide')
    rpcCall.mockImplementation(async () => ({}))
  })
})

describe('dragging onto "Sessions"', () => {
  const moves = () => rpcCall.mock.calls.filter(([m]) => m === 'sessions.patch')
  function dropOnSessions(key: string) {
    const header = document.querySelector('.proj-unfiled')!
    const dataTransfer = {
      types: ['application/x-agentos-session'],
      getData: (type: string) => (type === 'application/x-agentos-session' ? key : ''),
      dropEffect: 'none',
    }
    fireEvent.dragOver(header, { dataTransfer })
    fireEvent.drop(header, { dataTransfer })
  }
  const filed = () =>
    family().map((r) => (r.key === P || r.key === C_DONE ? { ...r, project_id: 'p1' } : r))

  it('sends nothing for a subagent nested under its session: it would stay where it is', async () => {
    mount(filed())
    fireEvent.click(twist('Launch plan review'))
    // One with no project of its own, and one that carries its parent's.
    dropOnSessions(C_STOP)
    dropOnSessions(C_DONE)
    await Promise.resolve()
    expect(moves()).toEqual([])
    expect(drawn()).toContain('  Compare pricing tiers')
  })

  it('still unfiles a session of the folder, and a subagent filed there by itself', async () => {
    mount(
      family().map((r) => (r.key === OTHER || r.key === C_DONE ? { ...r, project_id: 'p1' } : r)),
    )
    dropOnSessions(OTHER)
    dropOnSessions(C_DONE)
    await waitFor(() => expect(moves()).toHaveLength(2))
    expect(moves().map(([, p]) => (p as { key: string }).key)).toEqual([OTHER, C_DONE])
  })

  it('sends nothing for a session that is not in a project, as before', async () => {
    mount()
    dropOnSessions(OTHER)
    await Promise.resolve()
    expect(moves()).toEqual([])
  })
})

describe('project folders', () => {
  const filed = () =>
    family().map((r) => (r.key === P || r.key === C_DONE ? { ...r, project_id: 'p1' } : r))

  it('nests the subagents under their session inside its folder, one step in from it', () => {
    mount(filed())
    const folder = document.querySelector('.proj-folder')!
    // The folder counts conversations, not their subagents.
    expect(folder.querySelector('.proj-folder__count')).toHaveTextContent('1')
    expect(within(folder as HTMLElement).queryByText('Compare pricing tiers')).toBeNull()
    fireEvent.click(twist('Launch plan review'))
    const inFolder = [...folder.querySelectorAll('.mac-session-item')].map(
      (item) => item.querySelector('.mac-session-title')!.firstChild!.textContent,
    )
    expect(inFolder).toEqual([
      'Launch plan review',
      'Draft the migration guide',
      'Collect screenshots',
      'Benchmark cold start',
      'Translate the notes',
      'Compare pricing tiers',
    ])
    // Folder rows keep their own inset, the tree's step on top of it.
    expect(link('Compare pricing tiers')).toHaveAttribute('data-nested', 'true')
    expect(drawn()).toContain('  Compare pricing tiers')
    // Nothing of the family is left in the loose list.
    expect(drawn().filter((t) => t.trim() === 'Launch plan review')).toHaveLength(1)
  })

  it('shows a subagent filed in another project in that folder, not under its parent', () => {
    mount(family().map((r) => (r.key === C_DONE ? { ...r, project_id: 'p1' } : r)))
    const folder = document.querySelector('.proj-folder') as HTMLElement
    expect(folder.querySelector('.proj-folder__count')).toHaveTextContent('1')
    // Still a subagent's row there: its label, its avatar, its state.
    const row = within(folder).getByTitle(/^Compare pricing tiers\s+Done/)
    expect(row.querySelector('.sv-avatar')).toHaveAttribute(
      'data-avatar',
      avatarId(avatarFor(C_DONE)),
    )
    expect(shapeOf(row.querySelector('.mac-session-status svg')?.getAttribute('class'))).toBe(
      'check',
    )
    expect(within(link('Launch plan review')).getByText('5 subagents, running')).toBeTruthy()
  })

  it('leaves a closed folder closed for the open subagent inside it, ready when it is opened', () => {
    useUi.setState({ openFolders: new Set() })
    mount(filed(), sessionPath(C_STOP))
    // A closed folder is the user's: the open chat does not open it, as for
    // any session filed there. Nothing of the family is drawn anywhere else.
    expect(document.querySelector('.proj-folder')).toHaveAttribute('data-open', 'false')
    expect(drawn()).toEqual(['Weekly digest'])
    // The parents above it are open all the same, so opening the folder shows it.
    expect(useSessionTree.getState().open.has(P)).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Show chats' }))
    expect(link('Translate the notes')).toHaveAttribute('aria-current', 'page')
    expect(link('Translate the notes')).toHaveAttribute('data-nested', 'true')
  })

  it('ranges a Shift-click from a nested row in a folder into the loose list', () => {
    mount(filed())
    fireEvent.click(twist('Launch plan review'))
    fireEvent.click(link('Translate the notes'), { metaKey: true })
    fireEvent.click(link('Weekly digest'), { shiftKey: true })
    expect(selected()).toEqual([C_STOP, C_DONE, OTHER].sort())
  })

  it('"Move to project" on a nested row asks for that row alone', async () => {
    mount()
    fireEvent.click(twist('Launch plan review'))
    fireEvent.contextMenu(link('Compare pricing tiers'))
    fireEvent.click(screen.getByRole('menuitem', { name: /Move to project|Add to project/ }))
    fireEvent.click(await screen.findByRole('menuitemradio', { name: 'Roadmap' }))
    await waitFor(() =>
      expect(
        rpcCall.mock.calls.some(
          ([m, p]) => m === 'sessions.patch' && (p as { key: string }).key === C_DONE,
        ),
      ).toBe(true),
    )
  })
})
