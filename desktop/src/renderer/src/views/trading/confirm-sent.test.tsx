// What becomes of a swap or a bridge that is on its way while the ticket behind its sheet
// goes over to another wallet, as the primary one was changed elsewhere: the sheet stays as it
// was sent, and the person is told what came of it.
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { DEFAULT_SETTINGS } from '@shared/settings'
import { resetBiometricGateForTests } from '~/lib/biometric-gate'
import { useSettings } from '~/stores/settings'
import { pressClock } from '~/test/press-clock'
import { BridgePanel } from './BridgePanel'
import { SwapPanel } from './SwapPanel'
import { bridgeOrder, ETH, quote, renderDesk, USDC, WALLET } from './test-utils'

const rpcCall = vi.fn<(method: string, params: Record<string, unknown>) => Promise<unknown>>()
vi.mock('@/app/providers', () => ({
  useRpc: () => ({ call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }),
}))
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const touch = vi.hoisted(() => vi.fn())
vi.mock('~/lib/desktop-api', () => ({
  desktopApi: () => ({ app: { authenticate: touch } }),
  isDesktop: () => true,
}))

const SECOND = { ...WALLET, address: '0x3333333333333333333333333333333333333333', label: 'Second' }

const withTouchId = (touchId: 'all' | 'off') =>
  useSettings.setState({
    loaded: true,
    settings: { ...structuredClone(DEFAULT_SETTINGS), security: { touchId } },
  })

beforeEach(() => {
  rpcCall.mockReset()
  resetBiometricGateForTests()
  withTouchId('off')
  Object.values(toast).forEach((say) => vi.mocked(say).mockClear())
})
afterEach(() => useSettings.setState({ settings: structuredClone(DEFAULT_SETTINGS) }))

describe.each(['swap', 'bridge'])('a %s on its way', (kind) => {
  const write = kind === 'swap' ? 'trading.swap' : 'trading.bridge.create'
  const onSent = vi.fn()
  const sheet = () => screen.queryByRole('alertdialog')
  const button = () => screen.getByTestId('confirm-send')
  const review = () => screen.getByTestId(`${kind}-review`)
  const sent = () => rpcCall.mock.calls.filter(([method]) => method === write)
  let answer: (value: unknown) => void = () => {}
  let fail: (error: unknown) => void = () => {}

  /** The ticket of the first wallet with its sheet open. The second has no price as a rule. */
  async function open({ priced = false } = {}) {
    onSent.mockClear()
    rpcCall.mockImplementation((method, params) => {
      const payer = params.wallet ?? (params.wallets as string[] | undefined)?.[0]
      const price = { ...quote(), expectedOut: '250.12', originChainId: 8453 }
      const bridged = { ...price, destinationChainId: 4663, timeEstimateSeconds: 2, feesUsd: 0 }
      if (method === write) {
        return new Promise((yes, no) => {
          answer = yes
          fail = no
        })
      }
      if (!/quote$/.test(method)) return Promise.resolve({})
      if (payer === SECOND.address && !priced) return new Promise(() => {})
      return Promise.resolve(kind === 'swap' ? price : { quote: bridged })
    })
    const ticket = (primary: string, wallets = [WALLET, SECOND]) => {
      const shared = { wallets, primary, selectedWallet: 'all', unlocked: true, onSent }
      const prefill = { chainId: 8453, tokenIn: ETH, tokenOut: USDC, seq: 1 }
      return kind === 'swap' ? (
        <SwapPanel {...shared} provider="aggregator" prefill={prefill} />
      ) : (
        <BridgePanel {...shared} />
      )
    }
    const hand = pressClock()
    const { rerender, client } = renderDesk(ticket(WALLET.address))
    fireEvent.change(screen.getByLabelText('Amount'), { target: { value: '0.1' } })
    await waitFor(() => expect(review()).toBeEnabled())
    fireEvent.click(review())
    hand.pause()
    return { hand, client, pays: (w = [WALLET, SECOND]) => rerender(ticket(SECOND.address, w)) }
  }
  const order = { orderId: 'o9', status: 'submitted' }
  const filled = () =>
    kind === 'swap' ? { orders: [order] } : { order: bridgeOrder({ status: 'submitted' }) }

  /** As it was sent, and nothing can be pressed. */
  function expectStays() {
    expect(sheet()).toHaveTextContent('Main')
    expect(sheet()).not.toHaveTextContent('Second')
    expect(sheet()).toHaveTextContent('250.12')
    expect(button()).toBeDisabled()
    expect(button()).toHaveTextContent('Sending…')
  }
  async function expectClosedForGood() {
    await waitFor(() => expect(sheet()).toBeNull())
    await act(async () => {})
    expect(sheet()).toBeNull()
    expect(sent()).toHaveLength(1)
  }

  it.each([
    ['pays', undefined],
    ['is the only one left', [SECOND]],
  ])('succeeds after another wallet %s', async (_how, wallets) => {
    const { pays } = await open()
    fireEvent.click(button())
    await waitFor(() => expect(sent()).toHaveLength(1))
    pays(wallets)
    expectStays()
    await act(async () => answer(filled()))
    expect(toast.success).toHaveBeenCalledOnce()
    expect(onSent).toHaveBeenCalledOnce()
    expect(screen.getByLabelText('Amount')).toHaveValue('')
    expect(review()).toBeDisabled()
    await expectClosedForGood()
  })

  it.each([
    ['trading.rpc', false],
    ['trading.rpc', true],
    ['trading.price_moved', false],
    ['trading.price_moved', true],
  ])('fails (%s), the other wallet has a price: %s', async (code, priced) => {
    const { pays } = await open({ priced })
    fireEvent.click(button())
    await waitFor(() => expect(sent()).toHaveLength(1))
    pays()
    if (priced) await waitFor(() => expect(review()).toBeEnabled())
    expectStays()
    await act(async () => fail(Object.assign(new Error('no luck'), { code })))
    const [said] = vi.mocked(toast.error).mock.calls.map(([words]) => String(words))
    expect(said ?? '').toContain('no luck')
    // Not "re-quoting": the next price would be the other wallet's.
    expect(toast.warning).not.toHaveBeenCalled()
    expect(onSent).not.toHaveBeenCalled()
    await expectClosedForGood()
  })

  it('is told of, also when the wallet changes in the moment of the press', async () => {
    const { pays } = await open()
    // No time in between: the call has not been noted as under way yet.
    fireEvent.click(button())
    pays()
    await waitFor(() => expect(sent()).toHaveLength(1))
    expectStays()
    await act(async () => answer(filled()))
    expect(toast.success).toHaveBeenCalledOnce()
    expect(onSent).toHaveBeenCalledOnce()
  })

  it.each(['is on its way', 'is refused'])(
    'says nothing of the price of the other wallet: it %s',
    async (how) => {
      const { pays } = await open()
      const usual = rpcCall.getMockImplementation()!
      rpcCall.mockImplementation((method, params) =>
        how === 'is refused' && /quote$/.test(method) && params.wallet === SECOND.address
          ? Promise.reject(new Error('not enough in Second'))
          : usual(method, params),
      )
      fireEvent.click(button())
      await waitFor(() => expect(sent()).toHaveLength(1))
      pays()
      const asked = () =>
        rpcCall.mock.calls.filter(([, p]) => p.wallet === SECOND.address && 'initiator' in p)
      await waitFor(() => expect(asked()).not.toHaveLength(0))
      await act(async () => {})
      expectStays()
      expect(screen.queryByTestId('confirm-quote-error')).toBeNull()
      expect(sheet()!.querySelector('.animate-spin')).toBeNull()
    },
  )

  it('has its sheet on the screen for as long as Touch ID asks', async () => {
    withTouchId('all')
    let finger: (result: unknown) => void = () => {}
    touch.mockImplementation(() => new Promise((ok) => (finger = ok)))
    const { pays } = await open()
    fireEvent.click(button())
    await waitFor(() => expect(touch).toHaveBeenCalled())
    pays()
    expectStays()
    await act(async () => finger({ ok: true }))
    await waitFor(() => expect(sent()).toHaveLength(1))
    expect(JSON.stringify(sent()[0])).toContain(WALLET.address)
    expectStays()
    await act(async () => answer(filled()))
    expect(toast.success).toHaveBeenCalledOnce()
    expect(onSent).toHaveBeenCalledOnce()
    await expectClosedForGood()
  })

  it('keeps the price it was sent at, also when that gets old', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    onTestFinished(() => void vi.useRealTimers())
    const { hand } = await open()
    fireEvent.click(button())
    await vi.waitFor(() => expect(button()).toBeDisabled())
    act(() => void vi.advanceTimersByTime(60_000))
    hand.pause()
    expectStays()
    expect(screen.queryByTestId('confirm-refresh')).toBeNull()
  })

  it('stays when the ledger spells an address in another way', async () => {
    const { client } = await open()
    const usual = rpcCall.getMockImplementation()!
    const token = { ...ETH, address: ETH.address.replace('x', 'X') }
    rpcCall.mockImplementation((method, params) =>
      method === 'wallet.balances'
        ? Promise.resolve({ balances: [{ chainId: 8453, token, raw: '1', amount: '1' }] })
        : usual(method, params),
    )
    await act(() => client.invalidateQueries({ queryKey: ['trading', 'balances'] }))
    // The ticket has it: Max is there now.
    await screen.findByRole('button', { name: 'Max', hidden: true })
    expect(sheet()).toHaveTextContent('250.12')
  })

  it('closes at once when nothing was sent, and does not come back', async () => {
    const { pays } = await open()
    pays()
    await waitFor(() => expect(sheet()).toBeNull())
    expect(sent()).toHaveLength(0)
  })
})
