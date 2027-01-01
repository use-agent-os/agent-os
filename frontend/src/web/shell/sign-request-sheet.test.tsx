import '@/test/web'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useSignPrompt, type SignPrompt } from '@/lib/sign-prompt'
import { renderShell, resetShellState } from '@/test/web-shell'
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

  it('goes back from itself to its last button, not into the page behind it', async () => {
    const user = userEvent.setup()
    open()
    await user.tab({ shift: true })
    expect(confirm()).toHaveFocus()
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
    const button = (name: string) => {
      const el = document.body.appendChild(document.createElement('button'))
      el.textContent = name
      act(() => el.focus())
      return el
    }
    /** And the sheet has given the focus back, which it does a moment after it is gone. */
    const closes = () =>
      act(async () => {
        useSignPrompt.setState({ prompt: null })
        await new Promise((next) => setTimeout(next, 10))
      })
    afterEach(() => document.querySelectorAll('body > button').forEach((el) => el.remove()))

    it('gives the focus back to the button that wrote, once that is enabled again', async () => {
      resetShellState()
      renderShell()
      await screen.findByRole('main')
      const save = button('Save')
      // As a page does while it saves, and a browser with it.
      save.disabled = true
      act(() => save.blur())
      act(() => void ask())
      await screen.findByRole('alertdialog')
      await closes()
      expect(document.body).toHaveFocus()
      save.disabled = false
      await waitFor(() => expect(save).toHaveFocus())
    })

    it('gives it back to what had it before a dialog that is gone', async () => {
      resetShellState()
      renderShell()
      await screen.findByRole('main')
      const remove = button('Remove')
      const yes = button('Yes, remove it')
      act(() => void ask())
      await screen.findByRole('alertdialog')
      yes.remove()
      await closes()
      await waitFor(() => expect(remove).toHaveFocus())
    })

    it('leaves it where it went in the meantime', async () => {
      resetShellState()
      renderShell()
      await screen.findByRole('main')
      const save = button('Save')
      save.disabled = true
      act(() => save.blur())
      act(() => void ask())
      await screen.findByRole('alertdialog')
      await closes()
      const other = button('Other')
      save.disabled = false
      await act(async () => {})
      expect(other).toHaveFocus()
    })
  })
})
