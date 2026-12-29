// A new connection and another gateway: what the shared reading of GitHub work leaves
// to the app around it.
import { onlineManager } from '@tanstack/react-query'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { patchKey } from '@/lib/github/use-review'
import { WORK_KEYS } from '@/lib/github/use-work'
import { change } from '@/test/github-change'
import { coded, event, FakeWork, status, ticket } from '@/test/github-work'
import { GITHUB_STATUS_KEY, GITHUB_WORK_KEYS } from '~/app/gateway-cache'
import {
  area,
  at,
  connection,
  gatewayStatus,
  type GatewayRpc,
  listed,
  METHODS,
  open,
  resetStores,
  row,
  source,
} from './test-utils'

const A = 'http://127.0.0.1:18791'
const B = 'https://gateway.example.com'

beforeEach(() => {
  resetStores()
  vi.useFakeTimers({ shouldAdvanceTime: true })
})
afterEach(() => vi.useRealTimers())

const pass = (ms = 50) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))
const hello = (rpc: GatewayRpc) => act(() => rpc.emit('_hello', {}))
const reads = (rpc: GatewayRpc) => ({
  status: rpc.callsTo('work.status').length,
  tickets: rpc.callsTo('work.tickets').length,
  events: rpc.callsTo('work.events').length,
})

/** The app goes to *url*: the address changes, the old socket closes, nobody answers yet. */
function leaveFor(rpc: GatewayRpc, url: string) {
  gatewayStatus({ url })
  connection(rpc, 'disconnected')
}

describe('a new connection to the same gateway', () => {
  it('reads everything again, and keeps what was there meanwhile', async () => {
    const { work, rpc } = await open((it) => void (it.tickets = [ticket(7)]))
    const before = reads(rpc)
    connection(rpc, 'disconnected')
    // Missed: no event reaches an app without a connection.
    work.tickets.push(ticket(8, { stage: 'needs_you', stageReason: 'interrupted' }))
    work.events = [event(1)]
    await pass()
    expect(listed()).toEqual(['t7'])
    connection(rpc, 'connected')
    hello(rpc)
    await pass()
    expect(area('needs')).toContainElement(row(8))
    expect(area('decisions')).toHaveTextContent('Comment 1')
    expect(reads(rpc)).toEqual({
      status: before.status + 1,
      tickets: before.tickets + 6,
      events: before.events + 1,
    })
  })

  it('leaves an open dialog and the opened ticket alone', async () => {
    const { rpc } = await open(
      (it) => void (it.tickets = [ticket(7, { stage: 'running' })]),
      '/github?ticket=t7',
    )
    act(() => screen.getByRole('button', { name: 'Stop ticket #7' }).click())
    connection(rpc, 'disconnected')
    connection(rpc, 'connected')
    hello(rpc)
    await pass()
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    expect(at.path).toBe('/github?ticket=t7')
  })

  it('keeps nothing for later that was read before it, while the page is closed', async () => {
    const { rpc, queryClient } = await open((it) => void (it.tickets = [ticket(7)]))
    act(() => at.go('/elsewhere'))
    await pass()
    const before = reads(rpc)
    queryClient.setQueryData(['github-work-patch', 't7'], 'lines')
    hello(rpc)
    await pass()
    expect(reads(rpc)).toEqual(before)
    const all = GITHUB_WORK_KEYS.flatMap((queryKey) =>
      queryClient.getQueryCache().findAll({ queryKey }),
    )
    expect(all.length).toBeGreaterThan(7)
    expect(all.every((query) => query.state.data === undefined)).toBe(true)
  })

  it('leaves the keyboard where it is, and older rows that were loaded', async () => {
    const { rpc } = await open(
      (it) => void (it.tickets = Array.from({ length: 25 }, (_, i) => ticket(i + 1))),
      '/github?ticket=t25',
    )
    act(() => screen.getByRole('button', { name: 'Show older: Answered' }).click())
    await waitFor(() => expect(listed()).toHaveLength(25))
    const stop = screen.getByRole('button', { name: 'Stop ticket #25' })
    act(() => stop.focus())
    connection(rpc, 'disconnected')
    await pass(1_000)
    connection(rpc, 'connected')
    hello(rpc)
    await pass()
    expect(stop).toHaveFocus()
    expect(stop).not.toHaveAttribute('aria-disabled')
    expect(listed()).toHaveLength(25)
    expect(at.path).toBe('/github?ticket=t25')
  })

  it.each([
    ['learned its account meanwhile', { accountLogin: null }, {}],
    ['spells the repository in another way', {}, { repo: 'Acme/Site' }],
  ])('takes a gateway for the same one that %s', async (_name, first, then) => {
    const { work, rpc } = await open((it) => {
      it.status = status(first)
      it.tickets = [ticket(7)]
    }, '/github?ticket=t7')
    connection(rpc, 'disconnected')
    work.status = status(then)
    connection(rpc, 'connected')
    hello(rpc)
    await pass()
    expect(at.path).toBe('/github?ticket=t7')
  })
})

describe('another gateway at the same address, as at the end of an SSH tunnel', () => {
  /** The connection drops, and *second* is behind the address when it comes back. */
  async function swap(rpc: GatewayRpc, prepare: (second: FakeWork) => void) {
    connection(rpc, 'disconnected')
    await pass(4_000)
    const second = new FakeWork(rpc)
    second.status = status({ repo: 'other/place' })
    prepare(second)
    return second
  }
  const back = async (rpc: GatewayRpc) => {
    connection(rpc, 'connected')
    hello(rpc)
    await pass()
  }

  it('shows nothing of the last one as current before the new one answered', async () => {
    const { rpc } = await open((it) => {
      it.tickets = [ticket(7, { stage: 'running', title: 'Of the first gateway' })]
      it.events = [event(1, { excerpt: 'Said on the first' })]
    }, '/github?ticket=t7')
    let answer = () => {}
    await swap(rpc, (second) => {
      second.tickets = [ticket(9, { repo: 'other/place', title: 'Of the second gateway' })]
      const real = rpc.handlers.get('work.status')!
      rpc.handle('work.status', async (params: Record<string, unknown>) => {
        await new Promise<void>((done) => (answer = done))
        return real(params)
      })
    })
    const before = reads(rpc)
    await back(rpc)
    expect(source()).toHaveTextContent('Last known: acme/site')
    expect(screen.queryByText('Nothing needs you')).toBeNull()
    const stop = screen.getByRole('button', { name: 'Stop ticket #7' })
    expect(stop).toHaveAttribute('aria-disabled', 'true')
    expect(stop).toHaveAccessibleDescription(/once the gateway has answered/)
    // Nothing else is asked before it is known whom.
    expect(reads(rpc)).toEqual({ ...before, status: before.status + 1 })

    await act(async () => answer())
    await waitFor(() => expect(listed()).toEqual(['t9']))
    expect(source()).toHaveTextContent('Reading other/place')
    expect(document.body).not.toHaveTextContent(/the first|acme\/site/)
    expect(at.path).toBe('/github')
  })

  it('lists all tickets of the new one, however old they are', async () => {
    const { rpc } = await open(
      (it) => void (it.tickets = Array.from({ length: 25 }, (_, i) => ticket(i + 1001))),
    )
    await waitFor(() => expect(listed()).toHaveLength(20))
    await swap(rpc, (second) => {
      second.tickets = Array.from({ length: 6 }, (_, i) => ticket(i + 1, { repo: 'other/place' }))
    })
    await back(rpc)
    await waitFor(() => expect(listed()).toEqual(['t6', 't5', 't4', 't3', 't2', 't1']))
  })

  it('sends it no stop for a ticket of the last one', async () => {
    const { rpc } = await open(
      (it) => void (it.tickets = [ticket(7, { stage: 'running' })]),
      '/github?ticket=t7',
    )
    act(() => screen.getByRole('button', { name: 'Stop ticket #7' }).click())
    let answer = () => {}
    await swap(rpc, () => {
      const real = rpc.handlers.get('work.status')!
      rpc.handle('work.status', async (params: Record<string, unknown>) => {
        await new Promise<void>((done) => (answer = done))
        return real(params)
      })
    })
    await back(rpc)
    const dialog = screen.getByRole('alertdialog')
    expect(within(dialog).getByRole('status')).toHaveTextContent('once the gateway has answered')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop ticket' }), { detail: 1 })
    await act(async () => answer())
    await pass()
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(rpc.callsTo('work.stop')).toEqual([])
  })

  it('knows it by the account as well', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]), '/github?ticket=t7')
    await swap(rpc, (second) => void (second.status = status({ accountLogin: 'other-bot' })))
    await back(rpc)
    expect(at.path).toBe('/github')
    expect(listed()).toEqual([])
  })

  it('does not wait for the internet to ask a gateway on this machine', async () => {
    const { rpc } = await open(
      (it) => void (it.tickets = [ticket(7, { stage: 'running' })]),
      '/github?ticket=t7',
    )
    connection(rpc, 'disconnected')
    act(() => onlineManager.setOnline(false))
    try {
      await back(rpc)
      expect(source()).toHaveTextContent('Reading acme/site')
      act(() => screen.getByRole('button', { name: 'Stop ticket #7' }).click())
      const dialog = screen.getByRole('alertdialog')
      await act(async () =>
        fireEvent.click(within(dialog).getByRole('button', { name: 'Stop ticket' }), { detail: 1 }),
      )
      expect(rpc.callsTo('work.stop')).toEqual([{ ticketId: 't7' }])
    } finally {
      act(() => onlineManager.setOnline(true))
    }
  })

  it('knows the answer also after the page was closed for longer than answers are kept', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]))
    connection(rpc, 'disconnected')
    rpc.handle('work.status', () => {
      throw coded('INTERNAL', 'the database is locked')
    })
    await back(rpc)
    act(() => at.go('/elsewhere'))
    await pass(6 * 60_000)
    rpc.handle('work.status', () => status())
    act(() => at.go('/github?ticket=t7'))
    await pass(1_000)
    expect(source()).toHaveTextContent('Reading acme/site')
    expect(screen.getByRole('button', { name: 'Stop ticket #7' })).not.toHaveAttribute(
      'aria-disabled',
    )
  })

  it('starts over with the next hello, whatever became of the last question', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]))
    connection(rpc, 'disconnected')
    rpc.handle('work.status', () => new Promise(() => {}))
    await back(rpc)
    expect(source()).toHaveTextContent('Last known: acme/site')
    // The page is closed at the next one, so everything is dropped and nothing is checked.
    act(() => at.go('/elsewhere'))
    connection(rpc, 'disconnected')
    await back(rpc)
    rpc.handle('work.status', () => status())
    act(() => at.go('/github?ticket=t7'))
    await pass(1_000)
    expect(source()).toHaveTextContent('Reading acme/site')
  })

  it('offers to try again when no answer comes, and stops nothing until one does', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]), '/github?ticket=t7')
    connection(rpc, 'disconnected')
    rpc.handle('work.status', () => new Promise(() => {}))
    await back(rpc)
    await pass(9_000)
    expect(screen.queryByRole('alert')).toBeNull()
    await pass(1_500)
    expect(screen.getByRole('alert')).toHaveTextContent('has not answered since the app connected')
    const locked = () => screen.getByRole('button', { name: 'Stop ticket #7' })
    expect(locked()).toHaveAttribute('aria-disabled', 'true')
    await pass(20 * 60_000)
    expect(locked()).toHaveAttribute('aria-disabled', 'true')
    // Asked once more, though the first question is still open.
    rpc.handle('work.status', () => status())
    act(() => screen.getByRole('button', { name: 'Try again' }).click())
    await pass()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(source()).toHaveTextContent('Reading acme/site')
    expect(locked()).not.toHaveAttribute('aria-disabled')
  })

  it('asks once more also where there was no answer yet, and keeps the keyboard', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]))
    rpc.handle('work.status', () => {
      throw coded('INTERNAL', 'the database is locked')
    })
    await back(rpc)
    // The page is closed for longer than answers are kept, and the next read hangs.
    act(() => at.go('/elsewhere'))
    await pass(6 * 60_000)
    rpc.handle('work.status', () => new Promise(() => {}))
    act(() => at.go('/github'))
    await pass(10_500)
    const strip = screen.getByRole('alert')
    // Nothing is shown, so nothing is said about it.
    expect(strip).not.toHaveTextContent('What is shown')
    rpc.handle('work.status', () => status())
    const again = within(strip).getByRole('button', { name: 'Try again' })
    act(() => again.focus())
    act(() => again.click())
    await pass()
    expect(source()).toHaveTextContent('Reading acme/site')
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByRole('heading', { name: 'GitHub', level: 1 })).toHaveFocus()
  })

  it('takes no other answer for the one it waits for', async () => {
    const { rpc, work } = await open((it) => void (it.tickets = [ticket(7)]), '/github?ticket=t7')
    rpc.handle('work.status', () => new Promise(() => {}))
    await back(rpc)
    act(() => work.change('tickets', 'events'))
    await pass(500)
    expect(source()).toHaveTextContent('Last known: acme/site')
    expect(screen.getByRole('button', { name: 'Stop ticket #7' })).toHaveAttribute('aria-disabled')
  })

  it('counts the ten seconds from the connection, not from the loss of it', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]))
    rpc.handle('work.status', () => new Promise(() => {}))
    await back(rpc)
    connection(rpc, 'disconnected')
    await pass(15_000)
    expect(screen.queryByText(/has not answered since/)).toBeNull()
  })

  it('keeps asking who it is when the first answer fails', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]), '/github?ticket=t7')
    await swap(rpc, (second) => {
      second.tickets = [ticket(9, { repo: 'other/place' })]
      rpc.handle('work.status', () => {
        throw coded('INTERNAL', 'the database is locked')
      })
    })
    await back(rpc)
    expect(source()).toHaveTextContent('Last known: acme/site')
    expect(listed()).toEqual(['t7'])
    rpc.handle('work.status', () => status({ repo: 'other/place' }))
    act(() => screen.getByRole('button', { name: 'Try again' }).click())
    await waitFor(() => expect(listed()).toEqual(['t9']))
  })
})

describe('two gateways, one after the other', () => {
  it('shows nothing of the first one once the app left it, and then only the second', async () => {
    const { rpc } = await open((it) => {
      it.tickets = [ticket(7, { stage: 'running', title: 'Of the first gateway' })]
      it.events = [event(1, { excerpt: 'Said on the first' })]
    }, '/github?ticket=t7')
    act(() => screen.getByRole('button', { name: 'Stop ticket #7' }).click())
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    const before = reads(rpc)

    leaveFor(rpc, B)
    await pass()
    // The dialog, too: its button would stop the ticket of that name over there.
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(document.body).not.toHaveTextContent(/the first|acme\/site/)
    expect(listed()).toEqual([])
    expect(at.path).toBe('/github')
    expect(reads(rpc)).toEqual(before)

    const second = new FakeWork(rpc)
    second.status = status({ repo: 'other/place' })
    second.tickets = [ticket(9, { repo: 'other/place', title: 'Of the second gateway' })]
    connection(rpc, 'connected')
    hello(rpc)
    await waitFor(() => expect(listed()).toEqual(['t9']))
    expect(source()).toHaveTextContent('other/place')
    expect(document.body).not.toHaveTextContent(/the first|acme\/site/)
    expect(rpc.callsTo('work.stop')).toEqual([])
  })

  it('drops the answers of the first one also while the page is closed', async () => {
    const { rpc, queryClient } = await open((it) => void (it.tickets = [ticket(7)]))
    act(() => at.go('/elsewhere'))
    await pass()
    queryClient.setQueryData(['github-work-patch', 't7'], 'lines')
    leaveFor(rpc, B)
    await pass()
    for (const queryKey of GITHUB_WORK_KEYS)
      for (const query of queryClient.getQueryCache().findAll({ queryKey }))
        expect(query.state.data).toBeUndefined()
  })

  it('asks a second one that is older for nothing', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]))
    leaveFor(rpc, B)
    await pass()
    rpc.calls = []
    rpc.methods = ['sessions.list']
    connection(rpc, 'connected')
    hello(rpc)
    await pass(5_000)
    expect(screen.getByText('Not available on this gateway')).toBeVisible()
    expect(rpc.asked).toEqual([])
  })

  it('takes a gateway that was stopped and started again for the same one', async () => {
    const { rpc } = await open((it) => void (it.tickets = [ticket(7)]), '/github?ticket=t7')
    act(() => gatewayStatus({ state: 'stopped', url: null }))
    connection(rpc, 'disconnected')
    expect(screen.getByText('Gateway off')).toBeVisible()
    act(() => gatewayStatus({ url: A }))
    connection(rpc, 'connected')
    hello(rpc)
    await waitFor(() => expect(listed()).toEqual(['t7']))
    expect(at.path).toBe('/github?ticket=t7')
  })

  it('follows a gateway that gained GitHub work with an update', async () => {
    const { rpc } = await open()
    connection(rpc, 'disconnected')
    rpc.methods = ['sessions.list']
    connection(rpc, 'connected')
    hello(rpc)
    expect(await screen.findByText('Not available on this gateway')).toBeVisible()
    connection(rpc, 'disconnected')
    rpc.methods = METHODS
    connection(rpc, 'connected')
    hello(rpc)
    expect(await screen.findByRole('heading', { name: 'Tickets' })).toBeVisible()
  })
})

it('names the same keys as the shared code reads by', () => {
  const version = change()
  const keys = [...Object.values(WORK_KEYS), patchKey(version, version.files![0]!)]
  const roots = keys.map((key) => key[0])
  expect([...new Set(roots)].sort()).toEqual(GITHUB_WORK_KEYS.map(([root]) => root).sort())
  expect(GITHUB_STATUS_KEY).toEqual(WORK_KEYS.source)
})

it('keeps the filter of the page while the gateway stays the same', async () => {
  await open((it) => void (it.tickets = [ticket(7), ticket(8, { stage: 'running' })]))
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
  await user.click(within(area('tickets')!).getByRole('radio', { name: 'Working' }))
  await waitFor(() => expect(listed()).toEqual(['t8']))
  act(() => gatewayStatus({ url: A, detail: 'still there' }))
  await pass()
  expect(at.path).toBe('/github?show=working')
})
