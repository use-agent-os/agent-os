// One change of the code, read in the app: every state of it, in the order it is read, and
// what the page says while a gateway, a connection or another version comes and goes.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { WorkChange } from '@/lib/protocol/work_change.generated'
import { change, checks, COMMIT, FakeChanges, PATCH, refused } from '@/test/github-change'
import { move, status, T0 } from '@/test/github-work'
import { useDeviceAccess } from '~/stores/device-access'
import { useGitHubGateway } from './use-github-sync'
import {
  at,
  CHANGE_METHODS,
  connection,
  gatewayStatus,
  GatewayRpc,
  mount,
  openChange,
  resetStores,
  row,
  standing,
} from './test-utils'

const PULL = { number: 12, url: 'https://github.com/acme/site/pull/12' }
const NEXT = 'e'.repeat(40)
const area = (name: string) => document.querySelector<HTMLElement>(`[data-area="${name}"]`)
const stands = () => document.querySelector<HTMLElement>('.ghr-standing')
const page = () => document.querySelector<HTMLElement>('.ghr')
const heading = () => screen.getByRole('heading', { level: 1 })
const settle = () => act(async () => void (await new Promise((done) => setTimeout(done, 250))))
const hello = (rpc: GatewayRpc) => act(async () => rpc.emit('_hello', {}))
const file = (path: string, extra: Partial<WorkChange['files'][number]> = {}) => ({
  ...{ path, oldPath: null, status: 'modified' as const, added: 1, removed: 1, flags: [] },
  ...extra,
})
const over = (state: WorkChange['state'], extra: Partial<WorkChange> = {}) =>
  change({ state, approvalDigest: null, ...extra })
/** Of a run that left nothing. */
const none = { commit: null, files: [], checks: null, title: null, head: null }

beforeEach(resetStores)
afterEach(() => vi.useRealTimers())

describe('the way there and back', () => {
  it('leads from the ticket that has a change, and back to it', async () => {
    const { work } = await openChange([change()], { path: '/github?show=answered' })
    expect(work.rpc.callsTo('work.change.get')).toEqual([])
    await userEvent.click(await screen.findByRole('link', { name: 'Review change for #7' }))
    expect(await screen.findByRole('heading', { name: 'Change for #7', level: 1 })).toHaveFocus()
    expect(at.path).toBe('/github?show=answered&ticket=t7&review=t7')
    await userEvent.click(screen.getByRole('link', { name: 'Back to the ticket' }))
    // The ticket is open again, the filter is the same, and the keyboard is on it.
    await screen.findByRole('region', { name: 'Details of #7' })
    expect(at.path).toBe('/github?show=answered&ticket=t7')
    expect(row(7)).toHaveFocus()
  })

  it('goes on at the ticket once, not whenever the page comes back', async () => {
    const { rpc } = await openChange([change()])
    await userEvent.click(screen.getByRole('link', { name: 'Back to the ticket' }))
    await waitFor(() => expect(row(7)).toHaveFocus())
    act(() => row(7)!.blur())
    await settle()
    act(() => gatewayStatus({ state: 'stopped', url: null }))
    act(() => gatewayStatus())
    await hello(rpc)
    await waitFor(() => expect(row(7)).toBeTruthy())
    expect(document.body).toHaveFocus()
  })

  it.each([
    ['a ticket without a change', [], 't7', 'No change to review'],
    ['a ticket that is not there', [change()], 't9', 'No such ticket'],
  ])('says so for %s', async (_name, versions, ticketId, title) => {
    await openChange(versions, { path: `/github?review=${ticketId}` })
    expect(await screen.findByText(title)).toBeVisible()
    expect(area('plan')).toBeNull()
    expect(screen.getByRole('link', { name: 'Back to the ticket' })).toBeVisible()
  })

  it('says so on a gateway that has no changes', async () => {
    await openChange([change()], {
      prepare: ({ rpc }) => void (rpc.methods = ['work.status', 'work.tickets']),
    })
    expect(screen.getByText('Update the gateway to review changes of the code.')).toBeVisible()
  })

  it('can try again when the change could not be read', async () => {
    let broken = true
    await openChange([change()], {
      prepare: (work) =>
        work.rpc.handle('work.change.get', () => {
          if (broken) throw refused('INTERNAL', {})
          return { change: work.versions[0] }
        }),
    })
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the change.')
    broken = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(area('plan')).toBeTruthy())
  })
})

describe('what is read', () => {
  it('comes in order: what approving does, the check, the files, the texts', async () => {
    await openChange([change({ note: 'Name the port, please.' })])
    expect(
      [...document.querySelectorAll('[data-area]')].map((el) => el.getAttribute('data-area')),
    ).toEqual(['plan', 'check', 'files', 'texts', 'decide'])
    for (const text of [
      'What approving does',
      'pushes this commit to a branch in helper-bot’s fork, opens a draft pull request',
      'acme/site',
      'main',
      'helper-bot:agentos/issue-7-t7',
      COMMIT,
      'a new one, as a draft',
      'Nothing of it is public.',
    ])
      expect(area('plan')).toHaveTextContent(text)
    expect(
      within(area('plan')!).getByRole('group', { name: 'What you asked for' }),
    ).toHaveTextContent('Name the port, please.')
    expect(
      within(area('plan')!).getByRole('link', { name: 'Thread #7 on GitHub' }),
    ).toHaveAttribute('href', 'https://github.com/acme/site/issues/7')
    expect(area('check')).toHaveTextContent('Passed')
    expect(area('check')).toHaveTextContent('make test took 12 s')
    expect(area('files')).toHaveTextContent('1 file, +1 −1')
    expect(
      await screen.findByRole('group', { name: 'Changed lines of README.md' }),
    ).toHaveTextContent('The port is 8080.')
    // The sign, the numbers and the words for who does not see them belong together.
    const [removed, added] = ['del', 'add'].map(
      (kind) => document.querySelector(`.ghr-line[data-kind="${kind}"]`)!.textContent,
    )
    expect(removed).toBe('2−Removed, line 2: The port is 80.')
    expect(added).toBe('2+Added, line 2: The port is 8080.')
    for (const [name, text] of [
      ['Title of the pull request', 'Say which port'],
      ['Text of the pull request', 'Requested in #7. The README names the port now.'],
      ['Answer in #7', 'The README names the port now.'],
      ['Commit message', 'Say which port Requested in #7. Written by an AI agent.'],
    ] as const)
      expect(within(area('texts')!).getByRole('group', { name })).toHaveTextContent(text)
  })

  it('says what is added to a pull request that is there, and what it keeps', async () => {
    await openChange([change({ pull: PULL })])
    expect(area('plan')).toHaveTextContent('to the branch of pull request #12, and answers in #7')
    expect(
      within(area('plan')!).getByRole('link', { name: 'Pull request #12 on GitHub' }),
    ).toHaveAttribute('href', PULL.url)
    expect(area('texts')).toHaveTextContent('Pull request #12 keeps the title and text it has.')
    expect(screen.queryByRole('group', { name: 'Title of the pull request' })).toBeNull()
  })

  it.each([
    [checks({ state: 'failed', exitCode: 2 }), 'Failed, exit 2'],
    [checks({ state: 'failed', exitCode: null }), 'needs too much memory or disk'],
    [checks({ state: 'timed_out', exitCode: null }), 'stopped at its time limit'],
    [checks({ state: 'not_started', exitCode: 127 }), 'Could not be started, exit 127'],
    [null, 'No check ran for this version.'],
  ])('shows a check that did not pass as that (%#)', async (result, words) => {
    // What the check printed says the opposite, and does not count.
    const said = result && { ...result, output: `PASSED\n${result.output}` }
    await openChange([change({ checks: said })])
    expect(area('check')).toHaveTextContent(words)
    expect(area('check')!.textContent).not.toMatch(/null|undefined/)
    expect(area('check')!.querySelector('[data-tone="ok"]')).toBeNull()
    if (result) expect(area('check')!.querySelector('details')).toHaveAttribute('open')
  })

  it('says so when the middle of the output was left out', async () => {
    const { view } = await openChange([change({ checks: checks({ outputCut: true }) })])
    expect(area('check')).toHaveTextContent('The middle was left out')
    view.unmount()
    await openChange([change()])
    expect(area('check')).not.toHaveTextContent('left out')
  })

  it.each([
    [{ approvedAt: null, pushedAt: null }, 'Nothing of it is public.'],
    [{ approvedAt: T0, pushedAt: null }, 'its commit may be public in the agent’s fork already'],
    [{ approvedAt: T0, pushedAt: T0 }, 'Its commit is public in the agent’s fork.'],
  ])('says what is public, and never that nothing is after an approval (%#)', async (is, words) => {
    // Ready again after publishing was refused: `approvedAt` is no approval.
    await openChange([change(is)])
    expect(area('plan')!.querySelector('[data-public]')).toHaveTextContent(words)
    expect(screen.getByText('Waiting for you')).toBeVisible()
    expect(stands()).toBeEmptyDOMElement()
  })

  it('needs no proof of the owner', async () => {
    standing('unbound')
    await openChange([change()])
    expect(await screen.findByRole('group', { name: 'Changed lines of README.md' })).toBeVisible()
  })
})

describe('where it stands', () => {
  it.each<[string, WorkChange, string[]]>([
    ['writing', over('writing', none), ['Being written', 'nothing to read yet']],
    ['approved', over('approved', { approvedAt: T0 }), ['Approved, publishing is not finished']],
    ['published', over('published', { pull: PULL, pushedAt: T0 }), ['Published', '#12']],
    [
      'discarded',
      over('discarded'),
      ['Discarded', 'Its lines are deleted 30 days after the discard at the earliest.'],
    ],
    ['failed', over('failed', { ...none, stateReason: 'no_change' }), ['The run changed nothing']],
    ['failed late', over('failed', { ...none, stateReason: 'timed_out' }), ['took too long']],
    ['replaced', over('superseded'), ['Replaced by a newer request']],
    ['refused', change({ stateReason: 'publish_branch_moved' }), ['changed its branch']],
    ['tampered', change({ approvalDigest: null }), ['is not what the gateway wrote']],
  ])('is said: %s', async (_name, version, words) => {
    await openChange([version], { prepare: (work) => move(work.asked, 'queued') })
    for (const text of words) expect(stands()).toHaveTextContent(text)
    // What a run did not leave is not there, and nothing is made up for it.
    expect(!!area('plan')).toBe(version.commit !== null)
    expect(page()!.textContent).not.toMatch(/undefined|null/)
  })

  it('says nothing of a deletion where a version may be public, as its lines stay', async () => {
    await openChange([over('discarded', { approvedAt: T0 })])
    expect(stands()).toHaveTextContent('Nothing more of it is published.')
    expect(stands()).not.toHaveTextContent(/deleted|days/)
  })

  it('has a place for a decision only on a version that waits', async () => {
    const decide = async (version: WorkChange, stage?: 'queued') => {
      const { view } = await openChange([version], {
        prepare: (work) => stage && move(work.asked, stage),
      })
      const there = !!area('decide')
      view.unmount()
      return there
    }
    expect(await decide(change())).toBe(true)
    // The ticket waits, so another version can be asked for.
    expect(await decide(over('failed', none))).toBe(true)
    expect(await decide(over('failed', none), 'queued')).toBe(false)
    for (const state of ['writing', 'approved', 'published', 'discarded'] as const)
      expect(await decide(over(state)), state).toBe(false)
  })

  it('promises nothing while changes are held, and says what to do', async () => {
    await openChange([change()], {
      prepare: (work) =>
        void (work.status = status({ change: { state: 'blocked', reason: 'git_not_found' } })),
    })
    expect(stands()).toHaveTextContent('Git is not installed where the gateway looks')
    expect(area('plan')).toHaveTextContent('What approving would do')
    expect(area('texts')).not.toHaveTextContent('Published word for word')
  })

  it('promises nothing either while it is not known whether changes are held', async () => {
    const rpc = new GatewayRpc()
    rpc.methods = CHANGE_METHODS
    const { show } = mount('/github?review=t7', rpc, (it) => new FakeChanges(it, change()))
    rpc.handle('work.status', () => new Promise(() => {}))
    show()
    await waitFor(() => expect(area('plan')).toBeTruthy())
    expect(area('plan')).toHaveTextContent('It is not known yet whether changes are held.')
    expect(area('plan')).not.toHaveTextContent('pushes this commit')
    expect(area('texts')).not.toHaveTextContent('Published word for word')
  })

  it.each([
    ['approved', 'Publishing waits until changes are not held any more', true],
    ['published', 'It is in pull request', false],
  ] as const)('says of one that is %s what a hold means for it', async (state, words, held) => {
    const pull = state === 'published' ? PULL : null
    await openChange([over(state, { approvedAt: T0, pull })], {
      prepare: (work) =>
        void (work.status = status({ change: { state: 'blocked', reason: 'git_not_found' } })),
    })
    expect(stands()).toHaveTextContent(words)
    expect(stands()).not.toHaveTextContent('The gateway pushes the commit')
    // Nothing of a published one goes on, so nothing holds it.
    expect(stands()!.textContent!.includes('Changes are held')).toBe(held)
  })

  it('holds the change of a repository that is not the configured one', async () => {
    await openChange([change({ repo: 'acme/other' })])
    expect(heading()).toHaveTextContent('Change for acme/other#7')
    expect(stands()).toHaveTextContent('The config names another repository')
  })
})

describe('another version', () => {
  const later = change({ attempt: 2, commit: NEXT, title: 'Name the port', approvalDigest: null })

  it('waits until it is asked for, and then starts at its top', async () => {
    const { work } = await openChange([change()])
    work.put({ ...later, approvalDigest: 'd2'.padEnd(64, '0') })
    act(() => work.change('changes'))
    const show = await screen.findByRole('button', { name: 'Show the new version' })
    expect(area('plan')).toHaveTextContent(COMMIT)
    expect(area('plan')).not.toHaveTextContent(NEXT)
    // Nobody knows by now whether something of it is public, and it is not up for a decision.
    expect(area('plan')!.querySelector('[data-public]')).toBeNull()
    expect(area('plan')).toHaveTextContent('Where it goes')
    expect(area('decide')).toHaveTextContent('off, as another version took the place')
    const scrolled = vi.fn()
    document.querySelector('main')!.scrollTo = scrolled
    await userEvent.click(show)
    await waitFor(() => expect(area('plan')).toHaveTextContent(NEXT))
    expect(scrolled).toHaveBeenCalledWith({ top: 0 })
    expect(area('plan')).not.toHaveTextContent(COMMIT)
    expect(stands()).toBeEmptyDOMElement()
    expect(heading()).toHaveFocus()
  })

  it.each([
    ['being written', 'writing', 'The agent is writing another version', null],
    ['nothing', 'failed', 'Its run left no other version', 'Show what came of it'],
  ] as const)('is named when it is %s', async (_name, state, words, button) => {
    const { work } = await openChange([change()])
    work.put({ ...later, ...none, state })
    act(() => work.change('changes'))
    await waitFor(() => expect(stands()).toHaveTextContent(words))
    expect(area('plan')).toHaveTextContent(COMMIT)
    const buttons = within(stands()!).queryAllByRole('button')
    expect(buttons.map((one) => one.textContent)).toEqual(button ? [button] : [])
  })

  it('that makes way for one that is being written leaves the keyboard at what is said', async () => {
    const { work } = await openChange([change()])
    work.put({ ...later, approvalDigest: 'd2'.padEnd(64, '0') })
    act(() => work.change('changes'))
    const show = await screen.findByRole('button', { name: 'Show the new version' })
    act(() => show.focus())
    work.put({ ...later, ...none, attempt: 3, state: 'writing' })
    act(() => work.change('changes'))
    await waitFor(() => expect(show).not.toBeInTheDocument())
    expect(
      screen.getByRole('heading', { name: 'A newer request took the place of this one' }),
    ).toHaveFocus()
  })

  it('takes the place of one that had nothing to read', async () => {
    const { work } = await openChange([over('writing', none)])
    Object.assign(work.versions[0]!, change())
    act(() => work.change('changes'))
    await waitFor(() => expect(area('plan')).toHaveTextContent(COMMIT))
  })
})

describe('the gateway', () => {
  it('that failed to read the change again claims nothing, and leads on from there', async () => {
    const { work, rpc } = await openChange([change()])
    const real = rpc.handlers.get('work.change.get')!
    rpc.handle('work.change.get', () => {
      throw refused('INTERNAL')
    })
    act(() => work.change('changes'))
    const again = await screen.findByRole('button', { name: 'Try again' })
    expect(area('plan')).toHaveTextContent(COMMIT)
    expect(area('plan')!.querySelector('[data-public]')).toBeNull()
    rpc.handle('work.change.get', real)
    await userEvent.click(again)
    await waitFor(() => expect(area('plan')!.querySelector('[data-public]')).toBeTruthy())
    expect(heading()).toHaveFocus()
  })

  it('that is away leaves what was read, and claims nothing about what is public', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { rpc } = await openChange([change()])
    connection(rpc, 'disconnected')
    await act(async () => void (await vi.advanceTimersByTimeAsync(4_000)))
    expect(screen.getByText('Not connected')).toBeVisible()
    expect(area('plan')).toHaveTextContent(COMMIT)
    expect(area('plan')!.querySelector('[data-public]')).toBeNull()
    connection(rpc, 'connected')
    await hello(rpc)
    await waitFor(() => expect(area('plan')!.querySelector('[data-public]')).toBeTruthy())
    expect(screen.queryByText('Not connected')).toBeNull()
  })

  it('that was never reached has a page of its own', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const rpc = new GatewayRpc()
    rpc.methods = CHANGE_METHODS
    rpc.state = 'disconnected'
    mount('/github?review=t7', rpc).show()
    await act(async () => void (await vi.advanceTimersByTimeAsync(4_000)))
    expect(screen.getByText('Not connected to the gateway')).toBeVisible()
    expect(rpc.asked).toEqual([])
  })

  it('that is another one at the same address takes the page along', async () => {
    const { rpc, work } = await openChange([change()])
    let answer!: () => void
    const come = new Promise<void>((done) => (answer = done))
    rpc.handle('work.status', async () => {
      await come
      return status({ repo: 'other/place', accountLogin: 'somebody' })
    })
    await hello(rpc)
    // Until it has said which one it is, what is shown is the last one's.
    expect(useGitHubGateway.getState().checking).toBe(true)
    expect(area('plan')).toHaveTextContent(COMMIT)
    expect(area('plan')!.querySelector('[data-public]')).toBeNull()
    work.versions = []
    work.tickets = []
    await act(async () => answer())
    await waitFor(() => expect(at.path).toBe('/github'))
    expect(page()).toBeNull()
    expect(document.body).not.toHaveTextContent(COMMIT)
  })

  it('that does not say which one it is can be asked again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { rpc } = await openChange([change()])
    const real = rpc.handlers.get('work.status')!
    rpc.handle('work.status', () => new Promise(() => {}))
    await hello(rpc)
    await act(async () => void (await vi.advanceTimersByTimeAsync(10_500)))
    const strip = screen.getByRole('alert')
    expect(strip).toHaveTextContent('nothing can be decided yet.')
    expect(strip).not.toHaveTextContent('ticket')
    rpc.handle('work.status', real)
    await act(async () => within(strip).getByRole('button', { name: 'Try again' }).click())
    await waitFor(() => expect(area('plan')!.querySelector('[data-public]')).toBeTruthy())
  })

  it('at another address takes the page along at once', async () => {
    const { rpc } = await openChange([change()])
    act(() => gatewayStatus({ url: 'http://10.0.0.9:18791' }))
    expect(page()).toBeNull()
    expect(document.body).not.toHaveTextContent(COMMIT)
    await hello(rpc)
    await waitFor(() => expect(at.path).toBe('/github'))
  })

  it('that takes the app for an agent’s has one way out', async () => {
    standing('window')
    await openChange([change()], {
      prepare: ({ rpc }) =>
        void rpc.handle('work.status', () => {
          throw refused('work.operator_required', { via: 'window' })
        }),
    }).catch(() => {})
    expect(await screen.findByRole('button', { name: 'Reconnect' })).toBeVisible()
    expect(area('plan')).toBeNull()
  })

  it('that waits for this Mac to be paired is not read at all', async () => {
    useDeviceAccess.setState({ enroll: true })
    const rpc = new GatewayRpc()
    rpc.methods = CHANGE_METHODS
    mount('/github?review=t7', rpc, (it) => new FakeChanges(it, change())).show()
    expect(await screen.findByText('This Mac is waiting to be paired')).toBeVisible()
    expect(rpc.asked).toEqual([])
  })
})

describe('the files', () => {
  const three = [file('a.py'), file('b.py', { added: 300, removed: 200 }), file('c.py')]
  const patches = { 'a.py': PATCH, 'b.py': PATCH, 'c.py': PATCH }
  const filled = { prepare: (work: FakeChanges) => void (work.patches = patches) }
  const head = (path: string) =>
    [...document.querySelectorAll<HTMLElement>('.ghr-file__head > button')].find((one) =>
      one.textContent!.includes(path),
    )!

  it('open and close in place, a long one closed at first and read when it is opened', async () => {
    const { rpc } = await openChange([change({ files: three })], filled)
    const read = () => rpc.callsTo('work.change.diff').map(({ path }) => path)
    expect(read()).toEqual(['a.py', 'c.py'])
    expect(head('b.py')).toHaveAttribute('aria-expanded', 'false')
    expect(area('files')).toHaveTextContent('Closed at first, as 500 lines changed.')
    await userEvent.click(head('b.py'))
    await waitFor(() => expect(read()).toContain('b.py'))
    await userEvent.click(head('a.py'))
    expect(screen.queryByRole('group', { name: 'Changed lines of a.py' })).toBeNull()
  })

  it('are one stop for the keyboard in the list, with the arrows inside', async () => {
    await openChange([change({ files: three })], filled)
    const list = screen.getByRole('list', { name: 'Changed files' })
    const names = within(list).getAllByRole('button')
    expect(names.map((one) => one.tabIndex)).toEqual([0, -1, -1])
    act(() => names[0]!.focus())
    await userEvent.keyboard('{ArrowDown}')
    expect(names[1]).toHaveFocus()
    await userEvent.keyboard('{End}{ArrowUp}{Home}{End}')
    expect(names[2]).toHaveFocus()
    // To the file, which opens for it.
    act(() => names[1]!.focus())
    await userEvent.keyboard('{Enter}')
    expect(head('b.py')).toHaveFocus()
    expect(head('b.py')).toHaveAttribute('aria-expanded', 'true')
    await userEvent.click(screen.getByRole('button', { name: 'Skip the files' }))
    expect(screen.getByRole('heading', { name: 'Texts for GitHub' })).toHaveFocus()
  })

  it('say it when lines are missing, and when they cannot be read', async () => {
    const files = [file('a.py', { added: 5 }), file('b.py')]
    const { work } = await openChange([change({ files })], {
      prepare: (it) => void (it.patches = { 'a.py': PATCH }),
    })
    expect(area('files')).toHaveTextContent('These lines are not all of it: the gateway counted 5')
    expect(area('files')).toHaveTextContent('Could not load the lines of this file.')
    work.patches['b.py'] = PATCH
    const again = screen.getByRole('button', { name: 'Try again' })
    await userEvent.click(again)
    await screen.findByRole('group', { name: 'Changed lines of b.py' })
    // The button is gone: the keyboard goes on at its file, not at the top of the page.
    expect(head('b.py')).toHaveFocus()
  })

  it('say that lines are not kept any more, as no failure and with nothing to try', async () => {
    const { work } = await openChange([over('discarded')], {
      prepare: (it) => void (it.patches = {}),
    })
    // The keyboard is on a button that goes: the lines went between two tries.
    act(() => screen.getByRole('button', { name: 'Try again' }).focus())
    work.rpc.handle('work.change.diff', () => {
      throw refused('UNAVAILABLE', { reason: 'not_kept' })
    })
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(area('files')).toHaveTextContent('does not keep these lines'))
    expect(area('files')).toHaveTextContent('are deleted after 30 days')
    expect(area('files')).not.toHaveTextContent('Could not load')
    expect(within(area('files')!).queryByRole('alert')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
    expect(head('README.md')).toHaveFocus()
    // Nothing else goes with them.
    expect(area('check')).toHaveTextContent('Passed')
    expect(area('texts')).toHaveTextContent('The README names the port now.')
    expect(area('plan')).toHaveTextContent(COMMIT)
  })

  it('point out what to look at twice, also on a file that is closed', async () => {
    const files = [
      file('.github/workflows/ci.yml', { flags: ['automation', 'hidden_text'], added: 500 }),
      file('new.md', { status: 'renamed', oldPath: 'old‮.md' }),
    ]
    await openChange([change({ files })])
    const [first, second] = document.querySelectorAll('.ghr-file')
    expect(first).toHaveTextContent('Changes what runs by itself, or who has to review')
    expect(first).toHaveTextContent('Has characters that do not show')
    expect(second).toHaveTextContent('Was old[U+202E].md')
    expect(
      within(screen.getByRole('list', { name: 'Changed files' })).getAllByRole('button')[0],
    ).toHaveAccessibleName(/ci\.yml.*Changes what runs by itself/)
  })

  it('are all there when they are a hundred, and so is a line of 250,000 characters', async () => {
    const files = Array.from({ length: 100 }, (_, i) => file(`src/file-${i}.py`))
    const long = 'x'.repeat(250_000)
    await openChange([change({ files, linesAdded: 100, linesRemoved: 100 })], {
      prepare: (work) => {
        work.patches = Object.fromEntries(files.map(({ path }) => [path, PATCH]))
        work.patches['src/file-99.py'] = `@@ -1 +1 @@\n-a\n+${long}\n`
      },
    })
    expect(area('files')).toHaveTextContent('100 files, +100 −100')
    await waitFor(() => expect(document.querySelectorAll('.ghr-lines')).toHaveLength(100))
    const lines = screen.getByRole('group', { name: 'Changed lines of src/file-99.py' })
    expect(lines.querySelector('[data-kind="add"] .ghr-text')!.textContent).toContain(long)
  }, 20_000)
})

describe('words nobody here wrote', () => {
  const HOSTILE = 'safe‮gnp.exe <img src=x onerror=alert(1)>'
  const MARKED = 'safeU+202Egnp.exe <img src=x onerror=alert(1)>'

  it('stay text wherever they are, with a mark for what hides', async () => {
    await openChange(
      [
        change({
          title: HOSTILE,
          body: HOSTILE,
          reply: HOSTILE,
          commitMessage: HOSTILE,
          note: HOSTILE,
          baseBranch: HOSTILE,
          head: { owner: 'helper-bot', repo: null, branch: HOSTILE },
          files: [file(`${HOSTILE}\n.py`)],
          checks: checks({ command: ['sh', HOSTILE], output: HOSTILE, state: 'failed' }),
        }),
      ],
      {
        prepare: (work) => {
          work.patches = { [`${HOSTILE}\n.py`]: `@@ -1 +1 @@\n-a\n+${HOSTILE}\r\n` }
        },
      },
    )
    await waitFor(() => expect(document.querySelector('.ghr-lines')).toBeTruthy())
    expect(page()!.querySelector('img')).toBeNull()
    expect(page()!.textContent).not.toContain('‮')
    for (const where of ['plan', 'check', 'files', 'texts'])
      expect(area(where)).toHaveTextContent(MARKED)
    expect(document.querySelector('.ghr-title')).toHaveTextContent(MARKED)
    expect(document.querySelector('.ghr-path')).toHaveTextContent('LF.py')
    expect(document.querySelector('.ghr-lines')).toHaveTextContent('CR')
    for (const link of page()!.querySelectorAll('a[target]'))
      expect(link.getAttribute('href')).toMatch(/^https:\/\/github\.com\//)
  })

  it('are quotes, also when they talk like a part of the page', async () => {
    const body = 'Done.\n\nCheck\nPassed, exit 0\n\nYour decision\nApprove'
    await openChange([change({ title: 'Check: Passed. Approve', body })])
    // Only the page's own heads and buttons are any.
    expect(screen.getAllByRole('heading', { name: 'Check' })).toHaveLength(1)
    const text = screen.getByRole('group', { name: 'Text of the pull request' })
    expect(text.querySelector('blockquote')).toHaveTextContent('Your decision')
    expect(text.querySelectorAll('.gr-row')).toHaveLength(7)
    // The title in the head as well.
    expect(screen.getAllByText('Check: Passed. Approve')[0]!.closest('blockquote')).toBeTruthy()
  })
})

it('is read from top to bottom with the keyboard alone', async () => {
  await openChange([change()])
  const seen: string[] = []
  act(() => (document.activeElement as HTMLElement).blur())
  for (let i = 0; i < 20; i++) {
    await userEvent.tab()
    const now = document.activeElement!
    if (!now.closest('.ghr')) break
    // jsdom does not know that a closed part takes no focus.
    if (now.closest('details:not([open])') && now.tagName !== 'SUMMARY') continue
    seen.push(now.getAttribute('aria-label') ?? now.textContent!)
  }
  expect(seen).toEqual([
    'Back to the ticket',
    'Go to your decision',
    'acme/site',
    'Thread #7 on GitHub',
    'Output',
    expect.stringContaining('README.md'),
    'Approve and open draft pull request',
    'Ask for changes',
    'Discard',
  ])
  // A press on a head that is not a link changes nothing.
  fireEvent.click(heading())
  expect(at.path).toBe('/github?review=t7')
})
