// What a paired browser sends besides a swap: a send, a bridge, an
// allowance revoke, and hiding a token. Against a fake engine.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import {
  ETH,
  USDC,
  WALLET_A,
  WALLET_B,
  holding,
  portfolio,
  token,
  tradingRpc,
  wallet,
} from '@/test/web-trading'
import type { BridgeQuote } from '@/views/trading/types'
import { bridgeable, otherChain } from './BridgeView'
import { reloadBalancePrivacy } from './safety'
import { isRecipient, recipientProblem } from './SendView'
import { TradingPage } from './TradingPage'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const TO_1 = `0x${'1a'.repeat(20)}`
const TO_2 = `0x${'2B'.repeat(20)}`
const SPENDER = `0x${'5e'.repeat(20)}`
const JUNK = token('JUNK', { verified: false })

function signCancelled(): Error {
  const err = new Error('Cancelled. Nothing was signed.')
  err.name = 'SignCancelled'
  return err
}

function bridgeQuote(over: Partial<BridgeQuote> = {}): BridgeQuote {
  return {
    wallet: WALLET_A,
    originChainId: 8453,
    destinationChainId: 4663,
    tokenIn: USDC,
    tokenOut: token('USDG', { chainId: 4663, decimals: 6 }),
    amountIn: '100',
    expectedOut: '99.5',
    minOut: '99',
    rate: 0.995,
    feesUsd: 0.5,
    timeEstimateSeconds: 4,
    valueUsd: 100,
    provider: 'relay',
    guard: { decision: 'allow', spentTodayUsd: 0, dailyCapUsd: 1000, thresholdUsd: 500 },
    ...over,
  } as BridgeQuote
}

const ALLOWANCE = {
  chainId: 8453,
  wallet: WALLET_A,
  token: USDC,
  spender: SPENDER,
  spenderLabel: 'Some Router',
  spenderUrl: 'https://evil.example/',
  allowanceRaw: null,
  allowance: 'unlimited',
  unlimited: true,
  readFailed: false,
  balanceRaw: null,
  balance: null,
  exposureUsd: 7680.52,
  lastBlock: 1,
  lastTxHash: null,
  explorerUrl: null,
}

async function openTicket(name: 'Send' | 'Bridge') {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: 'Trade' }))
  fireEvent.click(await screen.findByRole('radio', { name }))
}

async function pick(label: string, key: string) {
  const select = screen.getByLabelText(label)
  await waitFor(() => expect(within(select).getAllByRole('option').length).toBeGreaterThan(1))
  fireEvent.change(select, { target: { value: key } })
}

const USDC_KEY = `8453:${USDC.address.toLowerCase()}`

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

describe('the send form', () => {
  it('sends one token to the addresses typed, each whole', async () => {
    const rpc = tradingRpc().handle('trading.send', { orders: [{ orderId: 's1' }] })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Send')
    await pick('Token', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Address 1'), { target: { value: ` ${TO_1} ` } })
    fireEvent.change(screen.getByLabelText('Amount 1'), { target: { value: '10' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add an address' }))
    fireEvent.change(screen.getByLabelText('Address 2'), { target: { value: TO_2 } })
    fireEvent.change(screen.getByLabelText('Amount 2'), { target: { value: '2.5' } })
    expect(screen.getByTestId('trd-send-total')).toHaveTextContent('12.5 USDC to 2 addresses')
    fireEvent.click(screen.getByRole('button', { name: 'Send 12.5 USDC' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.send')).toEqual([
        {
          chainId: 8453,
          wallet: WALLET_A,
          token: USDC.address,
          recipients: [
            { to: TO_1, amount: '10' },
            { to: TO_2, amount: '2.5' },
          ],
          initiator: 'manual',
        },
      ]),
    )
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Send submitted'))
    await screen.findAllByTestId('trd-order')
  })

  it('does not send to what is not an address, nor more than the wallet holds', async () => {
    const rpc = tradingRpc().handle('trading.send', { orders: [] })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Send')
    await pick('Token', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Address 1'), { target: { value: 'vitalik.eth' } })
    fireEvent.change(screen.getByLabelText('Amount 1'), { target: { value: '10' } })
    expect(screen.getByText(/not an address/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Address 1'), { target: { value: TO_1 } })
    expect(screen.getByRole('button', { name: 'Send 10 USDC' })).toBeEnabled()
    fireEvent.change(screen.getByLabelText('Amount 1'), { target: { value: '99999' } })
    expect(screen.getByText('That is more than this wallet holds.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
    expect(rpc.callsTo('trading.send')).toEqual([])
  })

  it('names an address that is one of your own wallets, and stops on a repeat', async () => {
    const rpc = tradingRpc()
      .handle('wallet.list', {
        wallets: [wallet(WALLET_A, 'Main', true), wallet(WALLET_B, 'Savings')],
        primary: WALLET_A,
      })
      .handle('trading.send', { orders: [] })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Send')
    await pick('Token', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Address 1'), { target: { value: WALLET_B } })
    fireEvent.change(screen.getByLabelText('Amount 1'), { target: { value: '1' } })
    expect(screen.getByText('Your wallet: Savings')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send 1 USDC' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Add an address' }))
    fireEvent.change(screen.getByLabelText('Address 2'), {
      target: { value: WALLET_B.toUpperCase().replace('0X', '0x') },
    })
    fireEvent.change(screen.getByLabelText('Amount 2'), { target: { value: '1' } })
    // Said on the line that repeats, not on the first one.
    const lines = screen.getAllByTestId('trd-send-line')
    expect(within(lines[1]!).getByRole('alert')).toHaveTextContent(/already listed above/)
    expect(within(lines[0]!).queryByRole('alert')).toBeNull()
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Address 2'), { target: { value: TO_1 } })
    expect(screen.getByRole('button', { name: 'Send 2 USDC' })).toBeEnabled()
    expect(rpc.callsTo('trading.send')).toEqual([])
  })

  it('stops before the sheet on the zero address and on the sending wallet itself', async () => {
    const rpc = tradingRpc().handle('trading.send', { orders: [] })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Send')
    await pick('Token', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Amount 1'), { target: { value: '1' } })
    fireEvent.change(screen.getByLabelText('Address 1'), {
      target: { value: `0x${'0'.repeat(40)}` },
    })
    expect(screen.getByRole('alert')).toHaveTextContent(/zero address.*destroyed for good/)
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Address 1'), {
      target: { value: WALLET_A.toUpperCase().replace('0X', '0x') },
    })
    expect(screen.getByRole('alert')).toHaveTextContent('That is the wallet you are sending from.')
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
    fireEvent.submit(screen.getByTestId('trd-send'))
    expect(rpc.callsTo('trading.send')).toEqual([])
  })

  it("warns when the address is the token's own contract, and still sends if asked", async () => {
    const rpc = tradingRpc().handle('trading.send', { orders: [] })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Send')
    await pick('Token', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Address 1'), { target: { value: USDC.address } })
    fireEvent.change(screen.getByLabelText('Amount 1'), { target: { value: '1' } })
    expect(screen.getByText(/USDC token’s own contract, not a person’s wallet/)).toBeInTheDocument()
    // Not refused: the signing sheet says it again in capitals.
    fireEvent.click(screen.getByRole('button', { name: 'Send 1 USDC' }))
    await waitFor(() => expect(rpc.callsTo('trading.send')).toHaveLength(1))
  })

  it('recipientProblem names what stops an address, as the engine would', () => {
    const ZERO = `0x${'0'.repeat(40)}`
    expect(recipientProblem('', WALLET_A, [])).toBeNull()
    expect(recipientProblem(TO_1, WALLET_A, [TO_2])).toBeNull()
    expect(recipientProblem('name.eth', WALLET_A, [])).toBe('notAddress')
    expect(recipientProblem(ZERO, WALLET_A, [])).toBe('zero')
    expect(recipientProblem(` ${WALLET_A.toLowerCase()} `, WALLET_A, [])).toBe('self')
    expect(recipientProblem(TO_1.toLowerCase(), WALLET_A, [TO_2, TO_1])).toBe('repeated')
    // With no wallet chosen yet there is nothing to be the same as.
    expect(recipientProblem(WALLET_A, undefined, [])).toBeNull()
  })

  it('a signing sheet that was closed keeps the form and says nothing', async () => {
    const rpc = tradingRpc().handle('trading.send', () => {
      throw signCancelled()
    })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Send')
    await pick('Token', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Address 1'), { target: { value: TO_1 } })
    fireEvent.change(screen.getByLabelText('Amount 1'), { target: { value: '10' } })
    const submit = screen.getByRole('button', { name: 'Send 10 USDC' })
    fireEvent.click(submit)
    await waitFor(() => expect(rpc.callsTo('trading.send')).toHaveLength(1))
    await waitFor(() => expect(submit).toBeEnabled())
    expect(screen.getByLabelText('Address 1')).toHaveValue(TO_1)
    expect(screen.queryByTestId('trd-send-problem')).toBeNull()
    expect(toast.error).not.toHaveBeenCalled()
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('isRecipient takes an address and nothing else', () => {
    expect(isRecipient(TO_1)).toBe(true)
    expect(isRecipient(` ${TO_2}\n`)).toBe(true)
    expect(isRecipient(`0x${'0'.repeat(40)}`)).toBe(false)
    expect(isRecipient(TO_1.slice(0, 41))).toBe(false)
    expect(isRecipient(`${TO_1}00`)).toBe(false)
    expect(isRecipient('name.eth')).toBe(false)
  })
})

describe('the bridge form', () => {
  it('offers only what crosses, prices it, and sends what leaves', async () => {
    const rpc = tradingRpc()
      .handle(
        'trading.portfolio',
        portfolio({
          holdings: [
            holding(ETH),
            holding(USDC, { amount: '7680.52', raw: '7680520000' }),
            holding(JUNK),
            holding(token('USDC', { address: `0x${'9'.repeat(40)}`, verified: false })),
          ],
        }),
      )
      .handle('trading.bridge.quote', { quote: bridgeQuote() })
      .handle('trading.bridge.create', { order: { orderId: 'b1' } })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Bridge')
    const select = screen.getByLabelText('Asset')
    await waitFor(() => expect(within(select).getAllByRole('option')).toHaveLength(3))
    fireEvent.change(select, { target: { value: USDC_KEY } })
    expect(screen.getByTestId('trd-bridge-route')).toHaveTextContent('From Base to Robinhood Chain')
    fireEvent.change(screen.getByLabelText('Amount'), { target: { value: '100' } })
    const terms = await screen.findByTestId('trd-bridge-quote')
    expect(terms).toHaveTextContent('99.5 USDG')
    expect(terms).toHaveTextContent('~4s')
    const request = {
      chainId: 8453,
      toChainId: 4663,
      token: USDC.address,
      amount: '100',
      wallet: WALLET_A,
      initiator: 'manual',
    }
    expect(rpc.callsTo('trading.bridge.quote')).toEqual([request])
    const submit = screen.getByRole('button', { name: 'Bridge 100 USDC to Robinhood Chain' })
    await waitFor(() => expect(submit).toBeEnabled())
    fireEvent.click(submit)
    // The figures on screen go with the request, so the sheet can name them.
    const quoted = bridgeQuote()
    await waitFor(() =>
      expect(rpc.callsTo('trading.bridge.create')).toEqual([
        { ...request, minOutRaw: quoted.minOutRaw, expectedOutRaw: quoted.expectedOutRaw },
      ]),
    )
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Bridge submitted'))
  })

  it('says the price moved and prices the bridge again when the gateway refuses the figures', async () => {
    const rpc = tradingRpc()
      .handle('trading.bridge.quote', { quote: bridgeQuote() })
      .handle('trading.bridge.create', () => {
        throw Object.assign(new Error('price moved'), { code: 'trading.price_moved' })
      })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Bridge')
    await pick('Asset', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Amount'), { target: { value: '100' } })
    const submit = screen.getByRole('button', { name: 'Bridge 100 USDC to Robinhood Chain' })
    await waitFor(() => expect(submit).toBeEnabled())
    const asked = rpc.callsTo('trading.bridge.quote').length
    fireEvent.click(submit)
    expect(await screen.findByText(/bridge price moved since you looked/)).toBeInTheDocument()
    await waitFor(() => expect(rpc.callsTo('trading.bridge.quote').length).toBeGreaterThan(asked))
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('says so when the bridge promises no refund, and why when there is no price', async () => {
    const rpc = tradingRpc().handle('trading.bridge.quote', {
      quote: bridgeQuote({ refundGuaranteed: false }),
    })
    renderWeb(<TradingPage />, { rpc })
    await openTicket('Bridge')
    await pick('Asset', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Amount'), { target: { value: '100' } })
    expect(await screen.findByText(/does not promise a refund/)).toBeInTheDocument()
    rpc.handle('trading.bridge.quote', () => {
      throw new Error('Amount is below the bridge minimum.')
    })
    fireEvent.change(screen.getByLabelText('Amount'), { target: { value: '0.001' } })
    expect(await screen.findByTestId('trd-bridge-noquote')).toHaveTextContent('below the bridge')
    expect(screen.getByRole('button', { name: /^Bridge 0.001 USDC/ })).toBeDisabled()
  })

  it('knows what crosses and where to', () => {
    expect(bridgeable(holding(ETH))).toBe(true)
    expect(bridgeable(holding(USDC))).toBe(true)
    expect(bridgeable(holding(token('USDC', { verified: false })))).toBe(false)
    expect(bridgeable(holding(token('USDG')))).toBe(false)
    expect(bridgeable(holding(token('USDG', { chainId: 4663 }), { chainId: 4663 }))).toBe(true)
    expect(bridgeable(holding(ETH, { chainId: 1 }))).toBe(false)
    expect(otherChain(8453)).toBe(4663)
    expect(otherChain(4663)).toBe(8453)
  })
})

describe('allowances', () => {
  it('lists what others may spend and revokes one', async () => {
    const rpc = tradingRpc()
      .handle('trading.allowances.list', { allowances: [ALLOWANCE], scanning: true })
      .handle('trading.allowances.revoke', { order: { orderId: 'r1' } })
    renderWeb(<TradingPage />, { rpc })
    await screen.findByRole('radiogroup', { name: /views/i })
    fireEvent.click(screen.getByRole('radio', { name: 'Allowances' }))
    const row = await screen.findByTestId('trd-allowance')
    expect(rpc.callsTo('trading.allowances.list')).toEqual([{}])
    expect(row).toHaveTextContent('Some Router')
    expect(row).toHaveTextContent('Unlimited')
    expect(screen.getByRole('status')).toHaveTextContent(/older blocks/)
    // The link is built here from the address, never taken from the payload.
    expect(within(row).getByRole('link')).toHaveAttribute(
      'href',
      `https://basescan.org/address/${SPENDER}`,
    )
    fireEvent.click(within(row).getByRole('button', { name: 'Revoke' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.allowances.revoke')).toEqual([
        {
          chainId: 8453,
          wallet: WALLET_A,
          token: USDC.address,
          spender: SPENDER,
          initiator: 'manual',
        },
      ]),
    )
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Revoke submitted'))
  })

  it('is not read off a paired browser', async () => {
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
    const rpc = tradingRpc().handle('trading.allowances.list', { allowances: [ALLOWANCE] })
    renderWeb(<TradingPage />, { rpc })
    await screen.findByRole('radiogroup', { name: /views/i })
    expect(screen.queryByRole('radio', { name: 'Allowances' })).toBeNull()
    expect(rpc.callsTo('trading.allowances.list')).toEqual([])
  })
})

describe('hiding a token', () => {
  async function openHoldings() {
    await screen.findByRole('radiogroup', { name: /views/i })
    fireEvent.click(screen.getByRole('radio', { name: 'Holdings' }))
    await screen.findByTestId('trd-holdings')
  }

  it('hides a holding, and brings a hidden one back', async () => {
    const rpc = tradingRpc()
      .handle('trading.tokens.hide', { token: {} })
      .handle('trading.portfolio', (params: Record<string, unknown>) =>
        params.includeHidden
          ? portfolio({ holdings: [holding(ETH), holding(JUNK, { hidden: true })] })
          : portfolio(),
      )
    renderWeb(<TradingPage />, { rpc })
    await openHoldings()
    fireEvent.click(screen.getByRole('button', { name: 'Hide USDC from the portfolio' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.tokens.hide')).toEqual([
        { chainId: 8453, address: USDC.address, hidden: true },
      ]),
    )
    // The hidden list is read only once it is opened.
    expect(rpc.callsTo('trading.portfolio').some((p) => p.includeHidden)).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Show hidden tokens' }))
    const hidden = screen.getByTestId('trd-hidden')
    fireEvent.click(await within(hidden).findByRole('button', { name: 'Show' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.tokens.hide').at(-1)).toEqual({
        chainId: 8453,
        address: JUNK.address,
        hidden: false,
      }),
    )
  })

  it('is not offered off a paired browser', async () => {
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
    const rpc = tradingRpc()
    renderWeb(<TradingPage />, { rpc })
    await openHoldings()
    expect(screen.queryByRole('button', { name: /^Hide .* from the portfolio$/ })).toBeNull()
    expect(screen.queryByTestId('trd-hidden')).toBeNull()
  })
})
