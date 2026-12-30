// Liquidity on a paired browser: what a position's row offers, the deposit
// forms, and what each sends.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { describeRequest } from '@/lib/sign-terms'
import { useConnection } from '@/stores/connection'
import { ETH, USDC, WALLET_A, lpBook, lpPosition, token, tradingRpc } from '@/test/web-trading'
import { canAddTo, rangeSpec } from './LiquidityActions'
import { reloadBalancePrivacy } from './safety'
import { TradingPage } from './TradingPage'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const DEGEN = token('DEGEN', { name: 'Degen' })
const V4 = { key: 'uniswap_v4', name: 'Uniswap v4', kind: 'concentrated' } as const
const NO_FEES = {
  base: { raw: '0', human: '0', usd: 0 },
  quote: { raw: '0', human: '0', usd: 0 },
  usd: 0,
}

const POOL_A = `0x${'a1'.repeat(32)}`
const POOL_B = `0x${'b2'.repeat(32)}`

/** What `trading.lp.pool` answers, as far as the form reads it. */
function lpPool(
  poolId: string,
  quote = ETH,
  pool: { feePct?: string; hook?: string | null; tvlUsd?: number | null } = {},
) {
  return {
    kind: 'pool',
    chain: { id: 8453, key: 'base', name: 'Base', explorer: 'https://basescan.org' },
    token: { address: DEGEN.address, symbol: 'DEGEN', decimals: 18, priceUsd: 0.01 },
    quote: { address: quote.address, symbol: quote.symbol, decimals: 18, priceUsd: 3200 },
    pool: { poolId, feePct: '0.3%', hook: null, tvlUsd: 1_200_000, ...pool },
  }
}

async function pick(form: HTMLElement, label: string, query: string) {
  fireEvent.change(within(form).getByLabelText(label), { target: { value: query } })
  fireEvent.click(await within(form).findByRole('button', { name: new RegExp(`^${query}\\b`) }))
}

function v4(over: Parameters<typeof lpPosition>[0] = {}) {
  return lpPosition({ id: 'base:uniswap_v4:77', tokenId: '77', protocol: V4, ...over })
}

function signCancelled(): Error {
  const err = new Error('Cancelled. Nothing was signed.')
  err.name = 'SignCancelled'
  return err
}

function lpRpc(positions = [v4()]) {
  return tradingRpc().handle('trading.lp.book', lpBook(positions))
}

async function openLiquidity() {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: /liquidity/i }))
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

describe('a liquidity position on a paired browser', () => {
  it('offers nothing off a paired browser', async () => {
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
    renderWeb(<TradingPage />, { rpc: lpRpc() })
    await openLiquidity()
    await screen.findByTestId('trd-lp')
    expect(screen.queryByTestId('trd-lp-actions')).toBeNull()
    expect(screen.queryByTestId('trd-lp-new')).toBeNull()
    expect(screen.getByText(/happen in the desktop app/)).toBeInTheDocument()
  })

  it('offers nothing on a protocol the engine only lists', async () => {
    renderWeb(<TradingPage />, { rpc: lpRpc([lpPosition()]) })
    await openLiquidity()
    const row = await screen.findByTestId('trd-lp')
    expect(within(row).queryByTestId('trd-lp-actions')).toBeNull()
  })

  it('collects the fees of a Uniswap v4 position and moves to Orders', async () => {
    const rpc = lpRpc().handle('trading.lp.collect', { order: { id: 'ord_9' } })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const row = await screen.findByTestId('trd-lp')
    fireEvent.click(within(row).getByRole('button', { name: /^Collect fees/ }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.lp.collect')).toEqual([
        { chainId: 8453, tokenId: '77', initiator: 'manual' },
      ]),
    )
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith('Order created. Approve it in Orders.'),
    )
    await screen.findByTestId('trd-orders')
  })

  it('offers no collect when there are no fees, and removes the whole position', async () => {
    const rpc = lpRpc([v4({ fees: NO_FEES })]).handle('trading.lp.remove', {
      order: { id: 'ord_9' },
    })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const row = await screen.findByTestId('trd-lp')
    expect(within(row).queryByRole('button', { name: /^Collect fees/ })).toBeNull()
    fireEvent.click(within(row).getByRole('button', { name: /^Remove/ }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.lp.remove')).toEqual([
        { chainId: 8453, tokenId: '77', initiator: 'manual' },
      ]),
    )
  })

  it('a closed signing sheet says nothing and stays on the page', async () => {
    const rpc = lpRpc().handle('trading.lp.remove', () => {
      throw signCancelled()
    })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const row = await screen.findByTestId('trd-lp')
    fireEvent.click(within(row).getByRole('button', { name: /^Remove/ }))
    await waitFor(() => expect(rpc.callsTo('trading.lp.remove')).toHaveLength(1))
    expect(toast.error).not.toHaveBeenCalled()
    expect(toast.success).not.toHaveBeenCalled()
    expect(screen.getByTestId('trd-liquidity')).toBeInTheDocument()
  })

  it('a refusal is shown', async () => {
    const rpc = lpRpc().handle('trading.lp.collect', () => {
      throw new Error('Nothing to collect')
    })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const row = await screen.findByTestId('trd-lp')
    fireEvent.click(within(row).getByRole('button', { name: /^Collect fees/ }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Nothing to collect'))
  })

  it('adds a deposit to a position of a wallet in the app', async () => {
    const rpc = lpRpc().handle('trading.lp.add', { order: { id: 'ord_9' } })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const row = await screen.findByTestId('trd-lp')
    fireEvent.click(within(row).getByRole('button', { name: /^Add:/ }))
    const form = await screen.findByTestId('trd-lp-topup')
    const submit = within(form).getByRole('button', { name: 'Add liquidity' })
    expect(submit).toBeDisabled()
    fireEvent.change(within(form).getByLabelText('Deposit (USD)'), { target: { value: '250' } })
    fireEvent.click(within(form).getByRole('button', { name: 'Add $250 of liquidity' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.lp.add')).toEqual([
        { chainId: 8453, toPosition: '77', usd: 250, wallet: WALLET_A, initiator: 'manual' },
      ]),
    )
    await screen.findByTestId('trd-orders')
  })

  it('does not offer a deposit into a position another wallet owns, or a closed one', () => {
    expect(canAddTo(v4())).toBe(true)
    expect(canAddTo(v4({ owner: { address: WALLET_A, label: null, inApp: false } }))).toBe(false)
    expect(canAddTo(v4({ status: 'closed' }))).toBe(false)
    expect(canAddTo(lpPosition())).toBe(false)
  })
})

describe('opening a liquidity position', () => {
  it('names the pool on screen with its paired token, the range and the wallet', async () => {
    const rpc = lpRpc([])
      .handle('trading.tokens.search', { tokens: [DEGEN] })
      .handle('trading.lp.pool', (params: unknown) =>
        lpPool((params as { feePct?: string }).feePct ? POOL_B : POOL_A),
      )
      .handle('trading.lp.add', { order: { id: 'ord_9' } })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const form = await screen.findByTestId('trd-lp-new')
    await pick(form, 'Token', 'DEGEN')
    fireEvent.change(within(form).getByLabelText('Deposit (USD)'), { target: { value: '100' } })
    fireEvent.change(within(form).getByLabelText('Width (%)'), { target: { value: '0' } })
    expect(within(form).getByRole('button', { name: 'Add liquidity' })).toBeDisabled()
    fireEvent.change(within(form).getByLabelText('Width (%)'), { target: { value: '15' } })
    expect(await within(form).findByTestId('trd-lp-pool')).toHaveTextContent(POOL_A)
    fireEvent.change(within(form).getByLabelText('Fee tier'), { target: { value: '0.3%' } })
    // The pool shown was for any tier: it is off the screen, and cannot be sent.
    expect(within(form).queryByTestId('trd-lp-pool')).toBeNull()
    expect(within(form).getByRole('button', { name: 'Add liquidity' })).toBeDisabled()
    const pool = await within(form).findByTestId('trd-lp-pool')
    expect(pool).toHaveTextContent('DEGEN/ETH · 0.3%')
    expect(pool).toHaveTextContent(ETH.address)
    expect(pool).toHaveTextContent(POOL_B)
    expect(pool).not.toHaveTextContent(/hook/)
    expect(rpc.callsTo('trading.lp.pool')).toEqual([
      { chainId: 8453, target: DEGEN.address },
      { chainId: 8453, target: DEGEN.address, feePct: '0.3%' },
    ])
    fireEvent.click(within(form).getByRole('button', { name: 'Add $100 of liquidity' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.lp.add')).toEqual([
        {
          chainId: 8453,
          token: DEGEN.address,
          poolId: POOL_B,
          quote: ETH.address,
          feePct: '0.3%',
          usd: 100,
          range: 'pct:15',
          wallet: WALLET_A,
          initiator: 'manual',
        },
      ]),
    )
    // The sheet reads those same params: it names the pool and leaves nothing open.
    const sent = rpc.callsTo('trading.lp.add')[0] as Record<string, unknown>
    const terms = describeRequest('trading.lp.add', sent, null)
    expect(terms.ok).toBe(true)
    const said = JSON.stringify(terms)
    expect(said).toContain(`Pool: ${POOL_B} (pinned`)
    expect(said).not.toContain('NOT NAMED')
    await screen.findByTestId('trd-orders')
  })

  it('warns of a hook, and shows no pool that is not the pair asked for', async () => {
    const hook = `0x${'c3'.repeat(20)}`
    let answer = lpPool(POOL_A, ETH, { hook, tvlUsd: null })
    const rpc = lpRpc([])
      .handle('trading.tokens.search', (params: unknown) => ({
        tokens: (params as { query: string }).query === 'USDC' ? [USDC] : [DEGEN],
      }))
      .handle('trading.lp.pool', () => answer)
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const form = await screen.findByTestId('trd-lp-new')
    fireEvent.change(within(form).getByLabelText('Deposit (USD)'), { target: { value: '100' } })
    await pick(form, 'Token', 'DEGEN')
    const pool = await within(form).findByTestId('trd-lp-pool')
    expect(pool).toHaveTextContent('This pool runs a hook')
    expect(pool).toHaveTextContent(hook)
    // Paired with USDC, but the answer is still the ETH pool.
    await pick(form, 'Paired with (optional)', 'USDC')
    expect(await within(form).findByTestId('trd-lp-nopool')).toHaveTextContent(
      'did not name a pool for this pair',
    )
    expect(within(form).getByRole('button', { name: 'Add liquidity' })).toBeDisabled()
    answer = lpPool(POOL_B, USDC)
    fireEvent.click(within(form).getByRole('button', { name: 'Retry' }))
    expect(await within(form).findByTestId('trd-lp-pool')).toHaveTextContent(POOL_B)
    expect(within(form).getByRole('button', { name: 'Add $100 of liquidity' })).toBeEnabled()
    // An address where the pool's id belongs is not a pool either.
    answer = lpPool(`0x${'d4'.repeat(20)}`, USDC)
    fireEvent.change(within(form).getByLabelText('Fee tier'), { target: { value: '1%' } })
    await within(form).findByTestId('trd-lp-nopool')
    expect(rpc.callsTo('trading.lp.add')).toEqual([])
  })

  it('a closed signing sheet keeps the form as it was; a refusal is shown in it', async () => {
    let refuse = false
    const rpc = lpRpc([])
      .handle('trading.tokens.search', { tokens: [DEGEN] })
      .handle('trading.lp.pool', lpPool(POOL_A))
      .handle('trading.lp.add', () => {
        throw refuse ? new Error('No pool for this token') : signCancelled()
      })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const form = await screen.findByTestId('trd-lp-new')
    await pick(form, 'Token', 'DEGEN')
    fireEvent.change(within(form).getByLabelText('Deposit (USD)'), { target: { value: '100' } })
    fireEvent.change(within(form).getByLabelText('Range'), { target: { value: 'full' } })
    expect(within(form).queryByLabelText('Width (%)')).toBeNull()
    await within(form).findByTestId('trd-lp-pool')
    fireEvent.click(within(form).getByRole('button', { name: 'Add $100 of liquidity' }))
    await waitFor(() => expect(rpc.callsTo('trading.lp.add')).toHaveLength(1))
    expect(rpc.callsTo('trading.lp.add')[0]).toMatchObject({ range: 'full' })
    expect(within(form).queryByTestId('trd-lp-problem')).toBeNull()
    expect(within(form).getByLabelText('Deposit (USD)')).toHaveValue('100')
    refuse = true
    fireEvent.click(within(form).getByRole('button', { name: 'Add $100 of liquidity' }))
    expect(await within(form).findByTestId('trd-lp-problem')).toHaveTextContent(
      'No pool for this token',
    )
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('a range is a percent above zero, below 100 where the price would fall by it', () => {
    expect(rangeSpec('full', '')).toBe('full')
    expect(rangeSpec('pct', '20')).toBe('pct:20')
    expect(rangeSpec('pct', '100')).toBeNull()
    expect(rangeSpec('below', '100')).toBeNull()
    expect(rangeSpec('above', '150')).toBe('above:150')
    expect(rangeSpec('above', '0')).toBeNull()
    expect(rangeSpec('pct', 'abc')).toBeNull()
  })
})
