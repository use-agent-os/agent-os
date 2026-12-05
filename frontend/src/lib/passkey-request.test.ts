import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { describeParams, SignCancelled, signWithPasskey } from './passkey-request'
import { useSignPrompt } from './sign-prompt'

const get = vi.fn<(options?: CredentialRequestOptions) => Promise<Credential | null>>()
const bytes = (...values: number[]) => new Uint8Array(values).buffer

interface Envelope {
  params: string
  statement: string
  signature: string
  authenticatorData: string
  clientDataJSON: string
}

const CHALLENGE = {
  nonce: 'nonce-1',
  expiresAt: 9e15,
  gatewayId: 'gw-1',
  deviceId: 'dev-1',
  method: 'config.patch',
  credentialId: 'AQID',
  rpId: 'box.example',
}

function assertion(): Credential {
  return {
    response: {
      signature: bytes(9, 9),
      authenticatorData: bytes(1, 2, 3),
      clientDataJSON: bytes(4, 5),
    },
  } as unknown as Credential
}

function gateway(answers: unknown[] = [CHALLENGE]) {
  const calls: [string, Record<string, unknown> | undefined][] = []
  let n = 0
  const call = async <T>(method: string, params?: Record<string, unknown>): Promise<T> => {
    calls.push([method, params])
    const next = answers[Math.min(n, answers.length - 1)]
    n += 1
    if (next instanceof Error) throw next
    return next as T
  }
  return { call, calls }
}

async function hex(data: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(data))
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('')
}

/** Wait until the sheet reaches `phase`. */
async function phase(want: 'preparing' | 'ready' | 'asking') {
  await vi.waitFor(() => expect(useSignPrompt.getState().prompt?.phase).toBe(want))
  return useSignPrompt.getState().prompt!
}

beforeEach(() => {
  vi.stubGlobal('isSecureContext', true)
  Object.defineProperty(navigator, 'credentials', { configurable: true, value: { get } })
  get.mockReset()
  useSignPrompt.setState({ prompt: null })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
  useSignPrompt.getState().prompt?.cancel()
})

describe('describeParams', () => {
  it('lists every value under the path it sits at', () => {
    expect(
      describeParams({
        patch: { 'trading.enabled': true, limits: { perDay: 5 } },
        tags: ['a', 'b'],
        note: '<b>bold</b>',
        none: null,
        empty: {},
        list: [],
      }),
    ).toEqual([
      { path: 'patch.trading.enabled', value: 'true' },
      { path: 'patch.limits.perDay', value: '5' },
      { path: 'tags[0]', value: 'a' },
      { path: 'tags[1]', value: 'b' },
      { path: 'note', value: '<b>bold</b>' },
      { path: 'none', value: 'null' },
      { path: 'empty', value: '{}' },
      { path: 'list', value: '[]' },
    ])
    expect(describeParams({})).toEqual([])
  })
})

describe('signWithPasskey', () => {
  it('shows what is signed, asks the passkey on the tap, and returns the envelope', async () => {
    const { call, calls } = gateway()
    get.mockResolvedValueOnce(assertion())
    const params = { patch: { 'prompt_cache.mode': 'auto' } }
    const signing = signWithPasskey('config.patch', params, call)

    const prompt = await phase('ready')
    expect(prompt.method).toBe('config.patch')
    expect(prompt.rows).toEqual([{ path: 'patch.prompt_cache.mode', value: 'auto' }])
    expect(prompt.secrets).toEqual([])
    // The nonce was fetched when the sheet opened; the passkey waits for the tap.
    expect(calls).toEqual([['devices.challenge', { method: 'config.patch' }]])
    expect(get).not.toHaveBeenCalled()

    prompt.confirm()
    // In the tap's own turn: nothing was awaited before the passkey was asked.
    expect(get).toHaveBeenCalledTimes(1)

    const { signed } = (await signing) as { signed: Envelope }
    expect(useSignPrompt.getState().prompt).toBeNull()
    expect(signed.params).toBe(JSON.stringify(params))
    const statement = JSON.parse(signed.statement) as Record<string, unknown>
    expect(statement).toEqual({
      gatewayId: 'gw-1',
      deviceId: 'dev-1',
      method: 'config.patch',
      paramsHash: await hex(signed.params),
      nonce: 'nonce-1',
      expiresAt: 9e15,
    })
    expect(signed.signature).toBe('CQk')
    expect(signed.authenticatorData).toBe('AQID')
    expect(signed.clientDataJSON).toBe('BAU')
    expect(signed).not.toHaveProperty('secrets')

    const options = get.mock.calls[0]![0]!.publicKey!
    const challenge = Array.from(new Uint8Array(options.challenge as ArrayBuffer), (b) =>
      b.toString(16).padStart(2, '0'),
    ).join('')
    expect(challenge).toBe(await hex(`agentos/device-request/v1\0${signed.statement}`))
    expect(options.rpId).toBe('box.example')
    expect(options.userVerification).toBe('required')
    expect(options.allowCredentials).toHaveLength(1)
    expect(Array.from(options.allowCredentials![0]!.id as Uint8Array)).toEqual([1, 2, 3])
  })

  it('sends a password beside the signature, never inside it', async () => {
    const { call } = gateway([{ ...CHALLENGE, method: 'wallet.unlock' }])
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey(
      'wallet.unlock',
      { password: 'hunter2', address: '0xabc' },
      call,
    )
    const prompt = await phase('ready')
    expect(prompt.rows).toEqual([{ path: 'address', value: '0xabc' }])
    expect(prompt.secrets).toEqual(['password'])
    prompt.confirm()
    const { signed } = (await signing) as { signed: Record<string, unknown> }
    expect(signed.params).toBe('{"address":"0xabc"}')
    expect(signed.secrets).toEqual({ password: 'hunter2' })
    expect(String(signed.statement)).not.toContain('hunter2')
  })

  it('signs nothing and sends nothing when the sheet is cancelled', async () => {
    const { call, calls } = gateway()
    const signing = signWithPasskey('config.patch', { patch: {} }, call)
    const prompt = await phase('ready')
    prompt.cancel()
    await expect(signing).rejects.toBeInstanceOf(SignCancelled)
    expect(get).not.toHaveBeenCalled()
    expect(useSignPrompt.getState().prompt).toBeNull()
    expect(calls.map(([method]) => method)).toEqual(['devices.challenge'])
  })

  it('lets a dismissed prompt be tapped again, with a fresh nonce', async () => {
    const { call, calls } = gateway([CHALLENGE, { ...CHALLENGE, nonce: 'nonce-2' }])
    get.mockRejectedValueOnce(Object.assign(new Error('no'), { name: 'NotAllowedError' }))
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey('config.patch', { patch: {} }, call)
    ;(await phase('ready')).confirm()

    await vi.waitFor(() => expect(useSignPrompt.getState().prompt?.problem).toBe('dismissed'))
    const again = await phase('ready')
    expect(calls).toHaveLength(2)
    again.confirm()
    const { signed } = (await signing) as { signed: Envelope }
    expect(JSON.parse(signed.statement).nonce).toBe('nonce-2')
    expect(get).toHaveBeenCalledTimes(2)
  })

  it('does not ask the passkey with a nonce that ran out', async () => {
    const { call, calls } = gateway([{ ...CHALLENGE, expiresAt: Date.now() - 1 }, CHALLENGE])
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey('config.patch', { patch: {} }, call)
    ;(await phase('ready')).confirm()
    expect(get).not.toHaveBeenCalled()
    await vi.waitFor(() => expect(calls).toHaveLength(2))
    ;(await phase('ready')).confirm()
    await expect(signing).resolves.toHaveProperty('signed')
  })

  it('takes one request at a time', async () => {
    const { call } = gateway()
    const first = signWithPasskey('config.patch', { patch: {} }, call)
    await phase('ready')
    await expect(signWithPasskey('env.set', { name: 'A' }, call)).rejects.toThrow(/Another change/)
    useSignPrompt.getState().prompt!.cancel()
    await expect(first).rejects.toBeInstanceOf(SignCancelled)
  })

  it('says so when the connection has no passkey or the gateway gives no nonce', async () => {
    const raw = gateway([{ ...CHALLENGE, credentialId: undefined, rpId: undefined }])
    await expect(signWithPasskey('config.patch', {}, raw.call)).rejects.toThrow(/no passkey/)
    expect(useSignPrompt.getState().prompt).toBeNull()

    const down = gateway([new Error('device.revoked')])
    await expect(signWithPasskey('config.patch', {}, down.call)).rejects.toThrow('device.revoked')
    expect(get).not.toHaveBeenCalled()
  })

  it('refuses outright where a passkey cannot be used', async () => {
    vi.stubGlobal('isSecureContext', false)
    const { call, calls } = gateway()
    await expect(signWithPasskey('config.patch', {}, call)).rejects.toThrow(/cannot use a passkey/)
    expect(calls).toEqual([])
  })
})
