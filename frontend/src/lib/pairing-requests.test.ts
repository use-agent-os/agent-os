import { afterEach, describe, expect, it, vi } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { usePairingRequests, waitingPairingRequests } from './pairing-requests'
import {
  bindPairingRequests,
  loadPairingRequests,
  parsePairingList,
  resolvePairingRequest,
} from './pairing-sync'

const T0 = 1_700_000_000 // seconds, as the pairing store stamps them

function list(...pending: Array<Record<string, unknown>>) {
  return {
    channels: [
      { name: 'tg', type: 'telegram', pending, paired: [], locked_until: 0 },
      { name: 'dc', type: 'discord', pending: [], paired: [{ sender_id: '9' }] },
    ],
  }
}

const alice = {
  sender_id: '42',
  username: 'alice',
  display_name: 'Alice',
  chat_id: '42',
  code: 'ABCDEFGH',
  created_at: T0 + 10,
  expires_at: T0 + 3610,
}
const bob = {
  sender_id: '43',
  username: '',
  display_name: 'Bob',
  code: 'HGFEDCBA',
  created_at: T0,
  expires_at: T0 + 3600,
}

afterEach(() => usePairingRequests.getState().reset())

describe('parsePairingList', () => {
  it('lists one request per pending sender, oldest first, in milliseconds', () => {
    const items = parsePairingList(list(alice, bob))
    expect(items.map((i) => i.id)).toEqual(['pairing:tg:43', 'pairing:tg:42'])
    expect(items[1]).toEqual({
      id: 'pairing:tg:42',
      channel: 'tg',
      channelType: 'telegram',
      senderId: '42',
      username: 'alice',
      displayName: 'Alice',
      createdAt: (T0 + 10) * 1000,
      expiresAt: (T0 + 3610) * 1000,
    })
  })

  it('never keeps the pairing code, and skips rows it cannot read', () => {
    const items = parsePairingList({
      channels: [
        null,
        { name: '', pending: [alice] },
        { name: 'tg', type: 'telegram', pending: [{ username: 'no-id' }, 7, alice] },
      ],
    })
    expect(items).toHaveLength(1)
    expect(JSON.stringify(items)).not.toContain('ABCDEFGH')
    expect(parsePairingList(null)).toEqual([])
    expect(parsePairingList({ channels: 'nope' })).toEqual([])
  })
})

describe('waitingPairingRequests', () => {
  it('leaves out requests answered here and requests past their expiry', () => {
    const items = parsePairingList(list(alice, bob))
    const now = (T0 + 3605) * 1000 // bob expired at T0 + 3600
    expect(waitingPairingRequests({ items, hidden: [] }, now).map((i) => i.senderId)).toEqual([
      '42',
    ])
    expect(waitingPairingRequests({ items, hidden: ['pairing:tg:42'] }, now)).toEqual([])
  })
})

describe('pairing request sync', () => {
  it('reads on hello and on activity.changed "pairing", not on other reasons', async () => {
    const rpc = new FakeRpc().handle('channels.pairing.list', list(alice))
    const off = bindPairingRequests(rpc)
    rpc.emit('_hello', {})
    await loadPairingRequests(rpc)
    expect(usePairingRequests.getState().items.map((i) => i.senderId)).toEqual(['42'])
    const reads = rpc.callsTo('channels.pairing.list').length

    rpc.emit('activity.changed', { reasons: ['child', 'cron'] })
    expect(rpc.callsTo('channels.pairing.list')).toHaveLength(reads)

    rpc.handle('channels.pairing.list', list(alice, bob))
    rpc.emit('activity.changed', { reasons: ['pairing'] })
    await loadPairingRequests(rpc)
    expect(usePairingRequests.getState().items.map((i) => i.senderId)).toEqual(['43', '42'])

    off()
    expect(rpc.listenerCount('activity.changed')).toBe(0)
    expect(rpc.listenerCount('_hello')).toBe(0)
  })

  it('lists nothing from a gateway without the method', async () => {
    const rpc = new FakeRpc()
    await loadPairingRequests(rpc)
    expect(usePairingRequests.getState()).toMatchObject({ items: [], loaded: true })
  })

  it('approves through channels.pairing.approve and reads the list again', async () => {
    const rpc = new FakeRpc()
      .handle('channels.pairing.list', list(alice))
      .handle('channels.pairing.approve', { channel: 'tg', senderId: '42', status: 'paired' })
    await loadPairingRequests(rpc)
    const [request] = usePairingRequests.getState().items
    rpc.handle('channels.pairing.list', list())

    await resolvePairingRequest(rpc, request!, true)

    expect(rpc.callsTo('channels.pairing.approve')).toEqual([{ channel: 'tg', senderId: '42' }])
    expect(rpc.callsTo('channels.pairing.deny')).toEqual([])
    expect(usePairingRequests.getState().items).toEqual([])
  })

  it('denies through channels.pairing.deny', async () => {
    const rpc = new FakeRpc()
      .handle('channels.pairing.list', list(alice))
      .handle('channels.pairing.deny', { channel: 'tg', senderId: '42', status: 'denied' })
    await loadPairingRequests(rpc)
    const [request] = usePairingRequests.getState().items
    await resolvePairingRequest(rpc, request!, false)
    expect(rpc.callsTo('channels.pairing.deny')).toEqual([{ channel: 'tg', senderId: '42' }])
    expect(rpc.callsTo('channels.pairing.approve')).toEqual([])
  })

  it('keeps a refused request and throws', async () => {
    const rpc = new FakeRpc()
      .handle('channels.pairing.list', list(alice))
      .handle('channels.pairing.approve', () => {
        throw new Error('Pairing a channel sender requires a person')
      })
    await loadPairingRequests(rpc)
    const [request] = usePairingRequests.getState().items
    await expect(resolvePairingRequest(rpc, request!, true)).rejects.toThrow('requires a person')
    await new Promise((resolve) => setTimeout(resolve, 0)) // let the re-read land
    expect(usePairingRequests.getState().hidden).toEqual([])
    expect(waitingPairingRequests(usePairingRequests.getState(), T0 * 1000)).toHaveLength(1)
    // The list was read again: the request is still pending there.
    expect(rpc.callsTo('channels.pairing.list')).toHaveLength(2)
  })

  it('drops a request the gateway no longer has after a failed answer', async () => {
    // Answered from the CLI meanwhile (no event reaches the console), or expired.
    const rpc = new FakeRpc()
      .handle('channels.pairing.list', list(alice))
      .handle('channels.pairing.approve', () => {
        throw new Error('Telegram access request not found: 42')
      })
    await loadPairingRequests(rpc)
    const [request] = usePairingRequests.getState().items
    rpc.handle('channels.pairing.list', list())
    await expect(resolvePairingRequest(rpc, request!, true)).rejects.toThrow('not found')
    await vi.waitFor(() => expect(usePairingRequests.getState().items).toEqual([]))
  })
})
