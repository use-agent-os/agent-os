// The Inbox's GitHub group: tickets that need the owner, each a link to where it
// is dealt with.
import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeAll, beforeEach, describe, expect, it } from 'vitest'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { useWaitingTickets } from '@/lib/waiting-tickets'
import { useApprovals } from '@/services/approval-monitor'
import { change, FakeChanges } from '@/test/web-change'
import { coded, ticket } from '@/test/web-github'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'

const READY = ticket(7, {
  stage: 'needs_you',
  stageReason: 'change_ready',
  change: { attempt: 1, state: 'ready' },
})
const FAILED = ticket(5, { stage: 'needs_you', stageReason: 'run_failed' })

const list = (tickets: WorkTicket[], more = false) =>
  act(() => useWaitingTickets.setState({ tickets, more }))
const group = async () =>
  (await screen.findByRole('heading', { name: /^GitHub/ })).closest('section')!

beforeAll(async () => {
  await Promise.all([
    import('@/web/features/inbox/InboxPage'),
    import('@/web/features/github/GitHubPage'),
    import('@/web/features/github/Review'),
  ])
}, 60_000)
beforeEach(() => resetShellState())

describe('GitHub tickets in the Inbox', () => {
  it('are one group, the changes to review first, each a link with why it waits', async () => {
    list([FAILED, READY])
    renderShell('/inbox')
    const rows = within(await group()).getAllByRole('article')
    expect(rows.map((row) => row.getAttribute('aria-label'))).toEqual([
      'GitHub: acme/site#7 Question 7',
      'GitHub: acme/site#5 Question 5',
    ])
    const [review, other] = rows.map((row) => within(row).getByRole('link'))
    expect(review).toHaveAttribute('href', '/github?review=t7')
    expect(review).toHaveTextContent('Change ready for review')
    expect(other).toHaveAttribute('href', '/github?ticket=t5')
    expect(other).toHaveTextContent('The run failed')
    expect(screen.getByText('2 waiting')).toBeInTheDocument()
  })

  it('come after what blocks an agent', async () => {
    useApprovals
      .getState()
      .setFromPoll([{ id: 'a1', namespace: 'exec', toolName: 'shell', command: 'ls' }], 'prompt')
    list([READY])
    renderShell('/inbox')
    await group()
    expect(screen.getAllByRole('article').map((row) => row.dataset.kind)).toEqual([
      'approval',
      'github',
    ])
  })

  it('open the review with the keyboard, in one step', async () => {
    const user = userEvent.setup()
    list([READY])
    renderShell('/inbox', new FakeChanges(change()).rpc)
    const link = within(await group()).getByRole('link')
    while (document.activeElement !== link) {
      await user.tab()
      expect(document.activeElement).not.toBe(document.body)
    }
    await user.keyboard('{Enter}')
    expect(
      await screen.findByRole('heading', { name: /^Change for #7/ }, { timeout: 5000 }),
    ).toBeInTheDocument()
  })

  it('leave by themselves once they no longer wait', async () => {
    list([FAILED, READY])
    renderShell('/inbox')
    await group()
    list([FAILED])
    await waitFor(() => expect(screen.queryByRole('article', { name: /#7/ })).toBeNull(), {
      timeout: 3000,
    })
    list([])
    expect(await screen.findByRole('heading', { name: 'All caught up' })).toBeInTheDocument()
  })

  it('are read again by Re-check', async () => {
    const user = userEvent.setup()
    list([READY])
    const rpc = shellRpc().handle('work.tickets', { tickets: [FAILED], nextCursor: null })
    renderShell('/inbox', rpc)
    await group()
    await user.click(screen.getByRole('button', { name: 'Re-check' }))
    expect(await screen.findByRole('article', { name: /#5/ })).toBeInTheDocument()
  })

  it('leave when Re-check learns that the gateway offers none', async () => {
    const user = userEvent.setup()
    list([READY])
    const rpc = shellRpc().handle('work.tickets', () => {
      throw coded('work.operator_required', 'GitHub work is the gateway owner’s')
    })
    renderShell('/inbox', rpc)
    await group()
    await user.click(screen.getByRole('button', { name: 'Re-check' }))
    expect(await screen.findByRole('heading', { name: 'All caught up' })).toBeInTheDocument()
  })

  it('are counted as "at least" when the gateway has more', async () => {
    const many = Array.from({ length: 100 }, (_, i) => ({ ...FAILED, ticketId: `m${i}` }))
    list(many, true)
    renderShell('/inbox')
    const heading = await screen.findByRole('heading', { name: /^GitHub/ })
    expect(within(heading).getByText('at least 100')).toBeInTheDocument()
    expect(screen.getByText('At least 100 waiting')).toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: 'Inbox, at least 100 items need attention' }),
    ).toHaveTextContent('99+')
    // Said when it grows, and beside the page in the list of pages.
    list([...many, READY], true)
    expect(await screen.findByText('At least 101 items need attention')).toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: 'Pages' }))
    const pages = await screen.findByRole('navigation', { name: 'Pages' })
    expect(within(pages).getByRole('link', { name: /^Inbox/ })).toHaveAccessibleDescription(
      /At least 101 items need attention/,
    )
  })

  it('show a hostile title as text, with a mark for what hides in it', async () => {
    const bidi = String.fromCodePoint(0x202e)
    list([{ ...READY, title: `<b>free</b>${bidi}gnp.exe` }])
    renderShell('/inbox')
    const row = within(await group()).getByRole('article')
    expect(row).toHaveAccessibleName('GitHub: acme/site#7 <b>free</b>[U+202E]gnp.exe')
    expect(row).toHaveTextContent('<b>free</b>U+202Egnp.exe')
    expect(row.querySelector('b')).toBeNull()
    expect(row.querySelector('.gr-mark')).toHaveTextContent('U+202E')
    expect(document.body.innerHTML).not.toContain(bidi)
  })
})
