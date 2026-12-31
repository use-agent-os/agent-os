import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { connectWithOperatorProof } from './operator-connect'
import { connectUnlocked } from './operator-fragment'
import {
  reauthenticate,
  storeOperatorProof,
  storeOperatorSecret,
} from './operator-proof'
import { rememberOnceAccepted } from './operator-remember'
import { noteOperatorHello, useOperatorStanding } from './operator-standing'
import { WsRpcClient } from './ws-rpc'

// What each handshake presents, through the real client: the ones it makes by itself too.

class Socket {
  static all: Socket[] = []
  static OPEN = 1
  readyState = 1
  sent: { id: string; method: string; params: Record<string, unknown> }[] = []
  onopen: (() => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor(public url: string) {
    Socket.all.push(this)
  }
  send(data: string) {
    this.sent.push(JSON.parse(data))
  }
  close() {
    this.readyState = 3
    this.onclose?.()
  }
  say(frame: unknown) {
    this.onmessage?.({ data: JSON.stringify(frame) })
  }
}

const OWN = `ws://${location.host}/ws`
const socket = () => Socket.all.at(-1)!
/** The gateway's challenge; returns what the console presents. */
function challenge(): unknown {
  socket().say({ type: 'event', event: 'connect.challenge', payload: { nonce: 'n' } })
  return socket().sent.find((f) => f.method === 'connect')!.params.auth
}
const welcome = (proved: boolean, via: string | null = proved ? null : 'unbound') =>
  socket().say({ protocol: 3, auth: { operator: { proved, via, presented: true } } })
async function answer(method: string, payload: unknown) {
  await vi.waitFor(() => expect(socket().sent.some((f) => f.method === method)).toBe(true))
  socket().say({
    type: 'res',
    id: socket().sent.find((f) => f.method === method)!.id,
    ok: true,
    payload,
  })
  await vi.advanceTimersByTimeAsync(0)
}
/** The connection drops, and the client connects again by itself. */
async function drop() {
  const had = Socket.all.length
  socket().close()
  await vi.advanceTimersByTimeAsync(20_000)
  expect(Socket.all.length).toBeGreaterThan(had)
}

let rpc: WsRpcClient
beforeEach(() => {
  vi.useFakeTimers()
  sessionStorage.clear()
  localStorage.clear()
  Socket.all = []
  useOperatorStanding.setState(useOperatorStanding.getInitialState(), true)
  rpc = new WsRpcClient({ WebSocketImpl: Socket as unknown as typeof WebSocket })
  rpc.on('_hello', noteOperatorHello)
})
afterEach(() => {
  rpc.disconnect()
  vi.useRealTimers()
})

const paste = (secret: string) => {
  storeOperatorSecret(secret)
  rememberOnceAccepted(rpc)
  reauthenticate(rpc)
}

describe('a handshake presents what the browser holds then', () => {
  it('the proof and no secret, once the pasted secret was traded', async () => {
    connectWithOperatorProof(rpc, OWN, null)
    expect(challenge()).toBeUndefined()
    welcome(false)
    paste('s3cret')
    expect(challenge()).toEqual({ operatorSecret: 's3cret' })
    welcome(true)
    await answer('operator.session.remember', { proof: 'p-1' })
    // No reconnect now, and the next one has the proof.
    expect(Socket.all).toHaveLength(2)
    await drop()
    expect(challenge()).toEqual({ operatorProof: 'p-1' })
  })

  it('the proof of a link that was redeemed on this connection', async () => {
    history.replaceState(null, '', '/control/#unlock=one-shot')
    connectUnlocked(rpc, OWN, null)
    expect(challenge()).toBeUndefined()
    welcome(false)
    await answer('operator.unlock.redeem', { proof: 'p-link' })
    await drop()
    expect(challenge()).toEqual({ operatorProof: 'p-link' })
  })

  it('the proof that another tab was given meanwhile, and nothing once it is forgotten', async () => {
    connectWithOperatorProof(rpc, OWN, null)
    expect(challenge()).toBeUndefined()
    welcome(false)
    storeOperatorProof('p-other-tab')
    await drop()
    expect(challenge()).toEqual({ operatorProof: 'p-other-tab' })
    welcome(true)
    storeOperatorProof(null)
    await drop()
    expect(challenge()).toBeUndefined()
  })

  it('nothing to another gateway, by itself or not', async () => {
    storeOperatorSecret('s3cret')
    storeOperatorProof('p-1')
    connectWithOperatorProof(rpc, 'ws://10.9.8.7:18791/ws', 'its-token')
    expect(challenge()).toEqual({ token: 'its-token' })
    welcome(false)
    await drop()
    expect(challenge()).toEqual({ token: 'its-token' })
    reauthenticate(rpc)
    expect(challenge()).toBeUndefined()
  })
})
