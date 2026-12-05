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
})
