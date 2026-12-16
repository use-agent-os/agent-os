// Standing orders on a paired browser: the controls on what is already
// there, and the forms that set up a recurring buy, a trigger and a bracket.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import {
  bracket,
  ETH,
  mandate,
  portfolio,
  token,
  tradingRpc,
  trigger,
  TX_HASH,
  USDC,
  wallet,
  WALLET_A,
  WALLET_B,
} from '@/test/web-trading'
import { parsePriceLine } from './AutomateView'
import { positive } from './AutomationControls'
import { reloadBalancePrivacy } from './safety'
import { TradingPage } from './TradingPage'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const DEGEN = token('DEGEN', { name: 'Degen' })
const USDC_KEY = `8453:${USDC.address.toLowerCase()}`
const ETH_KEY = `8453:${ETH.address.toLowerCase()}`

function signCancelled(): Error {
  const err = new Error('Cancelled. Nothing was signed.')
  err.name = 'SignCancelled'
  return err
}

function autoRpc() {
  return tradingRpc()
    .handle('trading.dca.list', { mandates: [mandate()] })
    .handle('trading.trigger.list', { triggers: [trigger()] })
    .handle('trading.bracket.list', { brackets: [bracket()] })
}

async function openAutomations() {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: 'Automations' }))
}

async function openAutomate(kind?: RegExp) {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: 'Trade' }))
  fireEvent.click(await screen.findByRole('radio', { name: 'Automate' }))
  await screen.findByTestId('trd-auto')
  if (kind) {
    const select = screen.getByLabelText('What to set up')
    const option = within(select).getByRole('option', { name: kind }) as HTMLOptionElement
    fireEvent.change(select, { target: { value: option.value } })
  }
}

async function pickHolding(label: string, key: string) {
  const select = screen.getByLabelText(label)
  await waitFor(() => expect(within(select).getAllByRole('option').length).toBeGreaterThan(1))
  fireEvent.change(select, { target: { value: key } })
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

describe('the Automations view', () => {
  // Reading needs no paired browser.
  beforeEach(() => useDeviceGate.setState({ ...NO_DEVICE_GATE }))

  /** A row's figure by its label. */
  const fact = (row: HTMLElement, label: string) =>
    within(row).getByText(label, { selector: 'dt' }).nextElementSibling

  it('is a view of its own: Orders no longer lists the automations', async () => {
    renderWeb(<TradingPage />, { rpc: autoRpc() })
    await openAutomations()
    await screen.findByTestId('trd-automation-dca')
    expect(screen.queryByTestId('trd-order')).toBeNull()
    fireEvent.click(screen.getByRole('radio', { name: 'Orders' }))
    await screen.findByTestId('trd-order')
    expect(screen.queryByTestId('trd-automation-dca')).toBeNull()
  })

  it("shows each kind's figures as the engine gives them", async () => {
    renderWeb(<TradingPage />, { rpc: autoRpc() })
    await openAutomations()
    const dca = await screen.findByTestId('trd-automation-dca')
    expect(dca).toHaveTextContent('$100.00 of $500.00 spent')
    expect(fact(dca, 'Next buy')).toHaveTextContent(/2026/)
    expect(fact(dca, 'Each buy')).toHaveTextContent('$50.00')
    expect(fact(dca, 'Buys')).toHaveTextContent('2 of 10 · 1 skipped')
    expect(fact(dca, 'Bought')).toHaveTextContent('0.032 ETH')
    expect(fact(dca, 'Average price')).toHaveTextContent('$3,125.00')
    expect(fact(dca, 'Unrealized')).toHaveTextContent('+$2.40')
    expect(fact(dca, 'Only below')).toHaveTextContent('$3,500.00')
    expect(fact(dca, 'Wallet')).toHaveTextContent('Main')
    const stop = await screen.findByTestId('trd-automation-trigger')
    expect(fact(stop, 'Price now')).toHaveTextContent('$3,200.00')
    expect(fact(stop, 'Fires at')).toHaveTextContent('$3,000.00 (−6.25%)')
    expect(fact(stop, 'Would move')).toHaveTextContent('$4,800.00')
    const both = await screen.findByTestId('trd-automation-bracket')
    expect(fact(both, 'Take profit')).toHaveTextContent('$4,000.00 (+25.0%)')
    expect(fact(both, 'Stop loss')).toHaveTextContent('$2,800.00 (−12.5%)')
  })

  it('lists the runs with their reason and transaction, and masks the amounts', async () => {
    renderWeb(<TradingPage />, { rpc: autoRpc() })
    await openAutomations()
    const dca = await screen.findByTestId('trd-automation-dca')
    expect(within(dca).getByText('History (2)')).toBeInTheDocument()
    const [filled, skipped] = within(dca).getAllByTestId('trd-automation-run')
    expect(filled).toHaveTextContent(/Filled.*\$50\.00.*0\.016 ETH.*@ \$3,125\.00/)
    expect(filled!.querySelector('a')).toHaveAttribute('href', `https://basescan.org/tx/${TX_HASH}`)
    expect(skipped).toHaveTextContent(/Skipped.*by hand.*holds 12\.5 USDC/)
    fireEvent.click(screen.getByRole('button', { name: /hide amounts/i }))
    await waitFor(() => expect(dca).not.toHaveTextContent('$50.00'))
    for (const figure of ['0.016', '0.032', '12.5 USDC', '$100.00', '$500.00', '+$2.40'])
      expect(dca).not.toHaveTextContent(figure)
    expect(dca).toHaveTextContent('$3,125.00')
  })

  it("shows what a finished trigger moved, and a bracket's fires by leg, newest first", async () => {
    const amount = (human: string) => ({ raw: '1', human, usd: null })
    const fire = {
      n: 1,
      at: '2026-11-21T10:00:00Z',
      manual: false,
      status: 'failed' as const,
      reasonCode: null,
      reason: null,
      priceUsd: 2790,
      orderId: null,
      txHash: null,
      explorerUrl: null,
    }
    const rpc = autoRpc()
      .handle('trading.trigger.list', {
        triggers: [
          trigger({
            kind: 'buy',
            status: 'done',
            result: {
              orderId: 'o1',
              txHash: TX_HASH,
              explorerUrl: null,
              amountIn: amount('50'),
              amountOut: amount('0.0166'),
              priceUsd: 3000,
              gasUsd: 0.01,
            },
          }),
        ],
      })
      .handle('trading.bracket.list', {
        brackets: [
          bracket({
            takeProfit: trigger({ fires: [fire] }),
            stopLoss: trigger({ fires: [{ ...fire, at: '2026-11-22T10:00:00Z' }] }),
          }),
        ],
      })
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    const done = await screen.findByTestId('trd-automation-trigger')
    expect(fact(done, 'Moved')).toHaveTextContent('50 USDC → 0.0166 ETH')
    expect(within(done).queryByText('Price now')).toBeNull()
    const both = await screen.findByTestId('trd-automation-bracket')
    const runs = within(both).getAllByTestId('trd-automation-run')
    expect(runs[0]).toHaveTextContent(/^Stop loss · Failed/)
    expect(runs[1]).toHaveTextContent(/^Take profit · Failed/)
  })

  it('groups by state, filters to one group, and says who paused it', async () => {
    const rpc = autoRpc().handle('trading.dca.list', {
      mandates: [
        mandate({ id: 'a', name: 'Proposed', status: 'awaiting_approval' }),
        mandate({ id: 'b', name: 'Held', status: 'paused', statusReason: 'user' }),
        mandate({
          id: 'c',
          name: 'Over',
          status: 'stopped',
          statusReason: 'user: changed my mind',
        }),
      ],
    })
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    const needs = await screen.findByRole('region', { name: 'Needs approval' })
    expect(needs).toHaveTextContent(/Proposed.*in the desktop app/)
    await screen.findByTestId('trd-automation-bracket')
    expect(screen.getByRole('region', { name: 'Running' })).toHaveTextContent('Stop')
    expect(screen.getByRole('region', { name: 'Paused' })).toHaveTextContent('Paused by you')
    expect(screen.getByRole('region', { name: 'Finished' })).toHaveTextContent('changed my mind')
    fireEvent.click(screen.getByRole('radio', { name: 'Paused 2' }))
    expect(screen.getByRole('region', { name: 'Paused' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Running' })).toBeNull()
  })

  it("follows the page's wallet picker", async () => {
    const other = { address: WALLET_B, label: 'Second', inApp: true }
    const rpc = autoRpc()
      .handle('wallet.list', {
        wallets: [wallet(WALLET_A, 'Main', true), wallet(WALLET_B, 'Second')],
        primary: WALLET_A,
      })
      .handle('trading.trigger.list', { triggers: [trigger({ wallet: other })] })
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    await screen.findByTestId('trd-automation-dca')
    fireEvent.change(screen.getByRole('combobox'), { target: { value: WALLET_B } })
    await screen.findByTestId('trd-automation-trigger')
    expect(screen.queryByTestId('trd-automation-dca')).toBeNull()
    expect(screen.queryByTestId('trd-automation-bracket')).toBeNull()
  })

  it('says so when there are none', async () => {
    renderWeb(<TradingPage />, { rpc: tradingRpc() })
    await openAutomations()
    expect(await screen.findByText('No automations yet')).toBeInTheDocument()
  })

  it('keeps what loaded when one list fails, and says the list is short', async () => {
    const rpc = autoRpc().handle('trading.trigger.list', () => {
      throw new Error('engine busy')
    })
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    await screen.findByTestId('trd-automation-dca')
    expect(await screen.findByRole('note', {}, { timeout: 5000 })).toHaveTextContent('engine busy')
  })
})

describe('controls on a standing order', () => {
  it('are not offered off a paired browser', async () => {
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
    renderWeb(<TradingPage />, { rpc: autoRpc() })
    await openAutomations()
    await screen.findByTestId('trd-automation-dca')
    expect(screen.queryByTestId('trd-controls')).toBeNull()
  })

  it('pause, buy now and stop a recurring buy; stopping asks first', async () => {
    const rpc = autoRpc()
    for (const m of ['pause', 'run', 'stop']) rpc.handle(`trading.dca.${m}`, {})
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    const row = await screen.findByTestId('trd-automation-dca')
    fireEvent.click(within(row).getByRole('button', { name: 'Pause' }))
    await waitFor(() => expect(rpc.callsTo('trading.dca.pause')).toEqual([{ mandateId: 'dca_1' }]))
    fireEvent.click(within(row).getByRole('button', { name: 'Buy now' }))
    await waitFor(() => expect(rpc.callsTo('trading.dca.run')).toEqual([{ mandateId: 'dca_1' }]))
    fireEvent.click(within(row).getByRole('button', { name: 'Stop' }))
    expect(rpc.callsTo('trading.dca.stop')).toEqual([])
    fireEvent.click(within(row).getByRole('button', { name: 'Cancel' }))
    fireEvent.click(within(row).getByRole('button', { name: 'Stop' }))
    fireEvent.click(within(row).getByRole('button', { name: 'Yes, stop' }))
    await waitFor(() => expect(rpc.callsTo('trading.dca.stop')).toEqual([{ mandateId: 'dca_1' }]))
  })

  it('fires a trigger, and resumes or fires one leg of a paused bracket', async () => {
    const rpc = autoRpc()
      .handle('trading.trigger.fire', {})
      .handle('trading.bracket.resume', {})
      .handle('trading.bracket.fire', {})
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    const armed = await screen.findByTestId('trd-automation-trigger')
    fireEvent.click(within(armed).getByRole('button', { name: 'Fire now' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.trigger.fire')).toEqual([{ triggerId: 'trg_1' }]),
    )
    const paused = screen.getByTestId('trd-automation-bracket')
    expect(within(paused).queryByRole('button', { name: 'Pause' })).toBeNull()
    fireEvent.click(within(paused).getByRole('button', { name: 'Resume' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.bracket.resume')).toEqual([{ bracketId: 'brk_1' }]),
    )
    fireEvent.click(within(paused).getByRole('button', { name: 'Stop out now' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.bracket.fire')).toEqual([{ bracketId: 'brk_1', leg: 'sl' }]),
    )
  })

  it('offers nothing on one that has ended', async () => {
    const rpc = autoRpc().handle('trading.dca.list', {
      mandates: [mandate({ status: 'completed' })],
    })
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    const row = await screen.findByTestId('trd-automation-dca')
    expect(within(row).queryByTestId('trd-controls')).toBeNull()
  })

  it('changes a recurring buy by sending only what changed', async () => {
    const rpc = autoRpc().handle('trading.dca.update', {})
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    const row = await screen.findByTestId('trd-automation-dca')
    fireEvent.click(within(row).getByRole('button', { name: 'Edit' }))
    const save = within(row).getByRole('button', { name: 'Save' })
    expect(save).toBeDisabled()
    fireEvent.change(within(row).getByLabelText('Each buy ($)'), { target: { value: '75' } })
    fireEvent.change(within(row).getByLabelText('How often'), { target: { value: '86400' } })
    fireEvent.click(save)
    await waitFor(() =>
      expect(rpc.callsTo('trading.dca.update')).toEqual([
        { mandateId: 'dca_1', usdPerRun: 75, everySeconds: 86400 },
      ]),
    )
    await waitFor(() => expect(within(row).queryByTestId('trd-dca-edit')).toBeNull())
  })

  it('a closed signing sheet leaves the edit open and says nothing', async () => {
    const rpc = autoRpc().handle('trading.dca.update', () => {
      throw signCancelled()
    })
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    const row = await screen.findByTestId('trd-automation-dca')
    fireEvent.click(within(row).getByRole('button', { name: 'Edit' }))
    fireEvent.change(within(row).getByLabelText('Total cap ($)'), { target: { value: '900' } })
    fireEvent.click(within(row).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(rpc.callsTo('trading.dca.update')).toHaveLength(1))
    expect(within(row).getByTestId('trd-dca-edit')).toBeInTheDocument()
    expect(toast.error).not.toHaveBeenCalled()
  })
})

describe('setting up a standing order', () => {
  it('a recurring buy needs an end: a cap or a number of buys', async () => {
    const rpc = tradingRpc()
      .handle('trading.tokens.search', { tokens: [DEGEN] })
      .handle('trading.dca.create', { mandate: { id: 'dca_9' } })
    renderWeb(<TradingPage />, { rpc })
    await openAutomate()
    fireEvent.change(screen.getByLabelText('Buy'), { target: { value: 'DEG' } })
    fireEvent.click(await screen.findByRole('button', { name: /^DEGEN\b/ }))
    fireEvent.change(screen.getByLabelText('Each buy ($)'), { target: { value: '50' } })
    // It pays with the wallet's USD stable, and shows the address it will name.
    await waitFor(() => expect(screen.getByLabelText('Pay with')).toHaveValue(USDC_KEY))
    expect(screen.getByTestId('trd-auto-quote')).toHaveTextContent(USDC.address)
    expect(screen.getByRole('button', { name: 'Set up' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Number of buys'), { target: { value: '2.5' } })
    expect(screen.getByRole('button', { name: 'Set up' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Number of buys'), { target: { value: '10' } })
    fireEvent.change(screen.getByLabelText('Only buy below ($)'), { target: { value: '0.02' } })
    fireEvent.click(screen.getByRole('button', { name: 'Buy $50 of DEGEN on a schedule' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.dca.create')).toEqual([
        {
          chainId: 8453,
          token: DEGEN.address,
          quote: USDC.address,
          usdPerRun: 50,
          everySeconds: 86400,
          runsMax: 10,
          maxPriceUsd: 0.02,
          wallet: WALLET_A,
          initiator: 'manual',
        },
      ]),
    )
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Set up'))
    await screen.findByTestId('trd-automations')
  })

  it('a trailing stop on a position, and a buy trigger on a token', async () => {
    const rpc = tradingRpc()
      .handle('trading.tokens.search', { tokens: [DEGEN] })
      .handle('trading.trigger.create', () => {
        throw signCancelled()
      })
    renderWeb(<TradingPage />, { rpc })
    await openAutomate(/Price trigger/)
    await pickHolding('Position', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Fires when the price'), { target: { value: 'trail' } })
    fireEvent.change(screen.getByLabelText('Trail (%)'), { target: { value: '8' } })
    fireEvent.change(screen.getByLabelText('Sell (% of the position)'), {
      target: { value: '50' },
    })
    // Selling the USD stable itself: it is sold for the network's coin, as
    // the gateway would choose, and the token itself is not on offer.
    const sellFor = screen.getByLabelText('Sell for')
    expect(sellFor).toHaveValue(ETH_KEY)
    expect(within(sellFor).queryByRole('option', { name: 'USDC' })).toBeNull()
    expect(screen.getByTestId('trd-auto-quote')).toHaveTextContent(ETH.address)
    fireEvent.click(screen.getByRole('button', { name: 'Arm the trigger on USDC' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.trigger.create')).toEqual([
        {
          chainId: 8453,
          kind: 'sell',
          token: USDC.address,
          quote: ETH.address,
          direction: 'trail',
          trailPct: 8,
          amountPct: 50,
          wallet: WALLET_A,
          initiator: 'manual',
        },
      ]),
    )
    // The sheet was closed: the form stands, nothing is said.
    expect(screen.getByTestId('trd-auto-trigger')).toBeInTheDocument()
    expect(screen.queryByTestId('trd-auto-problem')).toBeNull()

    // A buy cannot trail: the choice goes away with the kind.
    fireEvent.change(screen.getByLabelText('When it fires'), { target: { value: 'buy' } })
    expect(screen.getByLabelText('Fires when the price')).toHaveValue('below')
    fireEvent.change(screen.getByLabelText('Token'), { target: { value: 'DEG' } })
    fireEvent.click(await screen.findByRole('button', { name: /^DEGEN\b/ }))
    fireEvent.change(screen.getByLabelText('Price'), { target: { value: '-10%' } })
    fireEvent.change(screen.getByLabelText('Spend ($)'), { target: { value: '25' } })
    expect(screen.getByLabelText('Pay with')).toHaveValue(USDC_KEY)
    fireEvent.click(screen.getByRole('button', { name: 'Arm the trigger on DEGEN' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.trigger.create').at(-1)).toEqual({
        chainId: 8453,
        kind: 'buy',
        token: DEGEN.address,
        quote: USDC.address,
        direction: 'below',
        price: '-10%',
        amountUsd: 25,
        wallet: WALLET_A,
        initiator: 'manual',
      }),
    )
    // Another choice is the one sent.
    fireEvent.change(screen.getByLabelText('Pay with'), { target: { value: ETH_KEY } })
    expect(screen.getByTestId('trd-auto-quote')).toHaveTextContent(ETH.address)
    fireEvent.click(screen.getByRole('button', { name: 'Arm the trigger on DEGEN' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.trigger.create').at(-1)).toMatchObject({ quote: ETH.address }),
    )
    // "Not chosen" names none, says so, and stays that way.
    fireEvent.change(screen.getByLabelText('Pay with'), { target: { value: '' } })
    expect(screen.queryByTestId('trd-auto-quote')).toBeNull()
    expect(screen.getByText(/names no token here/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Arm the trigger on DEGEN' }))
    await waitFor(() => expect(rpc.callsTo('trading.trigger.create')).toHaveLength(4))
    expect(rpc.callsTo('trading.trigger.create').at(-1)).not.toHaveProperty('quote')
    // An alert trades nothing: it has no such choice and names nothing.
    fireEvent.change(screen.getByLabelText('When it fires'), { target: { value: 'alert' } })
    expect(screen.queryByLabelText('Pay with')).toBeNull()
    expect(screen.queryByLabelText('Sell for')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Arm the trigger on DEGEN' }))
    await waitFor(() => expect(rpc.callsTo('trading.trigger.create')).toHaveLength(5))
    expect(rpc.callsTo('trading.trigger.create').at(-1)).toEqual({
      chainId: 8453,
      kind: 'alert',
      token: DEGEN.address,
      direction: 'below',
      price: '-10%',
      wallet: WALLET_A,
      initiator: 'manual',
    })
  })

  it('a wallet that holds nothing to pay with names no token, and says so', async () => {
    const rpc = tradingRpc()
      .handle('trading.portfolio', portfolio({ holdings: [] }))
      .handle('trading.tokens.search', { tokens: [DEGEN] })
      .handle('trading.dca.create', { mandate: { id: 'dca_9' } })
    renderWeb(<TradingPage />, { rpc })
    await openAutomate()
    fireEvent.change(screen.getByLabelText('Buy'), { target: { value: 'DEG' } })
    fireEvent.click(await screen.findByRole('button', { name: /^DEGEN\b/ }))
    fireEvent.change(screen.getByLabelText('Each buy ($)'), { target: { value: '50' } })
    fireEvent.change(screen.getByLabelText('Number of buys'), { target: { value: '3' } })
    expect(screen.getByLabelText('Pay with')).toHaveValue('')
    expect(screen.getByText(/names no token here/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Buy $50 of DEGEN on a schedule' }))
    await waitFor(() => expect(rpc.callsTo('trading.dca.create')).toHaveLength(1))
    expect(rpc.callsTo('trading.dca.create')[0]).not.toHaveProperty('quote')
  })

  it('a bracket takes a take-profit and one kind of stop', async () => {
    const rpc = tradingRpc().handle('trading.bracket.create', { bracket: { id: 'brk_9' } })
    renderWeb(<TradingPage />, { rpc })
    await openAutomate(/Bracket/)
    await pickHolding('Position', USDC_KEY)
    fireEvent.change(screen.getByLabelText('Take profit at'), { target: { value: '+20%' } })
    expect(screen.getByRole('button', { name: 'Set up' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Stop loss at'), { target: { value: '0.95' } })
    fireEvent.click(screen.getByRole('button', { name: 'Arm the bracket on USDC' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.bracket.create')).toEqual([
        {
          chainId: 8453,
          token: USDC.address,
          quote: ETH.address,
          takeProfit: '+20%',
          stopLoss: '0.95',
          amountPct: 100,
          wallet: WALLET_A,
          initiator: 'manual',
        },
      ]),
    )
  })

  it('reads a price line and a positive figure strictly', () => {
    expect(parsePriceLine(' 3800 ')).toBe('3800')
    expect(parsePriceLine('-10%')).toBe('-10%')
    expect(parsePriceLine('+15.5%')).toBe('+15.5%')
    for (const bad of ['', '0', '-3800', '+3800', '10 %', '1e3', '$5', '0%', 'abc'])
      expect(parsePriceLine(bad)).toBeNull()
    expect(positive('50')).toBe(50)
    expect(positive(' 0.5 ')).toBe(0.5)
    for (const bad of ['', '0', '-1', 'x']) expect(positive(bad)).toBeNull()
  })
})
