import '@/test/web'
import { readFileSync } from 'node:fs'
import { act, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { childFromSessionRow, childrenFromSessionList } from '@/lib/session-panel/children'
import type { ListedSession } from '@/lib/session-panel/session-rows'
import { avatarFor, avatarId } from '@/lib/subagent-avatar'
import { useApprovals } from '@/services/approval-monitor'
import { renderShell, resetShellState, sessionRow, shellRpc, NOW } from '@/test/web-shell'
import { SubagentRow } from '@/web/features/chat/panels/session/SubagentRow'
import { sessionKeyToPath } from './session-url'
import { useShell } from './shell-store'

// The first look at the shell waits for its chunk, which takes a busy machine over a second.
vi.setConfig({ testTimeout: 20_000 })
configure({ asyncUtilTimeout: 5_000 })

beforeEach(resetShellState)

const MIN = 60_000
const P = 'agent:main:webchat:plan'
const C_RUN = 'agent:main:subagent:b04e55d8'
const C_DONE = 'agent:main:subagent:7f3a91c2'
const C_FAIL = 'agent:main:subagent:2ab87f60'
const C_STOP = 'agent:main:subagent:e61c03ba'
const C_WAIT = 'agent:main:subagent:4d7790af'
const G = 'agent:main:subagent:91fe2c7d'
const OTHER = 'agent:main:webchat:other'

function sub(key: string, parent: string, task: string, status: string, ago: number) {
  const live = status === 'running' || status === 'queued'
  return sessionRow(key, {
    updated_at: NOW - ago,
    // Spawned in the order listed: the one active last was spawned first.
    created_at: NOW - 60 * MIN + ago,
    parent_session_key: parent,
    origin: { kind: 'subagent', task },
    ...(live ? { active_task: { status } } : { last_task: { status } }),
  })
}

/** A session with five subagents in the five states and one grandchild, and a plain one. */
function family() {
  return [
    sessionRow(P, { display_name: 'Launch plan review', updated_at: NOW - MIN }),
    sub(C_RUN, P, 'Draft the migration guide', 'running', 2 * MIN),
    sub(G, C_RUN, 'Check the samples in the guide', 'running', 3 * MIN),
    sub(C_WAIT, P, 'Collect screenshots', 'queued', 4 * MIN),
    sub(C_FAIL, P, 'Benchmark cold start', 'timeout', 5 * MIN),
    sub(C_STOP, P, 'Translate the notes', 'cancelled', 6 * MIN),
    sub(C_DONE, P, 'Compare pricing tiers\nReturn a table.', 'succeeded', 7 * MIN),
    sessionRow(OTHER, { display_name: 'Weekly digest', updated_at: NOW - 30 * MIN }),
  ]
}

const item = (key: string) => document.querySelector<HTMLElement>(`li[data-session-key="${key}"]`)
const rowLink = (key: string) => item(key)!.querySelector<HTMLAnchorElement>(':scope > div a')!
const avatarOf = (key: string) => rowLink(key).querySelector('[data-slot="subagent-avatar"]')

/** Each row shows its avatar on its own once the chunk is there: wait for every one read. */
const avatarsShown = (...keys: string[]) =>
  waitFor(() => {
    for (const key of keys) expect(avatarOf(key)).not.toBeNull()
  })

async function openParent(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByRole('link', { name: /Launch plan review/ })
  await user.click(within(item(P)!).getAllByRole('button', { name: 'Show child sessions' })[0]!)
}

describe('a nested row', () => {
  it('shows the subagent’s label, not its key, and its state in words', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc(family()))
    await openParent(user)
    const row = rowLink(C_DONE)
    expect(within(row).getByText('Compare pricing tiers')).toBeInTheDocument()
    expect(row).not.toHaveTextContent('subagent · 7f3a91c2')
    expect(row).toHaveAttribute('title', 'Compare pricing tiers')
    expect(row).toHaveAttribute('href', sessionKeyToPath(C_DONE))
    const words = (key: string) => rowLink(key).querySelector('[data-child-status]')?.textContent
    // Each row shows its words on its own: wait for all of them, not for one.
    await waitFor(() =>
      expect([C_RUN, C_WAIT, C_FAIL, C_STOP, C_DONE].map(words)).toEqual([
        'Running · ',
        'Queued · ',
        'Failed (timed out) · ',
        'Cancelled · ',
        'Done · ',
      ]),
    )
  })

  it('shows the avatar the Session tab draws for the same subagent, with its badge', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc(family()))
    await openParent(user)
    await user.click(within(item(C_RUN)!).getByRole('button', { name: 'Show child sessions' }))
    const rows = family().filter((r) => r.parent_session_key)
    await avatarsShown(...rows.map((r) => r.key))
    const inList = rows.map((r) => [
      avatarOf(r.key)!.getAttribute('data-avatar'),
      rowLink(r.key).querySelector('.session-title')!.textContent,
      rowLink(r.key).querySelector('.ws-subagent-badge')!.getAttribute('data-status'),
    ])
    const inTab = rows.map((r) => {
      const child = childFromSessionRow(r as ListedSession)
      const { container, unmount } = render(
        <MemoryRouter>
          <SubagentRow child={child} now={NOW} />
        </MemoryRouter>,
      )
      const out = [
        container.querySelector('[data-slot="subagent-avatar"]')!.getAttribute('data-avatar'),
        container.querySelector('.ws-subagent-label')!.textContent,
        container.querySelector('.ws-subagent-badge')!.getAttribute('data-status'),
      ]
      unmount()
      return out
    })
    expect(inList).toEqual(inTab)
    expect(inList.map(([avatar]) => avatar)).toEqual(rows.map((r) => avatarId(avatarFor(r.key))))
  })

  it('draws the avatar small and decorative, with a shape for every state but running', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc(family()))
    await openParent(user)
    await avatarsShown(C_RUN, C_WAIT, C_FAIL, C_STOP, C_DONE)
    expect(avatarOf(C_DONE)).toHaveAttribute('width', '24')
    expect(avatarOf(C_DONE)!.closest('[aria-hidden]')).not.toBeNull()
    // The icon's class names it; which alias comes first is lucide's business.
    const shape = (key: string) => {
      const badge = rowLink(key).querySelector('.ws-subagent-badge')!
      if (badge.querySelector('.ws-subagent-core')) return 'core'
      const cls = badge.querySelector('svg')?.getAttribute('class') ?? ''
      return ['clock', 'ban', 'check', 'x'].find((n) => new RegExp(`lucide-${n}`).test(cls)) ?? ''
    }
    expect([C_RUN, C_WAIT, C_FAIL, C_STOP, C_DONE].map(shape)).toEqual([
      'core',
      'clock',
      'x',
      'ban',
      'check',
    ])
  })

  it('shows the plain tile until the avatar has loaded, never an empty slot', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc(family()))
    await openParent(user)
    // Whether or not the chunk has arrived, the slot holds one of the two.
    for (const key of [C_RUN, C_DONE]) {
      const row = rowLink(key)
      expect(row.querySelector('.session-tile, [data-slot="subagent-avatar"]')).not.toBeNull()
    }
    await waitFor(() => expect(avatarOf(C_DONE)).not.toBeNull())
    expect(rowLink(C_DONE).querySelector('.session-tile')).toBeNull()
  })

  it('sits among its siblings in spawn order, as in the Session tab, not newest first', async () => {
    const user = userEvent.setup()
    // The one spawned last is the most recently active, the one spawned first
    // the least: newest first would draw them the other way round.
    const rows = family().map((r) =>
      r.key === C_DONE
        ? { ...r, updated_at: NOW }
        : r.key === C_RUN
          ? { ...r, updated_at: NOW - 50 * MIN }
          : r,
    )
    renderShell('/home', shellRpc(rows))
    await openParent(user)
    const nested = [...item(P)!.querySelectorAll(':scope > ul > li')].map((li) =>
      li.getAttribute('data-session-key'),
    )
    expect(nested).toEqual([C_RUN, C_WAIT, C_FAIL, C_STOP, C_DONE])
    expect(nested).toEqual(childrenFromSessionList(rows as ListedSession[], P).map((c) => c.key))
  })

  it('falls back to the title it had when the row carries no label', async () => {
    const user = userEvent.setup()
    renderShell(
      '/home',
      shellRpc([
        sessionRow(P, { display_name: 'Parent' }),
        sessionRow(C_DONE, { parentSessionKey: P }),
      ]),
    )
    await screen.findByRole('link', { name: /Parent/ })
    await user.click(screen.getByRole('button', { name: 'Show child sessions' }))
    // An unnamed session: "New conversation" with its key label beside it, as before.
    expect(within(rowLink(C_DONE)).getByText('New conversation')).toBeInTheDocument()
    expect(rowLink(C_DONE)).toHaveTextContent('subagent · 7f3a91c2')
    expect(rowLink(C_DONE)).not.toHaveAttribute('title')
  })
})

describe('top-level rows', () => {
  it('are unchanged: the channel tile, no avatar, no state words', async () => {
    renderShell('/home', shellRpc(family()))
    await screen.findByRole('link', { name: /Launch plan review/ })
    for (const key of [P, OTHER]) {
      expect(rowLink(key).querySelector('.session-tile')).not.toBeNull()
      expect(rowLink(key).querySelector('[data-slot="subagent-avatar"]')).toBeNull()
      expect(rowLink(key).querySelector('[data-child-status]')).toBeNull()
      expect(rowLink(key)).not.toHaveAttribute('title')
    }
    // Collapsed by default, with the count and the running note.
    expect(item(C_DONE)).toBeNull()
    expect(
      within(rowLink(P)).getByText(/6 child sessions, a child session is running/),
    ).toBeTruthy()
  })

  it('keep a child whose parent is not listed at the top level', async () => {
    renderShell(
      '/home',
      shellRpc([
        sessionRow(C_DONE, {
          parent_session_key: 'agent:main:webchat:not-loaded',
          origin: { task: 'Compare pricing tiers' },
          last_task: { status: 'succeeded' },
        }),
      ]),
    )
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    expect(item(C_DONE)!.parentElement!.closest('li')).toBeNull()
  })
})

describe('a subagent at the top level', () => {
  // Its parent is outside the loaded window: no row to sit under.
  const orphan = () =>
    sessionRow(C_DONE, {
      parent_session_key: 'agent:main:webchat:not-loaded',
      origin: { task: 'Compare pricing tiers' },
      last_task: { status: 'succeeded' },
    })

  it('shows the label, avatar and state it would have under its parent, not its key', async () => {
    renderShell('/home', shellRpc([orphan()]))
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    const row = rowLink(C_DONE)
    expect(within(row).getByText('Compare pricing tiers')).toBeInTheDocument()
    expect(row).toHaveAttribute('title', 'Compare pricing tiers')
    expect(row).not.toHaveTextContent('subagent · 7f3a91c2')
    await waitFor(() => expect(avatarOf(C_DONE)).not.toBeNull())
    expect(avatarOf(C_DONE)).toHaveAttribute('data-avatar', avatarId(avatarFor(C_DONE)))
    expect(row.querySelector('.session-tile')).toBeNull()
    await waitFor(() => expect(row.querySelector('[data-child-status]')).toHaveTextContent('Done'))
    expect(row.querySelector('.ws-subagent-badge')).toHaveAttribute('data-status', 'done')
  })

  it('is found by that label, and the row found shows it', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc([orphan(), sessionRow(OTHER, { display_name: 'Weekly digest' })]))
    const input = await screen.findByRole('searchbox', { name: 'Filter sessions' })
    await waitFor(() => expect(item(OTHER)).not.toBeNull())
    await user.type(input, 'pricing')
    await waitFor(() => expect(item(OTHER)).toBeNull())
    expect(within(rowLink(C_DONE)).getByText('Compare pricing tiers')).toBeInTheDocument()
  })
})

describe('what is open', () => {
  it('opens the parents of the session on screen', async () => {
    renderShell(sessionKeyToPath(G), shellRpc(family()))
    await waitFor(() => expect(item(G)).not.toBeNull())
    expect(rowLink(G)).toHaveAttribute('aria-current', 'page')
    expect(within(rowLink(G)).getByText('Check the samples in the guide')).toBeInTheDocument()
    // Siblings of the path are there too; the unrelated row is untouched.
    expect(item(C_DONE)).not.toBeNull()
    expect(within(item(P)!).getAllByRole('button', { name: 'Hide child sessions' })).toHaveLength(2)
  })

  it('opens the parent when a child is opened from elsewhere, as the Session tab does', async () => {
    const { router } = renderShell(sessionKeyToPath(P), shellRpc(family()))
    await screen.findByRole('link', { name: /Launch plan review/ })
    expect(item(C_STOP)).toBeNull()
    // The Session tab's row is a link to the child's URL: the same navigation.
    await router.navigate(sessionKeyToPath(C_STOP))
    await waitFor(() => expect(item(C_STOP)).not.toBeNull())
    expect(rowLink(C_STOP)).toHaveAttribute('aria-current', 'page')
  })

  it('lets the parent be closed again by hand', async () => {
    const user = userEvent.setup()
    renderShell(sessionKeyToPath(C_DONE), shellRpc(family()))
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    await user.click(within(item(P)!).getAllByRole('button', { name: 'Hide child sessions' })[0]!)
    expect(item(C_DONE)).toBeNull()
  })

  it('opens a parent closed by hand again when a sibling is opened directly', async () => {
    const user = userEvent.setup()
    const { router } = renderShell(sessionKeyToPath(C_DONE), shellRpc(family()))
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    await user.click(within(item(P)!).getAllByRole('button', { name: 'Hide child sessions' })[0]!)
    expect(item(C_STOP)).toBeNull()
    // A link from elsewhere, or Back: the same parents, another session.
    await router.navigate(sessionKeyToPath(C_STOP))
    await waitFor(() => expect(item(C_STOP)).not.toBeNull())
    expect(rowLink(C_STOP)).toHaveAttribute('aria-current', 'page')
    // Closed again, it stays closed while that session is the open one.
    await user.click(within(item(P)!).getAllByRole('button', { name: 'Hide child sessions' })[0]!)
    expect(item(C_STOP)).toBeNull()
  })

  it('does not reopen a closed parent for a session outside it', async () => {
    const user = userEvent.setup()
    const { router } = renderShell(sessionKeyToPath(C_DONE), shellRpc(family()))
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    await user.click(within(item(P)!).getAllByRole('button', { name: 'Hide child sessions' })[0]!)
    await router.navigate(sessionKeyToPath(OTHER))
    await waitFor(() => expect(rowLink(OTHER)).toHaveAttribute('aria-current', 'page'))
    expect(item(C_DONE)).toBeNull()
  })
})

describe('filters', () => {
  it('find a child by its label and show it under its parent, opened', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc(family()))
    const input = await screen.findByRole('searchbox', { name: 'Filter sessions' })
    await screen.findByRole('link', { name: /Launch plan review/ })
    await user.type(input, 'guide')
    await waitFor(() => expect(item(G)).not.toBeNull())
    expect(item(P)!.contains(item(C_RUN))).toBe(true)
    expect(item(C_RUN)!.contains(item(G))).toBe(true)
    expect(item(C_DONE)).toBeNull()
    expect(item(OTHER)).toBeNull()
    // With the filter gone the parent is closed again, as it was.
    await user.clear(input)
    await waitFor(() => expect(item(OTHER)).not.toBeNull())
    expect(item(C_RUN)).toBeNull()
  })

  it('let a parent opened by the filter be closed by hand', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc(family()))
    const input = await screen.findByRole('searchbox', { name: 'Filter sessions' })
    await screen.findByRole('link', { name: /Launch plan review/ })
    await user.type(input, 'pricing')
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    await user.click(within(item(P)!).getByRole('button', { name: 'Hide child sessions' }))
    expect(item(C_DONE)).toBeNull()
  })
})

describe('renaming a subagent', () => {
  async function openRename(user: ReturnType<typeof userEvent.setup>) {
    await openParent(user)
    // The row's menu and dialogs call it what the row shows.
    await user.click(screen.getByRole('button', { name: 'Actions for Compare pricing tiers' }))
    await user.click(
      within(await screen.findByRole('menu')).getByRole('menuitem', { name: 'Rename' }),
    )
    return screen.getByRole('textbox', { name: 'Session name' })
  }

  it('starts from the label the row shows and sends nothing when saved untouched', async () => {
    const user = userEvent.setup()
    const rpc = shellRpc(family()).handle('sessions.rename', { ok: true })
    renderShell('/home', rpc)
    const field = await openRename(user)
    expect(field).toHaveValue('Compare pricing tiers')
    await user.type(field, '{Enter}')
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Session name' })).toBeNull())
    expect(rpc.callsTo('sessions.rename')).toEqual([])
    expect(within(rowLink(C_DONE)).getByText('Compare pricing tiers')).toBeInTheDocument()
  })

  it('sends what was typed over the label', async () => {
    const user = userEvent.setup()
    const rpc = shellRpc(family()).handle('sessions.rename', { ok: true })
    renderShell('/home', rpc)
    const field = await openRename(user)
    await user.clear(field)
    await user.type(field, 'Pricing table{Enter}')
    await waitFor(() =>
      expect(rpc.callsTo('sessions.rename')).toEqual([{ key: C_DONE, name: 'Pricing table' }]),
    )
  })
})

describe('the rail’s agent filter', () => {
  const C_OTHER_AGENT = 'agent:research:subagent:5c2e11d9'
  const rows = () => [...family(), sub(C_OTHER_AGENT, P, 'Survey the field', 'succeeded', 8 * MIN)]
  const nestedUnder = (parent: string) =>
    [...item(parent)!.querySelectorAll(':scope > ul > li')].map((li) =>
      li.getAttribute('data-session-key'),
    )

  it('keeps that agent’s subagent under its parent, kept to carry it', async () => {
    renderShell('/home', shellRpc(rows()))
    await screen.findByRole('link', { name: /Launch plan review/ })
    act(() => useShell.getState().setFilters({ agent: 'research' }))
    await waitFor(() => expect(item(C_OTHER_AGENT)).not.toBeNull())
    // The parent is another agent's: there for context, opened, with only the match.
    expect(nestedUnder(P)).toEqual([C_OTHER_AGENT])
    expect(within(rowLink(C_OTHER_AGENT)).getByText('Survey the field')).toBeInTheDocument()
    expect(item(OTHER)).toBeNull()
    expect(document.querySelectorAll('li[data-session-key]')).toHaveLength(2)
  })
})

describe('a parent that is deleted', () => {
  it('leaves its subagents as rows of their own, still told as subagents', async () => {
    const user = userEvent.setup()
    const sessions = family()
    const rpc = shellRpc()
      .handle('sessions.list', () => ({ sessions: structuredClone(sessions) }))
      .handle('sessions.delete', (p: { key?: string }) => {
        sessions.splice(
          sessions.findIndex((s) => s.key === p.key),
          1,
        )
        return { deleted: [p.key], errors: [] }
      })
    renderShell('/home', rpc)
    await user.click(await screen.findByRole('button', { name: 'Actions for Launch plan review' }))
    await user.click(
      within(await screen.findByRole('menu')).getByRole('menuitem', { name: 'Delete' }),
    )
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('button', { name: /Delete/ }))
    await waitFor(() => expect(item(P)).toBeNull())
    await waitFor(() => expect(avatarOf(C_DONE)).not.toBeNull())
    const top = [...document.querySelectorAll('section > ul > li')].map((li) =>
      li.getAttribute('data-session-key'),
    )
    // Newest first like any session; the grandchild still under its own parent.
    expect(top).toEqual([C_RUN, C_WAIT, C_FAIL, C_STOP, C_DONE, OTHER])
    expect(within(rowLink(C_DONE)).getByText('Compare pricing tiers')).toBeInTheDocument()
    expect(rowLink(C_RUN)).toHaveTextContent('1')
    expect(item(G)).toBeNull()
  })
})

describe('a parent closed by hand under a filter', () => {
  it('opens again for the next filter, whose only matches are under it', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc(family()))
    const input = await screen.findByRole('searchbox', { name: 'Filter sessions' })
    await screen.findByRole('link', { name: /Launch plan review/ })
    await user.type(input, 'pricing')
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    await user.click(within(item(P)!).getByRole('button', { name: 'Hide child sessions' }))
    expect(item(C_DONE)).toBeNull()
    await user.clear(input)
    await user.type(input, 'samples')
    await waitFor(() => expect(item(G)).not.toBeNull())
    expect(within(rowLink(G)).getByText('Check the samples in the guide')).toBeInTheDocument()
  })

  it('opens again as the words of the filter change', async () => {
    const user = userEvent.setup()
    renderShell('/home', shellRpc(family()))
    const input = await screen.findByRole('searchbox', { name: 'Filter sessions' })
    await screen.findByRole('link', { name: /Launch plan review/ })
    await user.type(input, 'pricing')
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    await user.click(within(item(P)!).getByRole('button', { name: 'Hide child sessions' }))
    await user.type(input, '{Backspace}')
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
  })

  it('stays closed while that filter stays', async () => {
    const user = userEvent.setup()
    const { queryClient } = renderShell('/home', shellRpc(family()))
    const input = await screen.findByRole('searchbox', { name: 'Filter sessions' })
    await screen.findByRole('link', { name: /Launch plan review/ })
    await user.type(input, 'pricing')
    await waitFor(() => expect(item(C_DONE)).not.toBeNull())
    await user.click(within(item(P)!).getByRole('button', { name: 'Hide child sessions' }))
    // A refetch of the list is not a change of filter.
    await queryClient.invalidateQueries()
    expect(item(C_DONE)).toBeNull()
    expect(within(item(P)!).getByRole('button', { name: 'Show child sessions' })).toBeTruthy()
  })
})

describe('the first load', () => {
  // The session list is in the console's first chunk; the avatar generator
  // must reach it only through a dynamic import.
  const source = (file: string) => readFileSync(`src/web/shell/${file}`, 'utf8')
  const staticImports = (text: string) =>
    [...text.matchAll(/^import\s[^;]*?from\s+'([^']+)'/gms)].map((m) => m[1])

  it('does not import the avatar generator into the session list statically', () => {
    for (const file of ['SessionList.tsx', 'session-list.ts']) {
      const imports = staticImports(source(file))
      expect(imports.length).toBeGreaterThan(3)
      expect(
        imports.filter((path) => /avatar|SessionChildMark|panels\/session/i.test(path ?? '')),
      ).toEqual([])
    }
    expect(source('SessionList.tsx')).toMatch(/import\('\.\/SessionChildMark'\)/)
    expect(staticImports(source('SessionChildMark.tsx'))).toContain(
      '@/web/features/chat/panels/session/SubagentAvatar',
    )
  })
})

describe('Session tree: the shared state glyphs', () => {
  beforeEach(() => resetShellState())

  it('marks a session with a pending approval or question as needing you', async () => {
    useApprovals
      .getState()
      .setFromPoll(
        [{ id: 'a1', namespace: 'exec', toolName: 'shell', command: 'ls', sessionKey: OTHER }],
        'prompt',
      )
    renderShell('/home', shellRpc([sessionRow(OTHER), sessionRow('agent:main:webchat:quiet')]))
    const asking = await screen.findByRole('link', { name: /other/ })
    expect(
      within(asking.closest('li')!).getByRole('img', { name: 'Needs you' }),
    ).toBeInTheDocument()
    const quiet = screen.getByRole('link', { name: /quiet/ })
    expect(within(quiet.closest('li')!).queryByRole('img', { name: 'Needs you' })).toBeNull()
  })
})

describe('dragging a pin', () => {
  /** A drag from one element onto another, as the browser tells of it. */
  function drag(from: Element, onto: Element) {
    const data = new Map<string, string>()
    const dataTransfer = {
      setData: (type: string, value: string) => data.set(type, value),
      getData: (type: string) => data.get(type) ?? '',
      get types() {
        return [...data.keys()]
      },
    }
    fireEvent.dragStart(from, { dataTransfer })
    // Where nothing takes it, the browser drops nothing.
    if (!fireEvent.dragOver(onto, { dataTransfer })) fireEvent.drop(onto, { dataTransfer })
  }
  const LAST = 'agent:main:webchat:last'
  const pinned = (at: number) => ({ pinned: true, pinned_at: at, updated_at: NOW - at })
  const pins = () =>
    [...document.querySelectorAll('section:first-of-type > ul > li')].map((li) =>
      li.getAttribute('data-session-key'),
    )

  it('puts it in the place of the pin it is dropped on, or on an open child of', async () => {
    const user = userEvent.setup()
    const rows = family().map((row) =>
      row.key === P ? { ...row, ...pinned(1) } : row.key === OTHER ? { ...row, ...pinned(2) } : row,
    )
    const last = sessionRow(LAST, { display_name: 'Last pin', ...pinned(3) })
    renderShell('/home', shellRpc([...rows, last]))
    await openParent(user)
    expect(pins()).toEqual([P, OTHER, LAST])
    expect(item(LAST)).toHaveAttribute('draggable', 'true')
    drag(rowLink(LAST), rowLink(OTHER))
    await waitFor(() => expect(pins()).toEqual([P, LAST, OTHER]))
    drag(rowLink(OTHER), rowLink(C_DONE))
    await waitFor(() => expect(pins()).toEqual([OTHER, P, LAST]))
  })
})
