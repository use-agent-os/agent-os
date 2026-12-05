import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { gatedCall, installTradingWriteGate, TRADING_WRITES, type TradingWriteGate } from './store'

afterEach(() => installTradingWriteGate(null))

describe('the write gate', () => {
  it('sends nothing while no surface has installed a gate', async () => {
    const call = vi.fn()
    await expect(gatedCall(call, 'trading.sync', {})).rejects.toThrow(/No write gate/)
    expect(call).not.toHaveBeenCalled()
  })

  it('hands the write to the installed gate and answers with what it sent', async () => {
    const call = vi.fn().mockResolvedValue({ started: true })
    const gate = vi.fn<TradingWriteGate>(async (send, method, params) => send(method, params))
    installTradingWriteGate(gate)
    await expect(
      gatedCall(call, 'trading.sync', { full: true }, { label: 'main' }),
    ).resolves.toEqual({ started: true })
    expect(gate).toHaveBeenCalledWith(call, 'trading.sync', { full: true }, { label: 'main' })
    expect(call).toHaveBeenCalledExactlyOnceWith('trading.sync', { full: true })
  })

  it('sends nothing when the gate says no', async () => {
    const call = vi.fn()
    installTradingWriteGate(async () => {
      throw new Error('declined')
    })
    await expect(gatedCall(call, 'trading.swap', {})).rejects.toThrow('declined')
    expect(call).not.toHaveBeenCalled()
  })
})

describe('the store sends every write through the gate', () => {
  const text = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), 'store.ts'), 'utf8')
  const WRITES: ReadonlySet<string> = new Set(TRADING_WRITES)

  it('lists each write once', () => {
    expect(WRITES.size).toBe(TRADING_WRITES.length)
  })

  it('names no write in a direct rpc.call', () => {
    const literal = [...text.matchAll(/\brpc\.call(?:<(?:[^<>]|<[^<>]*>)*>)?\(\s*'([^']+)'/g)].map(
      (m) => m[1] as string,
    )
    expect(literal.length).toBeGreaterThan(10)
    expect(literal.filter((m) => WRITES.has(m))).toEqual([])
  })

  it('builds no method at runtime outside the gate', () => {
    // `(m, p) => rpc.call(m, p)` is the call handed to gatedCall.
    const dynamic = [...text.matchAll(/\brpc\.call(?:<[^>]*>)?\(\s*([A-Za-z_][\w.]*)\s*[,)]/g)]
      .map((m) => m[1])
      .filter((arg) => arg !== 'm')
    expect(dynamic).toEqual([])
  })

  it('classifies every write it sends through the gate', () => {
    const gated = [
      ...text.matchAll(/gatedCall<[\s\S]*?>\(\s*\(m, p\) => rpc\.call\(m, p\),\s*'([^']+)'/g),
    ].map((m) => m[1] as string)
    expect(gated.length).toBeGreaterThan(8)
    expect(gated.filter((m) => !WRITES.has(m))).toEqual([])
  })
})
