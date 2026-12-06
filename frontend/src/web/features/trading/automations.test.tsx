// Standing orders on a paired browser: the controls on what is already
// there, and the forms that set up a recurring buy, a trigger and a bracket.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import { ETH, USDC, WALLET_A, portfolio, token, tradingRpc } from '@/test/web-trading'
import { parsePriceLine } from './AutomateView'
import { positive } from './AutomationControls'
import { reloadBalancePrivacy } from './safety'
import { TradingPage } from './TradingPage'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const DEGEN = token('DEGEN', { name: 'Degen' })
const USDC_KEY = `8453:${USDC.address.toLowerCase()}`
const ETH_KEY = `8453:${ETH.address.toLowerCase()}`

const MANDATE = {
  id: 'dca_1',
  name: 'Weekly ETH',
  status: 'active',
  chain: { id: 8453 },
  token: ETH,
  schedule: { everySeconds: 604800, label: 'every week' },
  budget: { usdPerRun: 50, spentUsd: 100, capUsd: 500 },
}
const TRIGGER = {
  id: 'trg_1',
  name: 'Stop',
  kind: 'sell',
  status: 'armed',
  chain: { id: 8453 },
  token: ETH,
  condition: { label: 'below $3,000' },
  action: { label: 'sell 100%' },
}
const BRACKET = {
  id: 'brk_1',
  name: 'ETH bracket',
  kind: 'sell',
  status: 'paused',
  chain: { id: 8453 },
  token: ETH,
  lines: { takeProfitLabel: '$4,000', stopLossLabel: '$2,800' },
}

function signCancelled(): Error {
  const err = new Error('Cancelled. Nothing was signed.')
  err.name = 'SignCancelled'
  return err
}

function autoRpc() {
  return tradingRpc()
    .handle('trading.dca.list', { mandates: [MANDATE] })
    .handle('trading.trigger.list', { triggers: [TRIGGER] })
    .handle('trading.bracket.list', { brackets: [BRACKET] })
}

async function openOrders() {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: /orders/i }))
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

describe('controls on a standing order', () => {
  it('are not offered off a paired browser', async () => {
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
    renderWeb(<TradingPage />, { rpc: autoRpc() })
    await openOrders()
    await screen.findByTestId('trd-automation-dca')
    expect(screen.queryByTestId('trd-controls')).toBeNull()
  })

  it('pause, buy now and stop a recurring buy; stopping asks first', async () => {
    const rpc = autoRpc()
    for (const m of ['pause', 'run', 'stop']) rpc.handle(`trading.dca.${m}`, {})
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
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
    await openOrders()
    const trigger = await screen.findByTestId('trd-automation-trigger')
    fireEvent.click(within(trigger).getByRole('button', { name: 'Fire now' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.trigger.fire')).toEqual([{ triggerId: 'trg_1' }]),
    )
    const bracket = screen.getByTestId('trd-automation-bracket')
    expect(within(bracket).queryByRole('button', { name: 'Pause' })).toBeNull()
    fireEvent.click(within(bracket).getByRole('button', { name: 'Resume' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.bracket.resume')).toEqual([{ bracketId: 'brk_1' }]),
    )
    fireEvent.click(within(bracket).getByRole('button', { name: 'Stop out now' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.bracket.fire')).toEqual([{ bracketId: 'brk_1', leg: 'sl' }]),
    )
  })

  it('offers nothing on one that has ended', async () => {
    const rpc = autoRpc().handle('trading.dca.list', {
      mandates: [{ ...MANDATE, status: 'completed' }],
    })
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
    const row = await screen.findByTestId('trd-automation-dca')
    expect(within(row).queryByTestId('trd-controls')).toBeNull()
  })

  it('changes a recurring buy by sending only what changed', async () => {
    const rpc = autoRpc().handle('trading.dca.update', {})
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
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
    await openOrders()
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
    await screen.findByTestId('trd-orders')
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
