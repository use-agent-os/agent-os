// Anything the trading engine holds for the owner, outside the Trading page:
// above the composer of the chat that asked, and in the Inbox. Approved and
// rejected on a paired browser; only named on any other connection.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import '@/test/web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { needsYouSessions } from '@/lib/needs-you'
import { useTradeApprovals, type TradeApproval } from '@/lib/trade-approvals'
import type { FakeRpc } from '@/test/fake-rpc'
import { answersFree, renderWeb } from '@/test/render-web'
import { chatRpc, KEY, openChat, resetChatState } from '@/test/web-chat'
import { renderShell, shellRpc } from '@/test/web-shell'
import { bracket, lpAddOrder, mandate, order, tradeApproval, trigger } from '@/test/web-trading'
import type { Order } from '@/views/trading/types'
import { TradeApprovalCard } from './TradeApprovalCard'
import { reloadBalancePrivacy } from './safety'
import { DECISIONS } from './writes'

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

const LIST = 'trading.approvals.list'
const withApprovals = (rpc: FakeRpc, approvals: TradeApproval[]) =>
  rpc.handle(LIST, { approvals, count: approvals.length })
const withOrders = (rpc: FakeRpc, orders: Order[]) =>
  withApprovals(
    rpc,
    orders.map((o) => tradeApproval('order', o)),
  )

/** What an agent's proposal of each standing order carries while it waits. */
const proposed = (digest: string) => ({
  status: 'awaiting_approval' as const,
  initiator: 'agent' as const,
  sessionKey: KEY,
  expiresAt: new Date(Date.now() + 23 * 3_600_000).toISOString(),
  approval: { digest },
})
const AUTOMATIONS = {
  dca: {
    approval: tradeApproval('dca', mandate(proposed('d-dca'))),
    title: 'DCA plan',
    terms: [/Weekly ETH/, /Runs every week/, /Each buy\s*\$50\.00/, /Total cap\s*\$500\.00/],
    params: { mandateId: 'dca_1' },
  },
  trigger: {
    approval: tradeApproval('trigger', trigger(proposed('d-trg'))),
    title: 'Price trigger',
    terms: [/under \$3,000/, /sell 100 % of ETH/, /Once approved\s*Trades without asking again/],
    params: { triggerId: 'trg_1' },
  },
  bracket: {
    approval: tradeApproval('bracket', bracket(proposed('d-brk'))),
    title: 'Bracket',
    terms: [/Take profit over \$4,000 · stop under \$2,800/, /Would move\s*\$4,800\.00/],
    params: { bracketId: 'brk_1' },
  },
}
const card = () => screen.findByTestId('trade-approval-card', {}, { timeout: 5000 })

beforeEach(() => {
  resetChatState()
  reloadBalancePrivacy()
  pair('device_session')
})
afterEach(() => {
  useDeviceGate.setState({ ...NO_DEVICE_GATE })
  useTradeApprovals.setState({ items: [] })
})

describe('needs you', () => {
  it('marks the chat whose agent asked, whatever it asked for', () => {
    const other = tradeApproval('dca', mandate({ ...proposed('x'), sessionKey: 'other' }))
    const none = tradeApproval('order', waiting({ sessionKey: null }))
    expect([...needsYouSessions([], [], [tradeApproval('order', waiting()), other, none])]).toEqual(
      [KEY, 'other'],
    )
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
    expect(rpc.callsTo(LIST)[0]).toEqual({})

    withApprovals(rpc, [])
    await answersFree()
    fireEvent.click(within(shown).getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.orders.approve')).toEqual([
        { orderId: 'w1', approvalDigest: 'd-w1' },
      ]),
    )
    // Signed, as on the Trading page; and the card leaves once it is decided.
    expect(rpc.signedCalls).toEqual(['trading.orders.approve'])
    await waitFor(() => expect(screen.queryByTestId('trade-approval-card')).toBeNull())
  })

  it.each(Object.keys(AUTOMATIONS) as (keyof typeof AUTOMATIONS)[])(
    'shows a proposed %s with its terms, and approves or rejects it',
    async (kind) => {
      const { approval, title, terms, params } = AUTOMATIONS[kind]
      const { approve, reject } = DECISIONS[kind]
      const rpc = withApprovals(chatRpc(), [approval]).handle(approve, {}).handle(reject, {})
      await openChat(rpc)
      const shown = await card()
      expect(shown).toHaveAccessibleName(title)
      for (const term of terms) expect(shown).toHaveTextContent(term)
      // A day to decide: a time, not a countdown of 1,380 minutes.
      expect(shown).toHaveTextContent(/Decide by/)
      await answersFree()
      fireEvent.click(within(shown).getByRole('button', { name: 'Approve' }))
      await waitFor(() =>
        expect(rpc.callsTo(approve)).toEqual([{ ...params, approvalDigest: approval.digest }]),
      )
      expect(rpc.signedCalls).toEqual([approve])
      const refuse = await within(shown).findByRole('button', { name: 'Reject' })
      await answersFree()
      fireEvent.click(refuse)
      await waitFor(() => expect(rpc.callsTo(reject)).toEqual([params]))
    },
  )

  it('shows added liquidity by what it deposits, never by the raw liquidity', async () => {
    const lp = lpAddOrder({ sessionKey: KEY, expiresAt: Date.now() + 60_000 })
    await openChat(withOrders(chatRpc(), [lp]))
    const shown = await card()
    expect(shown).toHaveAccessibleName('Add liquidity')
    expect(shown).toHaveTextContent('WETH / USDC · 1% · New position')
    expect(shown).toHaveTextContent(/Deposits\s*0\.01 WETH \+ 25 USDC/)
    expect(shown).toHaveTextContent(/At most\s*0\.0101 WETH \+ 25\.25 USDC/)
    expect(shown).toHaveTextContent(/Range\s*2,000\.00 to 3,000\.00 USDC per WETH/)
    expect(shown).toHaveTextContent(/Also allows\s*USDC/)
    expect(shown).not.toHaveTextContent('0.0000281')
    expect(within(shown).getByRole('button', { name: 'Approve' })).toBeInTheDocument()
  })

  it('names a kind it does not know, without a button that could not work', async () => {
    const later = { ...AUTOMATIONS.dca.approval, kind: 'grid' } as unknown as TradeApproval
    await openChat(withApprovals(chatRpc(), [later]))
    const shown = await card()
    expect(shown).toHaveTextContent('grid')
    expect(within(shown).queryByRole('button')).toBeNull()
  })

  it('appears when an agent proposes an automation', async () => {
    const rpc = withApprovals(chatRpc(), [])
    await openChat(rpc)
    await waitFor(() => expect(rpc.callsTo(LIST)).toHaveLength(1))
    withApprovals(rpc, [AUTOMATIONS.dca.approval])
    act(() => rpc.emit('trading.changed', { reason: 'dca', mandateId: 'dca_1' }))
    expect(await card()).toHaveAccessibleName('DCA plan')
  })

  it('rejects without a signature', async () => {
    const rpc = withOrders(chatRpc(), [waiting()]).handle('trading.orders.reject', {})
    await openChat(rpc)
    const shown = await card()
    // At once it is not taken: the card has just come.
    fireEvent.click(within(shown).getByRole('button', { name: 'Reject' }))
    await answersFree()
    expect(rpc.callsTo('trading.orders.reject')).toEqual([])
    fireEvent.click(within(shown).getByRole('button', { name: 'Reject' }))
    await waitFor(() => expect(rpc.callsTo('trading.orders.reject')).toEqual([{ orderId: 'w1' }]))
    expect(rpc.signedCalls).toEqual([])
  })

  it('appears when the engine says an order waits', async () => {
    const rpc = withOrders(chatRpc(), [])
    await openChat(rpc)
    await waitFor(() => expect(rpc.listenerCount('trading.approval.requested')).toBe(1))
    expect(screen.queryByTestId('trade-approval-card')).toBeNull()
    withOrders(rpc, [waiting()])
    act(() => rpc.emit('trading.approval.requested', { order: waiting() }))
    expect(await card()).toBeInTheDocument()
  })

  it('leaves an order another chat placed to the Inbox', async () => {
    await openChat(withOrders(chatRpc(), [waiting({ sessionKey: 'agent:main:webchat:other' })]))
    await waitFor(() => expect(useTradeApprovals.getState().items).toHaveLength(1))
    expect(screen.queryByTestId('trade-approval-card')).toBeNull()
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
    await openChat(withOrders(chatRpc(), [one, leg('l1')]))
    const cards = await screen.findAllByTestId('trade-approval-card', {}, { timeout: 5000 })
    const [single, batch, ...rest] = cards
    expect(rest).toEqual([])
    expect(single).toHaveTextContent(to)
    expect(batch).toHaveTextContent('$70.00')
    expect(within(batch!).getByRole('button', { name: 'Approve all 2' })).toBeInTheDocument()
  })

  it('stays quiet on a gateway whose engine is off', async () => {
    const rpc = chatRpc().handle(LIST, () => {
      throw new Error('Trading is disabled in config')
    })
    await openChat(rpc)
    await waitFor(() => expect(rpc.callsTo(LIST)).toHaveLength(1))
    expect(screen.queryByTestId('trade-approval-card')).toBeNull()
  })
})

describe('the head of its card', () => {
  const orderOf = (kind: Order['kind']) => tradeApproval('order', waiting({ kind }))
  const alert = tradeApproval('trigger', trigger({ ...proposed('d'), kind: 'alert' }))
  it.each<[string, TradeApproval, string]>([
    ['swap', orderOf('swap'), 'wants to swap tokens'],
    ['bridge', orderOf('bridge'), 'wants to bridge tokens to another chain'],
    ['send', orderOf('send'), 'wants to send tokens'],
    ['revoke', orderOf('revoke'), 'wants to revoke a token approval'],
    ['lp_add', orderOf('lp_add'), 'wants to add liquidity'],
    ['lp_remove', orderOf('lp_remove'), 'wants to remove liquidity'],
    ['lp_collect', orderOf('lp_collect'), 'wants to collect liquidity fees'],
    ['an unknown order', orderOf('mint' as Order['kind']), 'asks for a decision'],
    ['dca', AUTOMATIONS.dca.approval, 'wants to start a DCA plan'],
    ['trigger', AUTOMATIONS.trigger.approval, 'wants to set a price trigger'],
    ['alert', alert, 'wants to set a price alert'],
    ['bracket', AUTOMATIONS.bracket.approval, 'wants to set a bracket order'],
  ])('says who wants what: %s', (_, approval, wants) => {
    renderWeb(<TradeApprovalCard approval={approval} />)
    const agent = KEY.split(':')[1]
    expect(document.querySelector('.req-title')).toHaveTextContent(`${agent} ${wants}`)
  })

  it('puts its answers in the order they are seen in, each with its place', () => {
    pair('device_session')
    renderWeb(<TradeApprovalCard approval={orderOf('swap')} />)
    const answers = [...document.querySelectorAll<HTMLElement>('.req-acts > button')]
    expect(answers.map((b) => [b.dataset.act, b.textContent])).toEqual([
      ['deny', 'Reject'],
      ['once', 'Approve'],
    ])
  })

  it('says in the Inbox which session it comes from', () => {
    renderWeb(<TradeApprovalCard approval={orderOf('swap')} showSession />)
    expect(document.querySelector('.req-origin')).toHaveTextContent('Web chat · t1')
  })

  it('names only the order when no agent asked for it', () => {
    renderWeb(
      <TradeApprovalCard approval={tradeApproval('order', waiting({ sessionKey: null }))} />,
    )
    expect(document.querySelector('.req-title')).toHaveTextContent(/^Swap$/)
  })
})

describe('in the Inbox', () => {
  it('lists an order from any chat, with a way to it', async () => {
    const rpc = withOrders(shellRpc(), [waiting()]).handle('trading.orders.approve', {})
    renderShell('/inbox', rpc)
    const row = await screen.findByRole('article', { name: 'Trading: Swap' }, { timeout: 5000 })
    expect(row).toHaveTextContent('0.35 USDC → ETH')
    expect(within(row).getByRole('link', { name: /Open session/ })).toHaveAttribute(
      'href',
      expect.stringContaining('/chat/main/webchat/t1'),
    )
    await answersFree()
    fireEvent.click(within(row).getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(rpc.signedCalls).toEqual(['trading.orders.approve']))
  })
  it('lists every kind, each in its own words', async () => {
    const approvals = [
      tradeApproval('order', lpAddOrder({ sessionKey: KEY })),
      ...Object.values(AUTOMATIONS).map((a) => a.approval),
    ]
    renderShell('/inbox', withApprovals(shellRpc(), approvals))
    for (const name of ['Add liquidity', 'DCA plan', 'Price trigger', 'Bracket'])
      expect(
        await screen.findByRole('article', { name: `Trading: ${name}` }, { timeout: 5000 }),
      ).toBeInTheDocument()
    expect(screen.getByRole('article', { name: 'Trading: Add liquidity' })).toHaveTextContent(
      'WETH / USDC · 1% · New position',
    )
  })
})
