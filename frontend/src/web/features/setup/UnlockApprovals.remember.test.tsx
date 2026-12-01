import '@/test/web'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import { noteOperatorHello } from '@/lib/operator-standing'
import {
  readOperatorProof,
  readOperatorSecret,
  storeOperatorProof,
  storeOperatorSecret,
} from '@/lib/operator-proof'
import { FakeRpc } from '@/test/fake-rpc'
import { testQueryClient, WebTestProviders } from '@/test/render-web'
import { UnlockForm } from './UnlockApprovals'

function mount(rpc: FakeRpc) {
  return render(
    <WebTestProviders rpc={rpc} queryClient={testQueryClient()}>
      <UnlockForm />
    </WebTestProviders>,
  )
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: true } } })
})

describe('the unlock bar once the browser is the operator', () => {
  it('trades a pasted secret for a remembered proof, once', async () => {
    storeOperatorSecret('s3cret')
    const rpc = new FakeRpc().handle('operator.session.remember', { proof: 'p-1' })
    mount(rpc)

    await waitFor(() => expect(readOperatorProof()).toBe('p-1'))
    expect(readOperatorSecret()).toBeNull()
    expect(rpc.callsTo('operator.session.remember')).toHaveLength(1)
  })

  it('says this browser is remembered, and Forget revokes its proof on the gateway', async () => {
    storeOperatorProof('mine')
    const rpc = new FakeRpc().handle('operator.session.revoke', { revoked: true })
    rpc.connect = () => undefined
    mount(rpc)

    expect(screen.getByText('This browser is remembered')).toBeVisible()
    expect(screen.getByText(/stays unlocked across gateway restarts/)).toBeVisible()
    expect(rpc.callsTo('operator.session.remember')).toEqual([])

    await userEvent.click(screen.getByRole('button', { name: 'Forget' }))

    await waitFor(() => expect(rpc.callsTo('operator.session.revoke')).toEqual([{ proof: 'mine' }]))
    expect(readOperatorProof()).toBeNull()
  })
})
