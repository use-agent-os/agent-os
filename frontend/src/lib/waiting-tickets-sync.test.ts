import { beforeEach, describe, expect, it, vi } from 'vitest'
import { refreshAttention, useAttentionReads } from '@/lib/attention-reads'
import { NO_TICKETS, useWaitingTickets } from '@/lib/waiting-tickets'
import { FakeRpc } from '@/test/fake-rpc'
import { status, ticket } from '@/test/github-work'
import { bindWaitingTickets, loadWaitingTickets } from './waiting-tickets-sync'

const one = ticket(1, { stage: 'needs_you', stageReason: 'run_failed' })
const two = ticket(2, { stage: 'needs_you', stageReason: 'run_failed' })
const ids = () => useWaitingTickets.getState().tickets.map((each) => each.ticketId)

let rpc: FakeRpc
beforeEach(() => {
  useAttentionReads.setState({}, true)
  useWaitingTickets.setState(NO_TICKETS)
  rpc = new FakeRpc().handle('work.status', status())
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
    [{ code: 'work.operator_required', details: { kind: 'process' } }, false, []],
    // A gateway that is stopping, and one that is too busy.
    [{ code: 'UNAVAILABLE' }, true, ['t1']],
    [{ code: 'UNAVAILABLE', details: null }, true, ['t1']],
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

  it.each([
    ['METHOD_NOT_FOUND', undefined],
    ['work.operator_required', { kind: 'process' }],
  ])('%s is a failed read from a gateway that listed the method', async (code, details) => {
    rpc.handle('work.tickets', { tickets: [one], nextCursor: null })
    const off = bindWaitingTickets(rpc, () => true)
    rpc.emit('_hello', {})
    await vi.waitFor(() => expect(ids()).toEqual(['t1']))
    rpc.handle('work.tickets', () => {
      throw Object.assign(new Error('no'), { code, details })
    })
    refreshAttention()
    await vi.waitFor(() => expect(useAttentionReads.getState().github?.failed).toBe(true))
    expect(ids()).toEqual(['t1'])
    off()
  })

  it('asks a gateway for nothing that does not offer the list', async () => {
    let offered = false
    const off = bindWaitingTickets(rpc, () => offered)
    rpc.handle('work.tickets', { tickets: [one], nextCursor: null })
    rpc.emit('_hello', {})
    rpc.emit('work.changed', { reasons: ['tickets'] })
    refreshAttention()
    expect(rpc.calls).toEqual([])
    expect(useAttentionReads.getState().github).toBeUndefined()
    offered = true
    rpc.emit('_hello', {})
    await vi.waitFor(() => expect(ids()).toEqual(['t1']))
    off()
  })

  it('lets the tickets go with the gateway they are from, also when the next one does not tell', async () => {
    rpc.currentUrl = 'ws://one/ws'
    rpc.handle('work.tickets', { tickets: [one], nextCursor: '1:1' })
    const off = bindWaitingTickets(rpc)
    rpc.emit('_hello', {})
    await vi.waitFor(() => expect(ids()).toEqual(['t1']))
    rpc.handle('work.tickets', () => {
      throw new Error('down')
    })
    // The same gateway again: what it said stands until it says otherwise.
    rpc.emit('_hello', {})
    await vi.waitFor(() => expect(useAttentionReads.getState().github?.failed).toBe(true))
    expect(ids()).toEqual(['t1'])

    rpc.currentUrl = 'ws://two/ws'
    rpc.emit('_hello', {})
    expect(useWaitingTickets.getState()).toEqual(NO_TICKETS)
    await vi.waitFor(() => expect(rpc.callsTo('work.tickets')).toHaveLength(3))
    expect(useWaitingTickets.getState()).toEqual(NO_TICKETS)

    // From then on it is this one that is known.
    rpc.handle('work.tickets', { tickets: [two], nextCursor: null })
    rpc.emit('_hello', {})
    await vi.waitFor(() => expect(ids()).toEqual(['t2']))
    rpc.emit('_hello', {})
    expect(ids()).toEqual(['t2'])
    off()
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

describe('a hold of changes that waits for the owner', () => {
  const queued = ticket(3, { stage: 'queued', stageReason: 'change_held' })
  const holds = (reason: string) => status({ change: { state: 'blocked', reason } })
  const held = () => useWaitingTickets.getState().held
  beforeEach(() => {
    rpc.handle('work.status', holds('git_not_found'))
    rpc.handle('work.tickets', ({ stage }: { stage: string }) => ({
      tickets: stage === 'queued' ? [queued] : stage === 'needs_you' ? [one] : [],
    }))
  })

  it('is in the store with what waits for it, beside the tickets', async () => {
    await loadWaitingTickets(rpc)
    expect(held()).toEqual({ reason: 'git_not_found', tickets: [{ ticketId: 't3', attempt: 1 }] })
    expect(ids()).toEqual(['t1'])
    expect(useAttentionReads.getState().held?.failed).toBe(false)
  })

  it.each([
    [{ code: 'UNAVAILABLE' }, true],
    [{}, true],
    [{ code: 'METHOD_NOT_FOUND' }, false],
    [{ code: 'work.operator_required' }, false],
  ])('after %j its read has failed: %s, and the tickets are listed', async (error, failed) => {
    await loadWaitingTickets(rpc)
    useWaitingTickets.setState({ tickets: [] })
    rpc.handle('work.status', () => {
      throw Object.assign(new Error('no'), error)
    })
    await loadWaitingTickets(rpc)
    const { github, held: read } = useAttentionReads.getState()
    expect([github?.failed, read?.failed]).toEqual([false, failed])
    expect(held()?.reason).toBe(failed ? 'git_not_found' : undefined)
    expect(ids()).toEqual(['t1'])
  })

  it('is read again when the gateway names tickets, changes or the source, and by a refresh', async () => {
    const off = bindWaitingTickets(rpc)
    const reads = () => rpc.callsTo('work.status').length
    for (const [reason, more] of [
      ['source', 1],
      ['tickets', 1],
      ['changes', 1],
      ['events', 0],
    ] as const) {
      const before = reads()
      rpc.emit('work.changed', { reasons: [reason] })
      await vi.waitFor(() => expect(held()).not.toBeNull())
      await new Promise((done) => setTimeout(done, 5))
      expect(reads() - before, reason).toBe(more)
    }
    rpc.handle('work.status', status())
    refreshAttention()
    await vi.waitFor(() => expect(held()).toBeNull())
    off()
  })

  it('goes with the gateway it is from', async () => {
    rpc.currentUrl = 'ws://one/ws'
    const off = bindWaitingTickets(rpc)
    rpc.emit('_hello', {})
    await vi.waitFor(() => expect(held()).not.toBeNull())
    rpc.currentUrl = 'ws://two/ws'
    rpc.handle('work.status', () => new Promise(() => {}))
    rpc.emit('_hello', {})
    expect(held()).toBeNull()
    off()
  })
})
