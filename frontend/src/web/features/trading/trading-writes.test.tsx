// What a paired browser can change on the Trading page, against a fake
// engine: approve and reject what waits for the owner, unlock and lock the
// vault. And that every other connection is offered none of it.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@/test/web'
import { answersFree, renderWeb } from '@/test/render-web'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useConnection } from '@/stores/connection'
import { mandate, order, tradingRpc, vaultStatus } from '@/test/web-trading'
import { reloadBalancePrivacy } from './safety'
import { WsRpcClient } from '@/lib/ws-rpc'
import { SECRET_PARAMS } from '@/lib/passkey-request'
import { TradingPage } from './TradingPage'
import {
  TRADING_UNSIGNED_WRITES,
  TRADING_WRITE_METHODS,
  write,
  type TradingWriteMethod,
} from './writes'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const WRITES = /^(trading\.(orders|dca|trigger|bracket)\.(approve|reject)|wallet\.(lock|unlock))$/

function writesOf(rpc: ReturnType<typeof tradingRpc>) {
  return rpc.calls.filter((c) => WRITES.test(c.method))
}

async function openOrders() {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: /orders/i }))
}

async function openAutomations() {
  await screen.findByRole('radiogroup', { name: /views/i })
  fireEvent.click(screen.getByRole('radio', { name: 'Automations' }))
}

/** As `passkey-request.ts` rejects when the signing sheet is closed. */
function signCancelled(): Error {
  const err = new Error('Cancelled. Nothing was signed.')
  err.name = 'SignCancelled'
  return err
}

const WAITING = order({
  orderId: 'w1',
  status: 'awaiting_approval',
  approval: { digest: 'd-w1' },
})
const MANDATE = mandate({
  status: 'awaiting_approval',
  approval: { digest: 'd-dca' },
})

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

describe('a connection that is not a paired browser', () => {
  it.each([null, 'device'] as const)('is offered no write (via %s)', async (via) => {
    useDeviceGate.setState({ required: via !== null, via })
    const rpc = tradingRpc()
      .handle('trading.orders.list', { orders: [WAITING] })
      .handle('trading.dca.list', { mandates: [MANDATE] })
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
    await screen.findAllByTestId('trd-order')
    const offersNothing = () => {
      for (const name of [/approve/i, /reject/i, /lock vault/i])
        expect(screen.queryByRole('button', { name })).toBeNull()
    }
    offersNothing()
    expect(screen.getByRole('note')).toHaveTextContent(/in the desktop app/)
    await openAutomations()
    expect(await screen.findByTestId('trd-automation-dca')).toHaveTextContent(/in the desktop app/)
    offersNothing()
    expect(writesOf(rpc)).toEqual([])
  })
})

describe('approving and rejecting on a paired browser', () => {
  it('approves an order with the digest its row was drawn with', async () => {
    const rpc = tradingRpc()
      .handle('trading.orders.list', { orders: [WAITING] })
      .handle('trading.orders.approve', { order: { ...WAITING, status: 'executing' } })
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
    expect(await screen.findByRole('note')).toHaveTextContent(/asks for your passkey/)
    const row = await screen.findByTestId('trd-order')
    await answersFree()
    fireEvent.click(within(row).getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.orders.approve')).toEqual([
        { orderId: 'w1', approvalDigest: 'd-w1' },
      ]),
    )
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Approved'))
    // What is on screen is read again.
    await waitFor(() => expect(rpc.callsTo('trading.orders.list').length).toBeGreaterThan(1))
  })

  it('rejects with the id alone', async () => {
    const rpc = tradingRpc()
      .handle('trading.orders.list', { orders: [WAITING] })
      .handle('trading.orders.reject', { order: { ...WAITING, status: 'rejected' } })
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
    const row = await screen.findByTestId('trd-order')
    // Not at once: the row has just come (shell/answer-press.ts).
    fireEvent.click(within(row).getByRole('button', { name: 'Reject' }))
    await answersFree()
    expect(rpc.callsTo('trading.orders.reject')).toEqual([])
    fireEvent.click(within(row).getByRole('button', { name: 'Reject' }))
    await waitFor(() => expect(rpc.callsTo('trading.orders.reject')).toEqual([{ orderId: 'w1' }]))
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Rejected'))
  })

  it('says a batch leg answers every leg, and sends no digest it does not hold', async () => {
    const leg = order({
      orderId: 'b1',
      batchId: 'bat_1',
      status: 'awaiting_approval',
      approval: { digest: null, legCount: 3 },
    })
    const rpc = tradingRpc()
      .handle('trading.orders.list', { orders: [leg] })
      .handle('trading.orders.approve', { order: leg })
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
    const row = await screen.findByTestId('trd-order')
    expect(within(row).getByRole('button', { name: 'Reject all 3' })).toBeInTheDocument()
    await answersFree()
    fireEvent.click(within(row).getByRole('button', { name: 'Approve all 3' }))
    // The batch's digest is read by the signer (`passkey-request.ts`), not guessed here.
    await waitFor(() => expect(rpc.callsTo('trading.orders.approve')).toEqual([{ orderId: 'b1' }]))
  })

  it('approves and rejects a recurring buy that waits', async () => {
    const rpc = tradingRpc()
      .handle('trading.dca.list', { mandates: [MANDATE] })
      .handle('trading.dca.approve', { mandate: MANDATE })
      .handle('trading.dca.reject', { mandate: MANDATE })
    renderWeb(<TradingPage />, { rpc })
    await openAutomations()
    const row = await screen.findByTestId('trd-automation-dca')
    await answersFree()
    fireEvent.click(within(row).getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(rpc.callsTo('trading.dca.approve')).toEqual([
        { mandateId: 'dca_1', approvalDigest: 'd-dca' },
      ]),
    )
    await answersFree()
    fireEvent.click(within(row).getByRole('button', { name: 'Reject' }))
    await waitFor(() => expect(rpc.callsTo('trading.dca.reject')).toEqual([{ mandateId: 'dca_1' }]))
  })

  it('offers nothing on what does not wait for approval', async () => {
    const rpc = tradingRpc().handle('trading.dca.list', {
      mandates: [{ ...MANDATE, status: 'active' }],
    })
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
    await screen.findAllByTestId('trd-order')
    expect(screen.queryByTestId('trd-decision')).toBeNull()
    await openAutomations()
    await screen.findByTestId('trd-automation-dca')
    expect(screen.queryByTestId('trd-decision')).toBeNull()
  })

  it('a signing sheet that was closed says nothing and leaves the order waiting', async () => {
    const rpc = tradingRpc()
      .handle('trading.orders.list', { orders: [WAITING] })
      .handle('trading.orders.approve', () => {
        throw signCancelled()
      })
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
    const row = await screen.findByTestId('trd-order')
    const approve = within(row).getByRole('button', { name: 'Approve' })
    await answersFree()
    fireEvent.click(approve)
    await waitFor(() => expect(rpc.callsTo('trading.orders.approve')).toHaveLength(1))
    await waitFor(() => expect(approve).toBeEnabled())
    expect(toast.success).not.toHaveBeenCalled()
    expect(toast.error).not.toHaveBeenCalled()
    expect(screen.getByRole('note')).toHaveTextContent(/1 order waits/)
  })

  it('says why when the gateway refuses', async () => {
    const rpc = tradingRpc()
      .handle('trading.orders.list', { orders: [WAITING] })
      .handle('trading.orders.approve', () => {
        throw new Error('The terms changed since they were shown.')
      })
    renderWeb(<TradingPage />, { rpc })
    await openOrders()
    const row = await screen.findByTestId('trd-order')
    await answersFree()
    fireEvent.click(within(row).getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('The terms changed since they were shown.'),
    )
  })
})

describe('what is signed before it is sent', () => {
  it('signs every write but the safe direction, and sends each once', async () => {
    const rpc = tradingRpc()
    for (const method of TRADING_WRITE_METHODS) rpc.handle(method, {})
    for (const method of TRADING_WRITE_METHODS) await write(rpc, method, {})
    const unsigned = new Set<string>(TRADING_UNSIGNED_WRITES)
    expect(rpc.signedCalls).toEqual(TRADING_WRITE_METHODS.filter((m) => !unsigned.has(m)))
    expect([...unsigned].sort()).toEqual(
      TRADING_WRITE_METHODS.filter((m) => /\.(reject|pause|stop)$|^wallet\.lock$/.test(m)).sort(),
    )
    const listed = new Set<string>(TRADING_WRITE_METHODS)
    expect(rpc.calls.filter((c) => listed.has(c.method)).map((c) => c.method)).toEqual([
      ...TRADING_WRITE_METHODS,
    ])
  })

  it('never sends a password or a key on a request that is not signed', async () => {
    const rpc = tradingRpc().handle('wallet.lock', {})
    await expect(write(rpc, 'wallet.lock', { password: 'hunter2' })).rejects.toThrow(
      /does not carry password/,
    )
    expect(writesOf(rpc)).toEqual([])
  })

  // A real client on a socket that answers yes: every frame it sends is kept.
  // The signer splits a request as the passkey signer does, by the same list
  // of names, so what is asserted is where the page's own write path puts a
  // secret, not what a test double was told to do.
  async function wire(method: string, params: Record<string, unknown>): Promise<string[]> {
    const sent: string[] = []
    class Socket {
      static OPEN = 1
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((event: { data: string }) => void) | null = null
      onclose: (() => void) | null = null
      onerror: (() => void) | null = null
      constructor() {
        queueMicrotask(() => this.onopen?.())
      }
      send(frame: string) {
        sent.push(frame)
        const { id } = JSON.parse(frame) as { id: string }
        queueMicrotask(() =>
          this.onmessage?.({
            data: JSON.stringify({ type: 'res', id, ok: true, payload: { done: true } }),
          }),
        )
      }
      close() {}
    }
    const client = new WsRpcClient({ WebSocketImpl: Socket as unknown as typeof WebSocket })
    client.waitForConnection = () => Promise.resolve()
    client.setRequestSigner(async (_method, all) => {
      const rest: Record<string, unknown> = { ...all }
      const secrets: Record<string, unknown> = {}
      for (const name of SECRET_PARAMS)
        if (name in rest) {
          secrets[name] = rest[name]
          delete rest[name]
        }
      return { signed: { params: JSON.stringify(rest), signature: 'SIG', secrets } }
    })
    client.connect('ws://test/ws', null)
    await new Promise((resolve) => setTimeout(resolve, 0))
    await expect(write(client, method as TradingWriteMethod, params)).resolves.toEqual({
      done: true,
    })
    client.disconnect()
    return sent
  }

  const KEY_1 = `0x${'11'.repeat(32)}`
  const KEY_2 = `0x${'22'.repeat(32)}`
  it.each([
    ['wallet.unlock', { password: 'hunter2-pw' }, {}, ['hunter2-pw']],
    ['wallet.import', { privateKey: KEY_1, label: 'In' }, { label: 'In' }, [KEY_1]],
    [
      'wallet.import',
      {
        keystoreJson: '{"version":3,"crypto":"KS-BODY"}',
        keystorePassword: 'ks-pass-9',
        label: '',
      },
      { label: '' },
      ['KS-BODY', 'ks-pass-9'],
    ],
    [
      'wallet.importBatch',
      { privateKeys: [KEY_1, KEY_2], label: '' },
      { label: '' },
      [KEY_1, KEY_2],
    ],
    [
      'wallet.changePassword',
      { password: 'old-pass-1', newPassword: 'new-pass-22' },
      {},
      ['old-pass-1', 'new-pass-22'],
    ],
  ] as const)(
    'puts what %s carries on the wire once, in the signed frame',
    async (method, params, signedParams, secrets) => {
      const sent = await wire(method, params)
      // One frame in all: nothing went out bare first to be refused.
      expect(sent).toHaveLength(1)
      const frame = JSON.parse(sent[0]!) as {
        method: string
        params: { signed: { params: string; secrets: Record<string, unknown> } }
      }
      expect(frame.method).toBe(method)
      expect(Object.keys(frame.params)).toEqual(['signed'])
      expect(JSON.parse(frame.params.signed.params)).toEqual(signedParams)
      // Each secret is in that frame once, beside the signed text and not in it.
      for (const secret of secrets) {
        expect(sent[0]!.split(secret)).toHaveLength(2)
        expect(frame.params.signed.params).not.toContain(secret)
        expect(JSON.stringify(frame.params.signed.secrets)).toContain(secret)
      }
    },
  )
})

describe('the vault on a paired browser', () => {
  it('unlocks with the password, which leaves the field as it is sent', async () => {
    let unlocked = false
    const rpc = tradingRpc()
      .handle('wallet.status', () => vaultStatus({ unlocked }))
      .handle('wallet.unlock', () => {
        unlocked = true
        return { unlocked: true }
      })
    renderWeb(<TradingPage />, { rpc })
    expect(await screen.findByText('The wallet vault is locked')).toBeInTheDocument()
    expect(screen.getByText(/then your passkey/)).toBeInTheDocument()
    const field = screen.getByLabelText('Vault password')
    expect(field).toHaveAttribute('type', 'password')
    const submit = screen.getByRole('button', { name: 'Unlock' })
    expect(submit).toBeDisabled()
    fireEvent.change(field, { target: { value: 'hunter2' } })
    fireEvent.click(submit)
    await waitFor(() => expect(rpc.callsTo('wallet.unlock')).toEqual([{ password: 'hunter2' }]))
    // Signed before it was sent: the password went out once, not bare first.
    expect(rpc.signedCalls).toEqual(['wallet.unlock'])
    expect(field).toHaveValue('')
    // The page opens once the vault says it is unlocked.
    expect(await screen.findByRole('radiogroup', { name: /views/i })).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('hunter2')
  })

  it('shows a wrong password at the field, and a closed sheet as nothing', async () => {
    let answer: Error = new Error('Wrong vault password.')
    const rpc = tradingRpc()
      .handle('wallet.status', vaultStatus({ unlocked: false }))
      .handle('wallet.unlock', () => {
        throw answer
      })
    renderWeb(<TradingPage />, { rpc })
    const field = await screen.findByLabelText('Vault password')
    fireEvent.change(field, { target: { value: 'nope' } })
    fireEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Wrong vault password.')
    expect(field).toHaveAttribute('aria-invalid', 'true')

    answer = signCancelled()
    fireEvent.change(field, { target: { value: 'again' } })
    fireEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    await waitFor(() => expect(rpc.callsTo('wallet.unlock')).toHaveLength(2))
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
    expect(screen.getByText('The wallet vault is locked')).toBeInTheDocument()
  })

  it('locks from the page header', async () => {
    const rpc = tradingRpc().handle('wallet.lock', { unlocked: false })
    renderWeb(<TradingPage />, { rpc })
    fireEvent.click(await screen.findByRole('button', { name: 'Lock vault' }))
    await waitFor(() => expect(rpc.callsTo('wallet.lock')).toEqual([{}]))
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Vault locked'))
  })
})
