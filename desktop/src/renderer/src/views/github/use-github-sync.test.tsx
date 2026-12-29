// A new connection and another gateway: what the shared reading of GitHub work leaves
// to the app around it.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { patchKey } from '@/lib/github/use-review'
import { WORK_KEYS } from '@/lib/github/use-work'
import { change } from '@/test/github-change'
import { event, FakeWork, status, ticket } from '@/test/github-work'
import { GITHUB_WORK_KEYS } from '~/app/gateway-cache'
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

  it('also marks what was read as old while the page is closed', async () => {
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
    expect(all.every((query) => query.state.isInvalidated)).toBe(true)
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
