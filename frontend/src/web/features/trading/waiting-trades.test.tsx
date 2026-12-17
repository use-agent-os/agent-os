// A trade order parked for the owner, outside the Trading page: above the
// composer of the chat that placed it, and in the Inbox. Approved and
// rejected on a paired browser; only named on any other connection.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import '@/test/web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { needsYouSessions } from '@/lib/needs-you'
import { useWaitingTrades, waitingDecisions } from '@/lib/waiting-trades'
import type { FakeRpc } from '@/test/fake-rpc'
import { chatRpc, KEY, openChat, resetChatState } from '@/test/web-chat'
import { renderShell, shellRpc } from '@/test/web-shell'
import { order } from '@/test/web-trading'
import type { Order } from '@/views/trading/types'
import { reloadBalancePrivacy } from './safety'

const waiting = (over: Partial<Order> = {}): Order =>
  order({
    orderId: 'w1',
    status: 'awaiting_approval',
    initiator: 'agent',
    sessionKey: KEY,
    amountIn: '0.35',
    expectedOut: '145.5',
    minOut: '144.7',
    receivedOut: null,
    txHash: null,
    valueUsd: 488.89,
    priceImpactPct: 2.65,
    expiresAt: Date.now() + 15 * 60_000,
    approval: { digest: 'd-w1' },
    ...over,
  })

function pair(via: 'device_session' | 'device' | null) {
  useDeviceGate.setState({ required: via !== null, enroll: false, sessionNotSent: false, via })
}

const withOrders = (rpc: FakeRpc, orders: Order[]) => rpc.handle('trading.orders.list', { orders })
const card = () => screen.findByTestId('trade-order-card', {}, { timeout: 5000 })

beforeEach(() => {
  resetChatState()
  reloadBalancePrivacy()
  pair('device_session')
})
afterEach(() => {
  useDeviceGate.setState({ ...NO_DEVICE_GATE })
  useWaitingTrades.setState({ items: [] })
})

describe('waitingDecisions', () => {
  it('keeps what waits, one per multisend, oldest first', () => {
    const items = waitingDecisions([
      waiting({ orderId: 'late', createdAt: 30 }),
      waiting({ orderId: 'b2', batchId: 'b', createdAt: 21 }),
      waiting({ orderId: 'b1', batchId: 'b', createdAt: 20 }),
      waiting({ orderId: 'done', status: 'confirmed', createdAt: 1 }),
    ])
    expect(items.map((o) => o.orderId)).toEqual(['b1', 'late'])
  })

  it('marks the chat that placed it as needing you', () => {
    expect([...needsYouSessions([], [], [waiting(), waiting({ sessionKey: null })])]).toEqual([KEY])
  })
})

describe('above the composer', () => {
  it('shows the order and approves it with the digest it was drawn with', async () => {
    const rpc = withOrders(chatRpc(), [waiting()]).handle('trading.orders.approve', {})
    await openChat(rpc)
    const shown = await card()
    expect(shown).toHaveTextContent(/Swap/)
    expect(shown).toHaveTextContent('$488.89')
    expect(shown).toHaveTextContent(/0\.35.*USDC.*est\..*145\.5.*ETH/)
    expect(shown).toHaveTextContent(/At least\s*144\.7/)
    expect(shown).toHaveTextContent(/Expires in 1[45]:\d\d/)
    expect(rpc.callsTo('trading.orders.list')[0]).toEqual({
      status: 'awaiting_approval',
      limit: 500,
    })

    rpc.handle('trading.orders.list', { orders: [] })
    fireEvent.click(within(shown).getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.orders.approve')).toEqual([
        { orderId: 'w1', approvalDigest: 'd-w1' },
      ]),
    )
    // Signed, as on the Trading page; and the card leaves once it is decided.
    expect(rpc.signedCalls).toEqual(['trading.orders.approve'])
    await waitFor(() => expect(screen.queryByTestId('trade-order-card')).toBeNull())
  })

  it('rejects without a signature', async () => {
    const rpc = withOrders(chatRpc(), [waiting()]).handle('trading.orders.reject', {})
    await openChat(rpc)
    fireEvent.click(within(await card()).getByRole('button', { name: 'Reject' }))
    await waitFor(() => expect(rpc.callsTo('trading.orders.reject')).toEqual([{ orderId: 'w1' }]))
    expect(rpc.signedCalls).toEqual([])
  })

  it('appears when the engine says an order waits', async () => {
    const rpc = withOrders(chatRpc(), [])
    await openChat(rpc)
    await waitFor(() => expect(rpc.listenerCount('trading.approval.requested')).toBe(1))
    expect(screen.queryByTestId('trade-order-card')).toBeNull()
    withOrders(rpc, [waiting()])
    act(() => rpc.emit('trading.approval.requested', { order: waiting() }))
    expect(await card()).toBeInTheDocument()
  })

  it('leaves an order another chat placed to the Inbox', async () => {
    await openChat(withOrders(chatRpc(), [waiting({ sessionKey: 'agent:main:webchat:other' })]))
    await waitFor(() => expect(useWaitingTrades.getState().items).toHaveLength(1))
    expect(screen.queryByTestId('trade-order-card')).toBeNull()
  })

  it.each([null, 'device'] as const)('only says where to decide (via %s)', async (via) => {
    pair(via)
    await openChat(withOrders(chatRpc(), [waiting()]))
    const shown = await card()
    expect(shown).toHaveTextContent(/in the desktop app/)
    expect(within(shown).queryByRole('button')).toBeNull()
  })

  it('offers no decision on an order whose time is up', async () => {
    await openChat(withOrders(chatRpc(), [waiting({ expiresAt: Date.now() - 1000 })]))
    const shown = await card()
    expect(shown).toHaveTextContent('Expired')
    expect(within(shown).queryByRole('button')).toBeNull()
  })

  it('shows a send’s recipient whole, and a multisend as one decision', async () => {
    const to = `0x${'ab'.repeat(20)}`
    const leg = (orderId: string) =>
      waiting({
        orderId,
        kind: 'send',
        batchId: 'b1',
        approval: { digest: null, legCount: 2, total: '70', totalUsd: 70 },
      })
    const one = waiting({ orderId: 's1', kind: 'send', recipient: to, createdAt: 1 })
    await openChat(withOrders(chatRpc(), [leg('l1'), leg('l2'), one]))
    const cards = await screen.findAllByTestId('trade-order-card', {}, { timeout: 5000 })
    const [single, batch, ...rest] = cards
    expect(rest).toEqual([])
    expect(single).toHaveTextContent(to)
    expect(batch).toHaveTextContent('$70.00')
    expect(within(batch!).getByRole('button', { name: 'Approve all 2' })).toBeInTheDocument()
  })

  it('stays quiet on a gateway whose engine is off', async () => {
    const rpc = chatRpc().handle('trading.orders.list', () => {
      throw new Error('Trading is disabled in config')
    })
    await openChat(rpc)
    await waitFor(() => expect(rpc.callsTo('trading.orders.list')).toHaveLength(1))
    expect(screen.queryByTestId('trade-order-card')).toBeNull()
  })
})

describe('in the Inbox', () => {
  it('lists an order from any chat, with a way to it', async () => {
    const rpc = withOrders(shellRpc(), [waiting()]).handle('trading.orders.approve', {})
    renderShell('/inbox', rpc)
    const row = await screen.findByRole('article', { name: 'Trade: Swap' }, { timeout: 5000 })
    expect(row).toHaveTextContent('0.35 USDC → ETH')
    expect(within(row).getByRole('link', { name: /Open session/ })).toHaveAttribute(
      'href',
      expect.stringContaining('/chat/main/webchat/t1'),
    )
    fireEvent.click(within(row).getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(rpc.signedCalls).toEqual(['trading.orders.approve']))
  })
})
