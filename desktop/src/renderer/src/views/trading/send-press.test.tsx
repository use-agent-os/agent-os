// Send now and Burn now ask in their own place: the second press sends or burns,
// and that cannot be taken back. It has to be one that was meant (lib/answer-press.ts).
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { pressClock } from '~/test/press-clock'
import { BurnSheet } from './desk/BurnSheet'
import { SendSheet } from './desk/SendSheet'
import { SendHolding } from './SendHolding'
import { ETH, holding, renderDesk, USDC, WALLET } from './test-utils'
import type { Token, Wallet } from './types'

const rpcCall = vi.fn<(method: string, params?: unknown) => Promise<unknown>>()
vi.mock('@/app/providers', () => ({
  useRpc: () => ({ call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }),
}))
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const TO = '0x2222222222222222222222222222222222222222'
const OTHER = '0x5555555555555555555555555555555555555555'
const held = { chainId: 8453, token: USDC, raw: '5000000', amount: '5', priceUsd: 1, valueUsd: 5 }
beforeEach(() => {
  rpcCall.mockReset()
  vi.mocked(toast.error).mockClear()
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

  it('asks again after a send that failed', async () => {
    const usual = rpcCall.getMockImplementation()!
    rpcCall.mockImplementation((method, params) =>
      method === 'trading.send' ? Promise.reject(new Error('no')) : usual(method, params),
    )
    const hand = await open()
    fireEvent.click(button())
    hand.pause()
    fireEvent.click(button())
    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    await waitFor(() => expect(button()).toBeEnabled())
    expect(button()).not.toHaveAttribute('data-armed')
    expect(sent()).toBe(1)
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

it.each([
  ['a holding', 'holding-send-amount', '0.01'],
  ['the send sheet', 'send-amount', '1'],
  ['the burn sheet', 'burn-amount', '1'],
])('%s: a change and back again does not bring the first press back', async (sheet, field, was) => {
  const { ui, fill, id } = SHEETS[sheet]!
  const hand = pressClock()
  renderDesk(ui)
  await fill()
  hand.pause()
  fireEvent.click(screen.getByTestId(id))
  expect(screen.getByTestId(id)).toHaveAttribute('data-armed', 'true')
  type(field, '2')
  type(field, was)
  expect(screen.getByTestId(id)).not.toHaveAttribute('data-armed')
})

it('takes the first press back after a few seconds', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  onTestFinished(() => void vi.useRealTimers())
  const { ui, fill, id } = SHEETS['a holding']!
  const hand = pressClock()
  renderDesk(ui)
  await fill()
  hand.pause()
  fireEvent.click(screen.getByTestId(id))
  act(() => void vi.advanceTimersByTime(3_900))
  expect(screen.getByTestId(id)).toHaveAttribute('data-armed', 'true')
  act(() => void vi.advanceTimersByTime(200))
  expect(screen.getByTestId(id)).not.toHaveAttribute('data-armed')
})

describe('what was on the screen changes between the two presses', () => {
  const SECOND: Wallet = { ...WALLET, address: '0x3333333333333333333333333333333333333333' }
  const DAI: Token = {
    ...USDC,
    address: '0x4444444444444444444444444444444444444444',
    symbol: 'DAI',
  }
  /** The sheet with another wallet that pays: the primary changed, or the old one was removed. */
  const other = { wallets: [SECOND], primary: SECOND.address, onClose() {}, onAsk() {} }
  const noWallet = (fallbackWallet: string) => (
    <SendHolding
      holding={holding({ wallet: null })}
      wallets={[WALLET, SECOND]}
      fallbackWallet={fallbackWallet}
      onClose={() => {}}
    />
  )
  const CHANGES: {
    sheet: string
    change: string
    ui?: ReactElement
    /** On the sheet before the first press. */
    first?: () => void
    to: ReactElement | (() => void)
  }[] = [
    {
      ...{ sheet: 'a holding', change: 'the wallet, as it names none' },
      ui: noWallet(WALLET.address),
      to: noWallet(SECOND.address),
    },
    {
      ...{ sheet: 'a holding', change: 'the token' },
      to: <SendHolding holding={holding({ token: ETH })} wallets={[WALLET]} onClose={() => {}} />,
    },
    {
      ...{ sheet: 'a holding', change: 'the chain' },
      to: (
        <SendHolding holding={holding({ chainId: 4663 })} wallets={[WALLET]} onClose={() => {}} />
      ),
    },
    { sheet: 'a holding', change: 'the amount', to: () => type('holding-send-amount', '0.02') },
    { sheet: 'a holding', change: 'the recipient', to: () => type('holding-send-to', OTHER) },
    { sheet: 'the send sheet', change: 'the wallet', to: <SendSheet {...other} /> },
    { sheet: 'the send sheet', change: 'the amount', to: () => type('send-amount', '2') },
    { sheet: 'the send sheet', change: 'the token', to: () => type('send-token', DAI.address) },
    { sheet: 'the send sheet', change: 'the recipient', to: () => type('send-recipients', OTHER) },
    { sheet: 'the send sheet', change: 'the chain', to: () => type('send-chain', '4663') },
    {
      ...{ sheet: 'the send sheet', change: 'the value in USD' },
      first: () => type('send-usd', '2'),
      to: () => type('send-usd', '3'),
    },
    { sheet: 'the send sheet', change: 'the note', to: () => type('send-note', 'rent') },
    { sheet: 'the burn sheet', change: 'the wallet', to: <BurnSheet {...other} /> },
    { sheet: 'the burn sheet', change: 'the amount', to: () => type('burn-amount', '2') },
  ]

  it.each(CHANGES)('$sheet: $change', async ({ sheet, ui, first, to }) => {
    const { ui: own, fill, id } = SHEETS[sheet]!
    const hand = pressClock()
    const { rerender } = renderDesk(ui ?? own)
    await fill()
    first?.()
    hand.pause()
    fireEvent.click(screen.getByTestId(id))
    expect(screen.getByTestId(id)).toHaveAttribute('data-armed', 'true')
    if (typeof to === 'function') to()
    else rerender(to)
    await act(async () => {})
    // It is asked again, for what is there now.
    expect(screen.getByTestId(id)).not.toHaveAttribute('data-armed')
    hand.pause()
    fireEvent.click(screen.getByTestId(id))
    await act(async () => {})
    expect(sent()).toBe(0)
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
