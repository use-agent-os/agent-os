import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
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
    secretsHash: 'cd'.repeat(32),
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

/** An approval of `legs`, asked for by the first leg's id (given one when it has none). */
const ordersRequest = (given: unknown[]) => {
  const legs = given.map((leg, i) =>
    leg && typeof leg === 'object' ? { orderId: `o${i + 1}`, ...leg } : leg,
  )
  const orderId = (legs[0] as { orderId?: string } | undefined)?.orderId ?? 'o1'
  return approval('trading.orders.approve', JSON.stringify({ v: 1, legs }), { orderId })
}
const orders = (legs: unknown[]) => terms(ordersRequest(legs))

describe('describeSignRequest', () => {
  it('spells out every term of an order from the text its digest hashes', () => {
    const { reason, lines } = terms(approval('trading.orders.approve', ORDER, { orderId: 'ord_1' }))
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

  it('names the spender of a revoke', () => {
    const revoke = orders([
      { kind: 'revoke', chainId: 1, wallet: WALLET, tokenIn: USDC, recipient: OTHER },
    ])
    expect(revoke.lines).toContain(`Spender losing its allowance: ${OTHER}`)
  })

  const BRIDGE_PLAN = {
    kind: 'bridge',
    via: 'agentos',
    source: 'relay',
    route: {
      asset: 'USD',
      originChainId: 8453,
      destinationChainId: 4663,
      tokenIn: { address: USDC, symbol: 'USDC', decimals: 6 },
      tokenOut: { address: OTHER, symbol: 'USDG', decimals: 6 },
    },
    amountRaw: '25000000',
    quote: { routes: ['x'.repeat(4000)] },
    approved: { source: 'relay', expectedOutRaw: '24900000', minOutRaw: '24650000' },
    execution: {},
    fill: { status: null },
  }

  it('says where a bridge arrives in words, however long its plan', () => {
    const bridge = orders([{ ...SWAP, kind: 'bridge', plan: BRIDGE_PLAN }])
    expect(bridge.lines).toEqual(
      expect.arrayContaining([
        'Arrives on chain: 4663',
        `Arrives as: ${OTHER}`,
        'Arrives at least: 24650000 base units (expected 24900000)',
        'Bridge: relay via agentos',
      ]),
    )
    // In a batch the bridge leg carries the same lines under its own.
    const batch = orders([SWAP, { ...SWAP, orderId: 'ord_2', kind: 'bridge', plan: BRIDGE_PLAN }])
    expect(batch.lines).toContain('   Arrives on chain: 4663')
    expect(batch.lines).toContain(`   Arrives as: ${OTHER}`)
  })

  it('does not approve a bridge whose floor it cannot read', () => {
    const refused = (approved: unknown) =>
      describeSignRequest(
        ordersRequest([{ ...SWAP, kind: 'bridge', plan: { ...BRIDGE_PLAN, approved } }]),
      )
    const approved = BRIDGE_PLAN.approved
    for (const bad of [
      24650000,
      null,
      undefined,
      '',
      '24650000.5',
      '-1',
      '0x10',
      ['1'],
      { a: 1 },
    ]) {
      expect(refused({ ...approved, minOutRaw: bad }).ok, `min ${String(bad)}`).toBe(false)
      expect(refused({ ...approved, expectedOutRaw: bad }).ok, `expected ${String(bad)}`).toBe(
        false,
      )
    }
    expect(refused(approved).ok).toBe(true)
  })

  it('does not approve a plan it cannot show whole', () => {
    const refused = (leg: unknown, more: unknown[] = []) =>
      describeSignRequest(ordersRequest([...more, leg]))
    // A bridge plan with a field nobody reads here, or not of a bridge's shape.
    for (const plan of [
      { ...BRIDGE_PLAN, lastField: 'HIDDEN-RECIPIENT' },
      { ...BRIDGE_PLAN, route: { ...BRIDGE_PLAN.route, recipient: OTHER } },
      { toChainId: 10, to: OTHER },
    ]) {
      const leg = { ...SWAP, kind: 'bridge', plan }
      expect(refused(leg)).toEqual({ ok: false, reason: 'unsupported' })
      expect(refused({ ...leg, orderId: 'ord_2' }, [SWAP])).toEqual({
        ok: false,
        reason: 'unsupported',
      })
    }
    // A liquidity plan is worded field by field: one that is not of its shape is refused.
    const lp = { ...SWAP, kind: 'lp_add', plan: { tokenId: '7', lastField: 'x' } }
    expect(refused(lp)).toEqual({ ok: false, reason: 'unsupported' })
    // Any other plan is printed as it is, and refused when that does not fit.
    const other = { ...SWAP, kind: 'stake', plan: { tokenId: '7', lastField: 'x' } }
    expect(orders([other]).lines).toContain('Plan: {"tokenId":"7","lastField":"x"}')
    expect(refused({ ...other, plan: { pad: 'p'.repeat(1700), lastField: 'x' } })).toEqual({
      ok: false,
      reason: 'unsupported',
    })
    // A note is not a term: it is the one thing shown shortened.
    const noted = orders([{ ...SWAP, note: 'n'.repeat(500) }])
    expect(noted.lines.find((line) => line.startsWith('Note: '))).toContain('(260 more)')
  })

  it('approves only its subject and the digest: no param nobody is shown', () => {
    const good = approval('trading.orders.approve', ORDER, { orderId: 'ord_1' })
    const extra = input({
      method: 'trading.orders.approve',
      canonical: ORDER,
      params: { orderId: 'ord_1', approvalDigest: sha(ORDER), somethingElse: true },
    })
    expect(describeSignRequest(good).ok).toBe(true)
    expect(describeSignRequest(extra)).toEqual({ ok: false, reason: 'unsupported' })
    // Terms of another order than the one asked about are not shown as its own.
    expect(
      describeSignRequest(approval('trading.orders.approve', ORDER, { orderId: 'ord_2' })),
    ).toEqual({ ok: false, reason: 'mismatch' })
    expect(
      describeSignRequest(approval('trading.dca.approve', MANDATE, { mandateId: 'dca_2' })),
    ).toEqual({ ok: false, reason: 'mismatch' })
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
        'slippage 0.5%, at least 9900000000000000 through uniswap proposed by agent',
    )
    // One source for every leg is said once, above them, with the earliest close.
    const agent = orders([SWAP, { ...SWAP, orderId: 'ord_2', expiresAt: 1_800_000_000 }])
    expect(agent.lines.slice(0, 3)).toEqual([
      'Approve 2 orders, all at once (worth about $50):',
      'Proposed by: agent',
      'Approval open until: 2027-01-15T08:00:00Z',
    ])
    expect(agent.lines[3]).not.toContain('proposed by')
  })

  it('does not approve a batch too long to show, or legs that are not legs', () => {
    const refused = (legs: unknown[]) =>
      describeSignRequest(
        approval('trading.orders.approve', JSON.stringify({ v: 1, legs }), { orderId: 'ord_1' }),
      )
    // Too long to show is not "changed since you saw it": nothing is wrong with it.
    expect(refused(Array.from({ length: 9 }, () => SWAP))).toEqual({
      ok: false,
      reason: 'unsupported',
    })
    expect(refused([])).toEqual({ ok: false, reason: 'mismatch' })
    expect(refused([SWAP, 'x'])).toEqual({ ok: false, reason: 'mismatch' })
    expect(orders(Array.from({ length: 8 }, () => SWAP)).lines).toHaveLength(10)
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
      ['group_id', 'b1'],
    ]
    const trigger = JSON.stringify({ v: 1, kind: 'trigger', rows: [row('stop_loss', 1800)] })
    const one = terms(approval('trading.trigger.approve', trigger, { triggerId: 't_stop_loss' }))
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

  it('prints a price to its last digit: two lines that differ never read the same', () => {
    const row = (leg: string, price: number) => [
      ['trigger_id', `t_${leg}`],
      ['kind', leg],
      ['wallet', WALLET],
      ['chain_id', 8453],
      ['token', WETH],
      ['quote', USDC],
      ['price_usd', price],
      ['amount_pct', 99.99999999],
      ['slippage_pct', 0.50000001],
      ['group_id', 'b1'],
    ]
    const bracket = JSON.stringify({
      v: 1,
      kind: 'trigger',
      rows: [row('take_profit', 0.0149), row('stop_loss', 0.0051)],
    })
    const two = terms(approval('trading.bracket.approve', bracket, { bracketId: 'b1' }))
    expect(two.reason).toBe(
      'approve the bracket at $0.0149 and at $0.0051, 99.99999999% of the holding on chain 8453 shown before this',
    )
    expect(two.lines).toContain('Fires: at $0.0149')
    expect(two.lines).toContain('Fires: at $0.0051')
    expect(two.lines).toContain('Size: 99.99999999% of the holding')
    expect(two.lines).toContain('Slippage: up to 0.50000001%')

    const guarded = MANDATE.replace(
      '["usd_per_run",10],',
      '["usd_per_run",0.004],["max_price_usd",0.00001234],',
    )
    const dca = terms(approval('trading.dca.approve', guarded, { mandateId: 'dca_1' }))
    expect(dca.lines).toContain('Each run: $0.004')
    expect(dca.lines).toContain('Only below a price of: $0.00001234')
    expect(dca.reason).toContain('recurring buy of $0.004 per run')

    const { lines } = terms(
      input({
        method: 'trading.dca.update',
        params: { mandateId: 'dca_1', usdPerRun: 0.1 + 0.2, maxPriceUsd: 1e-7, capUsd: 1e21 },
      }),
    )
    // No exponent and no rounding: the shortest decimal that is exactly this number.
    expect(lines).toContain('Each run: $0.30000000000000004')
    expect(lines).toContain('Only below: $0.0000001')
    expect(lines).toContain('Total cap: $1,000,000,000,000,000,000,000')
  })

  describe('a liquidity order, from the approval text the engine writes', () => {
    // Produced by the engine and held to it by
    // tests/test_trading/test_lp_approval_terms.py: not written by hand.
    const engine = (name: string): string =>
      readFileSync(
        resolve(__dirname, '../../../tests/fixtures/lp_approvals', `${name}.json`),
        'utf8',
      ).trim()
    type Leg = Record<string, unknown> & { orderId: string; plan: Record<string, unknown> }
    const leg = (name: string): Leg => (JSON.parse(engine(name)) as { legs: Leg[] }).legs[0]!
    const says = (canonical: string) => {
      const id = (JSON.parse(canonical) as { legs: Leg[] }).legs[0]!.orderId
      return describeSignRequest(approval('trading.orders.approve', canonical, { orderId: id }))
    }
    const one = (changed: Leg) => says(JSON.stringify({ legs: [changed], v: 1 }))
    const T0 = '0x4200000000000000000000000000000000000006'
    const T1 = '0x833589fcd6edb6e08f4c7c32d4f71b54bda02913'

    it('a new position: the pool, the range, the most spent and every allowance', () => {
      const add = says(engine('add'))
      expect(add.ok).toBe(true)
      if (!add.ok) return
      expect(add.lines.slice(9)).toEqual([
        'Liquidity: OPEN a new position',
        `Pool token 0: ${T0}`,
        `Pool token 1: ${T1}`,
        'Pool fee: 500 (0.05%), tick spacing 10',
        'Pool hook: none',
        'Pool id: 0x90333bb05c258fe0dddb2840ef66f1a05165aa7dac6815d24e807cc6ebd943a0',
        'Range: ticks -201370 to -199350, price 1,799.0749566441466 to 2,201.7720656042325 as the gateway worked it out (asked as pct:10)',
        `Range prices are: how much of ${T1} one whole ${T0} costs`,
        `Spend at most: 24055344800029127 base units of ${T0} (expected 23817173069335769)`,
        `Spend at most: 52889309 base units of ${T1} (expected 52365652)`,
        `Allowance granted: 24055344800029127 base units of ${T0} to Permit2`,
        `Allowance granted: 24055344800029127 base units of ${T0}, through Permit2, to the position manager`,
        `Allowance granted: 52889309 base units of ${T1} to Permit2`,
        `Allowance granted: 52889309 base units of ${T1}, through Permit2, to the position manager`,
        'Position manager: 0x7c5f5a4bbd8fd63184577525326123b519429bdc',
      ])
      // A liquidity order has no "pay with" and "receive" of its own.
      expect(add.lines.some((line) => line.startsWith('Pay with'))).toBe(false)
      expect(add.lines).toContain('Slippage: up to 1%')
    })

    it('adding to, taking from, closing and collecting name the position', () => {
      const first = (name: string) => {
        const said = says(engine(name))
        expect(said.ok, name).toBe(true)
        return said.ok ? said.lines : []
      }
      expect(first('top_up')).toContain('Liquidity: ADD to the position #7001')
      expect(first('top_up')).toContain(
        'Range: ticks -201320 to -199320, price 1,808.092405398926 to 2,208.3869684547626 as the gateway worked it out (asked as position:7001)',
      )
      expect(first('top_up')).toContain(`Range prices are: how much of ${T1} one whole ${T0} costs`)
      const remove = first('remove')
      expect(remove).toContain('Liquidity: REMOVE 50% of the position #7001')
      expect(remove).toContain(
        `Receive at least: 53504842124272281 base units of ${T0} (expected 55045295075022507)`,
      )
      expect(remove.some((line) => line.startsWith('Allowance granted'))).toBe(false)
      expect(first('burn')).toContain('Liquidity: REMOVE ALL of the position #7001 and close it')
      const collect = first('collect')
      expect(collect).toContain('Liquidity: COLLECT the fees of the position #7001')
      expect(collect).toContain(
        `Receive at least: 0 base units of ${T0} (expected 1000000000000000)`,
      )
      expect(collect).toContain('Slippage: not set')
    })

    it('calls out a hook, a failed simulation and a warning', () => {
      const add = leg('add')
      const pool = add.plan.pool as Record<string, unknown>
      const key = pool.poolKey as Record<string, unknown>
      const hooked = one({
        ...add,
        plan: {
          ...add.plan,
          pool: { ...pool, poolKey: { ...key, hooks: OTHER } },
          simulation: { gasUsed: 0, method: 'eth_simulateV1', ok: false, revert: 'SlippageCheck' },
          warnings: ['thin pool'],
        },
      })
      expect(hooked.ok).toBe(true)
      if (!hooked.ok) return
      expect(hooked.lines).toContain(
        `POOL HOOK, a contract that runs on every change to this pool: ${OTHER}`,
      )
      expect(hooked.lines).toContain('SIMULATION DID NOT PASS: SlippageCheck')
      expect(hooked.lines).toContain('Warning: thin pool')
    })

    it("calls the zero address in a pool the chain's own coin, wherever it is named", () => {
      const ZERO = `0x${'0'.repeat(40)}`
      const add = leg('add')
      const pool = add.plan.pool as Record<string, unknown>
      const key = pool.poolKey as Record<string, unknown>
      const native = one({
        ...add,
        plan: {
          ...add.plan,
          token: { ...(add.plan.token as object), address: ZERO },
          pool: { ...pool, poolKey: { ...key, currency0: ZERO } },
          approvals: [],
          oneSided: 'base',
        },
      })
      expect(native.ok).toBe(true)
      if (!native.ok) return
      const own = `the chain's own coin (${ZERO})`
      expect(native.lines).toContain(`Pool token 0: ${own}`)
      expect(native.lines.some((l) => l.startsWith('Spend at most: ') && l.includes(own))).toBe(
        true,
      )
      expect(native.lines).toContain(`One-sided: all in ${own}`)
      // A range with no prices worked out is still its ticks.
      const bare = one({
        ...add,
        plan: {
          ...add.plan,
          range: { ...(add.plan.range as object), priceLower: null, priceUpper: null },
        },
      })
      expect(bare.ok && bare.lines).toContain('Range: ticks -201370 to -199350 (asked as pct:10)')
      // With no prices there is nothing to say the unit of.
      expect(bare.ok && bare.lines.some((l) => l.startsWith('Range prices are'))).toBe(false)
    })

    it('says the full range in words, told from the ticks and not from what was asked', () => {
      const add = leg('add')
      const ranged = (range: object, more: object = {}) =>
        one({
          ...add,
          plan: { ...add.plan, range: { ...(add.plan.range as object), ...range }, ...more },
        })
      const of = (said: ReturnType<typeof one>) =>
        said.ok ? said.lines.filter((l) => l.trim().startsWith('Range')).map((l) => l.trim()) : null
      // Tick spacing 10: the widest usable ticks are -887270 and 887270.
      const prices = { priceLower: 2.9389568e-27, priceUpper: 3.4025678e50 }
      const full = { tickLower: -887270, tickUpper: 887270, ...prices }
      expect(of(ranged(full, { rangeSpec: 'full' }))).toEqual([
        'Range: THE FULL RANGE, every price (ticks -887270 to 887270, the widest this pool allows) (asked as full)',
      ])
      // Asked another way, or not said how: the ticks decide.
      expect(of(ranged(full))).toEqual([
        'Range: THE FULL RANGE, every price (ticks -887270 to 887270, the widest this pool allows) (asked as pct:10)',
      ])
      // One tick step short on either side is a range like any other, with
      // its prices and their unit, whatever the plan says was asked.
      for (const near of [
        { ...full, tickLower: -887260 },
        { ...full, tickUpper: 887260 },
      ]) {
        const said = of(ranged(near, { rangeSpec: 'full' }))
        expect(said).toHaveLength(2)
        expect(said![0]).toMatch(
          /^Range: ticks -?8872[67]0 to 8872[67]0, price .* \(asked as full\)$/,
        )
        expect(said![1]).toBe(`Range prices are: how much of ${T1} one whole ${T0} costs`)
      }
      // The raw last ticks are not on this pool's spacing: not the full range.
      expect(of(ranged({ ...full, tickLower: -887272, tickUpper: 887272 }))).toHaveLength(2)
      // A spacing wider than the last tick leaves no usable tick but 0: a
      // range of 0 to 0 is not every price.
      const none = of(
        one({
          ...add,
          plan: {
            ...add.plan,
            pool: {
              ...(add.plan.pool as Record<string, unknown>),
              poolKey: {
                ...((add.plan.pool as Record<string, unknown>).poolKey as object),
                tickSpacing: 1000000,
              },
            },
            range: { ...(add.plan.range as object), tickLower: 0, tickUpper: 0 },
          },
        }),
      )
      expect(none?.[0]).toMatch(/^Range: ticks 0 to 0, price /)
      // A price of another shape is still refused, full range or not.
      expect(ranged({ ...full, priceLower: 'low' }).ok).toBe(false)
    })

    it('refuses a plan it cannot word whole', () => {
      const add = leg('add')
      const remove = leg('remove')
      const plan = (changes: Record<string, unknown>, from: Leg = add): Leg => ({
        ...from,
        plan: { ...from.plan, ...changes },
      })
      const refused: [string, Leg][] = [
        ['a field nobody reads', plan({ recipient: OTHER })],
        ['a pool field nobody reads', plan({ pool: { ...(add.plan.pool as object), extra: 1 } })],
        ['another wallet in the plan', plan({ wallet: OTHER })],
        ['a plan for another chain', plan({ chain: { ...(add.plan.chain as object), id: 1 } })],
        ['a plan with no chain', plan({ chain: null })],
        ['a plan with another slippage', plan({ slippagePct: 49 })],
        ['a plan with no slippage under a leg that has one', plan({ slippagePct: null })],
        ['a leg with another slippage than its plan', { ...add, slippagePct: 0.1 }],
        ['a leg on another chain than its plan', { ...add, chainId: 10 }],
        [
          'a range price that is not a number',
          plan({ range: { ...(add.plan.range as object), priceLower: '1' } }),
        ],
        ['a plan of another op', plan({ op: 'remove' })],
        [
          "a token that is not the pool's",
          plan({ token: { ...(add.plan.token as object), address: OTHER } }),
        ],
        ['a bound that is not a whole amount', plan({ bounds: { base: '1.5', quote: '1' } })],
        ['a bound that is a number', plan({ bounds: { base: 5, quote: '1' } })],
        [
          'ticks that are not whole',
          plan({ range: { ...(add.plan.range as object), tickLower: -1.5 } }),
        ],
        [
          'an allowance step it does not know',
          plan({
            approvals: [
              { amountRaw: '1', needed: true, step: 'erc20->router', symbol: 'X', token: T0 },
            ],
          }),
        ],
        [
          'an allowance for another token',
          plan({
            approvals: [
              { amountRaw: '1', needed: true, step: 'erc20->permit2', symbol: 'X', token: OTHER },
            ],
          }),
        ],
        ['an allowance on a removal', plan({ approvals: add.plan.approvals }, remove)],
        ['a removal of more than all', plan({ pct: 150 }, remove)],
        ['a burn that is not 100%', plan({ burn: true }, remove)],
        ['no plan at all', { ...add, plan: null as unknown as Record<string, unknown> }],
        ['a plan that is text', { ...add, plan: 'add' as unknown as Record<string, unknown> }],
      ]
      for (const [why, changed] of refused)
        expect(one(changed), why).toEqual({ ok: false, reason: 'unsupported' })
    })

    it('words a liquidity leg inside a batch, and refuses a batch too long to read', () => {
      const collect = leg('collect')
      const mixed = JSON.stringify({ legs: [SWAP, { ...collect, wallet: collect.wallet }], v: 1 })
      const said = describeSignRequest(
        approval('trading.orders.approve', mixed, { orderId: 'ord_1' }),
      )
      expect(said.ok).toBe(true)
      if (!said.ok) return
      expect(said.lines).toContain('   Liquidity: COLLECT the fees of the position #7001')
      expect(said.lines.find((line) => line.startsWith('2. lp_collect'))).toMatch(
        /^2\. lp_collect to .* from .* on chain 8453 \(about \$4\) slippage not set through uniswap_v4$|^2\. lp_collect from /,
      )
      // Three liquidity legs are more lines than a confirmation shows.
      expect(says(engine('batch'))).toEqual({ ok: false, reason: 'unsupported' })
    })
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

  it('never signs a config as YAML text: nobody reads it, and it can turn devices off', () => {
    const off = 'auth:\n  mode: token\n  devices:\n    mode: "off"\n'
    for (const params of [
      { config_yaml: off },
      { config_yaml: off, baseline_yaml: 'auth:\n  mode: token\n' },
      { config: { a: 1 }, config_yaml: off },
      { config: { a: 1 }, baseline_yaml: off },
      { config_yaml: 'a: 1\n' },
    ]) {
      expect(describeSignRequest(input({ method: 'config.apply', params }))).toEqual({
        ok: false,
        reason: 'invalid',
      })
    }
    // The same edit as the settings that changed is read, and warned of.
    const signed = terms(
      input({ method: 'config.patch', params: { patches: { 'auth.devices.mode': 'off' } } }),
    )
    expect(signed.lines).toContain('auth.devices.mode = "off"')
    expect(signed.lines.at(-1)).toContain('THIS TURNS OFF PAIRED DEVICES')
  })

  it('reads a config patch in both shapes the gateway takes, and everything else in it', () => {
    const config = (params: unknown) => terms(input({ method: 'config.patch', params }))
    // Dot paths, alone or beside an empty merge patch: shown, and warned of.
    for (const params of [
      { patches: { 'auth.devices.mode': 'off' } },
      { patch: {}, patches: { 'auth.devices.mode': 'off' } },
    ]) {
      const off = config(params)
      expect(off.reason).toBe('turn OFF paired devices on your AgentOS gateway')
      expect(off.lines).toEqual([
        'Change these gateway settings:',
        'auth.devices.mode = "off"',
        '',
        expect.stringContaining('THIS TURNS OFF PAIRED DEVICES'),
      ])
    }
    for (const patches of [
      { auth: null },
      { 'auth.devices': { enabled: true } },
      { 'auth.devices': null },
    ]) {
      expect(config({ patches }).lines.at(-1)).toContain('THIS TURNS OFF PAIRED DEVICES')
    }
    const both = config({ patch: { gateway: { port: 1 } }, patches: { 'skills.filter': true } })
    expect(both.reason).toBe('change 2 gateway settings, shown before this')
    expect(both.lines).toEqual([
      'Change these gateway settings:',
      'gateway.port = 1',
      'skills.filter = true',
    ])
    expect(config({ patches: { 'auth.devices.mode': 'required' } }).lines.join()).not.toContain(
      'TURNS OFF',
    )
    // A key that is itself dotted is not printed like a path to the same place.
    expect(config({ patch: { 'a.b': 1 } }).lines[1]).toBe('["a.b"] = 1')
    expect(config({ patch: { a: { b: 1 } } }).lines[1]).toBe('a.b = 1')
    // Whatever else the params hold is signed too, so it is listed too.
    expect(config({ patch: { a: 1 }, baseHash: 'h1' }).lines).toEqual([
      'Change these gateway settings:',
      'a = 1',
      'Also in the request:',
      'baseHash = "h1"',
    ])
    expect(
      terms(input({ method: 'config.set', params: { path: 'a', value: 1, also: 2 } })).lines,
    ).toContain('also = 2')
    // Nothing to change, or a shape the gateway does not take: not signed.
    for (const params of [{ patch: {} }, { patches: {} }, {}, { patch: [1] }, { patches: 'x' }]) {
      expect(describeSignRequest(input({ method: 'config.patch', params }))).toEqual({
        ok: false,
        reason: 'unsupported',
      })
    }
  })

  it('words the approval of a change with its whole commit and digest', () => {
    const params = {
      ticketId: 't_7f3a',
      attempt: 2,
      commit: 'c'.repeat(40),
      approvalDigest: 'd'.repeat(64),
    }
    const method = 'work.change.approve'
    const { reason, lines } = terms(input({ method, params }))
    expect(reason).toBe('publish change 2 of the GitHub ticket t_7f3a')
    expect(lines[0]).toMatch(/^PUBLISH change 2 of the GitHub ticket t_7f3a: push its commit/)
    expect(lines[1]).toBe(`Commit: ${params.commit}`)
    expect(lines[2]).toContain(`Digest: ${params.approvalDigest}.`)
    // Whatever else is in the request is shown as well.
    const more = terms(input({ method, params: { ...params, note: 'and one more thing' } }))
    expect(more.lines.join('\n')).toContain('and one more thing')
    // Nothing is signed that names no whole commit, digest or ticket.
    for (const wrong of [
      { commit: 'c'.repeat(39) },
      { commit: null },
      { approvalDigest: 'd'.repeat(63) },
      { approvalDigest: null },
      { attempt: 0 },
      { ticketId: '' },
    ])
      expect(
        describeSignRequest(input({ method, params: { ...params, ...wrong } })).ok,
        JSON.stringify(wrong),
      ).toBe(false)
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
    expect(says.reason).toBe('resume the recurring buy dca\\u000a\\u202e_1')
    expect(says.lines).toEqual([
      'Resume the recurring buy dca\\u000a\\u202e_1: it buys again on its schedule.',
    ])
    // A term too long to show whole is not shown shortened: the request is not signed.
    expect(
      describeSignRequest(
        input({ method: 'trading.dca.resume', params: { mandateId: 'x'.repeat(81) } }),
      ),
    ).toEqual({ ok: false, reason: 'unsupported' })
    expect(
      describeSignRequest(
        input({ method: 'config.set', params: { path: 'agents.x', value: 'v'.repeat(337) } }),
      ),
    ).toEqual({ ok: false, reason: 'unsupported' })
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
      { ...raw, secretsHash: undefined },
      { ...raw, secretsHash: 'CD'.repeat(32) },
      { ...raw, secretsHash: 'cd' },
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
      // The renderer's commitment, passed through as it came.
      secretsHash: req.secretsHash,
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
