import { mkdtempSync, readFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { deviceSessionReady, readDeviceSession, storeDeviceSession } from '@/lib/credentials'
import type { HandshakeAuthProvider, RequestSigner, WsRpcClient } from '@/lib/ws-rpc'
import type { DesktopApi } from '@shared/ipc'
import { NO_DEVICE_ACCESS, useDeviceAccess } from '~/stores/device-access'
import { DeviceKeyStore } from '../../../main/device-key'
import { bindDeviceLink, helloDevices, pairThisDevice } from './device-link'

type Handler = (...args: unknown[]) => void

const URL_1 = 'wss://box.example/ws'
const signed = { proof: { deviceId: 'dev-1', signature: 'SIG' }, reason: null }

/** The slice of the RPC client the link uses, scripted. */
class FakeRpc {
  provider: HandshakeAuthProvider | null = null
  listeners = new Map<string, Set<Handler>>()
  call = vi.fn<(method: string, params?: unknown) => Promise<unknown>>(async () => ({}))
  reconnect = vi.fn()
  currentUrl = URL_1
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
    signConnect: vi.fn(async () => ({ proof: null, reason: 'not_paired' as const })),
    signRequest: vi.fn(async () => ({ ok: false as const, reason: 'failed' as const })),
    remember: vi.fn(async () => true),
    forget: vi.fn(async () => true),
    renew: vi.fn(async () => ({ deviceId: 'dev-2', publicKey: 'PUB2' })),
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
  it('puts a stored device credential alongside the signed proof', async () => {
    const token = 'dt1_' + 'a'.repeat(64)
    installBridge({
      signConnect: vi.fn(async () => ({ proof: { ...signed.proof, token }, reason: null })),
    })
    const rpc = new FakeRpc()
    const undo = bindDeviceLink(asClient(rpc))
    expect(await rpc.provider!({ nonce: 'n', gatewayId: 'gw-1', url: URL_1 })).toEqual({
      device: signed.proof,
      token,
    })
    undo()
  })

  it('signs the challenge of a gateway that names itself, then takes a session', async () => {
    const bridge = installBridge({ signConnect: vi.fn(async () => signed) })
    const rpc = new FakeRpc()
    rpc.call.mockResolvedValue({ session: 'ds-1' })
    const undo = bindDeviceLink(asClient(rpc))

    expect(await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })).toEqual({
      device: signed.proof,
    })
    expect(bridge.signConnect).toHaveBeenCalledWith('gw-1', 'n-1', URL_1)
    rpc.emit('_hello', hello({ mode: 'required', epoch: 2, enroll: false }))
    await flush()

    expect(useDeviceAccess.getState()).toEqual({
      required: true,
      enroll: false,
      hold: null,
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
    expect(await rpc.provider!({ nonce: 'n-1', gatewayId: null, url: URL_1 })).toBeNull()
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
    expect(await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })).toBeNull()
    rpc.emit('_hello', hello({ mode: 'required', epoch: 0, enroll: true }))
    await flush()
    expect(useDeviceAccess.getState()).toMatchObject({
      required: true,
      enroll: true,
      hold: 'not_paired',
      proved: false,
    })
    expect(rpc.call).not.toHaveBeenCalled()
    expect(readDeviceSession()).toBe('')
  })

  it('believes the gateway over its own signature', async () => {
    // Revoked there, still on this Mac's list: signed, and not accepted.
    installBridge({ signConnect: vi.fn(async () => signed) })
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })
    rpc.emit('_hello', hello({ mode: 'required', epoch: 3, enroll: true }))
    await flush()
    expect(useDeviceAccess.getState()).toMatchObject({
      enroll: true,
      hold: 'rejected',
      proved: false,
    })
    expect(rpc.call).not.toHaveBeenCalled()
  })

  it('tells a dismissed Touch ID sheet, and another address, from never having paired', async () => {
    for (const reason of ['not_confirmed', 'host_mismatch', 'failed'] as const) {
      installBridge({ signConnect: vi.fn(async () => ({ proof: null, reason })) })
      const rpc = new FakeRpc()
      const undo = bindDeviceLink(asClient(rpc))
      expect(await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })).toBeNull()
      rpc.emit('_hello', hello({ mode: 'required', epoch: 0, enroll: true }))
      expect(useDeviceAccess.getState().hold).toBe(reason)
      undo()
    }
    // A bridge that throws is a key that could not be used.
    installBridge({ signConnect: vi.fn(async () => Promise.reject(new Error('ipc'))) })
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })
    rpc.emit('_hello', hello({ mode: 'required', epoch: 0, enroll: true }))
    expect(useDeviceAccess.getState().hold).toBe('failed')
  })

  it('makes HTTP requests wait for the session a signed handshake brings', async () => {
    // The approvals backfill starts as the socket opens, before the session
    // has been asked for: sent then, it would be refused DEVICE_REQUIRED.
    installBridge({ signConnect: vi.fn(async () => signed) })
    const rpc = new FakeRpc()
    let release: (value: unknown) => void = () => {}
    rpc.call.mockImplementationOnce(() => new Promise((resolve) => (release = resolve)))
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })

    let sessionAtRequest: string | null = null
    const request = deviceSessionReady().then(() => {
      sessionAtRequest = readDeviceSession()
    })
    rpc.emit('_hello', hello({ mode: 'required', epoch: 1, enroll: false }))
    await flush()
    expect(sessionAtRequest).toBeNull()
    release({ session: 'ds-1' })
    await request
    expect(sessionAtRequest).toBe('ds-1')

    // Nothing on its way: no waiting.
    await deviceSessionReady()
    // A signature the gateway refused brings no session: the wait ends.
    await rpc.provider!({ nonce: 'n-2', gatewayId: 'gw-1', url: URL_1 })
    const held = deviceSessionReady(60_000)
    rpc.emit('_hello', hello({ mode: 'required', epoch: 1, enroll: true }))
    await held
    expect(readDeviceSession()).toBe('')
  })

  it('stops waiting for a session that never comes', async () => {
    vi.useFakeTimers()
    installBridge({ signConnect: vi.fn(async () => signed) })
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })
    let done = false
    void deviceSessionReady(5000).then(() => (done = true))
    await vi.advanceTimersByTimeAsync(4999)
    expect(done).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(done).toBe(true)
  })

  it('warns when the gateway shows an older epoch than this Mac has seen', async () => {
    installBridge({
      signConnect: vi.fn(async () => signed),
      noteEpoch: vi.fn(async () => 7),
    })
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })
    rpc.emit('_hello', hello({ mode: 'required', epoch: 5, enroll: false }))
    await flush()
    expect(useDeviceAccess.getState().rolledBackFrom).toBe(7)
  })

  it('keeps no session when the gateway refuses one, or answers for an earlier connection', async () => {
    installBridge({ signConnect: vi.fn(async () => signed) })
    const rpc = new FakeRpc()
    bindDeviceLink(asClient(rpc))
    await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })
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
    expect(await rpc.provider!({ nonce: 'n-1', gatewayId: 'gw-1', url: URL_1 })).toBeNull()
  })
})

describe('pairThisDevice', () => {
  it("spends the code with this Mac's public key, remembers the gateway, reconnects", async () => {
    const bridge = installBridge({})
    const rpc = new FakeRpc()
    rpc.call.mockResolvedValue({ deviceId: 'dev-1', gatewayId: 'gw-1', epoch: 4 })
    useDeviceAccess.setState({ gatewayId: 'gw-1' })
    await pairThisDevice(asClient(rpc), 'ABCD2345', '  Studio Mac ')
    expect(rpc.call).toHaveBeenCalledWith('devices.enroll.complete', {
      code: 'ABCD2345',
      pubkey: 'PUB',
      keyFormat: 'p256-raw',
      label: 'Studio Mac',
    })
    expect(bridge.remember).toHaveBeenCalledWith('gw-1', 4, URL_1, 'PUB')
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

  it('remembers nothing when another gateway answers than the one that sent the challenge', async () => {
    const bridge = installBridge({})
    const rpc = new FakeRpc()
    useDeviceAccess.setState({ gatewayId: 'gw-1' })
    rpc.call.mockResolvedValue({ deviceId: 'dev-1', gatewayId: 'gw-other', epoch: 0 })
    await expect(pairThisDevice(asClient(rpc), 'ABCD2345', '')).rejects.toThrow('GATEWAY_MISMATCH')
    // No challenge named a gateway at all: the same.
    useDeviceAccess.setState({ gatewayId: null })
    await expect(pairThisDevice(asClient(rpc), 'ABCD2345', '')).rejects.toThrow('GATEWAY_MISMATCH')
    expect(bridge.remember).not.toHaveBeenCalled()
    expect(rpc.reconnect).not.toHaveBeenCalled()
  })

  it('makes a new key when the gateway revoked this one, and spends the same code', async () => {
    const bridge = installBridge({})
    const rpc = new FakeRpc()
    useDeviceAccess.setState({ gatewayId: 'gw-1' })
    rpc.call
      .mockRejectedValueOnce(Object.assign(new Error('revoked'), { code: 'devices.key_revoked' }))
      .mockResolvedValueOnce({ deviceId: 'dev-2', gatewayId: 'gw-1', epoch: 3 })
    await pairThisDevice(asClient(rpc), 'ABCD2345', '')
    expect(bridge.renew).toHaveBeenCalledTimes(1)
    expect(rpc.call.mock.calls.map(([, params]) => params)).toEqual([
      { code: 'ABCD2345', pubkey: 'PUB', keyFormat: 'p256-raw' },
      { code: 'ABCD2345', pubkey: 'PUB2', keyFormat: 'p256-raw' },
    ])
    expect(bridge.remember).toHaveBeenCalledWith('gw-1', 3, URL_1, 'PUB2')
    expect(rpc.reconnect).toHaveBeenCalledWith({ force: true })
  })

  it.each([
    ['an expired code', Object.assign(new Error('expired'), { code: 'devices.code_invalid' })],
    ['a network failure', new Error('socket closed')],
    ['a refusal', Object.assign(new Error('locked'), { code: 'devices.vault_locked' })],
    // Revoked again: the new key is not tried a third time.
    ['the same answer', Object.assign(new Error('revoked'), { code: 'devices.key_revoked' })],
  ])('remembers no key when the second try ends in %s', async (_name, failure) => {
    const bridge = installBridge({})
    const rpc = new FakeRpc()
    useDeviceAccess.setState({ gatewayId: 'gw-1' })
    rpc.call
      .mockRejectedValueOnce(Object.assign(new Error('revoked'), { code: 'devices.key_revoked' }))
      .mockRejectedValueOnce(failure)
    await expect(pairThisDevice(asClient(rpc), 'ABCD2345', '')).rejects.toBe(failure)
    expect(rpc.call).toHaveBeenCalledTimes(2)
    expect(bridge.renew).toHaveBeenCalledTimes(1)
    expect(bridge.remember).not.toHaveBeenCalled()
    expect(rpc.reconnect).not.toHaveBeenCalled()
  })
})

/**
 * The same flow against the main process's own key store, behind the bridge
 * as the preload puts it: what is on disk is what a relaunch would be.
 */
describe('pairThisDevice with the real key store', () => {
  const OTHER = 'wss://other.example/ws'
  const revoked = () => Object.assign(new Error('revoked'), { code: 'devices.key_revoked' })

  function realStore() {
    const file = path.join(mkdtempSync(path.join(os.tmpdir(), 'agentos-link-')), 'device-key.bin')
    const storage = {
      isEncryptionAvailable: () => true,
      encryptString: (text: string) => Buffer.from(text),
      decryptString: (blob: Buffer) => blob.toString(),
    }
    const open = () => new DeviceKeyStore(file, storage)
    const store = open()
    installBridge({
      info: async () => store.info(),
      renew: async () => store.renew(),
      remember: async (gatewayId, epoch, url, publicKey) =>
        store.remember(gatewayId, epoch, url, publicKey),
    })
    return { file, store, open }
  }

  it.each([
    ['an expired code', Object.assign(new Error('expired'), { code: 'devices.code_invalid' })],
    ['a network failure', new Error('socket closed')],
    ['a refusal', Object.assign(new Error('locked'), { code: 'devices.vault_locked' })],
  ])('leaves the key file as it was when the second try ends in %s', async (_name, failure) => {
    const { file, store, open } = realStore()
    const old = store.info()!
    store.remember('gw-other', 2, OTHER)
    const before = readFileSync(file)
    const rpc = new FakeRpc()
    useDeviceAccess.setState({ gatewayId: 'gw-1' })
    rpc.call.mockRejectedValueOnce(revoked()).mockRejectedValueOnce(failure)

    await expect(pairThisDevice(asClient(rpc), 'ABCD2345', '')).rejects.toBe(failure)

    // The gateway was shown a second key, and this Mac is still the first.
    const shown = rpc.call.mock.calls.map(([, params]) => (params as { pubkey: string }).pubkey)
    expect(shown[0]).toBe(old.publicKey)
    expect(shown[1]).not.toBe(old.publicKey)
    expect(readFileSync(file).equals(before)).toBe(true)
    expect(open().info()).toEqual(old)
    expect(open().standing('gw-other', OTHER)).toBe('paired')
  })

  it('leaves the key file as it was when another gateway answers the second try', async () => {
    const { file, store } = realStore()
    store.remember('gw-other', 2, OTHER)
    const before = readFileSync(file)
    const rpc = new FakeRpc()
    useDeviceAccess.setState({ gatewayId: 'gw-1' })
    rpc.call
      .mockRejectedValueOnce(revoked())
      .mockResolvedValueOnce({ deviceId: 'x', gatewayId: 'gw-evil', epoch: 9 })
    await expect(pairThisDevice(asClient(rpc), 'ABCD2345', '')).rejects.toThrow('GATEWAY_MISMATCH')
    expect(readFileSync(file).equals(before)).toBe(true)
  })

  it('ends with one key on disk, the one the gateway paired', async () => {
    const { file, store, open } = realStore()
    const old = store.info()!
    store.remember('gw-other', 2, OTHER)
    const rpc = new FakeRpc()
    useDeviceAccess.setState({ gatewayId: 'gw-1' })
    rpc.call
      .mockRejectedValueOnce(revoked())
      .mockResolvedValueOnce({ deviceId: 'x', gatewayId: 'gw-1', epoch: 3 })

    await pairThisDevice(asClient(rpc), 'ABCD2345', '')

    const paired = (rpc.call.mock.calls[1]![1] as { pubkey: string }).pubkey
    const relaunched = open()
    expect(relaunched.info()!.publicKey).toBe(paired)
    expect(paired).not.toBe(old.publicKey)
    expect(relaunched.standing('gw-1', URL_1)).toBe('paired')
    // The old key's pairings went with it.
    expect(relaunched.standing('gw-other', OTHER)).toBe('not_paired')
    const text = readFileSync(file).toString()
    expect(text.match(/BEGIN PRIVATE KEY/g)).toHaveLength(1)
    expect(Object.keys(JSON.parse(text).gateways)).toEqual(['gw-1'])
  })
})
