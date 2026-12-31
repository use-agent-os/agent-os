import { describe, expect, it } from 'vitest'
import { saveFailure, savedMode } from './logic'

const read = (config: unknown) => savedMode({ config } as never)

describe('savedMode', () => {
  it('reads the setting first, then an older one, then Auto', () => {
    expect(read({ permissions: { mode: 'ask', default_mode: 'full' } })).toEqual({
      kind: 'known',
      mode: 'ask',
      from: 'mode',
    })
    const legacy = (default_mode?: unknown) => read({ permissions: { mode: null, default_mode } })
    expect(legacy('full')).toEqual({ kind: 'known', mode: 'bypass', from: 'legacy' })
    expect(legacy('off')).toEqual({ kind: 'known', mode: 'ask', from: 'legacy' })
    expect(legacy('on')).toEqual({ kind: 'known', mode: 'ask', from: 'legacy' })
    expect(legacy('bypass')).toEqual({ kind: 'known', mode: 'auto', from: 'unset' })
    expect(legacy()).toEqual({ kind: 'known', mode: 'auto', from: 'unset' })
  })

  it('does not take an unreadable reply for an unset mode', () => {
    for (const config of [
      undefined,
      {},
      { permissions: null },
      { permissions: 'auto' },
      { permissions: [] },
      { permissions: { mode: 'full' } },
      { permissions: { mode: 3 } },
      { permissions: { mode: null, default_mode: 'everything' } },
      { permissions: { mode: null, default_mode: {} } },
    ]) {
      expect(read(config)).toEqual({ kind: 'invalid' })
    }
  })
})

describe('saveFailure', () => {
  const kind = (message: string, code?: string) =>
    saveFailure(Object.assign(new Error(message), { code })).kind
  it('tells the reasons of the gateway apart', () => {
    expect(kind('config revision mismatch: expected a, current b; refresh and retry')).toBe('stale')
    expect(kind('config file diverged from the running gateway; apply it with …')).toBe('blocked')
    expect(
      kind("these settings are the user's to change; an agent cannot set permissions.mode"),
    ).toBe('refused')
    expect(kind('no', 'UNAUTHORIZED')).toBe('refused')
    expect(kind('no', 'device.signature_required')).toBe('refused')
    expect(kind('connection closed')).toBe('other')
    expect(
      saveFailure(
        new Error(
          "1 validation error for GatewayConfig\npermissions.mode\n  Input should be 'ask', 'auto' or 'bypass' [type=literal_error, input_value='x']",
        ),
      ),
    ).toEqual({ kind: 'invalid', message: "Input should be 'ask', 'auto' or 'bypass'" })
  })
})
