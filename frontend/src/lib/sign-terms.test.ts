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

  describe('standing orders set up by the person', () => {
    const A = `0x${'a1'.repeat(20)}`
    const T = `0x${'b2'.repeat(20)}`
    const lines = (method: string, params: Record<string, unknown>) => {
      const described = describeRequest(method, params, null)
      return described.ok ? described.lines : null
    }

    it('a recurring buy: each run, how often, where it ends, and the price guard or its absence', () => {
      const dca = {
        chainId: 8453,
        token: T,
        usdPerRun: 50,
        everySeconds: 86400,
        runsMax: 10,
        wallet: A,
        initiator: 'manual',
      }
      expect(lines('trading.dca.create', dca)).toEqual([
        'Start a recurring buy on chain 8453',
        `Buy: token ${T}`,
        "Pay with: not named (the gateway's default)",
        'Each run: $50',
        'Every: 86400 s (1 day)',
        'Total cap: NONE (only the run limit ends it)',
        'Run limit: 10',
        'Price guard: NONE (buys at any price)',
        'First buy: at once',
        `From wallet: ${A}`,
      ])
      const guarded = lines('trading.dca.create', {
        ...dca,
        capUsd: 500,
        maxPriceUsd: 0.02,
        startNow: false,
        name: 'Weekly',
      })
      expect(guarded).toContain('Total cap: $500')
      expect(guarded).toContain('Only below: $0.02')
      expect(guarded).toContain('First buy: after one interval')
      expect(guarded).toContain('Name: "Weekly"')
      for (const change of [
        { runsMax: undefined },
        { runsMax: 2.5 },
        { usdPerRun: '50' },
        { everySeconds: 0 },
        { startNow: 'no' },
        { wallet: 'main' },
      ])
        expect(lines('trading.dca.create', { ...dca, ...change })).toBeNull()
    })

    it('a trigger: when it fires and what it then does', () => {
      const base = { chainId: 8453, token: T, wallet: A, initiator: 'manual' }
      expect(
        lines('trading.trigger.create', {
          ...base,
          kind: 'sell',
          direction: 'trail',
          trailPct: 8,
          amountPct: 50,
        }),
      ).toEqual([
        'Arm a price trigger on chain 8453',
        `When: the price of token ${T} falls 8% from its highest price since this is armed`,
        'Then: SELL 50% of the balance of it',
        "Sell for: not named (the gateway's default)",
        `From wallet: ${A}`,
        'Valid: until it fires or is stopped',
      ])
      const buy = lines('trading.trigger.create', {
        ...base,
        kind: 'buy',
        direction: 'below',
        price: '-10%',
        amountUsd: 25,
        validForSeconds: 3600,
      })
      expect(buy).toContain(
        `When: the price of token ${T} falls to or below -10% from the price when this arrives`,
      )
      expect(buy).toContain('Then: BUY $25 worth of it')
      expect(buy).toContain('Valid for: 3600 s (1 hour)')
      const alert = lines('trading.trigger.create', {
        ...base,
        kind: 'alert',
        direction: 'above',
        price: 4000,
      })
      expect(alert).toContain(`When: the price of token ${T} rises to or above $4,000`)
      expect(alert).toContain('Then: only notify (no order is sent)')
      for (const bad of [
        { kind: 'buy', direction: 'trail', trailPct: 5, amountUsd: 5 },
        { kind: 'buy', direction: 'below', price: '1', amountPct: 50 },
        { kind: 'sell', direction: 'below', price: '1' },
        { kind: 'sell', direction: 'below', price: '1', amountPct: 50, amountUsd: 5 },
        { kind: 'sell', direction: 'below', price: 'cheap', amountPct: 50 },
        { kind: 'sell', direction: 'below', price: '1', trailPct: 5, amountPct: 50 },
        { kind: 'alert', direction: 'above', price: '1', amountUsd: 5 },
        { kind: 'short', direction: 'above', price: '1' },
        { kind: 'sell', direction: 'sideways', price: '1', amountPct: 50 },
      ])
        expect(lines('trading.trigger.create', { ...base, ...bad })).toBeNull()
    })

    it('a bracket: both lines, and what is sold', () => {
      const bracket = {
        chainId: 8453,
        token: T,
        takeProfit: '+20%',
        stopLoss: '0.95',
        amountPct: 100,
        wallet: A,
        initiator: 'manual',
      }
      expect(lines('trading.bracket.create', bracket)).toEqual([
        `Arm a bracket on chain 8453 for token ${T}`,
        'Take profit: at or above +20% from the price when this arrives',
        'Stop loss: at or below $0.95',
        'Whichever fires first cancels the other.',
        'Then: SELL 100% of the balance',
        "Sell for: not named (the gateway's default)",
        `From wallet: ${A}`,
        'Valid: until it fires or is stopped',
      ])
      const { stopLoss: _stop, amountPct: _size, ...open } = bracket
      void _stop
      void _size
      const trailing = lines('trading.bracket.create', { ...open, trailPct: 10 })
      expect(trailing).toContain(
        'Stop loss: trailing, 10% below the highest price since this is armed',
      )
      expect(trailing).toContain('Then: SELL (no size is named: the gateway uses its default)')
      expect(lines('trading.bracket.create', { ...bracket, trailPct: 10 })).toBeNull()
      expect(lines('trading.bracket.create', open)).toBeNull()
      expect(lines('trading.bracket.create', { ...bracket, kind: 'alert' })).toBeNull()
      expect(lines('trading.bracket.create', { ...bracket, takeProfit: 'moon' })).toBeNull()
    })

    it('acting now names the order, and for a bracket the leg', () => {
      expect(lines('trading.dca.run', { mandateId: 'dca_1' })).toEqual([
        'Run the recurring buy dca_1 now: one buy, at its terms.',
      ])
      expect(lines('trading.trigger.fire', { triggerId: 'trg_1', wait: true })).toEqual([
        'Fire the trigger trg_1 now, whatever the price is.',
        'Also in the request:',
        'wait = true',
      ])
      expect(lines('trading.bracket.fire', { bracketId: 'brk_1', leg: 'sl' })).toEqual([
        'Fire the stop-loss leg of the bracket brk_1 now, whatever the price is.',
      ])
      expect(lines('trading.bracket.fire', { bracketId: 'brk_1' })).toEqual([
        'Fire the nearest leg of the bracket brk_1 now, whatever the price is.',
      ])
      expect(lines('trading.bracket.fire', { bracketId: 'brk_1', leg: 'both' })).toBeNull()
    })

    it('a liquidity write names the position and says that it only creates an order', () => {
      const waits = 'This creates an order. Nothing moves until that order is approved.'
      expect(
        lines('trading.lp.collect', { chainId: 8453, tokenId: '77', initiator: 'manual' }),
      ).toEqual(['Collect the fees of the liquidity position #77 on chain 8453', waits])
      expect(lines('trading.lp.remove', { chainId: 8453, tokenId: '#77' })).toEqual([
        'Remove all of the liquidity position #77 on chain 8453',
        waits,
      ])
      expect(
        lines('trading.lp.remove', { chainId: 8453, tokenId: 77, pct: 25, slippagePct: 1 }),
      ).toEqual([
        'Remove 25% of the liquidity position #77 on chain 8453',
        'Slippage: up to 1%',
        waits,
      ])
      for (const bad of [{ tokenId: 'abc' }, { tokenId: '0' }, { tokenId: '77', pct: 150 }])
        expect(lines('trading.lp.remove', { chainId: 8453, ...bad })).toBeNull()
      expect(lines('trading.lp.collect', { tokenId: '77' })).toBeNull()
    })

    it('a vault request says what it does; the password is never part of it', () => {
      expect(lines('wallet.setup', { unlockMode: 'manual' })).toEqual([
        'Create the wallet vault on this gateway, under the password sent with this.',
        'Unlock mode: manual (the password is asked again after each gateway start)',
      ])
      expect(lines('wallet.setup', {})?.[1]).toBe(
        "Unlock mode: not named (the gateway's own setting decides)",
      )
      expect(lines('wallet.setUnlockMode', { mode: 'auto' })).toEqual([
        'Change how the wallet vault unlocks.',
        'Unlock mode: auto (the gateway keeps the password on its disk and unlocks by itself)',
      ])
      expect(lines('wallet.setUnlockMode', {})).toBeNull()
      expect(lines('wallet.setup', { unlockMode: 'sometimes' })).toBeNull()
      expect(lines('wallet.changePassword', {})).toEqual([
        'Change the password of the wallet vault.',
        'Every wallet in it is encrypted again under the new password.',
      ])
    })

    it('creating, importing, renaming and choosing the primary wallet', () => {
      const kept = 'The keys are kept on this gateway. No money moves.'
      expect(lines('wallet.create', { label: '' })).toEqual([
        'Create one new wallet in the vault.',
        kept,
      ])
      expect(lines('wallet.createBatch', { count: 3, label: 'Bot' })).toEqual([
        'Create 3 new wallets in the vault.',
        'Name: "Bot"',
        kept,
      ])
      expect(lines('wallet.createBatch', { count: 0 })).toBeNull()
      expect(lines('wallet.import', { label: 'In' })).toEqual([
        'Import one wallet into the vault, from the key sent with this.',
        'Name: "In"',
        kept,
      ])
      expect(lines('wallet.importBatch', {})).toEqual([
        'Import wallets into the vault, from the private keys sent with this.',
        kept,
      ])
      expect(lines('wallet.rename', { address: A, label: 'Cold' })).toEqual([
        `Rename wallet ${A}`,
        'New name: "Cold"',
        'No money moves.',
      ])
      expect(lines('wallet.rename', { address: 'Main', label: 'Cold' })).toBeNull()
      expect(lines('wallet.setPrimary', { address: A })).toEqual([
        `Make wallet ${A} the primary wallet.`,
        'A request that names no wallet uses the primary one.',
      ])
    })

    it('a removal names every wallet whole, in capitals', () => {
      expect(lines('wallet.remove', { address: A })).toEqual([
        'REMOVE one wallet from the vault:',
        A,
        'Its key is deleted from this gateway. Without a backup of the key, what that wallet holds cannot be moved again.',
      ])
      const both = lines('wallet.removeBatch', { addresses: [A, T] })
      expect(both?.slice(0, 3)).toEqual(['REMOVE 2 wallets from the vault:', A, T])
      expect(lines('wallet.removeBatch', { addresses: [] })).toBeNull()
      expect(lines('wallet.removeBatch', { addresses: [A, 'Main'] })).toBeNull()
      expect(lines('wallet.remove', {})).toBeNull()
    })

    it('a deposit names the token, the size, the range and the wallet', () => {
      const waits = 'This creates an order. Nothing moves until that order is approved.'
      const add = { chainId: 8453, token: T, usd: 100, range: 'pct:15', wallet: A }
      expect(lines('trading.lp.add', { ...add, feePct: '0.3%', initiator: 'manual' })).toEqual([
        'Open a liquidity position on chain 8453',
        `Token: token ${T}`,
        "Paired with: not named (the gateway's default)",
        'Fee tier: 0.3% (as written)',
        'Deposit: about $100 in total, across both tokens',
        'Range: 15% either side of the price when it is sent',
        `From wallet: ${A}`,
        waits,
      ])
      const open = lines('trading.lp.add', { ...add, range: undefined, quote: A })
      expect(open).toContain(`Paired with: token ${A}`)
      expect(open).toContain('Fee tier: not named (the gateway picks the pool)')
      expect(open).toContain(
        "Range: not named (the gateway's default: 20% either side of the price)",
      )
      expect(lines('trading.lp.add', { ...add, range: 'above:30' })).toContain(
        'Range: from just above the price, up 30% (the deposit is all the token)',
      )
      expect(lines('trading.lp.add', { ...add, range: 'mcap:2M-10M' })).toContain(
        'Range: mcap:2M-10M (as written)',
      )
      expect(
        lines('trading.lp.add', { chainId: 8453, toPosition: '77', usd: 250, wallet: A }),
      ).toEqual([
        'Add to the liquidity position #77 on chain 8453',
        'Deposit: about $250 in total, across both tokens',
        `From wallet: ${A}`,
        waits,
      ])
      // A symbol, no size, or no target: shown value by value instead.
      expect(lines('trading.lp.add', { ...add, token: 'DEGEN' })).toBeNull()
      expect(lines('trading.lp.add', { ...add, usd: undefined })).toBeNull()
      expect(lines('trading.lp.add', { chainId: 8453, usd: 100, wallet: A })).toBeNull()
      expect(lines('trading.lp.add', { ...add, amountBase: '1e5' })).toBeNull()
    })
  })
})
