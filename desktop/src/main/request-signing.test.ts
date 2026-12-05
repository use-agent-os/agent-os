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

const ORDER = JSON.stringify({
  legs: [
    {
      kind: 'swap',
      chainId: 8453,
      wallet: '0xb671955f2d7cb117e76b5307a2829dd4f49e9866',
      tokenIn: '0x833589fcd6edb6e08f4c7c32d4f71b54bda02913',
      tokenOut: '0x4200000000000000000000000000000000000006',
      amountRaw: '25000000',
      recipient: '',
      valueUsd: 25,
    },
  ],
  v: 1,
})
const MANDATE = JSON.stringify({
  v: 1,
  kind: 'mandate',
  rows: [
    [
      ['mandate_id', 'dca_1'],
      ['chain_id', 8453],
      ['usd_per_run', 10],
      ['cap_usd', 300],
      ['every_seconds', 86400],
    ],
  ],
})

function approval(method: string, canonical: string, id: Record<string, string>) {
  return input({ method, canonical, params: { ...id, approvalDigest: sha(canonical) } })
}

describe('describeSignRequest', () => {
  it('words an approval from the canonical text its digest hashes', () => {
    expect(
      describeSignRequest(approval('trading.orders.approve', ORDER, { orderId: 'o1' })),
    ).toEqual({
      ok: true,
      reason: 'approve a swap of about $25 on chain 8,453 (0x8335…2913 → 0x4200…0006)',
    })
    expect(
      describeSignRequest(approval('trading.dca.approve', MANDATE, { mandateId: 'dca_1' })),
    ).toEqual({
      ok: true,
      reason: 'approve a recurring buy of $10 per run, up to $300, every 86,400 s on chain 8,453',
    })
  })

  it('names the recipient of a send and the size of a batch', () => {
    const send = JSON.stringify({
      v: 1,
      legs: [
        {
          kind: 'send',
          chainId: 1,
          tokenIn: '0x833589fcd6edb6e08f4c7c32d4f71b54bda02913',
          recipient: '0x1111111111111111111111111111111111112222',
          valueUsd: 1500.5,
        },
      ],
    })
    const one = describeSignRequest(approval('trading.orders.approve', send, { orderId: 'o1' }))
    expect(one).toMatchObject({ ok: true })
    expect(one.reason).toContain('send of about $1,500.5 to 0x1111…2222 on chain 1')
    const legs = JSON.parse(send).legs
    const many = JSON.stringify({ v: 1, legs: [legs[0], legs[0], { ...legs[0], valueUsd: null }] })
    expect(
      describeSignRequest(approval('trading.orders.approve', many, { orderId: 'o1' })).reason,
    ).toBe('approve 3 orders at once, some without a dollar price')
  })

  it('words a trigger and a bracket from their rows', () => {
    const row = (leg: string, price: number) => [
      ['kind', leg],
      ['chain_id', 8453],
      ['token', '0x4200000000000000000000000000000000000006'],
      ['price_usd', price],
      ['amount_pct', 50],
    ]
    const trigger = JSON.stringify({ v: 1, kind: 'trigger', rows: [row('stop_loss', 1800)] })
    expect(
      describeSignRequest(approval('trading.trigger.approve', trigger, { triggerId: 't1' })).reason,
    ).toBe(
      'approve a stop_loss trigger at $1,800 for 50% of the holding of 0x4200…0006 on chain 8,453',
    )
    const bracket = JSON.stringify({
      v: 1,
      kind: 'trigger',
      rows: [row('take_profit', 4000), row('stop_loss', 1800)],
    })
    expect(
      describeSignRequest(approval('trading.bracket.approve', bracket, { bracketId: 'b1' })).reason,
    ).toBe(
      'approve a bracket on 0x4200…0006: at $4,000 and at $1,800, 50% of the holding on chain 8,453',
    )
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
    const says = (method: string, params: unknown) =>
      describeSignRequest(input({ method, params })).reason
    expect(says('devices.pair.mint', {})).toBe('let one more device pair with your AgentOS gateway')
    expect(says('trading.dca.resume', { mandateId: 'dca_1' })).toBe(
      'resume the recurring buy dca_1',
    )
    expect(
      says('wallet.export', {
        address: '0xb671955f2d7cb117e76b5307a2829dd4f49e9866',
        format: 'privateKey',
      }),
    ).toBe('export the private key of wallet 0xb671…9866')
    expect(says('wallet.exportBatch', { addresses: ['0x1', '0x2'] })).toBe(
      'export the keys of 2 wallets',
    )
    expect(says('config.patch', { patch: {} })).toBe('confirm config.patch on your AgentOS gateway')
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

  it('keeps the sheet to printable text of the length macOS shows', () => {
    const says = describeSignRequest(
      input({ method: 'trading.dca.resume', params: { mandateId: 'dca\n‮_1' } }),
    ).reason
    expect(says).toBe('resume the recurring buy dca??_1')
    const long = describeSignRequest(input({ method: `a.${'b'.repeat(70)}`, params: {} }))
      .reason as string
    expect(long.length).toBeLessThanOrEqual(120)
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
  function deps(over: Partial<SignRequestDeps> = {}) {
    const d = {
      isPaired: vi.fn((id: string) => id === 'gw-1'),
      available: vi.fn(() => true),
      authenticate: vi.fn(async (): Promise<AuthResult> => ({ ok: true })),
      sign: vi.fn(() => ({ statement: 'S', signature: 'SIG' })),
      now: vi.fn(() => NOW),
      ...over,
    }
    return d
  }

  it('asks with words of its own, then signs the hash of the exact params', async () => {
    const d = deps()
    const req = approval('trading.dca.approve', MANDATE, { mandateId: 'dca_1' })
    await expect(signDeviceRequest(d, req)).resolves.toEqual({
      ok: true,
      statement: 'S',
      signature: 'SIG',
    })
    expect(d.authenticate).toHaveBeenCalledWith(
      'approve a recurring buy of $10 per run, up to $300, every 86,400 s on chain 8,453',
    )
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
    expect(d.authenticate).not.toHaveBeenCalled()
    expect(d.sign).not.toHaveBeenCalled()
  })

  it('signs nothing when the sheet is dismissed, fails or throws', async () => {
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
      expect(d.sign).not.toHaveBeenCalled()
    }
  })

  it('signs without asking on a Mac that has no sensor to ask with', async () => {
    const d = deps({ available: vi.fn(() => false) })
    await expect(signDeviceRequest(d, input())).resolves.toMatchObject({ ok: true })
    expect(d.authenticate).not.toHaveBeenCalled()
  })

  it('does not sign a challenge that expired while the sheet was up', async () => {
    let now = NOW
    const d = deps({
      now: vi.fn(() => now),
      authenticate: vi.fn(async (): Promise<AuthResult> => {
        now = NOW + 61_000
        return { ok: true }
      }),
    })
    await expect(signDeviceRequest(d, input())).resolves.toEqual({ ok: false, reason: 'expired' })
    expect(d.sign).not.toHaveBeenCalled()
  })
})
