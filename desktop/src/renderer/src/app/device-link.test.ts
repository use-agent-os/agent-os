import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readDeviceSession, storeDeviceSession } from '@/lib/credentials'
import type { HandshakeAuthProvider, RequestSigner, WsRpcClient } from '@/lib/ws-rpc'
import type { DesktopApi } from '@shared/ipc'
import { NO_DEVICE_ACCESS, useDeviceAccess } from '~/stores/device-access'
import { bindDeviceLink, helloDevices, pairThisDevice } from './device-link'

type Handler = (...args: unknown[]) => void

/** The slice of the RPC client the link uses, scripted. */
class FakeRpc {
  provider: HandshakeAuthProvider | null = null
  listeners = new Map<string, Set<Handler>>()
  call = vi.fn<(method: string, params?: unknown) => Promise<unknown>>(async () => ({}))
  reconnect = vi.fn()
  setHandshakeAuth(provider: HandshakeAuthProvider | null) {
    this.provider = provider
  }
  signer: RequestSigner | null = null
  setRequestSigner(signer: RequestSigner | null) {
    this.signer = signer
  }
  on(event: string, handler: Handler) {
    if (!this.listeners.has(event)) this.listeners.set(event, new Set())
    this.listeners.get(event)!.add(handler)
    return () => this.listeners.get(event)?.delete(handler)
  }
  emit(event: string, ...args: unknown[]) {
    for (const handler of this.listeners.get(event) ?? []) handler(...args)
  }
}

function asClient(rpc: FakeRpc): WsRpcClient {
  return rpc as unknown as WsRpcClient
}

function installBridge(device: Partial<DesktopApi['device']>): DesktopApi['device'] {
  const bridge: DesktopApi['device'] = {
    info: vi.fn(async () => ({ deviceId: 'dev-1', publicKey: 'PUB' })),
    signConnect: vi.fn(async () => null),
    signRequest: vi.fn(async () => ({ ok: false as const, reason: 'failed' as const })),
    remember: vi.fn(async () => true),
    forget: vi.fn(async () => true),
    noteEpoch: vi.fn(async () => null),
    ...device,
  }
  ;(window as unknown as { agentos: unknown }).agentos = { device: bridge }
  return bridge
}

const hello = (devices?: unknown) => ({ protocol: 3, auth: { nonce: 'n', devices } })
const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

beforeEach(() => {
  useDeviceAccess.setState({ ...NO_DEVICE_ACCESS })
  storeDeviceSession(null)
})
afterEach(() => {
  delete (window as unknown as { agentos?: unknown }).agentos
  vi.useRealTimers()
})

describe('helloDevices', () => {
  it('reads the block of a gateway that asks for a device', () => {
    expect(helloDevices(hello({ mode: 'required', epoch: 4, enroll: false }))).toEqual({
      epoch: 4,
      enroll: false,
    })
    expect(helloDevices(hello({ mode: 'required', enroll: true }))).toEqual({
      epoch: null,
      enroll: true,
    })
  })

  it('is null for a gateway that asks for none', () => {
    for (const frame of [null, {}, hello(), hello('required'), hello({ mode: 'off', epoch: 1 })]) {
      expect(helloDevices(frame)).toBeNull()
    }
  })
})

describe('bindDeviceLink', () => {
  it('signs the challenge of a gateway that names itself, then takes a session', async () => {
    const proof = { deviceId: 'dev-1', signature: 'SIG' }
    const bridge = installBridge({ signConnect: vi.fn(async () => proof) })
    const rpc = new FakeRpc()
    rpc.call.mockResolvedValue({ session: 'ds-1' })
    const undo = bindDeviceLink(asClient(rpc))

    expect(await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1' })).toEqual({ device: proof })
    expect(bridge.signConnect).toHaveBeenCalledWith('gw-1', 'n-1')
    rpc.emit('_hello', hello({ mode: 'required', epoch: 2, enroll: false }))
    await flush()

    expect(useDeviceAccess.getState()).toEqual({
      required: true,
      enroll: false,
      proved: true,
      gatewayId: 'gw-1',
      rolledBackFrom: null,
    })
    expect(bridge.noteEpoch).toHaveBeenCalledWith('gw-1', 2)
    expect(rpc.call).toHaveBeenCalledWith('devices.session.create', {})
    expect(readDeviceSession()).toBe('ds-1')

    // Losing the gateway drops the session with the connection.
    rpc.emit('_state', 'disconnected')
    expect(readDeviceSession()).toBe('')
    expect(useDeviceAccess.getState()).toEqual(NO_DEVICE_ACCESS)
    undo()
    expect(rpc.provider).toBeNull()
  })

  it('sends nothing for a challenge without a gateway id, and asks main for nothing', async () => {
    const bridge = installBridge({})
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    expect(await rpc.provider!({ nonce: 'n-1', gatewayId: null })).toBeNull()
    expect(bridge.signConnect).not.toHaveBeenCalled()
    rpc.emit('_hello', hello())
    await flush()
    expect(useDeviceAccess.getState().required).toBe(false)
    expect(rpc.call).not.toHaveBeenCalled()
  })

  it('reports a connection the gateway is holding for pairing', async () => {
    installBridge({})
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    expect(await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1' })).toBeNull()
    rpc.emit('_hello', hello({ mode: 'required', epoch: 0, enroll: true }))
    await flush()
    expect(useDeviceAccess.getState()).toMatchObject({
      required: true,
      enroll: true,
      proved: false,
    })
    expect(rpc.call).not.toHaveBeenCalled()
    expect(readDeviceSession()).toBe('')
  })

  it('believes the gateway over its own signature', async () => {
    // Revoked there, still on this Mac's list: signed, and not accepted.
    installBridge({ signConnect: vi.fn(async () => ({ deviceId: 'dev-1', signature: 'SIG' })) })
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1' })
    rpc.emit('_hello', hello({ mode: 'required', epoch: 3, enroll: true }))
    await flush()
    expect(useDeviceAccess.getState()).toMatchObject({ enroll: true, proved: false })
    expect(rpc.call).not.toHaveBeenCalled()
  })

  it('warns when the gateway shows an older epoch than this Mac has seen', async () => {
    installBridge({
      signConnect: vi.fn(async () => ({ deviceId: 'dev-1', signature: 'SIG' })),
      noteEpoch: vi.fn(async () => 7),
    })
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1' })
    rpc.emit('_hello', hello({ mode: 'required', epoch: 5, enroll: false }))
    await flush()
    expect(useDeviceAccess.getState().rolledBackFrom).toBe(7)
  })

  it('keeps no session when the gateway refuses one, or answers for an earlier connection', async () => {
    installBridge({ signConnect: vi.fn(async () => ({ deviceId: 'dev-1', signature: 'SIG' })) })
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1' })
    rpc.call.mockRejectedValueOnce(new Error('refused'))
    rpc.emit('_hello', hello({ mode: 'required', epoch: 1, enroll: false }))
    await flush()
    expect(readDeviceSession()).toBe('')

    let release: (value: unknown) => void = () => {}
    rpc.call.mockImplementationOnce(() => new Promise((resolve) => (release = resolve)))
    rpc.emit('_hello', hello({ mode: 'required', epoch: 1, enroll: false }))
    rpc.emit('_state', 'disconnected')
    release({ session: 'ds-late' })
    await flush()
    expect(readDeviceSession()).toBe('')
  })

  it('works under a preload without the device bridge', async () => {
    ;(window as unknown as { agentos: unknown }).agentos = { gateway: {} }
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    expect(await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1' })).toBeNull()
  })
})

describe('pairThisDevice', () => {
  it("spends the code with this Mac's public key, remembers the gateway, reconnects", async () => {
    const bridge = installBridge({})
    const rpc = new FakeRpc()
    rpc.call.mockResolvedValue({ deviceId: 'dev-1', gatewayId: 'gw-1', epoch: 4 })
    await pairThisDevice(asClient(rpc), 'ABCD2345', '  Studio Mac ')
    expect(rpc.call).toHaveBeenCalledWith('devices.enroll.complete', {
      code: 'ABCD2345',
      pubkey: 'PUB',
      keyFormat: 'p256-raw',
      label: 'Studio Mac',
    })
    expect(bridge.remember).toHaveBeenCalledWith('gw-1', 4)
    expect(rpc.reconnect).toHaveBeenCalledWith({ force: true })
  })

  it('fails without a device key, and passes on what the gateway refused', async () => {
    installBridge({ info: vi.fn(async () => null) })
    const rpc = new FakeRpc()
    await expect(pairThisDevice(asClient(rpc), 'ABCD2345', '')).rejects.toThrow('NO_DEVICE_KEY')
    expect(rpc.call).not.toHaveBeenCalled()

    const bridge = installBridge({})
    rpc.call.mockRejectedValueOnce(new Error('That pairing code is wrong'))
    await expect(pairThisDevice(asClient(rpc), 'ABCD2345', '')).rejects.toThrow('pairing code')
    expect(bridge.remember).not.toHaveBeenCalled()
    expect(rpc.reconnect).not.toHaveBeenCalled()
  })
})
