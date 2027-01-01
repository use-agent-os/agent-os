import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { t } from '@/i18n'
import { useOperatorStanding } from '@/lib/operator-standing'
import type { WorkEvent, WorkStatusResult, WorkTicket } from '@/lib/protocol/work.generated'
import { change } from '@/test/web-change'
import { coded, event, FakeWork, move, status, T0, ticket } from '@/test/web-github'
import { renderShell, resetShellState } from '@/test/web-shell'
import { useConnection } from '@/stores/connection'
import {
  approvalFor,
  CHANGE_HOLD_WORDS,
  CHANGE_STATE_WORDS,
  changeHoldText,
  CHECK_WORDS,
  DECISION_WORDS,
  decisionText,
  ERROR_WORDS,
  errorText,
  FLAG_WORDS,
  HOLD_WORDS,
  holdText,
  publicText,
  REASON_WORDS,
  reasonText,
  STAGE_WORDS,
  stageText,
  TICKET_WORDS,
  ticketWhy,
} from '@/lib/github/words'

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

function setVisibility(state: 'visible' | 'hidden'): void {
  Object.defineProperty(document, 'visibilityState', { value: state, configurable: true })
  document.dispatchEvent(new Event('visibilitychange'))
}

const area = (name: string) => document.querySelector<HTMLElement>(`[data-area="${name}"]`)!
const source = () => document.querySelector<HTMLElement>('[data-source]')!
const row = (number: number) =>
  document.querySelector<HTMLElement>(`button[data-ticket="t${number}"]`)!
const listed = () =>
  [...document.querySelectorAll<HTMLElement>('button[data-ticket]')].map((b) => b.dataset.ticket)

async function open(work: FakeWork, path = '/github') {
  const view = renderShell(path, work.rpc)
  await screen.findByRole('heading', { name: 'GitHub', level: 1 })
  await waitFor(() => {
    expect(source()).toBeTruthy()
    expect(document.querySelector('[data-slot="skeleton"]')).toBeNull()
  })
  return view
}

// Else the first test waits for them, and a busy machine takes longer than a test may.
beforeAll(async () => {
  await import('@/web/features/github/route')
  await import('@/web/features/github/GitHubPage')
})
beforeEach(() => {
  resetShellState()
  standing(true)
})
afterEach(() => setVisibility('visible'))

describe('a table for changes that this release cannot make', () => {
  // The page says how long ago things were.
  beforeEach(() => void vi.useFakeTimers({ toFake: ['Date'] }))
  afterEach(() => void vi.useRealTimers())

  it('changes no word of the page', async () => {
    const said: string[] = []
    for (const change of [
      { state: 'off', reason: 'disabled' },
      { state: 'blocked', reason: 'not_available' },
    ] as const) {
      const work = new FakeWork()
      work.status = status({ change })
      work.tickets = [
        ticket(7, { stage: 'needs_you', stageReason: 'run_failed' }),
        ticket(8, { stage: 'replying', stageReason: 'unreachable' }),
        ticket(9, { stage: 'queued' }),
        ticket(10),
      ]
      work.events = [event(1)]
      const { unmount } = await open(work, '/github?ticket=t7')
      await screen.findByRole('region', { name: 'Details of #7' })
      await waitFor(() => expect(listed()).toHaveLength(4))
      await screen.findAllByText('An allowed person mentioned the agent.')
      said.push(document.querySelector('main')!.textContent!)
      unmount()
    }
    expect(said[0]).toContain('The run failed')
    expect(said[1]).toBe(said[0])
  })
})

describe('the source', () => {
  it('is one quiet line while GitHub is being read', async () => {
    const work = new FakeWork()
    work.status = status({
      lastOkAt: Date.now() - 3.5 * 60_000,
      nextPollAt: Date.now() + 8 * 60_000,
    })
    await open(work)
    expect(source()).toHaveAttribute('data-source', 'ready')
    for (const text of ['acme/site', 'as @helper-bot', 'agent helper', 'mode observe']) {
      expect(source()).toHaveTextContent(text)
    }
    expect(source()).toHaveTextContent('read 3m ago')
    expect(source()).toHaveTextContent('next in 8m')
    expect(within(source()).queryByRole('heading')).toBeNull()
  })

  it.each(Object.entries(HOLD_WORDS))(
    'names %s in plain words with what to do about it',
    async (word, { setting, command, restart }) => {
      const work = new FakeWork()
      const state = word === 'disabled' ? 'off' : word === 'safe_mode' ? 'held' : 'blocked'
      work.status = status({ state, reason: word, nextPollAt: null })
      await open(work)
      const said = holdText(word)
      if (state === 'off') {
        expect(screen.getByRole('heading', { name: /Let people ask/ })).toBeVisible()
        return
      }
      expect(within(source()).getByRole('heading', { name: said.title })).toBeVisible()
      expect(within(source()).getByText(said.fix)).toBeVisible()
      if (setting) expect(within(source()).getByText(setting).tagName).toBe('CODE')
      if (command) expect(within(source()).getByText(command).tagName).toBe('CODE')
      const approval = approvalFor(setting)
      const shown = [...source().querySelectorAll('.gh-setting li')].map((li) => li.textContent)
      expect(shown).toEqual(
        approval === 'restart'
          ? ['agentos config reload', 'agentos gateway restart']
          : approval === 'reload'
            ? ['agentos config reload']
            : [],
      )
      expect(source()).toHaveTextContent(
        restart
          ? 'Nothing is read, run or posted until it restarts.'
          : 'Nothing is read, run or posted until this is fixed.',
      )
    },
  )

  it.each(Object.entries(ERROR_WORDS))('explains a failed read: %s', async (word, { setting }) => {
    const work = new FakeWork()
    const lastError = word === 'internal' ? 'internal: KeyError' : `${word} (HTTP 403)`
    work.status = status({
      state: 'failing',
      lastError,
      failures: 3,
      nextPollAt: Date.now() + 8 * 60_000,
    })
    await open(work)
    const said = errorText(word)
    expect(within(source()).getByRole('heading', { name: said.title })).toBeVisible()
    expect(within(source()).getByText(said.fix)).toBeVisible()
    if (setting) expect(within(source()).getByText(setting)).toBeVisible()
    expect(within(source()).getByText(lastError).tagName).toBe('CODE')
    expect(source()).toHaveTextContent('3 failed reads in a row')
    expect(source()).toHaveTextContent('next try in 8m')
  })

  it('says how an edit takes effect once, for every setting of the owner', () => {
    const fixes = [...Object.values(HOLD_WORDS), ...Object.values(ERROR_WORDS)]
    const work = fixes.filter((one) => one.setting?.startsWith('work.'))
    expect(work.length).toBeGreaterThan(12)
    for (const { setting } of work) expect(approvalFor(setting)).toBe('restart')
    expect(approvalFor('tools')).toBe('reload')
    expect(approvalFor('workspace_strict')).toBe('reload')
    // The agent's own settings apply at once.
    expect(approvalFor('agents.skills')).toBeNull()
    // The step stands beside the setting, not in each text again.
    for (const word of Object.keys(HOLD_WORDS)) {
      if (!approvalFor(HOLD_WORDS[word]!.setting)) continue
      expect(holdText(word).fix, word).not.toMatch(/restart|reload/)
    }
    for (const word of Object.keys(ERROR_WORDS)) {
      expect(errorText(word).fix, word).not.toMatch(/restart|reload/)
    }
  })

  it('shows a word it does not know instead of hiding it', async () => {
    const work = new FakeWork()
    work.status = status({ state: 'blocked', reason: 'moon_phase', nextPollAt: null })
    await open(work)
    expect(within(source()).getByText('moon_phase')).toBeVisible()
    expect(source()).toHaveTextContent('a reason this version does not know')
    // Not an entry of the table, though every object has it.
    expect(holdText('constructor').detail).toBe('constructor')
  })

  it('says how to set it up while it is off, and that it cannot save it', async () => {
    const work = new FakeWork()
    work.status = status({
      state: 'off',
      reason: 'disabled',
      repo: null,
      agentId: null,
      accountLogin: null,
      lastOkAt: null,
      nextPollAt: null,
    })
    await open(work)
    const setup = source()
    expect(setup).toHaveAttribute('data-source', 'off')
    expect(setup).toHaveTextContent('This page cannot save it.')
    expect(setup).toHaveTextContent('agent_id = "helper"')
    expect(setup).toHaveTextContent('agentos config reload')
    expect(setup).toHaveTextContent('put this in their place, as a second [work] is an error')
    expect(within(setup).getByRole('link', { name: /full guide/ })).toHaveAttribute(
      'href',
      'https://github.com/use-agent-os/agent-os/blob/main/docs/github-work.md',
    )
    const copied = vi.fn(() => Promise.resolve())
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: copied } })
    await act(async () => within(setup).getByRole('button', { name: 'Copy' }).click())
    vi.unstubAllGlobals()
    expect(copied).toHaveBeenCalledWith(expect.stringContaining('repo = "acme/site"'))
    // Nothing happened yet, so nothing else is listed and nothing is claimed.
    expect(area('tickets')).toBeNull()
    expect(screen.queryByText('Nothing needs you')).toBeNull()
  })

  it('does not show lists loading under the setup steps', async () => {
    const work = new FakeWork()
    work.status = status({ state: 'off', reason: 'disabled', nextPollAt: null })
    for (const method of ['work.tickets', 'work.events']) {
      work.rpc.handle(method, () => new Promise(() => {}))
    }
    renderShell('/github', work.rpc)
    await screen.findByRole('heading', { name: /Let people ask/ })
    expect(document.querySelector('main [data-slot="skeleton"]')).toBeNull()
  })

  it('keeps what happened readable after it was turned off again', async () => {
    const work = new FakeWork()
    work.status = status({ state: 'off', reason: 'disabled', nextPollAt: null })
    work.tickets = [ticket(7)]
    await open(work)
    await waitFor(() => expect(listed()).toEqual(['t7']))
  })
})

describe('whether something is public', () => {
  it('is certain once a push is noted, or nothing was ever approved', () => {
    const pull = { number: 8, url: 'https://github.com/acme/site/pull/8' }
    expect(publicText(change())).toBe('Nothing of it is public.')
    // An update, which was not approved yet: the pull request is there all the same.
    expect(publicText(change({ pull }))).toBe('Nothing of it is public.')
    for (const approvedAt of [T0, null])
      expect(publicText(change({ approvedAt, pushedAt: T0, pull }))).toMatch(
        /^Its commit is public .* does not take it back\.$/,
      )
    expect(publicText(change({ approvedAt: T0, pull }))).toBe(
      'It was approved, so its commit may be public in the agent’s fork already.',
    )
  })

  it('names the place to look for a draft nobody heard of, once a version was approved', () => {
    const draft =
      ' A draft pull request may be open from it too: look in acme/site on GitHub for one from helper-bot:agentos/issue-7-t7.'
    for (const pushedAt of [T0, null])
      for (const state of ['ready', 'discarded', 'superseded', 'approved'] as const) {
        const text = publicText(change({ state, approvedAt: T0, pushedAt }))
        expect(text.slice(-draft.length)).toBe(draft)
        expect(text).toMatch(pushedAt ? /^Its commit is public/ : /^It was approved, so its commit/)
      }
  })

  it('is left open where only the reason or the state is known', () => {
    for (const word of ['change_discarded', 'publish_refused', 'publish_branch_moved'])
      expect(ticketWhy(word).next).toContain('If its commit was pushed already, it stays public')
    const texts = [
      ...Object.keys(TICKET_WORDS).flatMap((w) => [ticketWhy(w).why, ticketWhy(w).next]),
      ...Object.values(CHANGE_STATE_WORDS).map((key) => t(key)),
    ]
    for (const text of texts) expect(text).not.toMatch(/not published|nothing (of it )?(was|is) p/i)
  })
})

describe('every word has a text', () => {
  it('in a sentence of its own, never the word itself', () => {
    const texts = [
      ...Object.keys(HOLD_WORDS).flatMap((w) => [holdText(w).title, holdText(w).fix]),
      ...Object.keys(ERROR_WORDS).flatMap((w) => [errorText(w).title, errorText(w).fix]),
      ...Object.keys(STAGE_WORDS).map(stageText),
      ...Object.keys(TICKET_WORDS).flatMap((w) => [ticketWhy(w).why, ticketWhy(w).next]),
      ...Object.keys(DECISION_WORDS).map(decisionText),
      ...Object.keys(REASON_WORDS).map(reasonText),
      ...Object.values(CHANGE_HOLD_WORDS).flatMap((w) => [t(w.title), t(w.fix)]),
      ...[CHANGE_STATE_WORDS, CHECK_WORDS, FLAG_WORDS].flatMap((words) =>
        Object.values(words).map((key) => t(key)),
      ),
    ]
    for (const text of texts) {
      expect(text).toMatch(/^[A-Z]|^gh /)
      expect(text).not.toMatch(/webGithub|does not know/)
    }
  })
})

describe('what needs you', () => {
  it('leads the page, with why, and is counted in the title', async () => {
    const work = new FakeWork()
    work.tickets = [
      ticket(1, { stage: 'stopped', endedAt: T0 + 5000 }),
      ticket(2, { stage: 'needs_you', stageReason: 'timed_out', replyUrl: null }),
      ticket(3),
      ticket(4, { stage: 'queued', attempt: 0, replyUrl: null }),
      ticket(5, { stage: 'running', replyUrl: null }),
      ticket(6, { stage: 'replying', replyUrl: null }),
      ticket(7, { stage: 'needs_you', stageReason: 'run_failed', replyUrl: null }),
    ]
    await open(work)
    await waitFor(() => expect(listed()).toEqual(['t7', 't2', 't5', 't6', 't4', 't3', 't1']))
    const needs = area('needs')
    expect(within(needs).getByRole('heading', { name: 'Needs you' })).toBeVisible()
    expect(needs).toHaveTextContent('The run was not done within its time limit and was cancelled')
    expect(screen.getByText('2 need you')).toBeVisible()
    // It comes before every other list, and reads before the decisions.
    expect(
      needs.compareDocumentPosition(area('tickets')) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
  })

  it('says whose loss it was and what came of it', () => {
    expect(ticketWhy('interrupted').why).toBe(
      'Its run was cut off three times, so it was not started again',
    )
    // The setup may have held it back for the 7 days: not GitHub's doing then.
    for (const word of ['reply_not_sent', 'delivery_timeout']) {
      expect(ticketWhy(word).why).toBe('The reply could not be posted for 7 days')
    }
  })

  it('stays on screen whatever the filter shows', async () => {
    const work = new FakeWork()
    work.tickets = [
      ticket(1, { stage: 'needs_you', stageReason: 'no_answer' }),
      ticket(2),
      ticket(3, { stage: 'stopped', endedAt: T0 }),
    ]
    await open(work)
    await waitFor(() => expect(listed()).toEqual(['t1', 't2', 't3']))
    // They are listed above, so the filter does not claim to show all.
    expect(screen.getByRole('radio', { name: 'All others' })).toBeChecked()
    await userEvent.click(screen.getByRole('radio', { name: 'Stopped' }))
    await waitFor(() => expect(listed()).toEqual(['t1', 't3']))
    await userEvent.click(screen.getByRole('radio', { name: 'Working' }))
    await waitFor(() => expect(listed()).toEqual(['t1']))
    expect(screen.getByText('No run is waiting or going')).toBeVisible()
  })

  it('says nothing does only once the gateway answered with an empty list', async () => {
    const work = new FakeWork()
    let answer: (value: unknown) => void = () => {}
    const stages = work.rpc.handlers.get('work.tickets')!
    work.rpc.handle('work.tickets', (params: Record<string, unknown>) =>
      params.stage === 'needs_you' ? new Promise((done) => (answer = done)) : stages(params),
    )
    renderShell('/github', work.rpc)
    await waitFor(() => expect(area('needs')).toHaveAttribute('data-state', 'unknown'))
    expect(screen.queryByText('Nothing needs you')).toBeNull()
    await act(async () => answer({ tickets: [], nextCursor: null }))
    expect(await screen.findByText('Nothing needs you')).toBeVisible()
    expect(work.rpc.callsTo('work.tickets')).toContainEqual({ stage: 'needs_you', limit: 100 })
  })

  it.each([
    [
      'GitHub asked for an hour of pause',
      status({ lastOkAt: Date.now() - 4 * 60_000, nextPollAt: Date.now() + 56 * 60_000 }),
      'Waiting to read',
    ],
    ['nothing was read yet', status({ lastOkAt: null, nextPollAt: null }), 'Starting to read'],
    [
      'the gateway started again two days later',
      status({ lastOkAt: Date.now() - 48 * 3_600_000, nextPollAt: null }),
      'Starting to read',
    ],
  ])('is not said while reading does not go on: %s', async (_name, value, line) => {
    const work = new FakeWork()
    work.status = value
    await open(work)
    expect(await screen.findByText('No ticket needs you')).toBeVisible()
    expect(screen.queryByText('Nothing needs you')).toBeNull()
    expect(source()).toHaveTextContent(line)
    expect(source().querySelector('.text-ok')).toBeNull()
  })

  it('is taken back when the gateway stops answering about its state', async () => {
    const work = new FakeWork()
    await open(work)
    expect(await screen.findByText('Nothing needs you')).toBeVisible()
    expect(source().querySelector('.text-ok')).toBeTruthy()
    work.rpc.handle('work.status', () => {
      throw coded('INTERNAL', 'the database is locked')
    })
    act(() => work.change('source'))
    expect(await screen.findByText('No ticket needs you')).toBeVisible()
    expect(source()).toHaveTextContent('Last known: acme/site')
    expect(source().querySelector('.text-ok')).toBeNull()
    expect(screen.getByRole('alert')).toHaveTextContent('the database is locked')
  })

  it('says the next step on a closed row, and in full on an opened one', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'reply_thread_locked' })]
    await open(work)
    const item = (await waitFor(() => row(7))).closest('li')!
    expect(item).toHaveTextContent('the thread is locked. Unlock the thread on GitHub, then ask')
    await userEvent.click(row(7))
    expect(item).not.toHaveTextContent('then ask again')
    expect(item).toHaveTextContent('A new mention there by an allowed person then starts')
  })

  it('says when there are more than one page of them', async () => {
    const work = new FakeWork()
    work.tickets = Array.from({ length: 101 }, (_, i) =>
      ticket(i + 1, { stage: 'needs_you', stageReason: 'run_failed' }),
    )
    await open(work)
    expect(await screen.findByText('More than 100 need you')).toBeVisible()
  })

  it('says when they could not be read again, above the ones that were', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })]
    await open(work)
    await waitFor(() => expect(row(7)).toBeTruthy())
    work.rpc.handle('work.tickets', () => {
      throw coded('INTERNAL', 'the database is locked')
    })
    act(() => work.change('tickets'))
    const alert = await within(area('needs')).findByRole('alert')
    expect(alert).toHaveTextContent('Could not check what needs you')
    expect(area('needs')).toContainElement(row(7))
  })

  it.each(['blocked', 'held', 'failing'] as const)(
    'claims it for the tickets alone while the source is %s',
    async (state) => {
      const work = new FakeWork()
      work.status = status({ state, reason: 'nobody_allowed', lastError: 'unreachable' })
      await open(work)
      expect(await screen.findByText('No ticket needs you')).toBeVisible()
      expect(screen.queryByText('Nothing needs you')).toBeNull()
    },
  )

  it('does not claim it while the read failed or the gateway is away', async () => {
    const work = new FakeWork()
    work.rpc.handle('work.tickets', () => {
      throw coded('INTERNAL', 'the database is locked')
    })
    const view = await open(work)
    expect(await screen.findByText('Could not check what needs you')).toBeVisible()
    expect(screen.queryByText('Nothing needs you')).toBeNull()
    view.unmount()

    resetShellState()
    useConnection.getState().setState('disconnected')
    await open(new FakeWork())
    expect(screen.queryByText('Nothing needs you')).toBeNull()
    expect(screen.getByText(/when the connection was lost/)).toBeVisible()
    // The last answer said "ready", which holds no longer.
    expect(source()).toHaveTextContent('Last known: acme/site')
    expect(source().querySelector('.text-ok')).toBeNull()
  })
})

describe('a ticket', () => {
  it('names the thread, who asked and its stage, and links to all three places', async () => {
    const work = new FakeWork()
    work.tickets = [
      ticket(7, { title: 'How do I change the port?', updatedAt: Date.now() - 5.5 * 60_000 }),
    ]
    await open(work)
    const item = (
      await screen.findByRole('button', { name: '#7 How do I change the port?' })
    ).closest('li')!
    expect(item).toHaveTextContent('asked by alice')
    expect(item).toHaveTextContent('Answered')
    expect(item).toHaveTextContent('5m ago')
    expect(within(item).getByRole('link', { name: 'Thread #7 on GitHub' })).toHaveAttribute(
      'href',
      'https://github.com/acme/site/issues/7',
    )
    const reply = within(item).getByRole('link', { name: 'Reply in #7 on GitHub' })
    expect(reply).toHaveAttribute('href', 'https://github.com/acme/site/issues/7#issuecomment-1')
    expect(reply).toHaveAttribute('rel', 'noopener noreferrer')
    expect(
      within(item).getByRole('link', { name: 'Latest run for #7, its session' }),
    ).toHaveAttribute('href', '/chat/helper/github/channel/acme-site-7')
  })

  it('has no session link before its first run, and no reply link before a reply', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'queued', attempt: 0, sessionKey: null, replyUrl: null })]
    await open(work)
    await waitFor(() => expect(row(7)).toBeTruthy())
    expect(within(area('tickets')).getAllByRole('link')).toHaveLength(1)
  })

  it('says of a change that waits why changes are held, and what to do', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'queued', stageReason: 'change_held' })]
    work.status = status({ change: { state: 'blocked', reason: 'check_command_missing' } })
    await open(work, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    const { title, fix } = changeHoldText('check_command_missing')
    expect(within(detail).getByText(`${title}. ${fix}`)).toBeVisible()
    expect(detail).toHaveTextContent('It goes on by itself once changes are not held any more.')
    expect(within(detail).getByText('work.change.check_command').tagName).toBe('CODE')
    expect([...detail.querySelectorAll('.gh-setting li')].map((li) => li.textContent)).toEqual([
      'agentos config reload',
      'agentos gateway restart',
    ])
  })

  it('says of a failed answer that a change of its thread goes on by itself', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })]
    work.status = status({ change: { state: 'blocked', reason: 'cannot_confine' } })
    await open(work, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    expect(detail).toHaveTextContent('If a change was asked for in this thread too')
  })

  it.each(['run_failed', 'timed_out', 'interrupted'])(
    'does not say so when the run of the change itself ended with %s',
    async (stageReason) => {
      const work = new FakeWork()
      const change = { attempt: 2, state: 'failed' as const }
      work.tickets = [ticket(7, { stage: 'needs_you', stageReason, attempt: 2, change })]
      work.status = status({ change: { state: 'blocked', reason: 'cannot_confine' } })
      await open(work, '/github?ticket=t7')
      const detail = await screen.findByRole('region', { name: 'Details of #7' })
      expect(detail).toHaveTextContent('A new mention by an allowed person')
      expect(detail).not.toHaveTextContent('If a change was asked for in this thread too')
    },
  )

  it('opens in place from the keyboard and shows its comments with decision and reason', async () => {
    const user = userEvent.setup()
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'reply_thread_locked' })]
    work.events = [
      event(1),
      event(2, { decision: 'joined', reason: 'context', mentioned: false, excerpt: 'And also' }),
      event(3, { ticketId: 't9', excerpt: 'Another thread' }),
    ]
    const { router } = await open(work)
    await waitFor(() => expect(row(7)).toBeTruthy())
    row(7).focus()
    await user.keyboard('{Enter}')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    expect(row(7)).toHaveAttribute('aria-expanded', 'true')
    expect(router.state.location.search).toBe('?ticket=t7')
    await waitFor(() => expect(within(detail).getAllByRole('listitem')).toHaveLength(2))
    const [newest, oldest] = within(detail).getAllByRole('listitem')
    expect(newest).toHaveTextContent('Joined')
    expect(newest).toHaveTextContent('context for the next run')
    expect(newest).toHaveTextContent('And also')
    expect(oldest).toHaveTextContent('An allowed person mentioned the agent.')
    expect(detail).toHaveTextContent('Unlock the thread on GitHub first')
    expect(detail).toHaveTextContent('do not go on working in it')
    expect(detail).not.toHaveTextContent('Another thread')
    await user.keyboard('{Enter}')
    expect(screen.queryByRole('region', { name: 'Details of #7' })).toBeNull()
    expect(row(7)).toHaveFocus()
  })
})

describe('a reason on a ticket that does not need you', () => {
  const line = (number: number) => row(number).closest('li')!.querySelector('.gh-why')?.textContent

  it('says what the ticket does now, then why the last try to post failed', async () => {
    const work = new FakeWork()
    work.tickets = [
      ticket(7, { stage: 'replying', stageReason: 'not_signed_in (HTTP 401)' }),
      ticket(8, { stage: 'replying', stageReason: 'restart_needed' }),
      ticket(9, { stage: 'replying' }),
    ]
    await open(work, '/github?ticket=t7')
    await waitFor(() => expect(row(7)).toBeTruthy())
    expect(line(7)).toBe(
      'Posting the reply. The last try failed: gh is not signed in. It is tried again.',
    )
    expect(row(7).closest('li')).toHaveTextContent('tried for up to 7 days')
    expect(line(8)).toContain('The last try failed: The gateway has to be restarted.')
    expect(line(9)).toBeUndefined()
    expect(row(9).closest('li')).toHaveTextContent('Posting the reply')
    expect(area('needs')).toHaveAttribute('data-state', 'clear')
  })

  it('says that a ticket waits for its repository, only while another one is named', async () => {
    const work = new FakeWork()
    const other = { repo: 'acme/old', stageReason: 'repository_changed' }
    work.tickets = [
      ticket(7, { ...other, stage: 'queued' }),
      ticket(8, { ...other, stage: 'replying' }),
      // Its last try was before the change, and the next one is not due yet.
      ticket(10, { ...other, stage: 'replying', stageReason: 'unreachable' }),
      ticket(9, { stage: 'queued', stageReason: 'repository_changed' }),
    ]
    await open(work, '/github?ticket=t8')
    await waitFor(() => expect(row(8)).toBeTruthy())
    expect(line(7)).toBe('Waiting for a run. The config names another repository now.')
    expect(line(8)).toBe('The reply is saved and waits. The config names another repository now.')
    expect(line(10)).toBe(line(8))
    const detail = await screen.findByRole('region', { name: 'Details of acme/old#8' })
    expect(detail).toHaveTextContent('posted once this setting names its repository again')
    expect(within(detail).getByText('work.github.repo')).toBeVisible()
    expect(within(detail).getByText('agentos config reload')).toBeVisible()
    // Its repository is read again, and the ticket had no turn yet.
    expect(line(9)).toBeUndefined()
    expect(area('needs')).toHaveAttribute('data-state', 'clear')
  })

  const approved = { change: { attempt: 1, state: 'approved' }, replyUrl: null } as const
  it.each([
    ['nothing went wrong yet', null, undefined, null],
    [
      'the push fails',
      'push_failed',
      'The last try failed: The commit could not be pushed to GitHub. It is tried again.',
      'that the agent’s account may push to its fork',
    ],
    [
      'an error nobody expected',
      'publish_error',
      'The last try failed: The gateway ran into an error of its own. It is tried again.',
      'under turn_outbox.delivery_failed',
    ],
    [
      'the login is another one',
      'account_mismatch',
      'The last try failed: gh is signed in as a different account than the config names. It is tried again.',
      'work.github.account_id',
    ],
  ])('speaks of a change, not of an answer, until it is published: %s', async (_name, ...said) => {
    const [stageReason, why, fix] = said
    const work = new FakeWork()
    work.status = status({ change: { state: 'ready', reason: null } })
    work.tickets = [ticket(7, { ...approved, stage: 'replying', stageReason })]
    await open(work, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    expect(line(7)).toBe(why && `Publishing the change. ${why}`)
    expect(row(7).closest('li')).toHaveTextContent('Publishing the change')
    expect(detail).toHaveTextContent('for up to 7 days after your approval')
    if (fix) expect(detail).toHaveTextContent(fix)
    expect(row(7).closest('li')).not.toHaveTextContent(/answer is saved|the reply/i)
    // Published, it owes the reply like any other.
    move(work.tickets[0]!, 'replying', { change: { attempt: 1, state: 'published' } })
    act(() => work.change('tickets'))
    await waitFor(() => expect(row(7).closest('li')).toHaveTextContent('Posting the reply'))
  })

  it.each([null, 'unreachable', 'not_signed_in (HTTP 401)'])(
    'says that an approved change waits while changes are held, and why, not what the last try met: %s',
    async (stageReason) => {
      const work = new FakeWork()
      work.status = status({ change: { state: 'off', reason: 'disabled' } })
      work.tickets = [ticket(7, { ...approved, stage: 'replying', stageReason })]
      await open(work, '/github?ticket=t7')
      const detail = await screen.findByRole('region', { name: 'Details of #7' })
      const shown = row(7).closest('li')!
      expect(line(7)).toBeUndefined()
      expect(shown).toHaveTextContent('The approved change waits')
      expect(shown).not.toHaveTextContent(/Publishing the change|tried|gh auth login|the network/)
      expect(detail).toHaveTextContent('Changing code on request is turned off. Set it to true.')
      expect(detail).toHaveTextContent('more than 7 days from your approval, you decide again')
      const [setting, ...others] = detail.querySelectorAll('.gh-setting code')
      expect(setting).toHaveTextContent('work.change.enabled')
      expect(others.map((code) => code.textContent)).toEqual([
        'agentos config reload',
        'agentos gateway restart',
      ])
    },
  )

  it('says so too while all of GitHub work is held, and why only once', async () => {
    const work = new FakeWork()
    const all = { state: 'blocked', reason: 'tools_reduced' } as const
    work.status = status({ ...all, nextPollAt: null, change: all })
    work.tickets = [ticket(7, { ...approved, stage: 'replying', stageReason: 'not_signed_in' })]
    await open(work, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    expect(row(7).closest('li')).toHaveTextContent('The approved change waits')
    expect(row(7).closest('li')).not.toHaveTextContent(/Publishing the change|is tried/)
    expect(detail.querySelector('.gh-setting')).toBeNull()
    expect(within(source()).getByText('tools').tagName).toBe('CODE')
  })

  it('says that an approved change waits for its repository', async () => {
    const work = new FakeWork()
    const other = { ...approved, repo: 'acme/old', stage: 'replying' } as const
    work.tickets = [ticket(7, { ...other, stageReason: 'repository_changed' }), ticket(8, other)]
    await open(work, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of acme/old#7' })
    expect(line(7)).toBe('The approved change waits. The config names another repository now.')
    expect(line(8)).toBe(line(7))
    expect(detail).toHaveTextContent('published once this setting names its repository again')
    expect(within(detail).getByText('work.github.repo')).toBeVisible()
    expect(row(7).closest('li')).not.toHaveTextContent(/saved|posted/)
  })

  it('does not say to ask again in a thread whose repository is not read', async () => {
    const work = new FakeWork()
    const failed = { stage: 'needs_you', stageReason: 'run_failed' } as const
    work.tickets = [ticket(7, { ...failed, repo: 'acme/old' }), ticket(8, failed)]
    await open(work, '/github?ticket=t7')
    await waitFor(() => expect(row(8)).toBeTruthy())
    expect(row(7).closest('li')).toHaveTextContent('only once this setting names its repository')
    await userEvent.click(row(7))
    expect(line(7)).toBe('The run failed. Its repository is not read now.')
    expect(line(8)).toBe('The run failed. Ask again in the thread to start another run.')
  })

  it('takes a repository for the same one in capitals', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { repo: 'Acme/Site', stage: 'queued' })]
    await open(work)
    await waitFor(() => expect(row(7)).toBeTruthy())
    expect(row(7)).toHaveTextContent(/^#7/)
    expect(line(7)).toBeUndefined()
  })

  it('keeps the advice about a reply that is out, wherever it was posted', async () => {
    const work = new FakeWork()
    work.tickets = [
      ticket(7, { repo: 'acme/old', stage: 'needs_you', stageReason: 'posted_as_other_account' }),
    ]
    await open(work)
    await waitFor(() => expect(row(7)).toBeTruthy())
    expect(line(7)).toContain('Look at the reply, and delete it if it should not stand.')
  })

  it('moves only the mark of a ticket that is worked on', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'queued' }), ticket(8, { stage: 'running' })]
    await open(work)
    await waitFor(() => expect(row(8)).toBeTruthy())
    const mark = (number: number) => row(number).closest('li')!.querySelector('.gh-glyph')!
    expect(mark(7).querySelector('.status-glyph')).toBeNull()
    expect(mark(7).querySelector('.gh-queued')).toBeTruthy()
    expect(mark(8).querySelector('.status-glyph[data-state="working"]')).toBeTruthy()
  })

  it('tells a ticket the gateway ended from one the owner stopped', async () => {
    const work = new FakeWork()
    work.tickets = [
      ticket(7, { stage: 'stopped', stageReason: 'agent_changed', endedAt: T0 }),
      ticket(8, { stage: 'stopped', endedAt: T0 }),
    ]
    await open(work)
    await waitFor(() => expect(listed()).toEqual(['t8', 't7']))
    expect(row(7).closest('li')).toHaveTextContent('so the gateway ended the ticket')
    expect(row(8).closest('li')!.querySelector('.gh-why')).toBeNull()
  })

  it('does not say nothing was posted when another account posted it', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'posted_as_other_account' })]
    await open(work, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    expect(detail).toHaveTextContent('Look at the reply and delete it')
    expect(detail).not.toHaveTextContent('No reply was posted')
    expect(screen.getByRole('link', { name: 'Reply in #7 on GitHub' })).toBeVisible()
  })
})

describe('a hold of changes that only the owner can end', () => {
  /** The holds that ask nothing of the owner (`lib/github/hold.ts`). */
  const QUIET = ['disabled', 'not_available', 'repository_changed']
  const queued = (number: number, extra: Partial<WorkTicket> = {}) =>
    ticket(number, { stage: 'queued', stageReason: 'change_held', ...extra })
  const approved = (number: number) =>
    ticket(number, { stage: 'replying', change: { attempt: 1, state: 'approved' } })
  const holds = (reason: string, extra = {}) =>
    status({ change: { state: reason === 'disabled' ? 'off' : 'blocked', reason }, ...extra })
  async function show(
    now: WorkStatusResult,
    tickets: WorkTicket[],
    path = '/github',
    fails = false,
  ) {
    const work = new FakeWork()
    Object.assign(work, { status: now, tickets })
    const list = work.rpc.handlers.get('work.tickets')!
    const read = Object.assign(work, { fails })
    work.rpc.handle('work.tickets', (params: Record<string, unknown>) => {
      // The page's own list of them is shorter.
      if (read.fails && params.stage === 'queued' && params.limit === 100) {
        throw coded('UNAVAILABLE', 'busy')
      }
      return list(params)
    })
    await open(work, path)
    return read
  }
  const notice = () => document.querySelector<HTMLElement>('[data-hold]')

  it.each(Object.keys(CHANGE_HOLD_WORDS))('%s: what the page says of it', async (reason) => {
    await show(holds(reason), [queued(7)])
    const { title, fix, setting } = changeHoldText(reason)
    await waitFor(() => expect(row(7)).toBeTruthy())
    const why = row(7).closest('li')!.querySelector('.gh-why')!
    expect(why).toHaveTextContent(`Waiting for a run. Held: ${title}.`)
    if (QUIET.includes(reason)) {
      expect(await screen.findByText('Nothing needs you')).toBeVisible()
      expect(notice()).toBeNull()
      return
    }
    await waitFor(() => expect(notice()).toBeTruthy())
    expect(area('needs')).toContainElement(notice())
    expect(within(notice()!).getByRole('heading', { name: title })).toBeVisible()
    expect(notice()).toHaveTextContent('1 requested change waits for your setup')
    expect(within(notice()!).getByText(fix)).toBeVisible()
    if (setting) expect(within(notice()!).getByText(setting).tagName).toBe('CODE')
    expect(screen.queryByText(/Nothing needs you|No ticket needs you/)).toBeNull()
    expect(screen.getByText('1 needs you')).toBeVisible()
  })

  it('is said once, above the tickets that need the owner', async () => {
    const failed = ticket(5, { stage: 'needs_you', stageReason: 'run_failed' })
    await show(holds('cannot_confine'), [failed, queued(7), queued(8), approved(9)])
    await waitFor(() => expect(notice()).toBeTruthy())
    expect(document.querySelectorAll('[data-hold]')).toHaveLength(1)
    expect(notice()).toHaveTextContent('3 requested changes wait for your setup')
    expect(within(area('needs')!).getAllByRole('listitem')).toHaveLength(1)
    expect(screen.getByText('2 need you')).toBeVisible()
    const waiting = row(9).closest('li')!
    expect(waiting).toHaveTextContent('The approved change waits. Held: This machine cannot')
    expect(waiting.textContent!.match(/The approved change waits/g)).toHaveLength(1)
  })

  it('is said also where the filter leaves those tickets out', async () => {
    await show(holds('git_not_found'), [queued(7), ticket(1)], '/github?show=answered')
    await waitFor(() => expect(notice()).toBeTruthy())
    expect(listed()).toEqual(['t1'])
    expect(screen.queryByText('Nothing needs you')).toBeNull()
  })

  it.each([
    ['nothing waits for it', holds('git_not_found'), {}],
    ['the ticket is of another repository', holds('git_not_found'), { repo: 'acme/old' }],
  ])('is not said while %s', async (_name, now, extra) => {
    const other = 'repo' in extra ? queued(7, extra) : ticket(7, { stage: 'queued' })
    await show(now, [other])
    expect(await screen.findByText('Nothing needs you')).toBeVisible()
    expect(notice()).toBeNull()
  })

  it('is not said beside a hold of all GitHub work, which the page has already', async () => {
    const all = { state: 'held', reason: 'safe_mode', nextPollAt: null } as const
    await show(holds('check_command_missing', all), [queued(7)])
    expect(await screen.findByText('No ticket needs you')).toBeVisible()
    expect(notice()).toBeNull()
    expect(source()).toHaveTextContent('The gateway is in safe mode')
  })

  it('keeps "Nothing needs you" back while what waits cannot be read', async () => {
    const work = await show(holds('git_not_found'), [queued(7)], '/github', true)
    expect(await screen.findByText(/^Could not check what needs you/)).toBeVisible()
    expect(row(7)).toBeTruthy()
    expect(screen.queryByText(/Nothing needs you|No ticket needs you/)).toBeNull()
    work.fails = false
    await userEvent.setup().click(within(area('needs')!).getByRole('button'))
    await waitFor(() => expect(notice()).toBeTruthy())
  })

  it('names the reason of now when only that changes', async () => {
    const work = await show(holds('git_not_found'), [queued(7)])
    await waitFor(() => expect(notice()).toHaveAttribute('data-hold', 'git_not_found'))
    work.status = holds('cannot_confine')
    act(() => work.change('source'))
    await waitFor(() => expect(notice()).toHaveAttribute('data-hold', 'cannot_confine'))
    expect(notice()).toHaveTextContent('This machine cannot close the check off')
  })

  it('goes once the gateway says that changes are not held any more', async () => {
    const work = await show(holds('git_not_found'), [queued(7)])
    await waitFor(() => expect(notice()).toBeTruthy())
    work.status = status({ change: { state: 'ready', reason: null } })
    act(() => work.change('source'))
    expect(await screen.findByText('Nothing needs you')).toBeVisible()
    expect(notice()).toBeNull()
  })
})

describe('decisions', () => {
  it('gives each comment its outcome and a plain reason, and marks what did not run', async () => {
    const work = new FakeWork()
    work.events = [
      event(1),
      event(2, { decision: 'refused', reason: 'sender_not_allowed', actorLogin: 'mallory' }),
      event(3, {
        decision: 'would_accept',
        reason: 'allowed_person_without_mention',
        repoThread: 'acme/site#8',
        ticketId: null,
      }),
    ]
    await open(work)
    const list = await waitFor(() => {
      const items = within(area('decisions')).getAllByRole('listitem')
      expect(items).toHaveLength(3)
      return items
    })
    expect(list[0]).toHaveTextContent('Would accept')
    expect(list[0]).toHaveTextContent('not run')
    expect(list[0]).toHaveTextContent('Nothing ran for it.')
    expect(list[0]).toHaveTextContent('alice #8')
    expect(list[1]).toHaveTextContent('mallory #7')
    expect(list[1]).toHaveTextContent('Refused')
    expect(list[1]).toHaveTextContent('not on the list of people who may ask')
    // Nothing more to say about an ordinary mention; an opened ticket still says it.
    expect(list[2]!.querySelector('.gh-reason')!.textContent!.trim()).toBe('Accepted')
    for (const item of [list[1], list[2]]) expect(item).not.toHaveTextContent('not run')
  })
})

it('says which comments are listed while the mode is off', async () => {
  const work = new FakeWork()
  work.status = status({ acceptMode: 'off' })
  await open(work)
  expect(area('decisions')).toHaveTextContent('mention the agent or belong to an open ticket')
})

describe('while the tickets that need you cannot be read', () => {
  const broken = (work: FakeWork) => {
    const real = work.rpc.handlers.get('work.tickets')!
    work.rpc.handle('work.tickets', (params: Record<string, unknown>) => {
      if (params.stage === 'needs_you') throw coded('INTERNAL', 'the database is locked')
      return real(params)
    })
    return () => work.rpc.handle('work.tickets', real)
  }

  it('does not say that there are none, nor that the opened one is not shown', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })]
    const mend = broken(work)
    await open(work, '/github?ticket=t7')
    expect(await screen.findByText('Could not check what needs you')).toBeVisible()
    expect(within(area('tickets')).getByText('No other tickets.')).toBeVisible()
    expect(screen.queryByText('No tickets yet')).toBeNull()
    expect(screen.queryByText(/is not in the lists shown/)).toBeNull()

    mend()
    await userEvent.click(within(area('needs')).getByRole('button'))
    await waitFor(() => expect(area('needs')).toContainElement(row(7)))
  })

  it('says neither after an empty answer that could not be read again', async () => {
    const work = new FakeWork()
    await open(work, '/github?ticket=t7')
    expect(await screen.findByText(/is not in the lists shown/)).toBeVisible()
    expect(screen.getByText('No tickets yet')).toBeVisible()
    broken(work)
    act(() => work.change('tickets'))
    expect(await screen.findByText('Could not check what needs you')).toBeVisible()
    expect(screen.queryByText('No tickets yet')).toBeNull()
    expect(screen.queryByText(/is not in the lists shown/)).toBeNull()
  })
})

describe('stopping a ticket', () => {
  async function ask(work: FakeWork) {
    const view = await open(work, '/github?ticket=t7')
    await userEvent.click(await screen.findByRole('button', { name: 'Stop ticket #7' }))
    return { view, dialog: await screen.findByRole('alertdialog') }
  }

  it('can be scrolled where the window is too low for it', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    const { dialog } = await ask(work)
    expect(dialog).toHaveClass('max-h-[calc(100dvh-2rem)]', 'overflow-y-auto')
  })

  it.each([
    ['queued', /waiting run does not start/],
    ['running', /run in progress is cancelled and its answer is not posted/],
    ['replying', /already on its way to GitHub at that moment can still appear/],
    ['answered', /What was posted stays on GitHub/],
    ['needs_you', /No run is going/],
  ] as const)('says what it does to a ticket that is %s, then does it', async (stage, words) => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage })]
    const { dialog } = await ask(work)
    expect(dialog).toHaveTextContent(words)
    expect(dialog).toHaveTextContent('posts nothing more')
    expect(dialog).toHaveTextContent('only a new mention by an allowed person')
    expect(dialog).toHaveTextContent('start without its earlier comments and replies')
    expect(work.rpc.callsTo('work.stop')).toEqual([])
    await userEvent.click(within(dialog).getByRole('button', { name: 'Stop ticket' }))
    expect(await screen.findByText('The ticket for #7 is stopped.')).toBeVisible()
    expect(work.rpc.callsTo('work.stop')).toEqual([{ ticketId: 't7' }])
    await waitFor(() => expect(row(7).closest('li')).toHaveAttribute('data-stage', 'stopped'))
    // The button it was asked from is gone; the keyboard is back on the ticket.
    expect(screen.queryByRole('button', { name: 'Stop ticket #7' })).toBeNull()
    await waitFor(() => expect(row(7)).toHaveFocus())
  })

  it('speaks of the change, not of an answer, while one is published', async () => {
    const work = new FakeWork()
    const change = { attempt: 1, state: 'approved' } as const
    work.tickets = [ticket(7, { stage: 'replying', change })]
    const { dialog } = await ask(work)
    expect(dialog).toHaveTextContent('Nothing more of the change is published.')
    expect(dialog).toHaveTextContent('What was pushed already')
    expect(dialog).not.toHaveTextContent('saved answer')
  })

  it('stops nothing when it is called off', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    const { dialog } = await ask(work)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Keep it' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(work.rpc.callsTo('work.stop')).toEqual([])
  })

  it('explains what to do in a browser that has not proved it is the owner', async () => {
    standing(false)
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    const { dialog } = await ask(work)
    expect(dialog).toHaveTextContent('Unlock this browser to stop a ticket')
    expect(within(dialog).getByText('agentos console --unlock')).toBeVisible()
    expect(within(dialog).queryByRole('button', { name: 'Stop ticket' })).toBeNull()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Unlock this browser' }))
    // The shell's own unlock dialog, and the keyboard in it.
    await waitFor(() => expect(screen.getByLabelText('Owner secret')).toHaveFocus())
    expect(screen.getByRole('dialog', { name: 'Unlock this browser' })).toBeVisible()
    expect(work.rpc.callsTo('work.stop')).toEqual([])
    act(() => standing(true))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    // Back at the ticket: nothing was stopped by unlocking.
    await waitFor(() => expect(document.querySelector('button[data-ticket="t7"]')).toHaveFocus())
    expect(work.rpc.callsTo('work.stop')).toEqual([])
  })

  it('explains the same when only the gateway knew it would refuse', async () => {
    standing(null)
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    work.rpc.handle('work.stop', () => {
      throw coded('work.operator_required', 'Stopping a ticket is the owner’s decision')
    })
    const { dialog } = await ask(work)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Stop ticket' }))
    await waitFor(() => expect(dialog).toHaveTextContent('Nothing was stopped.'))
    expect(within(dialog).getByRole('button', { name: 'Unlock this browser' })).toBeVisible()
  })

  it('says so when the ticket had ended already', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    const { dialog } = await ask(work)
    // Ended elsewhere, and this page has not heard of it yet.
    Object.assign(work.tickets[0]!, { stage: 'stopped', endedAt: Date.now() })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Stop ticket' }))
    expect(await screen.findByText(/had already ended. Nothing was changed/)).toBeVisible()
    expect(screen.queryByText('The ticket for #7 is stopped.')).toBeNull()
  })

  it('offers nothing to stop once the page hears that the ticket ended', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    const { dialog } = await ask(work)
    move(work.tickets[0]!, 'stopped', { endedAt: Date.now() })
    act(() => work.change('tickets'))
    await waitFor(() => expect(dialog).toHaveTextContent('This ticket has ended'))
    expect(within(dialog).queryByRole('button', { name: 'Stop ticket' })).toBeNull()
  })

  it('says what it does to the ticket as it is, not as a hidden list last had it', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    await open(work)
    await waitFor(() => expect(row(7)).toBeTruthy())
    await userEvent.click(screen.getByRole('radio', { name: 'Answered' }))
    await waitFor(() => expect(row(7)).toBeNull())
    move(work.tickets[0]!, 'answered')
    act(() => work.change('tickets'))
    await waitFor(() => expect(row(7)).toBeTruthy())
    await userEvent.click(row(7))
    await userEvent.click(await screen.findByRole('button', { name: 'Stop ticket #7' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('What was posted stays on GitHub.')
    expect(dialog).not.toHaveTextContent('run in progress')
    // It goes on into a list the filter leaves out, and ends there.
    move(work.tickets[0]!, 'running')
    act(() => work.change('tickets'))
    await waitFor(() => expect(dialog).toHaveTextContent('The run in progress is cancelled'))
    move(work.tickets[0]!, 'stopped', { endedAt: Date.now() })
    act(() => work.change('tickets'))
    await waitFor(() => expect(dialog).toHaveTextContent('This ticket has ended'))
  })

  it('sends one stop for two presses, and stays open until it is answered', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    let answer: () => void = () => {}
    const stop = work.rpc.handlers.get('work.stop')!
    work.rpc.handle('work.stop', async (params: Record<string, unknown>) => {
      await new Promise<void>((done) => (answer = done))
      return stop(params)
    })
    const { dialog } = await ask(work)
    const button = within(dialog).getByRole('button', { name: 'Stop ticket' })
    await userEvent.click(button)
    await userEvent.click(button)
    expect(button).toHaveTextContent('Stopping…')
    await userEvent.keyboard('{Escape}')
    expect(screen.getByRole('alertdialog')).toBeVisible()
    await act(async () => answer())
    expect(await screen.findByText('The ticket for #7 is stopped.')).toBeVisible()
    expect(work.rpc.callsTo('work.stop')).toHaveLength(1)
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
  })

  describe('without an answer', () => {
    /** The dialog closed after ten seconds, with the stop still on its way. */
    async function leave(work: FakeWork) {
      let settle: (error?: Error) => void = () => {}
      const stop = work.rpc.handlers.get('work.stop')!
      work.rpc.handle('work.stop', async (params: Record<string, unknown>) => {
        await new Promise<void>((done, fail) => (settle = (e) => (e ? fail(e) : done())))
        return stop(params)
      })
      const { dialog } = await ask(work)
      vi.useFakeTimers({ shouldAdvanceTime: true })
      fireEvent.click(within(dialog).getByRole('button', { name: 'Stop ticket' }), { detail: 1 })
      await act(async () => void (await vi.advanceTimersByTimeAsync(9_000)))
      expect(within(dialog).getByRole('button', { name: 'Keep it' })).toBeDisabled()
      await act(async () => void (await vi.advanceTimersByTimeAsync(1_500)))
      expect(within(dialog).getByRole('status')).toHaveTextContent('Not confirmed yet.')
      fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
      vi.useRealTimers()
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
      return (error?: Error) => act(async () => settle(error))
    }

    it.each([
      ['lost', new Error('Connection closed'), /^#7: .* did not confirm the stop: Connection/],
      [
        'refused',
        coded('work.operator_required', 'raw'),
        '#7: Unlock this browser to stop a ticket',
      ],
    ])('it can be closed after ten seconds, and is told then: %s', async (_name, error, words) => {
      const work = new FakeWork()
      work.tickets = [ticket(7, { stage: 'running' })]
      const answer = await leave(work)
      await answer(error)
      expect(await screen.findByText(words)).toBeVisible()
      expect(work.rpc.callsTo('work.stop')).toHaveLength(1)
    })

    it('the answer leaves the dialog about another ticket open', async () => {
      const work = new FakeWork()
      work.tickets = [ticket(7, { stage: 'running' }), ticket(8, { stage: 'running' })]
      const answer = await leave(work)
      await userEvent.click(row(8))
      await userEvent.click(await screen.findByRole('button', { name: 'Stop ticket #8' }))
      await screen.findByRole('alertdialog')
      await answer()
      expect(await screen.findByText('The ticket for #7 is stopped.')).toBeVisible()
      expect(screen.getByRole('alertdialog')).toHaveTextContent('Stop the ticket for #8?')
    })
  })

  it('does not take the second half of a double click for a yes', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    const { dialog } = await ask(work)
    const yes = within(dialog).getByRole('button', { name: 'Stop ticket' })
    fireEvent.click(yes, { detail: 2 })
    await act(async () => {})
    expect(work.rpc.callsTo('work.stop')).toEqual([])
    // A key and a screen reader click with no count.
    fireEvent.click(yes, { detail: 0 })
    await waitFor(() => expect(work.rpc.callsTo('work.stop')).toHaveLength(1))
  })

  it('says to wait while an agent command runs, not to unlock', async () => {
    standing(false, 'window')
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    const { dialog } = await ask(work)
    expect(dialog).toHaveTextContent('An agent command is running')
    expect(dialog).toHaveTextContent('Try again when it finishes')
    expect(dialog).not.toHaveTextContent('agentos console --unlock')
    expect(
      within(dialog)
        .getAllByRole('button')
        .map((one) => one.textContent),
    ).toEqual(['Close'])
  })

  it('leaves the keyboard at the lists when the ticket leaves the one shown', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    await open(work, '/github?show=working&ticket=t7')
    await userEvent.click(await screen.findByRole('button', { name: 'Stop ticket #7' }))
    await userEvent.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Stop ticket' }),
    )
    await waitFor(() => expect(row(7)).toBeNull())
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Tickets' })).toHaveFocus())
    expect(screen.getByText(/The opened ticket is not in the lists shown/)).toBeVisible()
  })

  it('does not say it worked when the gateway did not answer', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    work.rpc.handle('work.stop', () => {
      throw new Error('Connection closed')
    })
    const { dialog } = await ask(work)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Stop ticket' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'did not confirm the stop: Connection closed',
    )
  })
})

describe('live', () => {
  beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }))
  afterEach(() => void vi.useRealTimers())

  const settle = (ms = 400) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))
  const counts = (work: FakeWork) => ({
    status: work.reads('work.status'),
    tickets: work.reads('work.tickets'),
    events: work.reads('work.events'),
  })

  it('reads again only what a change names, once per burst', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    await open(work)
    const before = counts(work)

    work.tickets[0]!.stage = 'answered'
    act(() => {
      for (let i = 0; i < 5; i++) work.change('tickets')
    })
    await settle()
    expect(row(7).closest('li')).toHaveAttribute('data-stage', 'answered')
    expect(counts(work)).toEqual({ ...before, tickets: before.tickets + 6 })

    work.events = [event(1)]
    act(() => work.change('events'))
    await settle()
    expect(area('decisions')).toHaveTextContent('Comment 1')
    expect(counts(work)).toMatchObject({ status: before.status, events: before.events + 1 })

    work.status = status({ state: 'failing', lastError: 'unreachable', failures: 1 })
    act(() => work.change('source'))
    await settle()
    expect(source()).toHaveTextContent('GitHub cannot be reached')
    expect(counts(work).status).toBe(before.status + 1)
  })

  it('reads once more when a change lands during a read', async () => {
    const work = new FakeWork()
    await open(work)
    const answers: (() => void)[] = []
    const real = work.rpc.handlers.get('work.events')!
    work.rpc.handle('work.events', async (params: Record<string, unknown>) => {
      const answer = await real(params)
      await new Promise<void>((done) => answers.push(done))
      return answer
    })
    act(() => work.change('events'))
    await settle()
    expect(answers).toHaveLength(1)
    // The answer on its way was made before this comment.
    work.events = [event(1)]
    act(() => work.change('events'))
    await settle()
    expect(answers).toHaveLength(1)
    answers[0]!()
    await settle()
    expect(answers).toHaveLength(2)
    answers[1]!()
    await settle()
    expect(area('decisions')).toHaveTextContent('Comment 1')
  })

  it('reads everything again after a reconnect', async () => {
    const work = new FakeWork()
    await open(work)
    const before = counts(work)
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'interrupted' })]
    act(() => work.rpc.emit('_hello', {}))
    await settle()
    expect(area('needs')).toHaveTextContent('Question 7')
    expect(counts(work)).toEqual({
      status: before.status + 1,
      tickets: before.tickets + 6,
      events: before.events + 1,
    })
  })

  it('reads the state again when the next read of GitHub is due', async () => {
    const work = new FakeWork()
    work.status = status({ nextPollAt: Date.now() + 30_000 })
    await open(work)
    const before = work.reads('work.status')
    await settle(20_000)
    expect(work.reads('work.status')).toBe(before)
    await settle(15_000)
    expect(work.reads('work.status')).toBe(before + 1)
  })

  it('listens to nothing and asks nothing while hidden, and catches up when shown', async () => {
    const work = new FakeWork()
    await open(work)
    expect(work.rpc.listenerCount('work.changed')).toBe(1)
    act(() => setVisibility('hidden'))
    expect(work.rpc.listenerCount('work.changed')).toBe(0)
    const before = counts(work)
    work.events = [event(1)]
    act(() => work.change('source', 'events', 'tickets'))
    await settle(120_000)
    expect(counts(work)).toEqual(before)
    act(() => setVisibility('visible'))
    await settle()
    expect(work.rpc.listenerCount('work.changed')).toBe(1)
    expect(area('decisions')).toHaveTextContent('Comment 1')
    expect(counts(work)).toEqual({
      status: before.status + 1,
      tickets: before.tickets + 6,
      events: before.events + 1,
    })
  })

  it('drops a read it was about to make when it is hidden', async () => {
    const work = new FakeWork()
    await open(work)
    const before = counts(work)
    act(() => work.change('source', 'events', 'tickets'))
    act(() => setVisibility('hidden'))
    await settle()
    expect(counts(work)).toEqual(before)
  })

  it('lets go of everything when the page is left', async () => {
    const work = new FakeWork()
    const { router } = await open(work)
    act(() => work.change('source', 'events', 'tickets'))
    await act(async () => void (await router.navigate('/usage')))
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'GitHub' })).toBeNull())
    const before = counts(work)
    expect(work.rpc.listenerCount('work.changed')).toBe(0)
    act(() => work.change('source', 'events', 'tickets'))
    await settle(120_000)
    expect(counts(work)).toEqual(before)
  })

  it('lists a ticket once while it moves between two lists', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    await open(work)
    const real = work.rpc.handlers.get('work.tickets')!
    // The list it enters answers, the one it leaves does not yet.
    let answer: () => void = () => {}
    work.rpc.handle('work.tickets', async (params: Record<string, unknown>) => {
      if (params.stage === 'running') await new Promise<void>((done) => (answer = done))
      return real(params)
    })
    move(work.tickets[0]!, 'replying')
    act(() => work.change('tickets'))
    await settle()
    expect(listed()).toEqual(['t7'])
    expect(row(7).closest('li')).toHaveAttribute('data-stage', 'replying')
    answer()
    await settle()
    expect(listed()).toEqual(['t7'])
  })

  /** Hold back the answers for *stage* until the returned function is called. */
  function holdBack(work: FakeWork, stage: string): () => void {
    const real = work.rpc.handlers.get('work.tickets')!
    let release = () => {}
    const gate = new Promise<void>((done) => (release = done))
    work.rpc.handle('work.tickets', async (params: Record<string, unknown>) => {
      if (params.stage === stage) await gate
      return real(params)
    })
    return release
  }

  it('says that there are no tickets only once those that need you were read', async () => {
    const work = new FakeWork()
    const release = holdBack(work, 'needs_you')
    renderShell('/github', work.rpc)
    await screen.findByText('No comment has been decided yet.')
    await settle()
    expect(within(area('tickets')).getByRole('status', { name: 'Loading tickets…' })).toBeVisible()
    expect(screen.queryByText('No tickets yet')).toBeNull()
    release()
    await settle()
    expect(screen.getByText('No tickets yet')).toBeVisible()
  })

  it('shows the other tickets while those that need you are read', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7)]
    holdBack(work, 'needs_you')
    renderShell('/github', work.rpc)
    await settle()
    expect(listed()).toEqual(['t7'])
  })

  it('waits for the list a ticket enters before it gives its place up', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' }), ticket(8)]
    await open(work)
    act(() => row(7).focus())
    const release = holdBack(work, 'needs_you')
    move(work.tickets[0]!, 'needs_you', { stageReason: 'run_failed' })
    act(() => work.change('tickets'))
    await settle()
    // Gone from one list, not yet in the other.
    expect(row(7)).toBeNull()
    expect(screen.getByRole('heading', { name: 'Tickets' })).not.toHaveFocus()
    release()
    await settle()
    expect(row(7)).toHaveFocus()
  })

  it('leaves the keyboard at the lists when news take its ticket out of them', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' })]
    await open(work, '/github?show=working')
    act(() => row(7).focus())
    move(work.tickets[0]!, 'answered')
    act(() => work.change('tickets'))
    await settle()
    expect(row(7)).toBeNull()
    expect(screen.getByRole('heading', { name: 'Tickets' })).toHaveFocus()
  })

  it('does not take the keyboard back from outside the page', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7)]
    await open(work)
    const outside = document.createElement('button')
    document.body.append(outside)
    act(() => row(7).focus())
    act(() => outside.focus())
    await settle(10)
    act(() => outside.blur())
    act(() => work.change('tickets'))
    await settle(6_000)
    expect(document.body).toHaveFocus()
    outside.remove()
  })

  it('does not call the opened ticket missing before every list answered', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })]
    const release = holdBack(work, 'needs_you')
    renderShell('/github?ticket=t7', work.rpc)
    await settle()
    expect(area('tickets')).toBeVisible()
    expect(screen.queryByText(/is not in the lists shown/)).toBeNull()
    release()
    await settle()
    expect(area('needs')).toContainElement(row(7))
    expect(screen.queryByText(/is not in the lists shown/)).toBeNull()
  })

  it.each([
    ['is in another list', '/github', () => row(7)],
    [
      'left the lists shown',
      '/github?show=working',
      () => screen.getByRole('heading', { name: 'Tickets' }),
    ],
  ])('gives the keyboard back after the palette when the ticket %s', async (_, path, place) => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' }), ticket(8)]
    await open(work, path)
    act(() => row(7).focus())
    fireEvent.keyDown(row(7), { key: 'k', metaKey: true })
    const palette = await screen.findByRole('dialog', { name: 'Command palette' })
    await waitFor(() => expect(palette).toContainElement(document.activeElement as HTMLElement))
    move(work.tickets[0]!, 'answered')
    act(() => work.change('tickets'))
    await settle()
    expect(palette).toContainElement(document.activeElement as HTMLElement)
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    // Sooner than the next tick of the page's clock.
    await settle(50)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(place()).toHaveFocus()
  })

  it('leaves the keyboard alone after a click on nothing', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' }), ticket(8)]
    await open(work)
    act(() => row(7).focus())
    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTime })
      .click(screen.getByRole('heading', { name: 'GitHub', level: 1 }))
    await settle()
    // The shell's <main> takes the click, not the page in it.
    expect(screen.getByRole('main')).toHaveFocus()
    move(work.tickets[0]!, 'needs_you', { stageReason: 'run_failed' })
    act(() => work.change('tickets'))
    await settle()
    expect(area('needs')).toContainElement(row(7))
    expect(screen.getByRole('main')).toHaveFocus()
  })

  it('keeps the keyboard on a ticket that moves to another list', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'running' }), ticket(8)]
    await open(work)
    act(() => row(7).focus())
    Object.assign(work.tickets[0]!, { stage: 'needs_you', stageReason: 'run_failed' })
    act(() => work.change('tickets'))
    await settle()
    expect(area('needs')).toContainElement(row(7))
    expect(row(7)).toHaveFocus()
  })
})

describe('older rows', () => {
  const answered = (from: number, to: number) =>
    Array.from({ length: from - to + 1 }, (_, i) => `t${from - i}`)

  it('are joined on, and stay put while new ones arrive', async () => {
    const work = new FakeWork()
    work.tickets = Array.from({ length: 50 }, (_, i) => ticket(i + 1))
    await open(work)
    await waitFor(() => expect(listed()).toEqual(answered(50, 31)))
    expect(screen.getByText('more than 20')).toBeInTheDocument()
    work.tickets.push(ticket(51))
    await userEvent.click(screen.getByRole('button', { name: 'Show older: Answered' }))
    await waitFor(() => expect(listed()).toEqual(answered(51, 11)))
    for (let number = 52; number < 56; number++) {
      work.tickets.push(ticket(number))
      act(() => work.change('tickets'))
      await waitFor(() => expect(listed()).toEqual(answered(number, 11)))
    }
    await userEvent.click(screen.getByRole('button', { name: 'Show older: Answered' }))
    await waitFor(() => expect(listed()).toEqual(answered(55, 1)))
    expect(screen.queryByRole('button', { name: 'Show older: Answered' })).toBeNull()
  })

  it('of the decisions do the same', async () => {
    const work = new FakeWork()
    work.events = Array.from({ length: 30 }, (_, i) => event(i + 1))
    await open(work)
    const shown = () =>
      [...area('decisions').querySelectorAll('.gh-excerpt')].map((el) => el.textContent)
    const range = (from: number, to: number) =>
      Array.from({ length: from - to + 1 }, (_, i) => `Comment ${from - i}`)
    await waitFor(() => expect(shown()).toEqual(range(30, 19)))
    work.events.push(event(31))
    // A comment that waited can be refused later: a row on screen changes too.
    Object.assign(work.events[29]!, { decision: 'refused', reason: 'sender_not_allowed' })
    act(() => work.change('events'))
    await waitFor(() => expect(shown()).toEqual(range(31, 19)))
    expect(area('decisions').querySelectorAll('[data-decision="refused"]')).toHaveLength(1)
    await userEvent.click(screen.getByRole('button', { name: 'Show older: Decisions' }))
    await waitFor(() => expect(shown()).toEqual(range(31, 7)))
  })
})

describe('text and links nobody here wrote', () => {
  it('stay text, and lead nowhere but GitHub', async () => {
    const html = '<img src=x onerror="window.pwned=1"><script>window.pwned=1</script>'
    const bad = 'javascript:window.pwned=1'
    const hostile: Partial<WorkTicket> = {
      title: `${html} ‮drowssap[click](https://evil.example)`,
      url: bad,
      replyUrl: 'https://github.com.evil.example/acme',
      openedBy: `<b>${html}`,
      stage: 'needs_you',
      stageReason: html,
    }
    const comment: Partial<WorkEvent> = {
      actorLogin: html,
      excerpt: `${html}\n\n\n[link](javascript:1) ${'x'.repeat(200)}`,
      url: 'https://evil.example/',
      reason: html,
      repoThread: `${html}#1`,
      decision: html as WorkEvent['decision'],
    }
    const work = new FakeWork()
    work.status = status({
      state: 'failing',
      lastError: html,
      accountLogin: html,
      repo: 'acme/site',
    })
    work.tickets = [ticket(7, hostile)]
    work.events = [event(1, comment)]
    await open(work, '/github?ticket=t7')
    await screen.findByRole('region', { name: 'Details of #7' })
    await waitFor(() => expect(document.querySelectorAll('.gh-excerpt')).toHaveLength(2))
    const page = document.querySelector('main')!
    expect(page.querySelectorAll('img, script, iframe, b')).toHaveLength(0)
    expect((window as unknown as { pwned?: number }).pwned).toBeUndefined()
    expect(row(7)).toHaveTextContent('<img src=x')
    expect(row(7).textContent).not.toContain('‮')
    const outside = [...page.querySelectorAll('a')]
      .map((a) => a.getAttribute('href')!)
      .filter((href) => !href.startsWith('/'))
    expect(outside).toEqual(['https://github.com/acme/site'])
  })
})

describe('the page as a whole', () => {
  it('says there are no others when every ticket needs you', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })]
    await open(work)
    expect(await within(area('tickets')).findByText('No other tickets.')).toBeVisible()
    expect(screen.queryByRole('radio')).toBeNull()
  })

  it('says what will show up here while there is nothing', async () => {
    await open(new FakeWork())
    expect(screen.getByText('No tickets yet')).toBeVisible()
    expect(area('tickets')).toHaveTextContent('mentions @helper-bot')
    expect(screen.getByText('No comment has been decided yet.')).toBeVisible()
    expect(screen.queryByRole('radio')).toBeNull()
  })

  it('shows that it is loading, and nothing it does not know yet', async () => {
    const work = new FakeWork()
    for (const method of ['work.status', 'work.tickets', 'work.events']) {
      work.rpc.handle(method, () => new Promise(() => {}))
    }
    renderShell('/github', work.rpc)
    await screen.findByRole('heading', { name: 'GitHub', level: 1 })
    expect(document.querySelector('main [data-slot="skeleton"]')).toBeTruthy()
    expect(screen.queryByText(/Nothing needs you|No tickets yet/)).toBeNull()
  })

  it('keeps the rest when one read fails, and tries that one again', async () => {
    const work = new FakeWork()
    work.tickets = [ticket(7)]
    const events = work.rpc.handlers.get('work.events')!
    work.rpc.handle('work.events', () => {
      throw coded('INTERNAL', 'the database is locked')
    })
    await open(work)
    const failed = await within(area('decisions')).findByRole('alert')
    expect(failed).toHaveTextContent('the database is locked')
    expect(listed()).toEqual(['t7'])
    work.rpc.handle('work.events', events)
    await userEvent.click(within(failed).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('No comment has been decided yet.')).toBeVisible()
  })

  it.each([
    ['work.operator_required', 'This connection is an agent’s'],
    ['UNAVAILABLE', 'GitHub work did not start in this gateway'],
  ])('says why nothing can be read: %s', async (code, words) => {
    const work = new FakeWork()
    work.rpc.handle('work.status', () => {
      throw coded(code, 'raw')
    })
    renderShell('/github', work.rpc)
    expect(await screen.findByRole('alert')).toHaveTextContent(words)
    expect(area('tickets')).toBeNull()
  })

  it('says so on a gateway without it', async () => {
    const work = new FakeWork()
    work.rpc.methods = ['sessions.list']
    renderShell('/github', work.rpc)
    expect(await screen.findByText('Not available on this gateway')).toBeVisible()
  })
})
