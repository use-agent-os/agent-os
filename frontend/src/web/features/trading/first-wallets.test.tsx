// The first wallets of a vault, made or imported in bulk from a paired browser. They
// change what the page draws, often before the answer that says what was made is here;
// the keys and phrases of a batch are handed out for a few minutes only. Nothing but the
// owner takes what was answered off the page.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import { WALLET_A, WALLET_B, tradingRpc, vaultStatus, wallet } from '@/test/web-trading'
import { TradingPage } from './TradingPage'
import { WALLET_SECRET_SHOWN_MS } from './WalletsView'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const KEY = `0x${'11'.repeat(32)}`
const MADE = [wallet(WALLET_A, 'Bot 1', true), wallet(WALLET_B, 'Bot 2')]
const BATCH = { batchId: 'b_1', expiresInS: 900, wallets: MADE }
const IMPORTED = {
  results: [
    { index: 0, status: 'imported' },
    { index: 1, status: 'invalid', error: 'bad key' },
  ],
}
const SAYS = '1 wallet imported. Not a private key, line 2.'

// The query library tells what it read one timer later.
const drawn = () => new Promise((done) => setTimeout(done))

/** What the browser says of the page: on screen, or not. */
const seen = (state: 'visible' | 'hidden') =>
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })

const paired = (via: 'device_session' | null) =>
  act(() => useDeviceGate.setState({ ...NO_DEVICE_GATE, required: true, via }))

beforeEach(() => {
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
  useConnection.getState().setState('connected')
  localStorage.clear()
  paired('device_session')
})

afterEach(() => {
  vi.useRealTimers()
  seen('visible')
  useDeviceGate.setState({ ...NO_DEVICE_GATE })
  vi.restoreAllMocks()
})

/** The page over a vault with these wallets, whose bulk writes wait for `answer`. */
function mount(before: typeof MADE = []) {
  let list: () => unknown = () => ({ wallets: before, primary: null })
  const waiting = new Map<string, { resolve: (v: unknown) => void; reject: (e: Error) => void }>()
  const wait = (method: string) => () =>
    new Promise((resolve, reject) => waiting.set(method, { resolve, reject }))
  const rpc = tradingRpc()
    .handle('wallet.list', () => list())
    .handle('wallet.createBatch', wait('wallet.createBatch'))
    .handle('wallet.importBatch', wait('wallet.importBatch'))
    .handle('wallet.exportBatch', {
      wallets: [{ address: WALLET_A, privateKey: KEY, mnemonic: 'one two three' }],
    })
  const page = renderWeb(<TradingPage />, { rpc })
  const read = (method: string, answer: () => unknown) =>
    act(async () => {
      if (method === 'wallet.list') list = answer
      else rpc.handle(method, answer)
      await page.queryClient.refetchQueries({ queryKey: ['web-trading'] })
      await drawn()
    })
  return {
    rpc,
    read,
    listComes: () => read('wallet.list', () => ({ wallets: MADE, primary: WALLET_A })),
    answer: (method: string, value: unknown) =>
      act(async () => {
        const call = waiting.get(method)!
        if (value instanceof Error) call.reject(value)
        else call.resolve(value)
        await drawn()
      }),
  }
}

async function create() {
  const form = await screen.findByTestId('trd-wallet-create')
  fireEvent.change(within(form).getByLabelText('How many'), { target: { value: '2' } })
  fireEvent.click(within(form).getByRole('button', { name: 'Create 2 wallets' }))
}

async function importTwo() {
  const form = await screen.findByTestId('trd-wallet-import')
  const keys = within(form).getByLabelText('Private keys', { selector: 'textarea' })
  fireEvent.change(keys, { target: { value: `${KEY}\n0x2` } })
  fireEvent.click(within(form).getByRole('button', { name: 'Import' }))
}

async function open(view: string) {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: view }))
}

const views = () => screen.queryByRole('radiogroup', { name: /views/i })

describe('the first wallets in bulk', () => {
  it.each(['before', 'after'])('shows the keys when the list is there %s', async (when) => {
    const { rpc, listComes, answer } = mount()
    await create()
    if (when === 'before') {
      await listComes()
      // The form that waits stays, and does not take a second press.
      const form = screen.getByTestId('trd-wallet-create')
      expect(within(form).getByRole('button', { name: /^Waiting/ })).toBeDisabled()
    }
    await answer('wallet.createBatch', BATCH)
    if (when === 'after') await listComes()

    const batch = screen.getByTestId('trd-wallet-batch')
    fireEvent.change(within(batch).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(within(batch).getByRole('button', { name: 'Show the keys' }))
    const secret = await screen.findByTestId('trd-wallet-secret')
    expect(within(secret).getByRole('textbox')).toHaveValue(`${WALLET_A}\n${KEY}\none two three`)
    expect(rpc.callsTo('wallet.exportBatch')).toEqual([{ batchId: 'b_1', password: 'hunter22' }])
    expect(rpc.callsTo('wallet.createBatch')).toHaveLength(1)

    // The second click of a double click takes nothing away. Once it is closed, the wallets.
    const hide = within(secret).getByRole('button', { name: 'Hide' })
    fireEvent.click(hide)
    expect(document.body.innerHTML).toContain(KEY)
    vi.spyOn(performance, 'now').mockReturnValue(performance.now() + 1000)
    fireEvent.click(hide)
    expect(document.body.innerHTML).not.toContain(KEY)
    expect(screen.getByRole('radio', { name: 'Overview' })).toBeChecked()
  })

  it.each(['before', 'after'])('says which keys failed when the list is %s', async (when) => {
    const { read, listComes, answer } = mount()
    await importTwo()
    if (when === 'before') await listComes()
    await answer('wallet.importBatch', IMPORTED)
    if (when === 'after') await listComes()
    expect(views()).toBeInTheDocument()
    expect(screen.getByTestId('trd-wallet-import-summary')).toHaveTextContent(SAYS)
    expect(toast.success).not.toHaveBeenCalled()
    // A list that cannot be read again leaves the last one, and the words, standing.
    await read('wallet.list', () => {
      throw new Error('busy')
    })
    expect(screen.getByTestId('trd-wallet-import-summary')).toHaveTextContent(SAYS)
  })

  it('says why none came, when wallets were added elsewhere meanwhile', async () => {
    const { listComes, answer } = mount()
    await create()
    await listComes()
    await answer('wallet.createBatch', new Error('The vault is full.'))
    expect(screen.getByTestId('trd-wallet-problem')).toHaveTextContent('The vault is full.')
    // Another try from there keeps the view.
    await create()
    expect(screen.getByTestId('trd-wallets')).toBeInTheDocument()
  })

  it('an import answered later does not take the keys of a batch away', async () => {
    const { answer } = mount()
    await create()
    await importTwo()
    await answer('wallet.createBatch', BATCH)
    await answer('wallet.importBatch', IMPORTED)
    expect(screen.getByTestId('trd-wallet-batch')).toBeInTheDocument()
  })
})

describe('the page with the keys', () => {
  async function keys() {
    const page = mount()
    await create()
    await page.answer('wallet.createBatch', BATCH)
    await page.listComes()
    return page
  }
  const stands = () => expect(screen.getByTestId('trd-wallet-batch')).toBeInTheDocument()

  it('stands while the browser is not a paired one for a moment', async () => {
    await keys()
    paired(null)
    stands()
    paired('device_session')
    stands()
  })

  it('stands while the connection is away, and when a read fails', async () => {
    const { read } = await keys()
    act(() => useConnection.getState().setState('disconnected'))
    stands()
    act(() => useConnection.getState().setState('connected'))
    for (const method of ['wallet.list', 'wallet.status', 'trading.status']) {
      await read(method, () => {
        throw new Error('busy')
      })
      stands()
    }
  })

  it('gives way to a locked vault, which has forgotten the batch', async () => {
    const { read } = await keys()
    await read('wallet.status', () => vaultStatus({ unlocked: false }))
    expect(screen.queryByTestId('trd-wallet-batch')).toBeNull()
    expect(screen.getByText('The wallet vault is locked')).toBeInTheDocument()
  })

  it('is not closed by a press that began before it stood for half a second', async () => {
    let now = 10_000
    vi.spyOn(performance, 'now').mockImplementation(() => now)
    const press = (type: string) => {
      const event = new MouseEvent(type, { bubbles: true, cancelable: true, detail: 1 })
      Object.defineProperty(event, 'timeStamp', { value: now })
      fireEvent(screen.getByRole('button', { name: 'Not now' }), event)
    }
    await keys()
    now += 300
    press('pointerdown')
    now += 600
    press('click')
    stands()
    press('pointerdown')
    press('click')
    expect(screen.queryByTestId('trd-wallet-batch')).toBeNull()
  })
})

it('a second batch waits until the first is closed', async () => {
  const { rpc } = mount(MADE)
  const gives: ((batch: typeof BATCH) => void)[] = []
  rpc.handle('wallet.createBatch', () => new Promise((resolve) => gives.push(resolve)))
  for (const n of [1, 2]) {
    await open('Wallets')
    await create()
    await waitFor(() => expect(gives).toHaveLength(n))
    await open('Orders')
  }
  for (const [i, give] of gives.entries())
    await act(async () => give({ ...BATCH, batchId: `b_${i + 1}` }))
  let now = performance.now()
  vi.spyOn(performance, 'now').mockImplementation(() => now)
  for (const batchId of ['b_1', 'b_2']) {
    const batch = screen.getByTestId('trd-wallet-batch')
    fireEvent.change(within(batch).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(within(batch).getByRole('button', { name: 'Show the keys' }))
    const secret = await screen.findByTestId('trd-wallet-secret')
    expect(rpc.callsTo('wallet.exportBatch').at(-1)).toMatchObject({ batchId })
    now += 1000
    fireEvent.click(within(secret).getByRole('button', { name: 'Hide' }))
    now += 1000
  }
  expect(screen.queryByTestId('trd-wallet-batch')).toBeNull()
})

describe('the keys of a batch, once shown', () => {
  async function show() {
    const batch = screen.getByTestId('trd-wallet-batch')
    const field = within(batch).getByLabelText('Vault password')
    expect(field).toHaveValue('')
    fireEvent.change(field, { target: { value: 'hunter22' } })
    fireEvent.click(within(batch).getByRole('button', { name: 'Show the keys' }))
    return screen.findByTestId('trd-wallet-secret')
  }
  async function shown() {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const page = mount()
    await create()
    await page.answer('wallet.createBatch', BATCH)
    await page.listComes()
    await show()
    expect(document.body.innerHTML).toContain(KEY)
    return page
  }
  const asked = { batchId: 'b_1', password: 'hunter22' }

  it.each<[string, () => void]>([
    ['after two minutes', () => void vi.advanceTimersByTime(WALLET_SECRET_SHOWN_MS)],
    [
      'when the tab is out of sight',
      () => {
        seen('hidden')
        document.dispatchEvent(new Event('visibilitychange'))
      },
    ],
    ['when the page is kept or unloaded', () => void window.dispatchEvent(new Event('pagehide'))],
  ])('leave the screen %s, and the password shows them again', async (_when, goes) => {
    const { rpc } = await shown()
    act(goes)
    expect(document.body.innerHTML).not.toContain(KEY)
    seen('visible')
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(document.body.innerHTML).not.toContain(KEY)

    const secret = await show()
    expect(within(secret).getByRole('textbox')).toHaveValue(`${WALLET_A}\n${KEY}\none two three`)
    expect(rpc.callsTo('wallet.exportBatch')).toEqual([asked, asked])

    // Hide is the owner's, and ends it.
    act(() => void vi.advanceTimersByTime(600))
    fireEvent.click(within(secret).getByRole('button', { name: 'Hide' }))
    expect(screen.queryByTestId('trd-wallet-batch')).toBeNull()
    expect(screen.getByRole('radio', { name: 'Overview' })).toBeChecked()
  })

  it('are not put up when they come while the tab is out of sight', async () => {
    const { rpc } = await shown()
    act(() => void vi.advanceTimersByTime(WALLET_SECRET_SHOWN_MS))
    let come = () => {}
    const keys = rpc.handlers.get('wallet.exportBatch')!
    rpc.handle('wallet.exportBatch', async () => {
      await new Promise<void>((resolve) => (come = resolve))
      return keys({})
    })
    const batch = screen.getByTestId('trd-wallet-batch')
    fireEvent.change(within(batch).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(within(batch).getByRole('button', { name: 'Show the keys' }))
    await waitFor(() => expect(rpc.callsTo('wallet.exportBatch')).toHaveLength(2))
    seen('hidden')
    await act(async () => come())
    seen('visible')
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(document.body.innerHTML).not.toContain(KEY)
    rpc.handle('wallet.exportBatch', keys)
    await show()
    expect(document.body.innerHTML).toContain(KEY)
  })

  it('are gone when the gateway no longer holds them, and the page can be left', async () => {
    const { rpc } = await shown()
    act(() => void vi.advanceTimersByTime(WALLET_SECRET_SHOWN_MS))
    const gone = "Those wallets' keys are no longer held for download; export each wallet instead"
    rpc.handle('wallet.exportBatch', () => {
      throw new Error(gone)
    })
    const batch = screen.getByTestId('trd-wallet-batch')
    fireEvent.change(within(batch).getByLabelText('Vault password'), {
      target: { value: 'hunter22' },
    })
    fireEvent.click(within(batch).getByRole('button', { name: 'Show the keys' }))
    expect(await within(batch).findByTestId('trd-wallet-problem')).toHaveTextContent(gone)
    act(() => void vi.advanceTimersByTime(600))
    fireEvent.click(within(batch).getByRole('button', { name: 'Not now' }))
    expect(screen.queryByTestId('trd-wallet-batch')).toBeNull()
    expect(views()).toBeInTheDocument()
  })
})

describe('a bulk write from the Wallets view, and another view chosen meanwhile', () => {
  it('a batch comes up there: its keys are not held for long', async () => {
    const { answer } = mount(MADE)
    await open('Wallets')
    await create()
    await open('Orders')
    await answer('wallet.createBatch', BATCH)
    expect(screen.getByTestId('trd-wallet-batch')).toBeInTheDocument()
  })

  it.each([
    ['done', IMPORTED, SAYS, 'success', 'trd-wallet-import-summary'],
    ['refused', new Error('Too many keys.'), 'Too many keys.', 'error', 'trd-wallet-problem'],
  ] as const)('an import %s leaves that view alone', async (_, value, text, kind, place) => {
    const { answer } = mount(MADE)
    await open('Wallets')
    await importTwo()
    await open('Orders')
    await answer('wallet.importBatch', value)
    expect(screen.getByRole('radio', { name: 'Orders' })).toBeChecked()
    expect(toast[kind]).toHaveBeenCalledExactlyOnceWith(text)
    // The words wait, also past a look at yet another view, until the next try.
    for (const view of ['Wallets', 'History', 'Wallets']) await open(view)
    expect(screen.getByTestId(place)).toHaveTextContent(text)
    await importTwo()
    await waitFor(() => expect(screen.queryByTestId(place)).toBeNull())
  })
})
