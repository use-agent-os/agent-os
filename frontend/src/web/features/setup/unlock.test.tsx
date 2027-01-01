import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import {
  readOperatorProof,
  readOperatorSecret,
  storeOperatorProof,
  storeOperatorSecret,
} from '@/lib/operator-proof'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import { approvalMonitor, useApprovals } from '@/services/approval-monitor'
import type { FakeRpc } from '@/test/fake-rpc'
import { answersFree, renderWeb } from '@/test/render-web'
import { makeProposal } from '@/test/setup-proposals'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { AppliedSetupCard } from './AppliedSetupCard'
import { SetupToolCard } from './SetupToolCard'
import { openUnlock } from './unlock'
import { UnlockDialogHost } from './UnlockDialogHost'

// Unlocking this browser, through the console's shell: what asks for it, the one dialog,
// and where the hand and the focus are after it.

const hello = (operator: Record<string, unknown>) => ({ auth: { operator } })
const LOCKED = { proved: false, via: 'unbound', presented: false }
const REFUSED = { proved: false, via: 'unbound', presented: true }
const BUSY = { proved: false, via: 'window', presented: true }
const PROVED = { proved: true, via: null, presented: true }
const say = (operator: Record<string, unknown>) => act(() => noteOperatorHello(hello(operator)))

const waiting = (extra: Partial<SetupProposal> = {}): SetupProposal =>
  makeProposal({ createdAt: Date.now(), expiresAt: Date.now() + 1_800_000, ...extra })
const hold = (...proposals: SetupProposal[]) =>
  useSetupProposals.setState({
    supported: true,
    loaded: true,
    items: Object.fromEntries(proposals.map((p) => [p.id, p])),
  })

const rpc = (): FakeRpc => {
  const it = shellRpc().handle('agents.list', { agents: [{ id: 'main', type: 'builtin' }] })
  it.currentUrl = `ws://${location.host}/ws`
  return it
}
const unlock = () => screen.findByRole('button', { name: 'Unlock' })
const dialog = () => screen.findByRole('dialog', { name: 'Unlock this browser' })
const closed = () => waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

beforeAll(async () => {
  await import('./UnlockDialog')
  await import('@/web/features/inbox/InboxPage')
  await import('@/web/features/settings/sections/agents')
})
beforeEach(() => {
  resetShellState()
  useSetupProposals.getState().reset()
  useOperatorStanding.setState(useOperatorStanding.getInitialState(), true)
  useDeviceGate.setState(NO_DEVICE_GATE)
  noteOperatorHello(hello(LOCKED))
})
afterEach(() => vi.restoreAllMocks())

describe('a locked browser', () => {
  it.each(['/settings/agents', '/inbox'])('has nothing above the page on %s', async (path) => {
    hold(waiting())
    renderShell(path, rpc())
    if (path === '/inbox') await openCard()
    await unlock()
    // `main` and the notices share a column; whatever is before it pushes the page down.
    const column = screen.getByRole('main').parentElement!
    expect([...column.parentElement!.children]).toEqual([column])
    expect(screen.queryByLabelText('Owner secret')).toBeNull()
  })

  it('keeps the notice in the section’s column, once, with its button', async () => {
    renderShell('/settings/agents', rpc())
    const cards = (await screen.findByRole('link', { name: 'Chat' })).closest('ul')!
    const notice = (await unlock()).closest('.set-notice')!
    expect(notice).toHaveTextContent(/^Unlock this browser to edit agents.*Unlock$/)
    expect(notice.nextElementSibling).toBe(cards)
    expect(screen.getAllByText(/Unlock this browser to edit agents/)).toHaveLength(1)
  })

  it('still counts a setup request on every page, and Home names it', async () => {
    hold(waiting())
    renderShell('/home', rpc())
    await waitFor(() => expect(screen.getByTestId('inbox-badge')).toHaveTextContent('1'))
    const main = screen.getByRole('main')
    expect(await within(main).findByRole('link', { name: /main/ })).toHaveAttribute(
      'href',
      expect.stringContaining('/inbox'),
    )
  })
})

/** The Inbox opens a row by hand. */
async function openCard() {
  const row = await screen.findByRole('button', { name: /Asked by main/ })
  if (row.getAttribute('aria-expanded') !== 'true') await userEvent.click(row)
}

describe('what opens the one dialog', () => {
  const CALLERS: [string, () => void | Promise<void>][] = [
    ['Settings › Agents', () => void renderShell('/settings/agents', rpc())],
    [
      'a setup request in the Inbox',
      async () => {
        hold(waiting())
        renderShell('/inbox', rpc())
        await openCard()
      },
    ],
    [
      'a setup request in a chat',
      () => {
        hold(waiting())
        renderWeb(
          <>
            <SetupToolCard proposalId="sp_demo0001" />
            <UnlockDialogHost />
          </>,
          { rpc: rpc() },
        )
      },
    ],
    [
      'Undo on an applied one',
      () => {
        renderWeb(
          <>
            <AppliedSetupCard
              proposal={waiting({
                status: 'applied',
                decidedBy: { kind: 'operator', surface: 'auto', origin: 'console' },
              })}
            />
            <UnlockDialogHost />
          </>,
          { rpc: rpc() },
        )
      },
    ],
  ]
  it.each(CALLERS)('%s, and has the focus again after Escape', async (_name, mount) => {
    await mount()
    const button = await unlock()
    await userEvent.click(button)
    expect(within(await dialog()).getByText('agentos console --unlock').tagName).toBe('CODE')
    expect(screen.getAllByLabelText('Owner secret')).toHaveLength(1)
    expect(screen.getByLabelText('Owner secret')).toHaveFocus()
    await userEvent.keyboard('{Escape}')
    await closed()
    await waitFor(() => expect(button).toHaveFocus())
  })
})

describe('the dialog', () => {
  const open = async (at = rpc()) => {
    renderShell('/settings/agents', at)
    await userEvent.click(await unlock())
    return dialog()
  }

  it('copies the command', async () => {
    const user = userEvent.setup()
    renderShell('/settings/agents', rpc())
    await user.click(await unlock())
    await user.click(within(await dialog()).getByRole('button', { name: 'Copy the command' }))
    expect(await navigator.clipboard.readText()).toBe('agentos console --unlock')
    expect(await screen.findByText('Command copied')).toBeInTheDocument()
  })

  it('says that a secret was not accepted, and tries it again on demand', async () => {
    const at = rpc()
    await open(at)
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
    await userEvent.type(screen.getByLabelText('Owner secret'), 'wrong{Enter}')
    expect(at.reauthCalls).toEqual([{ operatorSecret: 'wrong' }])
    say(REFUSED)
    expect(await screen.findByRole('alert')).toHaveTextContent('That secret was not accepted')
    expect(screen.getByLabelText('Owner secret')).toHaveValue('')
    expect(screen.getByLabelText('Owner secret')).toHaveFocus()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(at.reauthCalls).toEqual([{ operatorSecret: 'wrong' }, { operatorSecret: 'wrong' }])
    // Nothing of it is shown.
    expect(document.body.textContent).not.toContain('wrong')
  })

  it('brings a refusal into view, which a low window hides above the field', async () => {
    await open()
    const shown: Element[] = []
    vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(function (this: Element) {
      shown.push(this)
      // As newer browsers do.
      return Promise.resolve()
    } as () => void)
    await userEvent.type(screen.getByLabelText('Owner secret'), 'wrong{Enter}')
    say(REFUSED)
    expect(shown.at(-1)).toContainElement(await screen.findByRole('alert'))
    // Again for the next one, though it says the same.
    shown.length = 0
    await userEvent.type(screen.getByLabelText('Owner secret'), 'wrong{Enter}')
    say(REFUSED)
    expect(shown.at(-1)).toContainElement(screen.getByRole('alert'))
  })

  it('has the keyboard in the field after a press on its button', async () => {
    await open()
    await userEvent.type(screen.getByLabelText('Owner secret'), 'wrong')
    await userEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(screen.getByLabelText('Owner secret')).toHaveFocus()
  })

  it('says that an agent command is running, and tries again on demand', async () => {
    const at = rpc()
    const box = await open(at)
    say(BUSY)
    expect(within(box).getByText(/An agent command is running/)).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(at.reauthCalls).toEqual([null])
  })

  it('closes by itself once the browser is proved, and the focus stays on the page', async () => {
    await open()
    say(PROVED)
    await closed()
    // What it was opened from went with it: the section it was in.
    expect(screen.queryByRole('button', { name: 'Unlock' })).toBeNull()
    await waitFor(() =>
      expect(screen.getByRole('region', { name: 'Agents settings' })).toHaveFocus(),
    )
    expect(screen.getByRole('button', { name: 'New agent' })).toBeEnabled()
  })

  it('opens though the gateway had trusted this browser, and closes on its next word', async () => {
    noteOperatorHello(hello(PROVED))
    renderShell('/settings/agents', rpc())
    await screen.findByRole('button', { name: 'New agent' })
    const onProved = vi.fn()
    act(() => openUnlock({ onProved }))
    await dialog()
    await userEvent.type(screen.getByLabelText('Owner secret'), 's3cret{Enter}')
    expect(await dialog()).toHaveAttribute('data-state', 'open')
    say(PROVED)
    await closed()
    await waitFor(() => expect(onProved).toHaveBeenCalledTimes(1))
  })

  it('gives the focus to the card at once when only its button is gone', async () => {
    hold(waiting())
    renderShell('/inbox', rpc())
    await openCard()
    const button = await unlock()
    act(() => openUnlock({ from: button }))
    await dialog()
    const seen: unknown[] = []
    const note = (e: FocusEvent) => seen.push(e.target)
    document.addEventListener('focusin', note)
    say(PROVED)
    await closed()
    const card = screen.getByRole('button', { name: 'Approve' }).closest('.sp-card')
    await waitFor(() => expect(card).toHaveFocus())
    document.removeEventListener('focusin', note)
    expect(seen).toEqual([card])
  })

  it('gives the focus to the same card when the list is read anew', async () => {
    hold(waiting())
    renderShell('/inbox', rpc())
    await openCard()
    await userEvent.click(await unlock())
    await dialog()
    // Unlocking connects again: what the old connection had read is gone for a moment.
    act(() => useSetupProposals.getState().reset())
    say(PROVED)
    await closed()
    act(() => hold(waiting()))
    const approve = await screen.findByRole('button', { name: 'Approve' })
    await waitFor(() => expect(approve.closest('.sp-card')).toHaveFocus())
    expect(approve).toBeEnabled()
  })
})

describe('a pasted secret', () => {
  const paste = async (at: FakeRpc, secret = 's3cret') => {
    const view = renderShell('/settings/agents', at)
    await userEvent.click(await unlock())
    await dialog()
    await userEvent.type(screen.getByLabelText('Owner secret'), `${secret}{Enter}`)
    return view
  }
  const remembers = (answer: unknown = { proof: 'p-1' }) =>
    rpc().handle('operator.session.remember', answer)
  const settled = () => act(() => new Promise((done) => setTimeout(done, 50)))
  const toRemember = (at: FakeRpc) => at.callsTo('operator.session.remember')

  it('is traded for a proof once it is accepted, one time, and dropped', async () => {
    const at = remembers()
    await paste(at)
    expect(toRemember(at)).toEqual([])
    say(PROVED)
    await closed()
    await waitFor(() => expect(readOperatorProof()).toBe('p-1'))
    expect(readOperatorSecret()).toBeNull()
    // It names the browser, and no secret.
    expect(toRemember(at)).toEqual([{ label: expect.any(String) }])
    expect(JSON.stringify(at.calls)).not.toContain('s3cret')
    say(LOCKED)
    say(PROVED)
    await settled()
    expect(toRemember(at)).toHaveLength(1)
  })

  it('is traded too when the gateway accepts it only at the next try', async () => {
    const at = remembers()
    await paste(at)
    say(BUSY)
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(toRemember(at)).toEqual([])
    say(PROVED)
    await waitFor(() => expect(readOperatorProof()).toBe('p-1'))
    expect(toRemember(at)).toHaveLength(1)
  })

  it('stays for this tab when the trade fails, and nothing asks again', async () => {
    const at = remembers(() => {
      throw Object.assign(new Error('no such method'), { code: 'METHOD_NOT_FOUND' })
    })
    await paste(at)
    say(PROVED)
    await closed()
    await settled()
    say(LOCKED)
    say(PROVED)
    await settled()
    expect(toRemember(at)).toHaveLength(1)
    expect(readOperatorSecret()).toBe('s3cret')
    expect(readOperatorProof()).toBeNull()
    expect(screen.queryByText(/remembered/)).toBeNull()
    expect(screen.getByRole('button', { name: 'New agent' })).toBeEnabled()
  })

  it('is not traded when it is refused', async () => {
    const at = remembers()
    await paste(at, 'wrong')
    say(REFUSED)
    await screen.findByRole('alert')
    await settled()
    expect(toRemember(at)).toEqual([])
    expect(readOperatorProof()).toBeNull()
  })

  it('is not traded by a tab that held one when it was loaded', async () => {
    storeOperatorSecret('s3cret')
    const at = remembers()
    renderShell('/settings/agents', at)
    say(PROVED)
    await screen.findByRole('button', { name: 'New agent' })
    await settled()
    expect(toRemember(at)).toEqual([])
    expect(readOperatorSecret()).toBe('s3cret')
  })

  it('is not traded in a paired browser, which would have to sign that', async () => {
    const at = remembers()
    await paste(at)
    act(() => useDeviceGate.setState({ via: 'device_session' }))
    say(PROVED)
    await closed()
    await settled()
    expect(toRemember(at)).toEqual([])
    expect(at.signedCalls).toEqual([])
  })

  it('leaves a stored proof alone until it is accepted itself', async () => {
    storeOperatorProof('of-another-tab')
    noteOperatorHello(hello(REFUSED))
    const at = remembers().handle('operator.session.revoke', { revoked: false })
    await paste(at, 'typo')
    expect(at.reauthCalls).toEqual([{ operatorSecret: 'typo' }])
    say(REFUSED)
    await screen.findByRole('alert')
    expect(readOperatorProof()).toBe('of-another-tab')
    await userEvent.type(screen.getByLabelText('Owner secret'), 's3cret{Enter}')
    say(PROVED)
    await waitFor(() => expect(readOperatorProof()).toBe('p-1'))
    expect(at.callsTo('operator.session.revoke')).toEqual([{ proof: 'of-another-tab' }])
  })
})

describe('leaving', () => {
  it('goes with the page when one goes back, and keeps nothing that was typed', async () => {
    const { router } = renderShell('/usage', rpc())
    await act(() => router.navigate('/settings/agents'))
    await userEvent.click(await unlock())
    await dialog()
    await userEvent.type(screen.getByLabelText('Owner secret'), 'half a sec')
    await act(() => router.navigate(-1))
    await closed()
    await act(() => router.navigate('/settings/agents'))
    await userEvent.click(await unlock())
    await dialog()
    expect(screen.getByLabelText('Owner secret')).toHaveValue('')
  })

  it('leaves the focus with who moved on before the card came back', async () => {
    hold(waiting())
    renderShell('/inbox', rpc())
    await openCard()
    await userEvent.click(await unlock())
    await dialog()
    act(() => useSetupProposals.getState().reset())
    say(PROVED)
    await closed()
    const elsewhere = screen.getByRole('link', { name: 'Home' })
    act(() => elsewhere.focus())
    act(() => hold(waiting()))
    await screen.findByRole('button', { name: 'Approve' })
    await act(() => new Promise((done) => setTimeout(done, 200)))
    expect(elsewhere).toHaveFocus()
  })
})

describe('a link that was refused', () => {
  const REFUSALS = [
    ['linkInvalid', 'was already used or has expired'],
    ['linkUnusable', 'can’t be used here'],
  ] as const

  it.each(REFUSALS)('opens the dialog by itself, on any page: %s', async (flag, words) => {
    const { router } = renderShell('/usage', rpc())
    await screen.findByRole('main')
    act(() => useOperatorStanding.setState({ [flag]: true }))
    expect(within(await dialog()).getByRole('alert')).toHaveTextContent(words)
    await userEvent.click(screen.getByRole('button', { name: 'Close' }))
    await closed()
    // Once: neither another page nor another connection brings it back.
    await act(() => router.navigate('/home'))
    act(() => useOperatorStanding.setState({ [flag]: false }))
    act(() => useOperatorStanding.setState({ [flag]: true }))
    say(LOCKED)
    await act(() => new Promise((done) => setTimeout(done, 100)))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('is not told any more once a secret was tried', async () => {
    renderShell('/usage', rpc())
    await screen.findByRole('main')
    act(() => useOperatorStanding.setState({ linkInvalid: true }))
    await dialog()
    await userEvent.type(screen.getByLabelText('Owner secret'), 'wrong{Enter}')
    say(REFUSED)
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('was not accepted'))
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })

  it('opens nothing in a browser that is unlocked, nor when it is locked later', async () => {
    noteOperatorHello(hello(PROVED))
    renderShell('/usage', rpc())
    await screen.findByRole('main')
    act(() => useOperatorStanding.setState({ linkInvalid: true }))
    say(LOCKED)
    await act(() => new Promise((done) => setTimeout(done, 100)))
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})

describe('with a request in the tray', () => {
  const ask = () =>
    useApprovals.getState().upsert({
      id: 'ap1',
      namespace: 'exec',
      toolName: 'bash',
      sessionKey: 'agent:main:webchat:a',
      command: 'rm -rf build',
    })
  const start = async () => {
    const resolve = vi.spyOn(approvalMonitor, 'resolve').mockResolvedValue(undefined as never)
    renderShell('/settings/agents', rpc())
    act(ask)
    const once = await screen.findByRole('button', { name: 'Allow once' })
    await answersFree()
    return { resolve, once, button: await unlock(), user: userEvent.setup() }
  }

  it('opens for a double click, and answers nothing', async () => {
    const { resolve, button, user } = await start()
    await user.dblClick(button)
    await dialog()
    // The second click lands beside the dialog, on what lies over the page.
    await user.click(document.querySelector('[data-slot="dialog-overlay"]')!)
    await act(() => new Promise((done) => setTimeout(done, 200)))
    expect(await dialog()).toBeVisible()
    expect(resolve).not.toHaveBeenCalled()
  })

  it.each(['{Escape}', '{Enter} on Close', 'the proof'])(
    'answers nothing for an Enter right after it closed with %s',
    async (how) => {
      const { resolve, once, button, user } = await start()
      await user.click(button)
      await dialog()
      if (how === 'the proof') say(PROVED)
      else if (how === '{Escape}') await user.keyboard('{Escape}')
      else {
        screen.getByRole('button', { name: 'Close' }).focus()
        await user.keyboard('{Enter}')
      }
      await closed()
      expect(once).not.toHaveFocus()
      await user.keyboard('{Enter}')
      await user.keyboard(' ')
      expect(resolve).not.toHaveBeenCalled()
    },
  )
})

describe('a hand that was on Unlock when the proof came', () => {
  it('approves nothing of the card that is under it now, and does a moment later', async () => {
    const at = rpc().handle('setup.proposals.approve', { proposal: waiting({ status: 'applied' }) })
    hold(waiting())
    renderShell('/inbox', at)
    await openCard()
    const user = userEvent.setup()
    await user.click(await unlock())
    await user.type(within(await dialog()).getByLabelText('Owner secret'), 's3cret')
    await user.click(screen.getByRole('button', { name: 'Unlock' }))
    say(PROVED)
    await closed()
    const approve = screen.getByRole('button', { name: 'Approve' })
    await user.click(approve)
    expect(at.callsTo('setup.proposals.approve')).toEqual([])
    await answersFree()
    await user.click(approve)
    await waitFor(() => expect(at.callsTo('setup.proposals.approve')).toHaveLength(1))
  })

  it('undoes nothing either', async () => {
    const applied = waiting({
      status: 'applied',
      decidedBy: { kind: 'operator', surface: 'auto', origin: 'console' },
    })
    const at = rpc().handle('setup.proposals.revert', { proposal: applied })
    const user = userEvent.setup()
    renderWeb(<AppliedSetupCard proposal={applied} />, { rpc: at })
    say(PROVED)
    const undo = screen.getByRole('button', { name: 'Undo' })
    await user.click(undo)
    expect(at.callsTo('setup.proposals.revert')).toEqual([])
    await answersFree()
    await user.click(undo)
    await waitFor(() => expect(at.callsTo('setup.proposals.revert')).toHaveLength(1))
  })
})
