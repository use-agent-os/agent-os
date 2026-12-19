import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { RpcError } from '@/lib/ws-rpc'
import { useConnection } from '@/stores/connection'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'

beforeEach(resetShellState)
afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

const UPDATE = 'learning.preferences.update'
const LIST = 'learning.preferences.list'

type Item = Record<string, unknown>

/** jsdom's Blob has no `text()`; its FileReader reads the same bytes. */
function blobText(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result as string)
    reader.onerror = () => reject(reader.error)
    reader.readAsText(blob)
  })
}

function item(extra: Item): Item {
  return {
    id: 'p1',
    agentId: 'main',
    preference: 'reply_language',
    variant: 'vi',
    status: 'pending',
    reason: 'You asked for Vietnamese replies in 3 separate conversations.',
    instruction: 'Reply in Vietnamese unless asked otherwise.',
    createdAt: '2026-12-01T10:00:00Z',
    decidedAt: '',
    variants: ['vi', 'en'],
    count: 3,
    kind: 'preference',
    ...extra,
  }
}

const accepted = item({
  id: 'a1',
  preference: 'answer_length',
  variant: 'long',
  variants: ['long', 'short'],
  status: 'accepted',
  instruction: 'Give detailed answers.',
  reason: 'Asked for more detail in 4 conversations.',
  count: 4,
  decidedAt: '2026-12-02T10:00:00Z',
})

const correction = item({
  id: 'c1',
  kind: 'correction',
  preference: 'answer_length',
  variant: 'short',
  variants: ['short', 'long'],
  instruction: 'Keep answers short.',
  reason: 'You asked for shorter answers after the detailed ones in 3 conversations.',
  supersedes: 'a1',
})

const workflow = item({
  id: 'w1',
  kind: 'workflow',
  agentId: 'research',
  preference: 'search_then_summarize',
  variant: 'web_search>summarize',
  variants: ['web_search>summarize', 'web_search>fetch>summarize'],
  instruction: 'When researching, search the web first, then summarize.',
  reason: 'The same steps ran in this order in 3 conversations.',
  steps: ['web_search', 'summarize'],
  draft: '---\nname: search-then-summarize\n---\n\n1. web_search\n2. summarize\n',
})

function state(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    enabled: true,
    activatedAt: '2026-11-30T09:00:00Z',
    revision: 'r1',
    items: [item({}), accepted, correction, workflow],
    suppressed: {},
    ...extra,
  }
}

/** A gateway that keeps the learning state and answers updates like the real one. */
function learningRpc(initial: Record<string, unknown> = state()) {
  let current = structuredClone(initial)
  let n = 1
  const rpc = shellRpc()
    .handle(LIST, () => structuredClone(current))
    .handle(UPDATE, (p: Record<string, unknown>) => {
      if (p.revision !== current.revision) {
        const err = new RpcError('learning state changed; reload and review again')
        err.code = 'learning.stale_revision'
        throw err
      }
      current = { ...current, revision: `r${++n}` }
      if (p.action === 'enable') current.enabled = true
      if (p.action === 'disable') current.enabled = false
      return structuredClone(current)
    })
  return rpc
}

async function openLearning(rpc = learningRpc()) {
  renderShell('/settings/learning', rpc)
  await screen.findByRole('heading', { name: 'Learning', level: 1 })
  return rpc
}

describe('Settings › Learning', () => {
  it('is listed under Capabilities and starts off with an explicit opt-in', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning(
      learningRpc(state({ enabled: false, activatedAt: '', items: [] })),
    )
    expect(await screen.findByText('Learning is off')).toBeInTheDocument()
    const toggle = screen.getByRole('switch', { name: 'Learn from my conversations' })
    expect(toggle).not.toBeChecked()
    await user.click(toggle)
    const confirm = await screen.findByRole('alertdialog')
    expect(within(confirm).getByText(/never stores what you wrote/i)).toBeInTheDocument()
    expect(rpc.callsTo(UPDATE)).toEqual([])
    await user.click(within(confirm).getByRole('button', { name: 'Turn on learning' }))
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([{ action: 'enable', confirmed: true, revision: 'r1' }]),
    )
    expect(await screen.findByRole('switch', { name: 'Learn from my conversations' })).toBeChecked()
  })

  it('turning learning back on lists the accepted preferences that apply again', async () => {
    // Review (#4470): the CLI listed them; the console's confirmation did not.
    const user = userEvent.setup()
    const kept = item({ ...accepted, id: 'a2', agentId: 'ops', instruction: 'Reply in English.' })
    const rpc = await openLearning(learningRpc(state({ enabled: false, items: [accepted, kept] })))
    await user.click(await screen.findByRole('switch', { name: 'Learn from my conversations' }))
    const confirm = await screen.findByRole('alertdialog')
    const list = within(confirm).getByRole('list', {
      name: '2 preferences you accepted earlier apply again',
    })
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual(['main: Give detailed answers.', 'ops: Reply in English.'])
    expect(within(confirm).getByText(/revoke any you no longer want/i)).toBeInTheDocument()
    await user.click(within(confirm).getByRole('button', { name: 'Turn on learning' }))
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([{ action: 'enable', confirmed: true, revision: 'r1' }]),
    )
  })

  it('a first opt-in has nothing to list', async () => {
    const user = userEvent.setup()
    await openLearning(learningRpc(state({ enabled: false, items: [] })))
    await user.click(await screen.findByRole('switch', { name: 'Learn from my conversations' }))
    const confirm = await screen.findByRole('alertdialog')
    expect(within(confirm).queryByRole('list')).toBeNull()
    expect(within(confirm).queryByText(/apply again/i)).toBeNull()
  })

  it('cancelling the opt-in sends nothing', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning(learningRpc(state({ enabled: false, items: [] })))
    await user.click(await screen.findByRole('switch', { name: 'Learn from my conversations' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }),
    )
    expect(rpc.callsTo(UPDATE)).toEqual([])
  })

  it('turns learning off only after warning what is deleted', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning()
    const toggle = await screen.findByRole('switch', { name: 'Learn from my conversations' })
    await user.click(toggle)
    const confirm = await screen.findByRole('alertdialog', { name: 'Turn off learning?' })
    expect(rpc.callsTo(UPDATE)).toEqual([])
    expect(within(confirm).getByText(/suggestions waiting for review are deleted/i)).toBeVisible()
    expect(within(confirm).getByText(/counting starts over/i)).toBeVisible()
    expect(within(confirm).getByText(/agents stop using them/i)).toBeVisible()
    expect(within(confirm).queryByText(/pause/i)).toBeNull()

    await user.click(within(confirm).getByRole('button', { name: 'Cancel' }))
    expect(rpc.callsTo(UPDATE)).toEqual([])
    expect(toggle).toBeChecked()

    await user.click(toggle)
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: 'Turn off and delete suggestions',
      }),
    )
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([{ action: 'disable', confirmed: true, revision: 'r1' }]),
    )
    expect(
      await screen.findByText('Learning is off. Suggestions waiting for review were deleted.'),
    ).toBeInTheDocument()
  })

  it('shows an empty state once on, saying what it waits for', async () => {
    await openLearning(learningRpc(state({ items: [] })))
    expect(await screen.findByText('Nothing learned yet')).toBeInTheDocument()
    expect(
      screen.getByText(
        'A suggestion appears after the same habit shows up in 3 separate conversations.',
      ),
    ).toBeInTheDocument()
  })

  it('shows a load error with Retry, and recovers', async () => {
    const user = userEvent.setup()
    let fail = true
    const rpc = shellRpc().handle(LIST, () => {
      if (fail) throw new Error('boom')
      return state({ items: [] })
    })
    renderShell('/settings/learning', rpc)
    const alert = await screen.findByRole('alert')
    expect(within(alert).getByText("Couldn't load what was learned")).toBeInTheDocument()
    expect(within(alert).getByText('boom')).toBeInTheDocument()
    fail = false
    await user.click(within(alert).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Nothing learned yet')).toBeInTheDocument()
  })

  it('says so when the gateway has no learning methods', async () => {
    const rpc = shellRpc().handle(LIST, () => {
      const err = new RpcError('unknown method')
      err.code = 'METHOD_NOT_FOUND'
      throw err
    })
    renderShell('/settings/learning', rpc)
    expect(
      await screen.findByText('This gateway does not support learning yet'),
    ).toBeInTheDocument()
  })

  it('says only the owner console can manage learning when refused', async () => {
    const rpc = shellRpc().handle(LIST, () => {
      const err = new RpcError('operator required')
      err.code = 'learning.operator_required'
      throw err
    })
    renderShell('/settings/learning', rpc)
    expect(
      await screen.findByText(/Only the owner's console can see or change/),
    ).toBeInTheDocument()
  })

  it('explains the evidence of a suggestion', async () => {
    await openLearning()
    const review = await screen.findByRole('region', { name: 'Waiting for your review' })
    const card = within(review).getByRole('article', {
      name: 'Reply in Vietnamese unless asked otherwise.',
    })
    expect(within(card).getByText('Seen in 3 separate conversations')).toBeInTheDocument()
    expect(
      within(card).getByText('You asked for Vietnamese replies in 3 separate conversations.'),
    ).toBeInTheDocument()
    expect(within(card).getByText('Preference')).toBeInTheDocument()
    expect(within(card).getByText('main')).toBeInTheDocument()
  })

  it('accepts only after showing the exact text that will reach the agent', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning()
    const card = await screen.findByRole('article', {
      name: 'Reply in Vietnamese unless asked otherwise.',
    })
    await user.click(within(card).getByRole('button', { name: 'Review' }))
    const dialog = await screen.findByRole('dialog', { name: 'Review before accepting' })
    expect(within(dialog).getByText('Reply in Vietnamese unless asked otherwise.')).toBeVisible()
    expect(rpc.callsTo(UPDATE)).toEqual([])
    await user.click(within(dialog).getByRole('button', { name: 'Accept' }))
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([
        { action: 'accept', id: 'p1', confirmed: true, revision: 'r1' },
      ]),
    )
  })

  it('reviews a correction side by side with the preference it replaces', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning()
    const card = await screen.findByRole('article', { name: 'Keep answers short.' })
    expect(within(card).getByText('Correction')).toBeInTheDocument()
    expect(within(card).getByText(/Replaces: Give detailed answers\./)).toBeInTheDocument()
    await user.click(within(card).getByRole('button', { name: 'Review' }))
    const dialog = await screen.findByRole('dialog', { name: 'Review before replacing' })
    const before = within(dialog).getByRole('group', { name: 'In use now' })
    const after = within(dialog).getByRole('group', { name: 'Replaced with' })
    expect(within(before).getByText('Give detailed answers.')).toBeInTheDocument()
    expect(within(after).getByText('Keep answers short.')).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Replace' }))
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([
        { action: 'accept', id: 'c1', confirmed: true, revision: 'r1' },
      ]),
    )
  })

  it('edits a suggestion by choosing another variant', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning()
    const card = await screen.findByRole('article', {
      name: 'Reply in Vietnamese unless asked otherwise.',
    })
    await user.click(within(card).getByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog', { name: 'Edit suggestion' })
    expect(within(dialog).getByRole('radio', { name: 'vi' })).toBeChecked()
    const save = within(dialog).getByRole('button', { name: 'Save' })
    expect(save).toBeDisabled()
    await user.click(within(dialog).getByRole('radio', { name: 'en' }))
    await user.click(save)
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([
        { action: 'edit', id: 'p1', variant: 'en', confirmed: true, revision: 'r1' },
      ]),
    )
  })

  it('shows a workflow draft with ordered steps, edits it and exports markdown without installing', async () => {
    const user = userEvent.setup()
    const created: Blob[] = []
    // jsdom has no URL.createObjectURL/revokeObjectURL, so there is nothing to
    // spy on: install stubs for this test and put the originals back after.
    const original = { create: URL.createObjectURL, revoke: URL.revokeObjectURL }
    onTestFinished(() => {
      Object.assign(URL, { createObjectURL: original.create, revokeObjectURL: original.revoke })
    })
    Object.assign(URL, {
      createObjectURL: vi.fn((blob: Blob) => {
        created.push(blob)
        return 'blob:draft'
      }),
      revokeObjectURL: vi.fn(),
    })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const rpc = await openLearning()
    const card = await screen.findByRole('article', {
      name: 'When researching, search the web first, then summarize.',
    })
    expect(within(card).getByText('Workflow draft')).toBeInTheDocument()
    const steps = within(card).getByRole('list', { name: 'Steps, in order' })
    expect(
      within(steps)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual(['web_search', 'summarize'])
    expect(within(card).getByText(/not installed and never runs/)).toBeInTheDocument()

    await user.click(within(card).getByRole('button', { name: 'Export markdown' }))
    expect(click).toHaveBeenCalledTimes(1)
    const anchor = click.mock.instances[0] as unknown as HTMLAnchorElement
    expect(anchor.download).toBe('search_then_summarize.md')
    expect(created).toHaveLength(1)
    expect(created[0]!.type).toBe('text/markdown;charset=utf-8')
    expect(await blobText(created[0]!)).toBe(workflow.draft)
    expect(rpc.callsTo(UPDATE)).toEqual([])

    await user.click(within(card).getByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog', { name: 'Edit suggestion' })
    await user.click(within(dialog).getByRole('radio', { name: 'web_search>fetch>summarize' }))
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([
        {
          action: 'edit',
          id: 'w1',
          variant: 'web_search>fetch>summarize',
          confirmed: true,
          revision: 'r1',
        },
      ]),
    )
  })

  it('previews the new steps and draft of a correction to a workflow', async () => {
    const user = userEvent.setup()
    const acceptedFlow = { ...workflow, status: 'accepted', decidedAt: '2026-12-02T10:00:00Z' }
    const fix = item({
      id: 'wc1',
      kind: 'correction',
      agentId: 'research',
      preference: 'search_then_summarize',
      variant: 'web_search>fetch>summarize',
      variants: ['web_search>summarize', 'web_search>fetch>summarize'],
      instruction: 'When researching, search, fetch the pages, then summarize.',
      reason: 'You asked for different steps in 3 conversations.',
      supersedes: 'w1',
      steps: ['web_search', 'fetch', 'summarize'],
      draft: '---\nname: search-fetch-summarize\n---\n\n1. web_search\n2. fetch\n3. summarize\n',
    })
    await openLearning(learningRpc(state({ items: [acceptedFlow, fix] })))
    const card = await screen.findByRole('article', {
      name: 'When researching, search, fetch the pages, then summarize.',
    })
    expect(within(card).getByText('Correction')).toBeInTheDocument()
    const steps = within(card).getByRole('list', { name: 'Steps, in order' })
    expect(
      within(steps)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual(['web_search', 'fetch', 'summarize'])
    expect(within(card).getByText(/not installed and never runs/)).toBeInTheDocument()
    expect(within(card).getByText('Skill draft')).toBeInTheDocument()
    expect(within(card).getByRole('button', { name: 'Export markdown' })).toBeInTheDocument()

    await user.click(within(card).getByRole('button', { name: 'Review' }))
    const dialog = await screen.findByRole('dialog', { name: 'Review before replacing' })
    const reviewSteps = within(dialog).getByRole('list', { name: 'Steps, in order' })
    expect(within(reviewSteps).getAllByRole('listitem')).toHaveLength(3)
    expect(within(dialog).getByText(/does not install or run it/)).toBeInTheDocument()
  })

  it('shows no step list for a correction to a single habit', async () => {
    const habit = item({
      id: 'b1',
      kind: 'correction',
      preference: 'behavior:web_search',
      variant: 'always',
      variants: ['always', 'ask'],
      instruction: 'Search the web before answering.',
      steps: ['web_search'],
    })
    await openLearning(learningRpc(state({ items: [habit] })))
    const card = await screen.findByRole('article', { name: 'Search the web before answering.' })
    expect(within(card).queryByRole('list', { name: 'Steps, in order' })).toBeNull()
    expect(within(card).queryByText(/not installed and never runs/)).toBeNull()
  })

  it('dismisses a suggestion after confirming', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning()
    const card = await screen.findByRole('article', {
      name: 'Reply in Vietnamese unless asked otherwise.',
    })
    await user.click(within(card).getByRole('button', { name: 'Dismiss' }))
    const confirm = await screen.findByRole('alertdialog')
    expect(rpc.callsTo(UPDATE)).toEqual([])
    await user.click(within(confirm).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([
        { action: 'dismiss', id: 'p1', confirmed: true, revision: 'r1' },
      ]),
    )
  })

  it('revokes an accepted preference after confirming', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning()
    const inUse = await screen.findByRole('region', { name: 'In use' })
    const card = within(inUse).getByRole('article', { name: 'Give detailed answers.' })
    expect(within(card).queryByRole('button', { name: 'Review' })).toBeNull()
    await user.click(within(card).getByRole('button', { name: 'Revoke' }))
    const confirm = await screen.findByRole('alertdialog')
    // c1 waits to replace a1: revoking a1 removes it too (review #4470).
    expect(
      within(confirm).getByText(/correction waiting to replace it is removed too/i),
    ).toBeInTheDocument()
    await user.click(within(confirm).getByRole('button', { name: 'Revoke' }))
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([
        { action: 'revoke', id: 'a1', confirmed: true, revision: 'r1' },
      ]),
    )
  })

  it('revoking a preference with no correction waiting says nothing about one', async () => {
    const user = userEvent.setup()
    await openLearning(learningRpc(state({ items: [accepted] })))
    const inUse = await screen.findByRole('region', { name: 'In use' })
    const card = within(inUse).getByRole('article', { name: 'Give detailed answers.' })
    await user.click(within(card).getByRole('button', { name: 'Revoke' }))
    const confirm = await screen.findByRole('alertdialog')
    expect(within(confirm).getByText(/agent stops using it/i)).toBeInTheDocument()
    expect(within(confirm).queryByText(/correction/i)).toBeNull()
  })

  it('clears everything after confirming', async () => {
    const user = userEvent.setup()
    const rpc = await openLearning()
    await user.click(await screen.findByRole('button', { name: 'Clear everything' }))
    const confirm = await screen.findByRole('alertdialog')
    await user.click(within(confirm).getByRole('button', { name: 'Clear everything' }))
    await waitFor(() =>
      expect(rpc.callsTo(UPDATE)).toEqual([{ action: 'clear', confirmed: true, revision: 'r1' }]),
    )
  })

  it('a stale decision is refused, the list reloads and nothing is retried blindly', async () => {
    const user = userEvent.setup()
    const rpc = learningRpc()
    // Another console changed the state after this one loaded it.
    let listed = 0
    rpc.handle(LIST, () => (++listed === 1 ? state() : state({ revision: 'r9' })))
    await openLearning(rpc)
    const card = await screen.findByRole('article', {
      name: 'Reply in Vietnamese unless asked otherwise.',
    })
    rpc.handle(UPDATE, () => {
      const err = new RpcError('stale')
      err.code = 'learning.stale_revision'
      throw err
    })
    await user.click(within(card).getByRole('button', { name: 'Review' }))
    const dialog = await screen.findByRole('dialog', { name: 'Review before accepting' })
    await user.click(within(dialog).getByRole('button', { name: 'Accept' }))
    expect(
      await screen.findByText(/changed since you opened it.*review it again/i),
    ).toBeInTheDocument()
    await waitFor(() => expect(listed).toBe(2))
    expect(rpc.callsTo(UPDATE)).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  it('a failed decision shows the error and can be tried again', async () => {
    const user = userEvent.setup()
    const rpc = learningRpc()
    let fail = true
    const real = rpc.handlers.get(UPDATE)!
    rpc.handle(UPDATE, (p: Record<string, unknown>) => {
      if (fail) throw new Error('disk full')
      return real(p)
    })
    await openLearning(rpc)
    await user.click(await screen.findByRole('switch', { name: 'Learn from my conversations' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: 'Turn off and delete suggestions',
      }),
    )
    const notice = await screen.findByText(/disk full/)
    fail = false
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(rpc.callsTo(UPDATE)).toHaveLength(2))
    await waitFor(() => expect(notice).not.toBeInTheDocument())
  })

  it('filters by agent', async () => {
    const user = userEvent.setup()
    await openLearning()
    const filter = await screen.findByRole('radiogroup', { name: 'Agent' })
    await user.click(within(filter).getByRole('radio', { name: 'research' }))
    expect(
      screen.getByRole('article', {
        name: 'When researching, search the web first, then summarize.',
      }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('article', { name: 'Reply in Vietnamese unless asked otherwise.' }),
    ).toBeNull()
  })

  it('lists what will not be suggested again', async () => {
    const user = userEvent.setup()
    await openLearning(learningRpc(state({ suppressed: { main: ['tone:formal'] } })))
    await user.click(await screen.findByText(/Not suggested again \(1\)/))
    expect(screen.getByText('tone:formal')).toBeInTheDocument()
  })

  it('disables every change with the reason while offline', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    await openLearning()
    useConnection.getState().setState('disconnected')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_100)
    })
    const toggle = screen.getByRole('switch', { name: 'Learn from my conversations' })
    expect(toggle).toBeDisabled()
    const review = screen.getAllByRole('button', { name: 'Review' })[0]!
    expect(review).toBeDisabled()
    expect(review).toHaveAccessibleDescription('The gateway is offline. Reconnect to use this.')
  })
})
