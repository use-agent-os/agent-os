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

  describe('a send', () => {
    const A = `0x${'a1'.repeat(20)}`
    const T = `0x${'b2'.repeat(20)}`
    const R1 = `0x${'C3'.repeat(20)}`
    const R2 = `0x${'d4'.repeat(20)}`
    const send = {
      chainId: 8453,
      wallet: A,
      token: T,
      recipients: [
        { to: R1, amount: '10' },
        { to: R2, amountUsd: 25 },
      ],
      initiator: 'manual',
    }

    it('names the token, the wallet and every address whole with what it gets', () => {
      expect(describeRequest('trading.send', send, null)).toEqual({
        ok: true,
        reason: 'send tokens on chain 8453, shown before this',
        lines: [
          'Send on chain 8453',
          `Token: token ${T}`,
          `From wallet: ${A}`,
          `To ${R1.toLowerCase()}: 10`,
          `To ${R2}: $25 worth`,
        ],
      })
    })

    it('reads the one-address form, and a list wins over it as on the gateway', () => {
      const { recipients: _list, ...rest } = send
      void _list
      const one = describeRequest('trading.send', { ...rest, to: R1, amount: '1.5' }, null)
      expect(one.ok && one.lines).toContain(`To ${R1.toLowerCase()}: 1.5`)
      const both = describeRequest('trading.send', { ...send, to: A, amount: '999' }, null)
      expect(both.ok && both.lines).not.toContain(`To ${A}: 999`)
      expect(both.ok && both.lines).toContain(`to = "${A}"`)
    })

    it.each([
      ['a recipient that is not an address', { recipients: [{ to: 'vitalik.eth', amount: '1' }] }],
      ['a recipient with both sizes', { recipients: [{ to: R1, amount: '1', amountUsd: 2 }] }],
      ['a recipient with no size', { recipients: [{ to: R1 }] }],
      ['a recipient with a field of its own', { recipients: [{ to: R1, amount: '1', memo: 'x' }] }],
      ['an amount that is not a plain decimal', { recipients: [{ to: R1, amount: '1e18' }] }],
      ['no recipient', { recipients: [] }],
      [
        'more recipients than fit',
        { recipients: Array.from({ length: 21 }, () => ({ to: R1, amount: '1' })) },
      ],
      ['a wallet that is not an address', { wallet: 'main' }],
      ['no chain', { chainId: undefined }],
    ])('has no words for %s', (_name, change) => {
      expect(describeRequest('trading.send', { ...send, ...change }, null)).toEqual({
        ok: false,
        reason: 'unsupported',
      })
    })
  })

  describe('a bridge, a revoke, a hidden token', () => {
    const A = `0x${'a1'.repeat(20)}`
    const T = `0x${'b2'.repeat(20)}`
    const S = `0x${'e5'.repeat(20)}`

    it('says what leaves, where to, and that the request names no least amount', () => {
      const bridge = {
        chainId: 8453,
        toChainId: 4663,
        token: T,
        amount: '100',
        wallet: A,
        initiator: 'manual',
      }
      expect(describeRequest('trading.bridge.create', bridge, null)).toEqual({
        ok: true,
        reason: 'bridge from chain 8453 to chain 4663, shown before this',
        lines: [
          'Bridge from chain 8453 to chain 4663',
          `Send: 100 of token ${T}`,
          `From wallet: ${A}`,
          'Arrives: the same asset in the same wallet on the other chain',
          'Least that arrives: NOT NAMED (the gateway prices the bridge when it sends)',
        ],
      })
      for (const change of [{ toChainId: 'robinhood' }, { amountPct: 50 }, { amount: '1e3' }]) {
        expect(describeRequest('trading.bridge.create', { ...bridge, ...change }, null)).toEqual({
          ok: false,
          reason: 'unsupported',
        })
      }
      // The gateway also takes `toChain`; there are no words for it, so it is shown as rows.
      const { toChainId: _to, ...named } = bridge
      void _to
      expect(
        describeRequest('trading.bridge.create', { ...named, toChain: 'robinhood' }, null),
      ).toEqual({ ok: false, reason: 'unsupported' })
    })

    it('names the spender and the token of a revoke', () => {
      const revoke = { chainId: 8453, wallet: A, token: T, spender: S, initiator: 'manual' }
      expect(describeRequest('trading.allowances.revoke', revoke, null)).toEqual({
        ok: true,
        reason: 'revoke a spending approval on chain 8453',
        lines: [
          'Revoke on chain 8453: set to zero what a spender may take',
          `Spender: ${S}`,
          `Of: token ${T}`,
          `From wallet: ${A}`,
        ],
      })
      expect(
        describeRequest('trading.allowances.revoke', { ...revoke, spender: 'x' }, null),
      ).toEqual({ ok: false, reason: 'unsupported' })
    })

    it('says whether a token is hidden or shown, and that no money moves', () => {
      const hide = describeRequest('trading.tokens.hide', { chainId: 8453, address: T }, null)
      expect(hide.ok && hide.lines).toEqual([
        `Hide token ${T} on chain 8453 in the portfolio.`,
        'No money moves.',
      ])
      const show = describeRequest(
        'trading.tokens.hide',
        { chainId: 8453, address: T, hidden: false },
        null,
      )
      expect(show.ok && show.lines[0]).toBe(`Show token ${T} on chain 8453 in the portfolio.`)
      expect(
        describeRequest('trading.tokens.hide', { chainId: 8453, address: T, hidden: 'no' }, null),
      ).toEqual({ ok: false, reason: 'unsupported' })
    })
  })
})
