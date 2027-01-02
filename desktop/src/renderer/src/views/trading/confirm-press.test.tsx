// Confirm swap and Confirm bridge: a press takes only a price that was there to be read
// (lib/answer-press.ts). The engine answers `trading.price_moved` when it will not fill at
// the price that was confirmed, and the sheet stays open and asks for another.
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useLayoutEffect, useState } from 'react'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { pressClock } from '~/test/press-clock'
import { ConfirmBridge } from './ConfirmBridge'
import { ConfirmSwap } from './ConfirmSwap'
import { ETH, quote, renderDesk, USDC, WALLET } from './test-utils'
import type { BridgeQuote } from './types'

const rpcCall = vi.fn<(...args: unknown[]) => Promise<unknown>>()
vi.mock('@/app/providers', () => ({
  useRpc: () => ({ call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }),
}))
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

/** The engine refuses the price, now. */
let refuse = () => {}
beforeEach(() => {
  rpcCall.mockReset()
  rpcCall.mockImplementation(
    () =>
      new Promise((_, reject) => {
        refuse = () => reject(Object.assign(new Error('moved'), { code: 'trading.price_moved' }))
      }),
  )
})

const onRefresh = vi.fn()
const onClose = vi.fn()
/** What the ticket behind the sheet has: the last price, and whether it asks for one. */
let ticket: (next: { out?: string; asking: boolean }) => void = () => {}
/** The ticket has just been drawn with this price. */
let drawn: (out: string) => void = () => {}
/** The ticket is about something else by now: another wallet pays there. */
let leave = () => {}

describe.each(['swap', 'bridge'])('Confirm %s', (kind) => {
  function Ticket({ valueUsd, age }: { valueUsd: number; age: number }) {
    const [{ out, at, asking }, set] = useState(() => ({
      out: '250',
      at: Date.now() - age,
      asking: false,
    }))
    const [gone, setGone] = useState(false)
    leave = () => setGone(true)
    useLayoutEffect(() => drawn(out), [out])
    ticket = (next) =>
      set((was) => ({
        out: next.out ?? was.out,
        // Each price of the ticket has a time of its own.
        at: next.out === undefined ? was.at : Math.max(was.at + 1, Date.now()),
        asking: next.asking,
      }))
    const price = quote({ amountOut: out, minOut: out, valueUsd, expiresAt: at + 15_000 })
    const shared = {
      ...{ fetchedAt: at, wallet: WALLET, gone, tokenIn: ETH, tokenOut: USDC, amount: '0.1' },
      ...{ refreshing: asking, onRefresh, onClose, onSent: vi.fn() },
    }
    return kind === 'swap' ? (
      <ConfirmSwap {...shared} quote={price} slippagePct={undefined} />
    ) : (
      <ConfirmBridge
        {...shared}
        quote={
          {
            ...price,
            originChainId: 8453,
            destinationChainId: 4663,
            expectedOut: out,
            expectedOutRaw: `${out}000000`,
            minOutRaw: `${Number(out) - 1}000000`,
            timeEstimateSeconds: 20,
          } as unknown as BridgeQuote
        }
      />
    )
  }
  const open = ({ valueUsd = 25, age = 0 } = {}) => {
    onRefresh.mockReset()
    onRefresh.mockImplementation(() => ticket({ asking: true }))
    onClose.mockReset()
    drawn = () => {}
    const hand = pressClock()
    renderDesk(<Ticket valueUsd={valueUsd} age={age} />)
    return hand
  }
  const confirm = () => screen.getByTestId('confirm-send')
  const sent = () =>
    rpcCall.mock.calls.filter(([method]) => /\.(swap|create)$/.test(String(method))).length
  const refused = () => act(async () => refuse())
  const lands = (out: string) => act(() => ticket({ out, asking: false }))

  it.each([
    [20, 0, 120],
    [20, 100, 200],
    [20, 100, 300],
    [100, 100, 420],
    [250, 0, 300],
    [550, 0, 600],
    [550, 100, 900],
    [550, 400, 1300],
  ])(
    'refused after %i ms, a new price %i ms later, a second click at %i ms: not sent',
    async (answer, price, gap) => {
      const hand = open()
      hand.pause()
      fireEvent.click(confirm())
      await act(async () => {})
      hand.pass(answer)
      await refused()
      expect(confirm()).toBeDisabled()
      hand.pass(price)
      lands('199')
      expect(screen.getByRole('alertdialog')).toHaveTextContent('199')
      expect(confirm()).toBeEnabled()
      hand.pass(gap - answer - price)
      fireEvent.click(confirm())
      await act(async () => {})
      expect(sent()).toBe(1)
      hand.pause()
      fireEvent.click(confirm())
      await act(async () => {})
      expect(sent()).toBe(2)
    },
  )

  it('confirms nothing while another price is on its way, whoever asked', async () => {
    const hand = open()
    fireEvent.click(screen.getByTestId('confirm-refresh-quote'))
    expect(confirm()).toBeDisabled()
    hand.pass(5_000)
    fireEvent.click(confirm())
    expect(sent()).toBe(0)
    lands('251')
    expect(confirm()).toBeEnabled()
  })

  it('takes the price that was asked for, not one that was there already', () => {
    open()
    // The ticket asks by itself every few seconds; the sheet keeps what was read.
    lands('240')
    expect(screen.getByRole('alertdialog')).not.toHaveTextContent('240')
    onRefresh.mockImplementation(() => {})
    fireEvent.click(screen.getByTestId('confirm-refresh-quote'))
    // Asked for, but the ticket has not begun yet.
    expect(screen.getByRole('alertdialog')).not.toHaveTextContent('240')
    expect(confirm()).toBeDisabled()
    act(() => ticket({ asking: true }))
    lands('199')
    expect(screen.getByRole('alertdialog')).toHaveTextContent('199')
  })

  it('waits for the price asked for, though another came between the press and the refusal', async () => {
    const hand = open()
    hand.pause()
    fireEvent.click(confirm())
    await act(async () => {})
    hand.pass(5_000)
    lands('240')
    hand.pass(500)
    await refused()
    expect(screen.getByRole('alertdialog')).not.toHaveTextContent('240')
    expect(confirm()).toBeDisabled()
    hand.pass(750)
    fireEvent.click(confirm())
    await act(async () => {})
    expect(sent()).toBe(1)
    lands('199')
    expect(screen.getByRole('alertdialog')).toHaveTextContent('199')
    expect(confirm()).toBeEnabled()
  })

  it('closes when its ticket goes over to another wallet, and sends nothing any more', async () => {
    const hand = open()
    hand.pause()
    act(() => leave())
    expect(onClose).toHaveBeenCalled()
    fireEvent.click(confirm())
    await act(async () => {})
    expect(sent()).toBe(0)
  })

  it('stays for a send that is on its way, and closes after it', async () => {
    const hand = open()
    hand.pause()
    fireEvent.click(confirm())
    await waitFor(() => expect(confirm()).toBeDisabled())
    act(() => leave())
    expect(onClose).not.toHaveBeenCalled()
    await refused()
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('is not sent again by a press right after it failed', async () => {
    let fail = () => {}
    rpcCall.mockImplementation(() => new Promise((_, no) => (fail = () => no(new Error('no')))))
    const hand = open()
    hand.pause()
    fireEvent.click(confirm())
    await waitFor(() => expect(confirm()).toBeDisabled())
    hand.pass(900)
    fail()
    await waitFor(() => expect(confirm()).toBeEnabled())
    hand.pass(50)
    fireEvent.click(confirm())
    await act(async () => {})
    expect(sent()).toBe(1)
    hand.pause()
    fireEvent.click(confirm())
    await act(async () => {})
    expect(sent()).toBe(2)
  })

  it('keeps the focus while the price gets old, and Escape closes the sheet', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    onTestFinished(() => void vi.useRealTimers())
    const hand = open()
    const user = userEvent.setup()
    hand.pause()
    for (let i = 0; i < 20 && document.activeElement !== confirm(); i++) await user.tab()
    act(() => void vi.advanceTimersByTime(16_000))
    expect(screen.getByTestId('confirm-refresh')).toHaveFocus()
    await user.keyboard('{Escape}')
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('closes with Escape, also when the button that had the focus is switched off', async () => {
    const hand = open({ age: 60_000 })
    const user = userEvent.setup()
    hand.pause()
    // The ticket asks, and the answer takes its time: a browser drops the focus by itself.
    act(() => (document.activeElement as HTMLElement).blur())
    act(() => ticket({ asking: true }))
    expect(screen.getByTestId('confirm-refresh')).toBeDisabled()
    // An Escape in something else, such as an open menu, is not for the sheet.
    const other = document.body.appendChild(document.createElement('input'))
    other.focus()
    await user.keyboard('{Escape}')
    expect(onClose).not.toHaveBeenCalled()
    other.remove()
    expect(document.body).toHaveFocus()
    await user.keyboard('{Escape}')
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('asks for a price only once', () => {
    const hand = open({ age: 60_000 })
    hand.pause()
    act(() => ticket({ asking: true }))
    fireEvent.click(screen.getByTestId('confirm-refresh'))
    expect(onRefresh).not.toHaveBeenCalled()
  })

  it.each([
    ['with the mouse', fireEvent.pointerDown, fireEvent.pointerUp, {}],
    ['with Space', fireEvent.keyDown, fireEvent.keyUp, { key: ' ' }],
  ])(
    'a press %s that begins right after a new price and is held: not sent',
    async (_how, down, up, of) => {
      const hand = open()
      const field = document.body.appendChild(document.createElement('input'))
      onTestFinished(() => field.remove())
      const press = async (held: number) => {
        down(confirm(), of)
        hand.pass(held)
        if (held > 500) {
          // Nothing else ends it: another key, the field that had the focus until now, or the
          // window that loses it. A Space that is still held then repeats.
          fireEvent.keyUp(confirm(), { key: 'Shift' })
          fireEvent.blur(field)
          fireEvent.blur(window)
          await new Promise((done) => setTimeout(done))
          if ('key' in of) fireEvent.keyDown(confirm(), { ...of, repeat: true })
        }
        await new Promise((done) => setTimeout(done))
        up(confirm(), of)
        fireEvent.click(confirm(), { detail: 'key' in of ? 0 : 1 })
        await act(async () => {})
      }
      const user = userEvent.setup()
      hand.pause()
      while (document.activeElement !== confirm()) await user.tab()
      fireEvent.click(screen.getByTestId('confirm-refresh-quote'))
      hand.pass(900)
      lands('199')
      hand.pass(20)
      await press(600)
      expect(sent()).toBe(0)
      hand.pause()
      await press(80)
      expect(sent()).toBe(1)
    },
  )

  it.each([
    ['tapped', 0],
    ['kept', 1],
  ])(
    'Space held since right after a new price, Shift %s meanwhile: not sent',
    async (_how, kept) => {
      const shift = { key: 'Shift', code: 'ShiftLeft' }
      const space = { key: ' ', code: 'Space' }
      const hand = open()
      const user = userEvent.setup()
      hand.pause()
      while (document.activeElement !== confirm()) await user.tab()
      fireEvent.click(screen.getByTestId('confirm-refresh-quote'))
      hand.pass(900)
      lands('199')
      const press = async (before: number, after: number) => {
        fireEvent.keyDown(confirm(), space)
        hand.pass(before)
        fireEvent.keyDown(confirm(), shift)
        if (!kept) fireEvent.keyUp(confirm(), shift)
        hand.pass(after)
        fireEvent.keyDown(confirm(), { ...space, repeat: true })
        fireEvent.keyUp(confirm(), space)
        fireEvent.click(confirm(), { detail: 0 })
        await act(async () => new Promise((done) => setTimeout(done)))
      }
      hand.pass(240)
      await press(460, 400)
      expect(sent()).toBe(0)
      // Meant, and Shift touched all the same.
      hand.pause()
      await press(60, 60)
      expect(sent()).toBe(1)
    },
  )

  it.each([
    ['let go', () => fireEvent.pointerUp(document.body)],
    ['taken away', () => fireEvent.pointerCancel(window)],
    ['left with the window', () => fireEvent.blur(window)],
  ])('takes a click of a screen reader after a pointer was %s', async (_how, ends) => {
    const hand = open()
    hand.pause()
    fireEvent.pointerDown(document.body)
    ends()
    await new Promise((done) => setTimeout(done))
    fireEvent.click(screen.getByTestId('confirm-refresh-quote'))
    hand.pass(900)
    lands('199')
    await new Promise(requestAnimationFrame)
    hand.pause()
    fireEvent.click(confirm())
    await act(async () => {})
    expect(sent()).toBe(1)
  })

  it('waits for the price asked for, though another was drawn in the moment of the refusal', async () => {
    const hand = open()
    hand.pause()
    fireEvent.click(confirm())
    await act(async () => {})
    // As in a browser: React does the rest of its work a moment after it has drawn.
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', false)
    onTestFinished(() => void vi.unstubAllGlobals())
    drawn = (out) => out === '240' && refuse()
    ticket({ out: '240', asking: false })
    await vi.waitFor(() => expect(onRefresh).toHaveBeenCalled())
    await new Promise((done) => setTimeout(done, 20))
    expect(screen.getByRole('alertdialog')).not.toHaveTextContent('240')
    expect(confirm()).toBeDisabled()
  })

  it('is one button all along, for the next Tab of a hand that pressed it', async () => {
    const hand = open({ age: 60_000 })
    const button = screen.getByTestId('confirm-refresh')
    hand.pause()
    fireEvent.click(button)
    lands('251')
    expect(confirm()).toBe(button)
    hand.pause()
    fireEvent.click(confirm())
    await act(async () => {})
    await refused()
    lands('199')
    expect(confirm()).toBe(button)
  })

  it('sends the figures that were read, not those of a price that came since', async () => {
    const hand = open()
    lands('240')
    hand.pause()
    fireEvent.click(confirm())
    await act(async () => {})
    expect(rpcCall.mock.calls.at(-1)?.[1]).toMatchObject({
      expectedOutRaw: '250000000',
      minOutRaw: kind === 'swap' ? '250000000' : '249000000',
    })
  })

  it('leaves a way on when no new price comes', () => {
    const hand = open()
    fireEvent.click(screen.getByTestId('confirm-refresh-quote'))
    act(() => ticket({ asking: false }))
    // The old price is not confirmed after another was asked for.
    expect(confirm()).toBeDisabled()
    fireEvent.click(screen.getByTestId('confirm-refresh-quote'))
    expect(onRefresh).toHaveBeenCalledTimes(2)
    lands('251')
    hand.pause()
    fireEvent.click(confirm())
    fireEvent.click(screen.getAllByRole('button', { name: 'Cancel' }).at(-1)!)
    expect(onClose).toHaveBeenCalled()
  })

  it.each([120, 200, 300, 420])(
    'a new price in the place of Refresh, a second click %i ms later: not sent',
    (gap) => {
      const hand = open({ age: 60_000 })
      hand.pause()
      fireEvent.click(screen.getByTestId('confirm-refresh'))
      hand.pass(60)
      lands('251')
      hand.pass(gap - 60)
      fireEvent.click(confirm())
      expect(sent()).toBe(0)
    },
  )

  it.each([
    ['199', ''],
    ['250', 'confirm'],
    ['251', 'confirm'],
  ])('a price of %s after 250 leaves the typed word at "%s"', (out, word) => {
    open({ valueUsd: 2_500 })
    fireEvent.change(screen.getByTestId('confirm-retype'), { target: { value: 'confirm' } })
    expect(confirm()).toBeEnabled()
    fireEvent.click(screen.getByTestId('confirm-refresh-quote'))
    lands(out)
    expect(screen.getByTestId('confirm-retype')).toHaveValue(word)
    expect((confirm() as HTMLButtonElement).disabled).toBe(word === '')
  })

  it('⌘↵ follows the same rule, and asks for a price when that is old', async () => {
    const hand = open()
    const press = () =>
      fireEvent.keyDown(screen.getByRole('alertdialog'), { key: 'Enter', metaKey: true })
    hand.pass(200)
    press()
    await act(async () => {})
    expect(sent()).toBe(0) // the sheet has just come
    hand.pause()
    press()
    await act(async () => {})
    expect(sent()).toBe(1)
    hand.pass(20)
    await refused()
    lands('199')
    hand.pass(200)
    press()
    await act(async () => {})
    expect(sent()).toBe(1)
    hand.pause()
    press()
    await act(async () => {})
    expect(sent()).toBe(2)
  })

  it('⌘↵ on a price that is too old asks for another and sends nothing', async () => {
    const hand = open({ age: 60_000 })
    hand.pause()
    fireEvent.keyDown(screen.getByRole('alertdialog'), { key: 'Enter', metaKey: true })
    await act(async () => {})
    expect(onRefresh).toHaveBeenCalledTimes(1)
    expect(sent()).toBe(0)
  })

  it('one Enter of a hand that came with Tab sends once', async () => {
    const hand = open()
    const user = userEvent.setup()
    hand.pause()
    for (let i = 0; i < 20 && document.activeElement !== confirm(); i++) await user.tab()
    hand.pause()
    await user.keyboard('{Enter}')
    expect(sent()).toBe(1)
  })
})
