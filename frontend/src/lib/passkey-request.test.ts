import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { describeParams, requestRows, SignCancelled, signWithPasskey } from './passkey-request'
import { secretsHash } from './secrets-commitment'
import { useSignPrompt } from './sign-prompt'

const get = vi.fn<(options?: CredentialRequestOptions) => Promise<Credential | null>>()
const bytes = (...values: number[]) => new Uint8Array(values).buffer

interface Envelope {
  params: string
  statement: string
  signature: string
  authenticatorData: string
  clientDataJSON: string
  secretsSalt: string
}

const salt = (text: string) =>
  Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0))

const CHALLENGE = {
  nonce: 'nonce-1',
  expiresAt: 9e15,
  gatewayId: 'gw-1',
  deviceId: 'dev-1',
  method: 'config.patch',
  credentialId: 'AQID',
  rpId: 'box.example',
  statementVersion: 2,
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
      { path: 'patch["trading.enabled"]', value: 'true' },
      { path: 'patch.limits.perDay', value: '5' },
      { path: 'tags[0]', value: '"a"' },
      { path: 'tags[1]', value: '"b"' },
      { path: 'note', value: '"<b>bold</b>"' },
      { path: 'none', value: 'null' },
      { path: 'empty', value: '{}' },
      { path: 'list', value: '[]' },
    ])
    expect(describeParams({})).toEqual([])
  })

  it('never shows two different params the same way', () => {
    const same = (a: unknown, b: unknown) =>
      JSON.stringify(describeParams(a)) === JSON.stringify(describeParams(b))
    // A dotted key is not a path to the same place.
    expect(
      same(
        { patch: { 'auth.devices.mode': 'off' } },
        { patch: { auth: { devices: { mode: 'off' } } } },
      ),
    ).toBe(false)
    // A string is not the number or the null it spells.
    expect(same({ amount: '5' }, { amount: 5 })).toBe(false)
    expect(same({ v: 'null' }, { v: null })).toBe(false)
    // A string cannot pass for more rows, nor reorder the line it is on.
    expect(describeParams({ note: 'gift\n\nrecipient\n0xeeee', name: 'a\u202eb' })).toEqual([
      { path: 'note', value: '"gift\\n\\nrecipient\\n0xeeee"' },
      { path: 'name', value: '"a\\u202eb"' },
    ])
  })
})

describe('a secret among the values', () => {
  const KEY = 'sk-live-0123456789abcdef'
  const HIDDEN = '(a secret, 24 characters, not shown here; this signature covers it)'
  const WHOLE = '(a secret, not shown here; this signature covers it)'
  const clean = (rows: unknown) => {
    expect(JSON.stringify(rows)).not.toContain('sk-live')
    return rows
  }

  it('is not printed for a channel entry: every secret field a channel has', () => {
    // The fields channel_specs.py marks secret, each under its own name.
    const secret = [
      'token',
      'app_token',
      'signing_secret',
      'manifest_token',
      'webhook_secret_token',
      'app_password',
      'smtp_password',
      'imap_password',
    ]
    const entry: Record<string, unknown> = { type: 'slack', name: 'ops', transport_name: 'socket' }
    for (const field of secret) entry[field] = KEY
    expect(
      clean(requestRows('onboarding.channel.upsert', { entry, expectedRevision: 'r1' })),
    ).toEqual([
      { path: 'entry.type', value: '"slack"' },
      { path: 'entry.name', value: '"ops"' },
      { path: 'entry.transport_name', value: '"socket"' },
      ...secret.map((field) => ({ path: `entry.${field}`, value: HIDDEN })),
      { path: 'expectedRevision', value: '"r1"' },
    ])
    // A field left blank keeps the stored secret, and is shown as blank.
    expect(requestRows('onboarding.channel.upsert', { entry: { name: 'tg', token: '' } })).toEqual([
      { path: 'entry.name', value: '"tg"' },
      { path: 'entry.token', value: '""' },
    ])
  })

  it('is not printed for the configure forms, whose params are in camel case', () => {
    expect(
      clean(
        requestRows('onboarding.provider.configure', {
          provider: 'anthropic',
          apiKey: KEY,
          apiKeyEnv: 'ANTHROPIC_API_KEY',
          baseUrl: 'https://api.anthropic.com',
        }),
      ),
    ).toEqual([
      { path: 'provider', value: '"anthropic"' },
      { path: 'apiKey', value: HIDDEN },
      // The name of a variable is not its value.
      { path: 'apiKeyEnv', value: '"ANTHROPIC_API_KEY"' },
      { path: 'baseUrl', value: '"https://api.anthropic.com"' },
    ])
    expect(
      clean(
        requestRows('onboarding.router.configure', {
          mode: 'custom',
          judgeApiKey: KEY,
          jevApiKey: KEY,
          jevApiKeyEnv: 'JEV_KEY',
          maxTokens: 4096,
        }),
      ),
    ).toEqual([
      { path: 'mode', value: '"custom"' },
      { path: 'judgeApiKey', value: HIDDEN },
      { path: 'jevApiKey', value: HIDDEN },
      { path: 'jevApiKeyEnv', value: '"JEV_KEY"' },
      { path: 'maxTokens', value: '4096' },
    ])
    for (const key of ['APIKey', 'botToken', 'clientSecret', 'Bot-Token', 'API_KEY'])
      expect(requestRows('onboarding.provider.configure', { [key]: KEY }), key).toEqual([
        { path: key, value: HIDDEN },
      ])
  })

  it('is not printed in the rows under a config write, in any of its shapes', () => {
    expect(clean(requestRows('config.set', { path: 'llm.api_key', value: KEY }))).toEqual([
      { path: 'path', value: '"llm.api_key"' },
      { path: 'value', value: HIDDEN },
    ])
    expect(
      clean(requestRows('config.set', { path: 'channels.channels', value: [{ token: KEY }] })),
    ).toEqual([
      { path: 'path', value: '"channels.channels"' },
      { path: 'value[0].token', value: HIDDEN },
    ])
    expect(
      clean(
        requestRows('config.patch', {
          patch: { llm: { api_key: KEY, model: 'm' } },
          patches: { 'auth.token': KEY, 'trading.rpc_urls.1': 'https://h.example/v2/sk-live-K' },
        }),
      ),
    ).toEqual([
      { path: 'patch.llm.api_key', value: HIDDEN },
      { path: 'patch.llm.model', value: '"m"' },
      { path: 'patches["auth.token"]', value: HIDDEN },
      {
        path: 'patches["trading.rpc_urls.1"]',
        value:
          'https://h.example (and 13 more characters, not shown here: an address like this can carry a key; this signature covers it)',
      },
    ])
    // Whatever sits under a secret key is hidden whole; nothing there is shown.
    for (const value of [[KEY], { v: KEY }, 7, true])
      expect(clean(requestRows('onboarding.channel.upsert', { entry: { token: value } }))).toEqual([
        { path: 'entry.token', value: WHOLE },
      ])
    expect(
      requestRows('onboarding.channel.upsert', { entry: { token: [], password: null } }),
    ).toEqual([
      { path: 'entry.token', value: '[]' },
      { path: 'entry.password', value: 'null' },
    ])
  })

  it('is looked for only in requests that carry settings: a trade names its token whole', () => {
    const USDC = '0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913'
    const WETH = '0x4200000000000000000000000000000000000006'
    const whole = (method: string, params: Record<string, unknown>) => {
      const rows = requestRows(method, params)
      // As it was before any value was hidden: every value, as the JSON it is.
      expect(rows, method).toEqual(describeParams(params))
      expect(JSON.stringify(rows), method).not.toContain('not shown here')
      return rows
    }
    expect(
      whole('trading.send', { chainId: 8453, token: USDC, to: WETH, amount: '5', wallet: WETH }),
    ).toContainEqual({ path: 'token', value: `"${USDC}"` })
    expect(
      whole('trading.trigger.create', { chainId: 8453, token: WETH, quote: USDC, side: 'buy' }),
    ).toContainEqual({ path: 'token', value: `"${WETH}"` })
    expect(
      whole('trading.bridge.create', {
        fromChainId: 1,
        toChainId: 8453,
        token: USDC,
        toToken: USDC,
      }),
    ).toEqual([
      { path: 'fromChainId', value: '1' },
      { path: 'toChainId', value: '8453' },
      { path: 'token', value: `"${USDC}"` },
      { path: 'toToken', value: `"${USDC}"` },
    ])
    whole('trading.swap.create', {
      sellToken: USDC,
      buyToken: WETH,
      fromToken: USDC,
      pool: { token: WETH, quote_token: USDC },
    })
    // A request the sheet has no words for: the rows are all its owner reads.
    expect(whole('devices.revoke', { token: 'abc', password: 'x', apiKey: 'y' })).toEqual([
      { path: 'token', value: '"abc"' },
      { path: 'password', value: '"x"' },
      { path: 'apiKey', value: '"y"' },
    ])
    // Another method's `path` and `value` are not a config setting's.
    expect(whole('other.method', { path: 'llm.api_key', value: 'x' })).toEqual([
      { path: 'path', value: '"llm.api_key"' },
      { path: 'value', value: '"x"' },
    ])
  })

  it('is not on the sheet that saves a channel', async () => {
    const { call } = gateway()
    const entry = { type: 'telegram', name: 'tg', token: KEY }
    const signing = signWithPasskey('onboarding.channel.upsert', { entry }, call)
    const prompt = await phase('ready')
    expect(JSON.stringify([prompt.lines, prompt.rows])).not.toContain('sk-live')
    expect(prompt.rows).toEqual([
      { path: 'entry.type', value: '"telegram"' },
      { path: 'entry.name', value: '"tg"' },
      { path: 'entry.token', value: HIDDEN },
    ])
    prompt.cancel()
    await expect(signing).rejects.toBeInstanceOf(SignCancelled)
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
    expect(prompt.rows).toEqual([{ path: 'patch["prompt_cache.mode"]', value: '"auto"' }])
    expect(prompt.lines).toEqual([
      'Change these gateway settings:',
      '["prompt_cache.mode"] = "auto"',
    ])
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
      // No secrets: the statement says so, so none can be added on the way.
      secretsHash: await secretsHash(salt(signed.secretsSalt), {}),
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
    expect(prompt.rows).toEqual([{ path: 'address', value: '"0xabc"' }])
    expect(prompt.secrets).toEqual(['password'])
    prompt.confirm()
    const { signed } = (await signing) as { signed: Record<string, unknown> }
    expect(signed.params).toBe('{"address":"0xabc"}')
    expect(signed.secrets).toEqual({ password: 'hunter2' })
    expect(String(signed.statement)).not.toContain('hunter2')
    // Bound to the signature under a salt sent beside the statement, not in it.
    const statement = JSON.parse(String(signed.statement)) as Record<string, unknown>
    const drawn = String(signed.secretsSalt)
    expect(statement.secretsHash).toBe(await secretsHash(salt(drawn), { password: 'hunter2' }))
    expect(String(signed.statement)).not.toContain(drawn)
    expect(statement.secretsHash).not.toBe(await secretsHash(salt(drawn), { password: 'other' }))
  })

  it('treats a secret left undefined as not given', async () => {
    const { call } = gateway([{ ...CHALLENGE, method: 'wallet.setup' }])
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey(
      'wallet.setup',
      { password: 'hunter2', keystorePassword: undefined },
      call,
    )
    const prompt = await phase('ready')
    expect(prompt.secrets).toEqual(['password'])
    prompt.confirm()
    const { signed } = (await signing) as { signed: Record<string, unknown> }
    expect(signed.secrets).toEqual({ password: 'hunter2' })
    const statement = JSON.parse(String(signed.statement)) as Record<string, unknown>
    expect(statement.secretsHash).toBe(
      await secretsHash(salt(String(signed.secretsSalt)), { password: 'hunter2' }),
    )
  })

  it.each([
    [undefined, 'update the gateway'],
    [1, 'update the gateway'],
    [3, 'reload the page'],
  ])('signs nothing for a gateway of statement form %s', async (version, says) => {
    const { call, calls } = gateway([{ ...CHALLENGE, statementVersion: version }])
    const signing = signWithPasskey('config.patch', { patch: {} }, call)
    await expect(signing).rejects.toThrow(says)
    expect(get).not.toHaveBeenCalled()
    expect(useSignPrompt.getState().prompt).toBeNull()
    expect(calls.map(([method]) => method)).toEqual(['devices.challenge'])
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

describe('signing an approval', () => {
  const WALLET = '0xb671955f2d7cb117e76b5307a2829dd4f49e9866'
  const CANONICAL = JSON.stringify({
    v: 1,
    legs: [
      {
        orderId: 'ord_1',
        kind: 'send',
        chainId: 8453,
        wallet: WALLET,
        tokenIn: '0x833589fcd6edb6e08f4c7c32d4f71b54bda02913',
        amountRaw: '25000000',
        recipient: '0x1111111111111111111111111111111111112222',
        valueUsd: 25,
      },
    ],
  })

  /** A gateway that answers each method from a table. */
  function desk(table: Record<string, unknown>) {
    const calls: string[] = []
    const call = async <T>(method: string): Promise<T> => {
      calls.push(method)
      const answer = table[method]
      if (answer === undefined) throw new Error(`unexpected ${method}`)
      return answer as T
    }
    return { call, calls }
  }

  it('reads the terms from the gateway, holds them to the digest, and signs that digest', async () => {
    const digest = await hex(CANONICAL)
    const { call, calls } = desk({
      'trading.orders.get': { order: { approval: { digest, canonical: CANONICAL } } },
      'devices.challenge': { ...CHALLENGE, method: 'trading.orders.approve' },
    })
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey('trading.orders.approve', { orderId: 'ord_1' }, call)
    const prompt = await phase('ready')
    expect(calls).toEqual(['trading.orders.get', 'devices.challenge'])
    // Whole addresses, from the text the digest covers.
    expect(prompt.lines).toContain(`Wallet: ${WALLET}`)
    expect(prompt.lines).toContain('To: 0x1111111111111111111111111111111111112222')
    expect(prompt.lines).toContain('Amount: 25000000 base units (about $25)')
    prompt.confirm()
    const { signed } = (await signing) as { signed: Envelope }
    expect(JSON.parse(signed.params)).toEqual({ orderId: 'ord_1', approvalDigest: digest })
  })

  it('signs nothing when the text does not hash to its digest', async () => {
    const { call, calls } = desk({
      'trading.orders.get': {
        order: { approval: { digest: 'ab'.repeat(32), canonical: CANONICAL } },
      },
    })
    await expect(
      signWithPasskey('trading.orders.approve', { orderId: 'ord_1' }, call),
    ).rejects.toThrow(/changed on the gateway/)
    expect(calls).toEqual(['trading.orders.get'])
    expect(useSignPrompt.getState().prompt).toBeNull()
    expect(get).not.toHaveBeenCalled()
  })

  it('signs nothing when the terms are not the ones the card showed', async () => {
    const digest = await hex(CANONICAL)
    const { call } = desk({
      'trading.orders.get': { order: { approval: { digest, canonical: CANONICAL } } },
    })
    await expect(
      signWithPasskey(
        'trading.orders.approve',
        { orderId: 'ord_1', approvalDigest: 'cd'.repeat(32) },
        call,
      ),
    ).rejects.toThrow(/changed on the gateway/)
    expect(useSignPrompt.getState().prompt).toBeNull()
  })

  it('signs nothing when the gateway shows no terms, or terms of another shape', async () => {
    const none = desk({ 'trading.orders.get': { order: {} } })
    await expect(
      signWithPasskey('trading.orders.approve', { orderId: 'ord_1' }, none.call),
    ).rejects.toThrow(/could not be read/)
    // A mandate's text under an order's approval, digest and all.
    const mandate = JSON.stringify({ v: 1, kind: 'mandate', rows: [[['mandate_id', 'dca_1']]] })
    const other = desk({
      'trading.orders.get': {
        order: { approval: { digest: await hex(mandate), canonical: mandate } },
      },
    })
    await expect(
      signWithPasskey('trading.orders.approve', { orderId: 'ord_1' }, other.call),
    ).rejects.toThrow(/changed on the gateway/)
    expect(get).not.toHaveBeenCalled()
  })

  it('takes a batch leg to the digest of the whole batch', async () => {
    const digest = await hex(CANONICAL)
    const { call, calls } = desk({
      'trading.orders.get': { order: { batchId: 'bat_1', approval: { digest: 'ee'.repeat(32) } } },
      'trading.orders.batch': { approval: { digest, canonical: CANONICAL } },
      'devices.challenge': { ...CHALLENGE, method: 'trading.orders.approve' },
    })
    void signWithPasskey('trading.orders.approve', { orderId: 'ord_1' }, call).catch(() => {})
    const prompt = await phase('ready')
    expect(calls).toEqual(['trading.orders.get', 'trading.orders.batch', 'devices.challenge'])
    expect(prompt.lines?.[0]).toBe('Approve this order:')
  })
})

describe('signing an answer to an approval prompt', () => {
  const CANONICAL = JSON.stringify({
    agent: 'main',
    argsChars: 88,
    argsDigest: 'ab'.repeat(32),
    command: 'rm -rf ~/work',
    commandChars: 13,
    commandDigest: 'cd'.repeat(32),
    id: 'ap_1',
    kind: 'prompt',
    namespace: 'exec',
    session: 'agent:main:demo',
    tool: 'exec_command',
    v: 1,
  })

  function queue(pending: unknown[]) {
    const calls: [string, unknown][] = []
    const call = async <T>(method: string, params?: Record<string, unknown>): Promise<T> => {
      calls.push([method, params])
      if (method === 'approval.list') return { pending } as T
      if (method === 'devices.challenge')
        return { ...CHALLENGE, method: 'exec.approval.resolve' } as T
      throw new Error(`unexpected ${method}`)
    }
    return { call, calls }
  }

  it('reads what was asked from the queue, shows the command, and signs its digest', async () => {
    const digest = await hex(CANONICAL)
    const { call, calls } = queue([
      { id: 'ap_0', approval: { digest: 'ef'.repeat(32), canonical: '{}' } },
      { id: 'ap_1', approval: { digest, canonical: CANONICAL } },
    ])
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey('exec.approval.resolve', { id: 'ap_1', approved: true }, call)
    const prompt = await phase('ready')
    expect(calls[0]).toEqual(['approval.list', { display: true }])
    expect(prompt.lines).toContain('Command: rm -rf ~/work')
    expect(prompt.lines?.[0]).toBe('ALLOW what an agent asked to do on your AgentOS gateway.')
    prompt.confirm()
    const { signed } = (await signing) as { signed: Envelope }
    expect(JSON.parse(signed.params)).toEqual({
      id: 'ap_1',
      approved: true,
      approvalDigest: digest,
    })
  })

  it('signs nothing for a prompt that is gone, has no terms, or whose text was changed', async () => {
    const digest = await hex(CANONICAL)
    const cases: unknown[][] = [
      [],
      [{ id: 'ap_1' }],
      [{ id: 'ap_2', approval: { digest, canonical: CANONICAL } }],
      [{ id: 'ap_1', approval: { digest, canonical: CANONICAL.replace('~/work', '~/') } }],
      [{ id: 'ap_1', approval: { digest: await hex('{}'), canonical: '{}' } }],
    ]
    for (const pending of cases) {
      const { call, calls } = queue(pending)
      await expect(
        signWithPasskey('exec.approval.resolve', { id: 'ap_1', approved: true }, call),
      ).rejects.toThrow(/terms|changed/i)
      expect(calls.map(([method]) => method)).toEqual(['approval.list'])
      expect(useSignPrompt.getState().prompt).toBeNull()
    }
    expect(get).not.toHaveBeenCalled()
  })
})

describe('signing a variable', () => {
  it('sends the value beside the signature and shows only the name', async () => {
    const { call } = gateway([{ ...CHALLENGE, method: 'env.set' }])
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey('env.set', { name: 'ACME_API_KEY', value: 'sk-secret-1' }, call)
    const prompt = await phase('ready')
    expect(prompt.rows).toEqual([{ path: 'name', value: '"ACME_API_KEY"' }])
    expect(prompt.secrets).toEqual(['value'])
    expect(JSON.stringify([prompt.lines, prompt.rows])).not.toContain('sk-secret-1')
    prompt.confirm()
    const { signed } = (await signing) as { signed: Record<string, unknown> }
    expect(signed.params).toBe('{"name":"ACME_API_KEY"}')
    expect(signed.secrets).toEqual({ value: 'sk-secret-1' })
    expect(String(signed.statement)).not.toContain('sk-secret-1')
  })

  it('leaves a `value` of any other method where it is, signed', async () => {
    const { call } = gateway([{ ...CHALLENGE, method: 'config.set' }])
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey('config.set', { path: 'a.b', value: 'x' }, call)
    const prompt = await phase('ready')
    expect(prompt.secrets).toEqual([])
    prompt.confirm()
    const { signed } = (await signing) as { signed: Record<string, unknown> }
    expect(signed.params).toBe('{"path":"a.b","value":"x"}')
    expect(signed).not.toHaveProperty('secrets')
  })
})

describe('a request with no words of its own', () => {
  it('is shown value by value', async () => {
    const { call } = gateway([{ ...CHALLENGE, method: 'cron.remove' }])
    void signWithPasskey('cron.remove', { id: 'job_1' }, call).catch(() => {})
    const prompt = await phase('ready')
    expect(prompt.lines).toBeNull()
    expect(prompt.rows).toEqual([{ path: 'id', value: '"job_1"' }])
  })

  it('shows the text that is signed, not the object its caller still holds', async () => {
    const { call } = gateway([{ ...CHALLENGE, method: 'cron.update' }])
    get.mockResolvedValueOnce(assertion())
    const leg = { to: '0x1111' }
    const params = { chain: 'base', amount: undefined, leg, n: Number.NaN }
    const signing = signWithPasskey('cron.update', params, call)
    // Changed right after the call, as a caller that keeps its object might.
    leg.to = '0x2222'
    const prompt = await phase('ready')
    expect(prompt.rows).toEqual([
      { path: 'chain', value: '"base"' },
      { path: 'leg.to', value: '"0x1111"' },
      { path: 'n', value: 'null' },
    ])
    prompt.confirm()
    const { signed } = (await signing) as { signed: Envelope }
    expect(signed.params).toBe('{"chain":"base","leg":{"to":"0x1111"},"n":null}')
  })

  it('says in words that a config write turns paired devices off, in every shape', async () => {
    for (const params of [
      { patches: { 'auth.devices.mode': 'off' } },
      { patch: {}, patches: { 'auth.devices.mode': 'off' } },
      { patch: { auth: { devices: { mode: 'off' } } } },
      // Too long for words of its own: shown value by value, and still warned of.
      { patch: { auth: { devices: null }, agents: { prompt: 'p'.repeat(400) } } },
    ]) {
      useSignPrompt.setState({ prompt: null })
      const { call } = gateway()
      void signWithPasskey('config.patch', params, call).catch(() => {})
      const prompt = await phase('ready')
      expect(prompt.lines?.at(-1), JSON.stringify(params)).toContain(
        'THIS TURNS OFF PAIRED DEVICES',
      )
      prompt.cancel()
    }
  })
})

describe('signing an unlock of a chat', () => {
  const KEY = 'agent:main:web:chat-1'
  const TERMS = { sessionKey: KEY, mode: 'auto', idleMinutes: 15, maxHours: 8 }
  const CANONICAL = JSON.stringify({
    agent: 'main',
    argsChars: 20,
    argsDigest: 'ab'.repeat(32),
    command: 'npm test',
    commandChars: 8,
    commandDigest: 'cd'.repeat(32),
    id: 'ap_1',
    kind: 'prompt',
    namespace: 'exec',
    session: KEY,
    tool: 'exec_command',
    v: 1,
  })
  const UNLOCKING = {
    id: 'ap_1',
    approved: true,
    allowAlways: false,
    rememberIntent: false,
    unlock: true,
    unlockMode: 'auto',
    unlockIdleMinutes: 15,
    unlockMaxHours: 8,
  }

  function desk(pending: unknown[] = []) {
    const calls: [string, unknown][] = []
    const call = async <T>(method: string, params?: Record<string, unknown>): Promise<T> => {
      calls.push([method, params])
      if (method === 'approval.list') return { pending } as T
      if (method === 'devices.challenge') return { ...CHALLENGE, method: 'chat.unlock' } as T
      throw new Error(`unexpected ${method}`)
    }
    return { call, calls }
  }

  it('words what it grants from the terms it signs, and signs them as shown', async () => {
    for (const [terms, line] of [
      [
        TERMS,
        "Let this chat run commands and change files at this gateway's permission mode (Auto) until it has been idle for 15 minutes, and for 8 hours at most.",
      ],
      [
        { ...TERMS, mode: 'bypass', idleMinutes: 30, maxHours: 2 },
        "Let this chat run commands and change files at this gateway's permission mode (Bypass) until it has been idle for 30 minutes, and for 2 hours at most.",
      ],
    ] as const) {
      const { call, calls } = desk()
      get.mockResolvedValueOnce(assertion())
      const signing = signWithPasskey('chat.unlock', { ...terms }, call)
      const prompt = await phase('ready')
      // Nothing is read to word it: the words come from the signed params.
      expect(calls.map(([method]) => method)).toEqual(['devices.challenge'])
      expect(prompt.lines).toContain(line)
      expect(prompt.lines?.some((l) => l.startsWith('It does not unlock money, keys'))).toBe(true)
      prompt.confirm()
      const { signed } = (await signing) as { signed: Envelope }
      expect(JSON.parse(signed.params)).toEqual(terms)
    }
  })

  it('signs nothing it cannot word', async () => {
    for (const params of [
      { sessionKey: KEY },
      { ...TERMS, mode: 'full' },
      { ...TERMS, idleMinutes: 0 },
      { ...TERMS, maxHours: 1000 },
      { ...TERMS, extra: true },
    ]) {
      const { call } = desk()
      await expect(signWithPasskey('chat.unlock', params, call)).rejects.toThrow(
        /terms of unlocking this chat could not be shown/,
      )
      expect(useSignPrompt.getState().prompt).toBeNull()
    }
    expect(get).not.toHaveBeenCalled()
  })

  it('signs a yes that unlocks with the prompt digest and the unlock terms inside the signed params', async () => {
    const digest = await hex(CANONICAL)
    const { call, calls } = desk([
      { id: 'ap_1', sessionKey: KEY, approval: { digest, canonical: CANONICAL } },
    ])
    get.mockResolvedValueOnce(assertion())
    const signing = signWithPasskey('exec.approval.resolve', { ...UNLOCKING }, call)
    const prompt = await phase('ready')
    expect(calls[0]).toEqual(['approval.list', { display: true }])
    expect(prompt.lines?.[0]).toBe('ALLOW what an agent asked to do on your AgentOS gateway.')
    expect(prompt.lines).toContain('Command: npm test')
    expect(prompt.lines).toContain('Also: UNLOCK the chat this request came from.')
    expect(prompt.lines).toContain(`Chat: ${KEY}, from this browser only.`)
    prompt.confirm()
    const { signed } = (await signing) as { signed: Envelope }
    expect(JSON.parse(signed.params)).toEqual({ ...UNLOCKING, approvalDigest: digest })
  })

  it('signs no unlocking yes for a prompt the queue names no chat for, nor without its terms', async () => {
    const digest = await hex(CANONICAL)
    const unnamed = desk([{ id: 'ap_1', approval: { digest, canonical: CANONICAL } }])
    await expect(
      signWithPasskey('exec.approval.resolve', { ...UNLOCKING }, unnamed.call),
    ).rejects.toThrow(/terms of unlocking this chat could not be shown/)
    const named = desk([
      { id: 'ap_1', sessionKey: KEY, approval: { digest, canonical: CANONICAL } },
    ])
    await expect(
      signWithPasskey('exec.approval.resolve', { ...UNLOCKING, unlockMode: undefined }, named.call),
    ).rejects.toThrow(/terms of unlocking this chat could not be shown/)
    expect(get).not.toHaveBeenCalled()
  })
})
