// The Trading page's safety rails: only reads reach the gateway, a read never
// asks the engine to go to the chain, explorer links come from fixed bases
// with validated hex, and untrusted names are cut to size.
import { readFileSync, readdirSync } from 'node:fs'
import path from 'node:path'
import { beforeEach, describe, expect, it } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { REQUIRED_METHODS } from '@/lib/required-methods'
import { TRADING_WRITES } from '@/views/trading/store'
import { read, TRADING_READ_METHODS, type TradingReadMethod } from './data'
import {
  addressUrl,
  BALANCE_MASK,
  clampSym,
  clampText,
  reloadBalancePrivacy,
  txUrl,
  useBalancePrivacy,
} from './safety'
import {
  ask,
  TRADING_TICKET_METHODS,
  TRADING_WRITE_METHODS,
  write,
  type TradingTicketMethod,
  type TradingWriteMethod,
} from './writes'

const FEATURE_DIR = 'src/web/features/trading'
const HASH = `0x${'ab'.repeat(32)}`
const ADDR = `0x${'1f'.repeat(20)}`

function featureSources(): { file: string; text: string }[] {
  return readdirSync(FEATURE_DIR, { withFileTypes: true })
    .filter((e) => e.isFile() && /\.tsx?$/.test(e.name) && !/\.test\.tsx?$/.test(e.name))
    .map((e) => path.join(FEATURE_DIR, e.name))
    .map((file) => ({ file, text: readFileSync(file, 'utf8') }))
}

describe('trading read guard', () => {
  it('lists only the reads checked against the gateway', () => {
    expect([...TRADING_READ_METHODS].sort()).toEqual(
      [
        'trading.approvals.list',
        'trading.bracket.list',
        'trading.chart',
        'trading.dca.list',
        'trading.history',
        'trading.lp.book',
        'trading.markets',
        'trading.orders.list',
        'trading.portfolio',
        'trading.status',
        'trading.trigger.list',
        'wallet.balances',
        'wallet.list',
        'wallet.status',
      ].sort(),
    )
  })

  it('refuses a method off the list without calling the gateway', async () => {
    const rpc = new FakeRpc().handle('trading.swap', {})
    for (const method of ['trading.swap', 'wallet.send', 'wallet.unlock', 'trading.sync']) {
      await expect(read(rpc, method as TradingReadMethod)).rejects.toThrow(/not a trading read/)
    }
    expect(rpc.calls).toEqual([])
  })

  it('strips the flags that would make a read go to the chain', async () => {
    const rpc = new FakeRpc().handle('wallet.balances', {}).handle('trading.lp.book', {})
    await read(rpc, 'trading.lp.book', { wallet: ADDR, refresh: true, checkRpc: true, full: true })
    expect(rpc.callsTo('trading.lp.book')).toEqual([{ wallet: ADDR }])
    await read(rpc, 'wallet.balances', { address: ADDR, refresh: true })
    expect(rpc.callsTo('wallet.balances')).toEqual([{ address: ADDR }])
  })

  it('never names a trading or wallet method outside the allow-list, nor passes refresh', () => {
    const allowed = new Set<string>([
      ...TRADING_READ_METHODS,
      ...TRADING_WRITE_METHODS,
      ...TRADING_TICKET_METHODS,
    ])
    const events =
      /^(trading\.(changed|order\.finished|approval\.requested|(dca|trigger|bracket)\.changed|trigger\.fired))$/
    // Engine error codes the page reads (an ambiguous symbol's candidates), not methods.
    const errorCodes = /^trading\.invalid$/
    const offenders: string[] = []
    for (const { file, text } of featureSources()) {
      for (const m of text.matchAll(/['"`]((?:trading|wallet)\.[a-zA-Z_.]+)['"`]/g)) {
        const name = m[1] as string
        if (!allowed.has(name) && !events.test(name) && !errorCodes.test(name))
          offenders.push(`${file}: ${name}`)
      }
      if (/refresh\s*:\s*true/.test(text)) offenders.push(`${file}: refresh: true`)
      // Every gateway call goes through read() or write(); nothing else touches the client.
      const doors = ['data.ts', 'writes.ts'].map((name) => path.join(FEATURE_DIR, name))
      if (!doors.includes(file) && /\brpc\.call\b|\.call\(\s*['"`]/.test(text))
        offenders.push(`${file}: direct rpc.call`)
      // Inside writes.ts the one call is write()'s, on the checked method.
      if (file === path.join(FEATURE_DIR, 'writes.ts')) {
        const calls = [...text.matchAll(/\.call\b/g)].length
        if (calls !== 1 || !/\brpc\.call<T>\(method, params\)/.test(text))
          offenders.push(`${file}: ${calls} gateway calls, expected only write()'s`)
      }
      // Inside data.ts the one call is read()'s, on the checked method and stripped params.
      if (file === path.join(FEATURE_DIR, 'data.ts')) {
        const calls = [...text.matchAll(/\.call\b/g)].length
        if (calls !== 1 || !/\brpc\.call<T>\(method, clean\)/.test(text))
          offenders.push(`${file}: ${calls} gateway calls, expected only read()'s`)
      }
    }
    expect(offenders).toEqual([])
  })
})

describe('trading write guard', () => {
  beforeEach(() => useDeviceGate.setState({ ...NO_DEVICE_GATE }))

  it('lists only what a paired browser may change here, each a write the engine knows', () => {
    expect([...TRADING_WRITE_METHODS]).toEqual(
      [
        'trading.allowances.revoke',
        'trading.bracket.approve',
        'trading.bracket.create',
        'trading.bracket.fire',
        'trading.bracket.pause',
        'trading.bracket.reject',
        'trading.bracket.resume',
        'trading.bracket.stop',
        'trading.bridge.create',
        'trading.dca.approve',
        'trading.dca.create',
        'trading.dca.pause',
        'trading.dca.reject',
        'trading.dca.resume',
        'trading.dca.run',
        'trading.dca.stop',
        'trading.dca.update',
        'trading.lp.add',
        'trading.lp.collect',
        'trading.lp.remove',
        'trading.orders.approve',
        'trading.orders.reject',
        'trading.send',
        'trading.swap',
        'trading.tokens.hide',
        'trading.trigger.approve',
        'trading.trigger.create',
        'trading.trigger.fire',
        'trading.trigger.pause',
        'trading.trigger.reject',
        'trading.trigger.resume',
        'trading.trigger.stop',
        'wallet.changePassword',
        'wallet.create',
        'wallet.createBatch',
        'wallet.export',
        'wallet.exportBatch',
        'wallet.import',
        'wallet.importBatch',
        'wallet.lock',
        'wallet.remove',
        'wallet.removeBatch',
        'wallet.rename',
        'wallet.setPrimary',
        'wallet.setUnlockMode',
        'wallet.setup',
        'wallet.unlock',
      ].sort(),
    )
    // Each is a method the gateway has: the console's required list is held
    // to the gateway's registry (tests/test_console_required_methods.py).
    const registered = new Set<string>(REQUIRED_METHODS)
    expect(TRADING_WRITE_METHODS.filter((m) => !registered.has(m))).toEqual([])
    // And each is a write the shared table names, so the desktop classifies it too.
    const known = new Set<string>(TRADING_WRITES)
    expect(TRADING_WRITE_METHODS.filter((m) => !known.has(m))).toEqual([])
    const reads = new Set<string>(TRADING_READ_METHODS)
    expect(TRADING_WRITE_METHODS.filter((m) => reads.has(m))).toEqual([])
  })

  it('sends nothing unless the connection is a paired browser', async () => {
    const rpc = new FakeRpc().handle('wallet.lock', { unlocked: false })
    for (const via of [null, 'device'] as const) {
      useDeviceGate.setState({ required: via !== null, via })
      await expect(write(rpc, 'wallet.lock')).rejects.toThrow(/paired browser/)
    }
    expect(rpc.calls).toEqual([])
    useDeviceGate.setState({ required: true, via: 'device_session' })
    await write(rpc, 'wallet.lock')
    expect(rpc.callsTo('wallet.lock')).toEqual([{}])
  })

  it('refuses a method off the list even on a paired browser', async () => {
    useDeviceGate.setState({ required: true, via: 'device_session' })
    const rpc = new FakeRpc().handle('trading.unwrap', {})
    for (const method of [
      'trading.unwrap',
      'trading.sync',
      'trading.orders.list',
      'trading.quote',
    ]) {
      await expect(write(rpc, method as TradingWriteMethod)).rejects.toThrow(/not a write/)
    }
    expect(rpc.calls).toEqual([])
  })

  it('asks only for prices, a token, a pool and the allowances, and only on a paired browser', async () => {
    expect([...TRADING_TICKET_METHODS]).toEqual([
      'trading.allowances.list',
      'trading.bridge.quote',
      'trading.lp.pool',
      'trading.quote',
      'trading.tokens.search',
    ])
    // Neither is a write the engine knows, nor one of the page's own.
    const writes = new Set<string>([...TRADING_WRITES, ...TRADING_WRITE_METHODS])
    expect(TRADING_TICKET_METHODS.filter((m) => writes.has(m))).toEqual([])
    const rpc = new FakeRpc().handle('trading.quote', {}).handle('trading.swap', {})
    for (const via of [null, 'device'] as const) {
      useDeviceGate.setState({ required: via !== null, via })
      await expect(ask(rpc, 'trading.quote')).rejects.toThrow(/paired browser/)
    }
    useDeviceGate.setState({ required: true, via: 'device_session' })
    await expect(ask(rpc, 'trading.swap' as TradingTicketMethod)).rejects.toThrow(/not a write/)
    expect(rpc.calls).toEqual([])
    await ask(rpc, 'trading.quote', { chainId: 8453 })
    expect(rpc.callsTo('trading.quote')).toEqual([{ chainId: 8453 }])
  })
})

describe('explorer links', () => {
  it('builds from the fixed base of a known network', () => {
    expect(txUrl(8453, HASH)).toBe(`https://basescan.org/tx/${HASH}`)
    expect(addressUrl(4663, ADDR)).toBe(`https://robin.etherscan.io/address/${ADDR}`)
  })

  it('rejects unknown networks', () => {
    expect(txUrl(1, HASH)).toBeNull()
    expect(addressUrl(0, ADDR)).toBeNull()
  })

  it.each([
    ['empty', ''],
    ['null', null],
    ['no prefix', 'ab'.repeat(32)],
    ['non-hex', `0x${'zz'.repeat(32)}`],
    ['too short', `0x${'ab'.repeat(31)}`],
    ['too long', `0x${'ab'.repeat(33)}`],
    ['path injection', `0x${'ab'.repeat(32)}/../../evil`],
    ['script', 'javascript:alert(1)'],
  ])('rejects a malformed hash (%s)', (_, value) => {
    expect(txUrl(8453, value)).toBeNull()
  })

  it('rejects a hash where an address belongs and the reverse', () => {
    expect(addressUrl(8453, HASH)).toBeNull()
    expect(txUrl(8453, ADDR)).toBeNull()
    expect(addressUrl(8453, `0x${'g1'.repeat(20)}`)).toBeNull()
  })
})

describe('clampText', () => {
  it('cuts long names with an ellipsis and folds whitespace', () => {
    expect(clampText('a'.repeat(100), 10)).toBe(`${'a'.repeat(9)}…`)
    expect(clampText('  two\n\tlines  ')).toBe('two lines')
    expect(clampText(null)).toBe('')
  })

  it('drops bidi overrides and zero-width characters from names and symbols', () => {
    expect(clampText('USDC\u202eHTEW')).toBe('USDCHTEW')
    expect(clampText('U\u200bSDC\ufeff\u2066x\u2069')).toBe('USDCx')
    expect(clampSym('\u202eUSDC\u200d')).toBe('USDC')
    expect(clampSym(null)).toBe('')
  })

  it('never cuts a character in half', () => {
    expect(clampText('😀'.repeat(40), 4)).toBe('😀😀😀…')
  })
})

describe('balance privacy', () => {
  beforeEach(() => {
    localStorage.clear()
    reloadBalancePrivacy()
  })

  it('persists the choice and masks with a fixed-width mark', () => {
    expect(useBalancePrivacy.getState().hidden).toBe(false)
    useBalancePrivacy.getState().toggle()
    expect(localStorage.getItem('agentos-web.trading.balancesHidden')).toBe('true')
    useBalancePrivacy.setState({ hidden: false })
    reloadBalancePrivacy()
    expect(useBalancePrivacy.getState().hidden).toBe(true)
    expect(BALANCE_MASK).toBe('******')
  })
})
