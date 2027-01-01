import '@/test/web'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSignPrompt, type SignPrompt } from '@/lib/sign-prompt'
import { renderShell, resetShellState } from '@/test/web-shell'
import { answerRow } from '@/lib/answer-press'
import { SignRequestSheet } from './SignRequestSheet'

function ask(change: Partial<SignPrompt> = {}) {
  const prompt: SignPrompt = {
    method: 'config.patch',
    lines: null,
    rows: [{ path: 'patch.prompt_cache.mode', value: 'auto' }],
    secrets: [],
    phase: 'ready',
    problem: null,
    confirm: vi.fn(),
    cancel: vi.fn(),
    ...change,
  }
  useSignPrompt.setState({ prompt })
  return prompt
}
function open(change?: Partial<SignPrompt>) {
  const prompt = ask(change)
  render(<SignRequestSheet />)
  return prompt
}

afterEach(() => useSignPrompt.setState({ prompt: null }))

describe('SignRequestSheet', () => {
  it('renders nothing while no request waits', () => {
    render(<SignRequestSheet />)
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('shows the method and every signed value, and asks on the tap', async () => {
    const user = userEvent.setup()
    const prompt = open()
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    expect(screen.getByText('config.patch')).toBeInTheDocument()
    expect(screen.getByText('patch.prompt_cache.mode')).toBeInTheDocument()
    expect(screen.getByText('auto')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Confirm with passkey' }))
    expect(prompt.confirm).toHaveBeenCalledTimes(1)
    expect(prompt.cancel).not.toHaveBeenCalled()
  })

  it('shows a value an agent wrote as characters, never as markup', () => {
    open({
      rows: [{ path: 'note', value: '<img src=x onerror=alert(1)> **bold** [x](javascript:1)' }],
    })
    const rows = screen.getByTestId('sign-rows')
    expect(rows.querySelector('img, a, strong, b')).toBeNull()
    expect(rows).toHaveTextContent('<img src=x onerror=alert(1)> **bold** [x](javascript:1)')
  })

  it('shows the terms in words, whole, above the exact values', () => {
    const wallet = '0xb671955f2d7cb117e76b5307a2829dd4f49e9866'
    open({
      method: 'trading.orders.approve',
      lines: ['Approve this order:', `Wallet: ${wallet}`, '<b>Note</b>: [x](javascript:1)'],
      rows: [{ path: 'orderId', value: 'ord_1' }],
    })
    const terms = screen.getByTestId('sign-terms')
    expect(terms).toHaveTextContent(`Wallet: ${wallet}`)
    expect(terms.querySelector('b, a')).toBeNull()
    expect(terms).toHaveTextContent('<b>Note</b>: [x](javascript:1)')
    expect(screen.getByText(/^The exact values being signed/)).toBeInTheDocument()
    expect(screen.getByTestId('sign-rows')).toHaveTextContent('ord_1')
  })

  it('keeps Confirm in view: what is signed has a limit and scrolls', () => {
    const rows = Array.from({ length: 40 }, (_, i) => ({ path: `value.${i}`, value: 'on' }))
    open({ rows })
    expect(screen.getByTestId('sign-rows')).toHaveClass('well', 'max-h-[40vh]', 'overflow-auto')
    cleanup()
    // Beside the terms in words it has less room.
    open({ rows, lines: ['Approve this order:'] })
    expect(screen.getByTestId('sign-terms')).toHaveClass('well', 'max-h-[40vh]', 'overflow-auto')
    expect(screen.getByTestId('sign-rows')).toHaveClass('well', 'max-h-[16vh]', 'overflow-auto')
  })

  it('cannot be confirmed before a nonce is held or while the passkey is asked', () => {
    open({ phase: 'preparing' })
    expect(screen.getByRole('button', { name: 'Getting ready…' })).toBeDisabled()
  })

  it('names the secrets sent beside the signature without showing them', () => {
    open({ rows: [], secrets: ['password'] })
    expect(screen.getByText(/bound to the signature, not shown: password/)).toBeInTheDocument()
    expect(screen.getByText('This request carries no values.')).toBeInTheDocument()
  })

  it('says why the last tap signed nothing and lets Cancel send nothing', async () => {
    const user = userEvent.setup()
    const prompt = open({ problem: 'dismissed' })
    expect(screen.getByRole('alert')).toHaveTextContent(/dismissed\. Nothing was sent/)
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(prompt.cancel).toHaveBeenCalledTimes(1)
    expect(prompt.confirm).not.toHaveBeenCalled()
  })
})

describe('the focus and the keys of the sheet', () => {
  const confirm = () => screen.getByRole('button', { name: 'Confirm with passkey' })
  const cancel = () => screen.getByRole('button', { name: 'Cancel' })
  const sheet = () => screen.getByRole('alertdialog')
  /** jsdom has no layout: how much there is to read, in a place 100 high. */
  const isLong = (height: number) => {
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(100)
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(height)
  }
  afterEach(() => vi.restoreAllMocks())

  it('takes the focus itself, so a key on its way signs nothing and cancels nothing', async () => {
    const user = userEvent.setup()
    const prompt = open()
    expect(sheet()).toHaveFocus()
    await user.keyboard('{Enter} {Enter}')
    expect(prompt.confirm).not.toHaveBeenCalled()
    expect(prompt.cancel).not.toHaveBeenCalled()
    expect(sheet()).toHaveFocus()
  })

  it('has what is signed as stops for Tab, by name, when it is longer than its place', async () => {
    isLong(900)
    const user = userEvent.setup()
    open({ lines: ['Approve this order:'] })
    const stops = [
      screen.getByRole('group', { name: 'What gets signed, in words' }),
      screen.getByRole('group', { name: 'The values that get signed' }),
      cancel(),
      confirm(),
    ]
    for (const stop of [...stops, stops[0]!]) {
      await user.tab()
      expect(stop).toHaveFocus()
    }
  })

  it('has no stop there when all of it is in sight', async () => {
    isLong(100)
    const user = userEvent.setup()
    open({ lines: ['Approve this order:'] })
    await user.tab()
    expect(cancel()).toHaveFocus()
    await user.tab()
    expect(confirm()).toHaveFocus()
    await user.tab()
    expect(cancel()).toHaveFocus()
  })

  it('has a stop there once its place gets too small', async () => {
    let change = () => {}
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(readonly look: () => void) {}
        observe() {
          change = this.look
        }
        disconnect() {}
      },
    )
    isLong(100)
    open()
    const list = screen.getByRole('group', { name: 'The values that get signed' })
    expect(list).not.toHaveAttribute('tabindex')
    isLong(900)
    act(() => change())
    expect(list).toHaveAttribute('tabindex', '0')
    vi.unstubAllGlobals()
  })

  it('goes back from itself to its last button, not into the page behind it', async () => {
    const user = userEvent.setup()
    open()
    await user.tab({ shift: true })
    expect(confirm()).toHaveFocus()
    await user.tab({ shift: true })
    expect(cancel()).toHaveFocus()
    cleanup()
    open({ phase: 'preparing' })
    await user.tab({ shift: true })
    expect(cancel()).toHaveFocus()
  })

  it('keeps the focus while the passkey is asked, and off Confirm after that', async () => {
    const prompt = open()
    act(() => confirm().focus())
    act(() => useSignPrompt.setState({ prompt: { ...prompt, phase: 'asking' } }))
    expect(sheet()).toHaveFocus()
    act(() => useSignPrompt.setState({ prompt: { ...prompt, problem: 'dismissed' } }))
    expect(sheet()).toHaveFocus()
  })

  describe('when it closes', () => {
    /** A button of the page with the focus. */
    const button = (name: string, place: Element = document.body) => {
      const el = place.appendChild(document.createElement('button'))
      el.textContent = name
      act(() => el.focus())
      return el
    }
    /** As a page does with the button that wrote, and a browser with its focus. */
    const disable = (el: HTMLButtonElement) => {
      act(() => el.blur())
      el.disabled = true
    }
    const opens = async () => {
      act(() => void ask())
      await screen.findByRole('alertdialog', { name: 'Confirm with your passkey' })
    }
    /** And the sheet has given the focus back, which it does a moment after it is gone. */
    const closes = () =>
      act(async () => {
        useSignPrompt.setState({ prompt: null })
        await new Promise((next) => setTimeout(next, 10))
      })
    const enable = (el: HTMLButtonElement) =>
      act(async () => {
        el.disabled = false
      })
    beforeEach(async () => {
      resetShellState()
      renderShell()
      await screen.findByRole('main')
    })
    afterEach(() => {
      vi.useRealTimers()
      document.querySelectorAll('body > button').forEach((el) => el.remove())
    })

    it('gives the focus back to the button that wrote, once that is enabled again', async () => {
      button('Older')
      const save = button('Save')
      disable(save)
      await opens()
      await closes()
      expect(document.body).toHaveFocus()
      await enable(save)
      expect(save).toHaveFocus()
      // Once: a later write of the page is not the sheet's.
      disable(save)
      await enable(save)
      expect(document.body).toHaveFocus()
    })

    it('gives it back to the latest, not to a button of its own', async () => {
      button('Older')
      const save = button('Save')
      // More places than are kept, in sheet after sheet.
      for (let i = 0; i < 4; i++) {
        save.disabled = i < 3
        await opens()
        for (const el of [cancel(), confirm()]) act(() => el.focus())
        await closes()
      }
      expect(save).toHaveFocus()
    })

    it.each(['dialog', 'alertdialog', 'menu'])(
      'gives it back past a %s that is gone',
      async (role) => {
        button('Older')
        const remove = button('Remove')
        const dialog = document.body.appendChild(document.createElement('div'))
        dialog.setAttribute('role', role)
        button('Yes, remove it', dialog)
        await opens()
        dialog.remove()
        await closes()
        expect(remove).toHaveFocus()
      },
    )

    describe('after a click that gives the button no focus, as in Safari', () => {
      /** The field had the focus, and the click leaves it on the page. */
      const page = () => {
        const save = button('Save')
        const field = button('Message')
        act(() => field.blur())
        return { save, field }
      }

      it('gives it back to that button', async () => {
        const { save } = page()
        fireEvent.click(save.appendChild(document.createElement('span')), { detail: 1 })
        await opens()
        await closes()
        expect(save).toHaveFocus()
      })

      it('gives it to nothing when that button is gone', async () => {
        const { save } = page()
        fireEvent.click(save, { detail: 1 })
        await opens()
        save.remove()
        await closes()
        expect(document.body).toHaveFocus()
      })

      it('does not count a click by a script, on no button, or that left the focus in a field', async () => {
        const { save, field } = page()
        act(() => field.focus())
        fireEvent.click(save, { detail: 1 })
        act(() => field.blur())
        fireEvent.click(save, { detail: 0 })
        fireEvent.click(document.body, { detail: 1 })
        await opens()
        await closes()
        expect(field).toHaveFocus()
      })

      it('counts a button that has the focus too only once', async () => {
        const remove = button('Remove')
        const dialog = document.body.appendChild(document.createElement('div'))
        dialog.setAttribute('role', 'alertdialog')
        const yes = button('Yes, remove it', dialog)
        for (let i = 0; i < 9; i++) fireEvent.click(yes, { detail: 1 })
        await opens()
        dialog.remove()
        await closes()
        expect(remove).toHaveFocus()
      })
    })

    it('hears nothing any more when the page is gone', () => {
      cleanup()
      const heard = new Set<unknown>()
      vi.spyOn(document, 'addEventListener').mockImplementation((_, listener) =>
        heard.add(listener),
      )
      vi.spyOn(document, 'removeEventListener').mockImplementation(
        (_, listener) => void heard.delete(listener),
      )
      renderShell()
      expect(heard.size).toBeGreaterThan(0)
      cleanup()
      expect(heard.size).toBe(0)
    })

    it('gives it to nothing when the button that wrote is gone', async () => {
      button('Older')
      const save = button('Save')
      await opens()
      save.remove()
      await closes()
      expect(document.body).toHaveFocus()
    })

    it.each([
      [1900, 'gets it'],
      [2100, 'does not get it any more'],
    ])('a button that is enabled after %i ms %s', async (ms) => {
      const save = button('Save')
      disable(save)
      await opens()
      vi.useFakeTimers()
      act(() => useSignPrompt.setState({ prompt: null }))
      // The sheet gives it back in a turn of its own.
      act(() => void vi.advanceTimersByTime(1))
      act(() => void vi.advanceTimersByTime(ms))
      await enable(save)
      expect(ms < 2000 ? save : document.body).toHaveFocus()
    })

    it('a later sheet ends the wait of the one before', async () => {
      const first = button('First')
      disable(first)
      await opens()
      await closes()
      const second = button('Second')
      disable(second)
      await opens()
      await closes()
      await enable(first)
      expect(document.body).toHaveFocus()
      await enable(second)
      expect(second).toHaveFocus()
    })

    it('leaves it where it went in the meantime', async () => {
      const save = button('Save')
      disable(save)
      await opens()
      await closes()
      const other = button('Other')
      await enable(save)
      expect(other).toHaveFocus()
    })

    describe('and the hand that closed it', () => {
      let now = 0
      let wrote = 0
      let heard: string[] = []
      /** A key goes down after *ms*, and Enter clicks as in a browser. True when it did something. */
      const key = (ms: number, name = 'Enter', init: KeyboardEventInit = {}) => {
        now += ms
        const el = document.activeElement!
        const went = fireEvent.keyDown(el, { key: name, ...init })
        if (went && name === 'Enter' && !init.isComposing) fireEvent.click(el)
        return went
      }
      const held = { repeat: true }
      const writer = () => {
        const save = button('Save')
        save.addEventListener('click', () => wrote++)
        save.addEventListener('keydown', (e) => heard.push(e.key))
        return save
      }
      beforeEach(() => {
        now = 10_000
        wrote = 0
        heard = []
        vi.spyOn(performance, 'now').mockImplementation(() => now)
        vi.spyOn(Event.prototype, 'timeStamp', 'get').mockImplementation(() => now)
      })

      it.each(['Enter', ' '])('%j does nothing there until the hand has paused', async (name) => {
        writer()
        await opens()
        await closes()
        // One right after it, and each of them counts as one.
        for (const ms of [60, 150, 300, 499]) expect(key(ms, name)).toBe(false)
        expect(heard).toEqual([])
        expect(key(500, name)).toBe(true)
        // Nothing is left that looks.
        expect(key(50, name)).toBe(true)
        expect(heard).toEqual([name, name])
      })

      it.each([30, 900])(
        'a held Enter writes nothing, its first repeat after %i ms',
        async (ms) => {
          writer()
          await opens()
          await closes()
          key(ms, 'Enter', held)
          for (let i = 0; i < 40; i++) key(30, 'Enter', held)
          expect(wrote).toBe(0)
          key(500)
          expect(wrote).toBe(1)
        },
      )

      it('nor does it when the button is enabled later', async () => {
        const save = writer()
        disable(save)
        await opens()
        await closes()
        key(300, 'Enter', held)
        await enable(save)
        expect(save).toHaveFocus()
        key(30, 'Enter', held)
        key(200)
        expect(wrote).toBe(0)
      })

      it('another key ends it, and an Enter that ends a composition is no press', async () => {
        writer()
        await opens()
        await closes()
        expect(key(100, 'Enter', { isComposing: true })).toBe(true)
        expect(key(100)).toBe(false)
        expect(key(450, 'Enter', { isComposing: true })).toBe(true)
        expect(key(50)).toBe(true)
        await opens()
        await closes()
        expect(key(50, 'a')).toBe(true)
        expect(key(50)).toBe(true)
      })

      it('the next sheet hears every key', async () => {
        writer()
        await opens()
        await closes()
        const prompt = ask()
        await screen.findByRole('alertdialog')
        act(() => confirm().focus())
        key(50)
        expect(prompt.confirm).toHaveBeenCalledOnce()
      })

      it('one that closes before the other has given back leaves nothing that looks', async () => {
        writer()
        await opens()
        act(() => useSignPrompt.setState({ prompt: null }))
        act(() => void ask())
        await closes()
        expect(key(60)).toBe(false)
        expect(key(500)).toBe(true)
        expect(key(30, 'Enter', held)).toBe(true)
      })

      it('also one that opens as the other closes', async () => {
        const save = writer()
        await opens()
        const took = vi.spyOn(save, 'focus')
        act(() => useSignPrompt.setState({ prompt: null }))
        const prompt = ask()
        await screen.findByRole('alertdialog')
        await act(() => new Promise((next) => setTimeout(next, 10)))
        expect(took).not.toHaveBeenCalled()
        act(() => confirm().focus())
        key(50)
        expect(prompt.confirm).toHaveBeenCalledOnce()
      })

      it('is a press for the answers to requests too', async () => {
        writer()
        await opens()
        await closes()
        const row = document.body.appendChild(document.createElement('div'))
        const allow = vi.fn()
        const answer = button('Allow once', row)
        answer.addEventListener('click', allow)
        act(() => document.querySelector<HTMLElement>('body > button')!.focus())
        const forget = answerRow(row)
        key(400)
        now += 200
        fireEvent.click(answer, { detail: 1 })
        expect(allow).not.toHaveBeenCalled()
        now += 500
        fireEvent.click(answer)
        expect(allow).toHaveBeenCalledOnce()
        forget?.()
        row.remove()
      })
    })
  })
})
