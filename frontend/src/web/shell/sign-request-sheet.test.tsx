import '@/test/web'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useSignPrompt, type SignPrompt } from '@/lib/sign-prompt'
import { SignRequestSheet } from './SignRequestSheet'

function open(change: Partial<SignPrompt> = {}) {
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
