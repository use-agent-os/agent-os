import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { makeProposal } from '@/test/setup-proposals'
import { useOperatorStanding } from './operator-standing'
import { useSetupProposals } from './setup-proposals-store'
import { approveProposal, denyProposal, POLL_MS, startSetupSync } from './setup-sync'
import { RpcError } from './ws-rpc'

const HELLO = { auth: { operator: { proved: true, via: null, presented: true } } }

function rpc(methods: string[] | null = ['setup.proposals.list']): FakeRpc {
  const fake = new FakeRpc()
  fake.methods = methods
  return fake
}

beforeEach(() => {
  vi.useFakeTimers()
  useSetupProposals.getState().reset()
  useOperatorStanding.setState({ known: false, proved: false, via: null, presented: false })
})
afterEach(() => vi.useRealTimers())

describe('following the gateway', () => {
  it('loads the list on the first hello and records the console standing', async () => {
    const fake = rpc().handle('setup.proposals.list', { proposals: [makeProposal()] })
    const stop = startSetupSync(fake.asClient(), HELLO)
    await vi.advanceTimersByTimeAsync(0)
    expect(useSetupProposals.getState().supported).toBe(true)
    expect(Object.keys(useSetupProposals.getState().items)).toEqual(['sp_demo0001'])
    expect(useOperatorStanding.getState().proved).toBe(true)
    stop()
  })

  it('hides the feature on a gateway that does not list the methods, and never calls them', async () => {
    const fake = rpc(['health'])
    const stop = startSetupSync(fake.asClient(), HELLO)
    await vi.advanceTimersByTimeAsync(POLL_MS * 2)
    expect(useSetupProposals.getState().supported).toBe(false)
    expect(fake.callsTo('setup.proposals.list')).toEqual([])
    stop()
  })

  it('takes created and decided events, and falls back to polling', async () => {
    const fake = rpc().handle('setup.proposals.list', { proposals: [] })
    const stop = startSetupSync(fake.asClient(), HELLO)
    await vi.advanceTimersByTimeAsync(0)
    fake.emit('setup.proposal.created', { proposal: makeProposal() })
    expect(useSetupProposals.getState().items['sp_demo0001']?.status).toBe('pending')
    fake.emit('setup.proposal.decided', { proposal: makeProposal({ status: 'applied' }) })
    expect(useSetupProposals.getState().items['sp_demo0001']?.status).toBe('applied')

    fake.handle('setup.proposals.list', { proposals: [makeProposal({ status: 'denied' })] })
    await vi.advanceTimersByTimeAsync(POLL_MS)
    expect(useSetupProposals.getState().items['sp_demo0001']?.status).toBe('denied')
    stop()
  })

  it('shows nothing, and says why elsewhere, when the gateway refuses this connection to read', async () => {
    const error = Object.assign(new RpcError('agent'), { code: 'setup.operator_required' })
    const fake = rpc().handle('setup.proposals.list', () => {
      throw error
    })
    const stop = startSetupSync(fake.asClient(), HELLO)
    await vi.advanceTimersByTimeAsync(0)
    expect(useSetupProposals.getState().items).toEqual({})
    expect(useSetupProposals.getState().loaded).toBe(true)
    stop()
  })

  it('clears the proposals when the socket drops', async () => {
    const fake = rpc().handle('setup.proposals.list', { proposals: [makeProposal()] })
    const stop = startSetupSync(fake.asClient(), HELLO)
    await vi.advanceTimersByTimeAsync(0)
    fake.setState('disconnected')
    expect(useSetupProposals.getState().items).toEqual({})
    stop()
  })
})

describe('deciding', () => {
  it('approves with the id and the content hash the card showed, and stores the result', async () => {
    const proposal = makeProposal()
    const fake = rpc().handle('setup.proposals.approve', {
      proposal: { ...proposal, status: 'applied', result: { restartRequired: true } },
      restartRequired: true,
    })
    await approveProposal(fake.asClient(), proposal)
    expect(fake.callsTo('setup.proposals.approve')).toEqual([
      { id: 'sp_demo0001', contentHash: 'hash-1' },
    ])
    expect(useSetupProposals.getState().items['sp_demo0001']?.status).toBe('applied')
  })

  it('re-reads the proposal when the gateway refuses, and rethrows', async () => {
    const proposal = makeProposal()
    const refusal = Object.assign(new RpcError('hash'), { code: 'setup.hash_mismatch' })
    const fake = rpc()
      .handle('setup.proposals.approve', () => {
        throw refusal
      })
      .handle('setup.proposals.get', { proposal: { ...proposal, contentHash: 'hash-2' } })
    await expect(approveProposal(fake.asClient(), proposal)).rejects.toBe(refusal)
    expect(useSetupProposals.getState().items['sp_demo0001']?.contentHash).toBe('hash-2')
  })

  it('denies with an optional trimmed reason', async () => {
    const proposal = makeProposal()
    const fake = rpc().handle('setup.proposals.deny', {
      proposal: { ...proposal, status: 'denied', result: { reason: 'no' } },
    })
    await denyProposal(fake.asClient(), proposal, '  no  ')
    await denyProposal(fake.asClient(), proposal, '   ')
    expect(fake.callsTo('setup.proposals.deny')).toEqual([
      { id: 'sp_demo0001', reason: 'no' },
      { id: 'sp_demo0001' },
    ])
  })
})
