import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import { approvalMonitor, useApprovals } from '@/services/approval-monitor'
import type { FakeRpc } from '@/test/fake-rpc'
import { answersFree, renderWeb } from '@/test/render-web'
import { makeProposal } from '@/test/setup-proposals'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { AppliedSetupCard } from './AppliedSetupCard'
import { SetupToolCard } from './SetupToolCard'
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
const dialog = () => screen.findByRole('dialog', { name: 'Unlock approvals' })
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
    expect(notice).toHaveTextContent(/^Unlock approvals to edit agents.*Unlock$/)
    expect(notice.nextElementSibling).toBe(cards)
    expect(screen.getAllByText(/Unlock approvals to edit agents/)).toHaveLength(1)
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
    const { openUnlock } = await import('./unlock')
    const onProved = vi.fn()
    act(() => openUnlock({ onProved }))
    await dialog()
    say(PROVED)
    await closed()
    await waitFor(() => expect(onProved).toHaveBeenCalledTimes(1))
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
})
