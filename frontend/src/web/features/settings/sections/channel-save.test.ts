import { afterEach, describe, expect, it } from 'vitest'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { WsRpcClient } from '@/lib/ws-rpc'
import { saveChannelEntry } from './channel-save'

afterEach(() => useDeviceGate.setState({ ...NO_DEVICE_GATE }))

/** A real client on a socket that answers yes; every frame it sends is kept. */
async function client(sent: string[]): Promise<WsRpcClient> {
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
        this.onmessage?.({ data: JSON.stringify({ type: 'res', id, ok: true, payload: {} }) }),
      )
    }
    close() {}
  }
  const rpc = new WsRpcClient({ WebSocketImpl: Socket as unknown as typeof WebSocket })
  rpc.waitForConnection = () => Promise.resolve()
  rpc.setRequestSigner(async (_method, all) => ({
    signed: { params: JSON.stringify(all), signature: 'SIG' },
  }))
  rpc.connect('ws://test/ws', null)
  await new Promise((resolve) => setTimeout(resolve, 0))
  return rpc
}

const ENTRY = { type: 'telegram', name: 'tg', token: '123:bot-secret' }

describe('saving a channel entry', () => {
  it('on a paired browser sends the entry once, inside a signed write, and no bare check', async () => {
    useDeviceGate.setState({
      required: true,
      enroll: false,
      sessionNotSent: false,
      via: 'device_session',
    })
    const sent: string[] = []
    const rpc = await client(sent)
    await saveChannelEntry(rpc, ENTRY, 'rev-1')
    expect(sent).toHaveLength(1)
    const frame = JSON.parse(sent[0]!) as {
      method: string
      params: { signed: { params: string } }
    }
    expect(frame.method).toBe('onboarding.channel.upsert')
    expect(Object.keys(frame.params)).toEqual(['signed'])
    expect(JSON.parse(frame.params.signed.params)).toEqual({
      entry: ENTRY,
      expectedRevision: 'rev-1',
    })
    // The token crosses the wire once, and only in what was signed.
    expect(sent.join('').split('123:bot-secret')).toHaveLength(2)
    rpc.disconnect()
  })

  it('on any other connection checks the entry, then writes it, as it always did', async () => {
    const sent: string[] = []
    const rpc = await client(sent)
    await saveChannelEntry(rpc, ENTRY, null)
    const frames = sent.map((frame) => JSON.parse(frame) as { method: string; params: unknown })
    expect(frames.map((frame) => frame.method)).toEqual([
      'onboarding.channel.probe',
      'onboarding.channel.upsert',
    ])
    expect(frames[0]!.params).toEqual({ entry: ENTRY })
    expect(frames[1]!.params).toEqual({ entry: ENTRY })
    rpc.disconnect()
  })
})
