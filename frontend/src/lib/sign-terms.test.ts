import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { describeRequest, exactNumber, isApproval, SECRET_PARAM_NAMES } from './sign-terms'

// The cases live with the desktop's main process, which reads the same file
// (`desktop/src/main/request-signing.test.ts`). Here: what the web console
// relies on, and that the file stays something main can bundle as it is.

describe('sign-terms', () => {
  it('imports nothing', () => {
    const here = dirname(fileURLToPath(import.meta.url))
    const source = readFileSync(resolve(here, 'sign-terms.ts'), 'utf8')
    expect(source).not.toMatch(/^\s*import\s/m)
    expect(source).not.toMatch(/\brequire\(/)
    for (const global of ['window', 'document', 'crypto', 'process', 'Buffer'])
      expect(source, global).not.toMatch(new RegExp(`\\b${global}\\.`))
  })

  it('prints a number exactly: plain decimal, no exponent, no rounding', () => {
    const cases: [number, string][] = [
      [0, '0'],
      [2500, '2,500'],
      [1234567.5, '1,234,567.5'],
      [0.0149, '0.0149'],
      [0.0051, '0.0051'],
      [0.00001234, '0.00001234'],
      [1e-7, '0.0000001'],
      [1.5e-9, '0.0000000015'],
      [0.1 + 0.2, '0.30000000000000004'],
      [49.99999999, '49.99999999'],
      [1e21, '1,000,000,000,000,000,000,000'],
      [1.25e22, '12,500,000,000,000,000,000,000'],
      [-0.5, '-0.5'],
    ]
    for (const [value, shown] of cases) {
      expect(exactNumber(value), String(value)).toBe(shown)
      // What is shown names the same number.
      expect(Number(shown.replaceAll(',', ''))).toBe(value)
    }
  })

  it('knows the four approvals', () => {
    for (const method of [
      'trading.orders.approve',
      'trading.dca.approve',
      'trading.trigger.approve',
      'trading.bracket.approve',
    ])
      expect(isApproval(method), method).toBe(true)
    expect(isApproval('trading.orders.reject')).toBe(false)
    expect(isApproval('toString')).toBe(false)
  })

  it('never describes an approval without its checked text', () => {
    expect(describeRequest('trading.orders.approve', { orderId: 'o' }, null)).toEqual({
      ok: false,
      reason: 'mismatch',
    })
  })

  it('never describes params that carry a password or a key', () => {
    for (const name of SECRET_PARAM_NAMES)
      expect(describeRequest('wallet.export', { address: '0x1', [name]: 'x' }, null)).toEqual({
        ok: false,
        reason: 'invalid',
      })
  })

  it('never describes a config sent as YAML text, so the sheet never offers one', () => {
    const off = 'auth:\n  mode: token\n  devices:\n    mode: "off"\n'
    for (const params of [
      { config_yaml: off },
      { config_yaml: off, baseline_yaml: '' },
      { config: {}, baseline_yaml: off },
    ])
      expect(describeRequest('config.apply', params, null)).toEqual({
        ok: false,
        reason: 'invalid',
      })
    const patch = describeRequest('config.patch', { patches: { 'auth.devices.mode': 'off' } }, null)
    expect(patch.ok && patch.lines.at(-1)).toContain('THIS TURNS OFF PAIRED DEVICES')
  })

  it('words a vault unlock, and only one that carries nothing else', () => {
    const unlock = describeRequest('wallet.unlock', {}, null)
    expect(unlock).toEqual({
      ok: true,
      reason: 'unlock the wallet vault on your AgentOS gateway',
      lines: [
        'Unlock the wallet vault on your AgentOS gateway.',
        'While it is unlocked, orders you approve can be signed with its wallets.',
        'The vault password you typed is sent with this request. It is not part of what is signed.',
      ],
    })
    for (const params of [{ address: '0x1' }, { touchId: true }, { wait: 1 }])
      expect(describeRequest('wallet.unlock', params, null)).toEqual({
        ok: false,
        reason: 'unsupported',
      })
    expect(describeRequest('wallet.unlock', { password: 'x' }, null)).toEqual({
      ok: false,
      reason: 'invalid',
    })
  })

  it('has no words for a method it does not know', () => {
    expect(describeRequest('cron.remove', { id: 'job_1' }, null)).toEqual({
      ok: false,
      reason: 'unsupported',
    })
  })

  it('words a pairing code and shows whatever else rides along', () => {
    expect(describeRequest('devices.pair.mint', { label: 'Phone', extra: 1 }, null)).toEqual({
      ok: true,
      reason: 'let one more device pair with your AgentOS gateway',
      lines: [
        'Give out a pairing code: whoever enters it becomes a paired device of this gateway.',
        'Name for the new device: "Phone"',
        'Also in the request:',
        'extra = 1',
      ],
    })
  })

  describe('a swap', () => {
    const A = `0x${'a1'.repeat(20)}`
    const IN = `0x${'B2'.repeat(20)}`
    const OUT = `0x${'c3'.repeat(20)}`
    const swap = {
      chainId: 8453,
      wallets: [A],
      tokenIn: IN,
      tokenOut: OUT,
      amountIn: '100',
      expectedOutRaw: '2500500000000000000000',
      minOutRaw: '2488000000000000000000',
      quoteId: 'q1',
      initiator: 'manual',
    }

    it('is worded from the request: addresses whole, the least amount as it is sent', () => {
      expect(describeRequest('trading.swap', swap, null)).toEqual({
        ok: true,
        reason: 'swap on chain 8453, shown before this',
        lines: [
          'Swap on chain 8453',
          `Sell: 100 of token ${IN.toLowerCase()}`,
          `Buy: token ${OUT}`,
          `From wallet: ${A}`,
          "Receive at least: 2488000000000000000000 (in the bought token's smallest unit)",
          'Quoted: 2500500000000000000000 (same unit); refused if the price is worse by now',
          "Slippage: NOT NAMED (the gateway's default applies: [trading] default_slippage_pct)",
          'Also in the request:',
          'quoteId = "q1"',
        ],
      })
    })

    it('says so when no least amount is named, and names the gas coin', () => {
      const rest: Record<string, unknown> = { ...swap }
      for (const key of ['minOutRaw', 'expectedOutRaw', 'quoteId']) delete rest[key]
      const described = describeRequest(
        'trading.swap',
        { ...rest, tokenIn: `0x${'0'.repeat(40)}`, slippagePct: 1.5, note: 'rent' },
        null,
      )
      expect(described).toMatchObject({ ok: true })
      const lines = described.ok ? described.lines : []
      expect(lines).toContain(
        "Sell: 100 of the chain's own coin (0x0000000000000000000000000000000000000000)",
      )
      expect(lines).toContain(
        'Receive at least: NOT NAMED (only the slippage below holds the price)',
      )
      expect(lines).toContain('Slippage: up to 1.5%')
      expect(lines.join('\n')).not.toContain('default')
      expect(lines).toContain('Note: "rent"')
    })

    it('says it is the gateway default when neither a least amount nor a slippage is named', () => {
      const rest: Record<string, unknown> = { ...swap }
      for (const key of ['minOutRaw', 'expectedOutRaw']) delete rest[key]
      for (const params of [rest, { ...rest, slippagePct: null }]) {
        const described = describeRequest('trading.swap', params, null)
        const lines = described.ok ? described.lines : []
        const at = lines.indexOf(
          'Receive at least: NOT NAMED (only the slippage below holds the price)',
        )
        expect(at).toBeGreaterThan(0)
        expect(lines[at + 1]).toBe(
          "Slippage: NOT NAMED (the gateway's default applies: [trading] default_slippage_pct)",
        )
      }
    })

    it('has no words for a token given by name: whoever resolves it picks the contract', () => {
      for (const change of [
        { tokenIn: 'USDC' },
        { tokenOut: 'USDC' },
        { tokenOut: 'usdc.e' },
        { tokenIn: '0x1234' },
        { tokenOut: `${OUT}00` },
        { tokenIn: ` ${IN}` },
        { tokenOut: '' },
      ])
        expect(
          describeRequest('trading.swap', { ...swap, ...change }, null),
          JSON.stringify(change),
        ).toEqual({ ok: false, reason: 'unsupported' })
    })

    it('says whose money it spends: one wallet, several, every one, or none named', () => {
      const from = (wallets: unknown) => {
        const described = describeRequest('trading.swap', { ...swap, wallets }, null)
        return described.ok ? described.lines.filter((l) => /^From|^ {2}0x/.test(l)) : null
      }
      const B = `0x${'d4'.repeat(20)}`
      expect(from([A, B])).toEqual(['From 2 wallets, each selling this:', `  ${A}`, `  ${B}`])
      expect(from('all')).toEqual(['From: EVERY wallet, each selling this'])
      expect(from(undefined)).toEqual([
        'From: no wallet is named (the gateway uses its primary wallet)',
      ])
      expect(from([])).toBeNull()
      expect(from(['main'])).toBeNull()
      // `wallets` wins as on the gateway; a `wallet` beside it is not hidden.
      const both = describeRequest('trading.swap', { ...swap, wallets: null, wallet: B }, null)
      expect(both.ok && both.lines).toContain(
        'From: no wallet is named (the gateway uses its primary wallet)',
      )
      expect(both.ok && both.lines).toContain(`wallet = "${B}"`)
    })

    it('shows an initiator that is not the person as something else in the request', () => {
      const described = describeRequest('trading.swap', { ...swap, initiator: 'agent' }, null)
      expect(described.ok && described.lines).toContain('initiator = "agent"')
    })

    it.each([
      ['two sizes', { amountPct: 50 }],
      ['no size', { amountIn: undefined }],
      ['a size that is not a plain decimal', { amountIn: '1e3' }],
      ['a least amount that is not base units', { minOutRaw: '12.5' }],
      ['a quoted amount that is not base units', { expectedOutRaw: -1 }],
      ['no chain', { chainId: 'base' }],
      ['a token that is not text', { tokenOut: 7 }],
      ['a slippage that is not a number', { slippagePct: '1' }],
    ])('has no words for %s', (_name, change) => {
      expect(describeRequest('trading.swap', { ...swap, ...change }, null)).toEqual({
        ok: false,
        reason: 'unsupported',
      })
    })
  })
})
