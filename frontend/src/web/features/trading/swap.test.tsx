// The swap form of a paired browser, against a fake engine: what it asks,
// what it sends, and what it does when the price moved, the sheet was
// closed, or the gateway will not run the swap.
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import { ETH, USDC, WALLET_A, token, tradingRpc } from '@/test/web-trading'
import type { Quote } from '@/views/trading/types'
import { reloadBalancePrivacy } from './safety'
import { parseSlippage } from './SwapView'
import { TradingPage } from './TradingPage'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const DEGEN = token('DEGEN', { name: 'Degen' })
const FAKE = token('USDT', { name: 'Tether USD', verified: false })

function quote(over: Partial<Quote> = {}): Quote {
  return {
    quoteId: 'q1',
    routing: 'classic',
    chainId: 8453,
    wallet: WALLET_A,
    tokenIn: USDC,
    tokenOut: DEGEN,
    amountIn: '100',
    amountOut: '2500.5',
    amountOutRaw: '2500500000000000000000',
    minOut: '2488',
    minOutRaw: '2488000000000000000000',
    priceImpactPct: 0.12,
    gasUsd: 0.02,
    valueUsd: 100,
    rate: '25.005',
    slippagePct: 0.5,
    expiresAt: 0,
    provider: 'uniswap',
    guard: { decision: 'allow', spentTodayUsd: 0, dailyCapUsd: 1000, thresholdUsd: 500 },
    ...over,
  } as Quote
}

function swapRpc(priced: Quote | (() => Quote) = quote()) {
  return tradingRpc()
    .handle('trading.tokens.search', { tokens: [DEGEN, FAKE, USDC] })
    .handle('trading.quote', priced)
    .handle('trading.swap', { orders: [{ orderId: 'o9' }] })
}

/** As `passkey-request.ts` rejects when the signing sheet is closed. */
function signCancelled(): Error {
  const err = new Error('Cancelled. Nothing was signed.')
  err.name = 'SignCancelled'
  return err
}

async function openSwap() {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: 'Trade' }))
  await screen.findByTestId('trd-swap')
}

async function fill(amount = '100', buy = 'DEGEN') {
  await waitFor(() => expect(screen.getByRole('option', { name: /USDC/ })).toBeInTheDocument())
  fireEvent.change(screen.getByLabelText('Sell'), {
    target: { value: `8453:${USDC.address.toLowerCase()}` },
  })
  fireEvent.change(screen.getByLabelText('Amount'), { target: { value: amount } })
  fireEvent.change(screen.getByLabelText('Buy'), { target: { value: buy.slice(0, 3) } })
  fireEvent.click(await screen.findByRole('button', { name: new RegExp(`^${buy}\\b`) }))
}

beforeEach(() => {
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
  useConnection.getState().setState('connected')
  localStorage.clear()
  reloadBalancePrivacy()
  useDeviceGate.setState({
    required: true,
    enroll: false,
    sessionNotSent: false,
    via: 'device_session',
  })
})

afterEach(() => useDeviceGate.setState({ ...NO_DEVICE_GATE }))

describe('the swap form', () => {
  it.each([null, 'device'] as const)(
    'is not offered off a paired browser (via %s)',
    async (via) => {
      useDeviceGate.setState({ required: via !== null, via })
      const rpc = swapRpc()
      renderWeb(<TradingPage />, { rpc })
      await screen.findByRole('radiogroup', { name: /views/i })
      expect(screen.queryByRole('radio', { name: 'Trade' })).toBeNull()
      expect(screen.queryByRole('radio', { name: 'Allowances' })).toBeNull()
      expect(rpc.callsTo('trading.quote')).toEqual([])
      expect(rpc.callsTo('trading.tokens.search')).toEqual([])
    },
  )

  it('prices what was typed and sends the figures that were shown', async () => {
    const rpc = swapRpc()
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await fill()
    expect(rpc.callsTo('trading.tokens.search')).toEqual([{ chainId: 8453, query: 'DEG' }])
    const terms = await screen.findByTestId('trd-swap-quote')
    expect(rpc.callsTo('trading.quote')).toEqual([
      {
        chainId: 8453,
        wallet: WALLET_A,
        tokenIn: USDC.address,
        tokenOut: DEGEN.address,
        amountIn: '100',
        initiator: 'manual',
      },
    ])
    expect(terms).toHaveTextContent('2,500.5 DEGEN')
    expect(terms).toHaveTextContent('2,488 DEGEN')
    // The address of what is bought is shown whole.
    expect(screen.getByTestId('trd-swap-buy')).toHaveTextContent(DEGEN.address)

    const submit = screen.getByRole('button', { name: 'Swap 100 USDC for DEGEN' })
    await waitFor(() => expect(submit).toBeEnabled())
    fireEvent.click(submit)
    await waitFor(() =>
      expect(rpc.callsTo('trading.swap')).toEqual([
        {
          chainId: 8453,
          wallets: [WALLET_A],
          tokenIn: USDC.address,
          tokenOut: DEGEN.address,
          amountIn: '100',
          expectedOutRaw: '2500500000000000000000',
          minOutRaw: '2488000000000000000000',
          quoteId: 'q1',
          initiator: 'manual',
        },
      ]),
    )
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Swap sent'))
    // The page moves to where the order shows.
    await screen.findAllByTestId('trd-order')
  })

  it('sends a typed slippage limit, and refuses one the engine would refuse', async () => {
    const rpc = swapRpc()
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await fill()
    await screen.findByTestId('trd-swap-quote')
    fireEvent.change(screen.getByLabelText('Slippage limit (%)'), { target: { value: '80' } })
    expect(await screen.findByText(/up to 50/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Swap 100 USDC/ })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Slippage limit (%)'), { target: { value: '1.5' } })
    await waitFor(() =>
      expect(rpc.callsTo('trading.quote').at(-1)).toMatchObject({ slippagePct: 1.5 }),
    )
  })

  it('asks no price for more than the wallet holds', async () => {
    const rpc = swapRpc()
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await fill('999999')
    expect(await screen.findByText('That is more than this wallet holds.')).toBeInTheDocument()
    await new Promise((r) => setTimeout(r, 400))
    expect(rpc.callsTo('trading.quote')).toEqual([])
    expect(screen.getByRole('button', { name: 'Swap' })).toBeDisabled()
  })

  it('Max leaves the gas coin enough to pay for the swap', async () => {
    const rpc = swapRpc()
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await waitFor(() => expect(screen.getByRole('option', { name: /ETH/ })).toBeInTheDocument())
    fireEvent.change(screen.getByLabelText('Sell'), {
      target: { value: `8453:${ETH.address.toLowerCase()}` },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Max' }))
    expect(screen.getByLabelText('Amount')).toHaveValue('1.4997')
  })

  it('warns about a token that is not verified', async () => {
    const rpc = swapRpc(quote({ tokenOut: FAKE }))
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await fill('100', 'USDT')
    expect(await screen.findByText(/not on the verified list/)).toBeInTheDocument()
  })

  it('a signing sheet that was closed sends nothing more and says nothing', async () => {
    const rpc = swapRpc().handle('trading.swap', () => {
      throw signCancelled()
    })
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await fill()
    const submit = screen.getByRole('button', { name: 'Swap 100 USDC for DEGEN' })
    await waitFor(() => expect(submit).toBeEnabled())
    fireEvent.click(submit)
    await waitFor(() => expect(rpc.callsTo('trading.swap')).toHaveLength(1))
    await waitFor(() => expect(submit).toBeEnabled())
    expect(toast.success).not.toHaveBeenCalled()
    expect(toast.error).not.toHaveBeenCalled()
    expect(screen.queryByTestId('trd-swap-problem')).toBeNull()
    // The form is as it was: the same swap can be signed again.
    expect(screen.getByLabelText('Amount')).toHaveValue('100')
  })

  it('a price that moved is said, and priced again before another try', async () => {
    const rpc = swapRpc().handle('trading.swap', () => {
      throw Object.assign(new Error('price moved'), { code: 'trading.price_moved' })
    })
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await fill()
    const submit = screen.getByRole('button', { name: 'Swap 100 USDC for DEGEN' })
    await waitFor(() => expect(submit).toBeEnabled())
    fireEvent.click(submit)
    expect(await screen.findByTestId('trd-swap-problem')).toHaveTextContent(/price moved since/)
    await waitFor(() => expect(rpc.callsTo('trading.quote').length).toBeGreaterThan(1))
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('does not offer a swap the daily cap blocks', async () => {
    const rpc = swapRpc(
      quote({
        guard: {
          decision: 'blocked_daily_cap',
          spentTodayUsd: 990,
          dailyCapUsd: 1000,
          thresholdUsd: 500,
        },
      }),
    )
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await fill()
    expect(await screen.findByText(/spending cap/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Swap 100 USDC for DEGEN' })).toBeDisabled()
    expect(rpc.callsTo('trading.swap')).toEqual([])
  })

  it('says why when no price can be had', async () => {
    const rpc = swapRpc().handle('trading.quote', () => {
      throw new Error('No route between these tokens.')
    })
    renderWeb(<TradingPage />, { rpc })
    await openSwap()
    await fill()
    expect(await screen.findByTestId('trd-swap-noquote')).toHaveTextContent('No route')
    expect(screen.getByRole('button', { name: 'Swap 100 USDC for DEGEN' })).toBeDisabled()
  })
})

describe('parseSlippage', () => {
  it('reads empty as the engine’s choice and refuses what is out of range', () => {
    expect(parseSlippage('')).toBeNull()
    expect(parseSlippage(' 0.5 ')).toBe(0.5)
    expect(parseSlippage('50')).toBe(50)
    expect(Number.isNaN(parseSlippage('0'))).toBe(true)
    expect(Number.isNaN(parseSlippage('51'))).toBe(true)
    expect(Number.isNaN(parseSlippage('abc'))).toBe(true)
    expect(Number.isNaN(parseSlippage('-1'))).toBe(true)
  })
})
