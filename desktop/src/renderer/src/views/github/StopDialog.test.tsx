import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useOperatorStanding } from '@/lib/operator-standing'
import type { FakeWork } from '@/test/github-work'
import { coded, move, ticket } from '@/test/github-work'
import { useUi } from '~/stores/ui'
import {
  area,
  at,
  connection,
  gatewayMode,
  gatewayStatus,
  open,
  resetStores,
  row,
  standing,
} from './test-utils'

beforeEach(resetStores)

const running = (work: FakeWork) => void (work.tickets = [ticket(7, { stage: 'running' })])
const stopButton = () => screen.findByRole('button', { name: 'Stop ticket #7' })

/** The page with ticket #7 opened, and the dialog that its Stop opens. */
async function ask(prepare: (work: FakeWork) => void = running, path = '/github?ticket=t7') {
  const page = await open(prepare, path)
  await userEvent.click(await stopButton())
  return { ...page, dialog: await screen.findByRole('alertdialog') }
}
const confirm = (dialog: HTMLElement) => within(dialog).getByRole('button', { name: 'Stop ticket' })
const buttons = (dialog: HTMLElement) =>
  within(dialog)
    .getAllByRole('button')
    .map((one) => one.getAttribute('aria-label') ?? one.textContent)

/** Hold the answer to `work.stop` back until the returned function is called. */
function holdStop(work: FakeWork): (error?: Error) => void {
  const real = work.rpc.handlers.get('work.stop')!
  let settle: (error?: Error) => void = () => {}
  work.rpc.handle('work.stop', async (params: Record<string, unknown>) => {
    await new Promise<void>((resolve, reject) => {
      settle = (error) => (error ? reject(error) : resolve())
    })
    return real(params)
  })
  return (error) => settle(error)
}

describe('an app the gateway takes for its owner’s', () => {
  it.each([
    ['queued', /waiting run does not start/],
    ['running', /run in progress is cancelled and its answer is not posted/],
    ['replying', /already on its way to GitHub at that moment can still appear/],
    ['answered', /What was posted stays on GitHub/],
    ['needs_you', /No run is going/],
  ] as const)('says what it does to a ticket that is %s, then does it', async (stage, words) => {
    const { rpc, dialog } = await ask((work) => void (work.tickets = [ticket(7, { stage })]))
    expect(dialog).toHaveAccessibleName('Stop the ticket for #7?')
    expect(dialog).toHaveAccessibleDescription(words)
    expect(dialog).toHaveTextContent('posts nothing more. You cannot undo it')
    expect(dialog).toHaveTextContent('start without its earlier comments and replies')
    expect(rpc.callsTo('work.stop')).toEqual([])
    await userEvent.click(confirm(dialog))
    expect(await screen.findByText('The ticket for #7 is stopped.')).toBeVisible()
    expect(rpc.callsTo('work.stop')).toEqual([{ ticketId: 't7' }])
    await waitFor(() => expect(row(7)!.closest('li')).toHaveAttribute('data-stage', 'stopped'))
    // The button it was asked from is gone; the keyboard is back on the ticket.
    expect(screen.queryByRole('button', { name: 'Stop ticket #7' })).toBeNull()
    await waitFor(() => expect(row(7)).toHaveFocus())
  })

  it('speaks of the change, not of an answer, while one is published', async () => {
    const change = { attempt: 1, state: 'approved' } as const
    const { dialog } = await ask(
      (work) => void (work.tickets = [ticket(7, { stage: 'replying', change })]),
    )
    expect(dialog).toHaveAccessibleDescription(/^Nothing more of the change is published\./)
    expect(dialog).toHaveTextContent('What was pushed already')
    expect(dialog).not.toHaveTextContent('saved answer')
  })

  it('opens on "Keep it", so that Return stops nothing', async () => {
    const { rpc, dialog } = await ask()
    expect(within(dialog).getByRole('button', { name: 'Keep it' })).toHaveFocus()
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(rpc.callsTo('work.stop')).toEqual([])
    expect(await stopButton()).toHaveFocus()
  })

  it('does not take the second half of a double click for a yes', async () => {
    const { rpc, dialog } = await ask()
    fireEvent.click(confirm(dialog), { detail: 2 })
    await act(async () => {})
    expect(rpc.callsTo('work.stop')).toEqual([])
    // A key and a screen reader click with no count.
    fireEvent.click(confirm(dialog), { detail: 0 })
    await waitFor(() => expect(rpc.callsTo('work.stop')).toHaveLength(1))
  })

  it('sends one stop for two presses, and stays until it is answered', async () => {
    const { work, rpc, dialog } = await ask()
    const answer = holdStop(work)
    const button = confirm(dialog)
    await userEvent.click(button)
    fireEvent.click(button, { detail: 1 })
    expect(button).toHaveTextContent('Stopping…')
    await userEvent.keyboard('{Escape}')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Keep it' }))
    expect(screen.getByRole('alertdialog')).toBeVisible()
    await act(async () => answer())
    expect(await screen.findByText('The ticket for #7 is stopped.')).toBeVisible()
    expect(rpc.callsTo('work.stop')).toHaveLength(1)
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
  })

  it('sends one stop for a key that is held down', async () => {
    const { rpc, dialog } = await ask()
    rpc.handle('work.stop', () => {
      throw new Error('the database is locked')
    })
    const button = confirm(dialog)
    act(() => button.focus())
    // A browser presses a button again with each repeat of the key, unless that is prevented.
    for (const repeat of [false, true, true, true]) {
      const goes = fireEvent.keyDown(button, { key: 'Enter', repeat })
      if (goes) await act(async () => void fireEvent.click(button, { detail: 0 }))
    }
    expect(rpc.callsTo('work.stop')).toHaveLength(1)
  })

  it('stays open over the second press of the double click that opened it', async () => {
    const { rpc, dialog } = await ask()
    const beside = dialog.parentElement!
    // Nor does it take the keyboard along, which it does unless that is prevented.
    expect(fireEvent.mouseDown(beside, { detail: 2 })).toBe(false)
    expect(dialog).toBeInTheDocument()
    // Within the dialog it selects a word, as anywhere.
    expect(fireEvent.mouseDown(within(dialog).getByRole('heading'), { detail: 2 })).toBe(true)
    fireEvent.mouseDown(beside, { detail: 1 })
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(rpc.callsTo('work.stop')).toEqual([])
  })

  it('says so when the gateway has no such ticket any more', async () => {
    const { work, dialog } = await ask()
    work.tickets = []
    await userEvent.click(confirm(dialog))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      /^The gateway has no such ticket any more\.$/,
    )
  })

  it('says so when the ticket had ended already', async () => {
    const { work, dialog } = await ask()
    Object.assign(work.tickets[0]!, { stage: 'stopped', endedAt: Date.now() })
    await userEvent.click(confirm(dialog))
    expect(await screen.findByText(/had already ended. Nothing was changed/)).toBeVisible()
    expect(screen.queryByText('The ticket for #7 is stopped.')).toBeNull()
  })

  it('offers nothing to stop once the page hears that the ticket ended', async () => {
    const { work, dialog } = await ask()
    move(work.tickets[0]!, 'stopped', { endedAt: Date.now() })
    act(() => work.change('tickets'))
    await waitFor(() => expect(dialog).toHaveTextContent('This ticket has ended'))
    expect(buttons(dialog)).toEqual(['Close'])
    // The button it was opened from is gone: the keyboard goes on at the ticket.
    await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(row(7)).toHaveFocus())
  })

  it('leaves the keyboard at the lists when the ticket leaves the one shown', async () => {
    const { dialog } = await ask(running, '/github?show=working&ticket=t7')
    await userEvent.click(confirm(dialog))
    await waitFor(() => expect(row(7)).toBeNull())
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Tickets' })).toHaveFocus())
  })

  it('says what a stop does to the ticket as it is now', async () => {
    const { work, dialog } = await ask(
      (it) => void (it.tickets = [ticket(7)]),
      '/github?show=answered&ticket=t7',
    )
    expect(dialog).toHaveTextContent('What was posted stays on GitHub.')
    // It goes on into a list the filter leaves out.
    move(work.tickets[0]!, 'running')
    act(() => work.change('tickets'))
    await waitFor(() => expect(dialog).toHaveTextContent('The run in progress is cancelled'))
  })

  it('does not say it worked when the gateway did not confirm it', async () => {
    const { rpc, dialog } = await ask()
    rpc.handle('work.stop', () => {
      throw new Error('Connection closed')
    })
    await userEvent.click(confirm(dialog))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'did not confirm the stop: Connection closed. Check the ticket before you try again.',
    )
    // Never sent again by itself.
    expect(rpc.callsTo('work.stop')).toHaveLength(1)
  })

  it('tells how it ended also when the page was left meanwhile', async () => {
    const { work, dialog } = await ask()
    const answer = holdStop(work)
    await userEvent.click(confirm(dialog))
    act(() => at.go('/elsewhere'))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    await act(async () => answer(new Error('Connection closed')))
    expect(await screen.findByText(/did not confirm the stop: Connection closed/)).toBeVisible()
  })
})

describe('an app that cannot prove it', () => {
  const locked = async () => {
    const page = await open(running, '/github?ticket=t7')
    await screen.findByRole('region', { name: 'Details of #7' })
    const note = await screen.findByRole('note')
    // No button that would be refused, and nothing was tried.
    expect(screen.queryByRole('button', { name: /^Stop ticket/ })).toBeNull()
    expect(page.rpc.callsTo('work.stop')).toEqual([])
    expect(note).toHaveTextContent('This app cannot stop the ticket')
    return note
  }

  const lines = (box: HTMLElement) =>
    [...box.querySelectorAll('p, .wsp-cmd__text, .mac-button')].map((el) =>
      el.textContent!.trim().replaceAll('\u00a0', ' '),
    )
  const FIRST = [
    'This app cannot stop the ticket',
    'The gateway cannot tell this app from an agent’s connection.',
    'Stop the ticket in the web console. Run this on the gateway’s machine and open the link it prints:',
    'agentos console --unlock',
  ]
  const PAIR =
    'Or pair this Mac, if the gateway is on another machine and not behind an SSH tunnel. How to pair a Mac'
  const RUN_IT =
    'Or, if the gateway runs on this Mac, let the app run it: stop the gateway where it was started, then set Run mode to Managed in Settings › Gateway.'
  const SETTINGS = 'Open Settings › Gateway'

  it.each([
    [
      'one that was running already',
      'managed',
      '127.0.0.1',
      null,
      [
        'Or stop the gateway where it was started, then press Restart in Settings › Gateway.',
        SETTINGS,
      ],
    ],
    [
      'one the app started itself',
      'managed',
      '127.0.0.1',
      4242,
      ['Or restart the gateway in Settings › Gateway.', SETTINGS],
    ],
    ['one behind a proxy', 'external', 'agent.example.com', null, [PAIR]],
    // Here or at the other end of a tunnel: neither can be paired with, so it is not offered.
    ['one at an address of this Mac', 'external', 'localhost', null, [RUN_IT, SETTINGS]],
  ] as const)(
    'says why, then the console, then what else helps for %s',
    async (_name, mode, host, pid, rest) => {
      standing('unbound')
      gatewayMode(mode, host)
      gatewayStatus({ pid })
      expect(lines(await locked())).toEqual([...FIRST, ...rest])
    },
  )

  it('leads to the settings of the gateway, or to the pairing guide', async () => {
    standing('unbound')
    gatewayMode('external', 'agent.example.com')
    const guide = within(await locked()).getByRole('link', { name: 'How to pair a Mac' })
    expect(guide).toHaveAttribute(
      'href',
      'https://github.com/use-agent-os/agent-os/blob/main/docs/remote-access.md#paired-devices',
    )
    act(() => gatewayMode('external', '127.0.0.1'))
    await userEvent.click(screen.getByRole('button', { name: SETTINGS }))
    expect(useUi.getState()).toMatchObject({ settingsOpen: true, settingsSection: 'gateway' })
  })

  it('has no such note, and no Stop, on a ticket that ended', async () => {
    standing('unbound')
    await open(
      (work) => void (work.tickets = [ticket(7, { stage: 'stopped', endedAt: Date.now() })]),
      '/github?ticket=t7',
    )
    await screen.findByRole('region', { name: 'Details of #7' })
    expect(screen.queryByRole('note')).toBeNull()
  })

  it('learns it from the refusal when nothing said so before', async () => {
    useOperatorStanding.setState({ known: false, proved: false, via: null })
    gatewayMode('external')
    const { rpc, dialog } = await ask()
    rpc.handle('work.stop', () => {
      throw Object.assign(coded('work.operator_required', 'raw'), { details: { via: 'unbound' } })
    })
    await userEvent.click(confirm(dialog))
    await waitFor(() => expect(dialog).toHaveTextContent('Nothing was stopped.'))
    expect(dialog).toHaveAccessibleName('This app cannot stop the ticket')
    expect(dialog).toHaveTextContent('agentos console --unlock')
    expect(buttons(dialog)).toEqual(['Copy command', 'Open Settings › Gateway', 'Close'])
    // The pressed button is gone; Escape and Tab still reach the dialog.
    expect(dialog).toContainElement(document.activeElement as HTMLElement)
    // One sheet at a time: the dialog makes room for Settings.
    await userEvent.click(within(dialog).getByRole('button', { name: 'Open Settings › Gateway' }))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(useUi.getState().settingsOpen).toBe(true)
  })

  it('offers to reconnect when the refusal names an agent command', async () => {
    const { rpc, dialog } = await ask()
    rpc.handle('work.stop', () => {
      throw Object.assign(coded('work.operator_required', 'raw'), { details: { via: 'window' } })
    })
    await userEvent.click(confirm(dialog))
    await waitFor(() =>
      expect(dialog).toHaveAccessibleName('An agent command was running when the app connected'),
    )
    expect(dialog).not.toHaveTextContent('agentos console --unlock')
    expect(buttons(dialog)).toEqual(['Close', 'Reconnect'])
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reconnect' }))
    expect(rpc.reconnects).toEqual([{ force: true }])
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })
})

describe('a stop without an answer', () => {
  beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }))
  afterEach(() => vi.useRealTimers())
  const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))

  /** The dialog with a stop on its way, and what answers it. */
  async function send() {
    const page = await open(running, '/github?ticket=t7')
    act(() => screen.getByRole('button', { name: 'Stop ticket #7' }).click())
    const dialog = screen.getByRole('alertdialog')
    const answer = holdStop(page.work)
    await act(async () => void fireEvent.click(confirm(dialog), { detail: 1 }))
    return { ...page, dialog, answer }
  }

  it('can be left after ten seconds, and says that it is not confirmed', async () => {
    const { dialog, rpc } = await send()
    await pass(9_000)
    expect(buttons(dialog)).toEqual(['Keep it', 'Stopping…'])
    fireEvent.keyDown(dialog, { key: 'Escape' })
    expect(dialog).toBeInTheDocument()
    await pass(1_500)
    expect(within(dialog).getByRole('status')).toHaveTextContent('Not confirmed yet.')
    // "Keep it" would not be true: the stop is on its way. And it is not sent twice.
    expect(buttons(dialog)).toEqual(['Close', 'Stopping…'])
    fireEvent.click(within(dialog).getByText('Stopping…'), { detail: 1 })
    expect(rpc.callsTo('work.stop')).toHaveLength(1)
    act(() => within(dialog).getByRole('button', { name: 'Close' }).click())
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  it.each([
    ['Escape', (dialog: HTMLElement) => fireEvent.keyDown(dialog, { key: 'Escape' })],
    ['a click beside it', (dialog: HTMLElement) => fireEvent.mouseDown(dialog.parentElement!)],
  ])('is left with %s as well', async (_name, leave) => {
    const { dialog } = await send()
    await pass(10_500)
    act(() => void leave(dialog))
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  it.each([
    ['done', undefined, 'The ticket for #7 is stopped.'],
    [
      'refused',
      coded('work.operator_required', 'raw'),
      '#7: This app cannot stop the ticket. Nothing was stopped.',
    ],
    ['gone', coded('work.not_found', 'raw'), '#7: The gateway has no such ticket any more.'],
    ['lost', new Error('Connection closed'), /^#7: .* did not confirm the stop: Connection closed/],
  ])('is told after closing: %s', async (_name, error, words) => {
    const { dialog, answer } = await send()
    await pass(10_500)
    act(() => within(dialog).getByRole('button', { name: 'Close' }).click())
    await act(async () => answer(error))
    expect(await screen.findByText(words)).toBeInTheDocument()
  })

  it('has the same patience with a second try', async () => {
    const { work, dialog, answer } = await send()
    await pass(10_500)
    await act(async () => answer(new Error('Connection closed')))
    expect(buttons(dialog)).toEqual(['Keep it', 'Stop ticket'])
    holdStop(work)
    await act(async () => void fireEvent.click(confirm(dialog), { detail: 1 }))
    await pass(9_000)
    expect(buttons(dialog)).toEqual(['Keep it', 'Stopping…'])
    await pass(1_500)
    expect(buttons(dialog)).toEqual(['Close', 'Stopping…'])
  })

  it('does not say that the ticket ended before the stop is answered', async () => {
    const { work, dialog, answer } = await send()
    // Its own doing, heard before the answer.
    move(work.tickets[0]!, 'stopped', { endedAt: Date.now() })
    act(() => work.change('tickets'))
    await pass(500)
    expect(dialog).toHaveAccessibleName('Stop the ticket for #7?')
    expect(buttons(dialog)).toEqual(['Keep it', 'Stopping…'])
    await act(async () => answer())
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })
})

describe('an app without a connection', () => {
  it('sends nothing, says why, and can stop once it is back', async () => {
    const { rpc, dialog } = await ask()
    connection(rpc, 'disconnected')
    // At once, without the patience the page has for a short drop.
    expect(within(dialog).getByRole('status')).toHaveTextContent('not connected to the gateway')
    expect(confirm(dialog)).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(confirm(dialog), { detail: 1 })
    await act(async () => {})
    expect(within(dialog).queryByRole('alert')).toBeNull()
    expect(rpc.callsTo('work.stop')).toEqual([])

    connection(rpc, 'connected')
    expect(confirm(dialog)).not.toHaveAttribute('aria-disabled')
    // The press that came to nothing is not made up for.
    expect(rpc.callsTo('work.stop')).toEqual([])
    await userEvent.click(confirm(dialog))
    expect(await screen.findByText('The ticket for #7 is stopped.')).toBeVisible()
  })
})

it('stops nothing for a ticket that ended before anybody asked', async () => {
  await open((work) => void (work.tickets = [ticket(7, { stage: 'stopped', endedAt: 1 })]))
  await waitFor(() => expect(area('tickets')).toContainElement(row(7)))
  await userEvent.click(row(7)!)
  await screen.findByRole('region', { name: 'Details of #7' })
  expect(screen.queryByRole('button', { name: 'Stop ticket #7' })).toBeNull()
})
