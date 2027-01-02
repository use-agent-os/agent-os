// Wallets and the vault on a paired browser: what each form sends, that a
// password or key leaves the page as it is sent, and that a closed signing
// sheet says nothing.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import { WALLET_A, WALLET_B, tradingRpc, vaultStatus, wallet } from '@/test/web-trading'
import { reloadBalancePrivacy } from './safety'
import { TradingPage } from './TradingPage'
import {
  WALLET_REMOVE_MAX,
  WALLET_SECRET_SHOWN_MS,
  importSummary,
  keyRows,
  newPassword,
  wholeCount,
} from './WalletsView'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const KEY = `0x${'11'.repeat(32)}`
const KEY_2 = `0x${'22'.repeat(32)}`

function signCancelled(): Error {
  const err = new Error('Cancelled. Nothing was signed.')
  err.name = 'SignCancelled'
  return err
}

function twoWallets() {
  return tradingRpc().handle('wallet.list', {
    wallets: [wallet(WALLET_A, 'Main', true), wallet(WALLET_B, 'Spare')],
    primary: WALLET_A,
  })
}

async function openWallets() {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: 'Wallets' }))
  return screen.findByTestId('trd-wallets')
}

function rowOf(name: string): HTMLElement {
  const row = screen.getAllByTestId('trd-wallet').find((r) => within(r).queryByText(name))
  if (!row) throw new Error(`no wallet row named ${name}`)
  return row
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

afterEach(() => {
  useDeviceGate.setState({ ...NO_DEVICE_GATE })
  vi.useRealTimers()
  vi.restoreAllMocks()
  seen('visible')
})

/** What the browser says of the page: on screen, or not. */
function seen(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
}

async function showKey(rpc: ReturnType<typeof twoWallets>): Promise<HTMLElement> {
  renderWeb(<TradingPage />, { rpc })
  await openWallets()
  const row = rowOf('Spare')
  fireEvent.click(within(row).getByRole('button', { name: 'Export' }))
  fireEvent.change(within(row).getByLabelText('Export as'), { target: { value: 'privateKey' } })
  fireEvent.change(within(row).getByLabelText('Vault password'), { target: { value: 'hunter22' } })
  fireEvent.click(within(row).getByRole('button', { name: 'Show' }))
  expect(await within(row).findByLabelText('Private key')).toHaveValue(KEY)
  return row
}

describe('the wallets view', () => {
  it('does not exist off a paired browser, and no form stands in the empty states', async () => {
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
    const { unmount } = renderWeb(<TradingPage />, { rpc: twoWallets() })
    await screen.findByRole('radiogroup', { name: /views/i })
    expect(screen.queryByRole('radio', { name: 'Wallets' })).toBeNull()
    unmount()
    renderWeb(<TradingPage />, {
      rpc: tradingRpc().handle('wallet.status', vaultStatus({ initialized: false })),
    })
    await screen.findByText('No wallet vault yet')
    expect(screen.queryByTestId('trd-vault-setup')).toBeNull()
  })

  it('creates the vault where there is none, once the two passwords agree', async () => {
    const rpc = tradingRpc()
      .handle('wallet.status', vaultStatus({ initialized: false }))
      .handle('wallet.setup', { initialized: true })
    renderWeb(<TradingPage />, { rpc })
    const form = await screen.findByTestId('trd-vault-setup')
    const submit = within(form).getByRole('button', { name: 'Create the vault' })
    fireEvent.change(within(form).getByLabelText('New vault password'), {
      target: { value: 'correct horse' },
    })
    fireEvent.change(within(form).getByLabelText('Repeat the new password'), {
      target: { value: 'correct hors' },
    })
    expect(submit).toBeDisabled()
    fireEvent.change(within(form).getByLabelText('Repeat the new password'), {
      target: { value: 'correct horse' },
    })
    fireEvent.change(within(form).getByLabelText('Unlock mode'), { target: { value: 'manual' } })
    fireEvent.click(submit)
    await waitFor(() =>
      expect(rpc.callsTo('wallet.setup')).toEqual([
        { password: 'correct horse', unlockMode: 'manual' },
      ]),
    )
    expect(within(form).getByLabelText('New vault password')).toHaveValue('')
    expect(document.body.textContent).not.toContain('correct horse')
  })

  it('offers create and import where there is no wallet yet', async () => {
    const rpc = tradingRpc()
      .handle('wallet.list', { wallets: [], primary: null })
      .handle('wallet.create', { wallet: wallet(WALLET_A, 'First', true) })
    renderWeb(<TradingPage />, { rpc })
    const form = await screen.findByTestId('trd-wallet-create')
    fireEvent.change(within(form).getByLabelText('Name (optional)'), {
      target: { value: ' First ' },
    })
    fireEvent.click(within(form).getByRole('button', { name: 'Create 1 wallet' }))
    await waitFor(() => expect(rpc.callsTo('wallet.create')).toEqual([{ label: 'First' }]))
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Wallet created'))
  })

  it('renames a wallet and makes another the primary', async () => {
    const rpc = twoWallets().handle('wallet.rename', {}).handle('wallet.setPrimary', {})
    renderWeb(<TradingPage />, { rpc })
    await openWallets()
    const main = rowOf('Main')
    expect(within(main).queryByRole('button', { name: 'Make primary' })).toBeNull()
    expect(main.textContent).toContain(WALLET_A)
    const spare = rowOf('Spare')
    fireEvent.click(within(spare).getByRole('button', { name: 'Rename' }))
    const save = within(spare).getByRole('button', { name: 'Save' })
    expect(save).toBeDisabled()
    fireEvent.change(within(spare).getByLabelText('New name'), { target: { value: 'Cold' } })
    fireEvent.click(save)
    await waitFor(() =>
      expect(rpc.callsTo('wallet.rename')).toEqual([{ address: WALLET_B, label: 'Cold' }]),
    )
    fireEvent.click(within(spare).getByRole('button', { name: 'Make primary' }))
    await waitFor(() => expect(rpc.callsTo('wallet.setPrimary')).toEqual([{ address: WALLET_B }]))
  })

  it('shows an exported key only until it is hidden, and never keeps the password', async () => {
    const rpc = twoWallets().handle('wallet.export', { privateKey: KEY })
    renderWeb(<TradingPage />, { rpc })
    await openWallets()
    const row = rowOf('Spare')
    fireEvent.click(within(row).getByRole('button', { name: 'Export' }))
    fireEvent.change(within(row).getByLabelText('Export as'), { target: { value: 'privateKey' } })
    expect(within(row).getByText(/anything running in this browser/)).toBeInTheDocument()
    fireEvent.change(within(row).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(within(row).getByRole('button', { name: 'Show' }))
    await waitFor(() =>
      expect(rpc.callsTo('wallet.export')).toEqual([
        { address: WALLET_B, format: 'privateKey', password: 'hunter22' },
      ]),
    )
    const shown = await within(row).findByLabelText('Private key')
    expect(shown).toHaveValue(KEY)
    expect(shown).toHaveAttribute('readonly')
    expect(document.body.innerHTML).not.toContain('hunter22')
    fireEvent.click(within(row).getByRole('button', { name: 'Hide' }))
    expect(document.body.innerHTML).not.toContain(KEY)
  })

  it('takes a shown key off the screen when the page is left', async () => {
    const row = await showKey(twoWallets().handle('wallet.export', { privateKey: KEY }))
    expect(within(row).getByText(/hidden after two minutes/)).toBeInTheDocument()
    expect(within(row).getByText(/clipboard, which other apps can read/)).toBeInTheDocument()
    // Still on screen while the page is: the event alone hides nothing.
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(document.body.innerHTML).toContain(KEY)
    seen('hidden')
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(document.body.innerHTML).not.toContain(KEY)
  })

  it('takes a shown key off the screen when the page is unloaded or kept', async () => {
    const row = await showKey(twoWallets().handle('wallet.export', { privateKey: KEY }))
    act(() => void window.dispatchEvent(new Event('pagehide')))
    expect(within(row).queryByLabelText('Private key')).toBeNull()
    expect(document.body.innerHTML).not.toContain(KEY)
  })

  it('takes a shown key off the screen after two minutes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    await showKey(twoWallets().handle('wallet.export', { privateKey: KEY }))
    act(() => void vi.advanceTimersByTime(WALLET_SECRET_SHOWN_MS - 1000))
    expect(document.body.innerHTML).toContain(KEY)
    act(() => void vi.advanceTimersByTime(1000))
    expect(document.body.innerHTML).not.toContain(KEY)
  })

  it('removes no more wallets at once than the signing sheet can name', async () => {
    expect(WALLET_REMOVE_MAX).toBe(20)
    const many = Array.from({ length: WALLET_REMOVE_MAX + 1 }, (_, i) =>
      wallet(`0x${i.toString(16).padStart(40, '0')}`, `W${i}`, i === 0),
    )
    const rpc = tradingRpc()
      .handle('wallet.list', { wallets: many, primary: many[0]!.address })
      .handle('wallet.removeBatch', { removed: [] })
    renderWeb(<TradingPage />, { rpc })
    const view = await openWallets()
    for (const w of many) fireEvent.click(within(view).getByLabelText(`Select ${w.label}`))
    fireEvent.click(within(view).getByRole('button', { name: 'Remove 21 wallets' }))
    const form = await screen.findByTestId('trd-wallet-remove')
    expect(form).toHaveTextContent('At most 20 wallets in one removal')
    fireEvent.change(within(form).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    const submit = within(form).getByRole('button', { name: 'Remove 21 wallets' })
    expect(submit).toBeDisabled()
    fireEvent.submit(form)
    expect(rpc.callsTo('wallet.removeBatch')).toEqual([])

    // One fewer is within what the sheet names, and goes.
    fireEvent.click(within(form).getByRole('button', { name: 'Cancel' }))
    fireEvent.click(within(view).getByLabelText('Select W20'))
    fireEvent.click(within(view).getByRole('button', { name: 'Remove 20 wallets' }))
    const fits = await screen.findByTestId('trd-wallet-remove')
    expect(fits.textContent).not.toContain('At most')
    fireEvent.change(within(fits).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(within(fits).getByRole('button', { name: 'Remove 20 wallets' }))
    await waitFor(() => expect(rpc.callsTo('wallet.removeBatch')).toHaveLength(1))
    expect(
      (rpc.callsTo('wallet.removeBatch')[0] as { addresses: string[] }).addresses,
    ).toHaveLength(20)
  })

  it('a closed signing sheet on an export says nothing; a wrong password is shown', async () => {
    let answer: Error = signCancelled()
    const rpc = twoWallets().handle('wallet.export', () => {
      throw answer
    })
    renderWeb(<TradingPage />, { rpc })
    await openWallets()
    const row = rowOf('Main')
    fireEvent.click(within(row).getByRole('button', { name: 'Export' }))
    const field = within(row).getByLabelText('Vault password')
    fireEvent.change(field, { target: { value: 'hunter22' } })
    fireEvent.click(within(row).getByRole('button', { name: 'Show' }))
    await waitFor(() => expect(rpc.callsTo('wallet.export')).toHaveLength(1))
    expect(field).toHaveValue('')
    expect(within(row).queryByTestId('trd-wallet-problem')).toBeNull()
    expect(toast.error).not.toHaveBeenCalled()
    answer = new Error('Wrong vault password.')
    fireEvent.change(field, { target: { value: 'hunter23' } })
    fireEvent.click(within(row).getByRole('button', { name: 'Show' }))
    expect(await within(row).findByTestId('trd-wallet-problem')).toHaveTextContent(
      'Wrong vault password.',
    )
  })

  it('removes the selected wallets under one password, after naming them', async () => {
    const rpc = twoWallets()
      .handle('wallet.removeBatch', { removed: [WALLET_A, WALLET_B] })
      .handle('wallet.remove', { removed: true })
    renderWeb(<TradingPage />, { rpc })
    const view = await openWallets()
    expect(within(view).getByRole('button', { name: 'Remove selected' })).toBeDisabled()
    fireEvent.click(within(view).getByLabelText('Select Spare'))
    fireEvent.click(within(view).getByRole('button', { name: 'Remove 1 wallet' }))
    const form = await screen.findByTestId('trd-wallet-remove')
    expect(form.textContent).toContain(WALLET_B)
    expect(form.textContent).not.toContain(WALLET_A)
    const submit = within(form).getByRole('button', { name: 'Remove 1 wallet' })
    expect(submit).toBeDisabled()
    expect(rpc.callsTo('wallet.remove')).toEqual([])
    fireEvent.change(within(form).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(submit)
    await waitFor(() =>
      expect(rpc.callsTo('wallet.remove')).toEqual([{ address: WALLET_B, password: 'hunter22' }]),
    )
    await waitFor(() => expect(screen.queryByTestId('trd-wallet-remove')).toBeNull())

    fireEvent.click(within(view).getByLabelText('Select Main'))
    fireEvent.click(within(view).getByLabelText('Select Spare'))
    fireEvent.click(within(view).getByRole('button', { name: 'Remove 2 wallets' }))
    const both = await screen.findByTestId('trd-wallet-remove')
    fireEvent.change(within(both).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(within(both).getByRole('button', { name: 'Remove 2 wallets' }))
    await waitFor(() =>
      expect(rpc.callsTo('wallet.removeBatch')).toEqual([
        { addresses: [WALLET_A, WALLET_B], password: 'hunter22' },
      ]),
    )
  })

  it('a batch of new wallets shows its keys once, for the vault password', async () => {
    const rpc = twoWallets()
      .handle('wallet.createBatch', {
        batchId: 'b_1',
        expiresInS: 600,
        wallets: [wallet(WALLET_A, 'Bot 1'), wallet(WALLET_B, 'Bot 2')],
      })
      .handle('wallet.exportBatch', {
        wallets: [{ address: WALLET_A, privateKey: KEY, mnemonic: 'one two three' }],
      })
    renderWeb(<TradingPage />, { rpc })
    await openWallets()
    const form = screen.getByTestId('trd-wallet-create')
    fireEvent.change(within(form).getByLabelText('How many'), { target: { value: '31' } })
    expect(within(form).getByRole('button', { name: /^Create/ })).toBeDisabled()
    fireEvent.change(within(form).getByLabelText('How many'), { target: { value: '2' } })
    fireEvent.change(within(form).getByLabelText('Name (optional)'), { target: { value: 'Bot' } })
    fireEvent.click(within(form).getByRole('button', { name: 'Create 2 wallets' }))
    await waitFor(() =>
      expect(rpc.callsTo('wallet.createBatch')).toEqual([{ count: 2, label: 'Bot' }]),
    )
    const batch = await screen.findByTestId('trd-wallet-batch')
    fireEvent.change(within(batch).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(within(batch).getByRole('button', { name: 'Show the keys' }))
    await waitFor(() =>
      expect(rpc.callsTo('wallet.exportBatch')).toEqual([{ batchId: 'b_1', password: 'hunter22' }]),
    )
    const secret = await screen.findByTestId('trd-wallet-secret')
    expect(within(secret).getByRole('textbox')).toHaveValue(`${WALLET_A}\n${KEY}\none two three`)
    // A press counts once they stood there for half a second.
    const later = performance.now() + 1000
    vi.spyOn(performance, 'now').mockReturnValue(later)
    fireEvent.click(within(secret).getByRole('button', { name: 'Hide' }))
    expect(document.body.innerHTML).not.toContain(KEY)
    expect(screen.getByTestId('trd-wallet-create')).toBeInTheDocument()
  })

  it('imports one key, several keys, or a keystore, and clears what was typed', async () => {
    const rpc = twoWallets()
      .handle('wallet.import', { wallet: wallet(WALLET_B, 'In') })
      .handle('wallet.importBatch', {
        results: [
          { index: 0, status: 'imported', address: WALLET_A },
          { index: 1, status: 'invalid', error: 'bad key' },
        ],
      })
    renderWeb(<TradingPage />, { rpc })
    await openWallets()
    const form = screen.getByTestId('trd-wallet-import')
    const submit = within(form).getByRole('button', { name: 'Import' })
    expect(submit).toBeDisabled()
    const keys = within(form).getByLabelText('Private keys', { selector: 'textarea' })
    fireEvent.change(keys, { target: { value: `${KEY}\n` } })
    fireEvent.click(submit)
    await waitFor(() =>
      expect(rpc.callsTo('wallet.import')).toEqual([{ privateKey: KEY, label: '' }]),
    )
    expect(keys).toHaveValue('')

    fireEvent.change(keys, { target: { value: `${KEY}\n\n  ${KEY_2}  \n` } })
    fireEvent.click(submit)
    await waitFor(() =>
      expect(rpc.callsTo('wallet.importBatch')).toEqual([{ privateKeys: [KEY, KEY_2], label: '' }]),
    )
    const summary = await within(form).findByTestId('trd-wallet-import-summary')
    expect(summary).toHaveTextContent('1 wallet imported. Not a private key, line 2.')
    expect(document.body.innerHTML).not.toContain(KEY_2)

    fireEvent.change(within(form).getByLabelText('Import from'), {
      target: { value: 'keystore' },
    })
    fireEvent.change(within(form).getByLabelText('Keystore JSON'), {
      target: { value: '{"version":3}' },
    })
    expect(submit).toBeDisabled()
    // A keystore's password is not this site's: no manager fills or saves it.
    expect(within(form).getByLabelText('Keystore password')).toHaveAttribute('autocomplete', 'off')
    fireEvent.change(within(form).getByLabelText('Keystore password'), {
      target: { value: 'kpw' },
    })
    fireEvent.click(submit)
    await waitFor(() =>
      expect(rpc.callsTo('wallet.import')[1]).toEqual({
        keystoreJson: '{"version":3}',
        keystorePassword: 'kpw',
        label: '',
      }),
    )
  })

  it('changes the vault password and the unlock mode, each under the current password', async () => {
    const rpc = twoWallets()
      .handle('wallet.changePassword', { changed: true })
      .handle('wallet.setUnlockMode', { unlockMode: 'manual' })
    renderWeb(<TradingPage />, { rpc })
    await openWallets()
    const password = screen.getByTestId('trd-vault-password')
    fireEvent.change(within(password).getByLabelText('Current vault password'), {
      target: { value: 'old-pass-1' },
    })
    fireEvent.change(within(password).getByLabelText('New vault password'), {
      target: { value: 'short' },
    })
    fireEvent.change(within(password).getByLabelText('Repeat the new password'), {
      target: { value: 'short' },
    })
    const change = within(password).getByRole('button', { name: 'Change the password' })
    expect(change).toBeDisabled()
    // A password manager fills the one that exists and offers to make the new one.
    expect(within(password).getByLabelText('Current vault password')).toHaveAttribute(
      'autocomplete',
      'current-password',
    )
    for (const label of ['New vault password', 'Repeat the new password'])
      expect(within(password).getByLabelText(label)).toHaveAttribute('autocomplete', 'new-password')
    for (const label of ['New vault password', 'Repeat the new password'])
      fireEvent.change(within(password).getByLabelText(label), {
        target: { value: 'new-pass-22' },
      })
    fireEvent.click(change)
    await waitFor(() =>
      expect(rpc.callsTo('wallet.changePassword')).toEqual([
        { password: 'old-pass-1', newPassword: 'new-pass-22' },
      ]),
    )
    expect(document.body.innerHTML).not.toContain('new-pass-22')

    const mode = screen.getByTestId('trd-vault-mode')
    fireEvent.change(within(mode).getByLabelText('Unlock mode'), { target: { value: 'manual' } })
    fireEvent.change(within(mode).getByLabelText('Vault password'), {
      target: { value: 'old-pass-1' },
    })
    fireEvent.click(within(mode).getByRole('button', { name: 'Change the mode' }))
    await waitFor(() =>
      expect(rpc.callsTo('wallet.setUnlockMode')).toEqual([
        { mode: 'manual', password: 'old-pass-1' },
      ]),
    )
  })
})

describe('what the wallet forms read', () => {
  it('a new password is long enough and typed twice the same', () => {
    expect(newPassword('12345678', '12345678')).toBe('12345678')
    expect(newPassword('1234567', '1234567')).toBeNull()
    expect(newPassword('12345678', '12345679')).toBeNull()
  })

  it('a count is a whole number within the limit', () => {
    expect(wholeCount('1', 30)).toBe(1)
    expect(wholeCount(' 30 ', 30)).toBe(30)
    for (const bad of ['0', '31', '2.5', '-1', 'x', '']) expect(wholeCount(bad, 30)).toBeNull()
  })

  it('keys are the lines that are not blank', () => {
    expect(keyRows(` a \r\n\n b\n`)).toEqual(['a', 'b'])
    expect(keyRows('  \n')).toEqual([])
  })

  it('an import is summed up by line number, never by key', () => {
    expect(
      importSummary([
        { index: 0, status: 'imported' },
        { index: 1, status: 'exists' },
        { index: 2, status: 'invalid' },
        { index: 3, status: 'skipped' },
        { index: 4, status: 'imported' },
      ]),
    ).toBe(
      '2 wallets imported. Already in the vault: 1. Not a private key, line 3. Not tried, line 4.',
    )
  })
})
