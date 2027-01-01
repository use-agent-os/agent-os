import '@/test/web'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import { noteOperatorHello } from '@/lib/operator-standing'
import { readOperatorProof, storeOperatorProof } from '@/lib/operator-proof'
import { FakeRpc } from '@/test/fake-rpc'
import { testQueryClient, WebTestProviders } from '@/test/render-web'
import { RememberedBrowsers } from './RememberedBrowsers'

const LIST = {
  lifetimeDays: 30,
  sessions: [
    {
      id: 'op_a',
      label: 'Chrome on Linux',
      createdAt: 1,
      lastUsedAt: 1_750_000_000_000,
      expiresAt: 1_752_592_000_000,
      current: true,
    },
    {
      id: 'op_b',
      label: 'Safari on macOS',
      createdAt: 0,
      lastUsedAt: 1_749_000_000_000,
      expiresAt: 1_751_592_000_000,
      current: false,
    },
  ],
}

function mount(rpc: FakeRpc) {
  return render(
    <WebTestProviders rpc={rpc} queryClient={testQueryClient()}>
      <RememberedBrowsers />
    </WebTestProviders>,
  )
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: true } } })
})

describe('the remembered browsers list', () => {
  it('marks this browser and forgets another one without locking this one', async () => {
    storeOperatorProof('mine')
    const rpc = new FakeRpc()
      .handle('operator.session.list', LIST)
      .handle('operator.session.forget', { forgotten: true })
    mount(rpc)
    expect(await screen.findByText('Chrome on Linux')).toBeVisible()
    expect(screen.getByText(/This browser/)).toBeVisible()
    expect(rpc.callsTo('operator.session.list')).toEqual([{ proof: 'mine' }])

    const rows = screen.getAllByRole('listitem')
    await userEvent.click(rows[1]!.querySelector('button')!)

    await waitFor(() => expect(rpc.callsTo('operator.session.forget')).toEqual([{ id: 'op_b' }]))
    expect(readOperatorProof()).toBe('mine')
  })

  it('forgetting this browser drops its stored proof', async () => {
    storeOperatorProof('mine')
    const rpc = new FakeRpc()
      .handle('operator.session.list', LIST)
      .handle('operator.session.forget', { forgotten: true })
    rpc.connect = () => undefined
    ;(rpc as unknown as { currentUrl: string }).currentUrl = 'ws://localhost/ws'
    mount(rpc)
    await screen.findByText('Chrome on Linux')

    await userEvent.click(screen.getAllByRole('listitem')[0]!.querySelector('button')!)

    await waitFor(() => expect(readOperatorProof()).toBeNull())
  })

  it('asks a locked browser to unlock first and reads nothing', () => {
    noteOperatorHello({ auth: { operator: { proved: false, via: 'unbound', presented: false } } })
    const rpc = new FakeRpc()
    mount(rpc)
    expect(screen.getByText(/Unlock this browser to see and forget/)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Unlock' })).toBeEnabled()
    expect(rpc.callsTo('operator.session.list')).toEqual([])
  })
})
