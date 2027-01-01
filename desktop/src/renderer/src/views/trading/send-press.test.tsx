// Send now and Burn now ask in their own place: the second press sends or burns,
// and that cannot be taken back. It has to be one that was meant (lib/answer-press.ts).
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { pressClock } from '~/test/press-clock'
import { BurnSheet } from './desk/BurnSheet'
import { SendSheet } from './desk/SendSheet'
import { SendHolding } from './SendHolding'
import { holding, renderDesk, USDC, WALLET } from './test-utils'

const rpcCall = vi.fn<(method: string, params?: unknown) => Promise<unknown>>()
vi.mock('@/app/providers', () => ({
  useRpc: () => ({ call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }),
}))
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const TO = '0x2222222222222222222222222222222222222222'
const held = { chainId: 8453, token: USDC, raw: '5000000', amount: '5', priceUsd: 1, valueUsd: 5 }
beforeEach(() => {
  rpcCall.mockReset()
  // The send stays on its way: one is enough to see.
  rpcCall.mockImplementation((method) =>
    method === 'trading.send' ? new Promise(() => {}) : Promise.resolve({ balances: [held] }),
  )
})
const sent = () => rpcCall.mock.calls.filter(([method]) => method === 'trading.send').length

const type = (id: string, value: string) =>
  fireEvent.change(screen.getByTestId(id), { target: { value } })
const shared = { wallets: [WALLET], primary: WALLET.address, onClose() {}, onAsk() {} }

const SHEETS: Record<string, { ui: ReactElement; fill(): void | Promise<void>; id: string }> = {
  'a holding': {
    ui: <SendHolding holding={holding()} wallets={[WALLET]} onClose={() => {}} />,
    fill: () => {
      type('holding-send-to', TO)
      type('holding-send-amount', '0.01')
    },
    id: 'holding-send-now',
  },
  'the send sheet': {
    ui: <SendSheet {...shared} />,
    fill: () => {
      type('send-token', USDC.address)
      type('send-recipients', TO)
      type('send-amount', '1')
    },
    id: 'send-now',
  },
  'the burn sheet': {
    ui: <BurnSheet {...shared} />,
    fill: async () => {
      await waitFor(() => expect(screen.getByTestId('burn-token')).toHaveTextContent(USDC.symbol))
      type('burn-token', USDC.address)
      type('burn-amount', '1')
      type('burn-confirm', USDC.symbol)
    },
    id: 'burn-now',
  },
}
const GAPS = [60, 120, 200, 300, 420]

describe.each(Object.entries(SHEETS))('%s', (_, { ui, fill, id }) => {
  const button = () => screen.getByTestId(id)
  const open = async () => {
    const hand = pressClock()
    renderDesk(ui)
    await fill()
    hand.pause()
    return hand
  }

  it.each(GAPS)('a second click after %i ms does not send, one after a pause does', async (gap) => {
    const hand = await open()
    fireEvent.click(button())
    expect(button()).toHaveAttribute('data-armed', 'true')
    hand.pass(gap)
    fireEvent.click(button())
    await act(async () => {})
    expect(sent()).toBe(0)
    hand.pause()
    fireEvent.click(button())
    await waitFor(() => expect(sent()).toBe(1))
  })

  it('takes Enter twice by the same rule, and keeps the focus for it', async () => {
    const hand = await open()
    const user = userEvent.setup()
    for (let i = 0; i < 40 && document.activeElement !== button(); i++) await user.tab()
    hand.pause()
    await user.keyboard('{Enter}')
    expect(button()).toHaveAttribute('data-armed', 'true')
    hand.pass(200)
    await user.keyboard('{Enter}')
    expect(sent()).toBe(0)
    hand.pause()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(sent()).toBe(1))
  })
})

it.each(GAPS)('⌘↵ twice, %i ms apart, does not send a holding', async (gap) => {
  const { ui, fill } = SHEETS['a holding']!
  const hand = pressClock()
  renderDesk(ui)
  await fill()
  const press = () =>
    fireEvent.keyDown(screen.getByTestId('holding-send-amount'), { key: 'Enter', metaKey: true })
  hand.pause()
  press()
  expect(screen.getByTestId('holding-send-now')).toHaveAttribute('data-armed', 'true')
  hand.pass(gap)
  press()
  await act(async () => {})
  expect(sent()).toBe(0)
  hand.pause()
  press()
  await waitFor(() => expect(sent()).toBe(1))
})
