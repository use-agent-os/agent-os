import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readStoredToken, storeToken } from './credentials'
import { bindDeviceGate, NO_DEVICE_GATE, noteSignedIn, useDeviceGate } from './device-gate'
import {
  DeviceAuthError,
  pairPasskey,
  passkeysSupported,
  prepareChallenge,
  signInWithPasskey,
  signOutDevice,
  type PasskeyChallenge,
} from './device-webauthn'

const bytes = (...values: number[]) => new Uint8Array(values).buffer
const PREPARED: PasskeyChallenge = { challenge: 'AQID', rpId: 'box.example', expiresAt: 9e15 }

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
const create = vi.fn<(options?: CredentialCreationOptions) => Promise<Credential | null>>()
const get = vi.fn<(options?: CredentialRequestOptions) => Promise<Credential | null>>()

function answer(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function sent(n = 0): { url: string; init: RequestInit; body: Record<string, unknown> } {
  const [url, init] = fetchMock.mock.calls[n]!
  return {
    url: String(url),
    init: init!,
    body: JSON.parse(String(init!.body)) as Record<string, unknown>,
  }
}

beforeEach(() => {
  fetchMock = vi.fn<typeof fetch>()
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('isSecureContext', true)
  vi.stubGlobal('PublicKeyCredential', function PublicKeyCredential() {})
  Object.defineProperty(navigator, 'credentials', { configurable: true, value: { create, get } })
  create.mockReset()
  get.mockReset()
  storeToken('tok-1')
})

afterEach(() => {
  vi.unstubAllGlobals()
  storeToken(null)
  useDeviceGate.setState({ ...NO_DEVICE_GATE })
})

describe('passkeysSupported', () => {
  it('needs a secure page and the WebAuthn API', () => {
    expect(passkeysSupported()).toBe(true)
    vi.stubGlobal('isSecureContext', false)
    expect(passkeysSupported()).toBe(false)
  })
})

describe('prepareChallenge', () => {
  it('asks the gateway with the tab token and takes the cookie the answer may set', async () => {
    fetchMock.mockResolvedValueOnce(
      answer({ challenge: 'AQID', rpId: 'box.example', expiresAt: 5 }),
    )
    await expect(prepareChallenge()).resolves.toEqual({
      challenge: 'AQID',
      rpId: 'box.example',
      expiresAt: 5,
    })
    const { url, init } = sent()
    expect(url).toMatch(/\/api\/v1\/devices\/session\/begin$/)
    expect(init.method).toBe('POST')
    expect(init.credentials).toBe('include')
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer tok-1')
  })

  it('says why a gateway cannot pair a browser', async () => {
    fetchMock.mockResolvedValueOnce(answer({ code: 'devices.web_unavailable', error: 'x' }, 409))
    await expect(prepareChallenge()).rejects.toMatchObject({ code: 'unavailable' })
    fetchMock.mockResolvedValueOnce(answer({ code: 'devices.origin' }, 403))
    await expect(prepareChallenge()).rejects.toMatchObject({ code: 'origin' })
    fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    await expect(prepareChallenge()).rejects.toMatchObject({ code: 'network' })
    fetchMock.mockResolvedValueOnce(answer({ nope: true }))
    await expect(prepareChallenge()).rejects.toMatchObject({ code: 'failed' })
  })
})

describe('pairPasskey', () => {
  const created = {
    rawId: bytes(9, 8, 7),
    response: { clientDataJSON: bytes(1, 2), getPublicKey: () => bytes(48, 89, 48) },
  } as unknown as Credential

  it('makes a verified, discoverable ES256 or RS256 passkey for the gateway and sends its public half', async () => {
    create.mockResolvedValueOnce(created)
    fetchMock.mockResolvedValueOnce(answer({ deviceId: 'dev-1', label: 'Phone' }))
    await expect(pairPasskey(PREPARED, 'ABCDEFGH', ' Phone ')).resolves.toEqual({
      deviceId: 'dev-1',
      label: 'Phone',
    })
    const options = create.mock.calls[0]![0]!.publicKey!
    expect(new Uint8Array(options.challenge as ArrayBuffer)).toEqual(new Uint8Array([1, 2, 3]))
    expect(options.rp).toEqual({ id: 'box.example', name: 'AgentOS' })
    expect(options.pubKeyCredParams).toEqual([
      { type: 'public-key', alg: -7 },
      { type: 'public-key', alg: -257 },
    ])
    expect(options.authenticatorSelection).toEqual({
      residentKey: 'required',
      userVerification: 'required',
    })
    expect(options.attestation).toBe('none')
    const { url, body } = sent()
    expect(url).toMatch(/\/devices\/enroll\/complete$/)
    expect(body).toEqual({
      code: 'ABCDEFGH',
      label: 'Phone',
      pubkey: 'MFkw',
      credentialId: 'CQgH',
      challenge: 'AQID',
      clientDataJSON: 'AQI',
    })
  })

  it('sends nothing when the prompt is dismissed, and the next tap can try again', async () => {
    create.mockRejectedValueOnce(Object.assign(new Error('no'), { name: 'NotAllowedError' }))
    await expect(pairPasskey(PREPARED, 'ABCDEFGH', 'x')).rejects.toMatchObject({
      code: 'cancelled',
    })
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('refuses a passkey whose public key the browser cannot hand over', async () => {
    create.mockResolvedValueOnce({
      rawId: bytes(1),
      response: { clientDataJSON: bytes(1) },
    } as unknown as Credential)
    await expect(pairPasskey(PREPARED, 'ABCDEFGH', 'x')).rejects.toMatchObject({
      code: 'key_format',
    })
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('reports a wrong code as the gateway said it', async () => {
    create.mockResolvedValueOnce(created)
    fetchMock.mockResolvedValueOnce(answer({ code: 'devices.code_invalid', error: 'wrong' }, 403))
    const err = await pairPasskey(PREPARED, 'AAAAAAAA', 'x').catch((e: unknown) => e)
    expect(err).toBeInstanceOf(DeviceAuthError)
    expect(err).toMatchObject({ code: 'code_invalid', message: 'wrong' })
  })
})

describe('signInWithPasskey', () => {
  const asserted = {
    rawId: bytes(9, 8, 7),
    response: {
      authenticatorData: bytes(1),
      clientDataJSON: bytes(2),
      signature: bytes(3),
    },
  } as unknown as Credential

  it('replaces the tab bootstrap token for the next socket and API call', async () => {
    const token = 'pk1_' + 'a'.repeat(16) + '_' + 'c'.repeat(64)
    get.mockResolvedValueOnce(asserted)
    fetchMock.mockResolvedValueOnce(answer({ deviceId: 'dev-1', device_token: token }))
    await expect(signInWithPasskey(PREPARED)).resolves.toEqual({
      deviceId: 'dev-1',
      deviceToken: token,
    })
    expect(readStoredToken()).toBe(token)
  })

  it('asks any passkey of this gateway, verified, and trades the answer for the session', async () => {
    get.mockResolvedValueOnce(asserted)
    fetchMock.mockResolvedValueOnce(answer({ deviceId: 'dev-1' }))
    await expect(signInWithPasskey(PREPARED)).resolves.toEqual({ deviceId: 'dev-1' })
    const options = get.mock.calls[0]![0]!.publicKey!
    expect(options.rpId).toBe('box.example')
    expect(options.userVerification).toBe('required')
    expect(options.allowCredentials).toBeUndefined()
    const { url, init, body } = sent()
    expect(url).toMatch(/\/devices\/session\/complete$/)
    expect(init.credentials).toBe('include')
    expect(body).toEqual({
      credentialId: 'CQgH',
      challenge: 'AQID',
      authenticatorData: 'AQ',
      clientDataJSON: 'Ag',
      signature: 'Aw',
    })
  })

  it('maps a refusal, a dismissed prompt and a lockout', async () => {
    get.mockRejectedValueOnce(Object.assign(new Error('no'), { name: 'NotAllowedError' }))
    await expect(signInWithPasskey(PREPARED)).rejects.toMatchObject({ code: 'cancelled' })
    get.mockResolvedValueOnce(asserted)
    fetchMock.mockResolvedValueOnce(answer({ code: 'devices.assertion_invalid' }, 401))
    await expect(signInWithPasskey(PREPARED)).rejects.toMatchObject({ code: 'not_paired' })
    get.mockResolvedValueOnce(asserted)
    fetchMock.mockResolvedValueOnce(answer({ code: 'AUTH_RATE_LIMITED' }, 429))
    await expect(signInWithPasskey(PREPARED)).rejects.toMatchObject({ code: 'rate_limited' })
  })
})

describe('signOutDevice', () => {
  it('ends the session and never throws', async () => {
    fetchMock.mockResolvedValueOnce(answer({ ended: true }))
    await signOutDevice()
    expect(sent().url).toMatch(/\/devices\/session\/end$/)
    fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    await expect(signOutDevice()).resolves.toBeUndefined()
  })
})

describe('bindDeviceGate', () => {
  function fakeRpc() {
    const handlers = new Set<(hello: unknown) => void>()
    return {
      on: (_event: string, handler: (hello: unknown) => void) => {
        handlers.add(handler)
        return () => handlers.delete(handler)
      },
      hello: (devices?: unknown) => {
        for (const handler of handlers) handler(devices ? { auth: { devices } } : {})
      },
    }
  }

  it('follows what each hello says about paired devices', () => {
    const rpc = fakeRpc()
    const off = bindDeviceGate(rpc as never)
    rpc.hello()
    expect(useDeviceGate.getState()).toEqual(NO_DEVICE_GATE)
    rpc.hello({ mode: 'required', enroll: true })
    expect(useDeviceGate.getState()).toEqual({
      required: true,
      enroll: true,
      sessionNotSent: false,
      via: null,
    })
    rpc.hello({ mode: 'required', enroll: false, via: 'device_session', deviceId: 'abcd' })
    expect(useDeviceGate.getState()).toEqual({
      required: true,
      enroll: false,
      sessionNotSent: false,
      via: 'device_session',
    })
    // Anything else the gateway might say is not a way of signing.
    rpc.hello({ mode: 'required', enroll: false, via: 'proof' })
    expect(useDeviceGate.getState().via).toBeNull()
    off()
    expect(useDeviceGate.getState()).toEqual(NO_DEVICE_GATE)
  })

  it('notices a sign-in whose session never reached the gateway with the connection', () => {
    let now = 1_000_000
    const rpc = fakeRpc()
    const off = bindDeviceGate(rpc as never, () => now)
    noteSignedIn(now)
    now += 2_000
    rpc.hello({ mode: 'required', enroll: true })
    expect(useDeviceGate.getState().sessionNotSent).toBe(true)
    // Much later the same hello is just a browser that is not signed in.
    now += 60_000
    rpc.hello({ mode: 'required', enroll: true })
    expect(useDeviceGate.getState().sessionNotSent).toBe(false)
    // A sign-in that worked clears the note.
    noteSignedIn(now)
    rpc.hello({ mode: 'required', enroll: false })
    rpc.hello({ mode: 'required', enroll: true })
    expect(useDeviceGate.getState().sessionNotSent).toBe(false)
    off()
  })
})
