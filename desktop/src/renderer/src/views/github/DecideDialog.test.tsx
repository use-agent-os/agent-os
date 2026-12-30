// Deciding on a change in the app: what is sent, when nothing is, and what is said then.
// The dialog of this Mac and Touch ID are main's: here they answer as main does.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DeviceSignRequest, DeviceSignResult } from '@shared/device'
import type { WorkChange } from '@/lib/protocol/work_change.generated'
import { change, checks, COMMIT, FakeChanges, refused } from '@/test/github-change'
import { move, status, T0 } from '@/test/github-work'
import { resetBiometricGateForTests } from '~/lib/biometric-gate'
import { desktopApi } from '~/lib/desktop-api'
import { NO_DEVICE_ACCESS, useDeviceAccess } from '~/stores/device-access'
import { useSettings } from '~/stores/settings'
import {
  at,
  connection,
  gatewayMode,
  gatewayStatus,
  type GatewayRpc,
  openChange,
  resetStores,
  standing,
} from './test-utils'

const APPROVE = 'Approve and open draft pull request'
const DIGEST = 'd1'.padEnd(64, '0')
const TERMS = { ticketId: 't7', attempt: 1, commit: COMMIT, approvalDigest: DIGEST }
const NEXT = change({ attempt: 2, commit: 'e'.repeat(40) })
const DECISIONS = [
  ['approve', APPROVE, 'Approve'],
  ['revise', 'Ask for changes', 'Send'],
  ['discard', 'Discard', 'Discard change'],
] as const
type What = (typeof DECISIONS)[number][0]

const area = (name: string) => document.querySelector<HTMLElement>(`[data-area="${name}"]`)
const stands = () => document.querySelector<HTMLElement>('.ghr-standing')
const buttons = (box: HTMLElement | null) =>
  box
    ? within(box)
        .queryAllByRole('button')
        .map((one) => one.textContent)
    : []
const inside = (name: string | RegExp) =>
  within(screen.getByRole('alertdialog')).getByRole('button', { name })
const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))
const hello = (rpc: GatewayRpc) => act(async () => rpc.emit('_hello', {}))
const sent = (work: FakeChanges, what: What = 'approve') => work.rpc.callsTo(`work.change.${what}`)

/** Open the change and the question for *what*, with words where it needs some. */
async function ask(what: What = 'approve', versions: WorkChange[] = [change()]) {
  const page = await openChange(versions)
  await userEvent.click(
    screen.getByRole('button', { name: DECISIONS.find(([one]) => one === what)![1] }),
  )
  const dialog = await screen.findByRole('alertdialog')
  if (what === 'revise') await userEvent.type(within(dialog).getByRole('textbox'), 'Shorter')
  return { ...page, dialog, confirm: () => inside(/^(Approve( anyway)?|Send|Discard change)$/) }
}

/** The gateway takes *what*, and answers when this is called: with an error, when given. */
function hold(work: FakeChanges, what: What = 'approve') {
  let answer!: (error?: Error) => void
  const come = new Promise<void>((resolve, reject) => {
    answer = (error) => (error ? reject(error) : resolve())
  })
  const real = work.rpc.handlers.get(`work.change.${what}`)!
  work.rpc.handle(`work.change.${what}`, async (params: Record<string, unknown>) => {
    await come
    return real(params)
  })
  return (error?: Error) => act(async () => answer(error))
}

/** Lines of the files with these names stay out of view, which jsdom does not lay out. */
let outOfView: string[] = []
beforeEach(() => {
  resetStores()
  outOfView = []
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(private readonly report: (seen: { isIntersecting: boolean }[]) => void) {}
      observe(lines: Element) {
        const away = outOfView.some((name) => lines.getAttribute('aria-label')!.endsWith(name))
        this.report([{ isIntersecting: !away }])
      }
      disconnect() {}
    },
  )
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('an approval', () => {
  it('names what was shown, and sends exactly that', async () => {
    const { work, dialog, confirm } = await ask()
    expect(dialog).toHaveAccessibleName('Open a draft pull request?')
    // The whole digest: the dialog of a paired Mac shows it as well.
    for (const text of ['acme/site', 'main', 'helper-bot:agentos/issue-7-t7', COMMIT, DIGEST])
      expect(dialog).toHaveTextContent(text)
    for (const text of ['publishing it anyway', 'never in view', 'Changes what runs by itself'])
      expect(dialog).not.toHaveTextContent(text)
    expect(within(dialog).getByText('You cannot undo it.').tagName).toBe('STRONG')
    expect(buttons(dialog)).toEqual(['Cancel', 'Approve'])
    // Return must not approve anything.
    expect(inside('Cancel')).toHaveFocus()
    expect(sent(work)).toEqual([])
    await userEvent.click(confirm())
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(sent(work)).toEqual([TERMS])
    // The buttons went with it: the keyboard is where it says what came of it.
    expect(
      screen.getByRole('heading', { name: 'Approved, publishing is not finished' }),
    ).toHaveFocus()
    expect(area('decide')).toBeNull()
  })

  it.each([
    [checks({ state: 'failed', exitCode: 2 }), 'The checks failed (exit 2).'],
    [checks({ state: 'failed', exitCode: null }), 'too much memory or disk'],
    [checks({ state: 'timed_out', exitCode: null }), 'stopped at their time limit'],
    [checks({ state: 'not_started', exitCode: 127 }), 'could not be started'],
    [null, 'No check ran for this version.'],
  ])('says first that the check did not pass (%#)', async (result, words) => {
    const { dialog, work } = await ask('approve', [change({ checks: result })])
    expect(dialog).toHaveTextContent(words)
    expect(buttons(dialog)).toEqual(['Cancel', 'Approve anyway'])
    await userEvent.click(inside('Approve anyway'))
    expect(sent(work)).toHaveLength(1)
  })

  it('names files that make something run by itself, and counts those not in view', async () => {
    const file = (path: string, flags: string[] = []) => ({
      ...{ path, oldPath: null, status: 'modified' as const, added: 1, removed: 1, flags },
    })
    outOfView = ['b.py', 'c.py']
    const files = [
      ...Array.from({ length: 7 }, (_, i) => file(`.github/${i}‮.yml`, ['automation'])),
      ...['a.py', 'b.py', 'c.py'].map((path) => file(path)),
    ]
    const { rpc } = await openChange([change({ files })], {
      prepare: (work) => {
        for (const { path } of files) work.patches[path] = work.patches['README.md']!
      },
    })
    await waitFor(() => expect(rpc.callsTo('work.change.diff')).toHaveLength(10))
    await act(async () => {})
    await userEvent.click(screen.getByRole('button', { name: APPROVE }))
    const dialog = screen.getByRole('alertdialog')
    expect(within(dialog).getAllByRole('listitem')).toHaveLength(6)
    expect(dialog).toHaveTextContent('.github/4U+202E.yml')
    expect(dialog).not.toHaveTextContent('.github/5')
    expect(dialog).toHaveTextContent('and 2 more')
    expect(dialog).toHaveTextContent('The lines of 2 files were never in view.')
  })

  it('is not possible for what the gateway did not write', async () => {
    await openChange([change({ approvalDigest: null })])
    const approve = screen.getByRole('button', { name: APPROVE })
    expect(approve).toHaveAttribute('aria-disabled', 'true')
    expect(approve).toHaveAccessibleDescription('This version cannot be approved.')
    await userEvent.click(approve)
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  it('updates a pull request that is there', async () => {
    const pull = { number: 12, url: 'https://github.com/acme/site/pull/12' }
    await openChange([change({ pull })])
    await userEvent.click(screen.getByRole('button', { name: 'Approve and update pull request' }))
    expect(screen.getByRole('alertdialog')).toHaveAccessibleName('Update pull request #12?')
  })
})

describe('the other two', () => {
  it('ask in the owner’s own words, kept until they are sent and sent as they are', async () => {
    const { work, dialog } = await ask('revise')
    const field = () => within(screen.getByRole('alertdialog')).getByRole('textbox')
    expect(dialog).toHaveTextContent('may repeat them in what becomes public')
    expect(dialog).toHaveTextContent('Nothing of it is public.')
    await userEvent.type(field(), ' words{Enter}and lines ')
    await userEvent.click(inside('Cancel'))
    expect(screen.getByRole('button', { name: 'Ask for changes' })).toHaveFocus()
    await userEvent.click(screen.getByRole('button', { name: 'Ask for changes' }))
    expect(field()).toHaveValue('Shorter words\nand lines ')
    expect(field()).toHaveFocus()
    await userEvent.click(inside('Send'))
    expect(sent(work, 'revise')).toEqual([
      { ticketId: 't7', attempt: 1, note: 'Shorter words\nand lines ' },
    ])
    await waitFor(() => expect(stands()).toHaveTextContent('Replaced by a newer request'))
  })

  it('keep the words as they are while they are sent', async () => {
    const { work, dialog, confirm } = await ask('revise')
    const answer = hold(work, 'revise')
    await userEvent.click(confirm())
    expect(within(dialog).getByRole('textbox')).toHaveAttribute('readonly')
    await answer()
  })

  it('send no empty words and not too many', async () => {
    const { work, dialog } = await ask('revise')
    const field = within(dialog).getByRole('textbox')
    fireEvent.change(field, { target: { value: ' \n' } })
    await userEvent.click(inside('Send'))
    fireEvent.change(field, { target: { value: '😀'.repeat(4_001) } })
    expect(dialog).toHaveTextContent('At most 4,000 characters. These are 4,001.')
    await userEvent.click(inside('Send'))
    expect(sent(work, 'revise')).toEqual([])
  })

  it('discard, and say that a pushed commit stays', async () => {
    const { work, dialog } = await ask('discard', [change({ approvedAt: T0, pushedAt: T0 })])
    expect(dialog).toHaveTextContent('Its commit is public in the agent’s fork.')
    expect(dialog).not.toHaveTextContent('days')
    expect(inside('Keep it')).toHaveFocus()
    await userEvent.click(inside('Discard change'))
    expect(sent(work, 'discard')).toEqual([{ ticketId: 't7', attempt: 1 }])
    await waitFor(() => expect(stands()).toHaveTextContent('Discarded'))
  })

  it('discard, and say how long the lines of one nobody approved stay', async () => {
    const { dialog } = await ask('discard')
    expect(dialog).toHaveTextContent('Its lines can be read here for at least 30 more days.')
  })

  it('ask to look for the owner’s own words beside an approval of a version with some', async () => {
    const { view } = await openChange([change({ note: 'Name the port.' })])
    expect(area('decide')).toHaveTextContent('Check that the texts and the files do not repeat')
    view.unmount()
    await openChange([change()])
    expect(area('decide')).not.toHaveTextContent('do not repeat')
  })
})

describe('no decision is made', () => {
  it.each(DECISIONS)('by the second half of a double click: %s', async (what) => {
    const { work, confirm } = await ask(what)
    for (const detail of [2, 3]) fireEvent.click(confirm(), { detail })
    await act(async () => {})
    expect(sent(work, what)).toEqual([])
    // A key and a screen reader click with no count.
    fireEvent.click(confirm(), { detail: 0 })
    await waitFor(() => expect(sent(work, what)).toHaveLength(1))
  })

  it('by a key that is held down, which still makes new lines in the words', async () => {
    const { confirm, dialog } = await ask('revise')
    expect(fireEvent.keyDown(confirm(), { key: 'Enter', repeat: true })).toBe(false)
    expect(
      fireEvent.keyDown(within(dialog).getByRole('textbox'), { key: 'Enter', repeat: true }),
    ).toBe(true)
  })

  it('in the head, which only leads to the place for it', async () => {
    const { rpc } = await openChange([change()])
    const head = document.querySelector<HTMLElement>('.ghv-head')!
    expect(buttons(head)).toEqual(['Go to your decision'])
    await userEvent.click(within(head).getByRole('button'))
    expect(screen.getByRole('heading', { name: 'Your decision' })).toHaveFocus()
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(rpc.asked.filter((name) => /approve|revise|discard/.test(name))).toEqual([])
  })

  it.each(DECISIONS)('on another version than the one it was asked for: %s', async (what) => {
    const { work, dialog } = await ask(what)
    work.put(NEXT)
    act(() => work.change('changes'))
    await waitFor(() => expect(dialog).toHaveTextContent('not up for a decision any more'))
    expect(buttons(dialog)).toEqual(['Close'])
    // Seen behind the dialog, the new one is not what the question was about.
    await userEvent.keyboard('{Escape}')
    expect(screen.getByRole('button', { name: 'Show the new version' })).toHaveFocus()
    expect(sent(work, what)).toEqual([])
    expect(buttons(area('decide'))).toEqual([])
  })

  it('on one that was decided on somewhere else', async () => {
    const { work, dialog } = await ask()
    work.discard({ attempt: 1 })
    act(() => work.change('changes'))
    await waitFor(() => expect(dialog).toHaveTextContent('Nothing was sent.'))
    expect(buttons(dialog)).toEqual(['Close'])
  })

  it('twice, or over an open request that somebody else’s version overtakes', async () => {
    const { work, dialog, confirm } = await ask()
    const answer = hold(work)
    const yes = confirm()
    await userEvent.click(yes)
    fireEvent.click(yes, { detail: 1 })
    work.put(NEXT)
    act(() => work.change('changes'))
    await waitFor(() => expect(stands()).toHaveTextContent('Another version took the place'))
    // It is on its way: not a word that nothing was sent.
    expect(dialog).toHaveTextContent('Approving…')
    expect(dialog).not.toHaveTextContent('Nothing was sent')
    await answer()
    await waitFor(() => expect(dialog).toHaveTextContent('Nothing was decided: this version does'))
    expect(sent(work)).toEqual([TERMS])
  })

  it('while changes are held, but for a discard', async () => {
    const { work, dialog } = await ask()
    work.status = status({ change: { state: 'blocked', reason: 'git_not_found' } })
    act(() => work.change('source'))
    await waitFor(() => expect(dialog).toHaveTextContent('Git is not installed'))
    expect(buttons(dialog)).toEqual(['Close'])
    await userEvent.keyboard('{Escape}')
    expect(area('decide')).toHaveTextContent('Discarding works.')
    for (const name of [APPROVE, 'Ask for changes'])
      expect(screen.getByRole('button', { name })).toHaveAttribute('aria-disabled', 'true')
    await userEvent.click(screen.getByRole('button', { name: 'Discard' }))
    await userEvent.click(inside('Discard change'))
    expect(sent(work, 'discard')).toHaveLength(1)
  })

  it.each(['failed', 'superseded'] as const)(
    'but to ask again on one that is %s',
    async (state) => {
      const { view } = await openChange([change({ state, approvalDigest: null })])
      expect(buttons(area('decide'))).toEqual(['Ask for changes'])
      view.unmount()
      await openChange([change({ state, approvalDigest: null })], {
        prepare: (work) => move(work.asked, 'queued'),
      })
      expect(area('decide')).toBeNull()
    },
  )
})

describe('a gateway that is away, or another one', () => {
  beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }))

  it('switches the open question off at once, and on again once it is known again', async () => {
    const { work, rpc, dialog, confirm } = await ask()
    connection(rpc, 'disconnected')
    expect(dialog).toHaveTextContent('The decisions are off until the connection is back.')
    expect(buttons(dialog)).toEqual(['Close'])
    let answer!: () => void
    const come = new Promise<void>((done) => (answer = done))
    rpc.handle('work.status', () => come.then(() => work.status))
    connection(rpc, 'connected')
    await hello(rpc)
    // Which one answers is not known yet.
    expect(dialog).toHaveTextContent('off until the gateway has answered')
    expect(area('decide')).toHaveTextContent('off until the gateway has answered')
    expect(buttons(dialog)).toEqual(['Close'])
    await act(async () => answer())
    await pass(50)
    expect(sent(work)).toEqual([])
    await userEvent.click(confirm())
    expect(sent(work)).toEqual([TERMS])
  })

  it('that has not said again what the change is takes no decision on what it said before', async () => {
    const { work, rpc, dialog, confirm } = await ask()
    // It knows the state again, and never answers for the change.
    const real = rpc.handlers.get('work.change.get')!
    rpc.handle('work.change.get', () => new Promise(() => {}))
    connection(rpc, 'disconnected')
    connection(rpc, 'connected')
    await hello(rpc)
    await pass(100)
    expect(dialog).toHaveTextContent('off until the gateway has answered')
    expect(buttons(dialog)).toEqual(['Close'])
    await userEvent.click(inside('Close'))
    expect(screen.getByText('Last known')).toBeVisible()
    expect(area('plan')!.querySelector('[data-public]')).toBeNull()
    for (const [, name] of DECISIONS)
      expect(screen.getByRole('button', { name })).toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByRole('alert')).toBeNull()
    await pass(10_500)
    rpc.handle('work.change.get', real)
    await userEvent.click(within(screen.getByRole('alert')).getByRole('button'))
    await waitFor(() => expect(screen.queryByText('Last known')).toBeNull())
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByRole('heading', { level: 1 })).toHaveFocus()
    // And now it can be decided on, as it is the same.
    await userEvent.click(screen.getByRole('button', { name: APPROVE }))
    await userEvent.click(confirm())
    expect(sent(work)).toEqual([TERMS])
  })

  /** Elsewhere in the app while the connection goes and comes back, then here again. */
  async function away(rpc: GatewayRpc) {
    act(() => at.go('/elsewhere'))
    connection(rpc, 'disconnected')
    connection(rpc, 'connected')
    await hello(rpc)
    await pass(100)
    act(() => at.go('/github?review=t7'))
    await screen.findByRole('button', { name: APPROVE })
    await pass(500)
  }
  const current = () => {
    expect(screen.queryByText('Last known')).toBeNull()
    expect(screen.getByRole('button', { name: APPROVE })).not.toHaveAttribute('aria-disabled')
  }

  it('takes a decision on a change that was read anew when the page was opened again', async () => {
    const { rpc } = await openChange([change()])
    await away(rpc)
    current()
    await pass(11_000)
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('goes on taking it with every further read, as many as there were before', async () => {
    const { rpc, work } = await openChange([change()])
    const read = async () => {
      act(() => work.change('changes'))
      await pass(3_000)
    }
    await read()
    await read()
    await away(rpc)
    for (let reads = 1; reads < 5; reads++) {
      current()
      await read()
    }
  })

  it.each([1, 2, 3])(
    'takes a decision on its own change after another one was there: read %i times',
    async (times) => {
      const { rpc, work } = await openChange([change()])
      for (let reads = 1; reads < times; reads++) {
        act(() => work.change('changes'))
        await pass(3_000)
      }
      work.status = { ...work.status, accountLogin: 'another-bot' }
      await hello(rpc)
      await waitFor(() => expect(at.path).toBe('/github'))
      act(() => at.go('/github?review=t7'))
      await screen.findByRole('button', { name: APPROVE })
      await pass(500)
      current()
    },
  )

  it('that failed to read the change again takes none', async () => {
    const { rpc } = await openChange([change()])
    rpc.handle('work.change.get', () => {
      throw refused('INTERNAL_ERROR')
    })
    connection(rpc, 'disconnected')
    connection(rpc, 'connected')
    await hello(rpc)
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the change.')
    expect(screen.getByText('Last known')).toBeVisible()
    expect(screen.getByRole('button', { name: APPROVE })).toHaveAttribute('aria-disabled', 'true')
  })

  it('that may be another one takes none either, though it knows a change like it', async () => {
    const { work, rpc, dialog } = await ask()
    rpc.handle('work.status', () => new Promise(() => {}))
    await hello(rpc)
    const before = rpc.callsTo('work.change.get').length
    act(() => work.change('changes'))
    await pass(500)
    expect(rpc.callsTo('work.change.get').length).toBeGreaterThan(before)
    expect(dialog).toHaveTextContent('off until the gateway has answered')
    expect(buttons(dialog)).toEqual(['Close'])
  })

  it('takes a change that was read before the page was opened for old as well', async () => {
    const { rpc } = await openChange([change()])
    await userEvent.click(screen.getByRole('link', { name: 'Back to the ticket' }))
    await screen.findByRole('link', { name: 'Review change for #7' })
    connection(rpc, 'disconnected')
    connection(rpc, 'connected')
    await hello(rpc)
    await pass(100)
    rpc.handle('work.change.get', () => new Promise(() => {}))
    await userEvent.click(screen.getByRole('link', { name: 'Review change for #7' }))
    await screen.findByText('Last known')
    expect(screen.getByRole('button', { name: APPROVE })).toHaveAttribute('aria-disabled', 'true')
  })

  it('takes the question along when it is another one', async () => {
    const { rpc, work } = await ask()
    rpc.handle('work.status', () => status({ repo: 'other/place' }))
    await hello(rpc)
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    await waitFor(() => expect(at.path).toBe('/github'))
    expect(sent(work)).toEqual([])
  })

  it('can be waited for or not, and how it ended is told with the ticket', async () => {
    const { work, dialog, confirm } = await ask()
    const answer = hold(work)
    await userEvent.click(confirm())
    await pass(9_000)
    await userEvent.keyboard('{Escape}')
    fireEvent.click(inside('Cancel'))
    expect(screen.getByRole('alertdialog')).toBeVisible()
    await pass(1_500)
    expect(dialog).toHaveTextContent('Not confirmed yet. You can leave')
    await userEvent.click(inside('Close'))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    await answer(new Error('Connection closed'))
    expect(await screen.findByText(/^#7: The gateway did not confirm it/)).toBeInTheDocument()
  })

  it('tells it also when something else led away from the page', async () => {
    const { work, confirm } = await ask()
    const answer = hold(work)
    await userEvent.click(confirm())
    act(() => at.go('/elsewhere'))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    await answer(refused('work.change_terms_changed'))
    expect(await screen.findByText(/^#7: Nothing was decided: what the gateway/)).toBeVisible()
  })

  it('did not confirm it: the question says so and can be asked again', async () => {
    const { work, dialog, confirm } = await ask()
    const real = work.rpc.handlers.get('work.change.approve')!
    work.rpc.handle('work.change.approve', () => {
      throw new Error('Connection closed')
    })
    await userEvent.click(confirm())
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Look at the change before you')
    work.rpc.handle('work.change.approve', real)
    await userEvent.click(confirm())
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
  })
})

describe('an app that cannot prove its owner', () => {
  it.each([
    ['managed', '127.0.0.1', null, 'Or stop the gateway where it was started'],
    ['external', '127.0.0.1', null, 'Or, if the gateway runs on this Mac, let the app run it'],
    ['external', 'agent.example.com', null, 'Or pair this Mac'],
  ] as const)('shows the change and the ways out: %s %s', async (mode, host, pid, words) => {
    standing('unbound')
    gatewayMode(mode, host)
    gatewayStatus({ pid })
    await openChange([change()])
    expect(area('plan')).toHaveTextContent(COMMIT)
    const decide = area('decide')!
    expect(decide).toHaveTextContent('This app cannot decide on the change')
    expect(decide).toHaveTextContent('agentos console --unlock')
    expect(decide).toHaveTextContent(words)
    expect(decide).not.toHaveTextContent(/stop the ticket/i)
    expect(document.querySelector('[data-decide]')).toBeNull()
  })

  it('still says where to decide while it is not connected', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    standing('unbound')
    const { rpc } = await openChange([change()])
    connection(rpc, 'disconnected')
    await pass(4_000)
    expect(screen.getByText('Not connected')).toBeVisible()
    expect(area('decide')).toHaveTextContent('agentos console --unlock')
  })

  it('is sent nowhere when nobody could decide there either', async () => {
    standing('unbound')
    const held = (work: FakeChanges) =>
      void (work.status = status({ change: { state: 'blocked', reason: 'git_not_found' } }))
    // Nothing to discard, and nothing can be asked for.
    const { view } = await openChange([change({ state: 'failed', approvalDigest: null })], {
      prepare: held,
    })
    expect(area('decide')).toHaveTextContent('Held: Git is not installed')
    expect(area('decide')).not.toHaveTextContent('web console')
    view.unmount()
    // One that waits can be discarded.
    await openChange([change()], { prepare: held })
    expect(area('decide')).toHaveTextContent('Decide in the web console, if the gateway runs with')
  })

  it.each(DECISIONS)('learns it from the gateway when only that knew: %s', async (what) => {
    const { work, dialog, confirm } = await ask(what)
    work.rpc.handle(`work.change.${what}`, () => {
      throw refused('work.operator_required', { via: 'unbound' })
    })
    await userEvent.click(confirm())
    await waitFor(() => expect(dialog).toHaveTextContent('Nothing was decided.'))
    expect(dialog).toHaveAccessibleName('This app cannot decide on the change')
    expect(within(dialog).queryByRole('textbox')).toBeNull()
    expect(within(dialog).queryByRole('button', { name: confirm.name })).toBeNull()
  })

  it('is not told that nothing was decided after a try without an answer', async () => {
    const { rpc, work, dialog, confirm } = await ask()
    rpc.handle('work.change.approve', (params: Record<string, unknown>) => {
      work.approve(params)
      throw new Error('Connection closed')
    })
    rpc.handle('work.change.get', () => new Promise(() => {}))
    await userEvent.click(confirm())
    expect(within(dialog).getByRole('alert')).toHaveTextContent('did not confirm it')
    rpc.handle('work.change.approve', () => {
      throw refused('work.operator_required', { via: 'unbound' })
    })
    await userEvent.click(confirm())
    await waitFor(() => expect(dialog).toHaveTextContent('may have gone through'))
    expect(dialog).toHaveAccessibleName('This app cannot decide on the change')
    expect(dialog).not.toHaveTextContent(/nothing was (decided|sent)/i)
  })

  it('can connect again when an agent command ran', async () => {
    const { work, rpc, dialog, confirm } = await ask('discard')
    rpc.handle('work.change.discard', () => {
      throw refused('work.operator_required', { via: 'window' })
    })
    await userEvent.click(confirm())
    await waitFor(() => expect(buttons(dialog)).toEqual(['Close', 'Reconnect']))
    await userEvent.click(inside('Reconnect'))
    expect(rpc.reconnects).toEqual([{ force: true }])
    expect(work.versions[0]!.state).toBe('ready')
  })
})

describe('on a paired Mac', () => {
  const CHALLENGE = {
    gatewayId: 'gw-1',
    nonce: 'n-1',
    expiresAt: Date.now() + 120_000,
    statementVersion: 2,
  }
  let main: ReturnType<typeof vi.fn<(request: DeviceSignRequest) => Promise<DeviceSignResult>>>
  /** The owner's answer in the dialog of this Mac. */
  let decide: (result: DeviceSignResult) => Promise<void>
  beforeEach(() => {
    main = vi.fn(
      () =>
        new Promise<DeviceSignResult>((resolve) => {
          decide = (result) => act(async () => resolve(result))
        }),
    )
    ;(desktopApi().device as { signRequest: unknown }).signRequest = main
    useDeviceAccess.setState({
      ...NO_DEVICE_ACCESS,
      required: true,
      proved: true,
      gatewayId: 'gw-1',
    })
  })
  const YES: DeviceSignResult = { ok: true, statement: 'STATEMENT', signature: 'SIG' }

  async function sign() {
    const page = await ask()
    page.rpc.handle('devices.challenge', CHALLENGE)
    page.rpc.handle('work.change.approve', (params: Record<string, unknown>) => {
      const { signed } = params as { signed?: { params: string } }
      return page.work.approve(JSON.parse(signed!.params) as Record<string, unknown>)
    })
    await userEvent.click(page.confirm())
    await waitFor(() => expect(main).toHaveBeenCalledTimes(1))
    return page
  }

  it('signs exactly what was shown, and sends it once and only signed', async () => {
    const { work, rpc } = await sign()
    expect(main.mock.calls[0]![0]).toMatchObject({
      method: 'work.change.approve',
      paramsText: JSON.stringify(TERMS),
      nonce: 'n-1',
      canonical: null,
    })
    expect(inside('Touch ID…')).toHaveAttribute('aria-disabled', 'true')
    expect(sent(work)).toEqual([])
    await decide(YES)
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(rpc.callsTo('devices.challenge')).toEqual([{ method: 'work.change.approve' }])
    expect(sent(work)).toEqual([
      { signed: expect.objectContaining({ params: JSON.stringify(TERMS), signature: 'SIG' }) },
    ])
    expect(work.versions[0]!.state).toBe('approved')
  })

  it.each([
    ['declined', 'It was not confirmed on this Mac, so nothing was sent.'],
    ['cancelled', 'It was not confirmed on this Mac, so nothing was sent.'],
    ['unavailable', 'It was not confirmed on this Mac, so nothing was sent.'],
    ['expired', 'The approval was not sent. That took too long'],
    ['not_paired', 'The approval was not sent. This Mac is not paired with this gateway'],
    ['mismatch', 'The approval was not sent. This changed on the gateway'],
    ['unsupported', 'The approval was not sent. This version of the app cannot show'],
    ['failed', 'The approval was not sent. This Mac could not sign'],
  ] as const)(
    'sends nothing when it ends with %s, and can be tried again',
    async (reason, words) => {
      const { work, dialog, confirm } = await sign()
      await decide({ ok: false, reason })
      expect(within(dialog).getByRole('alert')).toHaveTextContent(words)
      expect(dialog).not.toHaveTextContent('did not confirm it')
      expect(sent(work)).toEqual([])
      await userEvent.click(confirm())
      await waitFor(() => expect(main).toHaveBeenCalledTimes(2))
      await decide(YES)
      expect(sent(work)).toHaveLength(1)
    },
  )

  it('hears a sure no when the gateway was started again and does not know the number', async () => {
    const { rpc, dialog, confirm } = await sign()
    rpc.handle('work.change.approve', () => {
      throw refused('device.signature_invalid')
    })
    await decide(YES)
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Nothing was decided.')
    await userEvent.click(confirm())
    await waitFor(() => expect(main).toHaveBeenCalledTimes(2))
    await decide({ ok: false, reason: 'declined' })
    expect(within(dialog).getByRole('alert')).toHaveTextContent('so nothing was sent')
    expect(dialog).not.toHaveTextContent('may have gone through')
  })

  it('sends nothing when the gateway gives no number to sign', async () => {
    const { rpc, work, dialog, confirm } = await ask()
    rpc.handle('devices.challenge', () => {
      throw new Error('Connection closed')
    })
    await userEvent.click(confirm())
    expect(within(dialog).getByRole('alert')).toHaveTextContent(
      'The approval was not sent. Connection closed',
    )
    expect(main).not.toHaveBeenCalled()
    expect(sent(work)).toEqual([])
  })

  it('does not ask for a question that was closed before', async () => {
    const { rpc, confirm } = await ask()
    let give!: () => void
    const come = new Promise<void>((done) => (give = done))
    rpc.handle('devices.challenge', () => come.then(() => CHALLENGE))
    await userEvent.click(confirm())
    // Nothing is on its way: it can be left at once.
    await userEvent.click(inside('Cancel'))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    await act(async () => give())
    await act(async () => void (await new Promise((done) => setTimeout(done, 50))))
    expect(main).not.toHaveBeenCalled()
    expect(document.querySelector('[data-sonner-toast]')).toBeNull()
  })

  it.each<[string, (page: Awaited<ReturnType<typeof sign>>) => Promise<void> | void]>([
    [
      'the gateway is another one',
      async ({ rpc }) => {
        rpc.handle('work.status', () => status({ repo: 'other/place' }))
        await hello(rpc)
      },
    ],
    ['the gateway is at another address', () => gatewayStatus({ url: 'http://10.0.0.9:1' })],
    [
      'it is not known which gateway answers',
      async ({ rpc }) => {
        rpc.handle('work.status', () => new Promise(() => {}))
        await hello(rpc)
      },
    ],
    ['the connection is lost', ({ rpc }) => connection(rpc, 'disconnected')],
    ['a notification leads elsewhere', () => at.go('/elsewhere')],
    [
      'the version is replaced',
      async ({ work }) => {
        work.put(NEXT)
        work.change('changes')
        await waitFor(() => expect(stands()).toHaveTextContent('Another version'))
      },
    ],
  ])('sends nothing when %s while this Mac asks', async (_name, happens) => {
    const page = await sign()
    await act(async () => void (await happens(page)))
    await decide(YES)
    expect(sent(page.work)).toEqual([])
    expect(
      await screen.findByText(/Nothing was sent: the question was closed, replaced or cut off/),
    ).toBeInTheDocument()
  })
})

describe('Touch ID where nothing has to be signed', () => {
  const touchId = (mode: 'off' | 'high' | 'all') => {
    const { settings } = useSettings.getState()
    useSettings.setState({ loaded: true, settings: { ...settings, security: { touchId: mode } } })
  }
  const authenticate = vi.fn()
  beforeEach(() => {
    resetBiometricGateForTests()
    authenticate.mockReset().mockResolvedValue({ ok: true })
    ;(desktopApi().app as { authenticate: unknown }).authenticate = authenticate
  })

  it.each([
    ['off', 0],
    ['high', 1],
    ['all', 1],
  ] as const)('is asked for as Settings › Security says: %s', async (mode, times) => {
    touchId(mode)
    const { work, confirm } = await ask()
    await userEvent.click(confirm())
    await waitFor(() => expect(sent(work)).toEqual([TERMS]))
    expect(authenticate).toHaveBeenCalledTimes(times)
    if (times) expect(authenticate).toHaveBeenCalledWith('publish change 1 of the GitHub ticket t7')
  })

  it.each(['cancelled', 'unavailable', 'failed'])(
    'sends nothing when it was %s',
    async (reason) => {
      touchId('high')
      authenticate.mockResolvedValue({ ok: false, reason })
      const { work, dialog, confirm } = await ask()
      await userEvent.click(confirm())
      expect(within(dialog).getByRole('alert')).toHaveTextContent('so nothing was sent')
      expect(sent(work)).toEqual([])
    },
  )

  it('is named on the button while it is asked for', async () => {
    touchId('high')
    let answer!: (result: unknown) => void
    authenticate.mockReturnValue(new Promise((done) => (answer = done)))
    const { work, confirm } = await ask()
    await userEvent.click(confirm())
    expect(inside('Touch ID…')).toHaveAttribute('aria-disabled', 'true')
    await act(async () => answer({ ok: true }))
    await waitFor(() => expect(sent(work)).toEqual([TERMS]))
  })

  it('leaves it to the dialog to say what came of a try that it did not confirm', async () => {
    touchId('high')
    const { rpc, dialog, confirm } = await ask()
    rpc.handle('work.change.approve', () => {
      throw new Error('Connection closed')
    })
    await userEvent.click(confirm())
    authenticate.mockResolvedValue({ ok: false, reason: 'failed' })
    await userEvent.click(confirm())
    expect(await screen.findByText('Touch ID did not confirm it is you.')).toBeInTheDocument()
    expect(dialog).toHaveTextContent('may have gone through')
    expect(document.body).not.toHaveTextContent(/nothing was sent/i)
  })

  it('is not asked for before the other two', async () => {
    touchId('all')
    const { work, confirm } = await ask('discard')
    await userEvent.click(confirm())
    await waitFor(() => expect(sent(work, 'discard')).toHaveLength(1))
    expect(authenticate).not.toHaveBeenCalled()
  })
})

it('opens at its top in a low window, though the keyboard is on a button far below', async () => {
  // A browser scrolls to what is focused.
  const { focus: real } = HTMLElement.prototype
  const focus = vi.spyOn(HTMLElement.prototype, 'focus').mockImplementation(function (
    this: HTMLElement,
  ) {
    real.call(this)
    const sheet = this.closest('.ghv-alert')
    if (sheet) sheet.scrollTop = 300
  })
  const { dialog } = await ask()
  focus.mockRestore()
  expect(dialog.scrollTop).toBe(0)
  await userEvent.keyboard('{Escape}')
  // Only when it opens: what is read then is not moved, whatever changes in it.
  await userEvent.click(screen.getByRole('button', { name: 'Ask for changes' }))
  const asked = screen.getByRole('alertdialog')
  asked.scrollTop = 200
  fireEvent.change(within(asked).getByRole('textbox'), { target: { value: 'Shorter' } })
  expect(asked.scrollTop).toBe(200)
})
