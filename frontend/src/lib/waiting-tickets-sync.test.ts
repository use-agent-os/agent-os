import { beforeEach, describe, expect, it, vi } from 'vitest'
import { refreshAttention, useAttentionReads } from '@/lib/attention-reads'
import { NO_TICKETS, useWaitingTickets } from '@/lib/waiting-tickets'
import { FakeRpc } from '@/test/fake-rpc'
import { ticket } from '@/test/web-github'
import { bindWaitingTickets, loadWaitingTickets } from './waiting-tickets-sync'

const one = ticket(1, { stage: 'needs_you', stageReason: 'run_failed' })
const two = ticket(2, { stage: 'needs_you', stageReason: 'run_failed' })
const ids = () => useWaitingTickets.getState().tickets.map((each) => each.ticketId)

let rpc: FakeRpc
beforeEach(() => {
  useAttentionReads.setState({}, true)
  useWaitingTickets.setState(NO_TICKETS)
  rpc = new FakeRpc()
})

describe('waiting tickets', () => {
  it('asks for the ones that need the owner and lists each once', async () => {
    rpc.handle('work.tickets', { tickets: [two, one, two], nextCursor: null })
    await loadWaitingTickets(rpc)
    expect(rpc.callsTo('work.tickets')).toEqual([{ stage: 'needs_you', limit: 100 }])
    expect(ids()).toEqual(['t2', 't1'])
    expect(useWaitingTickets.getState().more).toBe(false)
  })

  it('knows when the gateway has more, and when it no longer has', async () => {
    rpc.handle('work.tickets', { tickets: [one], nextCursor: '1:1' })
    await loadWaitingTickets(rpc)
    expect(useWaitingTickets.getState().more).toBe(true)
    // An older contract leaves the cursor out.
    rpc.handle('work.tickets', { tickets: [one] })
    await loadWaitingTickets(rpc)
    expect(useWaitingTickets.getState().more).toBe(false)
  })

  it.each([
    [{ code: 'METHOD_NOT_FOUND' }, false, []],
    [{ code: 'UNAVAILABLE' }, false, []],
    [{ code: 'UNAVAILABLE', details: null }, false, []],
    [{ code: 'work.operator_required', details: { kind: 'process' } }, false, []],
    [{ code: 'UNAVAILABLE', details: { code: 'REQUEST_START_TIMEOUT' } }, true, ['t1']],
    [{ code: 'INTERNAL_ERROR' }, true, ['t1']],
    [{}, true, ['t1']],
  ])('after %j: failed %s, listed %j', async (error, failed, listed) => {
    rpc.handle('work.tickets', { tickets: [one], nextCursor: '1:1' })
    await loadWaitingTickets(rpc)
    rpc.handle('work.tickets', () => {
      throw Object.assign(new Error('no'), error)
    })
    await loadWaitingTickets(rpc)
    expect(useAttentionReads.getState().github?.failed).toBe(failed)
    expect(ids()).toEqual(listed)
    expect(useWaitingTickets.getState().more).toBe(listed.length > 0)
  })

  it('follows the connection until it is let go', async () => {
    rpc.handle('work.tickets', { tickets: [one], nextCursor: null })
    const reads = () => rpc.callsTo('work.tickets').length
    const off = bindWaitingTickets(rpc)
    rpc.emit('_hello', {})
    await vi.waitFor(() => expect(ids()).toEqual(['t1']))
    refreshAttention()
    await vi.waitFor(() => expect(reads()).toBe(2))
    off()
    rpc.emit('_hello', {})
    rpc.emit('work.changed', { reasons: ['tickets'] })
    refreshAttention()
    expect(reads()).toBe(2)
  })
})
