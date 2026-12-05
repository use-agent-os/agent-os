import { createHash } from 'node:crypto'
import { describe, expect, it, vi } from 'vitest'
import type { AuthResult } from '@shared/app'
import {
  describeSignRequest,
  parseSignRequest,
  signDeviceRequest,
  type SignRequestDeps,
  type SignRequestInput,
} from './request-signing'

const NOW = 1_800_000_000_000
const sha = (text: string) => createHash('sha256').update(text, 'utf8').digest('hex')

function input(over: Partial<SignRequestInput> & { params?: unknown } = {}): SignRequestInput {
  const { params, ...rest } = over
  return {
    gatewayId: 'gw-1',
    method: 'trading.dca.resume',
    paramsText: JSON.stringify(params ?? { mandateId: 'dca_1' }),
    nonce: 'nonce-1',
    expiresAt: NOW + 60_000,
    canonical: null,
    ...rest,
  }
}

const WALLET = '0xb671955f2d7cb117e76b5307a2829dd4f49e9866'
const USDC = '0x833589fcd6edb6e08f4c7c32d4f71b54bda02913'
const WETH = '0x4200000000000000000000000000000000000006'
const OTHER = '0x1111111111111111111111111111111111112222'

const SWAP = {
  orderId: 'ord_1',
  kind: 'swap',
  chainId: 8453,
  wallet: WALLET,
  tokenIn: USDC,
  tokenOut: WETH,
  amountRaw: '25000000',
  recipient: null,
  provider: 'uniswap',
  initiator: 'agent',
  slippagePct: 0.5,
  minOutRaw: '9900000000000000',
  valueUsd: 25,
}
const ORDER = JSON.stringify({ legs: [SWAP], v: 1 })
const MANDATE = JSON.stringify({
  v: 1,
  kind: 'mandate',
  rows: [
    [
      ['mandate_id', 'dca_1'],
      ['wallet', WALLET],
      ['chain_id', 8453],
      ['token_in', USDC],
      ['token_out', WETH],
      ['usd_per_run', 10],
      ['cap_usd', 300],
      ['every_seconds', 86400],
      ['slippage_pct', 1],
      ['start_now', 1],
    ],
  ],
})

function approval(method: string, canonical: string, id: Record<string, string>) {
  return input({ method, canonical, params: { ...id, approvalDigest: sha(canonical) } })
}

/** The terms of a request main agrees to describe. */
function terms(request: SignRequestInput): { reason: string; lines: string[] } {
  const described = describeSignRequest(request)
  if (!described.ok) throw new Error(`refused: ${described.reason}`)
  return { reason: described.reason, lines: described.lines }
}

const orders = (legs: unknown[]) =>
  terms(approval('trading.orders.approve', JSON.stringify({ v: 1, legs }), { orderId: 'o1' }))

describe('describeSignRequest', () => {
  it('spells out every term of an order from the text its digest hashes', () => {
    const { reason, lines } = terms(approval('trading.orders.approve', ORDER, { orderId: 'o1' }))
    expect(reason).toBe('approve the swap of about $25 on chain 8453 shown before this')
    expect(lines).toEqual([
      'Approve this order:',
      'Kind: swap (ord_1)',
      `Wallet: ${WALLET}`,
      'Chain: 8453',
      `Pay with: ${USDC}`,
      `Receive: ${WETH}`,
      'Amount: 25000000 base units (about $25)',
      'Slippage: up to 0.5%',
      'Receive at least: 9900000000000000 base units',
      'Through: uniswap',
      'Proposed by: agent',
    ])
  })

  it('never shortens an address: a look-alike differs in the middle', () => {
    const lookalike = '0x1111aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa2222'
    const send = { kind: 'send', chainId: 1, wallet: WALLET, tokenIn: USDC, amountRaw: '5' }
    const a = orders([{ ...send, recipient: OTHER, valueUsd: 1500.5 }])
    const b = orders([{ ...send, recipient: lookalike, valueUsd: 1500.5 }])
    expect(a.reason).toBe('approve the send of about $1,500.5 on chain 1 shown before this')
    expect(a.lines).toContain(`To: ${OTHER}`)
    expect(b.lines).toContain(`To: ${lookalike}`)
    expect(a.lines).not.toEqual(b.lines)
    for (const line of [...a.lines, ...b.lines]) expect(line).not.toContain('…')
  })

  it('says so when a swap pays out to another address, or has no floor or price', () => {
    const { lines } = orders([
      { ...SWAP, recipient: OTHER, slippagePct: null, minOutRaw: null, valueUsd: null },
    ])
    expect(lines).toContain(`RECEIVED BY ANOTHER ADDRESS, not the paying wallet: ${OTHER}`)
    expect(lines).toContain('Slippage: not set')
    expect(lines).toContain('Receive at least: not set')
    expect(lines).toContain('Dollar value: not priced')
    expect(lines).toContain('Amount: 25000000 base units')
    // Paid out to the paying wallet itself: nothing to warn of.
    const own = orders([{ ...SWAP, recipient: WALLET.toUpperCase().replace('0X', '0x') }])
    expect(own.lines.join('\n')).not.toContain('ANOTHER ADDRESS')
  })

  it('names the spender of a revoke and shows the plan of a bridge', () => {
    const revoke = orders([
      { kind: 'revoke', chainId: 1, wallet: WALLET, tokenIn: USDC, recipient: OTHER },
    ])
    expect(revoke.lines).toContain(`Spender losing its allowance: ${OTHER}`)
    const bridge = orders([{ ...SWAP, kind: 'bridge', plan: { toChainId: 10, to: OTHER } }])
    expect(bridge.lines).toContain(`Plan: {"toChainId":10,"to":"${OTHER}"}`)
  })

  it('lists every leg of a batch, each with its wallet, chain and recipient', () => {
    const send = {
      kind: 'send',
      chainId: 1,
      wallet: WALLET,
      tokenIn: USDC,
      amountRaw: '5',
      recipient: OTHER,
      valueUsd: 10,
    }
    const priced = orders([send, { ...send, chainId: 8453 }])
    expect(priced.reason).toBe('approve the 2 orders shown before this, worth about $20')
    expect(priced.lines).toEqual([
      'Approve 2 orders, all at once (worth about $20):',
      `1. send 5 of ${USDC} to ${OTHER} from ${WALLET} on chain 1 (about $10)`,
      `2. send 5 of ${USDC} to ${OTHER} from ${WALLET} on chain 8453 (about $10)`,
    ])
    const mixed = orders([send, { ...SWAP, valueUsd: null }])
    expect(mixed.reason).toBe('approve the 2 orders shown before this, some without a dollar price')
    expect(mixed.lines[2]).toBe(
      `2. swap 25000000 of ${USDC} for ${WETH} from ${WALLET} on chain 8453 (not priced) ` +
        'slippage 0.5%, at least 9900000000000000',
    )
  })

  it('does not approve a batch too long to show, or legs that are not legs', () => {
    const refused = (legs: unknown[]) =>
      describeSignRequest(
        approval('trading.orders.approve', JSON.stringify({ v: 1, legs }), { orderId: 'o1' }),
      )
    expect(refused(Array.from({ length: 41 }, () => SWAP))).toEqual({
      ok: false,
      reason: 'mismatch',
    })
    expect(refused([])).toEqual({ ok: false, reason: 'mismatch' })
    expect(refused([SWAP, 'x'])).toEqual({ ok: false, reason: 'mismatch' })
    expect(orders(Array.from({ length: 40 }, () => SWAP)).lines).toHaveLength(41)
  })

  it('spells out a recurring buy: wallet, tokens, cap, period, first buy', () => {
    const { reason, lines } = terms(
      approval('trading.dca.approve', MANDATE, { mandateId: 'dca_1' }),
    )
    expect(reason).toBe(
      'approve the recurring buy of $10 per run, up to $300 on chain 8453 shown before this',
    )
    expect(lines).toEqual([
      'Approve this recurring buy:',
      'Recurring buy: dca_1',
      `Wallet: ${WALLET}`,
      'Chain: 8453',
      `Pay with: ${USDC}`,
      `Buy: ${WETH}`,
      'Each run: $10',
      'Total cap: $300',
      'Run limit: none',
      'Every: 86400 s (1 day)',
      'Only below a price of: any price',
      'Slippage: up to 1%',
      'First buy: right away',
    ])
    const uncapped = MANDATE.replace('["cap_usd",300],', '')
    const open = terms(approval('trading.dca.approve', uncapped, { mandateId: 'dca_1' }))
    expect(open.reason).toContain('with no total cap')
    expect(open.lines).toContain('Total cap: NONE')
  })

  it('spells out a trigger and both sides of a bracket', () => {
    const row = (leg: string, price: number) => [
      ['trigger_id', `t_${leg}`],
      ['kind', leg],
      ['wallet', WALLET],
      ['chain_id', 8453],
      ['token', WETH],
      ['quote', USDC],
      ['price_usd', price],
      ['amount_pct', 50],
      ['slippage_pct', 1],
    ]
    const trigger = JSON.stringify({ v: 1, kind: 'trigger', rows: [row('stop_loss', 1800)] })
    const one = terms(approval('trading.trigger.approve', trigger, { triggerId: 't1' }))
    expect(one.reason).toBe(
      'approve the stop_loss trigger at $1,800 for 50% of the holding on chain 8453 shown before this',
    )
    expect(one.lines).toEqual([
      'Approve this trigger:',
      'Trigger: stop_loss (t_stop_loss)',
      `Wallet: ${WALLET}`,
      'Chain: 8453',
      `Token: ${WETH}`,
      `Against: ${USDC}`,
      'Fires: at $1,800',
      'Size: 50% of the holding',
      'Slippage: up to 1%',
      'Stands until: stopped',
    ])
    const bracket = JSON.stringify({
      v: 1,
      kind: 'trigger',
      rows: [row('take_profit', 4000), row('stop_loss', 1800)],
    })
    const two = terms(approval('trading.bracket.approve', bracket, { bracketId: 'b1' }))
    expect(two.reason).toBe(
      'approve the bracket at $4,000 and at $1,800, 50% of the holding on chain 8453 shown before this',
    )
    expect(two.lines).toContain('Fires: at $4,000')
    expect(two.lines).toContain('Fires: at $1,800')
    expect(two.lines.filter((line) => line === `Wallet: ${WALLET}`)).toHaveLength(2)
  })

  it('refuses an approval whose text is missing, changed, or of another shape', () => {
    const good = approval('trading.dca.approve', MANDATE, { mandateId: 'dca_1' })
    expect(describeSignRequest({ ...good, canonical: null })).toEqual({
      ok: false,
      reason: 'mismatch',
    })
    const edited = MANDATE.replace('["usd_per_run",10]', '["usd_per_run",500]')
    expect(describeSignRequest({ ...good, canonical: edited })).toEqual({
      ok: false,
      reason: 'mismatch',
    })
    // No digest in the params: there is nothing to hold the text to.
    expect(
      describeSignRequest(
        input({ method: 'trading.dca.approve', canonical: MANDATE, params: { mandateId: 'd' } }),
      ),
    ).toEqual({ ok: false, reason: 'mismatch' })
    // An order's text is not a mandate's, even when its digest matches.
    expect(describeSignRequest(approval('trading.dca.approve', ORDER, { mandateId: 'd' }))).toEqual(
      {
        ok: false,
        reason: 'mismatch',
      },
    )
    // A bracket is two rows; a trigger's single row is not one.
    const single = JSON.stringify({ v: 1, kind: 'trigger', rows: [[['kind', 'stop_loss']]] })
    expect(
      describeSignRequest(approval('trading.bracket.approve', single, { bracketId: 'b' })),
    ).toEqual({ ok: false, reason: 'mismatch' })
  })

  it('words the other signed requests from their own params', () => {
    const says = (method: string, params: unknown) => terms(input({ method, params }))
    expect(says('devices.pair.mint', { label: 'Phone' })).toEqual({
      reason: 'let one more device pair with your AgentOS gateway',
      lines: [
        'Give out a pairing code: whoever enters it becomes a paired device of this gateway.',
        'Name for the new device: "Phone"',
      ],
    })
    expect(says('trading.dca.resume', { mandateId: 'dca_1' }).reason).toBe(
      'resume the recurring buy dca_1',
    )
    expect(says('wallet.export', { address: WALLET, format: 'privateKey' }).lines).toEqual([
      `Export the PRIVATE KEY of wallet ${WALLET}.`,
    ])
    expect(says('wallet.exportBatch', { batchId: 'b_1', touchId: true }).lines).toEqual([
      'Export the PRIVATE KEYS and recovery phrases of every wallet in the batch just created (b_1).',
    ])
  })

  it('shows every changed term of a recurring buy, and whatever else is signed', () => {
    const { lines } = terms(
      input({
        method: 'trading.dca.update',
        params: { mandateId: 'dca_1', usdPerRun: 500, maxPriceUsd: 0, runsMax: 0, extra: [1] },
      }),
    )
    expect(lines).toEqual([
      'Change the recurring buy dca_1 to:',
      'Each run: $500',
      'Run limit: REMOVED',
      'Price guard: REMOVED (buys at any price)',
      'Also in the request:',
      'extra = [1]',
    ])
    // A change with no term in it, or one it cannot read, is not signed.
    for (const params of [{ mandateId: 'dca_1' }, { mandateId: 'dca_1', usdPerRun: 'lots' }]) {
      expect(describeSignRequest(input({ method: 'trading.dca.update', params }))).toEqual({
        ok: false,
        reason: 'unsupported',
      })
    }
  })

  it('shows a config write setting by setting, and says when it turns devices off', () => {
    const config = (method: string, params: unknown) => terms(input({ method, params }))
    const on = config('config.patch', { patch: { gateway: { port: 18790 } } })
    expect(on.reason).toBe('change 1 gateway setting, shown before this')
    expect(on.lines).toEqual(['Change these gateway settings:', 'gateway.port = 18790'])
    for (const [method, params] of [
      ['config.set', { path: 'auth.devices.mode', value: 'off' }],
      ['config.set', { path: 'auth.devices', value: { mode: 'optional' } }],
      ['config.set', { path: 'auth', value: {} }],
      ['config.patch', { patch: { auth: { devices: { mode: 'off' } } } }],
      ['config.patch', { patch: { auth: { devices: null } } }],
      ['config.patch', { patch: { auth: null } }],
      ['config.apply', { config: { gateway: { port: 1 } } }],
    ] as const) {
      const off = config(method, params)
      expect(off.reason, JSON.stringify(params)).toBe(
        'turn OFF paired devices on your AgentOS gateway',
      )
      expect(off.lines.at(-1)).toContain('THIS TURNS OFF PAIRED DEVICES')
    }
    for (const [method, params] of [
      ['config.set', { path: 'auth.devices.mode', value: 'required' }],
      ['config.patch', { patch: { auth: { devices: { mode: 'required' } } } }],
      ['config.apply', { config: { auth: { devices: { mode: 'required' } } } }],
    ] as const) {
      expect(config(method, params).lines.join('\n')).not.toContain('TURNS OFF')
    }
    expect(config('config.apply', { config: { a: 1 } }).lines[0]).toBe(
      'REPLACE the whole gateway configuration with:',
    )
  })

  it('does not put the key to a method it has no words for', () => {
    for (const method of ['trading.orders.cancel', 'devices.revoke', 'sessions.reset']) {
      expect(describeSignRequest(input({ method, params: { id: 'x' } }))).toEqual({
        ok: false,
        reason: 'unsupported',
      })
    }
    // Nor to a config write too large to show whole.
    const patch = Object.fromEntries(Array.from({ length: 80 }, (_, i) => [`k${i}`, i]))
    expect(describeSignRequest(input({ method: 'config.patch', params: { patch } }))).toEqual({
      ok: false,
      reason: 'unsupported',
    })
  })

  it('never signs params that carry a password or a key, or that are not an object', () => {
    for (const params of [{ address: '0x1', password: 'pw' }, { privateKey: '0xabc' }, [1], 'x']) {
      expect(describeSignRequest(input({ method: 'wallet.export', params }))).toEqual({
        ok: false,
        reason: 'invalid',
      })
    }
    expect(describeSignRequest(input({ paramsText: '{not json' }))).toEqual({
      ok: false,
      reason: 'invalid',
    })
  })

  it('keeps what it shows to printable text, and the sheet to the length macOS shows', () => {
    const says = terms(input({ method: 'trading.dca.resume', params: { mandateId: 'dca\n‮_1' } }))
    expect(says.reason).toBe('resume the recurring buy dca??_1')
    expect(says.lines).toEqual(['Resume the recurring buy dca??_1: it buys again on its schedule.'])
    const long = terms(
      input({ method: 'trading.dca.resume', params: { mandateId: 'x'.repeat(79) } }),
    )
    expect(`${long.reason}${'y'.repeat(100)}`.length).toBeGreaterThan(120)
    const wide = orders([{ ...SWAP, kind: 'k'.repeat(24), valueUsd: 1e15 }])
    expect(wide.reason.length).toBeLessThanOrEqual(120)
  })
})

describe('parseSignRequest', () => {
  it('takes a well-formed request and nothing else', () => {
    const raw = { ...input(), canonical: undefined }
    expect(parseSignRequest(raw, NOW)).toEqual(input())
    for (const bad of [
      null,
      'x',
      { ...raw, gatewayId: 'gw 1' },
      { ...raw, method: 'Trading.dca.resume' },
      { ...raw, method: 'x' },
      { ...raw, nonce: 'a\0b' },
      { ...raw, paramsText: 5 },
      { ...raw, expiresAt: NOW },
      { ...raw, expiresAt: NOW + 60 * 60 * 1000 },
      { ...raw, expiresAt: 1.5 },
      { ...raw, canonical: 7 },
    ]) {
      expect(parseSignRequest(bad, NOW)).toBeNull()
    }
  })
})

describe('signDeviceRequest', () => {
  function deps(
    over: Partial<Omit<SignRequestDeps, 'confirm'>> = {},
    answer?: () => Promise<boolean>,
  ) {
    const calls: string[] = []
    const d = {
      isPaired: vi.fn((id: string) => id === 'gw-1'),
      available: vi.fn(() => true),
      confirm: vi.fn<SignRequestDeps['confirm']>(async () => {
        calls.push('confirm')
        return answer ? answer() : true
      }),
      authenticate: vi.fn<SignRequestDeps['authenticate']>(async () => {
        calls.push('touchId')
        return { ok: true }
      }),
      sign: vi.fn(() => {
        calls.push('sign')
        return { statement: 'S', signature: 'SIG' }
      }),
      now: vi.fn(() => NOW),
      ...over,
    }
    return Object.assign(d, { calls })
  }

  it('shows its own terms, then asks for Touch ID, then signs the hash of the exact params', async () => {
    const d = deps()
    const req = approval('trading.dca.approve', MANDATE, { mandateId: 'dca_1' })
    await expect(signDeviceRequest(d, req)).resolves.toEqual({
      ok: true,
      statement: 'S',
      signature: 'SIG',
    })
    expect(d.calls).toEqual(['confirm', 'touchId', 'sign'])
    const shown = d.confirm.mock.calls[0]![0]
    expect(shown.method).toBe('trading.dca.approve')
    expect(shown.touchId).toBe(true)
    expect(shown.lines).toContain(`Wallet: ${WALLET}`)
    expect(shown.lines).toContain('Total cap: $300')
    expect(d.authenticate).toHaveBeenCalledWith(shown.reason)
    expect(d.sign).toHaveBeenCalledWith({
      gatewayId: 'gw-1',
      method: 'trading.dca.approve',
      nonce: 'nonce-1',
      expiresAt: NOW + 60_000,
      paramsHash: sha(req.paramsText),
    })
  })

  it('signs nothing for a gateway it is not paired with, and asks nothing', async () => {
    const d = deps()
    await expect(signDeviceRequest(d, input({ gatewayId: 'gw-2' }))).resolves.toEqual({
      ok: false,
      reason: 'not_paired',
    })
    await expect(signDeviceRequest(d, { method: 'x' })).resolves.toEqual({
      ok: false,
      reason: 'invalid',
    })
    const changed = {
      ...approval('trading.dca.approve', MANDATE, { mandateId: 'd' }),
      canonical: `${MANDATE} `,
    }
    await expect(signDeviceRequest(d, changed)).resolves.toEqual({ ok: false, reason: 'mismatch' })
    await expect(signDeviceRequest(d, input({ method: 'trading.orders.cancel' }))).resolves.toEqual(
      { ok: false, reason: 'unsupported' },
    )
    expect(d.calls).toEqual([])
  })

  it('signs nothing when the confirmation is refused, closed or throws: declined, not mismatch', async () => {
    for (const answer of [
      async () => false,
      async () => undefined as unknown as boolean,
      async (): Promise<boolean> => {
        throw new Error('window gone')
      },
    ]) {
      const d = deps({}, answer)
      await expect(signDeviceRequest(d, input())).resolves.toEqual({
        ok: false,
        reason: 'declined',
      })
      expect(d.authenticate).not.toHaveBeenCalled()
      expect(d.sign).not.toHaveBeenCalled()
    }
  })

  it('signs nothing when the Touch ID sheet is dismissed, fails or throws', async () => {
    for (const answer of [
      async (): Promise<AuthResult> => ({ ok: false, reason: 'cancelled' }),
      async (): Promise<AuthResult> => ({ ok: false, reason: 'unavailable' }),
      async (): Promise<AuthResult> => {
        throw new Error('boom')
      },
    ]) {
      const d = deps({ authenticate: vi.fn(answer) })
      const result = await signDeviceRequest(d, input())
      expect(result.ok).toBe(false)
      expect(d.confirm).toHaveBeenCalledTimes(1)
      expect(d.sign).not.toHaveBeenCalled()
    }
  })

  it('on a Mac with no sensor the confirmation is still asked, and is the whole of it', async () => {
    const d = deps({ available: vi.fn(() => false) })
    await expect(signDeviceRequest(d, input())).resolves.toMatchObject({ ok: true })
    expect(d.calls).toEqual(['confirm', 'sign'])
    expect(d.confirm.mock.calls[0]![0].touchId).toBe(false)

    const refused = deps({ available: vi.fn(() => false) }, async () => false)
    await expect(signDeviceRequest(refused, input())).resolves.toEqual({
      ok: false,
      reason: 'declined',
    })
    expect(refused.authenticate).not.toHaveBeenCalled()
    expect(refused.sign).not.toHaveBeenCalled()
  })

  it('does not sign a challenge that expired while the owner was reading', async () => {
    let now = NOW
    const d = deps({ now: vi.fn(() => now) }, async () => {
      now = NOW + 61_000
      return true
    })
    await expect(signDeviceRequest(d, input())).resolves.toEqual({ ok: false, reason: 'expired' })
    expect(d.sign).not.toHaveBeenCalled()
  })
})
