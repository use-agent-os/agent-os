import { afterEach, describe, expect, it } from 'vitest'
import { NO_DEVICE_GATE, useDeviceGate } from './device-gate'
import { secretParamNames } from './sign-terms'
import { callWithSecret } from './secret-write'
import { WsRpcClient } from './ws-rpc'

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
  // As the passkey signer splits a request: by the method's own list of names.
  rpc.setRequestSigner(async (method, all) => {
    const rest: Record<string, unknown> = { ...all }
    const secrets: Record<string, unknown> = {}
    for (const name of secretParamNames(method))
      if (name in rest) {
        secrets[name] = rest[name]
        delete rest[name]
      }
    return { signed: { params: JSON.stringify(rest), signature: 'SIG', secrets } }
  })
  rpc.connect('ws://test/ws', null)
  await new Promise((resolve) => setTimeout(resolve, 0))
  return rpc
}

describe('a settings write that carries a secret', () => {
  it('on a paired browser goes out once, signed, with the value beside the signature', async () => {
    useDeviceGate.setState({
      required: true,
      enroll: false,
      sessionNotSent: false,
      via: 'device_session',
    })
    const sent: string[] = []
    const rpc = await client(sent)
    await callWithSecret(rpc, 'env.set', { name: 'ACME_API_KEY', value: 'sk-secret-1' })
    expect(sent).toHaveLength(1)
    const frame = JSON.parse(sent[0]!) as {
      method: string
      params: { signed: { params: string; secrets: unknown } }
    }
    expect(frame.method).toBe('env.set')
    expect(Object.keys(frame.params)).toEqual(['signed'])
    expect(frame.params.signed.params).toBe('{"name":"ACME_API_KEY"}')
    expect(frame.params.signed.secrets).toEqual({ value: 'sk-secret-1' })
    expect(sent[0]!.split('sk-secret-1')).toHaveLength(2)
    rpc.disconnect()
  })

  it('on any other connection is sent as it always was', async () => {
    const sent: string[] = []
    const rpc = await client(sent)
    await callWithSecret(rpc, 'env.set', { name: 'ACME_API_KEY', value: 'sk-secret-1' })
    expect(sent).toHaveLength(1)
    expect(JSON.parse(sent[0]!).params).toEqual({ name: 'ACME_API_KEY', value: 'sk-secret-1' })
    rpc.disconnect()
  })
})
