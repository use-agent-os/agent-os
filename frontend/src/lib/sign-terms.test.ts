import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { describeRequest, isApproval, SECRET_PARAM_NAMES } from './sign-terms'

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
        'Receive at least: NOT NAMED (only the slippage limit holds the price)',
      )
      expect(lines).toContain('Slippage: up to 1.5%')
      expect(lines).toContain('Note: "rent"')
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
