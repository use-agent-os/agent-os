// Liquidity on a paired browser: what a position's row offers, the deposit
// forms, and what each sends.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import { WALLET_A, lpBook, lpPosition, token, tradingRpc } from '@/test/web-trading'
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
  it('names the token, the range and the wallet, and leaves the pool to the gateway', async () => {
    const rpc = lpRpc([])
      .handle('trading.tokens.search', { tokens: [DEGEN] })
      .handle('trading.lp.add', { order: { id: 'ord_9' } })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const form = await screen.findByTestId('trd-lp-new')
    fireEvent.change(within(form).getByLabelText('Token'), { target: { value: 'DEG' } })
    fireEvent.click(await within(form).findByRole('button', { name: /^DEGEN\b/ }))
    fireEvent.change(within(form).getByLabelText('Deposit (USD)'), { target: { value: '100' } })
    fireEvent.change(within(form).getByLabelText('Width (%)'), { target: { value: '0' } })
    expect(within(form).getByRole('button', { name: 'Add liquidity' })).toBeDisabled()
    fireEvent.change(within(form).getByLabelText('Width (%)'), { target: { value: '15' } })
    fireEvent.change(within(form).getByLabelText('Fee tier'), { target: { value: '0.3%' } })
    fireEvent.click(within(form).getByRole('button', { name: 'Add $100 of liquidity' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.lp.add')).toEqual([
        {
          chainId: 8453,
          token: DEGEN.address,
          feePct: '0.3%',
          usd: 100,
          range: 'pct:15',
          wallet: WALLET_A,
          initiator: 'manual',
        },
      ]),
    )
    await screen.findByTestId('trd-orders')
  })

  it('a closed signing sheet keeps the form as it was; a refusal is shown in it', async () => {
    let refuse = false
    const rpc = lpRpc([])
      .handle('trading.tokens.search', { tokens: [DEGEN] })
      .handle('trading.lp.add', () => {
        throw refuse ? new Error('No pool for this token') : signCancelled()
      })
    renderWeb(<TradingPage />, { rpc })
    await openLiquidity()
    const form = await screen.findByTestId('trd-lp-new')
    fireEvent.change(within(form).getByLabelText('Token'), { target: { value: 'DEG' } })
    fireEvent.click(await within(form).findByRole('button', { name: /^DEGEN\b/ }))
    fireEvent.change(within(form).getByLabelText('Deposit (USD)'), { target: { value: '100' } })
    fireEvent.change(within(form).getByLabelText('Range'), { target: { value: 'full' } })
    expect(within(form).queryByLabelText('Width (%)')).toBeNull()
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
