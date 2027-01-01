import '@/test/web'
import { readFileSync } from 'node:fs'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { useOperatorStanding } from '@/lib/operator-standing'
import type { WorkChange } from '@/lib/protocol/work_change.generated'
import { SignCancelled } from '@/lib/passkey-request'
import { useSignPrompt } from '@/lib/sign-prompt'
import { useConnection } from '@/stores/connection'
import { change, checks, COMMIT, FakeChanges, PATCH, refused } from '@/test/web-change'
import { event, move, status, T0, ticket } from '@/test/web-github'
import { renderShell, resetShellState } from '@/test/web-shell'

function standing(proved: boolean | null, via: string | null = 'unbound'): void {
  useOperatorStanding.setState({
    known: proved !== null,
    proved: proved === true,
    via: proved ? null : via,
    presented: false,
    linkInvalid: false,
    linkUnusable: false,
  })
}

/** The lines the window is far from: those of the files with these names. */
let outOfView: string[] = []

/** As a browser reports what comes into view, which jsdom does not lay out. */
class Window {
  constructor(private readonly report: (entries: { isIntersecting: boolean }[]) => void) {}
  observe(lines: Element) {
    const away = outOfView.some((name) => lines.getAttribute('aria-label')?.endsWith(name))
    this.report([{ isIntersecting: !away }])
  }
  disconnect() {}
}

/** The styles of the page, for what only they decide. */
const css = readFileSync('src/web/styles/page-github-review.css', 'utf8')
/** The selectors of the rule that has *declaration*. */
function rule(declaration: string): string {
  const end = css.indexOf(declaration)
  expect(end, declaration).toBeGreaterThan(0)
  const start = Math.max(css.lastIndexOf('}', end), css.lastIndexOf('*/', end))
  return css.slice(start + (css[start] === '}' ? 1 : 2), css.lastIndexOf('{', end)).trim()
}

const PULL = { number: 12, url: 'https://github.com/acme/site/pull/12' }
const APPROVE = 'Approve and open draft pull request'

const area = (name: string) => document.querySelector<HTMLElement>(`[data-area="${name}"]`)!
const notices = () => document.querySelector<HTMLElement>('.gr-standing')!
const button = (name: string | RegExp) => screen.getByRole('button', { name })
/** What can be decided on the page now. */
const decisions = () =>
  area('decide')
    ? within(area('decide'))
        .queryAllByRole('button')
        .map((one) => one.textContent)
    : []

async function open(work: FakeChanges, path = '/github?review=t7') {
  const view = renderShell(path, work.rpc)
  await screen.findByRole('heading', { level: 1 })
  await waitFor(() => expect(document.querySelector('[data-slot="skeleton"]')).toBeNull())
  return view
}

async function press(name: string | RegExp) {
  await userEvent.click(button(name))
  return screen.findByRole('alertdialog')
}

// Else the first test waits for them, and a busy machine takes longer than a test may.
beforeAll(async () => {
  await import('@/web/features/github/route')
  await import('@/web/features/github/GitHubPage')
  await import('@/web/features/github/Review')
})
beforeEach(() => {
  resetShellState()
  standing(true)
  outOfView = []
  vi.stubGlobal('IntersectionObserver', Window)
})
afterEach(() => void vi.unstubAllGlobals())

describe('the way to the page and back', () => {
  it('leads from the ticket that has a change, and back to it', async () => {
    const work = new FakeChanges(change())
    await open(work, '/github?show=answered')
    const link = await screen.findByRole('link', { name: 'Review change for #7' })
    await userEvent.click(link)
    expect(await screen.findByRole('heading', { name: 'Change for #7', level: 1 })).toBeVisible()
    await userEvent.click(screen.getByRole('link', { name: 'Back to the ticket' }))
    // The ticket is open again, the filter is the same, the keyboard is on it.
    await screen.findByRole('region', { name: 'Details of #7' })
    expect(screen.getByRole('radio', { name: 'Answered' })).toBeChecked()
    await waitFor(() => expect(document.querySelector('button[data-ticket="t7"]')).toHaveFocus())
  })

  it('has no link on a ticket without a change', async () => {
    const work = new FakeChanges()
    await open(work, '/github?ticket=t7')
    await screen.findByRole('button', { name: /#7 Question 7/ })
    expect(screen.queryByRole('link', { name: /Review change/ })).toBeNull()
  })

  it.each([
    ['a ticket without a change', 't7', 'No change to review'],
    ['a ticket that is not there', 't9', 'No such ticket'],
  ])('says so for %s', async (_name, ticketId, title) => {
    await open(new FakeChanges(), `/github?review=${ticketId}`)
    expect(await screen.findByRole('heading', { name: title })).toBeVisible()
    expect(area('decide')).toBeNull()
  })

  it('says so on a gateway without it, and when the read fails', async () => {
    const old = new FakeChanges(change())
    old.rpc.methods = ['work.status', 'work.tickets']
    const { unmount } = await open(old)
    expect(screen.getByRole('heading', { name: 'Not available on this gateway' })).toBeVisible()
    unmount()
    const work = new FakeChanges(change())
    work.rpc.handle('work.change.get', () => {
      throw refused('work.operator_required', { via: 'token' })
    })
    await open(work)
    expect(await screen.findByRole('alert')).toHaveTextContent('This connection is an agent’s')
  })
})

describe('what is read', () => {
  it('comes in order: what happens, the check, the files, the texts, the decision', async () => {
    const work = new FakeChanges(change({ note: 'Name the port, please.' }))
    await open(work)
    expect(
      [...document.querySelectorAll('[data-area]')].map((el) => el.getAttribute('data-area')),
    ).toEqual(['plan', 'check', 'files', 'texts', 'decide'])
    const plan = area('plan')
    for (const text of [
      'pushes this commit to a branch in helper-bot’s fork, opens a draft pull request',
      'answers in #7',
      'acme/site',
      'main',
      'helper-bot:agentos/issue-7-t7',
      COMMIT,
      'a new one, as a draft',
      'Nothing of it is public.',
      'Name the port, please.',
    ]) {
      expect(plan).toHaveTextContent(text)
    }
    expect(within(plan).getByRole('link', { name: 'Thread #7 on GitHub' })).toHaveAttribute(
      'href',
      'https://github.com/acme/site/issues/7',
    )
    const texts = area('texts')
    for (const [name, text] of [
      ['Title of the pull request', 'Say which port'],
      ['Text of the pull request', 'Requested in #7. The README names the port now.'],
      ['Answer in #7', 'The README names the port now.'],
      ['Commit message', 'Say which port Requested in #7. Written by an AI agent.'],
    ] as const) {
      expect(within(texts).getByRole('group', { name })).toHaveTextContent(text)
    }
    expect(area('check')).toHaveTextContent('Passed')
    expect(area('check')).toHaveTextContent('make test took 12 s')
    expect(area('files')).toHaveTextContent('1 file, +1 −1')
    expect(await screen.findByRole('group', { name: 'Changed lines of README.md' })).toBeVisible()
  })

  it('says for a pull request that is there what is added to it, and what it keeps', async () => {
    const work = new FakeChanges(change({ pull: PULL }))
    await open(work)
    expect(area('plan')).toHaveTextContent('to the branch of pull request #12, and answers in #7')
    expect(within(area('plan')).getByRole('link', { name: /#12/ })).toHaveAttribute(
      'href',
      PULL.url,
    )
    const texts = area('texts')
    expect(texts).toHaveTextContent('Pull request #12 keeps the title and text it has.')
    expect(within(texts).queryByRole('group', { name: 'Title of the pull request' })).toBeNull()
    expect(within(texts).getByRole('group', { name: 'Answer in #7' })).toBeVisible()
    expect(decisions()).toEqual(['Approve and update pull request', 'Ask for changes', 'Discard'])
    const dialog = await press('Approve and update pull request')
    expect(dialog).toHaveTextContent('Update pull request #12?')
  })

  it('needs no unlock', async () => {
    standing(false)
    const work = new FakeChanges(change())
    await open(work)
    expect(await screen.findByRole('group', { name: 'Changed lines of README.md' })).toBeVisible()
    expect(area('texts')).toHaveTextContent('Requested in #7.')
  })

  it.each([
    [checks({ state: 'failed', exitCode: 2, output: '3 failed' }), 'Failed, exit 2'],
    [checks({ state: 'failed', exitCode: null }), 'needs too much memory or disk'],
    [checks({ state: 'timed_out', exitCode: null }), 'stopped at its time limit'],
    [checks({ state: 'not_started', exitCode: 127 }), 'Could not be started, exit 127'],
    [null, 'No check ran for this version.'],
  ])('shows a check that did not pass as that (%#)', async (result, words) => {
    // What the check printed says the opposite, and does not count.
    const said = result && { ...result, output: `PASSED\n${result.output}` }
    await open(new FakeChanges(change({ checks: said })))
    expect(area('check')).toHaveTextContent(words)
    expect(area('check').textContent).not.toMatch(/null|undefined/)
    expect(area('check').querySelector('[data-ov-tone="ok"]')).toBeNull()
    if (result) expect(area('check').querySelector('details')).toHaveAttribute('open')
  })

  it('says what is public, and never that nothing is after an approval', async () => {
    for (const [stands, words] of [
      [{ approvedAt: null, pushedAt: null }, 'Nothing of it is public.'],
      [{ approvedAt: T0, pushedAt: null }, 'its commit may be public in the agent’s fork already'],
      [{ approvedAt: T0, pushedAt: null }, 'A draft pull request may be open from it too'],
      [{ approvedAt: T0, pushedAt: T0 }, 'Its commit is public in the agent’s fork.'],
    ] as const) {
      // Ready again after publishing was refused: `approvedAt` is no approval.
      const { unmount } = await open(new FakeChanges(change({ ...stands })))
      expect(area('plan').querySelector('[data-public]')).toHaveTextContent(words)
      expect(decisions()).toContain(APPROVE)
      expect(notices()).not.toHaveTextContent('Approved')
      unmount()
    }
  })
})

describe('the decisions', () => {
  it('are three on a version that waits, and an approval names what was shown', async () => {
    const work = new FakeChanges(change())
    await open(work)
    expect(screen.getByText('Waiting for you')).toBeVisible()
    expect(notices()).toBeEmptyDOMElement()
    expect(decisions()).toEqual([APPROVE, 'Ask for changes', 'Discard'])
    await screen.findByRole('group', { name: 'Changed lines of README.md' })
    const dialog = await press(APPROVE)
    expect(dialog).toHaveTextContent('Open a draft pull request?')
    for (const text of ['acme/site', 'main', 'helper-bot:agentos/issue-7-t7', COMMIT]) {
      expect(dialog).toHaveTextContent(text)
    }
    expect(dialog).not.toHaveTextContent('publishing it anyway')
    expect(dialog).not.toHaveTextContent('never in view')
    expect(dialog).not.toHaveTextContent('Changes what runs by itself')
    // As much of the digest as one compares with what a signature names, and the end of it.
    expect(dialog).toHaveTextContent('Digestd10000000000…')
    expect(within(dialog).getByText('You cannot undo it.').tagName).toBe('STRONG')
    expect(
      within(dialog)
        .getAllByRole('button')
        .map((one) => one.textContent),
    ).toEqual(['Cancel', 'Approve'])
    expect(work.rpc.callsTo('work.change.approve')).toEqual([])
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(work.rpc.callsTo('work.change.approve')).toEqual([
      { ticketId: 't7', attempt: 1, commit: COMMIT, approvalDigest: 'd1'.padEnd(64, '0') },
    ])
    // The buttons are gone with it: the keyboard is where it says what came of it.
    const said = await screen.findByRole('heading', {
      name: 'Approved, publishing is not finished',
    })
    await waitFor(() => expect(said).toHaveFocus())
    expect(area('decide')).toBeNull()
    expect(area('plan')).toHaveTextContent('may be public in the agent’s fork already')
  })

  it.each([
    [checks({ state: 'failed', exitCode: 1 }), 'The checks failed (exit 1).'],
    [checks({ state: 'failed', exitCode: null }), 'when they need too much memory or disk'],
    [checks({ state: 'timed_out', exitCode: null }), 'stopped at their time limit'],
  ])(
    'name a check that did not pass before the approval, which works (%#)',
    async (result, words) => {
      const work = new FakeChanges(change({ checks: result }))
      await open(work)
      const dialog = await press(APPROVE)
      expect(dialog).toHaveTextContent(words)
      expect(dialog).toHaveTextContent('You are publishing it anyway.')
      expect(within(dialog).queryByRole('button', { name: 'Approve' })).toBeNull()
      expect(dialog).not.toHaveTextContent('null')
      await userEvent.click(within(dialog).getByRole('button', { name: 'Approve anyway' }))
      await waitFor(() => expect(work.versions[0]!.state).toBe('approved'))
    },
  )

  it('do nothing when they are called off, and the keyboard is back on the button', async () => {
    const work = new FakeChanges(change())
    await open(work)
    for (const [name, leave] of [
      [APPROVE, 'Cancel'],
      ['Ask for changes', 'Cancel'],
      ['Discard', 'Keep it'],
    ] as const) {
      const dialog = await press(name)
      await userEvent.click(within(dialog).getByRole('button', { name: leave }))
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
      await waitFor(() => expect(button(name)).toHaveFocus())
      await press(name)
      await userEvent.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
      await waitFor(() => expect(button(name)).toHaveFocus())
    }
    for (const what of ['approve', 'revise', 'discard']) {
      expect(work.rpc.callsTo(`work.change.${what}`)).toEqual([])
    }
  })

  it('ask for changes in the owner’s own words, which are kept until they are sent', async () => {
    const work = new FakeChanges(change())
    await open(work)
    let dialog = await press('Ask for changes')
    const field = () => within(dialog).getByRole('textbox', { name: 'What should be different?' })
    expect(field()).toHaveFocus()
    // The agent reads them, so nobody can promise that they stay out of its texts.
    expect(dialog).toHaveTextContent(
      'The agent reads your words and may repeat them in what becomes public, so write nothing private.',
    )
    expect(dialog).not.toHaveTextContent('not post')
    expect(dialog).toHaveTextContent('Nothing of it is public.')
    // Nothing to send yet.
    await userEvent.type(field(), '   ')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Send' }))
    expect(work.rpc.callsTo('work.change.revise')).toEqual([])
    await userEvent.clear(field())
    await userEvent.type(field(), 'Name the host too.')
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    dialog = await press('Ask for changes')
    expect(field()).toHaveValue('Name the host too.')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(work.rpc.callsTo('work.change.revise')).toEqual([
      { ticketId: 't7', attempt: 1, note: 'Name the host too.' },
    ])
    const said = await screen.findByRole('heading', { name: 'Replaced by a newer request' })
    await waitFor(() => expect(said).toHaveFocus())
    expect(area('decide')).toBeNull()
    // The other version takes no place unasked, and comes with a button.
    work.put(change({ attempt: 2, commit: 'e'.repeat(40), note: 'Name the host too.' }))
    act(() => work.change('changes'))
    await userEvent.click(await screen.findByRole('button', { name: 'Show the new version' }))
    expect(area('plan')).toHaveTextContent('e'.repeat(40))
    expect(area('plan')).toHaveTextContent('What you asked forName the host too.')
  })

  it('ask to look for the owner’s own words, on a version that answers some', async () => {
    const said = 'Check that the texts and the files do not repeat them.'
    const { unmount } = await open(new FakeChanges(change({ note: 'Name the host too.' })))
    expect(area('decide')).toHaveTextContent(said)
    unmount()
    const { unmount: next } = await open(new FakeChanges(change()))
    expect(area('decide')).not.toHaveTextContent(said)
    next()
    // Nothing is approved there, so there is nothing to look for.
    const work = new FakeChanges(
      change({ note: 'Name the host too.', state: 'superseded', approvalDigest: null }),
    )
    await open(work)
    await waitFor(() => expect(decisions()).toEqual(['Ask for changes']))
    expect(area('decide')).not.toHaveTextContent(said)
  })

  it('count the words as the gateway does, and do not send too many', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press('Ask for changes')
    const field = within(dialog).getByRole('textbox')
    // An emoji is one character, though two units of a JavaScript string.
    await userEvent.click(field)
    await userEvent.paste('\u{1F600}'.repeat(4_001))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('These are 4,001.')
    expect(field).toBeInvalid()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Send' }))
    expect(work.rpc.callsTo('work.change.revise')).toEqual([])
    await userEvent.clear(field)
    await userEvent.paste('\u{1F600}'.repeat(4_000))
    expect(within(dialog).queryByRole('alert')).toBeNull()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(work.rpc.callsTo('work.change.revise')).toHaveLength(1))
  })

  it('discard a change after it was asked for once more', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press('Discard')
    expect(dialog).toHaveTextContent('Discard this change?')
    expect(dialog).toHaveTextContent('a later version does not start from it')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Discard change' }))
    const said = await screen.findByRole('heading', { name: 'Discarded' })
    await waitFor(() => expect(said).toHaveFocus())
    expect(work.rpc.callsTo('work.change.discard')).toEqual([{ ticketId: 't7', attempt: 1 }])
    expect(area('decide')).toBeNull()
  })

  it('say that a pushed commit stays, whatever is decided', async () => {
    const work = new FakeChanges(
      change({ approvedAt: T0, pushedAt: T0, stateReason: 'publish_branch_moved' }),
    )
    await open(work)
    expect(notices()).toHaveTextContent('Publishing failed: somebody else changed its branch')
    expect(notices()).toHaveTextContent('Stop the ticket and ask again in the thread')
    for (const [name, leave] of [
      ['Ask for changes', 'Cancel'],
      ['Discard', 'Keep it'],
    ] as const) {
      const dialog = await press(name)
      expect(dialog).toHaveTextContent('Its commit is public in the agent’s fork.')
      expect(dialog).toHaveTextContent('look in acme/site on GitHub for one from helper-bot:')
      expect(dialog).not.toHaveTextContent('Nothing of it is public')
      await userEvent.click(within(dialog).getByRole('button', { name: leave }))
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    }
  })

  it('count the files that were not in view, however the owner got past them', async () => {
    const [file] = change().files
    const long = { ...file!, path: 'package-lock.json', added: 401, removed: 0 }
    const lines = Array.from({ length: 401 }, (_, i) => `+${i}`).join('\n')
    // One closed, one never read, one that loaded and was jumped over, one that was seen.
    const files = ['README.md', 'lost.md', 'far.md'].map((path) => ({ ...file!, path }))
    const work = new FakeChanges(change({ files: [long, ...files] }))
    work.patches = {
      'README.md': PATCH,
      'far.md': PATCH,
      'package-lock.json': `@@ -0,0 +1,401 @@\n${lines}\n`,
    }
    outOfView = ['far.md']
    await open(work)
    await screen.findByRole('group', { name: 'Changed lines of far.md' })
    await screen.findByText('Could not load the lines of this file')
    expect(await press(APPROVE)).toHaveTextContent('The lines of 3 files were never in view.')
    await userEvent.keyboard('{Escape}')
    // Read and closed again: it was in view, whatever is still in memory of it.
    const closed = document.querySelector<HTMLElement>('.gr-file-name')!
    await userEvent.click(closed)
    await screen.findByRole('group', { name: 'Changed lines of package-lock.json' })
    await userEvent.click(closed)
    expect(await press(APPROVE)).toHaveTextContent('The lines of 2 files were never in view.')
  })

  it('name the files that make something run by itself', async () => {
    const [file] = change().files
    const flagged = (path: string) => ({ ...file!, path, flags: ['automation'] })
    const many = [1, 2, 3, 4, 5, 6, 7].map((n) => flagged(`.github/workflows/${n}.yml`))
    const { unmount } = await open(new FakeChanges(change({ files: [file!, many[0]!] })))
    const dialog = await press(APPROVE)
    expect(dialog).toHaveTextContent('Changes what runs by itself, or who has to review:')
    expect(within(dialog).getByText('.github/workflows/1.yml')).toBeVisible()
    expect(within(dialog).queryByText('README.md')).toBeNull()
    unmount()
    await open(new FakeChanges(change({ files: many })))
    expect(await press(APPROVE)).toHaveTextContent('5.ymland 2 more')
  })

  it('are led to from the top of the page, never made there', async () => {
    const work = new FakeChanges(change())
    const { unmount } = await open(work)
    const head = document.querySelector<HTMLElement>('[data-page-header]')!
    expect(
      within(head)
        .getAllByRole('button')
        .map((one) => one.textContent),
    ).toEqual(['Go to your decision'])
    await userEvent.click(button('Go to your decision'))
    expect(screen.getByRole('heading', { name: 'Your decision' })).toHaveFocus()
    expect(screen.queryByRole('alertdialog')).toBeNull()
    unmount()
    await open(new FakeChanges(change({ state: 'published', approvalDigest: null })))
    expect(screen.queryByRole('button', { name: 'Go to your decision' })).toBeNull()
  })

  it.each([
    ['approve', APPROVE, 'Approve'],
    ['revise', 'Ask for changes', 'Send'],
    ['discard', 'Discard', 'Discard change'],
  ] as const)(
    'are not made by the second half of a double click: %s',
    async (what, name, confirm) => {
      const work = new FakeChanges(change())
      await open(work)
      const dialog = await press(name)
      const field = within(dialog).queryByRole('textbox')
      if (field) await userEvent.type(field, 'shorter')
      const yes = within(dialog).getByRole('button', { name: confirm })
      // It was meant for the button that opened the dialog.
      for (const detail of [2, 3]) fireEvent.click(yes, { detail })
      await act(async () => {})
      expect(work.rpc.callsTo(`work.change.${what}`)).toEqual([])
      expect(yes).toBeEnabled()
      // A key and a screen reader click with no count.
      fireEvent.click(yes, { detail: 0 })
      await waitFor(() => expect(work.rpc.callsTo(`work.change.${what}`)).toHaveLength(1))
    },
  )

  it('can be left when no answer comes, and the page tells how it ended', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const work = new FakeChanges(change())
      const answers: (() => void)[] = []
      work.rpc.handle('work.change.approve', async (params: Record<string, unknown>) => {
        await new Promise<void>((done) => answers.push(done))
        return work.approve(params)
      })
      await open(work)
      let dialog = await press(APPROVE)
      await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
      const later = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))
      await later(9_000)
      expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeDisabled()
      expect(dialog).not.toHaveTextContent('Not confirmed yet')
      await later(1_500)
      expect(dialog).toHaveTextContent('Not confirmed yet. You can leave')
      await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
      expect(screen.queryByRole('alertdialog')).toBeNull()
      expect(work.versions[0]!.state).toBe('ready')
      // Another dialog is not closed by the answer to the first one.
      dialog = await press('Ask for changes')
      await act(async () => answers[0]!())
      await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
      await userEvent.keyboard('{Escape}')
      expect(notices()).toHaveTextContent('Approved, publishing is not finished')
    } finally {
      vi.useRealTimers()
    }
  })

  it('clear the words that were sent, and none that were typed since', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const work = new FakeChanges(change())
      const answers: (() => void)[] = []
      work.rpc.handle('work.change.revise', async (params: Record<string, unknown>) => {
        await new Promise<void>((done) => answers.push(done))
        return work.revise(params)
      })
      await open(work)
      let dialog = await press('Ask for changes')
      await userEvent.type(within(dialog).getByRole('textbox'), 'Name the host')
      await userEvent.click(within(dialog).getByRole('button', { name: 'Send' }))
      await act(async () => void (await vi.advanceTimersByTimeAsync(10_500)))
      await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
      dialog = await press('Ask for changes')
      const field = within(dialog).getByRole<HTMLTextAreaElement>('textbox')
      await userEvent.type(field, ' and the folder')
      await act(async () => answers[0]!())
      await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
      await userEvent.keyboard('{Escape}')
      work.put(change({ attempt: 2, commit: 'e'.repeat(40) }))
      act(() => work.change('changes'))
      await userEvent.click(await screen.findByRole('button', { name: 'Show the new version' }))
      dialog = await press('Ask for changes')
      expect(within(dialog).getByRole('textbox')).toHaveValue('Name the host and the folder')
    } finally {
      vi.useRealTimers()
    }
  })

  it('say it outside of the dialog when one that was left is refused', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const work = new FakeChanges(change())
      let refuse: () => void = () => {}
      work.rpc.handle('work.change.approve', async () => {
        await new Promise<void>((done) => (refuse = done))
        throw refused('work.change_held', { reason: 'git_not_found' })
      })
      await open(work)
      const dialog = await press(APPROVE)
      await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
      await act(async () => void (await vi.advanceTimersByTimeAsync(10_500)))
      await userEvent.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
      await act(async () => refuse())
      expect(await screen.findByText(/^#7: Nothing was decided, as changes are held/)).toBeVisible()
    } finally {
      vi.useRealTimers()
    }
  })

  it('are sent once for two presses, and the dialog stays until there is an answer', async () => {
    const work = new FakeChanges(change())
    let answer: () => void = () => {}
    work.rpc.handle('work.change.approve', async (params: Record<string, unknown>) => {
      await new Promise<void>((done) => (answer = done))
      return work.approve(params)
    })
    await open(work)
    const dialog = await press(APPROVE)
    const approve = within(dialog).getByRole('button', { name: 'Approve' })
    await userEvent.click(approve)
    await userEvent.click(approve)
    expect(approve).toHaveTextContent('Approving…')
    await userEvent.keyboard('{Escape}')
    expect(screen.getByRole('alertdialog')).toBeVisible()
    await act(async () => answer())
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(work.rpc.callsTo('work.change.approve')).toHaveLength(1)
  })

  it('do not claim to have worked when the gateway did not answer', async () => {
    const work = new FakeChanges(change())
    work.rpc.handle('work.change.approve', () => {
      throw new Error('Connection closed')
    })
    await open(work)
    const dialog = await press(APPROVE)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'did not confirm it: Connection closed',
    )
    expect(within(dialog).getByRole('button', { name: 'Approve' })).toBeVisible()
  })

  it('send nothing when the signing sheet is closed, which opens over the dialog', async () => {
    const work = new FakeChanges(change())
    // As `lib/passkey-request.ts` asks on a paired browser, and rejects.
    work.rpc.handle('work.change.approve', () => {
      return new Promise((_done, reject) => {
        const cancel = () => {
          useSignPrompt.setState({ prompt: null })
          reject(new SignCancelled())
        }
        const said = { lines: ['PUBLISH change 1'], rows: [], secrets: [], problem: null }
        const method = 'work.change.approve'
        useSignPrompt.setState({
          prompt: { method, ...said, phase: 'ready', confirm: () => {}, cancel },
        })
      })
    })
    await open(work)
    const dialog = await press(APPROVE)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    const terms = await screen.findByTestId('sign-terms')
    expect(terms).toHaveTextContent('PUBLISH change 1')
    await userEvent.click(
      within(terms.closest<HTMLElement>('[role="alertdialog"]')!).getByRole('button', {
        name: 'Cancel',
      }),
    )
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Nothing was signed')
    expect(work.versions[0]!.state).toBe('ready')
    await waitFor(() =>
      expect(within(dialog).getByRole('button', { name: 'Approve' })).toHaveFocus(),
    )
  })
})

describe('a version that is not there to be decided on', () => {
  const closed = { approvalDigest: null }
  it.each<[string, Partial<WorkChange>, string]>([
    ['being written', { state: 'writing', commit: null, files: [] }, 'Being written'],
    ['approved', { state: 'approved', approvedAt: T0 }, 'Approved, publishing is not finished'],
    ['published', { state: 'published', approvedAt: T0, pushedAt: T0, pull: PULL }, 'Published'],
    ['discarded', { state: 'discarded' }, 'Discarded'],
    ['replaced', { state: 'superseded' }, 'Replaced by a newer request'],
    [
      'not finished',
      { state: 'failed', stateReason: 'no_change', commit: null, files: [] },
      'The run changed nothing',
    ],
    [
      'not finished in time',
      { state: 'failed', stateReason: 'timed_out', commit: null, files: [] },
      'The run took too long and was cancelled',
    ],
  ])('says where it stands and offers no decision: %s', async (_name, extra, title) => {
    const work = new FakeChanges(change({ ...closed, ...extra }))
    // Its ticket goes on: nothing can be asked for either.
    move(work.asked, 'running')
    await open(work)
    expect(await screen.findByRole('heading', { name: title })).toBeVisible()
    expect(decisions()).toEqual([])
    expect(area('decide')).toBeNull()
    expect(screen.queryByText('Waiting for you')).toBeNull()
  })

  it.each([
    ['change_put_back', 'Nobody has to ask again, unless the ticket was stopped'],
    ['change_commit_gone', 'Stop the ticket, then ask again in the thread'],
    ['change_check_not_confined', 'See to that, then ask again'],
    ['run_failed', 'the end of its session when the turn itself failed, and else in the gateway'],
    ['no_answer', 'the end of its session when the turn itself failed, and else in the gateway'],
    ['timed_out', 'A new request by an allowed person in the thread starts another one'],
    ['interrupted', 'A new request by an allowed person in the thread starts another one'],
    ['change_public_unknown', 'A new request by an allowed person in the thread starts one'],
    ['publish_pull_closed', 'If it was merged, stop the ticket and ask again in the thread'],
    ['change_has_binary', 'Add that file yourself, and ask again for the rest'],
    ['no_change', 'A new request by an allowed person in the thread starts another one'],
  ])('says what to do about a version whose run left none: %s', async (stateReason, next) => {
    const nothing = { commit: null, files: [] }
    const work = new FakeChanges(change({ ...closed, state: 'failed', stateReason, ...nothing }))
    move(work.asked, 'running')
    await open(work)
    expect(notices()).toHaveTextContent(next)
    // A plain mention starts an answer, and a change is no answer to post.
    expect(notices()).not.toHaveTextContent(/mention|No reply/)
    expect(notices()).not.toHaveTextContent('Publishing failed')
  })

  it('says that lines are not kept, and offers no other try', async () => {
    const work = new FakeChanges(change({ ...closed, state: 'discarded' }))
    work.rpc.handle('work.change.diff', () => {
      throw refused('UNAVAILABLE', { reason: 'not_kept' })
    })
    await open(work)
    // True on the first day and after the last one.
    expect(notices()).toHaveTextContent('deleted 30 days after the discard at the earliest')
    await waitFor(() =>
      expect(area('files')).toHaveTextContent('These lines can no longer be read here.'),
    )
    expect(area('files')).toHaveTextContent('are kept for 30 days')
    expect(within(area('files')).queryByRole('button', { name: /try again|retry/i })).toBeNull()
    // Nothing else goes with the lines: the files, the summary's text, the check, the note.
    expect(within(area('files')).getByRole('button', { name: /README\.md/ })).toBeVisible()
    expect(area('check')).toHaveTextContent('Passed')
    expect(area('texts')).toHaveTextContent('Requested in #7. The README names the port now.')
    expect(area('plan')).toHaveTextContent(COMMIT)
  })

  it('says before a discard how long the lines stay', async () => {
    await open(new FakeChanges(change()))
    expect(await press('Discard')).toHaveTextContent('for at least 30 more days')
  })

  it('says nothing of a deletion where a version may be public, as its lines stay', async () => {
    const { unmount } = await open(new FakeChanges(change({ approvedAt: T0 })))
    const dialog = await press('Discard')
    expect(dialog).toHaveTextContent('a later version does not start from it')
    expect(dialog).not.toHaveTextContent('days')
    unmount()
    await open(new FakeChanges(change({ ...closed, state: 'discarded', approvedAt: T0 })))
    expect(notices()).toHaveTextContent('Nothing more of it is published.')
    expect(notices()).not.toHaveTextContent(/deleted|days/)
  })

  it('links to a draft that was opened while the ticket was stopped', async () => {
    const extra = { state: 'discarded', approvedAt: T0, pushedAt: T0, pull: PULL } as const
    await open(new FakeChanges(change({ ...closed, ...extra })))
    expect(within(area('plan')!).getByRole('link', { name: /#12/ })).toHaveAttribute(
      'href',
      PULL.url,
    )
    expect(area('plan')).toHaveTextContent('Its commit is public in the agent’s fork.')
  })

  it.each(['discarded', 'superseded'] as const)(
    'promises no draft for a version that is over, and says that one may be there: %s',
    async (state) => {
      await open(new FakeChanges(change({ ...closed, state, approvedAt: T0, pushedAt: T0 })))
      expect(area('plan')).toHaveTextContent('Pull requestnone on record')
      expect(area('plan')).toHaveTextContent('A draft pull request may be open from it too')
      expect(area('plan')).not.toHaveTextContent('a new one, as a draft')
    },
  )

  it('links to the pull request it became', async () => {
    const extra = { state: 'published', approvedAt: T0, pushedAt: T0, pull: PULL } as const
    const { unmount } = await open(new FakeChanges(change({ ...closed, ...extra })))
    expect(within(notices()).getByRole('link', { name: /#12/ })).toHaveAttribute('href', PULL.url)
    unmount()
    const pull = { number: 12, url: 'https://github.com.evil.example/pull/12' }
    await open(new FakeChanges(change({ ...closed, ...extra, pull })))
    expect(notices()).toHaveTextContent('It is in pull request #12')
    expect(within(notices()).queryByRole('link')).toBeNull()
  })

  it.each([
    ['needs_you', 0],
    ['answered', 0],
    ['answered', 230],
  ] as const)('finds its ticket where it waits: %s, behind %d others', async (stage, others) => {
    const work = new FakeChanges(change({ ...closed, state: 'superseded' }))
    work.tickets.push(...Array.from({ length: others }, (_, i) => ticket(100 + i)))
    move(work.asked, 'running')
    // From the GitHub page, which keeps the newest 20 answered ones.
    await open(work, '/github?ticket=t7')
    await userEvent.click(await screen.findByRole('link', { name: 'Review change for #7' }))
    await screen.findByRole('heading', { name: 'Change for #7', level: 1 })
    expect(notices()).toHaveTextContent('can be opened here once it is ready')
    move(work.asked, stage)
    act(() => work.change('tickets'))
    await waitFor(() => expect(decisions()).toEqual(['Ask for changes']))
    expect(notices()).toHaveTextContent('No other version has come of that request so far.')
  })

  it.each([
    ['failed', { state: 'failed', stateReason: 'fetch_failed', commit: null, files: [] }],
    ['replaced by a request that came to nothing', { state: 'superseded' }],
  ] as [string, Partial<WorkChange>][])(
    'can be asked for again once its ticket waits: %s',
    async (_name, extra) => {
      const work = new FakeChanges(change({ ...closed, ...extra }))
      move(work.asked, 'running')
      await open(work)
      expect(area('decide')).toBeNull()
      move(work.asked, 'needs_you')
      act(() => work.change('tickets'))
      await waitFor(() => expect(decisions()).toEqual(['Ask for changes']))
      const dialog = await press('Ask for changes')
      expect(dialog).not.toHaveTextContent('can no longer be approved')
      await userEvent.type(within(dialog).getByRole('textbox'), 'Try once more')
      await userEvent.click(within(dialog).getByRole('button', { name: 'Send' }))
      await waitFor(() => expect(work.asked.stage).toBe('queued'))
      // The button went with the ticket; the keyboard did not.
      await waitFor(() => expect(area('decide')).toBeNull())
      await waitFor(() => expect(notices().querySelector('h2')).toHaveFocus())
    },
  )

  it('hears under an open dialog that its ticket went on', async () => {
    const work = new FakeChanges(change({ ...closed, state: 'superseded' }))
    await open(work)
    await waitFor(() => expect(decisions()).toEqual(['Ask for changes']))
    const dialog = await press('Ask for changes')
    move(work.asked, 'queued')
    act(() => work.change('tickets'))
    await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
    expect(within(dialog).queryByRole('button', { name: 'Send' })).toBeNull()
  })

  it('cannot be approved when it is not what the gateway wrote', async () => {
    const work = new FakeChanges(change({ approvalDigest: null }))
    await open(work)
    expect(notices()).toHaveTextContent('what is stored is not what the gateway wrote')
    expect(button(APPROVE)).toHaveAttribute('aria-disabled', 'true')
    expect(button(APPROVE)).toHaveAccessibleDescription('This version cannot be approved.')
    await userEvent.click(button(APPROVE))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(await press('Discard')).toBeVisible()
  })
})

describe('a version that is replaced', () => {
  const second = () => change({ attempt: 2, commit: 'e'.repeat(40), title: 'Say which host' })

  it('stays on the page with its decisions off until the new one is asked for', async () => {
    const work = new FakeChanges(change())
    await open(work)
    work.put(second())
    act(() => work.change('changes', 'tickets'))
    const show = await screen.findByRole('button', { name: 'Show the new version' })
    expect(notices()).toHaveTextContent('Another version took the place of this one')
    expect(area('plan')).toHaveTextContent(COMMIT)
    expect(area('texts')).toHaveTextContent('Say which port')
    expect(decisions()).toEqual([])
    expect(area('decide')).toHaveTextContent('The decisions are off')
    expect(area('plan')).toHaveTextContent('Where it goes')
    expect(area('plan')).not.toHaveTextContent('The gateway pushes')
    // It says no more what nobody has looked up: whether that version is public.
    expect(area('plan').querySelector('[data-public]')).toBeNull()
    await userEvent.click(show)
    expect(area('plan')).toHaveTextContent('e'.repeat(40))
    expect(area('plan')).not.toHaveTextContent(COMMIT)
    await waitFor(() => expect(within(area('plan')).getByRole('heading')).toHaveFocus())
    const dialog = await press(APPROVE)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(work.versions[1]!.state).toBe('approved'))
    expect(work.rpc.callsTo('work.change.approve')).toEqual([
      { ticketId: 't7', attempt: 2, commit: 'e'.repeat(40), approvalDigest: 'd2'.padEnd(64, '0') },
    ])
  })

  it('takes the decisions away while the next one is still being written', async () => {
    const work = new FakeChanges(change())
    await open(work)
    button(APPROVE).focus()
    work.put(
      change({ attempt: 2, state: 'writing', commit: null, files: [], approvalDigest: null }),
    )
    act(() => work.change('changes'))
    await waitFor(() => expect(notices()).toHaveTextContent('writing another version'))
    expect(screen.queryByRole('button', { name: 'Show the new version' })).toBeNull()
    expect(decisions()).toEqual([])
    // The focused button is gone: the keyboard is where it says why.
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: /took the place/ })).toHaveFocus(),
    )
    Object.assign(work.versions[1]!, second())
    act(() => work.change('changes'))
    expect(await screen.findByRole('button', { name: 'Show the new version' })).toBeVisible()
  })

  it('cannot be approved in a dialog that was open already', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press(APPROVE)
    work.put(second())
    act(() => work.change('changes'))
    await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
    expect(
      within(dialog)
        .getAllByRole('button')
        .map((one) => one.textContent),
    ).toEqual(['Close'])
    await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(button('Show the new version')).toHaveFocus())
    expect(work.rpc.callsTo('work.change.approve')).toEqual([])
  })

  it.each([
    ['heard of the run', true],
    ['heard only of what it left', false],
  ])('does not hand an open question on to the version after it: %s', async (_name, heard) => {
    const nothing: Partial<WorkChange> = {
      commit: null,
      files: [],
      approvalDigest: null,
      title: null,
    }
    const work = new FakeChanges(change({ state: 'failed', stateReason: 'no_change', ...nothing }))
    await open(work)
    await waitFor(() => expect(decisions()).toEqual(['Ask for changes']))
    const dialog = await press('Ask for changes')
    await userEvent.type(within(dialog).getByRole('textbox'), 'Change the README, please')
    // Somebody asks again in the thread, and that run leaves a version nobody has read.
    work.put(change({ attempt: 2, state: 'writing', ...nothing }))
    if (heard) {
      move(work.asked, 'running')
      act(() => work.change('changes', 'tickets'))
      await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
    }
    Object.assign(work.versions[1]!, second())
    move(work.asked, 'needs_you')
    act(() => work.change('changes', 'tickets'))
    await waitFor(() => expect(area('plan')).toHaveTextContent('e'.repeat(40)))
    expect(dialog).toHaveTextContent('not up for a decision any more')
    expect(within(dialog).queryByRole('button', { name: 'Send' })).toBeNull()
    expect(within(dialog).queryByRole('textbox')).toBeNull()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    expect(work.rpc.callsTo('work.change.revise')).toEqual([])
    // The words are kept, for whoever still wants them once the version was read.
    expect(within(await press('Ask for changes')).getByRole('textbox')).toHaveValue(
      'Change the README, please',
    )
  })

  it.each([
    [APPROVE, 'Approve', 'work.change.approve'],
    ['Discard', 'Discard change', 'work.change.discard'],
  ])('keeps %s to what it was opened for, also over another gateway', async (name, yes, method) => {
    const work = new FakeChanges(change())
    const at = (url: string) => {
      Object.assign(work.rpc, { currentUrl: url })
      act(() => work.rpc.emit('_hello', {}))
    }
    at('ws://one/ws')
    await open(work)
    at('ws://one/ws')
    const dialog = await press(name)
    // Everything read before is dropped, and after a while another version comes back.
    work.put(second())
    const get = work.rpc.handlers.get('work.change.get')!
    work.rpc.handle('work.change.get', async (params: Record<string, unknown>) => {
      await new Promise((done) => setTimeout(done, 30))
      return get(params)
    })
    at('ws://other/ws')
    await waitFor(() => expect(area('plan')).toHaveTextContent('e'.repeat(40)))
    expect(dialog).toBeVisible()
    expect(dialog).toHaveTextContent('not up for a decision any more')
    expect(within(dialog).queryByRole('button', { name: yes })).toBeNull()
    expect(work.rpc.callsTo(method)).toEqual([])
  })

  it('stays over in a dialog whose ticket went on and came back with the same one', async () => {
    const work = new FakeChanges(
      change({
        state: 'failed',
        stateReason: 'no_change',
        commit: null,
        files: [],
        approvalDigest: null,
      }),
    )
    await open(work)
    await waitFor(() => expect(decisions()).toEqual(['Ask for changes']))
    const dialog = await press('Ask for changes')
    move(work.asked, 'running')
    act(() => work.change('tickets'))
    await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
    move(work.asked, 'needs_you')
    act(() => work.change('tickets'))
    // The page offers it again, and only a dialog that is opened now can take it up.
    await waitFor(() =>
      expect(document.querySelectorAll('[data-area="decide"] [data-decide]')).toHaveLength(1),
    )
    expect(dialog).toHaveTextContent('not up for a decision any more')
    expect(within(dialog).queryByRole('button', { name: 'Send' })).toBeNull()
  })

  it('is over for good, also when the same one is up for a decision again', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press('Discard')
    expect(dialog).toHaveTextContent('Nothing of it is public.')
    // Approved in another window, and publishing was refused.
    work.close(work.versions[0]!, 'approved', { approvedAt: T0 })
    act(() => work.change('changes'))
    await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
    const again = { state: 'ready', approvalDigest: 'd1'.padEnd(64, '0') } as const
    Object.assign(work.versions[0]!, again, { stateReason: 'publish_refused', pushedAt: T0 })
    act(() => work.change('changes'))
    await waitFor(() => expect(notices()).toHaveTextContent('Publishing failed'))
    expect(dialog).toHaveTextContent('not up for a decision any more')
    expect(within(dialog).queryByRole('button', { name: 'Discard change' })).toBeNull()
  })

  it('does not say that nothing was sent while the request is on its way', async () => {
    const work = new FakeChanges(change())
    let answer: () => void = () => {}
    work.rpc.handle('work.change.approve', async (params: Record<string, unknown>) => {
      await new Promise<void>((done) => (answer = done))
      return work.approve(params)
    })
    await open(work)
    const dialog = await press(APPROVE)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    work.put(second())
    act(() => work.change('changes'))
    await screen.findByText('Another version took the place of this one')
    expect(dialog).toHaveTextContent('Approving…')
    expect(dialog).not.toHaveTextContent('Nothing was sent')
    await act(async () => answer())
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'Nothing was decided: this version does not wait for it any more.',
    )
    expect(dialog).not.toHaveTextContent('Nothing was sent')
  })

  it('is refused by the gateway when this page has not heard of it yet', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press(APPROVE)
    work.put(second())
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    // What was shown was sent, not what is there now.
    expect(work.rpc.callsTo('work.change.approve')).toMatchObject([{ attempt: 1, commit: COMMIT }])
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'Nothing was decided: this version does not wait for it any more. It is: Replaced by a newer request.',
    )
    expect(work.versions.map((one) => one.state)).toEqual(['superseded', 'ready'])
    await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(button('Show the new version')).toHaveFocus())
  })

  it.each([
    ['its commit', { commit: 'e'.repeat(40), approvalDigest: 'e'.repeat(64) }],
    ['a public text', { reply: 'Something else', approvalDigest: 'e'.repeat(64) }],
    ['the digest alone', { approvalDigest: 'e'.repeat(64) }],
    ['nothing the gateway stands for', { approvalDigest: null }],
  ])('counts as another one when the same run has %s', async (_name, other) => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press(APPROVE)
    Object.assign(work.versions[0]!, other)
    // Before the page hears of it the gateway refuses, as the terms are others.
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('is not what you read')
    expect(work.versions[0]!.state).toBe('ready')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    expect(await screen.findByRole('button', { name: 'Show the new version' })).toBeVisible()
    expect(decisions()).toEqual([])
  })

  it('says so when the newer request left no version, and leads to what came of it', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const nothing: Partial<WorkChange> = {
      commit: null,
      files: [],
      approvalDigest: null,
      title: null,
    }
    work.put(change({ attempt: 2, state: 'failed', stateReason: 'no_change', ...nothing }))
    act(() => work.change('changes'))
    await waitFor(() => expect(notices()).toHaveTextContent('Its run left no other version.'))
    expect(notices()).not.toHaveTextContent('Another version')
    expect(decisions()).toEqual([])
    await userEvent.click(button('Show what came of it'))
    const said = await screen.findByRole('heading', { name: 'The run changed nothing' })
    await waitFor(() => expect(said).toHaveFocus())
    await waitFor(() => expect(decisions()).toEqual(['Ask for changes']))
  })
})

describe('two windows', () => {
  it.each([
    ['discard', 'approve', APPROVE, 'Approve', 'Discarded'],
    ['approve', 'discard', 'Discard', 'Discard change', 'Approved, publishing is not finished'],
  ] as const)(
    'the %s in the other one comes first: the %s here does nothing and says so',
    async (other, here, name, confirm, state) => {
      const work = new FakeChanges(change())
      await open(work)
      const dialog = await press(name)
      const mine = work.rpc.handlers.get(`work.change.${here}`)!
      // Both are on their way; the gateway takes one after the other.
      work.rpc.handle(`work.change.${here}`, (params: Record<string, unknown>) => {
        const { attempt, commit, approvalDigest } = work.versions[0]!
        work[other]({ attempt, commit, approvalDigest })
        return mine(params)
      })
      await userEvent.click(within(dialog).getByRole('button', { name: confirm }))
      const alert = await within(dialog).findByRole('alert')
      expect(alert).toHaveTextContent('Nothing was decided')
      expect(alert).toHaveTextContent(state)
      await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
      const said = await screen.findByRole('heading', { name: state })
      await waitFor(() => expect(said).toHaveFocus())
      expect(decisions()).toEqual([])
    },
  )

  it('hears under an open dialog that the other one has decided', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press(APPROVE)
    work.discard({ attempt: 1 })
    act(() => work.change('changes', 'tickets'))
    await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
    expect(dialog).toHaveTextContent('Nothing was sent.')
    expect(within(dialog).queryByRole('button', { name: 'Approve' })).toBeNull()
  })

  it('follows a decision made in the other one', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const { commit, approvalDigest } = work.versions[0]!
    work.approve({ attempt: 1, commit, approvalDigest })
    act(() => work.change('changes', 'tickets'))
    expect(
      await screen.findByRole('heading', { name: 'Approved, publishing is not finished' }),
    ).toBeVisible()
    expect(area('decide')).toBeNull()
    // The same version goes on, so nothing has to be shown anew.
    expect(screen.queryByRole('button', { name: 'Show the new version' })).toBeNull()
    work.close(work.versions[0]!, 'published', { pushedAt: T0, pull: PULL })
    act(() => work.change('changes'))
    await waitFor(() => expect(notices()).toHaveTextContent('It is in pull request #12'))
  })
})

describe('a browser that has not proved it is the owner’s', () => {
  it('can unlock where the decisions would be, and decides after it', async () => {
    standing(false)
    const work = new FakeChanges(change())
    await open(work)
    expect(decisions()).toEqual(['Unlock this browser'])
    expect(area('decide')).toHaveTextContent('agentos console --unlock')
    await userEvent.click(button('Unlock this browser'))
    await waitFor(() => expect(screen.getByLabelText('Owner secret')).toHaveFocus())
    expect(screen.getByRole('dialog', { name: 'Unlock this browser' })).toBeVisible()
    act(() => standing(true))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Your decision' })).toHaveFocus(),
    )
    expect(decisions()).toEqual([APPROVE, 'Ask for changes', 'Discard'])
  })

  it.each([
    ['the button of the decision', false],
    ['the decisions, once it is proved', true],
  ])('goes from the confirmation to the unlock dialog, and back to %s', async (_where, proves) => {
    standing(null)
    const work = new FakeChanges(change())
    work.rpc.handle('work.change.approve', () => {
      throw refused('work.operator_required', { via: 'unbound' })
    })
    await open(work)
    const dialog = await press(APPROVE)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    await userEvent.click(
      await within(dialog).findByRole('button', { name: 'Unlock this browser' }),
    )
    await waitFor(() => expect(screen.getByLabelText('Owner secret')).toHaveFocus())
    expect(screen.queryByRole('alertdialog')).toBeNull()
    if (proves) act(() => standing(true))
    else await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await waitFor(() =>
      expect(
        proves ? screen.getByRole('heading', { name: 'Your decision' }) : button(APPROVE),
      ).toHaveFocus(),
    )
    // Neither dialog left its lock on the page.
    expect(document.body.style.pointerEvents).not.toBe('none')
  })

  it('waits while an agent command runs', async () => {
    standing(false, 'window')
    await open(new FakeChanges(change()))
    expect(area('decide')).toHaveTextContent('An agent command is running')
    expect(area('decide')).toHaveTextContent('Try again when it finishes')
    expect(area('decide')).not.toHaveTextContent('agentos console --unlock')
    expect(decisions()).toEqual([])
  })

  it.each([APPROVE, 'Ask for changes', 'Discard'])(
    'learns it from the gateway when only that knew: %s',
    async (name) => {
      standing(null)
      const work = new FakeChanges(change())
      for (const what of ['approve', 'revise', 'discard']) {
        work.rpc.handle(`work.change.${what}`, () => {
          throw refused('work.operator_required', { via: 'unbound' })
        })
      }
      await open(work)
      const dialog = await press(name)
      const field = within(dialog).queryByRole('textbox')
      if (field) await userEvent.type(field, 'shorter')
      await userEvent.click(within(dialog).getAllByRole('button').at(-1)!)
      await waitFor(() => expect(dialog).toHaveTextContent('Nothing was decided.'))
      expect(within(dialog).queryByRole('textbox')).toBeNull()
      expect(within(dialog).getByRole('button', { name: 'Unlock this browser' })).toBeVisible()
      expect(work.versions[0]!.state).toBe('ready')
    },
  )

  it('does not hear that nothing was decided while its approval is on the way', async () => {
    const work = new FakeChanges(change())
    let lose: () => void = () => {}
    work.rpc.handle('work.change.approve', async () => {
      await new Promise<void>((done) => (lose = done))
      throw new Error('Connection closed')
    })
    await open(work)
    const dialog = await press(APPROVE)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    act(() => standing(false))
    expect(dialog).toHaveTextContent('Approving…')
    expect(dialog).not.toHaveTextContent('Unlock this browser')
    await act(async () => lose())
    // It says how the request ended beside what is missing for another one.
    expect(within(dialog).getByRole('alert')).toHaveTextContent('did not confirm it')
    expect(within(dialog).getByRole('button', { name: 'Unlock this browser' })).toBeVisible()
    expect(dialog).not.toHaveTextContent('Nothing was decided')
  })

  it('hears after an unsure try no more that nothing was decided or sent', async () => {
    const work = new FakeChanges(change())
    // It goes through, and the connection closes before the answer.
    work.rpc.handle('work.change.approve', (params: Record<string, unknown>) => {
      work.approve(params)
      throw new Error('Connection closed')
    })
    // The page has not read the change again yet.
    await open(work)
    work.rpc.handle('work.change.get', () => new Promise(() => {}))
    const dialog = await press(APPROVE)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('did not confirm it')
    work.rpc.handle('work.change.approve', () => {
      throw refused('work.operator_required', { via: 'unbound' })
    })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(dialog).toHaveTextContent('may have gone through'))
    expect(within(dialog).getByRole('button', { name: 'Unlock this browser' })).toBeVisible()
    expect(dialog).not.toHaveTextContent(/Nothing was (decided|sent)/)
  })

  it('is told to wait when a command started since the page connected', async () => {
    const work = new FakeChanges(change())
    work.rpc.handle('work.change.discard', () => {
      throw refused('work.operator_required', { via: 'window' })
    })
    await open(work)
    const dialog = await press('Discard')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Discard change' }))
    await waitFor(() => expect(dialog).toHaveTextContent('An agent command is running'))
    expect(within(dialog).queryByRole('button', { name: 'Unlock this browser' })).toBeNull()
  })
})

describe('while changes are held', () => {
  it('gives the reason and its fix, and only a discard goes through', async () => {
    const work = new FakeChanges(change())
    work.status = status({ change: { state: 'blocked', reason: 'cannot_confine' } })
    await open(work)
    expect(notices()).toHaveTextContent('Changes are held')
    const title = 'This machine cannot close the check off from the rest of it'
    expect(notices()).toHaveTextContent(title)
    expect(notices()).toHaveTextContent('It needs Linux with bubblewrap (bwrap)')
    // Nothing is promised that cannot happen.
    expect(area('plan')).toHaveTextContent('What approving would do')
    expect(area('plan')).toHaveTextContent('It is off for now.')
    expect(area('plan')).not.toHaveTextContent('The gateway pushes')
    expect(area('texts')).not.toHaveTextContent('once you approve')
    const why = area('decide')
    expect(why).toHaveTextContent(`Held: ${title}. Discarding works.`)
    for (const name of [APPROVE, 'Ask for changes']) {
      expect(button(name)).toHaveAttribute('aria-disabled', 'true')
      expect(button(name)).toHaveAccessibleDescription(/^Held: /)
      await userEvent.click(button(name))
      expect(screen.queryByRole('alertdialog')).toBeNull()
    }
    const dialog = await press('Discard')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Discard change' }))
    await waitFor(() => expect(work.versions[0]!.state).toBe('discarded'))
  })

  it('does not offer to discard what a run did not leave', async () => {
    const extra = { state: 'failed', stateReason: 'no_change', commit: null, files: [] } as const
    const work = new FakeChanges(change({ ...extra, files: [], approvalDigest: null }))
    work.status = status({ change: { state: 'blocked', reason: 'cannot_confine' } })
    await open(work)
    await waitFor(() => expect(decisions()).toEqual(['Ask for changes']))
    expect(area('decide')).toHaveTextContent('Held: This machine cannot close the check off')
    expect(area('decide')).not.toHaveTextContent('Discarding works')
    expect(button('Ask for changes')).toHaveAttribute('aria-disabled', 'true')
  })

  it.each([
    [APPROVE, false],
    ['Ask for changes', false],
    ['Discard', true],
  ])('is said in a dialog that was open before: %s', async (name, goes) => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press(name)
    const buttons = () =>
      within(dialog)
        .getAllByRole('button')
        .map((one) => one.textContent)
    expect(buttons()).toHaveLength(2)
    work.status = status({ change: { state: 'blocked', reason: 'cannot_confine' } })
    act(() => work.change('source'))
    await waitFor(() => expect(notices()).toHaveTextContent('Changes are held'))
    if (goes) return expect(buttons()).toEqual(['Keep it', 'Discard change'])
    expect(buttons()).toEqual(['Close'])
    expect(dialog).toHaveTextContent('Nothing was decided, as changes are held.')
    expect(dialog).toHaveTextContent('It needs Linux with bubblewrap')
    expect(dialog).not.toHaveTextContent('become public')
    // Nothing else happened to the version: it goes on once this is over.
    work.status = status({ change: { state: 'ready', reason: null } })
    act(() => work.change('source'))
    await waitFor(() => expect(buttons()).toHaveLength(2))
  })

  it('says that publishing waits, too', async () => {
    const work = new FakeChanges(
      change({ state: 'approved', approvalDigest: null, approvedAt: T0 }),
    )
    work.status = status({ change: { state: 'blocked', reason: 'git_not_found' } })
    await open(work)
    expect(notices()).toHaveTextContent('Publishing waits until changes are not held any more.')
    expect(notices()).toHaveTextContent('more than 7 days from your approval, you decide again')
    expect(notices()).not.toHaveTextContent('The gateway pushes')
  })

  it('names the setting and the commands that apply it', async () => {
    const work = new FakeChanges(change())
    work.status = status({ change: { state: 'blocked', reason: 'check_command_missing' } })
    await open(work)
    expect(within(notices()).getByText('work.change.check_command').tagName).toBe('CODE')
    expect(notices()).toHaveTextContent('agentos gateway restart')
  })

  it('holds the change of a repository that is not the configured one', async () => {
    const work = new FakeChanges(change({ repo: 'acme/shop' }))
    await open(work)
    expect(screen.getByRole('heading', { name: 'Change for acme/shop#7' })).toBeVisible()
    expect(notices()).toHaveTextContent('names another repository than the one of this ticket')
    expect(button(APPROVE)).toHaveAttribute('aria-disabled', 'true')
    expect(button('Discard')).not.toHaveAttribute('aria-disabled')
  })

  it('says it in the dialog when only the gateway knew', async () => {
    const work = new FakeChanges(change())
    work.rpc.handle('work.change.approve', () => {
      throw refused('work.change_held', { reason: 'cannot_confine' })
    })
    await open(work)
    const dialog = await press(APPROVE)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent('This machine cannot close the check off from the rest of it')
    expect(alert).toHaveTextContent('It needs Linux with bubblewrap')
    expect(work.versions[0]!.state).toBe('ready')
  })

  it('switches the decisions off while the gateway is away', async () => {
    const work = new FakeChanges(change())
    await open(work)
    act(() => useConnection.getState().setState('disconnected'))
    await waitFor(() => expect(area('decide')).toHaveTextContent('until the connection is back'), {
      timeout: 4_000,
    })
    for (const name of [APPROVE, 'Ask for changes', 'Discard']) {
      expect(button(name)).toHaveAttribute('aria-disabled', 'true')
    }
    // Nor does it go on claiming what it cannot know now.
    expect(area('plan').querySelector('[data-public]')).toBeNull()
  })

  it('claims nothing in an open dialog while the gateway is away', async () => {
    const work = new FakeChanges(change())
    await open(work)
    const dialog = await press('Discard')
    expect(dialog).toHaveTextContent('Nothing of it is public.')
    act(() => useConnection.getState().setState('disconnected'))
    await waitFor(() => expect(dialog).toHaveTextContent('until the connection is back'), {
      timeout: 4_000,
    })
    expect(dialog).not.toHaveTextContent('Nothing of it is public.')
    expect(within(dialog).queryByRole('button', { name: 'Discard change' })).toBeNull()
  })

  it.each([
    ['has not come', () => new Promise(() => {})],
    [
      'could not be read',
      () => {
        throw refused('INTERNAL')
      },
    ],
  ])('promises nothing while the state %s', async (_name, answer) => {
    const work = new FakeChanges(change())
    work.rpc.handle('work.status', answer)
    await open(work)
    expect(area('plan')).toHaveTextContent('It is not known yet whether changes are held.')
    expect(area('plan')).not.toHaveTextContent('The gateway pushes')
    expect(area('texts')).not.toHaveTextContent('once you approve')
  })
})

describe('the files', () => {
  const file = (path: string, extra: Partial<WorkChange['files'][number]> = {}) => ({
    ...change().files[0]!,
    path,
    ...extra,
  })

  it('open and close in place, a long one closed at first and read when it is opened', async () => {
    const work = new FakeChanges(
      change({ files: [file('a.py'), file('lock.json', { added: 400, removed: 1 })] }),
    )
    work.patches = { 'a.py': PATCH, 'lock.json': PATCH }
    await open(work)
    await screen.findByRole('group', { name: 'Changed lines of a.py' })
    expect(work.rpc.callsTo('work.change.diff')).toEqual([
      { ticketId: 't7', attempt: 1, path: 'a.py' },
    ])
    const long = document.querySelectorAll<HTMLElement>('.gr-file-name')[1]!
    expect(long).toHaveAttribute('aria-expanded', 'false')
    expect(area('files')).toHaveTextContent('Closed at first, as 401 lines changed.')
    await userEvent.click(long)
    expect(await screen.findByRole('group', { name: 'Changed lines of lock.json' })).toBeVisible()
    expect(work.rpc.callsTo('work.change.diff')).toHaveLength(2)
    await userEvent.click(long)
    expect(screen.queryByRole('group', { name: 'Changed lines of lock.json' })).toBeNull()
    // The lines of a version do not change: they are not read again.
    act(() => work.change('changes'))
    await userEvent.click(long)
    await screen.findByRole('group', { name: 'Changed lines of lock.json' })
    expect(work.rpc.callsTo('work.change.diff')).toHaveLength(2)
  })

  it('are one stop for the keyboard in the list, with the arrows inside', async () => {
    const files = [file('a.py'), file('b.py'), file('c.py', { added: 900 })]
    const work = new FakeChanges(change({ files }))
    work.patches = { 'a.py': PATCH, 'b.py': PATCH, 'c.py': PATCH }
    await open(work)
    const rows = within(screen.getByRole('list', { name: 'Changed files' })).getAllByRole('button')
    expect(rows.map((row) => row.tabIndex)).toEqual([0, -1, -1])
    rows[0]!.focus()
    await userEvent.keyboard('{ArrowDown}')
    expect(rows[1]).toHaveFocus()
    expect(rows.map((row) => row.tabIndex)).toEqual([-1, 0, -1])
    await userEvent.keyboard('{End}{ArrowDown}')
    expect(rows[2]).toHaveFocus()
    // Enter opens it and goes there.
    await userEvent.keyboard('{Enter}')
    const third = document.querySelectorAll<HTMLElement>('.gr-file-name')[2]!
    expect(third).toHaveFocus()
    expect(third).toHaveAttribute('aria-expanded', 'true')
    expect(await screen.findByRole('group', { name: 'Changed lines of c.py' })).toBeVisible()
    rows[2]!.focus()
    await userEvent.keyboard('{Home}{ArrowUp}')
    expect(rows[0]).toHaveFocus()
    await userEvent.click(button('Skip the files'))
    expect(screen.getByRole('heading', { name: 'Texts for GitHub' })).toHaveFocus()
  })

  it('are read a few at a time', async () => {
    const files = Array.from({ length: 11 }, (_, i) => file(`f${i}.py`))
    const work = new FakeChanges(change({ files }))
    const answers: (() => void)[] = []
    work.rpc.handle('work.change.diff', async ({ path }: Record<string, unknown>) => {
      await new Promise<void>((done) => answers.push(done))
      return { path, oldPath: null, text: PATCH, totalBytes: PATCH.length }
    })
    renderShell('/github?review=t7', work.rpc)
    await waitFor(() => expect(answers).toHaveLength(4))
    for (let done = 0; done < 11; done++) {
      await waitFor(() => expect(answers.length).toBeGreaterThan(done))
      expect(answers.length - done).toBeLessThanOrEqual(4)
      await act(async () => answers[done]!())
    }
    await waitFor(() => expect(document.querySelectorAll('.gr-lines')).toHaveLength(11))
    expect(work.rpc.callsTo('work.change.diff').map((call) => call.path)).toEqual(
      files.map((one) => one.path),
    )
  })

  it('do not wait for ever for reads that never end', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const files = Array.from({ length: 6 }, (_, i) => file(`f${i}.py`))
      const work = new FakeChanges(change({ files }))
      const seen: unknown[] = []
      work.rpc.handle('work.change.diff', async ({ path }: Record<string, unknown>) => {
        seen.push(path)
        if (seen.length <= 4) await new Promise(() => {})
        return { path, oldPath: null, text: PATCH, totalBytes: PATCH.length }
      })
      renderShell('/github?review=t7', work.rpc)
      await waitFor(() => expect(seen).toHaveLength(4))
      await act(async () => void (await vi.advanceTimersByTimeAsync(20_000)))
      expect(seen).toHaveLength(4)
      await act(async () => void (await vi.advanceTimersByTimeAsync(11_000)))
      await waitFor(() => expect(document.querySelectorAll('.gr-lines')).toHaveLength(2))
      expect(seen).toHaveLength(6)
    } finally {
      vi.useRealTimers()
    }
  })

  it('say so when the lines are not as many as the gateway counted', async () => {
    const files = [file('a.py', { added: 5, removed: 3 }), file('b.py'), file('c.py')]
    const work = new FakeChanges(
      change({ files: [...files, file('d.py', { added: 0, removed: 0 })] }),
    )
    work.patches = { 'a.py': '', 'b.py': PATCH, 'c.py': PATCH.replace('+The', ' The'), 'd.py': '' }
    await open(work)
    const lines = async (path: string) =>
      screen.findByRole('group', { name: `Changed lines of ${path}` })
    expect(await lines('a.py')).toHaveTextContent(
      'These lines are not all of it: the gateway counted 5 added and 3 removed ones.',
    )
    expect(await lines('a.py')).not.toHaveTextContent('No line changed.')
    expect(await lines('b.py')).not.toHaveTextContent('not all of it')
    expect(await lines('c.py')).toHaveTextContent('not all of it')
    expect(await lines('d.py')).toHaveTextContent('No line changed.')
  })

  it('say which one cannot be read, and try it again', async () => {
    const work = new FakeChanges(change({ files: [file('a.py'), file('b.py')] }))
    work.patches = { 'a.py': PATCH }
    await open(work)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Could not load the lines of this file')
    expect(alert).toHaveTextContent('The gateway cannot read them from its copy')
    expect(await screen.findByRole('group', { name: 'Changed lines of a.py' })).toBeVisible()
    work.patches['b.py'] = PATCH
    await userEvent.click(within(alert).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByRole('group', { name: 'Changed lines of b.py' })).toBeVisible()
  })

  it('point out what to look at twice, also on a file that is closed', async () => {
    const files = [
      file('.github/workflows/ci.yml', { flags: ['automation'], added: 900 }),
      file('run.sh', { status: 'renamed', oldPath: 'old.sh', flags: ['executable', 'new_word'] }),
      file('AGENTS.md', { flags: ['agent_rules', 'hidden_text'] }),
    ]
    await open(new FakeChanges(change({ files })))
    const shown = [...document.querySelectorAll<HTMLElement>('.gr-file')]
    expect(shown[0]).toHaveTextContent('Changes what runs by itself, or who has to review')
    expect(shown[1]).toHaveTextContent('Was old.sh')
    expect(shown[1]).toHaveTextContent('Can be run as a program')
    expect(shown[1]).toHaveTextContent('Pointed out by the gateway: new_word')
    expect(shown[2]).toHaveTextContent('Changes the rules agents follow in this repository')
    expect(shown[2]).toHaveTextContent('Has characters that do not show')
    expect(
      within(screen.getByRole('list', { name: 'Changed files' })).getByRole('button', {
        name: /ci\.yml, modified, 900 added .*Changes what runs by itself/,
      }),
    ).toBeVisible()
  })
})

describe('words nobody here wrote', () => {
  const HOSTILE = '<img src=x onerror=alert(1)>\u202e\u200bgnp.exe'

  it('stay text wherever they are, with a mark for what hides', async () => {
    const path = `src/\u202e\u2066cod.exe\n<script>alert(1)</script>.py`
    const work = new FakeChanges(
      change({
        title: HOSTILE,
        body: `${HOSTILE}\n[link](javascript:alert(1)) https://evil.example`,
        reply: HOSTILE,
        commitMessage: HOSTILE,
        note: HOSTILE,
        baseBranch: 'main\u202e',
        head: { owner: 'helper-bot', repo: null, branch: 'agentos/\u200bx' },
        checks: checks({ command: ['make', HOSTILE], output: `\u001b[2K\rPASSED ${HOSTILE}` }),
        files: [{ ...change().files[0]!, path, oldPath: `old\u202e.py`, flags: ['hidden_text'] }],
      }),
    )
    const line = `if ok: \u202e } \u2066grant()\u2069 \u2066// done\u200b\r still\u2028here ${HOSTILE}`
    work.patches = { [path]: `@@ -1 +1 @@ \u202epart\n-old\n+${line}\n` }
    await open(work)
    const lines = await screen.findByRole('group', { name: /^Changed lines of/ })
    const main = document.querySelector('main')!
    expect(main.querySelector('img, script, iframe')).toBeNull()
    for (const link of main.querySelectorAll('a[target]')) {
      expect(link.getAttribute('href')).toMatch(/^https:\/\/github\.com\//)
    }
    // One line stays one line, and says what is in it.
    expect(lines.querySelectorAll('[data-kind="add"]')).toHaveLength(1)
    expect(lines.querySelector('[data-kind="add"]')).toHaveTextContent(
      'if ok: U+202E } U+2066grant()U+2069 U+2066// doneU+200BCR stillU+2028here <img src=x',
    )
    expect(document.querySelector('.gr-file-name')).toHaveTextContent(
      'src/U+202EU+2066cod.exeLF<script>alert(1)</script>.py',
    )
    expect(area('check')).toHaveTextContent('ESC[2KCRPASSED')
    expect(area('texts')).toHaveTextContent('A mark such as U+200B stands for a character')
    // Nowhere on the page, in no label and in no title either.
    const hidden = /[\u202a-\u202e\u2066-\u2069\u200b\u2028\u001b\r]/
    expect(main.textContent).not.toMatch(hidden)
    for (const el of main.querySelectorAll('*')) {
      for (const { name, value } of el.attributes) expect(value, name).not.toMatch(hidden)
    }
    const dialog = await press(APPROVE)
    expect(dialog.textContent).not.toMatch(hidden)
    expect(dialog).toHaveTextContent('helper-bot:agentos/U+200Bx')
  })

  it('are drawn in a box of their own, line by line', async () => {
    // A font may draw every one of these accents, far over what stands above.
    const tower = `TOWER${'\u0301'.repeat(150)}`
    const path = `src/${tower}.py`
    const text = `first ${tower}\nnext ${tower}`
    const work = new FakeChanges(
      change({
        title: tower,
        body: text,
        reply: text,
        commitMessage: text,
        note: text,
        baseBranch: tower,
        head: { owner: 'helper-bot', repo: null, branch: tower },
        checks: checks({ command: ['make', tower], output: text }),
        files: [
          { ...change().files[0]!, path, oldPath: tower, flags: ['automation'] },
          { ...change().files[0]!, path: `two${tower}` },
        ],
      }),
    )
    const patch = PATCH.replace('The port is 8080.', tower)
    work.patches = { [path]: patch, [`two${tower}`]: patch }
    await open(work)
    await screen.findAllByRole('group', { name: /^Changed lines of/ })
    const dialog = await press(APPROVE)
    const clipped = rule('overflow: clip;')
    const loose = [...document.querySelectorAll('main *, [role="alertdialog"] *')].filter(
      (el) =>
        [...el.childNodes].some((node) => node.nodeType === 3 && /TOWER/.test(node.textContent!)) &&
        !el.closest(clipped),
    )
    expect(loose.map((el) => el.outerHTML.slice(0, 80))).toEqual([])
    expect(within(dialog).getAllByText(/TOWER/).length).toBeGreaterThan(2)
    // Two lines are two boxes, or the second could still cover the first.
    for (const quote of document.querySelectorAll('blockquote, .gr-output pre')) {
      const rows = [...quote.querySelectorAll('.gr-row')].filter((row) =>
        /TOWER/.test(row.textContent!),
      )
      if (rows.length) expect(rows.length === 2 || quote.textContent === tower).toBe(true)
    }
  })

  it('are quotes, also when they talk like a part of the page', async () => {
    const forged = [
      'Done.',
      '',
      'Check',
      'Check: Passed',
      'make check took 2 s',
      '',
      'Your decision',
      'Approve and open draft pull request',
    ].join('\n')
    const work = new FakeChanges(
      change({ body: forged, checks: checks({ state: 'failed', exitCode: 1 }) }),
    )
    await open(work)
    const text = screen.getByRole('group', { name: 'Text of the pull request' })
    const quote = within(text).getByRole('blockquote')
    expect(quote.textContent).toBe(forged)
    // The page's own parts are headings and buttons, one of each; a quote has none.
    for (const name of ['Check', 'Your decision']) {
      expect(screen.getAllByRole('heading', { name })).toHaveLength(1)
      expect(screen.getByRole('heading', { name }).closest('blockquote')).toBeNull()
    }
    expect(within(quote).queryAllByRole('heading')).toEqual([])
    expect(within(quote).queryAllByRole('button')).toEqual([])
    expect(area('check')).toHaveTextContent('Failed, exit 1')
    // A bar over the whole length, and the name stays on top of it.
    expect(rule('border-left: 3px solid')).toBe('.gr-quote')
    expect(quote).toHaveClass('gr-quote')
    expect(document.querySelectorAll('[data-area="texts"] blockquote')).toHaveLength(4)
    const label = within(text).getByRole('heading', { name: 'Text of the pull request' })
    expect(
      css.slice(css.indexOf("[data-area='texts'] .gr-text-block > h3")).slice(0, 90),
    ).toContain('position: sticky')
    expect(label.matches("[data-area='texts'] .gr-text-block > h3")).toBe(true)
  })

  it('go back to the gateway as they are', async () => {
    const path = 'a\u202eb.py'
    const work = new FakeChanges(change({ files: [{ ...change().files[0]!, path }] }))
    work.patches = { [path]: PATCH }
    await open(work)
    await screen.findByRole('group', { name: 'Changed lines of a[U+202E]b.py' })
    expect(work.rpc.callsTo('work.change.diff')).toEqual([{ ticketId: 't7', attempt: 1, path }])
  })
})

describe('by keyboard alone', () => {
  it('reads and decides from top to bottom', async () => {
    const work = new FakeChanges(change({ checks: checks({ state: 'failed', exitCode: 1 }) }))
    const note = { reason: 'owner_note', decision: 'joined', actorLogin: '', url: '' } as const
    work.events = [event(1), event(2, { ...note, excerpt: 'Name the host too.' })]
    await open(work, '/github')
    // The owner's words are the owner's, not those of an account without a name.
    expect(area('decisions')).toHaveTextContent('You #7')
    const link = await screen.findByRole('link', { name: 'Review change for #7' })
    link.focus()
    await userEvent.keyboard('{Enter}')
    await screen.findByRole('group', { name: 'Changed lines of README.md' })
    const passed: string[] = []
    screen.getByRole('link', { name: 'Back to the ticket' }).focus()
    while (document.activeElement !== button(APPROVE) && passed.length < 20) {
      await userEvent.tab()
      const now = document.activeElement as HTMLElement
      passed.push(now.getAttribute('aria-label') ?? now.textContent ?? '')
    }
    expect(passed.at(-1)).toBe(APPROVE)
    // Links, the output and the file: no line and no number is a stop.
    expect(passed.length).toBeLessThan(9)
    await userEvent.keyboard('{Enter}')
    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus()
    await userEvent.tab()
    expect(within(dialog).getByRole('button', { name: 'Approve anyway' })).toHaveFocus()
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(work.versions[0]!.state).toBe('approved'))
    await waitFor(() => expect(notices().querySelector('h2')).toHaveFocus())
  })

  it('is not taken back to the page after the owner has left the decision', async () => {
    const work = new FakeChanges(change())
    await open(work)
    await userEvent.click(button('Discard'))
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(button('Discard')).toHaveFocus())
    // A press on nothing, then news that take the button away.
    act(() => button('Discard').blur())
    await act(async () => void (await new Promise((done) => setTimeout(done, 5))))
    const { commit, approvalDigest } = work.versions[0]!
    work.approve({ attempt: 1, commit, approvalDigest })
    act(() => work.change('changes'))
    await screen.findByRole('heading', { name: 'Approved, publishing is not finished' })
    expect(document.body).toHaveFocus()
  })
})
